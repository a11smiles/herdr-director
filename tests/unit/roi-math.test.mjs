// node tests/unit/roi-math.test.mjs
// Reproduces "Economics of Agent Value" §5.1 and §5.2 exactly, plus hand-computed checks of the
// acceptance rules, amortization and the local-model savings estimate.
import assert from "node:assert/strict";
import * as M from "../../mods/director/lib/roi-math.js";

let failed = 0, passed = 0;
const test = (name, fn) => { try { fn(); passed += 1; console.log(`ok   ${name}`); } catch (e) { failed += 1; console.log(`FAIL ${name}\n     ${e.message}`); } };
const near = (a, b, eps = 0.5, what = "") => assert.ok(Math.abs(a - b) <= eps, `${what} expected ≈${b}, got ${a}`);

// ---------- §5.1 Maturation across three quarters ----------
const U0 = 1400;
const P = [
  { tok: 8000, hum: 100000, cmp: 4000, lic: 6000, ena: 2000, O: 150, R: 0.80 },
  { tok: 20000, hum: 95000, cmp: 8000, lic: 6000, ena: 30000, O: 180, R: 0.75 },
  { tok: 30000, hum: 80000, cmp: 12000, lic: 6000, ena: 30000, O: 240, R: 0.85 },
].map((p) => {
  const total = M.tcad(p), A = M.accepted(p.O, p.R), U = M.unitCost(total, A);
  return { ...p, total, A, U, V: M.grossValue(A, U0), N: M.netContribution(A, U0, U) };
});

test("§5.1 TCAD per quarter: 120,000 / 159,000 / 158,000", () => assert.deepEqual(P.map((p) => p.total), [120000, 159000, 158000]));
test("§5.1 A = O × R: 120 / 135 / 204", () => P.forEach((p, i) => near(p.A, [120, 135, 204][i], 1e-9, `A${i + 1}`)));
test("§5.1 V = A × 1,400: 168,000 / 189,000 / 285,600", () => P.forEach((p, i) => near(p.V, [168000, 189000, 285600][i], 1e-6, `V${i + 1}`)));
test("§5.1 P1 U = $1,000, N = $48,000", () => { near(P[0].U, 1000, 1e-9, "U1"); near(P[0].N, 48000, 1e-6, "N1"); });
test("§5.1 P2 U ≈ $1,178, N = $30,000", () => { assert.equal(Math.round(P[1].U), 1178); near(P[1].N, 30000, 1e-6, "N2"); });
test("§5.1 P3 U ≈ $775, N = $127,600", () => { assert.equal(Math.round(P[2].U), 775); near(P[2].N, 127600, 1e-6, "N3"); });
test("§5.1.1 ΔN P1→P3 = $79,600 = $33,600 volume + $27,059 rate + $18,941 interaction", () => {
  const d = M.deltaN(P[0].A, P[0].U, P[2].A, P[2].U, U0);
  assert.equal(Math.round(d.total), 79600);
  assert.equal(Math.round(d.volume), 33600);
  assert.equal(Math.round(d.rate), 27059);
  assert.equal(Math.round(d.interaction), 18941);
});
test("§5.1.1 baseline sensitivity: U₀ $1,100 → N $12,000 / $66,400; $1,600 → $72,000 / $168,400", () => {
  near(M.netContribution(P[0].A, 1100, P[0].U), 12000, 1e-6); near(M.netContribution(P[2].A, 1100, P[2].U), 66400, 1e-6);
  near(M.netContribution(P[0].A, 1600, P[0].U), 72000, 1e-6); near(M.netContribution(P[2].A, 1600, P[2].U), 168400, 1e-6);
});

// ---------- §5.2 Escalation on an agentic loop ----------
const loop = (tok, R) => {
  const c = { tok, hum: 2000, cmp: 100, lic: 0, ena: M.amortize(6000, 0, 6 * M.MONTH_DAYS, 0, M.MONTH_DAYS * M.DAY) };
  const total = M.tcad(c), O = 400, A = M.accepted(O, R), U = M.unitCost(total, A);
  return { c, total, perAttempt: M.costPerAttempt(total, O), R, A, U, N: M.netContribution(A, 45, U) };
};
const LA = loop(200, 0.30), LB = loop(600, 0.45);
test("§5.2 C_ena: $6,000 amortized over six months = $1,000 a month", () => near(LA.c.ena, 1000, 1e-9));
test("§5.2 TCAD $3,300 / $3,700; cost per attempt $8.25 / $9.25", () => { near(LA.total, 3300, 1e-9); near(LB.total, 3700, 1e-9); near(LA.perAttempt, 8.25, 1e-9); near(LB.perAttempt, 9.25, 1e-9); });
test("§5.2 Loop A U = $27.50, N = $2,100", () => { near(LA.U, 27.5, 1e-9); near(LA.N, 2100, 1e-6); });
test("§5.2 Loop B U ≈ $20.56, N = $4,400", () => { assert.equal(Math.round(LB.U * 100) / 100, 20.56); near(LB.N, 4400, 1e-6); });
test("§5.2 escalation: C ratio 1.12 vs R ratio 1.50, passes; ceiling 3.33", () => {
  const e = M.escalation(LA.perAttempt, LA.R, LB.perAttempt, LB.R);
  assert.equal(Math.round(e.cRatio * 100) / 100, 1.12);
  assert.equal(Math.round(e.rRatio * 100) / 100, 1.5);
  assert.equal(e.passes, true);
  assert.equal(Math.round(e.ceiling * 100) / 100, 3.33);
});
test("§5.2 tokens alone (×3) would need R above 0.90", () => near(0.30 * (600 / 200), 0.9, 1e-9));
test("§4.7 mature ceiling: R 0.85 → 1.18", () => assert.equal(Math.round(M.escalation(1, 0.85, 1, 0.85).ceiling * 100) / 100, 1.18));
test("§4.6 rolled: four stages at 0.95 → 0.81, at 0.90 → 0.66", () => {
  assert.equal(Math.round(M.rolled([0.95, 0.95, 0.95, 0.95]) * 100) / 100, 0.81);
  assert.equal(Math.round(M.rolled([0.9, 0.9, 0.9, 0.9]) * 100) / 100, 0.66);
  assert.equal(M.rolled([null, 0.5]), 0.5);
});

// ---------- acceptance rules (§4.2) ----------
const now = Date.parse("2026-11-20T00:00:00Z"), D = M.DAY;
const pr = (o) => ({ repo: "o/r", number: 1, createdAt: now - 60 * D, mergedAt: now - 40 * D, state: "MERGED", verdicts: [], changesRequested: [], closing: [{ number: 9 }], labels: [],
  mergeSha: "1dd65eddc152be81411cb1255ecf36005a258f85", headSha: "97d552c487eb2d37c87d23a424b89f8d501f78cc", ...o });
