"""Faultlab laboratory tests — standalone, zero third-party dependencies.

Run directly:  python tests/faultlab_test.py
Or under pytest (if available):  python -m pytest tests/faultlab_test.py

These tests check that:
* every named scenario reaches its documented terminal state with zero
  invariant violations;
* the committed golden fixtures are reproduced exactly (regression lock);
* the broken counterexample models are detected (detection power);
* the schedule is deterministic for a given seed;
* submission idempotency and the 409 conflict behave as documented.

Envelope/trace-envelope/1 conformance is verified separately by the Node
contract test (faultlab/test/envelope.test.mjs), which uses the shared validator.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from faultlab import scenarios as sc  # noqa: E402
from faultlab.counterexamples import run_counterexamples  # noqa: E402
from faultlab.export_envelope import build_scenario_envelopes  # noqa: E402
from faultlab.invariants import check_queue, is_quiesced  # noqa: E402
from faultlab.model import Conflict, Clock, Queue  # noqa: E402

SEED = 20261206
FIXTURES = ROOT / "faultlab" / "fixtures"


# ---------------------------------------------------------------------------
# Model-level guarantees
# ---------------------------------------------------------------------------

def test_submission_idempotency_and_conflict():
    clock = Clock()
    q = Queue(clock)
    payload = {"message": "same", "fault": "none"}
    job, created = q.enqueue("c", "k", dict(payload), "corr-1")
    assert created
    again, created2 = q.enqueue("c", "k", dict(payload), "corr-1")
    assert not created2 and again.id == job.id, "equal replay must reuse the job"
    try:
        q.enqueue("c", "k", {"message": "different"}, "corr-1")
    except Conflict:
        pass
    else:
        raise AssertionError("a different payload under one key must 409")
    # Client scoping: the same key under another client is a distinct job.
    other, created3 = q.enqueue("d", "k", dict(payload), "corr-2")
    assert created3 and other.id != job.id


def test_envelope_shape_is_complete():
    result = sc.crash_after_commit_before_ack(SEED)
    envelopes = build_scenario_envelopes(result, "0" * 40)
    assert len(envelopes) == 1
    env = envelopes[0]
    for key in ("schema", "source", "execution", "clock", "events", "summary",
                "validation"):
        assert key in env, f"envelope missing {key}"
    assert env["schema"] == "trace-envelope/1"
    assert env["source"]["instrument"] == "faultline"
    assert env["execution"]["kind"] == "simulation"
    assert env["execution"]["detail"]["simulated"] is True
    assert len(env["events"]) >= 1
    for event in env["events"]:
        assert "sequence" in event["clock"]
        assert event["payload"]["token"] >= 0
# ---------------------------------------------------------------------------
# Scenario-level guarantees
# ---------------------------------------------------------------------------

def test_named_scenarios_reach_documented_outcomes():
    for name, result in sc.run_named_scenarios(SEED).items():
        violations = check_queue(result.queue)
        problems = []
        summary = result.summary()
        for job_id, exp in result.expectations.items():
            actual = summary.get(job_id, {})
            for key in ("state", "attempt", "outbox", "effects"):
                if key in exp and actual.get(key) != exp[key]:
                    problems.append(f"{job_id}.{key}={actual.get(key)}!={exp[key]}")
        assert not violations, f"{name}: invariant violations {violations}"
        assert not problems, f"{name}: expectation mismatch {problems}"
        assert is_quiesced(result.queue), f"{name}: not quiesced"


def test_golden_fixtures_are_reproduced():
    # Regression lock: the committed skeletons must match a fresh run.
    for path in sorted((FIXTURES / "golden").glob("*.json")):
        fixture = json.loads(path.read_text(encoding="utf-8"))
        name = fixture["name"]
        seed = fixture["seed"]
        result = sc.NAMED_SCENARIOS[name](seed)
        summary = result.summary()
        journals = result.journals()
        for job_id, expected in fixture["jobs"].items():
            rows = journals[job_id]
            assert [r["kind"] for r in rows] == expected["kinds"], \
                f"{name}/{job_id}: journal kinds drifted"
            assert [r["token"] for r in rows] == expected["tokens"], \
                f"{name}/{job_id}: journal tokens drifted"
            for key, value in expected["final"].items():
                assert summary[job_id][key] == value, \
                    f"{name}/{job_id}: final.{key} drifted"


def test_counterexamples_are_detected():
    report = run_counterexamples(SEED)
    assert report, "no counterexamples defined"
    for name, rep in report.items():
        det = rep["detection"]
        assert det["correct_clean"], f"{name}: correct model produced violations"
        assert det["broken_detected"], \
            f"{name}: broken model not detected (families {det['broken_families']})"


def test_schedule_is_deterministic():
    first = sc.interleaving_trial(SEED)
    second = sc.interleaving_trial(SEED)
    assert json.dumps(first.summary(), sort_keys=True) == \
        json.dumps(second.summary(), sort_keys=True)
    assert [r["kind"] for r in first.queue.journal.rows] == \
        [r["kind"] for r in second.queue.journal.rows]
    assert json.dumps(first.actions, sort_keys=True) == \
        json.dumps(second.actions, sort_keys=True)


def test_interleavings_preserve_invariants():
    for trial in sc.run_interleavings(SEED, 50):
        violations = check_queue(trial.queue)
        assert not violations, f"seed {trial.seed}: {violations}"
        assert is_quiesced(trial.queue), f"seed {trial.seed}: not quiesced"


# ---------------------------------------------------------------------------
# Standalone runner (also importable by pytest)
# ---------------------------------------------------------------------------

def _all_tests():
    return [(name, fn) for name, fn in sorted(globals().items())
            if name.startswith("test_") and callable(fn)]


def main() -> int:
    failures = 0
    tests = _all_tests()
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"ERROR {name}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
