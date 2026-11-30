// Tests for lib/askclear.js. Run: node tests/unit/askclear.test.mjs
import assert from "node:assert/strict";
import { sweepAsks } from "../../mods/director/lib/askclear.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }

const agent = (turn, status = "idle") => ({ address: "t1", agent: "claude-code", status, turn, state: "live" });
const ask = (address, status = "blocked") => ({ address, agent: "director-ask", parent: "t1", status, turn: 0, state: "live" });
const worker = (address, status) => ({ address, agent: "claude-code", parent: "t1", status, turn: 1, state: "live" });
// Runs sweeps over snapshots one second apart; returns every sweep's clear list.
function run(...snaps) {
  let st = {}, t = 0; const out = [];
  for (const s of snaps) { const r = sweepAsks(st, s, (t += 1000)); st = r.state; out.push(r.clear); }
  return out;
}

await test("the person typing to the asking agent (a new turn, no child event) clears its open asks", () => {
  const r = run([agent(5), ask("a1"), ask("a2")], [agent(6, "working"), ask("a1"), ask("a2")]);
  assert.deepEqual(r[1].sort(), ["a1", "a2"]);
});
await test("nothing changes: nothing clears", () => {
  const r = run([agent(5), ask("a1")], [agent(5), ask("a1")], [agent(5), ask("a1")]);
  assert.deepEqual(r.flat(), []);
});
await test("answering one ask (its exit note starts a turn) leaves the other ask up", () => {
  const r = run([agent(5), ask("a1"), ask("a2")], [agent(5), ask("a2")], [agent(6, "working"), ask("a2")]);
  assert.deepEqual(r.flat(), []);
});
await test("the exit and the new turn seen in the same sweep still count as a note", () => {
  const r = run([agent(5), ask("a1"), ask("a2")], [agent(6, "working"), ask("a2")]);
  assert.deepEqual(r.flat(), []);
});
await test("a new ask's own 'is blocked' note doesn't clear it", () => {
  const r = run([agent(5), ask("a1")], [agent(5), ask("a1"), ask("a2")], [agent(6, "working"), ask("a1"), ask("a2")]);
  assert.deepEqual(r.flat(), []);
});
await test("a worker of the same agent finishing (its note starts a turn) doesn't clear the asks", () => {
  const r = run([agent(5), ask("a1"), worker("w1", "working")], [agent(5), ask("a1"), worker("w1", "done")], [agent(6, "working"), ask("a1"), worker("w1", "done")]);
  assert.deepEqual(r.flat(), []);
});
await test("a turn beyond the notes clears: one note, two new turns", () => {
  const r = run([agent(5), ask("a1"), ask("a2")], [agent(5), ask("a2")], [agent(7, "working"), ask("a2")]);
  assert.deepEqual(r[2], ["a2"]);
});
await test("a note's allowance runs out after two minutes", () => {
  let st = sweepAsks({}, [agent(5), ask("a1"), ask("a2")], 0).state;
  st = sweepAsks(st, [agent(5), ask("a2")], 1000).state;                       // a1 answered: one note allowed
  const r = sweepAsks(st, [agent(6, "working"), ask("a2")], 1000 + 3 * 60 * 1000); // a turn long after
  assert.deepEqual(r.clear, ["a2"]);
});
await test("only blocked asks of that agent are cleared, not its workers or another agent's asks", () => {
  const other = { address: "t2", agent: "claude-code", status: "idle", turn: 3, state: "live" };
  const otherAsk = { address: "b1", agent: "director-ask", parent: "t2", status: "blocked", turn: 0, state: "live" };
  const r = run([agent(5), ask("a1"), worker("w1", "working"), other, otherAsk], [agent(6), ask("a1"), worker("w1", "working"), other, otherAsk]);
  assert.deepEqual(r[1], ["a1"]);
});
await test("the first sight of an agent never clears (no earlier turn to compare)", () => {
  assert.deepEqual(sweepAsks({}, [agent(9, "working"), ask("a1")], 1).clear, []);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
