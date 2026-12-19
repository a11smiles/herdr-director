// Tests for lib/roi.js (loading and rebuilding), with the app's services stubbed. Run:
//   node --import ./tests/unit/stubs/register.mjs tests/unit/roi.test.mjs
import assert from "node:assert/strict";
import { T as GH, GH as SYNC } from "./stubs/stub-store.mjs";
import * as X from "../../mods/director/lib/roi.js";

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
// A build waits for its burst to end (1 s); the tests jump past it.
const settle = async (c) => { do { while (c.jobs.length) await Promise.allSettled(c.jobs.splice(0)); X.flushBuild(Date.now() + 10000); } while (c.jobs.length); };

await test("ROI is built as soon as the shared sync has the PRs, with the view never opened (and no GitHub calls of its own)", async () => {
  serve([prNode(1, 40, true), prNode(2, 20, true), prNode(3, 5, false)], { delay: 20 });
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

await test("a sync that changed nothing doesn't rebuild; one that changed something does, on the next tick", async () => {
  await SYNC.syncAll(["o/r"]);   // same PRs: nothing changed
  const before = X.roiModel();
  let c = cx();
  X.roiTick(c);
  assert.equal(c.jobs.length, 0, "no rebuild for an unchanged sync");
  serve([prNode(1, 40, true), prNode(2, 20, true), prNode(3, 5, false), prNode(4, 1, true)]);
  await SYNC.syncAll(["o/r"]);
  c = cx();
  X.roiTick(c);
  await settle(c);
  assert.notEqual(X.roiModel(), before);
  assert.equal(X.R.gh.prs.length, 4);
});

await test("reading the snapshot pauses for the host between slices (the engine cancels long tasks) and parses each PR once", async () => {
  const prs = {};
  for (let i = 1; i <= 3000; i++) prs[i] = { ...prNode(i, 10, true), body: `Fixes #${i}. ${"word ".repeat(300)} caused by #${i + 1}` };
  const snap = { syncedAt: Date.now(), since: 0, prs, issues: {}, reverts: [] };
  const G = { snapshot: () => snap };
  let pauses = 0, longest = 0, at = Date.now();
  const pause = async () => { longest = Math.max(longest, Date.now() - at); pauses++; await new Promise((r) => setImmediate(r)); at = Date.now(); };
  const t0 = Date.now();
  const a = await X.fromSnapshot(G, ["o/r"], {}, pause);
  const first = Date.now() - t0;
  assert.ok(first < 80 || pauses > 0, `paused ${pauses} times in ${first} ms`);
  assert.ok(longest < 120, `longest slice ${longest} ms`);
  const t1 = Date.now();
  const b = await X.fromSnapshot(G, ["o/r"], {}, pause);
  assert.equal(b.prs[0], a.prs[0], "the same parsed PR, not parsed again");
  assert.ok(Date.now() - t1 < first, "the second read reuses the parsing");
  snap.prs[1] = { ...snap.prs[1], updatedAt: new Date().toISOString(), title: "Task 1 (renamed)" };
  const c = await X.fromSnapshot(G, ["o/r"], {}, pause);
  assert.equal(c.prs.find((p) => p.number === 1).title, "Task 1 (renamed)", "a changed PR is parsed again");
});

await test("a snapshot read that was cancelled (never finished) is started again", async () => {
  X.R.ghStarted = Date.now() - 61000; // as if the engine had cancelled it
  const c = cx();
  X.roiTick(c);
  assert.ok(c.jobs.length >= 1, "started again");
  await settle(c);
  assert.equal(X.R.ghStarted, 0);
});

await test("ledger and inference files are read at most 6 at a time per machine (a host allows 16 execs at once)", async () => {
  const { T: H } = await import("./stubs/stub-herdr.mjs");
  let now = 0, peak = 0, reads = 0;
  H.read = async (p) => {
    if (!p.includes("/.process/state/")) return null;
    reads++; now++; peak = Math.max(peak, now);
    await new Promise((r) => setTimeout(r, 5));
    now--; return null;
  };
  X.R.filesAt = { ledger: 0, inference: 0 }; X.R.filesBusy = { ledger: false, inference: false }; X.R.filesSince = {}; X.R.files = { ledger: {}, inference: {} };
  const c = cx();
  X.roiTick(c);
  await settle(c);
  H.read = null;
  assert.ok(reads > 12, `both kinds read many days (${reads} reads)`);
  assert.ok(peak <= 6, `at most 6 reads at once on one machine, saw ${peak}`);
});

await test("ROI collects recorded usage on a fresh installation and prices the backfilled ledger", async () => {
  const { T: host } = await import("./stubs/stub-herdr.mjs");
  const day = iso(Date.now() - 8 * DAY).slice(0, 10);
  const dir = "/home/test/.process/state/ledger";
  let collections = 0;
  X.R.files.ledger = {"":{home:"/home/test",days:{[day]:{lines:[],present:false}},collectedAt:0}};
  host.files["/home/test/.config/herdr-app/director/bin/roi-ledger.py"] = "test collector wrapper";
  host.exec = async (command, args) => {
    if (command === "python3" && args.includes("/home/test/.process/scripts/agent-ledger")) {
      collections++;
      assert.ok(args.includes(dir));
      assert.ok(args.at(-2) <= day);
      host.files[dir + "/" + day + ".jsonl"] = JSON.stringify({day, harness:"codex", session:"1", repo:"o/r", tokens:{input:1000000}, models:[{model:"gpt-6-astra", calls:1}]});
    }
    return {code:0, stdout:args.at(-2), stderr:""};
  };
  X.R.filesAt.ledger = Date.now() - 6 * 60000;
  const c = cx();
  X.roiTick(c);
  await settle(c);
  assert.equal(collections, 1);
  assert.equal(X.roiModel().cur.apiEq, 10);
  host.exec = null;
});

await test("recorded OpenAI models and Claude version spellings receive their configured per-million rates", async () => {
  const {priceFor} = await import("../../mods/director/lib/roi-math.js");
  for (const [model, input, cachedInput, output] of [
    ["gpt-6.2-astra", 8, 0.4, 40], ["gpt-6.2-sol", 2, 0.1, 10],
    ["gpt-5.6-luna", 0.2, 0.02, 1.2], ["claude-opus-5.5", 4, 0.2, 20],
  ]) assert.deepEqual(priceFor(X.DEFAULT_PRICES, model), {input, cachedInput, output}, model);
  const override = {input: 17, output: 24};
  assert.equal(priceFor({...X.DEFAULT_PRICES, "claude-opus-5.5": override}, "Claude-Opus-5.5-20261103"), override);
});

await test("ROI is built for the picked project only: a repository with no project is never read, and another pick replaces what is held", async () => {
  const snaps = { "org/multipli": [prNode(1, 9, true), prNode(2, 5, false)], "me/glory": [prNode(7, 8, true)], "me/herdr-director": [prNode(3, 4, true), prNode(4, 3, true), prNode(5, 2, true)] };
  const realSnap = SYNC.snapshot, asked = [];
  SYNC.snapshot = (repo) => { asked.push(repo); return snaps[repo] ? { syncedAt: Date.now(), since: Date.now() - 400 * DAY, issues: {}, prs: Object.fromEntries(snaps[repo].map((n) => [n.number, n])) } : null; };
  const day = iso(Date.now() - 2 * DAY).slice(0, 10);
  const line = (repo, session, input) => ({ day, harness: "codex", session, repo, tokens: { input }, models: [{ model: "gpt-6-astra", calls: 1 }] });
  const lines = [line("org/multipli", "a", 1000000), line("me/glory", "b", 2000000), line("me/herdr-director", "c", 4000000), line(undefined, "d", 8000000)];
  X.R.files.ledger = { "": { home: "/home/test", days: { [day]: { lines, present: true, text: "x" } }, collectedAt: Date.now() } };
  GH.cfg = { repos: Object.keys(snaps).map((repo) => ({ repo })), types: { bug: "Bug", question: "Question" }, statuses: { work: ["Complete"] }, roi: {},
    projects: [{ repo: "org/multipli", project: { owner: "org", number: 4 } }, { repo: "me/glory", project: { owner: "me", number: 2 } }] };
  try {
    const tick = async () => { X.R.filesAt = { ledger: Date.now(), inference: Date.now() }; const c = cx(); X.roiTick(c); await settle(c); const c2 = cx(); X.roiTick(c2); await settle(c2); };
    await tick();                                   // nothing picked: the first project
    assert.equal(X.roiRepo(), "org/multipli");
    assert.equal(X.roiModel().repo, "org/multipli");
    assert.deepEqual(X.R.gh.prs.map((p) => `${p.repo}#${p.number}`), ["org/multipli#1", "org/multipli#2"]);
    assert.equal(X.roiModel().cur.O, 2); assert.equal(X.roiModel().cur.apiEq, 10);
    GH.picked = "me/glory";
    assert.equal(X.roiModel(), null, "multipli's model is not shown as glory's while glory's is built");
    assert.equal(X.githubCovers(), false);
    await tick();
    assert.equal(X.roiModel().repo, "me/glory");
    assert.deepEqual(X.R.gh.prs.map((p) => `${p.repo}#${p.number}`), ["me/glory#7"], "the last pick's PRs are let go");
    assert.equal(X.roiModel().cur.O, 1); assert.equal(X.roiModel().cur.apiEq, 20);
    assert.deepEqual(X.roiModel().scope.ledger, { counted: 1, noRepo: 1, elsewhere: 2 });
    assert.equal(asked.includes("me/herdr-director"), false, "a repository with no project is never read");
    GH.cfg = { ...GH.cfg, projects: [] };          // no repository has a project: nothing is tracked
    await tick();
    assert.equal(X.roiRepo(), null); assert.equal(X.roiModel(), null); assert.equal(X.R.gh.prs.length, 0);
  } finally { SYNC.snapshot = realSnap; GH.cfg = undefined; GH.picked = undefined; X.R.files.ledger = {}; }
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
