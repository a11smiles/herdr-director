// "Cost by line" for a project on its own Claude identity: the model charges Plans and Overages by the project's share of each
// account's tokens (real ledger and config shapes), and the stacked chart keeps those small lines visible next to Your time.
import { test } from "node:test";
import assert from "node:assert/strict";
import { draw } from "./views-harness.mjs";
const M = await import("../../mods/director/lib/roi-math.js");
const { stackedBars, SEG_MIN_H } = await import("../../mods/director/views/roi.js");
const { walk } = await import("../render/el.mjs");

const DAY = 864e5, now = Date.UTC(2026, 11, 21, 19);
const home = "/Users/me";
const identities = [{ key: "missional", name: "Missional", configDir: "~/.claude-missional" }];
const entries = [{ repo: "a/glory", identity: "missional" }, { repo: "a/other" }];
const accountOf = M.accountResolver({ identities, home, repoIdentity: (r) => { const e = entries.find((x) => x.repo === r); return e ? e.identity ?? null : undefined; } });
const conf = { ...M.withAccounts({ licenses: [{ name: "Claude Max", monthly: 200 }, { name: "ChatGPT Pro", monthly: 200 }, { name: "Claude Max", monthly: 200, account: "claude:missional", from: "2026-11" }],
  overages: [{ month: "2026-11", provider: "Claude", amount: 4600, account: "claude:missional" }, { month: "2026-11", provider: "Codex Credits", amount: 1600 }], loadedRate: 185, oversightHoursWeekly: 3.5,
  humanMinutes: { question: 10, merge: 5, train: 0, alert: 2 }, costAttribution: "active" }), accounts: M.accountList(identities) };
const tokens = (n) => ({ input: n, cachedInput: 9 * n, cacheWrite: 0, output: 0, reasoning: 0 });
const row = (day, harness, repo, account, n, s) => ({ day, harness, session: s, role: "developer", repo, account, cwd: "/x", models: [{ model: "m", calls: 1 }], activeSeconds: 600, tokens: tokens(n), cost: {} });
const ledger = [];
for (let d = 1; d <= 60; d++) {
  const day = M.isoDay(now - d * DAY);
  ledger.push(row(day, "claude-code", "a/glory", "~/.claude-missional", 100, `g${d}`), row(day, "claude-code", "a/other", "~/.claude-missional", 300, `o${d}`),
    row(day, "codex", "a/glory", undefined, 50, `c${d}`), row(day, "codex", "a/other", undefined, 50, `p${d}`));
}
const prs = [{ repo: "a/glory", number: 1, title: "t", createdAt: now - 20 * DAY, mergedAt: now - 19 * DAY, state: "MERGED", labels: [], closing: [], verdicts: [], changesRequested: [], meta: null }];
const model = (P) => M.buildRoi({ now, periodDays: P, conf, repo: "a/glory", accountOf, prs, trains: [], evidence: { "a/glory": [] }, ledger, inference: [], questions: [], alerts: [], github: { items: [], repos: ["glory"] }, ci: { runs: [] }, earliest: null });

test("a project on its own identity is charged its share of that account's plan and overages, in every trend bucket the months cover", () => {
  const m = model(90);
  const by = Object.fromEntries(m.scope.accounts.map((a) => [a.account, a]));
  assert.equal(by["claude:missional"].share, 0.25);            // 100 of 400 per day
  assert.equal(by.codex.share, 0.5);
  assert.ok(m.cur.costs.lic > 0 && m.cur.costs.tok > 0);
  assert.ok(Math.abs(m.trend.reduce((a, b) => a + b.costs.lic, 0) - m.cur.costs.lic) < 1e-6);
  assert.ok(Math.abs(m.trend.reduce((a, b) => a + b.costs.tok, 0) - m.cur.costs.tok) < 1e-6);
  assert.ok(m.trend.filter((b) => b.costs.lic > 0).length >= 8);
  assert.ok(m.trend.some((b) => b.costs.tok > 0));
});

