import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { validateEnvelope } from "../../tests/trace-envelope/envelope-validate.mjs";

const read = path => JSON.parse(readFileSync(new URL(path, import.meta.url), "utf8"));
const schema = read("../../tests/trace-envelope/envelope.schema.json");
const { scenarios } = read("../results/scenarios.json");
const files = readdirSync(new URL("../results/envelopes/", import.meta.url))
  .filter(name => name.endsWith(".json")).sort();

test("each named scenario has exactly one envelope", () => {
  assert.equal(files.length, 9);
  assert.deepEqual(files, Object.keys(scenarios).map(name => name + ".json").sort());
});

test("envelopes preserve simulated journal order, source and clock", () => {
  for (const file of files) {
    const doc = read("../results/envelopes/" + file);
    const name = file.slice(0, -5);
    assert.deepEqual(validateEnvelope(schema, doc), [], file);
    assert.equal(doc.source.instrument, "faultline");
    assert.equal(doc.execution.kind, "simulation");
    assert.equal(doc.execution.detail.scenario, name);
    const journal = scenarios[name].journals[doc.execution.detail.job_id];
    assert.deepEqual(doc.events.map(event => [event.type, event.clock.sequence]),
      journal.map(row => [row.kind, row.seq]), file);
  }
});

test("the contract rejects unknown schemas and duplicate event IDs", () => {
  const doc = read("../results/envelopes/clean_control.json");
  assert.ok(validateEnvelope(schema, { ...doc, schema: "invalid" }).length > 0);
  doc.events[1].id = doc.events[0].id;
  assert.ok(validateEnvelope(schema, doc).length > 0);
});
