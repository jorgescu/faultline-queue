CREATE TABLE jobs (
 id uuid PRIMARY KEY, client_id text NOT NULL, idem_key text NOT NULL,
 request jsonb NOT NULL, correlation_id uuid NOT NULL, state text NOT NULL DEFAULT 'QUEUED'
 CHECK (state IN ('QUEUED','LEASED','RUNNING','SUCCEEDED','RETRY_WAIT','DEAD_LETTER','CANCELLED')),
 lease_owner text, lease_until timestamptz, lease_version bigint NOT NULL DEFAULT 0,
 cycle_attempt int NOT NULL DEFAULT 0, max_attempts int NOT NULL CHECK(max_attempts BETWEEN 1 AND 6),
 repaired boolean NOT NULL DEFAULT false, available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(), updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(client_id,idem_key),
 CHECK ((state IN ('LEASED','RUNNING')) = (lease_owner IS NOT NULL AND lease_until IS NOT NULL)),
 CHECK ((lease_owner IS NULL) = (lease_until IS NULL))
);
CREATE INDEX claimable ON jobs(available_at,id) WHERE state IN ('QUEUED','RETRY_WAIT');
CREATE INDEX expiring ON jobs(lease_until) WHERE state IN ('LEASED','RUNNING');
CREATE TABLE attempts (
 seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, job_id uuid NOT NULL REFERENCES jobs,
 token bigint NOT NULL, kind text NOT NULL, detail text NOT NULL, at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX attempts_per_job ON attempts(job_id,seq);
CREATE TABLE outbox (
 job_id uuid PRIMARY KEY REFERENCES jobs, payload jsonb NOT NULL, token bigint NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE effects (
 job_id uuid PRIMARY KEY REFERENCES outbox, payload jsonb NOT NULL, recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE FUNCTION fl_event(j uuid,v bigint,k text,d text) RETURNS void LANGUAGE sql AS $$
 INSERT INTO attempts(job_id,token,kind,detail) VALUES(j,v,k,d)
$$;
CREATE FUNCTION fl_guard(j uuid,w text,v bigint) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE item jobs;
BEGIN
 SELECT * INTO item FROM jobs WHERE id=j FOR UPDATE;
 RETURN FOUND AND item.state='RUNNING' AND item.lease_owner=w AND item.lease_version=v AND item.lease_until>clock_timestamp();
END $$;
CREATE FUNCTION fl_claim(w text,ms integer) RETURNS SETOF jobs LANGUAGE plpgsql AS $$
DECLARE item jobs;
BEGIN
 SELECT * INTO item FROM jobs WHERE state IN ('QUEUED','RETRY_WAIT') AND available_at<=clock_timestamp()
 ORDER BY available_at,id FOR UPDATE SKIP LOCKED LIMIT 1;
 IF NOT FOUND THEN RETURN; END IF;
 UPDATE jobs SET state='LEASED',lease_owner=w,lease_until=clock_timestamp()+ms*interval '1 millisecond',
 lease_version=lease_version+1,cycle_attempt=cycle_attempt+1,updated_at=clock_timestamp() WHERE id=item.id RETURNING * INTO item;
 PERFORM fl_event(item.id,item.lease_version,'LEASED','Worker acquired a new fencing token');
 RETURN NEXT item;
END $$;
CREATE FUNCTION fl_start(j uuid,w text,v bigint) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
 UPDATE jobs SET state='RUNNING',updated_at=clock_timestamp() WHERE id=j AND state='LEASED' AND lease_owner=w
 AND lease_version=v AND lease_until>clock_timestamp();
 IF NOT FOUND THEN RETURN false; END IF;
 PERFORM fl_event(j,v,'RUNNING','Attempt started'); RETURN true;
END $$;
CREATE FUNCTION fl_heartbeat(j uuid,w text,v bigint,ms int) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
 IF NOT fl_guard(j,w,v) THEN RETURN false; END IF;
 UPDATE jobs SET lease_until=clock_timestamp()+ms*interval '1 millisecond',updated_at=clock_timestamp() WHERE id=j;
 PERFORM fl_event(j,v,'HEARTBEAT','Lease extended by the current owner'); RETURN true;
END $$;
CREATE FUNCTION fl_publish(j uuid,w text,v bigint) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE inserted int;
BEGIN
 IF NOT fl_guard(j,w,v) THEN RETURN false; END IF;
 INSERT INTO outbox(job_id,payload,token) SELECT id,jsonb_build_object('kind','synthetic_notification','message',request->>'message'),v
 FROM jobs WHERE id=j ON CONFLICT DO NOTHING;
 GET DIAGNOSTICS inserted=ROW_COUNT;
 PERFORM fl_event(j,v,CASE WHEN inserted=1 THEN 'OUTBOX_COMMITTED' ELSE 'OUTBOX_REUSED' END,'One durable intent per job'); RETURN true;
END $$;
CREATE FUNCTION fl_ack(j uuid,w text,v bigint) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
 IF NOT fl_guard(j,w,v) OR NOT EXISTS (SELECT 1 FROM outbox WHERE job_id=j) THEN RETURN false; END IF;
 UPDATE jobs SET state='SUCCEEDED',lease_owner=NULL,lease_until=NULL,updated_at=clock_timestamp() WHERE id=j;
 PERFORM fl_event(j,v,'SUCCEEDED','Worker acknowledged the durable intent'); RETURN true;
END $$;
CREATE FUNCTION fl_deliver(j uuid) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE v bigint; inserted int;
BEGIN
 SELECT token INTO v FROM outbox WHERE job_id=j;
 IF NOT FOUND THEN RETURN false; END IF;
 INSERT INTO effects(job_id,payload) SELECT job_id,payload FROM outbox WHERE job_id=j ON CONFLICT DO NOTHING;
 GET DIAGNOSTICS inserted=ROW_COUNT;
 PERFORM fl_event(j,v,CASE WHEN inserted=1 THEN 'EFFECT_RECORDED' ELSE 'DUPLICATE_SUPPRESSED' END,'Recipient checked its unique inbox key');
 RETURN inserted=1;
END $$;
CREATE FUNCTION fl_retry(j uuid,why text,base_ms int) RETURNS void LANGUAGE plpgsql AS $$
DECLARE item jobs; target text; delay_ms int;
BEGIN
 SELECT * INTO STRICT item FROM jobs WHERE id=j FOR UPDATE;
 IF item.cycle_attempt>=item.max_attempts THEN
    IF EXISTS(SELECT 1 FROM outbox WHERE job_id=j) THEN target:='SUCCEEDED'; ELSE target:='DEAD_LETTER'; END IF;
 ELSE target:='RETRY_WAIT'; END IF;
 -- Stable, bounded jitter. Lease expiry and backoff are measured by the DB clock.
 delay_ms:=least(30000,base_ms*(1 << least(10,greatest(0,item.cycle_attempt-1)))+
                 mod(abs(hashtext(j::text||':'||item.lease_version::text)::bigint),greatest(1,base_ms/2))::int);
 UPDATE jobs SET state=target,lease_owner=NULL,lease_until=NULL,updated_at=clock_timestamp(),
 available_at=clock_timestamp()+delay_ms*interval '1 millisecond' WHERE id=j;
 PERFORM fl_event(j,item.lease_version,target,why || CASE WHEN target='RETRY_WAIT' THEN format(' · backoff %s ms',delay_ms)
 WHEN target='SUCCEEDED' THEN ' · recovered committed intent' ELSE ' · retry budget exhausted' END);
END $$;
CREATE FUNCTION fl_reap(base_ms int) RETURNS int LANGUAGE plpgsql AS $$
DECLARE item jobs; n integer:=0;
BEGIN
 FOR item IN SELECT * FROM jobs WHERE state IN ('LEASED','RUNNING') AND lease_until<=clock_timestamp()
 ORDER BY lease_until,id FOR UPDATE SKIP LOCKED LIMIT 32 LOOP
   PERFORM fl_event(item.id,item.lease_version,'LEASE_EXPIRED','DB time exceeded the lease');
   PERFORM fl_retry(item.id,'Expired lease',base_ms); n:=n+1;
 END LOOP; RETURN n;
END $$;
CREATE FUNCTION fl_fail(j uuid,w text,v bigint,why text,base_ms int) RETURNS boolean LANGUAGE plpgsql AS $$
BEGIN
 IF NOT fl_guard(j,w,v) THEN RETURN false; END IF;
 PERFORM fl_retry(j,why,base_ms); RETURN true;
END $$;
CREATE FUNCTION fl_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 RAISE EXCEPTION 'Immutable queue journal' USING ERRCODE='55000';
END $$;
CREATE TRIGGER immutable_attempts BEFORE UPDATE OR DELETE OR TRUNCATE ON attempts FOR EACH STATEMENT EXECUTE FUNCTION fl_immutable();
CREATE TRIGGER immutable_outbox BEFORE UPDATE OR DELETE OR TRUNCATE ON outbox FOR EACH STATEMENT EXECUTE FUNCTION fl_immutable();
CREATE TRIGGER immutable_effects BEFORE UPDATE OR DELETE OR TRUNCATE ON effects FOR EACH STATEMENT EXECUTE FUNCTION fl_immutable();
