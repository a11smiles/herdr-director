// Tests for lib/models.js (the pure parts), with the app's services stubbed. Run:
//   node --import ./tests/unit/stubs/register.mjs tests/unit/models.test.mjs
import assert from "node:assert/strict";
import { burndownFor } from "../../mods/director/lib/models.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }
const DAY = 86400000;
const NOW = Date.parse("2026-11-25T12:00:00Z");
const day = (ms) => new Date(ms).toISOString().slice(0, 10);
const iter = (title, startOffset, duration = 14) => ({ title, startDate: day(NOW + startOffset * DAY), duration });
const item = (n, it, doneAtOffset, pts = 2) => ({ it: { number: n, iteration: it }, done: doneAtOffset == null ? null : NOW + doneAtOffset * DAY, pts });

await test("a past iteration burns down over its whole length, from what it started with to what was left", async () => {
  const past = iter("Iteration 1", -30);
  const work = [item(1, past, -25), item(2, past, -20), item(3, past, null), item(4, iter("Iteration 2", -2), -1)];
  const b = burndownFor(past, work, NOW);
  assert.equal(b.iter.title, "Iteration 1");
  assert.equal(b.upTo, 13, "the whole iteration");
  assert.equal(b.rem.count.length, 14);
  assert.equal(b.total.count, 3, "only this iteration's items");
  assert.equal(b.rem.count[0], 3);
  assert.equal(b.rem.count[13], 1, "one never finished");
  assert.equal(b.open.length, 1);
  assert.equal(b.rem.points[13], 2);
});

await test("the current iteration stops at today", async () => {
  const cur = iter("Iteration 3", -3);
  const b = burndownFor(cur, [item(1, cur, -1), item(2, cur, null)], NOW);
  assert.equal(b.upTo, 3);
  assert.equal(b.rem.count.length, 4);
  assert.equal(b.rem.count[3], 1);
});

await test("an iteration that hasn't started shows its full scope on day one, not a negative day", async () => {
  const next = iter("Iteration 4", 5);
  const b = burndownFor(next, [item(1, next, null), item(2, next, null)], NOW);
  assert.equal(b.upTo, 0);
  assert.deepEqual(b.rem.count, [2]);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
