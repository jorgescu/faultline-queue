"""Build the interactive failure-laboratory dataset.

This module is a pure transformation of GENUINE faultlab artifacts
(`faultlab/results/scenarios.json`, `counterexamples.json`) into the
self-contained dataset the offline interactive observer renders. It adds no
metrics of its own: every panel (worker timelines, lease/outbox/effect state,
fencing tokens, transaction boundaries, retry attempts, injection points,
recovery transitions, invariant violations) is derived from the journal, the
action schedule and the invariant report produced by `python -m faultlab.run`.

Because the source is the deterministic runner output, the dataset is
reproducible for a given seed and labelled `execution_mode: simulation`.
"""

from __future__ import annotations

# Journal kinds that open or commit a database transaction (the outbox intent
# and its acknowledgement). Used to draw transaction boundaries.
TX_OPEN = {"RUNNING"}
TX_COMMIT = {"OUTBOX_COMMITTED", "OUTBOX_REUSED"}

# Journal kinds that are failure-injection points (a fault acted on the job).
INJECTION = {
    "CRASH_WINDOW": "Injected crash: the worker died after the intent committed "
                    "but before the acknowledgement.",
    "LEASE_EXPIRED": "Injected/observed lease expiry: the lease lapsed before the "
                     "acknowledgement reached the queue.",
    "DB_DISCONNECT": "Injected connection loss inside the intent transaction.",
    "DEAD_LETTER": "Retry budget exhausted — the failure path dead-lettered the "
                   "job.",
}

# Journal kinds that mark a recovery transition (the system returning from a
# fault toward a durable outcome).
RECOVERY = {
    "OUTBOX_REUSED": "Recovery: the retry discovered the already-committed "
                     "intent instead of writing a second one.",
    "EFFECT_RECORDED": "Recovery: the recipient recorded the effect for the "
                       "committed intent.",
    "SUCCEEDED": "Recovery complete: the job was acknowledged.",
}

# Worker actor operations that are failure-injection points.
OP_INJECTION = {"crash-before-commit", "crash-after-commit", "stale-ack",
                "stale-publish", "inject-disconnect"}
def _workers_for(actions: list[dict]) -> list[str]:
    """Deterministic worker ordering: first appearance in the action schedule,
    with the simulated clock actor last (it drives waits and reaping)."""
    order: list[str] = []
    for action in actions:
        actor = action["actor"]
        if actor not in order:
            order.append(actor)
    clock_first = [a for a in order if a == "clock"]
    others = [a for a in order if a != "clock"]
    return clock_first + others


def build_scenario_view(name: str, scenario: dict) -> dict:
    """Derive the interactive view for one named scenario from its genuine
    journal, action schedule, summary and invariant report."""
    actions = scenario["actions"]
    summary = scenario["summary"]
    journals = scenario["journals"]
    workers = _workers_for(actions)

    # Per-worker timelines from the action schedule.
    timelines = {w: [a for a in actions if a["actor"] == w] for w in workers}

    # Per-job derived panels.
    jobs = {}
    for job_id, rows in journals.items():
        final = summary[job_id]
        jobs[job_id] = {
            "final": final,
            "injections": [
                {"seq": r["seq"], "at": r["at"], "kind": r["kind"],
                 "token": r["token"], "detail": r["detail"],
                 "note": INJECTION.get(r["kind"], "")}
                for r in rows if r["kind"] in INJECTION],
            "recovery": [
                {"seq": r["seq"], "at": r["at"], "kind": r["kind"],
                 "token": r["token"], "detail": r["detail"],
                 "note": RECOVERY.get(r["kind"], "")}
                for r in rows if r["kind"] in RECOVERY],
            "tx_boundaries": [
                {"seq": r["seq"], "at": r["at"], "kind": r["kind"],
                 "token": r["token"],
                 "boundary": "open" if r["kind"] in TX_OPEN else
                             "commit" if r["kind"] in TX_COMMIT else None}
                for r in rows if r["kind"] in TX_OPEN or r["kind"] in TX_COMMIT],
            "retry_points": [
                {"seq": r["seq"], "at": r["at"], "token": r["token"],
                 "attempt": sum(1 for p in rows[:i] if p["kind"] == "LEASED")}
                for i, r in enumerate(rows) if r["kind"] == "LEASED"],
            "lease_state": [
                {"seq": r["seq"], "at": r["at"], "kind": r["kind"],
                 "token": r["token"]}
                for r in rows if r["kind"] in
                {"LEASED", "HEARTBEAT", "LEASE_EXPIRED", "TIMEOUT"}],
            "outbox_effect_state": [
                {"seq": r["seq"], "at": r["at"], "kind": r["kind"],
                 "token": r["token"]}
                for r in rows if r["kind"] in
                {"OUTBOX_COMMITTED", "OUTBOX_REUSED", "EFFECT_RECORDED",
                 "DUPLICATE_SUPPRESSED"}],
        }

    return {
        "name": name,
        "notes": scenario["notes"],
        "quiesced": scenario["quiesced"],
        "expectations_met": scenario["expectations_met"],
        "workers": workers,
        "timelines": timelines,
        "jobs": jobs,
        "journals": journals,
        "violations": scenario["violations"],
        "injection_points": [
            {"job": a["job"], "actor": a["actor"], "op": a["op"], "t": a["t"],
             "token": a.get("token")}
            for a in actions if a["op"] in OP_INJECTION],
        "recovery_transitions": [
            {"job": a["job"], "actor": a["actor"], "op": a["op"], "t": a["t"],
             "token": a.get("token")}
            for a in actions if a["op"] in {"reap", "retry", "repair"}],
    }


def build_lab(scenarios_doc: dict, counterexamples_doc: dict) -> dict:
    """Assemble the full laboratory dataset from the two genuine artifact
    documents. Returns a self-contained object for the offline observer."""
    scenarios = {
        name: build_scenario_view(name, sc)
        for name, sc in scenarios_doc["scenarios"].items()
    }
    return {
        "execution_mode": scenarios_doc["execution_mode"],
        "guarantee": scenarios_doc["guarantee"],
        "simulation_vs_real": scenarios_doc["simulation_vs_real"],
        "seed": scenarios_doc["seed"],
        "scenarios": scenarios,
        "counterexamples": counterexamples_doc["counterexamples"],
        "scenario_order": list(scenarios.keys()),
    }


def build_html(lab: dict, template: str) -> str:
    """Embed the dataset into the offline HTML
    template. The result is a single self-contained file (no server, no CDN)."""
    import json as _json

    def script_safe(obj) -> str:
        # Escape "<" so an embedded "</script>" cannot break out of the inline
        # script element. JSON itself needs no other HTML escaping.
        return _json.dumps(obj).replace("<", "\\u003c")

    html = template
    html = html.replace("/*__LAB_DATA__*/", script_safe(lab))
    return html