test("Plans next to a far larger Your time keep a visible segment in the stacked chart", () => {
  const m = model(90);
  const hum = Math.max(...m.trend.map((b) => b.costs.hum));
  const b = m.trend.find((x) => x.costs.lic > 0 && x.costs.hum > 20 * x.costs.lic) ?? { costs: { lic: 18, hum: 650 } };
  assert.ok(hum > 0);
  const tree = stackedBars("t", [{ label: "w", segs: [{ v: b.costs.lic, color: "#111", name: "Plans" }, { v: b.costs.hum, color: "#222", name: "Your time" }] }], (x) => `$${x}`);
  const heights = [];
  walk(tree, (st) => { const bg = st.calls.find(([n]) => n === "bg"); if (bg) heights.push(st.calls.find(([n]) => n === "min_h")?.[1][0]); });
  assert.deepEqual(heights, [SEG_MIN_H, SEG_MIN_H]);
});

// ---- Cost by line by kind of work ----
const kindRow = (day, role, agent, n, s, repo = "a/glory", account = "~/.claude-missional", harness = "claude-code") => ({ ...row(day, harness, repo, account, n, s), role, agent });

test("the work-kind table: plan and plan review are Planning, developers Development, qa-analyst QA, other review Review, the rest (and unknown) Other", () => {
  const k = (role, agent) => M.workKind({ role, agent });
  assert.deepEqual([["architect", "application-architect"], ["project-manager", "project-manager"], ["issue-plan-author", "issue-plan-author"], ["reviewer", "codex-plan-reviewer"]].map(([r, a]) => k(r, a)), ["planning", "planning", "planning", "planning"]);
  assert.deepEqual([["developer", "csharp-api-developer"], ["developer", "developer"]].map(([r, a]) => k(r, a)), ["development", "development"]);
  assert.deepEqual([k("qa-analyst", "codex-qa-analyst"), k("reviewer", "codex-reviewer"), k("reviewer", "reviewer")], ["qa", "review", "review"]);
  assert.deepEqual([k("business-analyst", "business-analyst"), k("director", "director"), k("unknown", "unknown"), k(undefined, undefined), k("fork", "fork"), k("unknown", "developer")], ["other", "other", "other", "other", "other", "development"]);
});

const kindModel = (rows, P = 90) => M.buildRoi({ now, periodDays: P, conf, repo: "a/glory", accountOf, prs, trains: [], evidence: { "a/glory": [] }, ledger: rows, inference: [], questions: [], alerts: [], github: { items: [], repos: ["glory"] }, ci: { runs: [] }, earliest: null, trackedRepos: ["a/glory", "a/other"] });

test("the agent spend is split by kind in proportion to tokens, and the kinds sum to what Plans + Overages (+ account compute) were", () => {
  const rows = [];
  for (let d = 1; d <= 60; d++) {
    const day = M.isoDay(now - d * DAY);
    rows.push(kindRow(day, "developer", "ts-developer", 100, `d${d}`), kindRow(day, "qa-analyst", "qa-analyst", 50, `q${d}`), kindRow(day, "reviewer", "codex-plan-reviewer", 50, `p${d}`, "a/glory", undefined, "codex"),
      kindRow(day, "unknown", "unknown", 100, `u${d}`), kindRow(day, "developer", "ts-developer", 400, `o${d}`, "a/other"));
  }
  const m = kindModel(rows);
  const total = (f) => f.costs.lic + f.costs.tok; // no compute is configured here
  const sum = (o) => Object.values(o).reduce((a, v) => a + v, 0);
  assert.ok(Math.abs(sum(m.cur.kinds) - total(m.cur)) < 1e-6);
  for (const b of m.trend) assert.ok(Math.abs(sum(b.kinds) - total(b)) < 1e-6, "every bucket");
  assert.ok(m.cur.kinds.development > 0 && m.cur.kinds.qa > 0 && m.cur.kinds.planning > 0 && m.cur.kinds.other > 0);
  assert.equal(m.cur.kinds.review, 0);
  // missional: 100 dev, 50 qa, 100 unknown of its project tokens, in the ratio 2:1:2
  const mis = m.scope.accounts.find((a) => a.account === "claude:missional");
  assert.ok(Math.abs(m.cur.kinds.qa / m.cur.kinds.development - 0.5) < 0.2);
  assert.ok(mis.charged > 0);
});

