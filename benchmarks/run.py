"""Run one recorded benchmark from its repository; output paths must be new."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int)
    args = parser.parse_args()
    output = args.out.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise SystemExit("Supply a new output file.")
    os.chdir(ROOT)
    if subprocess.check_output(["git","status","--porcelain","--untracked-files=no"]).strip():
        raise SystemExit("Tracked changes must be committed before recording a run.")
    config = json.loads((ROOT/"fixtures/bench/protocol.json").read_bytes())
    if args.seed is not None: config["seed"] = args.seed
    fixture_files = {f:hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in config["inputs"]}
    from experiment import measure
    started = datetime.now(timezone.utc).isoformat()
    clock = time.perf_counter()
    results = measure(config)
    env = {"os":platform.system(),"kernel":platform.release(),"arch":platform.machine(),
           "python":platform.python_version(),"logical_affinity":len(os.sched_getaffinity(0)) if hasattr(os,"sched_getaffinity") else None,
           "cpu_family": next((line.split(":",1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name")),None) if Path("/proc/cpuinfo").exists() else None}
    result = {"project":config["project"],"schemaVersion":1,"sha":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
              "environment":env,"startedUTC":started,"elapsedSeconds":time.perf_counter()-clock,"fixtureHash":digest(config),
              "datasetHash":results.pop("datasetHash",digest(fixture_files)),"inputFiles":fixture_files,"config":config,**results}
    with output.open("x") as stream:json.dump(result,stream,sort_keys=True,allow_nan=False);stream.write("\n")
    print(config["project"], result["sha"][:12], hashlib.sha256(output.read_bytes()).hexdigest())
if __name__=="__main__":main()
