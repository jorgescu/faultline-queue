"""Run two equal-workload jobs against the private local JVM and a fresh PostgreSQL cluster."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--repo", type=Path, required=True)
parser.add_argument("--pg-bin", type=Path, required=True)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
repo, pg_bin = args.repo.resolve(), args.pg_bin.resolve()
sys.path.insert(0, str(repo / "tests"))
import integration as native

jar = repo / "target/faultline-queue-1.0.0.jar"
with tempfile.TemporaryDirectory() as scratch, contextlib.ExitStack() as stack:
    tmp = Path(scratch)
    env = dict(os.environ)
    native.boot_native(pg_bin, tmp, env, stack)
    secret = secrets.token_urlsafe(27)
    role_env = {**env, "PATH":str(pg_bin) + os.pathsep + env["PATH"],
                "POSTGRES_USER":env["PGUSER"], "POSTGRES_DB":env["PGDATABASE"],
                "FAULTLINE_APP_PASSWORD":secret}
    subprocess.run(["sh", repo/"scripts/initdb/01-role.sh"], env=role_env,
                   stdout=subprocess.DEVNULL, check=True)
    env.update(PGUSER="faultline_app", PGPASSWORD=secret)
    assert not native.scalar(env, "select rolsuper from pg_roles where rolname=current_user")
    env.update(PORT=str(native.port()), JDBC_URL=f"jdbc:postgresql://127.0.0.1:{env['PGPORT']}/{env['PGDATABASE']}",
               LEASE_MS="550", BACKOFF_MS="40", ADMIN_TOKEN=secrets.token_urlsafe(32))
    stack.enter_context(native.process(["java","-jar",str(jar),"api"],env,tmp/"api.log"))
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def api(path, body=None, key=None):
        headers={"X-Client-Id":"matched-probe"}
        if key: headers.update({"Idempotency-Key":key,"Content-Type":"application/json"})
        req=urllib.request.Request("http://127.0.0.1:"+env["PORT"]+path, headers=headers,
                                   data=json.dumps(body).encode() if body is not None else None)
        with opener.open(req,timeout=8) as response:
            return json.load(response)
    def step():
        return subprocess.run(["java","-jar",str(jar),"once"], env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=14).returncode
    native.wait(lambda: api("/healthz")["status"]=="ready")
    pairs={}
    for role, fault in [("control","none"),("incident","crash_after_commit_before_ack")]:
        body={"message":"Synthetic matched job", "work_ms":0,"max_attempts":3, "fault":fault}
        job=api("/v1/jobs",body,"fresh-"+role)
        path="/v1/jobs/"+job["id"]
        exitcode=step()
        first=api(path)
        assert exitcode == (0 if role=="control" else -signal.SIGKILL)
        assert (first["state"], first["outbox"], first["effects"]) == (
            "SUCCEEDED" if role=="control" else "RUNNING", 1, 0)
        for _ in range(20):
            now=api(path)
            if now["state"]=="SUCCEEDED" and now["effects"]==1: break
            time.sleep(.075)
            assert step()==0
        else: raise RuntimeError("job did not converge")
        assert now["attempt"] == (1 if role=="control" else 2)
        assert now["outbox"]==now["effects"]==1
        pairs[role]={"fault":fault,"work_ms":0,"max_attempts":3,"worker_exit":exitcode,
                     "after_first_worker":{k:first[k] for k in ("state","outbox","effects")},
                     "final":{k:now[k] for k in ("state","attempt","token","outbox","effects")},
                     "events":[{k:e[k] for k in ("seq","token","kind")} for e in now["events"]]}
    args.out.write_text(json.dumps(pairs,indent=2)+"\n")
    print("Matched same-workload control and crash passed")
