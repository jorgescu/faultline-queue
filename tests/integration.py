"""Transactional integration checks. Use only a newly created disposable database."""
import argparse, concurrent.futures, contextlib, hashlib, json, os, secrets, shutil, signal
import socket, subprocess, sys, tempfile, time, urllib.error, urllib.request, uuid
from pathlib import Path
import psycopg
from jsonschema import Draft202012Validator
from contracts import spec

ROOT=Path(__file__).resolve().parents[1]
JAR=ROOT/"target/faultline-queue-1.0.0.jar"
def port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0))
        return s.getsockname()[1]
def write(path,value):
    path.write_text(json.dumps(value,indent=2,default=str)+'\n')
def wait(fn,timeout=18):
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        try:
            val=fn()
            if val:return val
        except (OSError,psycopg.OperationalError,urllib.error.URLError):pass
        time.sleep(.045)
    raise AssertionError('Timed out waiting for '+str(fn))
@contextlib.contextmanager
def process(args,env,log):
    with open(log,'ab',buffering=0) as f:
        p=subprocess.Popen(args,env=env,stdout=f,stderr=subprocess.STDOUT,start_new_session=True)
        try:yield p
        finally:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGTERM)
                try:p.wait(7)
                except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait()
def dbenv(env):
    return dict(host=env['PGHOST'],port=env['PGPORT'],user=env['PGUSER'],password=env['PGPASSWORD'],dbname=env['PGDATABASE'],connect_timeout=2)
def scalar(env,q,*args):
    with psycopg.connect(**dbenv(env),autocommit=True) as c:
        return c.execute(q,args).fetchone()[0]
def boot_native(bin,tmp,env,stack):
    pgpass=secrets.token_urlsafe(27);pw=tmp/'pw';pw.write_text(pgpass);pw.chmod(0o600)
    env.update(PGHOST='127.0.0.1',PGPORT=str(port()),PGUSER='lab',PGPASSWORD=pgpass,PGDATABASE='postgres')
    data=tmp/'pgdata'
    subprocess.run([bin/'initdb','-D',data,'-U','lab','--pwfile',pw,'--auth-host=scram-sha-256','--auth-local=scram-sha-256','--no-locale','-E','UTF8'],check=True,stdout=subprocess.DEVNULL)
    pw.unlink()
    pg_command=[bin/'postgres','-D',data,'-h',env['PGHOST'],'-p',env['PGPORT'],'-c','unix_socket_directories=']
    pg_proc=stack.enter_context(process(pg_command,env,tmp/'postgres.log'))
    wait(lambda:scalar(env,'select 1'))
    return pg_proc,pg_command
