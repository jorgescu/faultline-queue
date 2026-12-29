"""Map simulated journals to trace-envelope/1 for the shared viewer.

The contract test in faultlab/test validates each export against the schema.
The native adapter continues to handle recorded evidence separately.

execution.kind is "simulation" and execution.detail carries
simulated=true plus the seed. No wall-clock timestamp is invented — the
event clock carries only the append-only attempts-journal sequence, and the
logical millisecond offset is preserved per event in payload.sim_ms.
"""

from __future__ import annotations

ENVELOPE = "trace-envelope/1"
ADAPTER = "faultlab/simulation@1.0.0"
MAPPER = "faultlab/export_envelope@1.0.0"

# Mirrors adapters/trace-v1/index.ts labels (canonical human labels).
LABELS = {
    "QUEUED": "Job entered the queue", "LEASED": "Worker acquired a lease",
    "RUNNING": "Attempt started", "HEARTBEAT": "Worker renewed its lease",
    "OUTBOX_COMMITTED": "One intent committed",
    "CRASH_WINDOW": "Post-commit crash window entered",
    "LEASE_EXPIRED": "Lease expired before acknowledgement",
    "RETRY_WAIT": "Retry scheduled", "EFFECT_RECORDED": "Sink recorded the effect",
    "OUTBOX_REUSED": "Retry found the existing intent", "SUCCEEDED": "Job acknowledged",
    "DUPLICATE_SUPPRESSED": "Sink suppressed a duplicate effect",
    "DEAD_LETTER": "Retry budget exhausted; job dead-lettered",
    "TIMEOUT": "Worker stopped renewing its lease",
    "DB_DISCONNECT": "Injected connection loss inside the intent transaction",
    "REQUEUED": "Job re-queued for another cycle",
    "CANCELLED": "Producer cancelled before durable intent",
}

# Mirrors adapters/trace-v1/index.ts SEMANTICS (payload.semantic + extras).
SEMANTICS = {
    "QUEUED": {"semantic": "submission"},
    "LEASED": {"semantic": "lease-acquired", "fence": "lease_version"},
    "RUNNING": {"semantic": "attempt-started"},
    "HEARTBEAT": {"semantic": "lease-renewed"},
    "OUTBOX_COMMITTED": {"semantic": "intent-committed", "boundary": "transaction"},
    "OUTBOX_REUSED": {"semantic": "intent-reused", "boundary": "transaction"},
    "CRASH_WINDOW": {"semantic": "crash-window"},
    "LEASE_EXPIRED": {"semantic": "lease-expired"},
    "RETRY_WAIT": {"semantic": "retry-scheduled"},
    "EFFECT_RECORDED": {"semantic": "effect-recorded", "effect": "synthetic_notification"},
    "DUPLICATE_SUPPRESSED": {"semantic": "effect-suppressed", "effect": "synthetic_notification"},
    "SUCCEEDED": {"semantic": "acknowledged"},
    "DEAD_LETTER": {"semantic": "dead-lettered"},
    "TIMEOUT": {"semantic": "lease-renewal-stopped"},
    "DB_DISCONNECT": {"semantic": "connection-lost"},
    "REQUEUED": {"semantic": "requeued"},
    "CANCELLED": {"semantic": "cancelled"},
}

# Mirrors adapters/trace-v1/index.ts TARGET: kinds that move the job state.
TARGET = {
    "QUEUED": "QUEUED", "REQUEUED": "QUEUED", "CANCELLED": "CANCELLED",
    "LEASED": "LEASED", "RUNNING": "RUNNING", "SUCCEEDED": "SUCCEEDED",
    "RETRY_WAIT": "RETRY_WAIT", "DEAD_LETTER": "DEAD_LETTER",
}

# Kinds whose occurrence is a domain deadline/expectation failure (status
# "violated"); every other recorded journal row is a fact ("observed").
VIOLATED = {"LEASE_EXPIRED"}

# Causal anchors: for each kind, the earlier kinds it is causally tied to.
# causal_parent resolves to the most recent earlier event whose kind is an
# anchor; failing that, the immediately preceding event; failing that, none.
# Only strictly earlier events are ever referenced, so cycles and
# self-references are impossible by construction (trace-envelope/1
# causal-integrity invariant).
CAUSAL_ANCHORS = {
    "LEASED": {"QUEUED", "RETRY_WAIT", "REQUEUED"},
    "RUNNING": {"LEASED"},
    "HEARTBEAT": {"RUNNING", "LEASED"},
    "OUTBOX_COMMITTED": {"RUNNING"},
    "OUTBOX_REUSED": {"OUTBOX_COMMITTED"},
    "CRASH_WINDOW": {"OUTBOX_COMMITTED", "RUNNING"},
    "LEASE_EXPIRED": {"RUNNING", "HEARTBEAT", "LEASED"},
    "RETRY_WAIT": {"LEASE_EXPIRED", "RUNNING"},
    "TIMEOUT": {"RUNNING"},
    "DB_DISCONNECT": {"RUNNING"},
    "EFFECT_RECORDED": {"OUTBOX_COMMITTED", "OUTBOX_REUSED"},
    "DUPLICATE_SUPPRESSED": {"OUTBOX_COMMITTED", "OUTBOX_REUSED", "EFFECT_RECORDED"},
    "SUCCEEDED": {"OUTBOX_REUSED", "OUTBOX_COMMITTED"},
    "DEAD_LETTER": {"RETRY_WAIT", "RUNNING"},
    "REQUEUED": {"DEAD_LETTER"},
    "CANCELLED": {"QUEUED", "RETRY_WAIT"},
}
def _causal_parent(kind: str, index: int, kinds: list[str]) -> str | None:
    """Resolve causal_parent to an earlier event id (e' + index). Anchors are
    searched most-recent-first; the immediately preceding event is the
    fallback. Only indices < index are considered, so the reference is always
    strictly causally prior."""
    anchors = CAUSAL_ANCHORS.get(kind, set())
    for j in range(index - 1, -1, -1):
        if kinds[j] in anchors:
            return f"e{j}"
    if index - 1 >= 0:
        return f"e{index - 1}"
    return None


