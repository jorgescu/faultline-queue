"""Build the benchmark launcher with Java 21 and MP-23's verified runtime libraries."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import json
import os
import subprocess
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "target/mp24"
LIBS = OUT / "lib"
GROUPS = {"com.fasterxml.jackson.core", "org.postgresql", "org.checkerframework", "io.opentelemetry"}

def dependency(item):
    coordinate, digest = item
    group, tail = coordinate.removeprefix("pkg:maven/").split("/")
    if group not in GROUPS:
        return None
    name, version = tail.split("?")[0].split("@")
    file = name + "-" + version + ".jar"
    path = LIBS / file
    if not path.exists():
        url = "https://repo.maven.apache.org/maven2/" + "/".join([group.replace(".", "/"), name, version, file])
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read()
        if sha256(data).hexdigest() != digest:
            raise ValueError("Dependency integrity check failed for " + name)
        path.write_bytes(data)
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Cached dependency integrity check failed for " + name)
    return path

if __name__ == "__main__":
    LIBS.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(8) as pool:
        libs = sorted(p for p in pool.map(dependency, json.loads((ROOT/"ci/maven-lock.json").read_bytes()).items()) if p)
    classes = OUT / "classes"
    classes.mkdir(exist_ok=True)
    subprocess.run(["java", "-m", "jdk.compiler/com.sun.tools.javac.Main", "-source", "21", "-target", "21",
                    "-cp", os.pathsep.join(map(str, libs)), "-d", str(classes), *sorted((ROOT/"src/main/java").rglob("*.java"))], check=True)
    manifest = b"Manifest-Version: 1.0\r\nMain-Class: lab.faultline.Main\r\n"
    line = ("Class-Path: " + " ".join("lib/"+p.name for p in libs)).encode()
    manifest += line[:69] + b"\r\n"
    for idx in range(69, len(line), 68):
        manifest += b" " + line[idx:idx+68] + b"\r\n"
    with zipfile.ZipFile(OUT/"service.jar", "w", zipfile.ZIP_DEFLATED) as jar:
        jar.writestr("META-INF/MANIFEST.MF", manifest+b"\r\n")
        for root in (classes, ROOT/"src/main/resources"):
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    jar.write(path, path.relative_to(root))
    print("Compiled current service sources with", len(libs), "locked runtime libraries.")
