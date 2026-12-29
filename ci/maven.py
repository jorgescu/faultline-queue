"""Run Maven from the pinned Apache binary distribution in an isolated directory."""
from pathlib import Path
import hashlib
import http.client
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request

VERSION = "3.9.9"
SHA512 = "a555254d6b53d267965a3404ecb14e53c3827c09c3b94b5678835887ab404556bfaf78dcfe03ba76fa2508649dca8531c74bca4d5846513522404d48e8c4ac8b"
FILENAME = f"apache-maven-{VERSION}-bin.tar.gz"
CENTRAL = f"https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/{VERSION}/{FILENAME}"
ARCHIVE = f"https://archive.apache.org/dist/maven/maven-3/{VERSION}/binaries/{FILENAME}"


def download(url):
    with urllib.request.urlopen(url, timeout=90) as response:
        return response.read()


if "MAVEN_ARCHIVE" in os.environ:
    archive = Path(os.environ["MAVEN_ARCHIVE"]).read_bytes()
else:
    try:
        archive = download(CENTRAL)
    except urllib.error.HTTPError as error:
        if error.code not in (404, 408, 429) and not 500 <= error.code < 600:
            raise
        print(f"Maven Central returned HTTP {error.code}, trying Apache Archive.", file=sys.stderr)
        archive = download(ARCHIVE)
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
        print("Maven Central download interrupted, trying Apache Archive.", file=sys.stderr)
        archive = download(ARCHIVE)
if hashlib.sha512(archive).hexdigest() != SHA512:
    raise SystemExit("Maven archive integrity check failed.")
with tempfile.TemporaryDirectory() as work:
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(work, filter="data")
    binary = Path(work) / f"apache-maven-{VERSION}" / "bin/mvn"
    sys.exit(subprocess.call([str(binary), *sys.argv[1:]]))