def main():
    parser=argparse.ArgumentParser()
    modes=parser.add_mutually_exclusive_group(required=True);modes.add_argument('--pg-bin',type=Path);modes.add_argument('--existing',action='store_true')
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--extras',action='store_true',help='Run real browser and two Locust trials using optional tool dependencies')
    a=parser.parse_args();out=a.out.resolve();out.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as d,contextlib.ExitStack() as stack:
        tmp=Path(d);env=dict(os.environ)
        if a.pg_bin:
            binary=a.pg_bin.resolve()
            pg_proc,pg_command=boot_native(binary,tmp,env,stack)
            admin_env=dict(env)
            app_pw=secrets.token_urlsafe(27)
            init_env={**env,'PATH':str(binary)+os.pathsep+env['PATH'],'POSTGRES_USER':env['PGUSER'],'POSTGRES_DB':env['PGDATABASE'],'FAULTLINE_APP_PASSWORD':app_pw}
            subprocess.run(['sh',ROOT/'scripts/initdb/01-role.sh'],env=init_env,check=True,stdout=subprocess.DEVNULL)
            env.update(PGUSER='faultline_app',PGPASSWORD=app_pw)
            assert not scalar(env,"select rolsuper from pg_roles where rolname=current_user")
        assert not scalar(env,"select to_regclass('jobs') is not null"),'Refusing a nonempty lab database'
        httpport=port()
        env.update(JDBC_URL=f"jdbc:postgresql://{env['PGHOST']}:{env['PGPORT']}/{env['PGDATABASE']}",
                   PORT=str(httpport),ADMIN_TOKEN=secrets.token_urlsafe(32),LEASE_MS='550',BACKOFF_MS='40',FAULTLINE_TRACE='1')
        base=f'http://127.0.0.1:{httpport}'
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def api(method,path,body=None,client='audit',key=None,admin=False,headers=None):
            h={'X-Client-Id':client,**(headers or {})}
            if key:h['Idempotency-Key']=key
            if admin:h['Authorization']='Bearer '+env['ADMIN_TOKEN']
            if isinstance(body,dict):h['Content-Type']='application/json';body=json.dumps(body).encode()
            req=urllib.request.Request(base+path,data=body,headers=h,method=method)
            try:r=opener.open(req,timeout=6)
            except urllib.error.HTTPError as e:r=e
            with r:
                raw=r.read();return r.status,(json.loads(raw) if 'application/json' in r.headers.get('Content-Type','') else raw.decode())
        schema=spec['components']['schemas']
        def validate(kind,value): Draft202012Validator(schema[kind]).validate(value)
        def new(fault='none',key=None,client='audit',**opts):
            status,j=api('POST','/v1/jobs',{'message':'Synthetic build notification','fault':fault,**opts},client,key or uuid.uuid4().hex)
            assert status in (200,201),(status,j);validate('Job',j);return j
        def get(j):return api('GET','/v1/jobs/'+j['id'])[1]
        def once():
            with open(tmp/'workers.log','ab') as log:
                return subprocess.run(['java','-jar',JAR,'once'],env=env,stdout=log,stderr=subprocess.STDOUT,timeout=14).returncode
        def has(j):return scalar(env,'select count(*) from outbox where job_id=%s',j['id'])
        checks=[]
        def passed(label,**facts):
            checks.append(dict(check=label,**facts));print('PASS',label,flush=True)
        svc=['java','-jar',str(JAR),'api'];stack.enter_context(process(svc,env,tmp/'api.log'))
        wait(lambda:api('GET','/healthz')[0]==200)
        assert api('GET','/openapi.json')==(200,spec)
        assert api('GET','/healthz')[1]=={'status':'ready','database':'postgresql'} and api('GET','/')[0]==200
        server=scalar(env,'show server_version')
        passed('health, OpenAPI and dashboard',http=200,postgres=server)
        # Client-scoped idempotency, SQL-backed race and privacy boundary.
        url='/v1/jobs';payload={'message':'race'}
        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            replies=list(pool.map(lambda i:api('POST',url,payload,key='same-key'),range(24)))
        ids={j['id'] for _,j in replies}
        assert len(ids)==1 and sorted(s for s,_ in replies)==[200]*23+[201]
        race=replies[0][1]
        assert api('POST',url,{'message':'changed'},key='same-key')[0]==409
        assert api('GET',url+'/'+race['id'],client='other')[0]==404
        other=new(key='same-key',client='other');assert other['id']!=race['id']
        for who,j in [('audit',race),('other',other)]:
            for _ in range(2):assert api('POST',url+'/'+j['id']+'/cancel',client=who)[1]['state']=='CANCELLED'
        passed('24 concurrent submissions, key conflict, client scoping and repeat cancellation',created=1,replayed=23)
        for payload2,code in [({'message':'',},422),({'message':'nul\0text'},422),({'message':'hi','bad':1},422),({'message':'hi','work_ms':5001},422)]:
            resp=api('POST',url,payload2,key='bad');assert resp[0]==code;validate('Error',resp[1])
        assert api('POST',url,b'{"message":"a","message":"b"}',key='dup',headers={'Content-Type':'application/json'})[0]==400
        assert api('POST',url,b'x'*8193,key='big',headers={'Content-Type':'application/json'})[0]==413
        assert api('POST',url,b'{}',key='media')[0]==415
        assert api('POST',url,{'message':'x'},key='origin',headers={'Origin':'https://example.invalid'})[0]==403
        assert api('GET','/metrics',headers={'Host':'elsewhere.invalid'})[0]==403
        passed('request size, schemas, strict JSON, local host and origin guards')
        # Competing SQL clients independently exercise the same functions as the workers.
        j=new();jid=j['id']
        def tryclaim(i):
            return scalar(env,"select coalesce((select lease_version from fl_claim(%s,275)),0)",'w'+str(i))
        with concurrent.futures.ThreadPoolExecutor(10) as pool: claims=list(pool.map(tryclaim,range(10)))
        assert claims.count(1)==1 and claims.count(0)==9
        owner='w'+str(claims.index(1))
        assert scalar(env,'select fl_start(%s,%s,1)',jid,owner)
        assert api('POST',url+'/'+jid+'/cancel')[0]==409
        wait(lambda:scalar(env,'select lease_until<=clock_timestamp() from jobs where id=%s',jid))
        assert not scalar(env,'select fl_heartbeat(%s,%s,1,550)',jid,owner)
        assert scalar(env,'select fl_reap(40)')==1
        wait(lambda:scalar(env,"select coalesce((select lease_version from fl_claim('new-worker',1500)),0)")==2)
        assert scalar(env,"select fl_start(%s,'new-worker',2)",jid)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            fs=[pool.submit(scalar,env,'select fl_publish(%s,%s,%s)',jid,w,t) for w,t in [(owner,1),('new-worker',2)]]
            assert [v.result() for v in fs]==[False,True]
        assert not scalar(env,'select fl_ack(%s,%s,1)',jid,owner)
        assert scalar(env,"select fl_ack(%s,'new-worker',2)",jid) and has(j)==1
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            delivered=list(pool.map(lambda _:scalar(env,'select fl_deliver(%s)',jid),range(6)))
        assert sum(delivered)==1
        passed('ten contending claims, expired heartbeat, stale publish/ack and six concurrent delivery calls',tokens=[1,2],effects=1)
        # Test all fault windows through the shipped JVM worker.
        records=[];exitcodes={}
        for fault in ['none','crash_before_commit','crash_after_commit_before_ack','timeout','duplicate_delivery','db_disconnect','poison_job']:
            j=new(fault,work_ms=950 if fault=='none' else 0);r=once()
            if fault.startswith('crash_'):
                assert r==-signal.SIGKILL,(fault,r)
                assert has(j)==(1 if fault=='crash_after_commit_before_ack' else 0)
                assert get(j)['state']=='RUNNING'
            elif fault=='db_disconnect':
                assert r!=0 and has(j)==0 and get(j)['state']=='RUNNING'
            else:assert r==0,(fault,r)
            exitcodes[fault]=r
            for _ in range(14):
                observed=get(j)
                if observed['state']=='DEAD_LETTER' or observed['state']=='SUCCEEDED' and observed['effects']==1:break
                time.sleep(.075);assert once()==0
            else:raise AssertionError((fault,get(j)))
            validate('Job',observed);events=[e['kind'] for e in observed['events']]
            if fault=='none':assert 'HEARTBEAT' in events
            if fault in ('timeout','db_disconnect','crash_before_commit','crash_after_commit_before_ack'):
                assert 'LEASE_EXPIRED' in events and observed['token']==2
            if fault=='crash_after_commit_before_ack':assert 'OUTBOX_REUSED' in events
            if fault=='duplicate_delivery':assert 'DUPLICATE_SUPPRESSED' in events
            if fault=='poison_job':
                assert (observed['attempt'],observed['effects'],observed['outbox'])==(3,0,0)
                assert api('POST',url+'/'+j['id']+'/requeue')[0]==403
                assert api('POST',url+'/'+j['id']+'/requeue',admin=True)[1]['state']=='QUEUED'
                assert once()==0 and once()==0;fixed=get(j)
                assert fixed['state']=='SUCCEEDED' and fixed['token']==4 and fixed['effects']==1
                write(out/'repaired.json',fixed)
            else:assert observed['effects']==observed['outbox']==1
            records.append(observed);passed(fault,attempts=observed['attempt'],outbox=observed['outbox'],effects=observed['effects'],first_worker_exit=r)
        write(out/'traces.json',records)
        # If the last allowed worker dies after intent, reconcile instead of dead-lettering committed work.
        j=new('crash_after_commit_before_ack',max_attempts=1);assert once()==-9
        time.sleep(.6);assert once()==0
        assert get(j)['state']=='SUCCEEDED' and get(j)['effects']==1
        passed('exhausted budget reconciles an already-committed intent')
        # Explicit simultaneous cancel/claim; SQL serialization selects one legal winner.
        outcomes={}
        for i in range(12):
            j=new()
            with concurrent.futures.ThreadPoolExecutor(2) as p:
                can=p.submit(api,'POST',url+'/'+j['id']+'/cancel')
                cl=p.submit(scalar,env,"select coalesce((select lease_version from fl_claim('racer',5000)),0)")
            code=can.result()[0];v=cl.result()
            assert (code,v) in [(200,0),(409,1)],(code,v)
            if v:
                assert scalar(env,"select fl_start(%s,'racer',1)",j['id'])
                assert scalar(env,"select fl_publish(%s,'racer',1)",j['id'])
                assert scalar(env,"select fl_ack(%s,'racer',1)",j['id'])
                scalar(env,'select fl_deliver(%s)',j['id'])
            outcomes[str(code)]=outcomes.get(str(code),0)+1
        passed('12 cancellation versus claim races',outcomes=outcomes)
        for table in ('outbox','attempts','effects'):
            try:
                with psycopg.connect(**dbenv(env)) as c:c.execute('delete from '+table+' where false')
            except psycopg.Error as error:assert error.sqlstate=='55000'
            else:raise AssertionError('Mutable journal '+table)
        passed('database rejects mutation of all three journals')
        metrics=api('GET','/metrics');assert metrics[0]==200 and 'faultline_effects_rows' in metrics[1]
        (out/'metrics.prom').write_text(metrics[1])
        for item in api('GET',url)[1]:validate('Summary',item)
        # Verify events against an independent allowed-state relation, stable version and effect bounds for every job.
        allowed={None:{'QUEUED'},'QUEUED':{'LEASED','CANCELLED'},'LEASED':{'RUNNING','DEAD_LETTER','RETRY_WAIT'},
                 'RUNNING':{'RETRY_WAIT','SUCCEEDED','DEAD_LETTER'},'RETRY_WAIT':{'LEASED','CANCELLED'},
                 'DEAD_LETTER':{'REQUEUED'},'REQUEUED':{'LEASED','CANCELLED'}}
        with psycopg.connect(**dbenv(env)) as c:
            rows=c.execute('select job_id,kind,token from attempts order by job_id,seq').fetchall()
        states={};tokens={}
        for k,event,token in rows:
            if event in {'QUEUED','LEASED','RUNNING','SUCCEEDED','DEAD_LETTER','RETRY_WAIT','CANCELLED','REQUEUED'}:
                assert event in allowed.get(states.get(k),set()),(k,states.get(k),event)
                assert token>=tokens.get(k,0);states[k]=event;tokens[k]=token
        passed('event state-machine property across all test jobs',jobs=len(states),events=len(rows))
        if a.extras:
            from extras import run_extras
            run_extras(env,tmp,out,base,stack,process,wait,api,scalar,JAR,port)
        if a.pg_bin:
            binary=a.pg_bin.resolve()
            # Compare a fingerprint of all ordered data, not just row counts.
            fingerprint="select md5(concat_ws('|',"+','.join(f"(select coalesce(jsonb_agg(to_jsonb(t) order by {key})::text,'[]') from {table} t)" for table,key in [('jobs','id'),('attempts','seq'),('outbox','job_id'),('effects','job_id'),('schema_changes','version')]) +"))"
            before=scalar(env,fingerprint)
            pg_proc.terminate();pg_proc.wait(10)
            stack.enter_context(process(pg_command,admin_env,tmp/'postgres-restart.log'))
            wait(lambda:scalar(env,'select 1'))
            assert before==scalar(env,fingerprint) and api('GET','/healthz')[0]==200
            passed('real PostgreSQL process restart preserves all rows and API reconnects')
            subprocess.run(['java','-jar',JAR,'healthcheck'],env=env,check=True)
            passed('container health command against native Java API with a non-superuser DB login')
            subprocess.run([binary/'pg_dump','--format=custom','--file',tmp/'lab.dump'],env=env,check=True)
            with psycopg.connect(**dbenv(admin_env),autocommit=True) as c:c.execute('create database faultline_restore')
            restore={**admin_env,'PGDATABASE':'faultline_restore'}
            subprocess.run([binary/'pg_restore','--exit-on-error','--dbname=faultline_restore',tmp/'lab.dump'],env=restore,check=True)
            assert before==scalar(restore,fingerprint)
            passed('pg_dump and pg_restore to a second DB; all row contents identical',dump_bytes=(tmp/'lab.dump').stat().st_size,fingerprint=before)
        spans=[json.loads(line) for line in (tmp/'api.log').read_text().splitlines() if line.startswith('{')]
        assert any(len(s['trace_id'])==32 and s['job_id'] for s in spans)
        worker_spans=[json.loads(line) for line in (tmp/'workers.log').read_text().splitlines() if line.startswith('{')]
        assert any(s['operation']=='queue.attempt' and s['job_id'] for s in worker_spans)
        write(out/'spans.json',spans[:5]+[next(s for s in spans if s['job_id'])]+worker_spans[:4])
        passed('OpenTelemetry HTTP spans and Prometheus counters',spans=len(spans))
        write(out/'integration.json',{'postgres':server,'java':subprocess.check_output(['java','--version'],text=True).splitlines()[0],'exitcodes':exitcodes,'checks':checks,'time_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())})
if __name__=='__main__':main()
