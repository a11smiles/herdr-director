import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { setShared } = await import("../render/stubs/herdr.mjs");
const { walk } = await import("../render/el.mjs");
const { S } = await import("../../mods/director/lib/store.js");
const { R, roiConf } = await import("../../mods/director/lib/roi.js");
const { buildRoi, DAY, MONTH_DAYS, isoDay } = await import("../../mods/director/lib/roi-math.js");
const { roiView } = await import("../../mods/director/views/roi.js");

test("ROI shows the API equivalent divided by the plan cost for days with priced usage", () => {
  const now = Date.now();
  setShared("director.roi.period", 30);
  S.config = { repos: [{ repo: "org/project" }], projects: [{ repo: "org/project", project: { owner: "org", number: 1 } }], roi: {
    licenses: [{ name: "Monthly subscription", monthly: MONTH_DAYS }],
    apiEquivalent: { "fixture-model": { input: 4, cachedInput: 0, output: 0 } },
  } };
  R.gh.repo = "org/project";
  R.gh.at = now;
  R.gh.since = now - 61 * DAY;
  const ledger = [{ day: isoDay(now - DAY), harness: "claude", session: "one", repo: "org/project",
    models: [{ model: "fixture-model", calls: 1 }], tokens: { input: 1000000, output: 0 } }];
  R.model = buildRoi({ now, periodDays: 30, repo: "org/project", conf: roiConf(), prs: [], trains: [], evidence: {}, ledger, inference: [] });
  const chartLabels = [];
  const tileLabels = [];
  walk(roiView.render(), (el) => {
    chartLabels.push(...el.kids.filter((value) => typeof value === "string"));
    if (el.id === "roi-v") {
      for (const child of el.kids) walk(child, (row) => tileLabels.push(...row.kids));
    }
  });
  assert.ok(tileLabels.includes("4.0×"));
  assert.ok(chartLabels.includes("What you paid vs. API prices"));
});
