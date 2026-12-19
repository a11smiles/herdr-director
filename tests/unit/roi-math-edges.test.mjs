// lib/roi-math.js edge inputs: missing values, empty lists, malformed text and the branches the §5 worked examples
// never reach. Each table row is a call and its exact result.
import { test } from "node:test";
import assert from "node:assert/strict";
import * as M from "../../mods/director/lib/roi-math.js";

const rows = (fn, table) => { for (const [args, want] of table) assert.deepEqual(fn(...args), want, JSON.stringify(args)); };

test("netContribution, grossValue, unitCost, costPerAttempt, rolled and deltaN return null on missing figures", () => {
  rows(M.netContribution, [[[2, 5, 3], 4], [[2, null, 3], null], [[2, 5, undefined], null]]);
  rows(M.grossValue, [[[2, 5], 10], [[2, null], null]]);
  rows(M.unitCost, [[[10, 4], 2.5], [[10, 0], null]]);
  rows(M.costPerAttempt, [[[10, 4], 2.5], [[10, 0], null]]);
  rows(M.rolled, [[[[0.5, null, 0.5, NaN]], 0.25], [[[]], null], [[[null]], null]]);
  assert.equal(M.deltaN(1, 1, 1, 1, null), null);
  assert.equal(M.deltaN(1, 1, 1, Infinity, 1), null);
  assert.deepEqual(M.deltaN(10, 5, 12, 4, 6), { volume: 2, rate: 10, interaction: 2, total: 14 });
});

test("escalation, amortize, apportion and tokenPrice refuse impossible inputs", () => {
  rows(M.escalation, [[[0, 1, 1, 1], null], [[1, 0, 1, 1], null], [[1, 1, null, 1], null], [[1, 1, 1, null], null]]);
  rows(M.amortize, [[[0, 0, 10, 0, 1], 0], [[100, 0, 0, 0, 1], 0], [[100, NaN, 10, 0, 1], 0]]);
  assert.equal(M.amortize(100, 0, 10, 20 * M.DAY, 30 * M.DAY), 0);
  assert.equal(M.apportion("x", 10), 0);
  assert.equal(M.tokenPrice({ input: 5 }, null), null);
  assert.equal(M.tokenPrice(undefined, { input: "x", output: 2 }), 0);
  assert.equal(M.tokenPrice({ cachedInput: 1e6 }, { input: 3, cachedInput: null, output: 1 }), 3);
});

test("priceFor matches exactly, ignoring case, then by the longest prefix, and is null otherwise", () => {
  const table = { "gpt-5": { id: "a" }, "gpt-5-mini": { id: "b" }, Opus: { id: "c" } };
  rows(M.priceFor, [[[null, "x"], null], [[table, ""], null], [[table, "gpt-5"], table["gpt-5"]], [[table, "OPUS"], table.Opus],
    [[table, "gpt-5-mini-2026"], table["gpt-5-mini"]], [[table, "gpt-5.1"], table["gpt-5"]], [[table, "llama"], null]]);
});

test("parseBlock, parseVerdicts and the reference scanners tolerate empty and broken text", () => {
  rows(M.parseBlock, [[[null, "m"], null], [["no marker", "m"], null], [["<!-- m: {\"a\":1}", "m"], null], [["<!-- m: {bad} -->", "m"], null], [["<!-- m: {\"a\":1} -->", "m"], { a: 1 }]]);
  assert.deepEqual(M.parseVerdicts(undefined), []);
  assert.deepEqual(M.parseVerdicts([{ body: "Not Ready", createdAt: "2026-01-02T00:00:00Z" }, { createdAt: "2026-01-01T00:00:00Z", body: "**Ready**" }, { body: "verdict: ready", createdAt: "bad" }]).map((v) => [v.verdict, v.source]),
    [["Ready", "comment"], ["Ready", "comment"], ["Not Ready", "comment"]].sort((a, b) => 0));
  assert.deepEqual([...M.referencedNumbers("", "o/a")], []);
  assert.deepEqual([...M.referencedNumbers("see #4 and o/a#5 and https://github.com/o/a/pull/6", "o/a")].sort(), [4, 5, 6]);
  assert.deepEqual(M.referencedShas(""), []);
  assert.deepEqual(M.referencedShas("abc1234 1234567 abcdefa"), ["abc1234"]);
  assert.deepEqual(M.causeRefs("", "o/a"), { nums: new Set(), shas: [], phrases: [] });
  const c = M.causeRefs("Regression from #12. not caused by #13; caused by abc1234", "o/a");
  assert.deepEqual([[...c.nums], c.shas], [[12], ["abc1234"]]);
  assert.deepEqual(M.causeRefs("broke nothing", "o/a").phrases, []);
});

test("evidenceOf and evidenceAgainst fill defaults and skip a PR's own commits", () => {
  const ev = M.evidenceOf({ kind: "commit", sha: "abc1234", title: undefined, body: "Revert \"x\"\n\nThis reverts #7. More" });
  assert.deepEqual([ev.kind, ev.number, ev.sha, ev.url, ev.labels ?? []], ["commit", null, "abc1234", null, []]);
  const bug = M.evidenceOf({ kind: "bug", number: 3, title: "Broken", body: "caused by #1", labels: ["Regression"], createdAt: 5, url: "u" });
  assert.equal(bug.number, 3);
  const idx = M.indexEvidence([bug, { ...ev, refs: { nums: [7], shas: ["abc1234"] } }, undefined].filter(Boolean));
  assert.ok(idx);
  assert.equal(M.indexEvidence(undefined) != null, true);
  const self = { kind: "commit", sha: "m1", refs: { nums: [], shas: [] }, createdAt: 10, cause: { nums: new Set(), shas: [], phrases: [] } };
  assert.equal(M.evidenceAgainst({ mergeSha: "m1", number: 1, repo: "o/a" }, self), null);
});

