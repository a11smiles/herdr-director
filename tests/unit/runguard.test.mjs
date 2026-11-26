// Tests for lib/runguard.js. Run: node tests/unit/runguard.test.mjs
import assert from "node:assert/strict";
import { runGuard, withTimeout } from "../../mods/director/lib/runguard.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }

await test("a second run is refused while the first is young", () => {
  let t = 0; const g = runGuard(1000, () => t);
  assert.ok(g.begin()); t = 999;
  assert.equal(g.begin(), null);
});
await test("a run older than the limit is abandoned by the next one", () => {
  let t = 0; const g = runGuard(1000, () => t);
  const a = g.begin(); t = 1000;
  const b = g.begin();
  assert.ok(b && b !== a);
});
await test("force takes over a young run, and the abandoned run's end changes nothing", () => {
  let t = 0; const g = runGuard(1000, () => t);
  const a = g.begin(), b = g.begin(true);
  assert.equal(g.end(a), false, "the abandoned run doesn't free the live one");
  assert.equal(g.running, true);
  assert.equal(g.end(b), true);
  assert.equal(g.running, false);
});
await test("a finished run frees the guard for the next", () => {
  const g = runGuard(1000);
  g.end(g.begin());
  assert.ok(g.begin());
});
await test("withTimeout passes a result through", async () => {
  assert.equal(await withTimeout(Promise.resolve(7), 50, "x"), 7);
});
await test("withTimeout passes a rejection through", async () => {
  await assert.rejects(withTimeout(Promise.reject(new Error("boom")), 50, "x"), /boom/);
});
await test("withTimeout rejects with the label when the work never returns", async () => {
  await assert.rejects(withTimeout(new Promise(() => {}), 20, "GitHub sync"), /GitHub sync didn't finish in 0s/);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
