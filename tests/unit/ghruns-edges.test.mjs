// lib/ghruns.js edge inputs: runner prices, malformed jobs and runs, stored documents that don't fit, a failing
// API, the shared budget, deleted runs and the coverage report.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRuns, runMinutes, runPr, runnerWeight, hosted, compactRun, budgetFor, SCHEMA } from "../../mods/director/lib/ghruns.js";

const NOW = Date.parse("2026-11-20T12:00:00Z"), DAY = 86400000;
const iso = (ms) => new Date(ms).toISOString();

test("runnerWeight prices macOS and Windows against Linux, and hosted tells GitHub's runners from your own", () => {
  assert.deepEqual([{ labels: ["macos-14"] }, { labels: ["Windows-2022"] }, { labels: ["ubuntu"] }, {}].map(runnerWeight).map((x) => Math.round(x * 100) / 100), [10.33, 1.67, 1, 1]);
  assert.deepEqual([{}, { runner_group_name: "GitHub Actions" }, { runner_group_name: "mine" }].map(hosted), [true, true, false]);
});

test("runMinutes skips jobs without a usable time span and tolerates no jobs", () => {
  assert.deepEqual(runMinutes(undefined), { minutes: 0, weighted: 0, selfHosted: 0 });
  const t = Date.parse("2026-01-01T00:00:00Z");
  const jobs = [{ started_at: "bad", completed_at: iso(t) }, { started_at: iso(t), completed_at: iso(t) }, { started_at: iso(t), completed_at: iso(t - 1000) }, { started_at: iso(t), completed_at: iso(t + 61000), labels: ["windows"] }, { started_at: iso(t), completed_at: iso(t + 30000), runner_group_name: "self" }];
  const r = runMinutes(jobs);
  assert.deepEqual([r.minutes, r.selfHosted, Math.round(r.weighted * 100) / 100], [2, 1, 3.33]);
});

test("runPr and compactRun read the PR from pull_requests, the name or the title, and default missing fields", () => {
  assert.equal(runPr({ pull_requests: [{ number: 5 }] }), 5);
  assert.equal(runPr({ name: "dynamic PR #7 scan" }), 7);
  assert.equal(runPr({ display_title: "Fix (PR #8)" }), 8);
  assert.equal(runPr({}), null);
  const c = compactRun({ id: 1, created_at: iso(NOW), status: "in_progress" });
  assert.deepEqual([c.at, c.name, c.event, c.branch, c.pr, c.done], [NOW, "", "", "", null, false]);
  assert.equal(compactRun({ id: 2, name: "x".repeat(300) }).name.length, 120);
  assert.equal(compactRun({ id: 3 }).at, 0);
  assert.equal(budgetFor(NaN) > 0, true);
});

function make(handlers, files = {}) {
  const calls = [];
  const R = createRuns({
    gh: async (args) => { const p = args.at(-1); calls.push(p); for (const [re, f] of handlers) if (re.test(p)) return f(p); throw new Error(`unexpected ${p}`); },
    readTextFile: async (p) => { if (files.__throw) throw new Error("io"); return files[p] ?? null; },
    writeTextFile: async (p, t) => { if (files.__failWrite) throw new Error("disk"); files[p] = t; return null; },
    dir: () => "/c",
  });
  return { R, calls, files };
}
const listing = (runs) => [/actions\/runs\?created=/, () => JSON.stringify({ workflow_runs: runs })];

test("a stored document of the wrong shape, an unreadable one or a missing one starts empty", async () => {
  const bad = make([], { "/c/o__a.json": JSON.stringify({ schemaVersion: SCHEMA + 1, repo: "o/a", runs: { 1: {} } }) });
  assert.deepEqual(Object.keys((await bad.R.load("o/a")).runs), []);
  const broken = make([], { "/c/o__a.json": "{" });
  assert.equal((await broken.R.load("o/a")).schemaVersion, SCHEMA);
  const unreadable = make([], { __throw: true });
  assert.equal((await unreadable.R.load("o/a")).syncedAt, 0);
  const good = make([], { "/c/o__a.json": JSON.stringify({ schemaVersion: SCHEMA, repo: "o/a", listedTo: null, listedFrom: 5, runs: {}, syncedAt: 7, error: null }) });
  let told = 0;
  good.R.onChanged(() => { told += 1; });
  await good.R.loadAll(["o/a", "o/a", ""]);
  assert.equal(told, 1);
  assert.equal(good.R.doc("o/a").syncedAt, 7);
  assert.equal(good.R.doc("none"), null);
});

