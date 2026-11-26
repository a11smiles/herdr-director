// Tests for lib/runguard.js. Run: node tests/unit/runguard.test.mjs
import assert from "node:assert/strict";
import { runGuard, guardedRun } from "../../mods/director/lib/runguard.js";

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

const opts = (o) => o;
await test("guardedRun runs the work, clears the error and stamps the finish time", async () => {
  const st = { busy: false, error: "old", last: 0 }, g = runGuard(1000);
  assert.equal(await guardedRun(g, st, opts({ work: async () => {}, now: () => 42 })), "ok");
  assert.deepEqual(st, { busy: false, error: null, last: 42 });
});
await test("guardedRun skips while a run is going and doesn't touch the state", async () => {
  const st = { busy: false, error: null, last: 0 }, g = runGuard(1000);
  g.begin();
  assert.equal(await guardedRun(g, st, opts({ work: async () => assert.fail("ran") })), "skipped");
  assert.equal(st.busy, false);
});
await test("guardedRun keeps a failure's message in the state and rethrows it", async () => {
  const st = { busy: false, error: null, last: 0 }, g = runGuard(1000);
  await assert.rejects(guardedRun(g, st, opts({ work: async () => { throw new Error("no such project"); } })), /no such project/);
  assert.equal(st.error, "no such project");
  assert.equal(st.busy, false, "not left busy");
});
await test("a hung run is abandoned by the next one once it is past the stuck limit", async () => {
  let t = 0; const st = { busy: false, error: null, last: 0 }, g = runGuard(1000, () => t);
  guardedRun(g, st, { work: () => new Promise(() => {}) });
  assert.equal(await guardedRun(g, st, { work: async () => {} }), "skipped", "still young");
  t = 1000;
  assert.equal(await guardedRun(g, st, { work: async () => {}, now: () => 9 }), "ok");
  assert.equal(st.last, 9);
});
await test("a forced run takes over a hung one; the hung one finishing later changes nothing", async () => {
  const st = { busy: false, error: null, last: 0 }, g = runGuard(1000);
  let release; const hung = guardedRun(g, st, { work: () => new Promise((r) => { release = r; }) });
  assert.equal(await guardedRun(g, st, opts({ force: true, work: async () => {}, now: () => 7 })), "ok");
  assert.equal(st.last, 7);
  st.error = "kept"; release(); await hung;
  assert.equal(st.last, 7, "the old run didn't restamp");
  assert.equal(st.error, "kept", "or clear an error");
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
