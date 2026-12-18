// Tests for lib/agent-label.js: what an agent tab says. Run: node tests/unit/agent-label.test.mjs
import assert from "node:assert/strict";
import { agentTabLabel, agentNameFrom, agentDefinitionName, processAgentName } from "../../mods/director/lib/agent-label.js";

let pass = 0, fail = 0;
function test(name, f) { try { f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }

test("an unnamed primary agent reads primary · its program", () => {
  assert.equal(agentTabLabel({ name: "Claude Code", program: { name: "Claude Code" }, app: "claude-code", address: "t1" }, 0), "primary · Claude Code");
  assert.equal(agentTabLabel({ name: "claude-code", program: { name: "Claude Code" }, app: "claude-code", address: "t1" }, 0), "primary · Claude Code");
  assert.equal(agentTabLabel({ name: "t1", program: { name: "Claude Code" }, address: "t1" }, 0), "primary · Claude Code");
  assert.equal(agentTabLabel({ name: "t9", address: "t9" }, 0), "primary · ");
});
test("a primary agent with a name of its own shows it", () => {
  assert.equal(agentTabLabel({ name: "architect-2348", program: { name: "Claude Code" }, app: "claude-code", address: "t22" }, 0), "primary · architect-2348");
});
test("other agents read their own name", () => {
  assert.equal(agentTabLabel({ name: "qa-analyst-2312-1", program: { name: "Claude Code" }, address: "t28" }, 1), "qa-analyst-2312-1");
  assert.equal(agentTabLabel({ name: "attribution", program: { name: "Claude Code" }, address: "t1x" }, 2), "attribution");
});

test("an agent takes the name hc gave its terminal; without one it reads as before", () => {
  const a = { address: "t22", app: "claude-code", program: { name: "Claude Code" } };
  assert.equal(agentNameFrom(a, { address: "t22", name: "architect-2348" }), "architect-2348");
  assert.equal(agentNameFrom(a, { address: "t22", name: "t22" }), "Claude Code", "a terminal named by its address has no name of its own");
  assert.equal(agentNameFrom(a, { address: "t22" }), "Claude Code");
  assert.equal(agentNameFrom(a, undefined), "Claude Code");
  assert.equal(agentNameFrom({ address: "t9" }, undefined), "t9");
});
test("a process-launched terminal reads as its subagent, whatever ID its terminal was named", () => {
  const action = "8".repeat(64), a = { address: "t4mg", app: "claude-code", program: { name: "Claude Code" } };
  const t = (tab, extra = {}) => ({ address: "t4mg", name: "task-81c650125d67a0598379", labels: { "process.action": action, "herdr.tab": tab, ...extra } });
  assert.equal(processAgentName(t(`agent-developer-157-${action}`)), "developer-157");
  assert.equal(processAgentName(t(`mini/agent-application-architect-filing-159-${action}`)), "application-architect-filing-159");
  assert.equal(agentNameFrom(a, t(`agent-qa-analyst-159-${action}`)), "qa-analyst-159");
  assert.equal(processAgentName(t("tbd3b6274bd9c6f4d23342b8b99f73a696")), null, "an ordinary tab keeps its terminal's name");
  assert.equal(processAgentName({ name: "x", labels: { "herdr.tab": `agent-developer-157-${action}` } }), null, "only a process action");
  assert.equal(agentNameFrom(a, { address: "t4mg", name: "architect-2348" }), "architect-2348");
});
test("end to end: a named primary and its named role tab read as their names", () => {
  const primary = { address: "t22", app: "claude-code", program: { name: "Claude Code" } };
  const role = { address: "t29", app: "claude-code", program: { name: "Claude Code" } };
  assert.equal(agentTabLabel({ ...primary, name: agentNameFrom(primary, { address: "t22", name: "architect-2348" }) }, 0), "primary · architect-2348");
  assert.equal(agentTabLabel({ ...role, name: agentNameFrom(role, { address: "t29", name: "tooling-developer-2348-2" }) }, 1), "tooling-developer-2348-2");
});

test("the agent definition's name comes from --agent, exactly as defined", () => {
  const a = { address: "t22", app: "claude-code", program: { name: "Claude Code" } };
  const argv = ["env", "CLAUDE_CONFIG_DIR=/x", "claude", "--agent", "application-architect", "--model", "opus"];
  assert.equal(agentDefinitionName({ argv }), "application-architect");
  assert.equal(agentNameFrom(a, { address: "t22", name: "architect-2348", argv }), "application-architect", "beats the terminal name, which hc needs unique");
  assert.equal(agentNameFrom(a, { address: "t29", name: "tooling-developer-2348-2", argv: ["claude", "--agent", "tooling-developer"] }), "tooling-developer-2348-2");
  assert.equal(agentNameFrom(a, { address: "t22", name: "qa-analyst-413", argv: ["claude", "--agent", "qa-analyst"] }), "qa-analyst-413");
  assert.equal(agentNameFrom(a, { address: "t22", name: "architect-2348", argv: ["claude"] }), "architect-2348", "no --agent: the terminal's name");
});
test("a malformed --agent is ignored", () => {
  assert.equal(agentDefinitionName({ argv: ["claude", "--agent"] }), null);
  assert.equal(agentDefinitionName({ argv: ["claude", "--agent", "--model", "opus"] }), null);
  assert.equal(agentDefinitionName({ argv: ["claude", "--agent", "a b"] }), null);
  assert.equal(agentDefinitionName({}), null);
  assert.equal(agentDefinitionName({ argv: "claude --agent x" }), null);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
