"""Measure only an ephemeral loopback JVM and a PostgreSQL cluster created by this run."""
from run import digest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import importlib.metadata
import json
import os
import random
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
import pgserver

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tests"))
from integration import boot_native, port, process, scalar, wait

def trial(cfg, index):
    binary=Path(pgserver.__file__).resolve().parent/"pginstall/bin"
    jar=ROOT/"target/mp24/service.jar"
    if not jar.exists():raise RuntimeError("Run benchmarks/prepare.py first.")
    with tempfile.TemporaryDirectory() as name, ExitStack() as stack:
        tmp=Path(name)
        env={k:os.environ[k] for k in ("PATH","LANG","LC_ALL","HOME","TMPDIR") if k in os.environ}
        pg,cmd=boot_native(binary,tmp,env,stack)
        admin=dict(env);password=secrets.token_urlsafe(27)
        subprocess.run(["sh",ROOT/"scripts/initdb/01-role.sh"],env={**env,"PATH":str(binary)+os.pathsep+env["PATH"],
          "POSTGRES_USER":env["PGUSER"],"POSTGRES_DB":"postgres","FAULTLINE_APP_PASSWORD":password},stdout=subprocess.DEVNULL,check=True)
        env.update(PGUSER="faultline_app",PGPASSWORD=password,JDBC_URL=f"jdbc:postgresql://127.0.0.1:{env['PGPORT']}/postgres",
                   HTTP_BIND="127.0.0.1",PORT=str(port()),ADMIN_TOKEN=secrets.token_urlsafe(32),LEASE_MS="550",BACKOFF_MS="40")
        assert not scalar(env,"select rolsuper from pg_roles where rolname=current_user")
        base="http://127.0.0.1:"+env["PORT"]; opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def api(path, payload=None, key=None):
            data=json.dumps(payload).encode() if payload is not None else None
            headers={"X-Client-Id":"bench","Content-Type":"application/json"}
            if key:headers["Idempotency-Key"]=key
            with opener.open(urllib.request.Request(base+path,data=data,headers=headers),timeout=15) as response:
                return response.status,json.load(response)
        def once():
            with (tmp/"worker.log").open("ab") as log:
                return subprocess.run(["java","-jar",jar,"once"],env=env,stdout=log,stderr=log,timeout=18).returncode
        def finish(job_id):
            for _ in range(12):
                view=api("/v1/jobs/"+job_id)[1]
                if view["state"]=="SUCCEEDED" and view["effects"]==1:
                    return view
                if once()!=0:
                    raise RuntimeError("Normal worker failed before delivery")
                time.sleep(.08)
            raise AssertionError("Normal delivery did not converge")
        stack.enter_context(process(["java","-jar",jar,"api"],env,tmp/"api.log"))
        wait(lambda:api("/healthz")[0]==200)
        for i in range(cfg["warmup"]):
            _,job=api("/v1/jobs",{"message":"warmup"},"warm-"+str(i))
            finish(job["id"])
        key=f"bench-{cfg['seed']}-{index}"
        def send(i):
            start=time.perf_counter_ns()
            status,job=api("/v1/jobs",{"message":"synthetic measurement"},key)
            return i,status,job["id"],(time.perf_counter_ns()-start)/1e6
        order=list(range(cfg["requests"]));random.Random(cfg["seed"]+index).shuffle(order)
        with ThreadPoolExecutor(cfg["clients"]) as pool: replies=list(pool.map(send,order))
        unique=len({r[2] for r in replies});codes=[r[1] for r in replies]
        count=scalar(env,"select count(*) from jobs")
        assert unique==1 and codes.count(201)==1 and codes.count(200)==cfg["requests"]-1 and count==cfg["warmup"]+1
        finish(replies[0][2])
        def runjob(fault):
            _,job=api("/v1/jobs",{"message":"synthetic recovery","fault":fault},key+"-"+fault)
            rc=once()
            if fault=="crash_after_commit_before_ack":
                assert rc==-9
                time.sleep(.65)
            for _ in range(12):
                view=api("/v1/jobs/"+job["id"])[1]
                if view["state"]=="SUCCEEDED" and view["effects"]==1:break
                assert once()==0
                time.sleep(.08)
            else:raise AssertionError("Worker did not converge")
            jid=job["id"]
            sql=[scalar(env,"select count(*) from "+table+" where job_id=%s",jid) for table in ("outbox","effects")]
            assert sql==[1,1]
            return {"workerExit":rc,"attempts":view["attempt"],"databaseOutbox":sql[0],"databaseEffects":sql[1],
                    "usedExistingIntent":any(e["kind"]=="OUTBOX_REUSED" for e in view["events"])}
        control=runjob("none");crash=runjob("crash_after_commit_before_ack")
        assert control["attempts"]==1 and crash["attempts"]==2 and crash["usedExistingIntent"]
        tables=[("jobs","id"),("attempts","seq"),("outbox","job_id"),("effects","job_id")]
        def fingerprint():
            return {table:scalar(env,"select md5(coalesce(jsonb_agg(to_jsonb(t) order by "+key+")::text,'[]')) from "+table+" t") for table,key in tables}
        before=fingerprint()
        pg.terminate();pg.wait(10);stack.enter_context(process(cmd,admin,tmp/"restart.log"))
        wait(lambda:scalar(env,"select 1"));wait(lambda:api("/healthz")[0]==200)
        after=fingerprint();assert before==after
        return {"trial":index,"statuses":codes,"distinctJobs":unique,"jobsAfterBurst":count,"control":control,"crash":crash,
                "beforeRestart":before,"afterRestart":after,"healthAfter":api("/healthz")[0],
                "postgres":scalar(env,"show server_version")},[r[3] for r in replies]
def measure(cfg):
    assert cfg["clients"]<=12 and cfg["requests"]<=24 and 1<=cfg["trials"]<=5
    results=[trial(cfg,index) for index in range(cfg["trials"])]
    return {"datasetHash":digest({"seed":cfg["seed"],"requests":cfg["requests"],"clients":cfg["clients"],"payload":"synthetic measurement","faults":["none","crash_after_commit_before_ack"],"tables":["jobs","attempts","outbox","effects"]}),"versions":{"postgres":results[0][0]["postgres"],"pgserver":importlib.metadata.version("pgserver"),
                        "java":subprocess.check_output(["java","-version"],stderr=subprocess.STDOUT,text=True).splitlines()[0]},
            "observations":{"clusters":[r for r,_ in results]},"timings":{"submit_roundtrip_ms":[v for _,times in results for v in times]}}
