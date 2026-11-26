// Run: node tests/unit/iterations.test.mjs
import assert from "node:assert/strict";
import { refreshIterations, definedIterations } from "../../mods/director/lib/iterations.js";

let pass = 0, fail = 0;
function test(name, f) { try { f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }

const field = { configuration: { iterations: [{ id: "a", title: "MVP1", startDate: "2026-11-09", duration: 17 }, { id: "b", title: "MVP2", startDate: "2026-11-26", duration: 14 }], completedIterations: [{ id: "c", title: "Spike", startDate: "2026-10-01", duration: 7 }] } };

test("items pick up an iteration that was renamed or re-dated in GitHub", () => {
  const items = [{ iteration: { id: "a", title: "Old name", startDate: "2026-11-01", duration: 14 } }, { iteration: { id: "c", title: "Spike", startDate: "2026-10-01", duration: 7 } }, { iteration: null }];
  assert.equal(refreshIterations(items, field), true);
  assert.deepEqual(items[0].iteration, { id: "a", title: "MVP1", startDate: "2026-11-09", duration: 17 });
  assert.equal(items[2].iteration, null);
});

test("nothing changed reports false; an iteration no longer defined is left alone; no field is harmless", () => {
  const items = [{ iteration: { id: "b", title: "MVP2", startDate: "2026-11-26", duration: 14 } }, { iteration: { id: "gone", title: "Deleted", startDate: "2026-01-01", duration: 7 } }];
  assert.equal(refreshIterations(items, field), false);
  assert.equal(items[1].iteration.title, "Deleted");
  assert.equal(refreshIterations(items, null), false);
});

test("every iteration the project defines is listed, completed ones too; none without a field", () => {
  assert.deepEqual(definedIterations(field).map((i) => i.title), ["MVP1", "MVP2", "Spike"]);
  assert.deepEqual(definedIterations(null), []);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
