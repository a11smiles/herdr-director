// Tests for lib/roi.js (loading and rebuilding), with the app's services stubbed. Run:
//   node --import ./mods/director/test/register.mjs mods/director/lib/roi.test.mjs
import assert from "node:assert/strict";
import { T as GH, GH as SYNC } from "../test/stub-store.mjs";
import * as X from "./roi.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }
const DAY = 86400000;
const iso = (ms) => new Date(ms).toISOString();
const prNode = (n, ageDays, merged) => ({ number: n, title: `Task ${n}`, url: `u${n}`, state: merged ? "MERGED" : "OPEN", createdAt: iso(Date.now() - ageDays * DAY),
  mergedAt: merged ? iso(Date.now() - (ageDays - 1) * DAY) : null, closedAt: null, updatedAt: iso(Date.now() - ageDays * DAY), headRefName: `issue-${n}`, headRefOid: "a".repeat(40), mergeCommit: null, body: "",
  labels: { nodes: [] }, reviews: { nodes: [] }, comments: { nodes: [] }, closingIssuesReferences: { nodes: [] }, commits: { nodes: [] } });
// GitHub answers the PR search with these PRs (one page), and nothing for the other searches.
function serve(prs, { delay = 0 } = {}) {
  GH.graphql = async (q) => {
    if (delay) await new Promise((r) => setTimeout(r, delay));
    const out = {};
    for (const m of q.matchAll(/(\w+): search\(type: ISSUE, first: \d+, query: "([^"]*)"/g)) out[m[1]] = { pageInfo: { hasNextPage: false }, nodes: m[2].includes("is:pr") ? prs : [] };
    return out;
  };
}
const cx = () => { const jobs = []; return { jobs, spawn: (f) => jobs.push(Promise.resolve().then(f)) }; };
const settle = async (c) => { while (c.jobs.length) await Promise.allSettled(c.jobs.splice(0)); };

await test("ROI shows the PRs once the shared sync has them, rebuilt in the background (no GitHub calls of its own)", async () => {
  serve([prNode(1, 40, true), prNode(2, 20, true), prNode(3, 5, false)], { delay: 20 });
  X.wantRoi();
  const c = cx();
  X.roiTick(c);                  // before any sync: nothing to show yet
  await settle(c);
  assert.equal(X.R.gh.prs.length, 0);
  const calls = [];
  const real = GH.graphql; GH.graphql = (q) => { calls.push(q); return real(q); };
  await SYNC.syncAll(["o/r"]);   // the status bar's loop syncs
  const before = calls.length;
  const c2 = cx();
  X.roiTick(c2);                 // ROI notices the sync and derives from the snapshot
  await settle(c2);
  assert.equal(calls.length, before, "ROI made no GitHub calls");
  assert.equal(X.R.gh.prs.length, 3, "derived from the snapshot");
  assert.equal(X.roiModel()?.cur?.O, 3, "the model was rebuilt from them");
  GH.graphql = real;
});

await test("the timer tick never builds the model itself", async () => {
  const before = X.roiModel();
  const c = cx();
  X.roiTick(c);                  // nothing changed: no rebuild scheduled
  assert.equal(X.roiModel(), before);
  assert.equal(c.jobs.length, 0, "no work scheduled when nothing is due");
});

await test("a period change rebuilds in a background task, not in the tick", async () => {
  X.R.settingsKey = null;        // what the period picker does
  const before = X.roiModel();
  const c = cx();
  X.roiTick(c);
  assert.equal(X.roiModel(), before, "not rebuilt synchronously");
  await settle(c);
  assert.notEqual(X.roiModel(), before, "rebuilt in the task");
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
