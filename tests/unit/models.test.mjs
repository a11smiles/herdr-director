// Tests for lib/models.js (the pure parts), with the app's services stubbed. Run:
//   node --import ./tests/unit/stubs/register.mjs tests/unit/models.test.mjs
import assert from "node:assert/strict";
process.env.TZ = "America/New_York"; // the dates below are checked in a timezone behind UTC, where date-only values used to land a day early
const { burndownFor, iterationsOf } = await import("../../mods/director/lib/models.js");
const { dateOnly, rangeLabel } = await import("../../mods/director/lib/dates.js");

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

await test("a past iteration's last day counts items finished after it ended", async () => {
  const past = iter("Iteration 1", -30);
  const b = burndownFor(past, [item(1, past, -25), item(2, past, -5), item(3, past, null)], NOW);
  assert.equal(b.rem.count[13], 1);
  assert.equal(b.open.length, 1);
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

await test("a date-only value is that day at local midnight, not the evening before", async () => {
  const d = new Date(dateOnly("2026-11-09"));
  assert.deepEqual([d.getFullYear(), d.getMonth(), d.getDate(), d.getHours()], [2026, 10, 9, 0]);
});

await test("an impossible project date cannot move an iteration into the following month", async () => {
  for (const date of ["2026-02-29", "2026-04-31", "2026-00-01"]) {
    assert.ok(Number.isNaN(dateOnly(date)), date);
  }
  assert.equal(new Date(dateOnly("2028-02-29")).getDate(), 29);
});

await test("an iteration's range names its first and last day: Nov 9 for 17 days is Nov 9 – Nov 25", async () => {
  assert.equal(rangeLabel({ startDate: "2026-11-09", duration: 17 }), "Nov 9 – Nov 25");
  assert.equal(rangeLabel({ startDate: "2026-11-26", duration: 14 }), "Nov 26 – Dec 9");
  assert.equal(rangeLabel({ startDate: "2026-11-01", duration: 14 }), "Nov 1 – Nov 14", "across the November clock change, still whole days");
});

await test("an iteration stays current through its last local day and the next one starts at local midnight", async () => {
  const its = [{ title: "MVP1", startDate: "2026-11-09", duration: 17 }, { title: "MVP2", startDate: "2026-11-26", duration: 14 }].map((i) => ({ iteration: i }));
  const real = Date.now;
  try {
    for (const [at, cur] of [["2026-11-26T02:00:00Z", "MVP1"], ["2026-11-26T04:30:00Z", "MVP1"], ["2026-11-26T05:30:00Z", "MVP2"]]) {
      Date.now = () => Date.parse(at);
      const tags = Object.fromEntries(iterationsOf(its).map((i) => [i.title, i.tag]));
      assert.equal(tags[cur], "Current", `${at}: ${JSON.stringify(tags)}`);
    }
  } finally { Date.now = real; }
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
