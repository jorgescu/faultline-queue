// envelope-validate.mjs — digest-identical copy shared by the chronos-lab,
// faultline-queue and agent-trace-lab trace-v1 adapters.
// Zero-dependency validator for the trace-envelope/1 JSON Schema subset used by
// envelope.schema.json. Supported keywords: $ref (local "#/..." only), type,
// required, properties, additionalProperties, enum, const, items, minLength,
// minimum, maximum, pattern. This is deliberately small: it exists so the executable
// contract tests can validate mapper output against the canonical schema text
// without pulling a JSON Schema library (zero-new-dependency rule).
// The semantic layer at the end of this file
// (validateSemantics / assertSemanticsValid) enforces the trace invariants the
// structural subset cannot express; they are documented machine-readably in
// envelope.schema.json (x-semantic-invariants).
// The JSON-data layer (validateJsonData) and the unified entry
// point (validateEnvelope / assertEnvelopeValid) close the final
// input-validation defects: non-finite numbers in free-form payloads, unsafe
// integer clock counters and inherited mandatory properties. Data-side checks
// now consider own properties only.
function typeOf(value) {
  if (value === null) return "null";
  if (Array.isArray(value)) return "array";
  if (typeof value === "number") return Number.isInteger(value) ? "integer" : "number";
  return typeof value; // "string" | "boolean" | "object" | ...
}

function matchesType(value, type) {
  const actual = typeOf(value);
  if (type === "number") return actual === "number" || actual === "integer";
  return actual === type;
}

function resolve(root, schema) {
  let current = schema;
  const seen = new Set();
  while (current && typeof current.$ref === "string") {
    if (seen.has(current.$ref)) throw Error("Recursive $ref is not supported: " + current.$ref);
    seen.add(current.$ref);
    if (!current.$ref.startsWith("#/")) throw Error("Only local $ref is supported: " + current.$ref);
    let node = root;
    for (const part of current.$ref.slice(2).split("/")) {
      node = node?.[part.replace(/~1/g, "/").replace(/~0/g, "~")];
      if (node === undefined) throw Error("Unresolvable $ref: " + current.$ref);
    }
    current = node;
  }
  return current;
}

function validateNode(root, schema, value, path, errors) {
  const node = resolve(root, schema);
  if (node === undefined) return;
  if ("const" in node && value !== node.const)
    errors.push(`${path}: expected const ${JSON.stringify(node.const)}, got ${JSON.stringify(value)}`);
  if ("enum" in node && !node.enum.some((entry) => entry === value))
    errors.push(`${path}: ${JSON.stringify(value)} is not one of ${JSON.stringify(node.enum)}`);
  if ("type" in node) {
    const types = Array.isArray(node.type) ? node.type : [node.type];
    if (!types.some((t) => matchesType(value, t))) {
      errors.push(`${path}: expected type ${types.join("|")}, got ${typeOf(value)}`);
      return;
    }
  }
  if (typeof value === "string" && "minLength" in node && value.length < node.minLength)
    errors.push(`${path}: shorter than minLength ${node.minLength}`);
  if (typeof value === "number" && "minimum" in node && value < node.minimum)
    errors.push(`${path}: below minimum ${node.minimum}`);
  if (typeof value === "number" && "maximum" in node && value > node.maximum)
    errors.push(`${path}: above maximum ${node.maximum}`);
  if (typeof value === "string" && "pattern" in node && !new RegExp(node.pattern).test(value))
    errors.push(`${path}: does not match pattern ${node.pattern}`);
  if (typeOf(value) === "object") {
    for (const key of node.required ?? [])
      if (!Object.hasOwn(value, key)) errors.push(`${path}: missing required property "${key}"`);
    const props = node.properties ?? {};
    for (const [key, sub] of Object.entries(props))
      if (Object.hasOwn(value, key)) validateNode(root, sub, value[key], `${path}/${key}`, errors);
    if (node.additionalProperties === false)
      for (const key of Object.keys(value))
        if (!Object.hasOwn(props, key)) errors.push(`${path}: unexpected property "${key}"`);
  }
  if (typeOf(value) === "array" && node.items)
    value.forEach((item, index) => validateNode(root, node.items, item, `${path}/${index}`, errors));
}

/** Validate a document against a JSON Schema subset. Returns an array of error strings (empty when valid). */
export function validate(schema, document) {
  const errors = [];
  validateNode(schema, schema, document, "", errors);
  return errors;
}

/** Validate or throw with every collected error listed. */
export function assertValid(schema, document, context = "envelope") {
  const errors = validate(schema, document);
  if (errors.length) throw Error(`${context} failed trace-envelope/1 validation:\n- ` + errors.join("\n- "));
  return document;
}
// ---------------------------------------------------------------------------
// Semantic layer. The structural subset
// above checks shape; this layer checks the trace semantics that JSON Schema
// cannot express in the supported subset: cross-field and cross-record rules.
// The invariants are instrument-agnostic by design: they check compatibility
// between the envelope's own claims and never translate between the three
// vocabularies or clocks. Documented machine-readably in envelope.schema.json
// (x-semantic-invariants).
// ---------------------------------------------------------------------------