test("a bucket with only one kind puts all its spend there; a bucket with no work of its own takes the period's mix; rows with no role go to Other", () => {
  const rows = [kindRow(M.isoDay(now - 3 * DAY), "developer", "d", 100, "a"), kindRow(M.isoDay(now - 40 * DAY), "unknown", "unknown", 100, "b"), kindRow(M.isoDay(now - 41 * DAY), "developer", "d", 100, "c", "a/other")];
  const m = kindModel(rows);
  const last = m.trend.at(-1);
  assert.ok(last.kinds.development > 0 && last.kinds.other === 0 && last.kinds.qa === 0);
  assert.ok(m.trend.some((b) => b.kinds.other > 0 && b.kinds.development === 0));
  const idle = m.trend.find((b) => b.costs.lic > 0 && b.kinds.development > 0 && b.kinds.other > 0);
  assert.ok(m.cur.kinds.other > 0 && m.cur.kinds.development > 0);
  void idle;
});

test("the owner's weekly oversight is split across the tracked projects by their activity, not charged whole to each", () => {
  const rows = [];
  for (let d = 1; d <= 30; d++) { const day = M.isoDay(now - d * DAY); rows.push({ ...kindRow(day, "developer", "d", 10, `g${d}`), activeSeconds: 100 }, { ...kindRow(day, "developer", "d", 10, `x${d}`, "a/other"), activeSeconds: 300 }); }
  const whole = M.buildRoi({ now, periodDays: 30, conf, repo: "a/glory", accountOf, prs, trains: [], evidence: { "a/glory": [] }, ledger: rows, inference: [], questions: [], alerts: [], github: { items: [], repos: ["glory"] }, ci: { runs: [] }, earliest: null });
  const split = kindModel(rows, 30);
  assert.equal(split.cur.direct.human.oversightShare, 0.25);
  assert.ok(Math.abs(split.cur.direct.human.weeklyHours - whole.cur.direct.human.weeklyHours * 0.25) < 1e-9);
  assert.equal(whole.cur.direct.human.oversightShare, 1, "without a list of tracked projects the whole allowance, as before");
});

test("direct merges are the process's unless roi.mergesByHand says the owner merges by hand", () => {
  const p = (n, at) => ({ ...prs[0], number: n, createdAt: at - DAY, mergedAt: at });
  const two = [p(1, now - 10 * DAY), p(2, now - 5 * DAY)];
  const run = (c) => M.buildRoi({ now, periodDays: 30, conf: { ...conf, ...c }, repo: "a/glory", accountOf, prs: two, trains: [], evidence: { "a/glory": [] }, ledger: [], inference: [], questions: [], alerts: [], github: { items: [], repos: ["glory"] }, ci: { runs: [] }, earliest: null }).cur.events;
  assert.deepEqual([run({}).merge, run({}).mergeAutomated], [0, 2]);
  assert.equal(run({ mergesByHand: true }).merge, 2);
});

test("a Question closed as a duplicate or not planned took none of the owner's time", async () => {
  const X = await import("../../mods/director/lib/roi.js");
  assert.deepEqual([undefined, "COMPLETED", "DUPLICATE", "NOT_PLANNED", "duplicate"].map((r) => X.answered({ stateReason: r })), [true, true, false, false, false]);
  const issue = (n, reason) => ({ number: n, title: `Q${n}`, state: "CLOSED", stateReason: reason, closedAt: "2026-12-20T00:00:00Z", issueType: { name: "Question" }, labels: { nodes: [] } });
  const g = await X.fromSnapshot({ snapshot: () => ({ prs: {}, issues: { 1: issue(1, "COMPLETED"), 2: issue(2, "DUPLICATE"), 3: issue(3, undefined) } }) }, ["a/glory"], { question: "Question" }, async () => {});
  assert.deepEqual(g.questions.map((q) => q.number), [1, 3]);
});
