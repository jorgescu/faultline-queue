#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .ci-output
case "${1:-core}" in
  core)
    python -m pip install --require-hashes -r ci/requirements.txt
    python ci/maven.py -B -ntp verify
    python ci/maven.py -B -ntp org.cyclonedx:cyclonedx-maven-plugin:2.9.1:makeAggregateBom -DincludeTestScope=true
    ;;
  integration)
    trap 'docker compose down' EXIT
    python scripts/configure.py
    docker compose up --wait --build
    python scripts/demo.py crash_after_commit_before_ack
    ;;
  *) echo "Unknown verification lane" >&2; exit 64 ;;
esac