// Instrument to clock domain: each instrument has exactly one, never
// conflated with the others.
const INSTRUMENT_DOMAIN = { chronos: "scheduler", faultline: "database", agent: "agent" };
// Exactly one time representation per domain: logical ticks (scheduler),
// database journal sequence plus optional wall-clock timestamp (database),
// execution step (agent). A foreign time field is an incompatible clock.
const CLOCK_SHAPE = {
  scheduler: { counter: "tick", required: ["tick"], allowed: ["domain", "tick"] },
  database: { counter: "sequence", required: ["sequence"], allowed: ["domain", "sequence", "timestamp"] },
  agent: { counter: "step", required: ["step"], allowed: ["domain", "step"] },
};
// A source revision is the full git SHA-1 the adapter was verified against.
const REVISION_SHA1 = /^[0-9a-f]{40}$/;
// Fixed-structure key allowlists for unexpected-property rejection. The
// domain free-form regions (payload, provenance, summary, execution detail)
// are deliberately not listed: they stay open by contract.
const FIXED_KEYS = {
  envelope: ["schema", "source", "execution", "clock", "events", "summary", "validation"],
  source: ["instrument", "revision", "adapter"],
  execution: ["id", "kind", "detail"],
  clock: ["domain", "semantics", "unit"],
  validation: ["schema", "status", "mapper", "evidence"],
  event: ["id", "order", "source_id", "type", "clock", "status", "state", "causal_parent", "payload", "provenance", "evidence_ref", "label"],
  state: ["from", "to"],
};

function unexpectedKeys(object, allowed, path, errors) {
  for (const key of Object.keys(object))
    if (!allowed.includes(key))
      errors.push(`${path}: unexpected property "${key}"`);
}

/**
 * Semantic validation of a trace-envelope/1 document.
 * Returns an array of error strings (empty when the trace is semantically
 * valid). Complements validate(): run both for full contract validation.
 */
export function validateSemantics(envelope) {
  const errors = [];
  if (envelope === null || typeof envelope !== "object" || Array.isArray(envelope))
    return ["envelope: expected an object"];
  const events = envelope.events;
  if (!Array.isArray(events)) return ["events: expected an array"];

  // A trace envelope must carry evidence: an empty event list is not a trace.
  if (events.length === 0)
    errors.push("events: a trace envelope must carry at least one event");

  const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const source = isObject(envelope.source) ? envelope.source : {};
  const envelopeClock = isObject(envelope.clock) ? envelope.clock : {};
  const instrument = source.instrument;
  const domain = envelopeClock.domain;

  // Unexpected properties at the fixed-structure levels.
  unexpectedKeys(envelope, FIXED_KEYS.envelope, "envelope", errors);
  if (isObject(envelope.source)) unexpectedKeys(envelope.source, FIXED_KEYS.source, "source", errors);
  if (isObject(envelope.execution)) unexpectedKeys(envelope.execution, FIXED_KEYS.execution, "execution", errors);
  if (isObject(envelope.clock)) unexpectedKeys(envelope.clock, FIXED_KEYS.clock, "clock", errors);
  if (isObject(envelope.validation)) unexpectedKeys(envelope.validation, FIXED_KEYS.validation, "validation", errors);

  // source.revision must be the full 40-character lowercase-hex git SHA-1.
  if (!REVISION_SHA1.test(typeof source.revision === "string" ? source.revision : ""))
    errors.push(`source.revision: ${JSON.stringify(source.revision ?? null)} is not a full 40-character lowercase-hex git revision`);

  // The envelope clock domain must match the source instrument.
  if (instrument !== undefined && domain !== undefined &&
      INSTRUMENT_DOMAIN[instrument] !== undefined && INSTRUMENT_DOMAIN[instrument] !== domain)
    errors.push(`clock.domain: "${domain}" is incompatible with source instrument "${instrument}" (expected "${INSTRUMENT_DOMAIN[instrument]}")`);

  // Unique event ids, mapped to their canonical position.
  const position = new Map();
  events.forEach((event, index) => {
    if (!isObject(event)) {
      errors.push(`events/${index}: expected an object`);
      return;
    }
    if (typeof event.id === "string") {
      if (position.has(event.id))
        errors.push(`events/${index}: duplicate event id "${event.id}" (first seen at events/${position.get(event.id)})`);
      else position.set(event.id, index);
    }
  });  // Canonical ordering, clock compatibility and per-event fixed levels.
  const previous = new Map(); // domain -> last counter value in canonical order
  events.forEach((event, index) => {
    if (!isObject(event)) return;
    unexpectedKeys(event, FIXED_KEYS.event, `events/${index}`, errors);
    // order, when present, is the canonical array position.
    if (Object.hasOwn(event, "order") && event.order !== index)
      errors.push(`events/${index}: order ${JSON.stringify(event.order)} does not match its canonical position ${index}`);
    // source_id must agree with the source instrument.
    if (instrument !== undefined && event.source_id !== undefined && event.source_id !== instrument)
      errors.push(`events/${index}: source_id "${event.source_id}" is incompatible with source instrument "${instrument}"`);
    if (isObject(event.state)) unexpectedKeys(event.state, FIXED_KEYS.state, `events/${index}/state`, errors);
    const clock = isObject(event.clock) ? event.clock : undefined;
    if (clock === undefined) return;
    const clockDomain = clock.domain ?? domain;
    // The event clock domain must agree with the envelope clock domain.
    if (domain !== undefined && clock.domain !== undefined && clock.domain !== domain)
      errors.push(`events/${index}: event clock domain "${clock.domain}" is incompatible with envelope clock domain "${domain}"`);
    const shape = CLOCK_SHAPE[clockDomain];
    if (shape === undefined) return;
    for (const field of shape.required)
      if (!Object.hasOwn(clock, field))
        errors.push(`events/${index}: ${clockDomain} clock must carry "${field}"`);
    for (const key of Object.keys(clock))
      if (!shape.allowed.includes(key))
        errors.push(`events/${index}: clock field "${key}" is not part of the ${clockDomain} clock representation (incompatible clocks)`);
    // The domain clock never moves backwards along canonical order.
    const value = clock[shape.counter];
    if (typeof value === "number") {
      if (previous.has(clockDomain) && value < previous.get(clockDomain))
        errors.push(`events/${index}: ${shape.counter} ${value} decreases from ${previous.get(clockDomain)}: the ${clockDomain} clock must not move backwards`);
      previous.set(clockDomain, value);
    }
  });

  // Causal referential integrity: every causal_parent must reference an
  // existing event id and be strictly causally prior (an earlier canonical
  // position). Requiring a strictly earlier position also rules out cycles.
  events.forEach((event, index) => {
    if (!isObject(event) || !Object.hasOwn(event, "causal_parent")) return;
    const parent = event.causal_parent;
    if (typeof parent !== "string") {
      errors.push(`events/${index}: causal_parent must be an event id string`);
      return;
    }
    if (parent === event.id) {
      errors.push(`events/${index}: causal_parent "${parent}" references the event itself`);
      return;
    }
    const parentIndex = position.get(parent);
    if (parentIndex === undefined)
      errors.push(`events/${index}: causal_parent "${parent}" does not reference any event in this envelope`);
    else if (parentIndex > index)
      errors.push(`events/${index}: causal_parent "${parent}" (events/${parentIndex}) is not causally prior`);
  });

  return errors;
}

