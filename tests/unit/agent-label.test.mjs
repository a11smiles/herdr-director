// Tests for lib/agent-label.js: what an agent tab says. Run: node tests/unit/agent-label.test.mjs
import assert from "node:assert/strict";
import { agentTabLabel, agentNameFrom } from "../../mods/director/lib/agent-label.js";

let pass = 0, fail = 0;
function test(name, f) { try { f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }

test("an unnamed primary agent reads primary · its program", () => {
  assert.equal(agentTabLabel({ name: "Claude Code", program: { name: "Claude Code" }, app: "claude-code", address: "t1" }, 0), "primary · Claude Code");
  assert.equal(agentTabLabel({ name: "claude-code", program: { name: "Claude Code" }, app: "claude-code", address: "t1" }, 0), "primary · Claude Code");
  assert.equal(agentTabLabel({ name: "t1", program: { name: "Claude Code" }, address: "t1" }, 0), "primary · Claude Code");
});
test("a primary agent with a name of its own shows it", () => {
  assert.equal(agentTabLabel({ name: "architect-2348", program: { name: "Claude Code" }, app: "claude-code", address: "t22" }, 0), "primary · architect-2348");
});
test("other agents read their own name", () => {
  assert.equal(agentTabLabel({ name: "qa-analyst-2312-1", program: { name: "Claude Code" }, address: "t28" }, 1), "qa-analyst-2312-1");
  assert.equal(agentTabLabel({ name: "attribution", program: { name: "Claude Code" }, address: "t1x" }, 2), "attribution");
});
test("a missing program doesn't print undefined", () => {
  assert.equal(agentTabLabel({ name: "t9", address: "t9" }, 0), "primary · ");
  assert.ok(!/undefined/.test(agentTabLabel({ name: "x", address: "t9" }, 0)));
});

test("an agent takes the name hc gave its terminal; without one it reads as before", () => {
  const a = { address: "t22", app: "claude-code", program: { name: "Claude Code" } };
  assert.equal(agentNameFrom(a, { address: "t22", name: "architect-2348" }), "architect-2348");
  assert.equal(agentNameFrom(a, { address: "t22", name: "t22" }), "Claude Code", "a terminal named by its address has no name of its own");
  assert.equal(agentNameFrom(a, { address: "t22" }), "Claude Code");
  assert.equal(agentNameFrom(a, undefined), "Claude Code");
  assert.equal(agentNameFrom({ address: "t9" }, undefined), "t9");
});
test("end to end: a named primary and its named role tab read as their names", () => {
  const primary = { address: "t22", app: "claude-code", program: { name: "Claude Code" } };
  const role = { address: "t29", app: "claude-code", program: { name: "Claude Code" } };
  assert.equal(agentTabLabel({ ...primary, name: agentNameFrom(primary, { address: "t22", name: "architect-2348" }) }, 0), "primary · architect-2348");
  assert.equal(agentTabLabel({ ...role, name: agentNameFrom(role, { address: "t29", name: "tooling-developer-2348-2" }) }, 1), "tooling-developer-2348-2");
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
