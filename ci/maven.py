"""Run Maven from the pinned Apache binary distribution in an isolated directory."""
from pathlib import Path
import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

VERSION = "3.9.9"
SHA512 = "a555254d6b53d267965a3404ecb14e53c3827c09c3b94b5678835887ab404556bfaf78dcfe03ba76fa2508649dca8531c74bca4d5846513522404d48e8c4ac8b"
URL = f"https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/{VERSION}/apache-maven-{VERSION}-bin.tar.gz"
if "MAVEN_ARCHIVE" in os.environ:
    archive = Path(os.environ["MAVEN_ARCHIVE"]).read_bytes()
else:
    with urllib.request.urlopen(URL, timeout=90) as response:
        archive = response.read()
if hashlib.sha512(archive).hexdigest() != SHA512:
    raise SystemExit("Maven archive integrity check failed.")
with tempfile.TemporaryDirectory() as work:
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(work, filter="data")
    binary = Path(work) / f"apache-maven-{VERSION}" / "bin/mvn"
    sys.exit(subprocess.call([str(binary), *sys.argv[1:]]))