/** Semantic validation or throw with every collected error listed. */
export function assertSemanticsValid(envelope, context = "envelope") {
  const errors = validateSemantics(envelope);
  if (errors.length) throw Error(`${context} failed trace-envelope/1 semantic validation:\n- ` + errors.join("\n- "));
  return envelope;
}
// ---------------------------------------------------------------------------
// JSON-data layer. The contract is JSON: every number must be
// finite, every integer must be a safe integer (a JSON number beyond
// 2^53-1 cannot round-trip faithfully), and undefined, functions, symbols and
// cyclic structures are not JSON data. Free-form regions (payload,
// provenance, summary, execution detail) are traversed too: a non-finite
// number hidden in a payload is still an invalid envelope.
// ---------------------------------------------------------------------------

const SAFE_INTEGER_LIMIT = Number.MAX_SAFE_INTEGER; // 9007199254740991

/** Validate that a document is faithful JSON data. Returns error strings. */
export function validateJsonData(document) {
  const errors = [];
  const walk = (value, path, seen) => {
    const at = path || "document";
    if (typeof value === "number") {
      if (!Number.isFinite(value))
        errors.push(`${at}: non-finite number ${String(value)}`);
      else if (Number.isInteger(value) && Math.abs(value) > SAFE_INTEGER_LIMIT)
        errors.push(`${at}: unsafe integer ${value} exceeds MAX_SAFE_INTEGER`);
      return;
    }
    if (value === null || typeof value === "string" || typeof value === "boolean") return;
    if (typeof value !== "object") {
      errors.push(`${at}: ${typeof value} is not JSON data`);
      return;
    }
    if (seen.has(value)) {
      errors.push(`${at}: cyclic structure is not JSON data`);
      return;
    }
    seen.add(value);
    if (Array.isArray(value)) value.forEach((item, index) => walk(item, `${path}/${index}`, seen));
    else for (const [key, item] of Object.entries(value)) walk(item, `${path}/${key}`, seen);
    seen.delete(value);
  };
  walk(document, "", new WeakSet());
  return errors;
}

// ---------------------------------------------------------------------------
// Unified entry point: structural schema validation, JSON-data
// validation and semantic validation in one call. Consumers that need only
// one layer keep the individual exports; contract tests use the union.
// ---------------------------------------------------------------------------

/** Run structural, JSON-data and semantic validation together. */
export function validateEnvelope(schema, document) {
  return [...validate(schema, document), ...validateJsonData(document), ...validateSemantics(document)];
}

/** Unified validation or throw with every collected error listed. */
export function assertEnvelopeValid(schema, document, context = "envelope") {
  const errors = validateEnvelope(schema, document);
  if (errors.length) throw Error(`${context} failed trace-envelope/1 validation:\n- ` + errors.join("\n- "));
  return document;
}