"""Deterministic experiment runner for the faultlab failure laboratory.

Usage (from the faultline-queue root):
    python -m faultlab.run --seed 20261206 --trials 50 [--out faultlab/results]

Every artifact is a pure function of the seed: the same seed reproduces
byte-identical journals, action traces, invariant reports and envelopes.
Outputs carry execution_mode="simulation" and never claim exactly-once
delivery (the guarantee is at-least-once execution with effect de-duplication).

The runner exits non-zero if any named scenario misses its expectation, any
interleaving violates an invariant, or any counterexample fails to be
detected — so it doubles as the laboratory's acceptance gate.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from . import scenarios as sc
from .counterexamples import run_counterexamples
from .export_envelope import build_scenario_envelopes
from .invariants import check_queue, is_quiesced

GUARANTEE = ("at-least-once execution with effect de-duplication (one durable "
             "intent and one recorded effect per job); NOT exactly-once "
             "delivery — a worker may execute a job more than once")


def git_revision(repo: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "0" * 40  # honest placeholder when git is unavailable


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True,
                               ensure_ascii=True) + "\n", encoding="utf-8")


def check_expectations(result) -> list[str]:
    """Compare the scenario's asserted outcomes against the actual queue."""
    problems = []
    summary = result.summary()
    for job_id, exp in result.expectations.items():
        actual = summary.get(job_id, {})
        for key in ("state", "attempt", "outbox", "effects"):
            if key in exp and actual.get(key) != exp[key]:
                problems.append(
                    f"{job_id}.{key}: expected {exp[key]!r}, got {actual.get(key)!r}")
    return problems
def golden_skeleton(result) -> dict:
    """Frozen regression skeleton for a named scenario: the journal kind and
    token sequence plus the final counters. Deterministic for a given seed."""
    summary = result.summary()
    jobs = result.journals()
    per_job = {}
    for job_id in sorted(jobs):
        rows = jobs[job_id]
        per_job[job_id] = {
            "kinds": [r["kind"] for r in rows],
            "tokens": [r["token"] for r in rows],
            "final": summary[job_id],
        }
    return {"name": result.name, "seed": result.seed, "jobs": per_job}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="faultlab", description="Deterministic fault-injection laboratory")
    parser.add_argument("--seed", type=int, default=20261206)
    parser.add_argument("--trials", type=int, default=50,
                        help="seeded interleaving trials (FLT-2 style)")
    parser.add_argument("--out", type=Path,
                        default=Path(__file__).resolve().parent / "results")
    parser.add_argument("--revision", default=None,
                        help="git revision stamped into envelopes (default HEAD)")
    args = parser.parse_args(argv)

    repo = Path(__file__).resolve().parents[1]
    revision = args.revision or git_revision(repo)
    out: Path = args.out
    failures: list[str] = []

    # -- named scenarios ---------------------------------------------------
    named = sc.run_named_scenarios(args.seed)
    scenario_report = {}
    golden = {}
    for name, result in named.items():
        violations = [v.to_dict() for v in check_queue(result.queue)]
        problems = check_expectations(result)
        quiesced = is_quiesced(result.queue)
        ok = not violations and not problems and quiesced
        if not ok:
            failures.append(f"scenario {name}: violations={len(violations)} "
                            f"problems={problems} quiesced={quiesced}")
        scenario_report[name] = {
            "expectations_met": not problems,
            "quiesced": quiesced,
            "violations": violations,
            "expectation_problems": problems,
            "summary": result.summary(),
            "journals": result.journals(),
            "actions": result.actions,
            "notes": result.notes,
        }
        golden[name] = golden_skeleton(result)
        for env in build_scenario_envelopes(result, revision):
            write_json(out / "envelopes" / f"{name}.json", env)

    # -- seeded interleavings ----------------------------------------------
    interleaving_trials = sc.run_interleavings(args.seed, args.trials)
    trial_reports = []
    totals = {"jobs": 0, "succeeded": 0, "dead_lettered": 0, "cancelled": 0,
              "effects": 0, "outbox": 0}
    for trial in interleaving_trials:
        violations = [v.to_dict() for v in check_queue(trial.queue)]
        if violations:
            failures.append(f"interleaving seed {trial.seed}: "
                            f"{len(violations)} violations")
        s = trial.summary()
        totals["jobs"] += len(s)
        for row in s.values():
            if row["state"] == "SUCCEEDED":
                totals["succeeded"] += 1
            elif row["state"] == "DEAD_LETTER":
                totals["dead_lettered"] += 1
            elif row["state"] == "CANCELLED":
                totals["cancelled"] += 1
            totals["effects"] += row["effects"]
            totals["outbox"] += row["outbox"]
        trial_reports.append({
            "seed": trial.seed, "summary": s, "violations": violations,
            "actions_count": len(trial.actions), "notes": trial.notes,
        })

    # -- counterexample detection power ------------------------------------
    counter = run_counterexamples(args.seed)
    for name, rep in counter.items():
        det = rep["detection"]
        if not det["correct_clean"]:
            failures.append(f"counterexample {name}: correct model NOT clean")
        if not det["broken_detected"]:
            failures.append(f"counterexample {name}: broken model NOT detected "
                            f"(expected {rep['expected_violation_families']})")
    # -- write artifacts ----------------------------------------------------
    write_json(out / "scenarios.json", {
        "execution_mode": "simulation", "seed": args.seed,
        "guarantee": GUARANTEE,
        "simulation_vs_real": ("Deterministic model of V001__queue.sql + "
                               "Worker.java; native Java/PostgreSQL execution "
                               "(tests/integration.py) is the authoritative "
                               "path and is BLOCKED without Java 21/Maven/"
                               "PostgreSQL/Docker."),
        "scenarios": scenario_report,
    })
    write_json(out / "interleavings.json", {
        "execution_mode": "simulation", "seed": args.seed,
        "trials": args.trials, "guarantee": GUARANTEE,
        "trials_with_violations": sum(1 for t in trial_reports if t["violations"]),
        "totals": totals, "per_trial": trial_reports,
    })
    write_json(out / "counterexamples.json", {
        "execution_mode": "simulation", "seed": args.seed,
        "purpose": ("Detection-power proof: the same schedule drives the "
                    "correct model (must stay clean) and a deliberately broken "
                    "model (must be caught)."),
        "counterexamples": counter,
    })
    fixtures = out.parent / "fixtures"
    for name, skel in golden.items():
        write_json(fixtures / "golden" / f"{name}.json", skel)
    from .counterexamples import COUNTEREXAMPLES
    for name, (_scenario, broken, expected) in COUNTEREXAMPLES.items():
        write_json(fixtures / "counterexamples" / f"{name}.json", {
            "scenario": name,
            "broken_model": broken.__name__,
            "expected_violation_families": sorted(expected),
            "correct_model_must_be_clean": True,
            "note": ("Failing counterexample preserved as a regression "
                     "fixture: the broken model must trip these invariant "
                     "families; the correct model must not."),
        })

    # -- summary ------------------------------------------------------------
    print(f"faultlab simulation run | seed={args.seed} trials={args.trials} "
          f"revision={revision[:12]}")
    print(f"named scenarios: {len(named)} | failures: {len(failures)}")
    print(f"interleavings: {args.trials} trials, "
          f"{sum(1 for t in trial_reports if t['violations'])} with violations")
    print(f"totals: {json.dumps(totals, sort_keys=True)}")
    print(f"counterexamples detected: "
          f"{sum(1 for r in counter.values() if r['detection']['broken_detected'])}"
          f"/{len(counter)}")
    if failures:
        print("FAILURES:")
        for f in failures:
            print("  -", f)
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
