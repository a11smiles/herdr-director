import assert from "node:assert/strict";
import test from "node:test";
import { nextCron } from "../../mods/director/lib/cron.js";

test("the schedule preview omits a leap day outside its one-year window", () => {
  assert.equal(nextCron("0 9 29 2 *", new Date(2025, 2, 1, 9).getTime()), null);
});

test("the schedule preview returns a leap day inside its one-year window", () => {
  assert.equal(nextCron("0 9 29 2 *", new Date(2027, 2, 1, 9).getTime()),
    new Date(2028, 1, 29, 9).getTime());
});
