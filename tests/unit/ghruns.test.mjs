// Tests for lib/ghruns.js: runner minutes per workflow run. Run: node tests/unit/ghruns.test.mjs
import assert from "node:assert/strict";
import { createRuns, runMinutes, runPr, BACKFILL_DAYS } from "../../mods/director/lib/ghruns.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.stack.split("\n").slice(0, 3).join("\n     ")}`); } }
const NOW = Date.parse("2026-11-20T12:00:00Z"), DAY = 86400000;
const iso = (ms) => new Date(ms).toISOString();
const run = (id, at, extra = {}) => ({ id, name: `PR #${id}`, event: "dynamic", head_branch: "x", status: "completed", run_started_at: iso(at), created_at: iso(at), pull_requests: [], ...extra });
const job = (startMs, secs, extra = {}) => ({ started_at: iso(startMs), completed_at: iso(startMs + secs * 1000), labels: ["ubuntu-latest"], runner_group_name: "GitHub Actions", ...extra });

function fake(runsByDay, jobsByRun = {}) {
  const calls = [], files = {};
  const R = createRuns({
    gh: async (args) => {
      const p = args[args.length - 1]; calls.push(p);
      let m = /actions\/runs\?created=([\d-]+)&per_page=100&page=(\d+)/.exec(p);
      if (m) { const all = runsByDay[m[1]] ?? []; return JSON.stringify({ workflow_runs: all.slice((m[2] - 1) * 100, m[2] * 100) }); }
      m = /actions\/runs\/(\d+)\/jobs/.exec(p);
      if (m) return JSON.stringify({ jobs: jobsByRun[m[1]] ?? [job(NOW, 61)] });
      m = /actions\/runs\/(\d+)$/.exec(p);
      if (m) return JSON.stringify({ status: "completed" });
      if (p === "rate_limit") return JSON.stringify({ resources: { core: { remaining: 5000 } } });
      throw new Error(`unexpected ${p}`);
    },
    readTextFile: async (p) => files[p] ?? null, writeTextFile: async (p, t) => { files[p] = t; return null; }, dir: () => "/c",
  });
  return { R, calls, files };
}

await test("runMinutes: each job rounded up to a minute, self-hosted free, runner price weighted", () => {
  const t = NOW;
  const m = runMinutes([job(t, 61), job(t, 30), job(t, 120, { labels: ["windows-latest"] }), job(t, 300, { runner_group_name: "Default", labels: ["self-hosted"] })]);
  assert.equal(m.minutes, 2 + 1 + 2);
  assert.equal(m.selfHosted, 5);
  assert.ok(Math.abs(m.weighted - (3 + 2 * 10 / 6)) < 1e-9);
});

await test("runPr: the run's pull request, else \"PR #n\" in a code-scanning run's name", () => {
  assert.equal(runPr({ pull_requests: [{ number: 7 }], name: "CI" }), 7);
  assert.equal(runPr({ pull_requests: [], name: "Code Quality: PR #2123" }), 2123);
  assert.equal(runPr({ pull_requests: [], name: "Push on main" }), null);
});

await test("a first sync lists today first and measures newest first, within the call budget", async () => {
  const today = "2026-11-20", yday = "2026-11-19";
  const { R, calls } = fake({ [today]: [run(1, NOW - 3600000), run(2, NOW - 7200000)], [yday]: [run(3, NOW - DAY)] });
  await R.syncAll(["o/r"], NOW, 10);
  assert.ok(calls.length <= 10);
  assert.equal(calls[0], `repos/o/r/actions/runs?created=${today}&per_page=100&page=1`);
  const jobsCalls = calls.filter((c) => c.includes("/jobs"));
  assert.equal(jobsCalls[0], "repos/o/r/actions/runs/1/jobs?per_page=100&filter=latest", "newest run measured first");
  assert.equal(R.runs(["o/r"]).find((r) => r.id === 1).minutes, 2);
});

await test("later syncs keep going back until BACKFILL_DAYS are listed, and never measure a run twice", async () => {
  const { R, calls } = fake({ "2026-11-20": [run(1, NOW - 3600000)], "2026-06-01": [run(9, Date.parse("2026-06-01T10:00:00Z"))] });
  for (let i = 0; i < 20; i++) await R.syncAll(["o/r"], NOW + i * 120000, 80);
  const d = R.doc("o/r");
  assert.ok(d.listedFrom <= NOW - BACKFILL_DAYS * DAY + DAY, "all the way back");
  assert.equal(calls.filter((c) => c.includes("runs/1/jobs")).length, 1, "measured once");
  assert.equal(R.runs(["o/r"]).length, 2);
  assert.ok(R.coverage(["o/r"]).from <= NOW - BACKFILL_DAYS * DAY + DAY);
  assert.equal(R.coverage(["o/r"]).pending, 0);
});

await test("a day with more than 100 runs is read page by page", async () => {
  const many = Array.from({ length: 250 }, (_x, i) => run(1000 + i, NOW - 3600000 - i * 1000));
  const { R, calls } = fake({ "2026-11-20": many });
  await R.syncAll(["o/r"], NOW, 400);
  assert.equal(calls.filter((c) => c.includes("created=2026-11-20")).length, 3);
  assert.equal(Object.keys(R.doc("o/r").runs).length, 250);
});

await test("a run still going is measured once it finishes, and a restart keeps what was measured", async () => {
  const days = { "2026-11-20": [run(5, NOW - 600000, { status: "in_progress" })] };
  const a = fake(days);
  await a.R.syncAll(["o/r"], NOW, 80);
  assert.equal(a.R.runs(["o/r"]).length, 0, "not measured while running");
  days["2026-11-20"] = [run(5, NOW - 600000)];
  await a.R.syncAll(["o/r"], NOW + 120000, 80);
  assert.equal(a.R.runs(["o/r"]).length, 1);
  const calls = [];
  const B = createRuns({ gh: async (x) => { calls.push(x); return "{}"; }, readTextFile: async (p) => a.files[p] ?? null, writeTextFile: async () => null, dir: () => "/c" });
  await B.loadAll(["o/r"]);
  assert.equal(calls.length, 0);
  assert.equal(B.runs(["o/r"]).length, 1);
});

await test("each sync's budget comes from the hourly allowance left", async () => {
  const { budgetFor } = await import("../../mods/director/lib/ghruns.js");
  assert.equal(budgetFor(5000), 66); assert.equal(budgetFor(15000), 200); assert.equal(budgetFor(100000), 300); assert.equal(budgetFor(0), 0);
  assert.equal(budgetFor(undefined), 80);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
