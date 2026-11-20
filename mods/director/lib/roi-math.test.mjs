// node mods/director/lib/roi-math.test.mjs
// Reproduces "Economics of Agent Value" §5.1 and §5.2 exactly, plus hand-computed checks of the
// acceptance rules, amortization and the local-model savings estimate.
import assert from "node:assert/strict";
import * as M from "./roi-math.js";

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
const pr = (o) => ({ repo: "o/r", number: 1, createdAt: now - 60 * D, mergedAt: now - 40 * D, state: "MERGED", verdicts: [], changesRequested: [], closing: [{ number: 9 }], labels: [], ...o });
test("settle: merged, window closed, no corrective cycle, no bug → accepted", () => assert.equal(M.settle(pr(), [], [], now, 28).outcome, "accepted"));
test("settle: Not Ready before merge → corrected (not first pass)", () => assert.equal(M.settle(pr({ verdicts: [{ verdict: "Not Ready", at: now - 45 * D }] }), [], [], now, 28).outcome, "corrected"));
test("settle: Bug referencing the closing issue inside the window → regressed", () =>
  assert.equal(M.settle(pr(), [], [{ number: 50, createdAt: now - 30 * D, refs: new Set([9]) }], now, 28).outcome, "regressed"));
test("settle: Bug after the window doesn't count", () =>
  assert.equal(M.settle(pr(), [], [{ number: 50, createdAt: now - 5 * D, refs: new Set([9]) }], now, 28).outcome, "accepted"));
test("settle: merged 10 days ago → pending stabilization", () => assert.equal(M.settle(pr({ mergedAt: now - 10 * D }), [], [], now, 28).outcome, "pending"));
test("settle: merged via a train; dropped from an earlier train → corrected", () => {
  const p = pr({ mergedAt: null, state: "CLOSED" });
  const s = M.settle(p, [{ state: "CLOSED", mergedAt: null }, { state: "MERGED", mergedAt: now - 35 * D }], [], now, 28);
  assert.equal(s.via, "train"); assert.equal(s.outcome, "corrected");
});
test("settle: closed unmerged → rejected; open → open", () => {
  assert.equal(M.settle(pr({ mergedAt: null, state: "CLOSED" }), [], [], now, 28).outcome, "rejected");
  assert.equal(M.settle(pr({ mergedAt: null, state: "OPEN" }), [], [], now, 28).outcome, "open");
});
test("acceptance: R over decided only; A = O × R", () => {
  const a = M.acceptance([{ outcome: "accepted" }, { outcome: "accepted" }, { outcome: "corrected" }, { outcome: "rejected" }, { outcome: "pending" }, { outcome: "open" }]);
  assert.equal(a.O, 6); assert.equal(a.decided, 4); assert.equal(a.R, 0.5); assert.equal(a.A, 3);
});

// ---------- parsing ----------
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
test("referencedNumbers: #n and same-repo URLs", () => {
  const r = M.referencedNumbers("Fixes #12, see https://github.com/o/r/pull/34 and o/x#5 and &#39;", "o/r");
  assert.ok(r.has(12) && r.has(34) && !r.has(39));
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
  const m = M.buildRoi({ now, periodDays: 30, conf, prs: [], trains: [], bugs: {}, ledger: [], inference: [] });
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
  const m = M.buildRoi({ now, periodDays: 90, conf: { ...conf, baselineUnitCost: 500, baselineNote: "test" }, prs, trains: [], bugs: {}, ledger, inference: [], earliest: now - 200 * D });
  assert.equal(m.cur.O, 4); assert.equal(m.cur.counts.pending, 1); assert.equal(m.cur.counts.accepted, 2); assert.equal(m.cur.counts.corrected, 1);
  near(m.cur.R, 2 / 3, 1e-9); near(m.cur.A, 4 * 2 / 3, 1e-9);
  assert.ok(m.cur.total > 0 && m.cur.U > 0); assert.ok(m.cur.costs.ena > 0, "enablement amortized");
  near(m.cur.total, m.cur.directTotal - m.cur.ena.inP + m.cur.costs.ena, 1e-6, "accrual");
  assert.equal(m.retained.agentLines, 360); assert.equal(m.agents.rows[0].key, "Claude Code · claude-opus-5-5");
});

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