def map_job_journal(rows: list[dict], *, job_id: str, scenario: str, seed: int,
                    revision: str, fault: str, final: dict) -> dict:
    """Map one job's attempts-journal rows to a trace-envelope/1 document.

    rows must be the journal records for this job in seq order. The document
    conforms to envelope.schema.json and satisfies the semantic invariants
    enforced by envelope-validate.mjs validateEnvelope().
    """
    if not rows:
        raise ValueError("Journal record is empty")
    kinds = [r["kind"] for r in rows]
    events = []
    state = None  # job state tracked for state-transition emission
    for index, row in enumerate(rows):
        kind = row["kind"]
        if kind not in LABELS:
            raise ValueError("Unknown journal kind " + kind)
        token = row["token"]
        seq = row["seq"]
        if token < 0:
            raise ValueError("Fencing token must be non-negative")
        semantic = SEMANTICS[kind]
        payload = {"token": token, "sim_ms": row.get("at", 0)}
        for key, value in semantic.items():
            if key != "semantic":
                payload[key] = value
        payload["semantic"] = semantic["semantic"]
        target = TARGET.get(kind)
        transition = None
        if target is not None and target != state:
            transition = {"from": state, "to": target}
        if target is not None:
            state = target
        parent = _causal_parent(kind, index, kinds)
        event = {
            "id": f"e{index}",
            "order": index,
            "source_id": "faultline",
            "type": kind,
            "clock": {"domain": "database", "sequence": seq},
            "status": "violated" if kind in VIOLATED else "observed",
            **({"state": transition} if transition else {}),
            # causal_parent is optional in the contract: omit it entirely when
            # there is no causal prior (a null value would fail validation).
            **({"causal_parent": parent} if parent is not None else {}),
            "payload": payload,
            "provenance": {"journal": "attempts", "journal_seq": seq,
                           "execution_mode": "simulation"},
            "evidence_ref": index,
            "label": LABELS[kind] + " · token " + str(token),
        }
        events.append(event)
    last_seq = rows[-1]["seq"]
    return {
        "schema": ENVELOPE,
        "source": {
            "instrument": "faultline",
            "revision": revision,
            "adapter": ADAPTER,
        },
        "execution": {
            "id": f"faultlab:{scenario}/seed{seed}/{job_id}",
            "kind": "simulation",
            "detail": {
                "scenario": scenario,
                "seed": seed,
                "job_id": job_id,
                "fault": fault,
                "state": final["state"],
                "simulated": True,
                "attempts": final["attempt"],
                "outbox": final["outbox"],
                "effects": final["effects"],
            },
        },
        "clock": {
            "domain": "database",
            "semantics": ("Deterministic faultlab simulation clock. The event "
                          "clock carries only the append-only attempts-journal "
                          "sequence; no wall-clock time is claimed. Logical "
                          "millisecond offsets are preserved per event in "
                          "payload.sim_ms."),
            "unit": "journal-seq",
        },
        "events": events,
        "summary": {
            "scenario": scenario,
            "fault": fault,
            "state": final["state"],
            "attempt": final["attempt"],
            "max_attempts": final["max_attempts"],
            "token": final["token"],
            "outbox": final["outbox"],
            "effects": final["effects"],
            "repaired": final["repaired"],
            "seed": seed,
        },
        "validation": {
            "schema": ENVELOPE,
            "status": "valid",
            "mapper": MAPPER,
            "evidence": ("faultlab deterministic simulation journal for "
                         f"scenario {scenario} (seed {seed}); native "
                         "Java/PostgreSQL evidence lives in "
                         "docs/case-studies/faultline-evidence/run.json"),
        },
    }
def build_scenario_envelopes(result, revision: str) -> list[dict]:
    """One trace-envelope/1 document per job in a scenario result."""
    summary = result.summary()
    journals = result.journals()
    envelopes = []
    for job_id in sorted(journals):
        rows = journals[job_id]
        if not rows:
            continue
        fault = result.queue.jobs[job_id].request.get("fault", "none")
        envelopes.append(map_job_journal(
            rows, job_id=job_id, scenario=result.name, seed=result.seed,
            revision=revision, fault=fault, final=summary[job_id],
        ))
    return envelopes
