"""Read the committed native integration record and check the crash/retry outcome."""
from pathlib import Path
import json

RECORD = Path(__file__).resolve().parents[1] / "docs/case-studies/faultline-evidence/run.json"
CASE = "crash_after_commit_before_ack"


def main():
    job = json.loads(RECORD.read_text())["native_scenarios"][CASE]
    events = job["events"]
    commits = [event for event in events if event["kind"] == "OUTBOX_COMMITTED"]
    retries = [event for event in events if event["kind"] == "OUTBOX_REUSED"]
    effects = [event for event in events if event["kind"] == "EFFECT_RECORDED"]
    if len(commits) != 1 or len(retries) != 1 or len(effects) != 1:
        raise ValueError("Expected one committed intent, one reuse and one recorded effect")
    if commits[0]["seq"] >= retries[0]["seq"] or commits[0]["token"] >= retries[0]["token"]:
        raise ValueError("Expected intent reuse after a fenced takeover")
    if (job["state"], job["attempt"], job["outbox"], job["effects"]) != ("SUCCEEDED", 2, 1, 1):
        raise ValueError("Final database counters disagree with the recorded outcome")
    print(f"Recorded Java/PostgreSQL run | {CASE}")
    for event in events:
        print(f'{event["seq"]:>3}  {event["kind"]:<18} token={event["token"]}')
    print(f'{job["state"]} | attempts={job["attempt"]} | outbox={job["outbox"]} | effects={job["effects"]}')


if __name__ == "__main__":
    main()