test("a failing API call is recorded on the document; a failing disk write and a throwing listener don't stop the sync", async () => {
  const failing = make([[/rate_limit/, () => { throw new Error("no limit"); }], [/actions\/runs\?/, () => { throw new Error("HTTP 500"); }]]);
  const out = await failing.R.syncAll(["o/a", "o/a"], NOW);
  assert.equal(out["o/a"].error, "HTTP 500");
  assert.equal(failing.R.doc("o/a").error, "HTTP 500");
  assert.ok(failing.files["/c/o__a.json"].includes("HTTP 500"));
  const files = { __failWrite: true };
  const { R } = make([listing([{ id: 1, status: "in_progress", run_started_at: iso(NOW), name: "PR #1" }])], files);
  R.onChanged(() => { throw new Error("listener"); });
  const r = await R.syncAll(["o/a"], NOW, 3);
  assert.equal(r["o/a"].changed, true);
  assert.equal(R.doc("o/a").runs[1].done, false);
});

test("a run still going for over a day is asked about again; a deleted one is dropped, a finished one marked done", async () => {
  const doc = { schemaVersion: SCHEMA, repo: "o/a", listedTo: Date.parse("2026-11-20"), listedFrom: Date.parse("2026-11-20") - 29 * DAY, syncedAt: 1, error: null,
    runs: { 1: { id: 1, at: NOW - 3 * DAY, done: false, minutes: null }, 2: { id: 2, at: NOW - 3 * DAY, done: false, minutes: null }, 3: { id: 3, at: NOW - 400 * DAY, done: true, minutes: 4 } } };
  const { R, calls } = make([listing([]), [/actions\/runs\/1$/, () => JSON.stringify({ status: "completed" })], [/actions\/runs\/2$/, () => { throw new Error("404"); }], [/actions\/runs\/1\/jobs/, () => JSON.stringify({ jobs: [] })]],
    { "/c/o__a.json": JSON.stringify(doc) });
  await R.syncAll(["o/a"], NOW, 20);
  const runs = R.doc("o/a").runs;
  assert.deepEqual([runs[1].done, 2 in runs, 3 in runs], [true, false, false]);
  assert.ok(calls.some((c) => /actions\/runs\/1$/.test(c)));
});

test("syncAll refuses a second run at once and stops measuring when the budget is spent", async () => {
  const many = Array.from({ length: 5 }, (_x, i) => ({ id: i + 1, status: "completed", run_started_at: iso(NOW - i * 1000), name: "r" }));
  let release;
  const gate = new Promise((r) => { release = r; });
  const { R, calls } = make([[/rate_limit/, () => JSON.stringify({ resources: { core: { remaining: 5000 } } })], [/actions\/runs\?/, () => gate.then(() => JSON.stringify({ workflow_runs: many }))], [/jobs/, () => JSON.stringify({ jobs: [] })]]);
  const first = R.syncAll(["o/a"], NOW);
  assert.equal(await R.syncAll(["o/a"], NOW), null);
  release();
  await first;
  const small = make([listing(many), [/jobs/, () => JSON.stringify({ jobs: [] })]]);
  await small.R.syncAll(["o/a"], NOW, 4);
  assert.ok(small.calls.filter((c) => /jobs/.test(c)).length <= 2);
  assert.ok(calls.length > 0);
});

test("coverage reports null until a repository is listed, then when all runs from then on are measured", async () => {
  const { R } = make([listing([{ id: 1, status: "completed", run_started_at: iso(NOW - 1000), name: "r" }]), [/jobs/, () => JSON.stringify({ jobs: [] })]]);
  assert.deepEqual(R.coverage(["o/a"]), { from: null, pending: null });
  assert.deepEqual(R.coverage([]), { from: null, pending: 0 });
  await R.syncAll(["o/a"], NOW, 2);
  const c = R.coverage(["o/a"]);
  assert.ok(c.from > 0 && c.pending >= 0);
  R.doc("o/a").runs[1].minutes = null; R.doc("o/a").runs[1].done = true;
  assert.equal(R.coverage(["o/a"]).pending, 1);
  assert.equal(R.runs(["o/a", "o/a"]).length, Object.values(R.doc("o/a").runs).filter((r) => r.minutes != null).length);
});
