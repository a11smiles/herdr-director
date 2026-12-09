import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { setShared } = await import("../render/stubs/herdr.mjs");
const { DAY } = await import("../../mods/director/lib/roi-math.js");
const { R, githubCovers, sourceStatus } = await import("../../mods/director/lib/roi.js");

test("ROI waits for both comparison periods when the owner extends the selected period", () => {
  const now = Date.now();
  setShared("director.roi.period", 30);
  R.gh.at = now;
  R.gh.since = now - 60 * DAY;
  assert.equal(githubCovers(), true);
  setShared("director.roi.period", 90);
  assert.equal(githubCovers(), false);
  R.gh.since = now - 180 * DAY;
  assert.equal(githubCovers(), true);
});

test("ROI identifies which machine provided usage records and which machine failed to load", () => {
  R.files.ledger = {
    "desktop": { days: { monday: { present: true, lines: [{}, {}] }, tuesday: { present: false, lines: [] } }, error: null },
    "laptop": { days: {}, error: "read failed" },
  };
  R.filesAt.ledger = 123;
  R.filesBusy.ledger = false;
  assert.deepEqual(sourceStatus("ledger"), { loading: false, at: 123, machines: [
    { name: "desktop", files: 1, lines: 2, error: null },
    { name: "laptop", files: 0, lines: 0, error: "read failed" },
  ] });
});