const ev = (kind, o) => M.evidenceOf({ kind, number: 50, createdAt: now - 30 * D, url: "https://example/50", labels: [], ...o }, "o/r");
test("settle: merged, window closed, no corrective cycle, no bug → accepted", () => assert.equal(M.settle(pr(), [], [], now, 28).outcome, "accepted"));
test("settle: Not Ready before merge → corrected (not first pass)", () => assert.equal(M.settle(pr({ verdicts: [{ verdict: "Not Ready", at: now - 45 * D }] }), [], [], now, 28).outcome, "corrected"));
// The stabilization rule: only reverts, attributed causes and regression-labeled links count.
const outcome = (evs) => M.settle(pr(), [], evs, now, 28);
test("regression: a Bug that merely mentions #1 (a baseline Bug citing many PRs) → still accepted", () => {
  assert.equal(outcome([ev("bug", { title: "Baseline: gate timeout", body: "Seen on trains with #1, #2, #3 and issue #9. Fails on main a9edfb5203c18305137fff1a6789b7a507951ab6." })]).outcome, "accepted");
});
test("regression: a Bug that says 'caused by #1' → regressed, with the evidence", () => {
  const s = outcome([ev("bug", { title: "Checkout totals wrong", body: "Repro below.\nCaused by #1 (rounding change)." })]);
  assert.equal(s.outcome, "regressed"); assert.equal(s.evidence[0].rule, "cause"); assert.match(s.evidence[0].text, /Bug #50.*Caused by #1/); assert.equal(s.evidence[0].url, "https://example/50");
});
test("regression: 'introduced by', 'regression from', 'broke', 'culprit' with #n, URL or SHA", () => {
  for (const body of ["Introduced by o/r#1.", "Regression from https://github.com/o/r/pull/1", "This broke after 1dd65ed landed", "Culprit: #1", "regression in 97d552c4 (head)"])
    assert.equal(outcome([ev("bug", { title: "x", body })]).outcome, "regressed", body);
});
test("regression: negated or unrelated attribution doesn't count", () => {
  for (const body of ["Not caused by #1; same failure on main.", "This wasn't introduced by #1.", "Caused by #2.", "Introduced by this PR. See https://github.com/o/r/issues/1999#issuecomment-1", "Caused by a flaky runner. See #1 for context"])
    assert.equal(outcome([ev("bug", { title: "x", body })]).outcome, "accepted", body);
});
test("regression: the closing issue's number isn't the PR's", () => assert.equal(outcome([ev("bug", { body: "Caused by #9" })]).outcome, "accepted"));
test("regression: a revert PR naming the PR → regressed", () => {
  const s = outcome([ev("pr", { number: 60, title: 'Revert "Round totals (#1)"', body: "Reverts o/r#1" })]);
  assert.equal(s.outcome, "regressed"); assert.equal(s.evidence[0].rule, "revert"); assert.match(s.evidence[0].text, /Reverted by PR #60/);
});
test("regression: a revert commit naming the merge SHA → regressed", () => {
  const s = outcome([ev("commit", { number: null, sha: "abcdef0123456789abcdef0123456789abcdef01", title: 'Revert "Round totals"', body: 'Revert "Round totals"\n\nThis reverts commit 1dd65eddc152be81411cb1255ecf36005a258f85.' })]);
  assert.equal(s.outcome, "regressed"); assert.match(s.evidence[0].text, /commit abcdef0/);
});
test("regression: a PR that mentions #1 without 'Revert' first, or reverts another PR → accepted", () => {
  assert.equal(outcome([ev("pr", { number: 61, title: "Don't revert #1; adjust docs", body: "" })]).outcome, "accepted");
  assert.equal(outcome([ev("pr", { number: 62, title: 'Revert "Other (#7)"', body: "Reverts o/r#7. Related: #1" })]).outcome, "accepted");
});
test("regression: a hotfix PR whose body attributes cause → regressed", () =>
  assert.equal(outcome([ev("pr", { number: 63, title: "Fix totals", body: "Fixes #70. Regression from #1." })]).outcome, "regressed"));
test("regression: a Bug labeled regression that links the PR → regressed; linking only its issue → accepted", () => {
  assert.equal(outcome([ev("bug", { labels: ["regression"], title: "Totals off", body: "After https://github.com/o/r/pull/1 merged" })]).outcome, "regressed");
  assert.equal(outcome([ev("bug", { labels: ["regression"], title: "Totals off", body: "Related to #9" })]).outcome, "accepted");
});
test("regression: evidence outside the window, or before the merge, doesn't count", () => {
  assert.equal(outcome([ev("bug", { body: "Caused by #1", createdAt: now - 5 * D })]).outcome, "accepted");
  assert.equal(outcome([ev("bug", { body: "Caused by #1", createdAt: now - 45 * D })]).outcome, "accepted");
});
test("regression: a PR is never its own evidence", () =>
  assert.equal(outcome([ev("pr", { number: 1, title: "Revert old approach (#1)", body: "Regression from #1" })]).outcome, "accepted"));
test("settle: merged 10 days ago → pending stabilization", () => assert.equal(M.settle(pr({ mergedAt: now - 10 * D }), [], [], now, 28).outcome, "pending"));
test("settle: merged via a train; dropped with an earlier closed train → corrected", () => {
  const p = pr({ mergedAt: null, state: "CLOSED" });
  const s = M.settle(p, [{ t: { number: 7, state: "CLOSED", mergedAt: null }, role: "included" }, { t: { number: 8, state: "MERGED", mergedAt: now - 35 * D }, role: "included" }], [], now, 28);
  assert.equal(s.via, "train"); assert.equal(s.outcome, "corrected");
});
test("settle: left out of a train for a failure → corrected; for an administrative reason → not", () => {
  const t = { number: 7, state: "MERGED", mergedAt: now - 50 * D };
  assert.equal(M.settle(pr(), [{ t, role: "left", reason: "new failure uniquely introduced by this PR", failure: true }], [], now, 28).outcome, "corrected");
  assert.equal(M.settle(pr(), [{ t, role: "left", reason: "head changed after Ready", failure: false }], [], now, 28).outcome, "accepted");
});

// ---------- train PR bodies (the multipli format, until train-metadata exists) ----------
const TRAIN_BODY = `Promotion run: \`train/2026-11-17-1330\`.

Included PRs, in creation order:

| PR | Pinned head | Closing issue |
| --- | --- | --- |
| #2059 | \`97d552c\` | #1761 |
| #2062 | \`095068a\` | #1838 |

Left out:

- #2055, #2058, #2065: head changed after Ready.
- #2056: closing issue was already Not Ready.
- #2069: New QA-slot barrier failure, reproduced at original and prefix13; uniquely introduced by this PR. [Recorded finding](https://github.com/o/r/issues/1999#issuecomment-6958131199).

Confirmed culprits: #2069 — \`gate\`.

| Row | Start UTC | End UTC | Wall seconds | Result |
| --- | --- | --- | ---: | --- |
| gate | 19:29:30 | 19:36:46 | 436.09 | BASELINE |`;
test("parseTrainBody: included table and left-out list with reasons", () => {
  const b = M.parseTrainBody(TRAIN_BODY);
  assert.deepEqual(b.included, [2059, 2062]);
  assert.deepEqual(b.leftOut.map((x) => [x.pr, x.failure]), [[2055, false], [2058, false], [2065, false], [2056, false], [2069, true]]);
});
test("funnel: train stages derived from the train (no matching checks)", () => {
  const body = M.parseTrainBody(TRAIN_BODY);
  const train = { repo: "o/r", number: 2185, createdAt: now - 50 * D, mergedAt: now - 49 * D, state: "MERGED", checks: [{ name: "CodeQL", ok: true }], body, meta: null };
  const closed = { repo: "o/r", number: 2153, createdAt: now - 52 * D, mergedAt: null, state: "CLOSED", checks: [], body: { included: [2062], leftOut: [] }, meta: null };
  const mk = (number) => ({ ...pr({ number, mergedAt: now - 49 * D }), verdicts: [{ verdict: "Ready", at: now - 51 * D, source: "marker" }] });
  const m = M.buildRoi({ now, periodDays: 90, conf: { stabilizationDays: 28, enablementLabels: [], enablementLifeDays: 182, trainChecks: { build: null, matrix: null } }, prs: [mk(2059), mk(2062), mk(2069)], trains: [train, closed], evidence: {}, ledger: [], inference: [], earliest: now - 100 * D });
  const [, build, matrix] = m.funnel.stages;
  // build: 2059 included, 2062's first train (2153) included it, 2069 left out for a failure → 2/3
  assert.equal(build.reached, 3); assert.equal(build.passed, 2);
  // matrix: 2059's train merged, 2062's first train closed → 1/2
  assert.equal(matrix.reached, 2); assert.equal(matrix.passed, 1);
  assert.match(build.note, /included in the first train/);
  // 2062 was dropped with a closed train and 2069 left out for a failure: corrective cycles.
  assert.deepEqual(m.cur.settled.map((s) => s.outcome), ["accepted", "corrected", "corrected"]);
});
test("funnel: stabilization counts merges still inside their window as passing for now, so the rolled rate isn't 0", () => {
  const mk = (number, daysAgo) => ({ ...pr({ number, mergedAt: now - daysAgo * D, createdAt: now - (daysAgo + 1) * D }), verdicts: [{ verdict: "Ready", at: now - (daysAgo + 1) * D, source: "marker" }] });
  const m = M.buildRoi({ now, periodDays: 90, conf: { stabilizationDays: 28, enablementLabels: [], enablementLifeDays: 182, trainChecks: { build: null, matrix: null } },
    prs: [mk(1, 60), mk(2, 10), mk(3, 5)], trains: [], evidence: {}, ledger: [], inference: [], earliest: now - 100 * D });
  const stab = m.funnel.stages[3];
  assert.equal(stab.reached, 3); assert.equal(stab.passed, 3); assert.equal(stab.provisional, 2);
  assert.ok(m.funnel.rolled > 0);
});
test("funnel row text states what fell out, not the pass rate alone", () => {
  assert.equal(M.stageFallout({ reached: 12, passed: 12 }).text, "0 of 12 fell out · 100% pass");
  assert.equal(M.stageFallout({ reached: 12, passed: 12 }).lost, 0);
  assert.equal(M.stageFallout({ reached: 3, passed: 2 }).text, "1 of 3 fell out · 67% pass");
  assert.equal(M.stageFallout({ reached: 4, passed: 0 }).text, "4 of 4 fell out · 0% pass");
  assert.equal(M.stageFallout({ reached: 0, passed: 0 }).text, "no data");
  assert.equal(M.stageFallout({ reached: 0, passed: 0 }).lost, null);
});
test("GitHub's billed cost is a TCAD line: inside the period, watched repos and org-wide lines, raising U", () => {
  const conf = { stabilizationDays: 28, enablementLabels: [], enablementLifeDays: 182, trainChecks: {} };
  const prs = [pr({ number: 1, createdAt: now - 20 * D, mergedAt: now - 19 * D }), pr({ number: 2, createdAt: now - 10 * D, mergedAt: now - 9 * D })];
  const github = { repos: ["r"], owners: [{ owner: "o", kind: "org" }], items: [
    { at: now - 5 * D, product: "actions", repo: "r", net: 30 },
    { at: now - 6 * D, product: "ghas", repo: "", net: 20 },
    { at: now - 6 * D, product: "actions", repo: "not-watched", net: 500 },
    { at: now - 200 * D, product: "actions", repo: "r", net: 900 },
  ] };
  const base = M.buildRoi({ now, periodDays: 30, conf, prs, trains: [], evidence: {}, ledger: [], inference: [], earliest: now - 100 * D });
  const m = M.buildRoi({ now, periodDays: 30, conf, prs, trains: [], evidence: {}, ledger: [], inference: [], earliest: now - 100 * D, github });
  assert.equal(m.cur.costs.gh, 50);
  assert.deepEqual(m.cur.direct.ghByProduct, { Actions: 30, "Advanced Security": 20 });
  assert.equal(m.cur.total - base.cur.total, 50);
  assert.ok(m.cur.U > (base.cur.U ?? 0));
  assert.equal(m.trend.reduce((a, b) => a + (b.costs?.gh || 0), 0), 50, "the trend's buckets carry it too");
});
test("CI: billed Actions dollars shared by runner minutes; each PR and train gets its own, and its harness pays it", () => {
  const conf = { stabilizationDays: 28, enablementLabels: [], enablementLifeDays: 182, trainChecks: {}, costAttribution: "active" };
  const meta = (harness, model, active) => ({ agents: [{ role: "developer", harness, model, activeSeconds: active }] });
  const prs = [pr({ number: 1, repo: "o/r", createdAt: now - 20 * D, mergedAt: now - 19 * D, meta: meta("codex", "gpt-6-astra", 100) }),
    pr({ number: 2, repo: "o/r", createdAt: now - 10 * D, mergedAt: now - 9 * D, meta: meta("claude-code", "claude-opus-5-5", 100) })];
  const trains = [{ repo: "o/r", number: 50, createdAt: now - 8 * D, mergedAt: now - 7 * D, state: "MERGED", checks: [], body: { included: [2], leftOut: [] }, meta: null }];
  const github = { repos: ["r"], owners: [], items: [{ at: now - 5 * D, product: "actions", repo: "r", net: 100 }] };
  const ci = { from: now - 400 * D, runs: [
    { repo: "o/r", at: now - 19.5 * D, pr: 1, minutes: 60, weighted: 60 },
    { repo: "o/r", at: now - 9.5 * D, pr: 2, minutes: 20, weighted: 20 },
    { repo: "o/r", at: now - 7.5 * D, pr: 50, minutes: 10, weighted: 10 },
    { repo: "o/r", at: now - 3 * D, pr: null, minutes: 10, weighted: 10 },
    { repo: "o/r", at: now - 300 * D, pr: 1, minutes: 999, weighted: 999 },
  ] };
  const m = M.buildRoi({ now, periodDays: 30, conf, prs, trains, evidence: {}, ledger: [], inference: [], earliest: now - 100 * D, github, ci });
  const c = m.cur.ci;
  assert.equal(c.minutes, 100);
  assert.equal(c.byKind.task.minutes, 80); assert.equal(c.byKind.train.minutes, 10); assert.equal(c.byKind.other.minutes, 10);
  assert.equal(c.perPr.get("o/r#1").cost, 60); assert.equal(c.perPr.get("o/r#50").cost, 10);
  assert.ok(c.covered);
  // Same active time, so the shared rest splits evenly; codex's PR used 3× the CI.
  const codex = m.agents.rows.find((r) => r.key.startsWith("codex")), claude = m.agents.rows.find((r) => r.key.startsWith("claude"));
  assert.ok(Math.abs((codex.cost - claude.cost) - (60 - 20)) < 1e-9, "the difference is their own CI");
  assert.ok(Math.abs(codex.cost + claude.cost - m.cur.total) < 1e-9, "nothing lost or counted twice");
  assert.equal(m.trend.reduce((a, b) => a + b.ci.task, 0), 80);
});
const isoDayOf = (ms) => new Date(ms).toISOString().slice(0, 10);
test("your time: oversight starts at the first PR; merges in an automated batch aren't yours; cash leaves your time out", () => {
  const conf = { stabilizationDays: 28, enablementLabels: [], enablementLifeDays: 182, trainChecks: {}, loadedRate: 100, oversightHoursWeekly: 7,
    humanMinutes: { question: 0, merge: 6, train: 0, alert: 0 }, licenses: [{ name: "Plan", monthly: 300 }], mergesByHand: true };
  const t0 = now - 14 * D; // the first PR, two weeks ago, in a 90-day period
  const batch = [0, 1, 2].map((i) => pr({ number: 10 + i, createdAt: t0 + i * 3600000, mergedAt: now - 5 * D + i * 60000 }));
  const byHand = [pr({ number: 20, createdAt: t0, mergedAt: now - 3 * D }), pr({ number: 21, createdAt: t0, mergedAt: now - 2 * D })];
  const m = M.buildRoi({ now, periodDays: 90, conf, prs: [...batch, ...byHand], trains: [], evidence: {}, ledger: [], inference: [], earliest: null });
  const c = m.cur;
  assert.equal(c.events.merge, 2); assert.equal(c.events.mergeAutomated, 3);
  assert.ok(Math.abs(c.direct.human.oversightDays - 14) < 1e-6, "oversight from the first PR, not the whole 90 days");
  assert.ok(Math.abs(c.costs.hum - (2 * 6 / 60 + 14) * 100) < 1e-6);
  assert.ok(Math.abs(c.cash - c.costs.lic) < 1e-9, "cash: the plan only");
  assert.equal(c.Ucash, c.cash / c.A);
  const m2 = M.buildRoi({ now, periodDays: 90, conf: { ...conf, oversightFrom: isoDayOf(now - 30 * D) }, prs: [...batch, ...byHand], trains: [], evidence: {}, ledger: [], inference: [], earliest: null });
  assert.ok(Math.abs(m2.cur.direct.human.oversightDays - 30) < 1e-6, "roi.oversightFrom overrides");
});
test("settle: closed unmerged → rejected; open → open", () => {
  assert.equal(M.settle(pr({ mergedAt: null, state: "CLOSED" }), [], [], now, 28).outcome, "rejected");
  assert.equal(M.settle(pr({ mergedAt: null, state: "OPEN" }), [], [], now, 28).outcome, "open");
});
test("acceptance: merged-first-time PRs inside the window count, provisionally; A = O × R", () => {
  const a = M.acceptance([{ outcome: "accepted" }, { outcome: "accepted" }, { outcome: "corrected" }, { outcome: "rejected" },
    { outcome: "pending", corrective: false }, { outcome: "pending", corrective: true }, { outcome: "open" }]);
  // decided = 2 accepted + corrected + rejected + 2 pending = 6; accepted 2 + 1 provisional = 3
  assert.equal(a.O, 7); assert.equal(a.decided, 6); assert.equal(a.counts.provisional, 1); assert.equal(a.R, 0.5); assert.equal(a.A, 3.5);
});
test("parseTrainBody reads the trains' own format: '## Included PRs' and '- #n — sha — …' lines", () => {
  const body = "Train: `train/2026-11-20-1330`\n\n## Included PRs\n\n- #2123 — `b8c4ff7ba19648489e5f5472d0f958b99c8eb5ac` — closing issue #1998; Ready.\n- #2124 — `015231d8` — closing issue #1774.\n\nLeft out: none. Culprit PRs: none confirmed.\n\n## Matrix timing\n\n| Row | Start |\n";
  const t = M.parseTrainBody(body);
  assert.deepEqual(t.included, [2123, 2124]); assert.deepEqual(t.leftOut, []);
  const t2 = M.parseTrainBody("**Included PRs**\n| #5 | abc |\n\nLeft out:\n- #7: conflicts with #5 in shared/x.ts\n");
  assert.deepEqual(t2.included, [5]); assert.equal(t2.leftOut[0].pr, 7);
});

// ---------- parsing ----------
test("parseBlock reads the block when a cut-off copy of its start comes first (how the snapshot kept long bodies)", () => {
  const block = '<!-- pr-metadata:\n{\n  "schemaVersion": 1,\n  "agents": []\n}\n-->';
  const body = `${"x".repeat(50)}\n${block.slice(0, 30)}\n…\n${block}\n\n`;
  assert.deepEqual(M.parseBlock(body, "pr-metadata"), { schemaVersion: 1, agents: [] });
});
test("parseBlock reads the last pr-metadata block", () => {
  const body = "text\n<!-- pr-metadata:\n{\"schemaVersion\":1,\"agents\":[]}\n-->\n";
  assert.deepEqual(M.parseBlock(body, "pr-metadata"), { schemaVersion: 1, agents: [] });
  assert.equal(M.parseBlock("none", "pr-metadata"), null);
});
test("parseVerdicts: markers win over loose comments", () => {
  const v = M.parseVerdicts([{ body: "This is Not Ready yet", createdAt: "2026-11-01T00:00:00Z" },
    { body: `<!-- review-verdict head=${"a".repeat(40)} verdict=Ready at=2026-11-02T00:00:00Z -->`, createdAt: "2026-11-02T00:00:00Z" }]);
  assert.equal(v.length, 1); assert.equal(v[0].verdict, "Ready"); assert.equal(v[0].source, "marker");
  const loose = M.parseVerdicts([{ body: "Not Ready: tests fail", createdAt: "2026-11-01T00:00:00Z" }]);
  assert.equal(loose[0].verdict, "Not Ready"); assert.equal(loose[0].source, "comment");
});
test("referencedNumbers: #n, same-repo URLs and owner/repo#n", () => {
  const r = M.referencedNumbers("Fixes #12, see https://github.com/o/r/pull/34 and o/x#5 and o/r#77 and &#39;", "o/r");
  assert.ok(r.has(12) && r.has(34) && r.has(77) && !r.has(5) && !r.has(39));
});
test("taskType", () => {
  assert.equal(M.taskType({ labels: ["documentation"] }), "documentation");
  assert.equal(M.taskType({ labels: [], closing: [{ type: "Bug", labels: [] }] }), "bug");
  assert.equal(M.taskType({ labels: ["stream:tools"] }), "tooling/chore");
  assert.equal(M.taskType({ labels: [], closing: [{ type: "Feature", labels: [] }] }), "feature");
});
test("apportion / amortize", () => {
  near(M.apportion(100, M.MONTH_DAYS), 100, 1e-9);
  near(M.amortize(182, 0, 182, 0, 30 * D), 30, 1e-9);
  near(M.amortize(182, 0, 182, 170 * D, 200 * D), 12, 1e-9);
});
test("tokenPrice: per million, cache writes as input, reasoning as output", () =>
  near(M.tokenPrice({ input: 1e6, cachedInput: 2e6, cacheWrite: 1e6, output: 1e6, reasoning: 1e6 }, { input: 3, cachedInput: 0.3, output: 15 }), 3 + 0.6 + 3 + 30, 1e-9));

test("cached tokens use the input price when unspecified and honor an explicit zero price", () => {
  const tokens = { cachedInput: 2e6 };
  assert.equal(M.tokenPrice(tokens, { input: 3 }), 6);
  assert.equal(M.tokenPrice(tokens, { input: 3, cachedInput: 0 }), 0);
  assert.equal(M.tokenPrice(tokens, null), null);
});

test("API pricing uses the most specific configured model rate and leaves unknown models unpriced", () => {
  const prices = { example: { input: 1 }, "Example-Pro": { input: 3 } };
  assert.equal(M.priceFor(prices, "example-pro"), prices["Example-Pro"]);
  assert.equal(M.priceFor(prices, "EXAMPLE-PRO-2026"), prices["Example-Pro"]);
  assert.equal(M.priceFor(prices, "unknown"), null);
});

// ---------- local models: estimated API-equivalent cost avoided (hand-computed) ----------
// qwen3-4b on "mini" displaces claude-haiku at $1 in / $5 out per million.
// Day 1: two up samples (10 min): 1,500,000 prompt + 300,000 output → gross 1.5 + 1.5 = $3.00.
//   power: 30 W × 1/6 h × $0.15/kWh = $0.00075; hardware $1,461 over 48 months = $1.00/day.
//   net = 3 − 0.00075 − 1 = $1.99925.
// Day 2: no samples, hardware still $1.00 → net −$1.00, cumulative $0.99925.
test("localSavings: hand example", () => {
  const lines = [
    { at: "2026-11-19T10:00:00Z", machine: "mini", model: "qwen3-4b", promptTokens: 1000000, outputTokens: 200000, up: true },
    { at: "2026-11-19T10:05:00Z", machine: "mini", model: "qwen3-4b", promptTokens: 500000, outputTokens: 100000, up: true },
    { at: "2026-11-19T10:10:00Z", machine: "mini", model: "qwen3-4b", promptTokens: 0, outputTokens: 0, up: false },
  ];
  const conf = { apiEquivalent: { "claude-haiku": { input: 1, cachedInput: 0.1, output: 5 } }, localDefaultDisplaces: "claude-haiku",
    localCost: { mini: { watts: 30, kwhPrice: 0.15, hardware: 1461, lifeMonths: 48 } } };
  const r = M.localSavings(lines, conf, ["2026-11-19", "2026-11-20"]);
  near(r.series[0].gross, 3, 1e-9, "gross"); near(r.series[0].upHours, 1 / 6, 1e-9, "up");
  near(r.series[0].power, 0.00075, 1e-12, "power"); near(r.series[0].hardware, 1, 1e-9, "hw");
  near(r.series[0].net, 1.99925, 1e-9, "net d1"); near(r.series[1].net, -1, 1e-9, "net d2");
  near(r.series[1].cumulative, 0.99925, 1e-9, "cum"); near(r.total.net, 0.99925, 1e-9, "total");
  assert.equal(r.models[0].prompt, 1500000); near(r.models[0].gross, 3, 1e-9);
});
test("localSavings: no prices → tokens only, model listed as unpriced", () => {
  const r = M.localSavings([{ at: "2026-11-19T10:00:00Z", machine: "m", model: "x", promptTokens: 10, outputTokens: 5, up: true }], {}, ["2026-11-19"]);
  assert.equal(r.total.gross, 0); assert.deepEqual(r.unpriced, ["x"]); assert.equal(r.total.prompt, 10);
});

// ---------- the whole model, with no data and with some ----------
const conf = { stabilizationDays: 28, enablementLabels: ["tooling", "stream:tools"], enablementLifeDays: 182, licenses: [{ name: "Max", monthly: 200 }],
  computeMonthly: 0, loadedRate: 100, humanHoursMonthly: 10, trainChecks: { build: "build", matrix: "matrix" }, costAttribution: "active" };
test("buildRoi: no data at all", () => {
  const m = M.buildRoi({ now, periodDays: 30, conf: { ...conf, apiEquivalent: { example: {input: 1} } }, prs: [], trains: [], evidence: {}, ledger: [], inference: [] });
  assert.ok(m.trend.every(bucket => bucket.apiEq === null), "missing usage cannot be priced at zero");
  assert.equal(m.cur.O, 0); assert.equal(m.cur.U, null); assert.ok(m.warnings.some((w) => w.kind === "month"));
});
test("buildRoi: some data", () => {
  const meta = { agents: [{ role: "developer", harness: "Claude Code", model: "claude-opus-5-5", activeSeconds: 3600, tokens: { input: 100, output: 10 } }],
    attribution: { contributionBand: "75-99%", retained: { agentLines: 90, humanLines: 10, unattributedLines: 0, totalLines: 100 } } };
  const prs = [
    pr({ number: 1, createdAt: now - 80 * D, mergedAt: now - 70 * D, meta }),
    pr({ number: 2, createdAt: now - 75 * D, mergedAt: now - 60 * D, meta, verdicts: [{ verdict: "Not Ready", at: now - 70 * D }] }),
    pr({ number: 3, createdAt: now - 20 * D, mergedAt: now - 5 * D, meta }),
    pr({ number: 4, createdAt: now - 85 * D, mergedAt: now - 80 * D, labels: ["tooling"], meta }),
  ];
  const ledger = [{ day: "2026-10-01", harness: "claude-code", role: "developer", activeSeconds: 7200, models: [{ model: "claude-opus-5-5", calls: 3 }], tokens: { input: 1000, output: 100 } }];
  const m = M.buildRoi({ now, periodDays: 90, conf: { ...conf, baselineUnitCost: 500, baselineNote: "test" }, prs, trains: [], evidence: {}, ledger, inference: [], earliest: now - 200 * D });
  assert.equal(m.cur.O, 4); assert.equal(m.cur.counts.pending, 1); assert.equal(m.cur.counts.accepted, 2); assert.equal(m.cur.counts.corrected, 1);
  // The pending PR merged with no corrective cycle, so it counts provisionally: 3 of 4 decided.
  assert.equal(m.cur.counts.provisional, 1); near(m.cur.R, 3 / 4, 1e-9); near(m.cur.A, 4 * 3 / 4, 1e-9);
  assert.ok(m.cur.total > 0 && m.cur.U > 0); assert.ok(m.cur.costs.ena > 0, "enablement amortized");
  near(m.cur.total, m.cur.directTotal - m.cur.ena.inP + m.cur.costs.ena, 1e-6, "accrual");
  assert.equal(m.agents.rows[0].key, "claude-code · claude-opus-5-5");
});

test("buildRoi: active hours and tokens are grouped by the agent the ledger records, never folded into a role", () => {
  const row = (agent, role, harness, hours, input) => ({ day: "2026-10-01", harness, ...(agent === undefined ? {} : { agent }), role,
    activeSeconds: hours * 3600, models: [{ model: "m", calls: 1 }], tokens: { input, output: 0 } });
  const ledger = [
    row("typescript-developer", "developer", "claude-code", 2, 1000),
    row("csharp-api-developer", "developer", "claude-code", 1, 500),
    row("typescript-developer", "developer", "claude-code", 1, 100),
    row("unknown", "unknown", "codex", 3, 7000),
    row("unknown", "unknown", "claude-code", 0.5, 50),
    row(undefined, "qa-analyst", "claude-code", 0.25, 10), // written before the ledger had `agent`
  ];
  const m = M.buildRoi({ now, periodDays: 90, conf, prs: [], trains: [], evidence: {}, ledger, inference: [], earliest: now - 200 * D });
  assert.deepEqual(m.agentHours, [ // most hours first; a tie goes by name
    { agent: "typescript-developer", hours: 3, tokens: 1100 },
    { agent: "unknown (codex)", hours: 3, tokens: 7000 },
    { agent: "csharp-api-developer", hours: 1, tokens: 500 },
    { agent: "unknown (claude-code)", hours: 0.5, tokens: 50 },
    { agent: "qa-analyst", hours: 0.25, tokens: 10 },
  ]);
});

// ---------- cost inputs: dated overages, the owner's time, flow ----------
test("overages: a month's amount counts only for the days of that month inside P", () => {
  const P0 = Date.UTC(2026, 10, 16), P1 = Date.UTC(2026, 11, 16); // Nov 16 – Dec 16 2026
  const o = M.overagesInPeriod([{ month: "2026-11", provider: "Claude", amount: 30 }, { month: "2026-12", provider: "Codex", amount: 31 }, { month: "2026-09", provider: "Claude", amount: 99 }], P0, P1);
  assert.ok(Math.abs(o.byProvider.Claude - 15) < 1e-9, String(o.byProvider.Claude)); // 15 of 30 November days
  assert.ok(Math.abs(o.byProvider.Codex - 15) < 1e-9, String(o.byProvider.Codex)); // 15 of 31 December days × 31
  assert.ok(Math.abs(o.total - 30) < 1e-9);
  assert.equal(M.overagesInPeriod(0, P0, P1).total, 0);
  assert.ok(Math.abs(M.overagesInPeriod(100, P0, P0 + 30 * M.DAY).total - M.apportion(100, 30)) < 1e-6);
});
test("human cost: events × minutes plus weekly oversight, at the loaded rate; agent time is never counted", () => {
  const h = M.humanCost({ loadedRate: 120, humanMinutes: { question: 12 }, oversightHoursWeekly: 2 }, { question: 10, merge: 6, train: 4, alert: 30 }, 14);
  // 10×12 + 6×5 + 4×0 + 30×2 = 210 minutes = 3.5 h; + 2 h × 2 weeks = 7.5 h; × $120 = $900
  assert.ok(Math.abs(h.hours - 7.5) < 1e-9, String(h.hours)); assert.ok(Math.abs(h.cost - 900) < 1e-9);
});
test("flow: opened→merged and Complete→merged hours, median and p90", () => {
  const H = 3600000, t0 = Date.UTC(2026, 10, 1);
  const s = [1, 2, 3, 4].map((i) => ({ mergedAt: t0 + 10 * i * H, pr: { createdAt: t0, completeAt: i % 2 ? t0 + 2 * H : null } }));
  const f = M.flowTimes(s, t0, t0 + 100 * H);
  assert.equal(f.merged, 4); assert.equal(f.lead.median, 30); assert.equal(f.lead.p90, 40);
  assert.equal(f.queue.n, 2); assert.equal(f.toComplete.median, 2);
});

// ---------- performance and equivalence at real scale (the app's engine is far slower than node) ----------
function bigFixture(nPr = 600, nEv = 800) {
  const now = Date.UTC(2026, 10, 20), D = M.DAY;
  const hex = (i) => (i * 2654435761 >>> 0).toString(16).padStart(8, "a") + "0".repeat(32);
  const prs = Array.from({ length: nPr }, (_, i) => ({ repo: "o/r", number: 1000 + i, createdAt: now - (i % 170) * D, mergedAt: i % 4 ? now - (i % 170 - 1) * D : null,
    state: i % 4 ? "MERGED" : "OPEN", verdicts: [], changesRequested: [], closing: [{ number: 5000 + i }], labels: i % 7 ? [] : ["tooling"], isTrain: false,
    mergeSha: hex(i).slice(0, 40), headSha: hex(i + 7).slice(0, 40), headRefName: `issue-${i}`, meta: null }));
  const evidence = { "o/r": Array.from({ length: nEv }, (_, j) => M.evidenceOf({ kind: j % 3 ? "bug" : "pr", number: 9000 + j, createdAt: now - (j % 120) * D,
    title: j % 50 ? `Baseline: gate timeout on #${1000 + (j % nPr)} and #${1000 + ((j * 7) % nPr)}` : `Revert "x (#${1000 + (j % nPr)})"`,
    body: j % 9 ? `Seen with #${1000 + ((j * 3) % nPr)}.` : `Caused by #${1000 + ((j * 11) % nPr)}.`, labels: [], url: "u" }, "o/r")) };
  return { now, prs, evidence };
}
test("indexed evidence settles every PR exactly as the full scan does", () => {
  const { now, prs, evidence } = bigFixture(200, 300);
  const idx = M.indexEvidence(evidence["o/r"]);
  for (const p of prs) {
    const a = M.settle(p, [], evidence["o/r"], now, 28), b = M.settle(p, [], idx(p), now, 28);
    assert.equal(b.outcome, a.outcome, `PR ${p.number}`); assert.equal(b.evidence.length, a.evidence.length, `PR ${p.number} evidence`);
  }
});
test("buildRoi at real scale (600 PRs, 800 evidence, 180 days) is fast", () => {
  const { now, prs, evidence } = bigFixture(600, 800);
  const conf = { stabilizationDays: 28, enablementLabels: ["tooling"], enablementLifeDays: 182, licenses: [{ name: "Max", monthly: 200 }], computeMonthly: 0, overages: [], loadedRate: 100, apiEquivalent: {}, trainChecks: {} };
  const t = performance.now();
  const m = M.buildRoi({ now, periodDays: 180, conf, prs, trains: [], evidence, ledger: [], inference: [], questions: [], alerts: [] });
  const ms = performance.now() - t;
  assert.ok(m.cur.O > 0, "O"); assert.equal(m.trend.length, 26);
  assert.ok(ms < 60, `buildRoi took ${ms.toFixed(0)} ms in node; the app's engine is many times slower`);
});

// ---------- by harness and model ----------
const devMeta = (harness, model, activeSeconds) => ({ agents: [{ role: "developer", harness, model, activeSeconds }] });
const settledPr = (n, meta, outcome) => ({ pr: { repo: "o/r", number: n, meta }, outcome });

test("a harness is one group however its name was written: 'Claude Code' (PR metadata) and 'claude-code' (ledger) are the same", () => {
  assert.equal(M.agentKey(devMeta("Claude Code", "claude-sonnet-5-5", 5), []), "claude-code · claude-sonnet-5-5");
  assert.equal(M.agentKey(null, [{ harness: "claude-code", activeSeconds: 5, models: [{ model: "claude-sonnet-5-5", calls: 3 }] }]), "claude-code · claude-sonnet-5-5");
  assert.equal(M.agentKey(devMeta("  Copilot CLI ", "gpt-6.1-sol", 5), []), "copilot-cli · gpt-6.1-sol");
});

test("byAgent merges the two spellings into one row and each comparison carries both rows it compared", () => {
  const cheap = devMeta("claude-code", "haiku", 100), cheap2 = devMeta("Claude Code", "haiku", 100), pricey = devMeta("codex", "big", 400);
  const settled = [
    ...Array.from({ length: 4 }, (_x, i) => settledPr(i, cheap, "accepted")), ...Array.from({ length: 4 }, (_x, i) => settledPr(10 + i, cheap2, i < 2 ? "accepted" : "rejected")),
    ...Array.from({ length: 10 }, (_x, i) => settledPr(20 + i, pricey, "accepted")),
  ];
  const G = M.byAgent({ settled, total: 1000, ci: null }, () => []);
  assert.equal(G.rows.filter((r) => r.key === "claude-code · haiku").length, 1, "one haiku row");
  const haiku = G.rows.find((r) => r.key === "claude-code · haiku");
  assert.equal(haiku.attempts, 8); assert.equal(haiku.decided, 8); near(haiku.R, 0.75, 1e-9);
  assert.equal(G.pairs.length, 1);
  const p = G.pairs[0];
  assert.equal(p.from, "claude-code · haiku"); assert.equal(p.to, "codex · big");
  assert.equal(p.fromRow.decided, 8); assert.equal(p.toRow.decided, 10);
  assert.ok(p.fromRow.U > 0 && p.toRow.U > 0, "both rows' cost per accepted PR");
  assert.equal(p.passes, p.toRow.U < p.fromRow.U, "the rule and the dollar comparison agree");
});

test("only the developer is judged: a PR whose agents are all non-developers has no model, and roles are listed by use", () => {
  const sec = { agents: [{ role: "security", harness: "codex", model: "gpt-6.2-sol", activeSeconds: 600, lines: { added: 5 } }] };
  const both = { agents: [{ role: "architect", harness: "codex", model: "gpt-6.2-sol", activeSeconds: 900 }, { role: "developer", harness: "claude-code", model: "opus", activeSeconds: 100 }] };
  assert.equal(M.agentKey(sec, []), "no-developer");
  assert.equal(M.agentKey(both, []), "claude-code · opus", "the developer, not the busiest agent");
  const G = M.byAgent({ settled: [settledPr(1, sec, "accepted"), settledPr(2, both, "accepted")], total: 100, ci: null }, () => []);
  assert.deepEqual(G.rows.map((r) => r.key).sort(), ["claude-code · opus", "no-developer"]);
  assert.equal(G.pairs.length, 0, "no-developer is never compared");
  const security = G.roles.find((r) => r.role === "security");
  assert.deepEqual([security.prs, security.active, security.models[0].key], [1, 600, "codex · gpt-6.2-sol"]);
  assert.equal(G.roles[0].role, "developer");
});

test("the comparison can be split by risk level, each split costed on the same basis", () => {
  const dev = (model, risk, sec = 100) => ({ agents: [{ role: "developer", harness: "claude-code", model, activeSeconds: sec }], assessments: { risk: { level: risk } } });
  const settled = [...Array.from({ length: 4 }, (_x, i) => settledPr(i, dev("haiku", "R0"), "accepted")), ...Array.from({ length: 2 }, (_x, i) => settledPr(10 + i, dev("haiku", "R2"), i ? "rejected" : "accepted")),
    ...Array.from({ length: 4 }, (_x, i) => settledPr(20 + i, dev("opus", "R2", 300), "accepted")), settledPr(30, dev("x", "R1"), "accepted"), settledPr(31, { agents: dev("x", "R1").agents }, "accepted")];
  const G = M.byAgent({ settled, total: 1000, ci: null }, () => []);
  assert.deepEqual(G.levels, ["R0", "R1", "R2", "unrated"]);
  assert.deepEqual(G.byRisk.R0.rows.map((r) => [r.key, r.attempts]), [["claude-code · haiku", 4]]);
  assert.deepEqual(G.byRisk.R2.rows.map((r) => r.key).sort(), ["claude-code · haiku", "claude-code · opus"]);
  assert.equal(G.byRisk.R2.pairs.length, 1, "compared only on R2 work");
  assert.equal(G.rows.find((r) => r.key === "claude-code · haiku").attempts, 6, "the all view merges every level");
  const sumCost = (rows) => rows.reduce((a, r) => a + r.cost, 0);
  near(sumCost(G.byRisk.R0.rows) + sumCost(G.byRisk.R1.rows) + sumCost(G.byRisk.R2.rows) + sumCost(G.byRisk.unrated.rows), sumCost(G.rows), 1e-6);
});

// ---------- one project at a time: buildRoi({ repo }) ----------
{
  const D = M.DAY, now = Date.parse("2026-12-01T00:00:00Z");
  const conf = { stabilizationDays: 28, enablementLabels: [], enablementLifeDays: 182, trainChecks: {}, costAttribution: "active", apiEquivalent: { m1: { input: 1, cachedInput: 0, output: 0 } },
    licenses: [{ name: "Plan", monthly: M.MONTH_DAYS * 10 }], computeMonthly: M.MONTH_DAYS, loadedRate: 60, oversightHoursWeekly: 7, humanMinutes: { question: 60, merge: 0, train: 0, alert: 30 },
    enablement: [{ name: "eval suite", cost: 182, date: "2026-11-21", lifeDays: 182 }] };
  const pr = (repo, n, age) => ({ repo, number: n, title: `PR ${n}`, createdAt: now - age * D, mergedAt: now - (age - 1) * D, state: "MERGED", headRefName: `b${n}`, labels: [], closing: [], verdicts: [], changesRequested: [], meta: null });
  const row = (repo, session, input) => ({ day: M.isoDay(now - 3 * D), harness: "claude-code", session, repo, branch: "b1", models: [{ model: "m1", calls: 1 }], activeSeconds: 600, tokens: { input, output: 0 } });
  const input = () => ({ now, periodDays: 30, conf, earliest: now - 200 * D, inference: [{ at: new Date(now - 2 * D).toISOString(), machine: "mini", server: "s", model: "local", promptTokens: 10, outputTokens: 5, up: true }],
    prs: [pr("org/multipli", 1, 20), pr("org/multipli", 2, 10), pr("me/glory", 1, 15), pr("me/herdr-director", 7, 12)],
    trains: [{ repo: "org/multipli", number: 50, createdAt: now - 9 * D, mergedAt: now - 8 * D, state: "MERGED", checks: [], body: { included: [2], leftOut: [] }, meta: null },
      { repo: "me/glory", number: 60, createdAt: now - 9 * D, mergedAt: now - 8 * D, state: "MERGED", checks: [], body: { included: [1], leftOut: [] }, meta: null }],
    evidence: { "org/multipli": [], "me/glory": [M.evidenceOf({ kind: "bug", number: 900, title: "Bug", body: "Caused by #1", labels: [], createdAt: now - 5 * D, url: "u" }, "me/glory")], "me/herdr-director": [] },
    questions: [{ repo: "org/multipli", number: 70, closedAt: now - 4 * D }, { repo: "me/glory", number: 71, closedAt: now - 4 * D }, { repo: "me/glory", number: 72, closedAt: now - 3 * D }],
    alerts: [{ at: now - 2 * D }, { at: now - 2 * D }],
    ledger: [row("org/multipli", "a", 1e6), row("ORG/Multipli", "b", 2e6), row("me/glory", "c", 4e6), row("me/herdr-director", "d", 8e6), row(null, "e", 16e6)],
    ci: { from: now - 400 * D, runs: [{ repo: "org/multipli", at: now - 19 * D, pr: 1, minutes: 10, weighted: 10 }, { repo: "me/glory", at: now - 14 * D, pr: 1, minutes: 30, weighted: 30 }, { repo: "me/herdr-director", at: now - 11 * D, pr: 7, minutes: 99, weighted: 99 }] },
    // one owner's billing lines: the name alone identifies the repository; the last line names none (a license)
    github: { repos: ["multipli", "glory", "herdr-director"], owners: [{ owner: "org", kind: "org" }], items: [
      { at: now - 6 * D, product: "actions", repo: "multipli", net: 5 }, { at: now - 6 * D, product: "actions", repo: "other", net: 7 }, { at: now - 6 * D, product: "ghas", repo: "", net: 11 }] } });

  test("a project's ROI counts only its own PRs, trains, Questions, ledger rows, CI runs and billed lines", () => {
    const m = M.buildRoi({ ...input(), repo: "org/multipli" });
    assert.equal(m.repo, "org/multipli");
    assert.deepEqual(m.cur.prs.map((p) => `${p.repo}#${p.number}`), ["org/multipli#1", "org/multipli#2"]);
    assert.equal(m.sources.prs, 2); assert.equal(m.sources.trains, 1);
    assert.deepEqual([...m.trainNumbers], ["org/multipli#50"]);
    assert.equal(m.cur.events.question, 1, "the other project's closed Questions are not this one's");
    assert.equal(m.cur.events.train, 1);
    assert.equal(m.cur.tokens, 3e6, "sessions whose repo is this repository, whatever its case");
    assert.equal(m.cur.apiEq, 3);
    near(m.agentHours.reduce((a, r) => a + r.hours, 0), 2 * 600 / 3600, 1e-9);
    assert.deepEqual(m.scope.ledger, { counted: 2, noRepo: 1, elsewhere: 2 });
    assert.equal(m.cur.ci.runs, 1); assert.equal(m.cur.ci.minutes, 10);
    assert.deepEqual(m.cur.direct.ghByProduct, { Actions: 5, "Advanced Security": 11 });
    assert.equal(m.cur.counts.regressed ?? 0, 0, "a bug that blames the other project's #1 is no evidence here");
  });

  test("the other project gets its own figures from the same inputs, and a repository with no rows gets none", () => {
    const g = M.buildRoi({ ...input(), repo: "me/glory" });
    assert.deepEqual(g.cur.prs.map((p) => p.number), [1]);
    assert.equal(g.cur.events.question, 2); assert.equal(g.cur.tokens, 4e6); assert.equal(g.cur.ci.minutes, 30);
    assert.equal(g.cur.counts.regressed, 1);
    assert.deepEqual(g.cur.direct.ghByProduct, { "Advanced Security": 11 }, "no line names glory; the license line names no repository");
    const none = M.buildRoi({ ...input(), repo: "me/unknown" });
    assert.equal(none.cur.O, 0); assert.equal(none.cur.tokens, 0); assert.equal(none.cur.ci.runs, 0);
  });

  test("what names no repository is carried whole and listed: plans, compute, oversight, alerts, organization lines, entered enablement", () => {
    const a = M.buildRoi({ ...input(), repo: "org/multipli" }), b = M.buildRoi({ ...input(), repo: "me/glory" });
    const by = (m) => Object.fromEntries(m.scope.unsplit.map((u) => [u.key, u.amount]));
    assert.deepEqual(Object.keys(by(a)).sort(), ["alerts", "cmp", "enaRegister", "ghOrg", "lic", "oversight"]);
    near(by(a).lic, 300, 1e-6); near(by(a).cmp, 30, 1e-6); near(by(a).ghOrg, 11, 1e-9);
    near(by(a).alerts, 60 * 2 * 30 / 60, 1e-9, "two alerts at 30 minutes");
    near(by(a).enaRegister, 10, 1e-6, "ten of the register item's 182 days");
    // Weekly oversight is the account's one figure too; it starts at each project's own first PR (20 and 15 days ago).
    near(by(a).oversight, 60 * 20, 1e-6); near(by(b).oversight, 60 * 15, 1e-6);
    const rest = (m) => { const { oversight, ...o } = by(m); return o; };
    assert.deepEqual(rest(a), rest(b), "the same amounts appear under every project");
    assert.equal(a.scope.inferenceShared, true);
    near(a.local.total.prompt, 10, 1e-9, "local inference samples name no repository: every project's together");
    // your time counted from the project's own events is split: one Question here, two there, an hour each
    near((b.cur.direct.hum - by(b).oversight) - (a.cur.direct.hum - by(a).oversight), 60, 1e-6);
  });

  test("without a repository the model is every repository's, as before, and says nothing about scope", () => {
    const m = M.buildRoi(input());
    assert.equal(m.repo, null); assert.equal(m.scope, null);
    assert.equal(m.cur.O, 4); assert.equal(m.cur.tokens, 31e6); assert.equal(m.cur.ci.runs, 3);
  });

  test("monthly hours of your time are one figure for the account, listed whole", () => {
    const m = M.buildRoi({ ...input(), conf: { ...conf, humanHoursMonthly: M.MONTH_DAYS }, repo: "org/multipli" });
    const hum = m.scope.unsplit.find((u) => u.key === "hum");
    near(hum.amount, 60 * 30, 1e-6);
    assert.equal(m.scope.unsplit.some((u) => u.key === "oversight" || u.key === "alerts"), false);
  });

  test("sameRepo ignores case and never matches a missing name; ledgerOfRepo keeps only that repository's rows", () => {
    assert.equal(M.sameRepo("Org/App", "org/app"), true);
    assert.equal(M.sameRepo(null, null), false); assert.equal(M.sameRepo("", ""), false); assert.equal(M.sameRepo("org/app", "org/app2"), false);
    assert.deepEqual(M.ledgerOfRepo([{ repo: "a/b", n: 1 }, { repo: "a/c", n: 2 }, { n: 3 }], "A/B").map((l) => l.n), [1]);
    assert.deepEqual(M.ledgerOfRepo(undefined, "a/b"), []);
  });
}


// A plan's per-month amounts: `months` {"YYYY-MM": paid} replaces `monthly` for that calendar month, and a period is
// charged each month's cost × its days inside the month ÷ the month's days. A line without `months` is unchanged.
{
  const pEnd = Date.UTC(2026, 11, 19), pStart = Date.UTC(2026, 8, 20); // 20 Sep to 19 Dec
  const figs = (l, extra = {}) => M.periodFigures({ prs: [], allPrs: [], trains: [], evidence: {} , ledger: []}, M.withAccounts({ stabilizationDays: 28, enablementLabels: [], licenses: [l], computeMonthly: 0, overages: [], ...extra }), pStart, pEnd, 90 * 86400000);
  const lic = (l) => figs(l).direct.lic;
  const part = (cost, days, inMonth) => cost * days / inMonth;
  // Sep 20-30 = 11 of 30 days, Oct 31 of 31, Nov 30 of 30, Dec 1-18 = 18 of 31 (pEnd is exclusive of the 19th)
  const fallbackSep = part(100, 11, 30), oct = 100, dec = part(250, 18, 31);
  test("plan months: 20 Sep to 19 Dec with {2026-11: 200, 2026-12: 250} charges each calendar month's cost for its days", () => {
    near(lic({ name: "P", monthly: 100, months: { "2026-11": 200, "2026-12": 250 } }), fallbackSep + oct + 200 + dec, 1e-6);
  });
  test("plan months: a month with no entry falls back to monthly", () => {
    near(lic({ name: "P", monthly: 100, months: { "2026-12": 250 } }), fallbackSep + oct + 100 + dec, 1e-6);
  });
  test("plan months: from is respected, unless that month has an explicit entry", () => {
    near(lic({ name: "P", monthly: 100, from: "2026-11", months: { "2026-12": 250 } }), 100 + dec, 1e-6);
    near(lic({ name: "P", monthly: 100, from: "2026-11", months: { "2026-10": 40 } }), part(40, 31, 31) + 100 + part(100, 18, 31), 1e-6);
  });
  test("plan months: an entry of 0 means nothing was paid that month", () => {
    near(lic({ name: "P", monthly: 100, months: { "2026-11": 0 } }), fallbackSep + oct + dec * 100 / 250, 1e-6);
  });
  test("plan months: invalid keys and amounts are ignored, and no valid entry keeps the old computation", () => {
    const bad = { "2026-13": 900, nov: 900, "2026-1": 900, "2026-11-01": 900, "2026-10": -5, "2026-09": "x", "2026-12": null };
    near(lic({ name: "P", monthly: 100, months: bad }), M.apportion(100, 90), 1e-6);
    near(lic({ name: "P", monthly: 100, months: { ...bad, "2026-11": 200 } }), fallbackSep + oct + 200 + part(100, 18, 31), 1e-6);
    for (const months of [null, [], "x", 5, {}]) near(lic({ name: "P", monthly: 100, months }), M.apportion(100, 90), 1e-6);
  });
  test("plan months: a line without months computes exactly as before", () => {
    near(lic({ name: "P", monthly: 200 }), M.apportion(200, 90), 1e-9);
    near(lic({ name: "P", monthly: 200, from: "2026-11" }), M.apportion(200, 48), 1e-9);
  });
  test("plan months: a whole month, and a period inside one month, cost that month's amount by days", () => {
    near(M.planCost({ monthly: 100, months: { "2026-11": 300 } }, Date.UTC(2026, 10, 1), Date.UTC(2026, 11, 1)), 300, 1e-9);
    near(M.planCost({ monthly: 100, months: { "2026-11": 300 } }, Date.UTC(2026, 10, 1), Date.UTC(2026, 10, 11)), 100, 1e-9);
    near(M.planCost({ monthly: 100, months: { "2026-11": 300 } }, Date.UTC(2026, 10, 5), Date.UTC(2026, 10, 5)), 0, 1e-9);
  });
  test("plan months: the per-account split charges this project its share of the per-month total", () => {
    const accountOf = M.accountResolver({ identities: [], home: "/h", repoIdentity: () => null }); // every Claude row is the default account's
    const rows = [{ harness: "claude-code", repo: "a/multi", day: "2026-12-10", tokens: { input: 60 } }, { harness: "claude-code", repo: "a/other", day: "2026-12-10", tokens: { input: 40 } }];
    const mine = rows.slice(0, 1);
    const f = M.periodFigures({ prs: [], allPrs: [], trains: [], evidence: {}, ledger: mine, allLedger: rows, accountOf },
      M.withAccounts({ stabilizationDays: 28, enablementLabels: [], licenses: [{ name: "Claude Max", monthly: 100, months: { "2026-11": 200, "2026-12": 250 } }], computeMonthly: 0, overages: [] }), pStart, pEnd, 90 * 86400000);
    near(f.direct.lic, (fallbackSep + oct + 200 + dec) * 0.6, 1e-6);
  });
}

// ---------- accounts: a subscription's cost shared by usage ----------
const row = (harness, repo, tokens, extra = {}) => ({ harness, repo, day: "2026-12-10", tokens: { input: tokens }, ...extra });
const ids = [{ key: "missional", configDir: "~/.claude-missional" }];
const idOf = { "a/multi": null, "a/glory": "missional" };
const accountOf = M.accountResolver({ identities: ids, home: "/h", repoIdentity: (r) => idOf[r] });
const split = (o) => M.splitByAccount({ names: M.accountList(ids), accountOf, ...o });

test("accounts: two projects share an account 60/40 by tokens", () => {
  const rows = [row("claude-code", "a/multi", 60), row("claude-code", "a/other", 40)];
  const a = split({ plans: { claude: 200 }, allRows: rows, mineRows: [rows[0]] }), b = split({ plans: { claude: 200 }, allRows: rows, mineRows: [rows[1]] });
  near(a.rows[0].share, 0.6, 1e-9); near(a.rows[0].charged, 120, 1e-9); near(b.rows[0].charged, 80, 1e-9);
  near(a.charged.plans + b.charged.plans, 200, 1e-9);
});
test("accounts: a project using two accounts pays each by its own share", () => {
  const rows = [row("claude-code", "a/multi", 50), row("claude-code", "a/glory", 50), row("claude-code", "a/glory", 50, { account: "~/.claude-missional" }), row("codex", "a/multi", 10)];
  const s = split({ plans: { claude: 100, codex: 20 }, overages: { "claude:missional": 40 }, allRows: rows, mineRows: [rows[0], rows[3]] });
  const by = Object.fromEntries(s.rows.map((r) => [r.account, r]));
  near(by.claude.charged, 100, 1e-9); near(by.codex.charged, 20, 1e-9); near(by["claude:missional"].charged, 0, 1e-9);
  near(s.charged.plans, 120, 1e-9); near(s.charged.overages, 0, 1e-9);
});
test("accounts: an account used only by an untracked repo charges the project nothing", () => {
  const rows = [row("claude-code", "a/stranger", 500, { account: "~/.claude-missional" })];
  const s = split({ plans: { "claude:missional": 90 }, allRows: rows, mineRows: [] });
  assert.equal(s.rows[0].charged, 0); assert.equal(s.rows[0].tokens, 500);
});
test("accounts: a repository outside the tracked projects counts in its account's denominator and is charged to no project", () => {
  assert.equal(accountOf(row("claude-code", "a/untracked", 1)), "claude"); // idOf has no entry: no configured identity, so the default account
  const rows = [row("claude-code", "a/multi", 25), row("claude-code", "a/untracked", 75)];
  const s = split({ plans: { claude: 200 }, allRows: rows, mineRows: [rows[0]] });
  near(s.rows[0].share, 0.25, 1e-9); near(s.rows[0].charged, 50, 1e-9);
});
test("accounts: a zero-usage account charges nothing and says so; no division by zero", () => {
  const s = split({ plans: { codex: 50 }, allRows: [], mineRows: [] });
  assert.equal(s.rows[0].charged, 0); assert.ok(Number.isFinite(s.rows[0].share)); assert.match(s.rows[0].note, /no usage/);
});
test("accounts: sessions of no project are reported per account and charged to none", () => {
  const rows = [row("claude-code", null, 70, { account: "~/.claude" }), row("claude-code", "a/multi", 30)];
  const s = split({ plans: { claude: 100 }, allRows: rows, mineRows: [rows[1]] });
  near(s.rows[0].charged, 30, 1e-9); assert.deepEqual(s.unattributed.map((u) => [u.account, u.tokens]), [["claude", 70]]);
});
test("accounts: a row's explicit account wins over its repository's identity; an unknown folder belongs to none", () => {
  assert.equal(accountOf(row("claude-code", "a/multi", 1, { account: "/h/.claude-missional" })), "claude:missional");
  assert.equal(accountOf(row("claude-code", "a/glory", 1)), "claude:missional");
  assert.equal(accountOf(row("claude-code", "a/multi", 1)), "claude");
  assert.equal(accountOf(row("claude-code", "a/x", 1, { account: "~/.claude-other" })), null);
  assert.equal(accountOf(row("claude-code", null, 1)), null);
  assert.equal(accountOf(row("copilot-cli", null, 1)), "copilot");
});
test("accounts: lines with no account stay whole (as before accounts)", () => {
  const f = M.periodFigures({ prs: [], allPrs: [], trains: [], evidence: {}, ledger: [row("claude-code", "a/multi", 5)] }, { stabilizationDays: 28, enablementLabels: [], licenses: [{ name: "Max", monthly: 200 }], computeMonthly: 30 }, 0, 30 * 86400000, 30 * 86400000);
  near(f.direct.lic, 200 * 30 / M.MONTH_DAYS, 1e-6); near(f.direct.cmp, 30 * 30 / M.MONTH_DAYS, 1e-6);
});
test("accounts: existing global lines read as the default Claude account's (Codex and Copilot by name), without rewriting the config", () => {
  const roi = { licenses: [{ name: "Claude Max", monthly: 200 }, { name: "ChatGPT Pro 200", monthly: 200 }, { name: "Copilot", monthly: 0 }, { name: "Seat", monthly: 5, account: "claude:missional" }],
    overages: [{ month: "2026-11", provider: "Claude", amount: 4600 }, { month: "2026-11", provider: "Codex Credits", amount: 1619.8 }], computeMonthly: 10 };
  const before = JSON.stringify(roi), c = M.withAccounts(roi);
  assert.deepEqual(c.licenses.map((l) => l.account), ["claude", "codex", "copilot", "claude:missional"]);
  assert.deepEqual(c.overages.map((o) => o.account), ["claude", "codex"]);
  assert.equal(c.computeAccount, "claude"); assert.equal(JSON.stringify(roi), before);
  assert.equal(M.withAccounts({ ...roi, computeAccount: "none" }).computeAccount, "none");
  assert.equal(M.withAccounts({ overages: 40 }).overagesAccount, "claude");
});
test("accounts: with default assignment, multipli pays its token share of the default account and Missional starts at zero cost", () => {
  const rows = [row("claude-code", "a/multi", 60), row("claude-code", "a/other", 40)];
  const conf = M.withAccounts({ stabilizationDays: 28, enablementLabels: [], licenses: [{ name: "Claude Max", monthly: 200 }], computeMonthly: 0, overages: [] });
  const f = M.periodFigures({ prs: [], allPrs: [], trains: [], evidence: {}, ledger: [rows[0]], allLedger: rows, accountOf }, conf, Date.UTC(2026, 11, 1), Date.UTC(2026, 11, 1) + M.MONTH_DAYS * 86400000, M.MONTH_DAYS * 86400000); // the rows are of 10 Dec
  near(f.direct.lic, 120, 1e-6); assert.deepEqual(f.direct.accounts.map((r) => r.account), ["claude"]);
});
test("accounts: a Herdr worktree row with no repo takes the one repository whose clone folder is named in its path", () => {
  const folders = [{ repo: "a/multi", names: ["multi"] }, { repo: "a/x", names: ["dup"] }, { repo: "a/y", names: ["dup"] }];
  const r = M.resolveRepos([{ repo: null, cwd: "/Users/u/.herdr/worktrees/multi/123-x" }, { repo: null, cwd: "/Users/u/.herdr/worktrees/dup/1" }, { repo: null, cwd: "/tmp/process-hosted-claude/slot-1/session" }], folders);
  assert.deepEqual(r.map((x) => x.repo), ["a/multi", null, null]);
});

// A plan line's optional "from" month: days before its first day aren't charged.
{
  const pEnd = Date.UTC(2026, 11, 19), pStart = pEnd - 90 * 86400000;
  const lic = (l, extra = {}) => M.periodFigures({ prs: [], allPrs: [], trains: [], evidence: {}, ledger: [] }, { stabilizationDays: 28, enablementLabels: [], licenses: [l], computeMonthly: 0, ...extra }, pStart, pEnd, 90 * 86400000).direct;
  const days = 48; // 1 Nov to 19 Dec
  test("plan from: a 90-day period ending 19 Dec charges a $200 plan from 2026-11 only for the days from 1 Nov", () => {
    near(lic({ name: "P", monthly: 200, from: "2026-11" }).lic, M.apportion(200, days), 1e-6);
  });
  test("plan from: no from is unchanged; a future from charges nothing; an invalid from is ignored", () => {
    const whole = M.apportion(200, 90);
    near(lic({ name: "P", monthly: 200 }).lic, whole, 1e-6);
    near(lic({ name: "P", monthly: 200, from: "2027-01" }).lic, 0, 1e-9);
    for (const from of ["2026-13", "nov", "", null, 5, "2026-1", "2026-11-01"]) near(lic({ name: "P", monthly: 200, from }).lic, whole, 1e-6);
    near(lic({ name: "P", monthly: 200, from: "2025-01" }).lic, whole, 1e-6);
  });
  test("plan from: an amount typed for a month before Since is charged; other earlier months stay free", () => {
    const l = { monthly: 200, from: "2026-11", months: { "2026-09": 50 } };
    near(M.planCost(l, Date.UTC(2026, 8, 1), Date.UTC(2026, 9, 1)), 50, 1e-9);
    near(M.planCost(l, Date.UTC(2026, 9, 1), Date.UTC(2026, 10, 1)), 0, 1e-9);
    near(M.planCost(l, Date.UTC(2026, 10, 1), Date.UTC(2026, 11, 1)), 200, 1e-9);
  });
  test("plan from: the per-account split uses the reduced amount", () => {
    const f = M.periodFigures({ prs: [], allPrs: [], trains: [], evidence: {}, ledger: [{ ...row("claude-code", "a/multi", 60), day: "2026-12-10" }], allLedger: [{ ...row("claude-code", "a/multi", 60), day: "2026-12-10" }, { ...row("claude-code", "a/other", 40), day: "2026-12-10" }], accountOf },
      M.withAccounts({ stabilizationDays: 28, enablementLabels: [], licenses: [{ name: "Claude Max", monthly: 200, from: "2026-11" }], computeMonthly: 0, overages: [] }), pStart, pEnd, 90 * 86400000);
    near(f.direct.lic, M.apportion(200, days) * 0.6, 1e-6);
  });
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