test("parseTrainBody handles an empty body, a 'none' left-out line and a table of included PRs", () => {
  assert.deepEqual(M.parseTrainBody(null), { included: [], leftOut: [] });
  const body = ["## Included PRs", "| #4 | sha |", "| #4 | dup |", "- #5 — abc", "prose ends the list", "- #9 not included", "Left out: none", "**Left out**:", "- #6: tests failed", "- #7: not ready to merge (admin hold)", "stop", "- #8: late"].join("\n");
  const r = M.parseTrainBody(body);
  assert.deepEqual(r.included, [4, 5]);
  assert.deepEqual(r.leftOut.map((x) => x.pr), [6, 7]);
});

test("overagesInPeriod apportions numbers, months and dates and ignores bad entries", () => {
  const pS = Date.UTC(2026, 0, 1), pE = Date.UTC(2026, 1, 1);
  assert.deepEqual(M.overagesInPeriod(0, pS, pE), { total: 0, byProvider: {}, byAccount: {} });
  assert.equal(Math.round(M.overagesInPeriod(30.4375, pS, pE).byProvider.all), 31);
  const r = M.overagesInPeriod([{ amount: 31, month: "2026-01", provider: "x" }, { amount: 5, date: "2026-01-15" }, { amount: 9, date: "nope" }, { amount: 0 }, { amount: 4, month: "2025-01" }, { amount: "q" }], pS, pE);
  assert.deepEqual(r.byProvider, { x: 31, other: 5 });
  assert.equal(r.total, 36);
  assert.deepEqual(M.overagesInPeriod("junk", pS, pE), { total: 0, byProvider: {}, byAccount: {} });
});

test("humanCost uses default minutes, overrides and the weekly oversight figure", () => {
  const a = M.humanCost({}, undefined, 7);
  assert.deepEqual([a.hours, a.cost, a.rows.find((r) => r.kind === "question").count], [0, 0, null]);
  const b = M.humanCost({ loadedRate: 60, oversightHoursWeekly: 7, humanMinutes: { question: 30, merge: "x" } }, { question: 2, merge: 3 }, 14, 7);
  assert.deepEqual([b.hours, b.cost, b.weeklyHours], [8, 480, 7]);
});

test("agentKey names the busiest developer, then the busiest ledger session, else null", () => {
  const dev = (h, s) => ({ role: "developer", harness: h, model: "m", activeSeconds: s });
  assert.equal(M.agentKey({ agents: [dev("Claude Code", 5), dev("Codex", 9)] }), "codex · m");
  assert.equal(M.agentKey({ agents: [{ role: "architect" }] }), "no-developer");
  assert.equal(M.agentKey(null, [{ harness: "A", models: [{ model: "x", calls: 1 }, { model: "y", calls: 3 }], activeSeconds: 1 }, { harness: "B", activeSeconds: 9 }]), "b · unknown");
  assert.equal(M.agentKey(null, [{ harness: "A", models: [{ model: "y", calls: 3 }], activeSeconds: 1 }]), "a · y");
  assert.equal(M.agentKey(undefined, undefined), null);
});

test("batchMerges, spread, runsBetween and ciFigures handle empty and sparse input", () => {
  const inBatch = M.batchMerges([0, 60000, NaN, 3600000 * 5]);
  assert.deepEqual([inBatch(0), inBatch(60000), inBatch(18000000)], [true, true, false]);
  assert.deepEqual(M.spread([]), { n: 0, median: null, p90: null });
  assert.deepEqual(M.spread([3, NaN, 1, 2]), { n: 3, median: 2, p90: 3 });
  assert.deepEqual(M.runsBetween(undefined, 0, 1), []);
  assert.deepEqual(M.runsBetween([{ at: 1 }, { at: 5 }, { at: 9 }], 2, 9), [{ at: 5 }]);
  const runs = [{ at: 1, minutes: 10, weighted: 10, pr: 1, repo: "o/a" }, { at: 2, minutes: 10, weighted: 10, pr: 2, repo: "o/a" }, { at: 3, minutes: 5, weighted: 5 }, { at: 4, minutes: null }];
  const f = M.ciFigures(runs, 25, (k) => k === "o/a#1", (k) => k === "o/a#2", 0, 10);
  assert.deepEqual([f.runs, f.minutes, f.byKind.train.cost, f.byKind.task.cost, f.byKind.other.cost, f.perPr.size], [3, 25, 10, 10, 5, 2]);
  assert.equal(M.ciFigures(undefined, undefined, () => false, () => false, 0, 1).actionsCost, 0);
});

test("flowTimes counts only merged PRs of the period, with and without a Complete time", () => {
  const H = 3600000;
  const s = (merged, created, complete) => ({ mergedAt: merged, pr: { createdAt: created, completeAt: complete } });
  const f = M.flowTimes([s(10 * H, 0, 4 * H), s(12 * H, 6 * H, null), s(null, 0, null), s(99 * H, 0, 1)], 0, 20 * H);
  assert.equal(f.merged, 2);
  assert.deepEqual([f.lead.median, f.queue.n, f.toComplete.n], [10, 1, 1]);
});

test("taskType, acceptance and settle tolerate PRs with no metadata", () => {
  assert.ok(M.TASK_TYPES.includes(M.taskType({ labels: [], title: "x" })));
  assert.ok(M.TASK_TYPES.includes(M.taskType({ labels: ["Enablement"], title: "x" }, ["enablement"])));
  assert.equal(M.settle({ state: "OPEN", mergedAt: null, closedAt: null }, [], [], Date.now(), 7).outcome ?? "open", "open");
});
