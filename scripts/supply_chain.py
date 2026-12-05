"""Private evidence for the checked-out revision. Only public coordinates go to OSV."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "ci/project.json").read_text())
OUT = ROOT / ".ci-output"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def write(name, data):
    OUT.mkdir(exist_ok=True)
    (OUT / name).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def secrets():
    """Inspect all blobs reachable from HEAD, including deleted files. Report counts only."""
    objects = git("rev-list", "--objects", "--no-object-names", "HEAD").splitlines()
    info = subprocess.run(["git", "cat-file", "--batch-check=%(objectname) %(objecttype)"],
                          input=b"\n".join(objects)+b"\n", cwd=ROOT, capture_output=True, check=True)
    blobs = [row.split()[0] for row in info.stdout.splitlines() if row.endswith(b" blob")]
    rules = [rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----",
             rb"\bgh[pousr]_[A-Za-z0-9]{36,255}\b", rb"\bgithub_pat_[A-Za-z0-9_]{80,255}\b",
             rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b", rb"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"]
    patterns = [re.compile(rule) for rule in rules]
    matched = 0
    with subprocess.Popen(["git","cat-file","--batch"],cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as pipe:
        for oid in blobs:
            pipe.stdin.write(oid+b"\n"); pipe.stdin.flush()
            size = int(pipe.stdout.readline().split()[-1])
            remaining, boundary, found = size, b"", False
            while remaining:
                chunk = pipe.stdout.read(min(remaining, 1024*1024))
                if not chunk:
                    raise RuntimeError("truncated git object")
                remaining -= len(chunk)
                window = boundary + chunk
                found |= any(p.search(window) for p in patterns)
                boundary = window[-320:]
            if pipe.stdout.read(1) != b"\n":
                raise RuntimeError("invalid git object terminator")
            matched += found
        pipe.stdin.close()
        if pipe.wait():
            raise RuntimeError("git object reader failed")
    write("secrets.json", {"revision":git("rev-parse","HEAD").decode().strip(),"unique_blobs":len(blobs),
          "matching_blobs":matched,"signature_families":len(rules),"scope":"history reachable from HEAD"})
    print(f"Scanned {len(blobs)} reachable blobs. Matching blobs: {matched}.")
    return bool(matched)


def inventory():
    packages = {}
    queries = {}
    def add(ecosystem, name, version, licenses=(), hashes=()):
        if not name or not version:
            raise ValueError("unversioned external component")
        kind = {"npm":"npm", "PyPI":"pypi", "Maven":"maven"}[ecosystem]
        parts = name.split(":") if ecosystem=="Maven" else name.split("/")
        if ecosystem=="PyPI":
            parts=[re.sub(r"[-_.]+","-",name.lower())]
        purl = "pkg:"+kind+"/"+"/".join(urllib.parse.quote(p,safe="") for p in parts)+"@"+urllib.parse.quote(version,safe="")
        comp = packages.setdefault(purl,{"type":"library","name":name,"version":version,"purl":purl})
        if licenses:
            comp["licenses"]=list(licenses)
        if hashes:
            comp["hashes"]=list(hashes)
        queries[purl]={"package":{"ecosystem":ecosystem,"name":name},"version":version}
    npm = ROOT/"package-lock.json"
    if npm.exists():
        for path, obj in json.loads(npm.read_text())["packages"].items():
            if "node_modules/" not in path or obj.get("link"):
                continue
            integ, _, encoded=obj.get("integrity","").partition("-")
            hashes=[{"alg":{"sha512":"SHA-512","sha256":"SHA-256","sha1":"SHA-1"}[integ],
                     "content":base64.b64decode(encoded,validate=True).hex()}] if encoded else []
            license_info=[{"license":{"name":obj["license"]}}] if obj.get("license") else []
            add("npm",obj.get("name") or path.rsplit("node_modules/",1)[1],obj["version"],license_info,hashes)
    uv = ROOT/"uv.lock"
    if uv.exists():
        for pkg in tomllib.loads(uv.read_text())["package"]:
            if "registry" in pkg["source"]:
                add("PyPI",pkg["name"],pkg["version"])
    for file in CONFIG["pip_locks"]:
        for line in (ROOT/file).read_text().splitlines():
            match=re.match(r"^([a-zA-Z0-9_.-]+)(?:\[[^]]+\])?==([^ ;\\]+)",line)
            if match:
                add("PyPI",*match.groups())
    if (ROOT/"pom.xml").exists():
        data=json.loads((ROOT/"target/bom.json").read_text())
        expected=json.loads((ROOT/"ci/maven-lock.json").read_text())
        resolved={c["purl"]: next(h["content"] for h in c["hashes"] if h["alg"]=="SHA-256")
                  for c in data["components"] if c.get("purl","").startswith("pkg:maven/")}
        if resolved!=expected:
            raise ValueError("Maven coordinates or artifact hashes differ from the reviewed lock")
        for comp in data["components"]:
            if comp.get("purl","").startswith("pkg:maven/"):
                add("Maven",comp["group"]+":"+comp["name"],comp["version"],comp.get("licenses",[]),comp.get("hashes",[]))
    evidence=ROOT/"ci/python-licenses.json"
    for purl,record in (json.loads(evidence.read_text()) if evidence.exists() else {}).items():
        if purl in packages and record.get("label"):
            packages[purl]["licenses"]=[{"license":{"name":record["label"]}}]
    bom={"bomFormat":"CycloneDX","specVersion":"1.5","version":1,"metadata":{"component":{"type":"application",
         "name":CONFIG["project"],"version":git("rev-parse","HEAD").decode().strip()}},
         "components":[packages[k] for k in sorted(packages)]}
    write("sbom.cdx.json",bom)
    return [queries[k] for k in sorted(queries)]


def advisory(queries):
    results=[]
    for start in range(0,len(queries),80):
        part=queries[start:start+80]
        request=urllib.request.Request("https://api.osv.dev/v1/querybatch",json.dumps({"queries":part}).encode(),
                                        {"Content-Type":"application/json"})
        with urllib.request.urlopen(request,timeout=60) as response:
            rows=json.load(response)["results"]
        if len(rows)!=len(part) or any(row.get("next_page_token") for row in rows):
            raise RuntimeError("incomplete advisory results")
        for query,row in zip(part,rows,strict=True):
            ids=[v["id"] for v in row.get("vulns",[])]
            if ids:
                results.append({**query,"ids":ids})
    write("advisories.json",{"status":"review-required" if results else "checked","queried_versions":len(queries),
                             "affected_versions":len(results),"results":results})
    print(f"OSV checked {len(queries)} versions. Versions requiring review: {len(results)}.")
    return bool(results)


if __name__=="__main__":
    mode=argparse.ArgumentParser()
    mode.add_argument("check",choices=["secrets","inventory","advisories"])
    operation=mode.parse_args().check
    try:
        if operation=="secrets":
            sys.exit(int(secrets()))
        queries=inventory()
        if operation=="advisories":
            sys.exit(int(advisory(queries)))
        print(f"Inventoried {len(queries)} external package versions.")
    except Exception as error:
        if operation=="advisories":
            write("advisories.json",{"status":"blocked","reason":type(error).__name__})
        print("Check incomplete:",type(error).__name__,file=sys.stderr)
        sys.exit(2)
