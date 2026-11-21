// Tests for lib/agent-models.js: what an automation's form accepts for the model and reasoning level.
// Run: node tests/unit/agent-models.test.mjs
import assert from "node:assert/strict";
import { MODELS, LEVELS, MODEL_RE, checkModelFields, describeModel } from "../../mods/director/lib/agent-models.js";

let pass = 0, fail = 0;
function test(name, f) { try { f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }

test("empty means the agent's own default (null), and values are trimmed and lowercased", () => {
  assert.deepEqual(checkModelFields("", ""), { model: null, reasoning: null });
  assert.deepEqual(checkModelFields("  ", undefined), { model: null, reasoning: null });
  assert.deepEqual(checkModelFields(" gpt-6.1-sol ", " HIGH "), { model: "gpt-6.1-sol", reasoning: "high" });
});
test("a model can't be an option or carry shell text", () => {
  for (const bad of ["--dangerously-bypass-approvals-and-sandbox", "-m", "x; rm -rf ~", "a b", "$(id)", "a".repeat(90)])
    assert.throws(() => checkModelFields(bad, ""), /Model/, bad);
  for (const bad of ["high; id", "x", "--high", "12345", "a b"]) assert.throws(() => checkModelFields("", bad), /Reasoning/, bad);
});
test("every suggested model passes the check, and every suggested level is a valid word", () => {
  for (const list of Object.values(MODELS)) for (const m of list) assert.ok(MODEL_RE.test(m), m);
  for (const list of Object.values(LEVELS)) for (const l of list) assert.deepEqual(checkModelFields("", l), { model: null, reasoning: l });
  assert.deepEqual(Object.keys(MODELS).sort(), ["claude", "codex", "copilot"]);
  assert.deepEqual(Object.keys(LEVELS).sort(), ["claude", "codex", "copilot"]);
});
test("describeModel says what the run will use", () => {
  assert.equal(describeModel({ model: "gpt-6.1-sol", reasoning: "medium" }), "gpt-6.1-sol · medium reasoning");
  assert.equal(describeModel({ model: "gpt-6.1-sol" }), "gpt-6.1-sol");
  assert.equal(describeModel({ reasoning: "low" }), "low reasoning");
  assert.match(describeModel({}), /agent's own default/);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
