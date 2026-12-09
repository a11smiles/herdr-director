import assert from "node:assert/strict";
import test from "node:test";
import { describe, fromSchedule, nextCron, toSchedule } from "../../mods/director/lib/cron.js";

test("the schedule preview omits a leap day outside its one-year window", () => {
  assert.equal(nextCron("0 9 29 2 *", new Date(2025, 2, 1, 9).getTime()), null);
});

test("the schedule preview returns a leap day inside its one-year window", () => {
  assert.equal(nextCron("0 9 29 2 *", new Date(2027, 2, 1, 9).getTime()),
    new Date(2028, 1, 29, 9).getTime());
});

test("reopening then saving the hourly build or twice-daily promotion keeps its cadence", () => {
  for (const [interval, cron, label] of [
    ["1", "0 * * * *", "Every hour"],
    ["12", "0 */12 * * *", "Every 12 hours"],
  ]) {
    const stored = { cron };
    const fields = fromSchedule(stored);
    assert.equal(fields.preset, "hours");
    assert.equal(fields.n, interval);
    assert.deepEqual(toSchedule(fields), stored);
    assert.equal(describe(stored), label);
  }
});

test("saving a one-time automation retains its selected local date and time", () => {
  const scheduled = toSchedule({ preset: "once", date: "2028-02-29", time: "07:15" });
  assert.deepEqual(scheduled, { once: new Date(2028, 1, 29, 7, 15).getTime() });
  const fields = fromSchedule(scheduled);
  assert.deepEqual([fields.preset, fields.date, fields.time], ["once", "2028-02-29", "07:15"]);
});

test("invalid repeat intervals cannot be saved as a recurring automation", () => {
  for (const [preset, n] of [["hours", "0"], ["hours", "24"], ["minutes", "60"], ["minutes", "1.5"]]) {
    assert.throws(() => toSchedule({ preset, n }), /must be/);
  }
});
