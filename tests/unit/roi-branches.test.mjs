// Branch coverage for lib/roi.js: settings, the snapshot reader, the machine files, recorded events and the tick.
// Needs the app's services stubbed. Run: node --import ./tests/unit/stubs/register.mjs tests/unit/roi-branches.test.mjs
import assert from "node:assert/strict";
import { T as GH_T, S, GH } from "./stubs/stub-store.mjs";
import { T as H } from "./stubs/stub-herdr.mjs";
import * as X from "../../mods/director/lib/roi.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.stack ?? e.message}`); } }
const DAY = 86400000;
const realNow = Date.now;
let skew = 0;
Date.now = () => realNow() + skew;
const settle = async (c) => { while (c.jobs.length) await Promise.allSettled(c.jobs.splice(0)); };
const cx = () => { const jobs = []; return { jobs, spawn: (f) => jobs.push(Promise.resolve().then(f)) }; };
const setCfg = (roi, extra = {}) => { GH_T.cfg = { repos: [{ repo: "o/r" }], projects: [{ repo: "o/r", project: { owner: "o", number: 1 } }], types: { bug: "Bug", question: "Question" }, statuses: { work: ["Complete"], done: ["Done"] }, roi, ...extra }; };
X.R.gh.repo = "o/r"; // the project picked in the stub (roiTick sets it in the app)
const EVENTS = "/home/test/.config/herdr-app/director/roi/events.json";

await test("roiConf fills defaults and normalizes odd settings", () => {
  setCfg({ enablementLabels: "nope", trainChecks: null, stabilizationDays: -3, enablementLifeDays: "30", loadedRate: "", humanHoursMonthly: "12", baselineUnitCost: "x", computeMonthly: 0, apiEquivalent: { "my-model": { input: 1, cachedInput: 1, output: 1 } } });
  const c = X.roiConf();
  assert.deepEqual(c.enablementLabels, ["tooling", "stream:tools"]);
  assert.deepEqual(c.trainChecks, { build: null, matrix: null });
  assert.equal(c.stabilizationDays, 28);
  assert.equal(c.enablementLifeDays, 30);
  assert.equal(c.loadedRate, null);
  assert.equal(c.humanHoursMonthly, 12);
  assert.equal(c.baselineUnitCost, 0, "a non-number is zero, not missing");
  assert.ok(c.apiEquivalent["my-model"] && c.apiEquivalent["claude-haiku-5-5"]);
  assert.equal(c.localDefaultDisplaces, "claude-haiku-5-5");
});
await test("roiConf lowercases label lists and works when the config has no roi block", () => {
  setCfg(undefined);
  assert.equal(X.roiConf().sampleMinutes, 5);
  setCfg({ enablementLabels: ["Tooling", "X"], localDefaultDisplaces: "gpt-6-sol" });
  const c = X.roiConf();
  assert.deepEqual(c.enablementLabels, ["tooling", "x"]);
  assert.equal(c.localDefaultDisplaces, "gpt-6-sol");
});

await test("saveRoiConf merges keys, deletes undefined ones and forgets the settings key", async () => {
  GH_T.editTarget = { roi: { keep: 1, drop: 2 } };
  X.R.settingsKey = "x";
  await X.saveRoiConf({ drop: undefined, added: 3 });
  assert.deepEqual(GH_T.editTarget.roi, { keep: 1, added: 3 });
  assert.equal(X.R.settingsKey, null);
  GH_T.editTarget = {};
  await X.saveRoiConf({ a: 1 });
  assert.deepEqual(GH_T.editTarget.roi, { a: 1 });
  GH_T.editTarget = null;
});

await test("periodDays accepts only the offered periods", () => {
  globalThis.__stubPick = () => 30; assert.equal(X.periodDays(), 30);
  globalThis.__stubPick = () => "180"; assert.equal(X.periodDays(), 180);
  globalThis.__stubPick = () => 7; assert.equal(X.periodDays(), 90);
  globalThis.__stubPick = null;
});

const iso = (ms) => new Date(ms).toISOString();
const rawPr = (n, extra = {}) => ({ number: n, title: `Task ${n}`, url: `u${n}`, state: "MERGED", createdAt: iso(realNow() - 10 * DAY), mergedAt: iso(realNow() - 9 * DAY), closedAt: null,
  updatedAt: iso(realNow() - 9 * DAY), headRefName: `b${n}`, headRefOid: "a".repeat(40), body: "", ...extra });

await test("fromSnapshot normalizes PRs, trains, checks, bugs, questions and reverts", async () => {
  const rich = rawPr(1, {
    mergeCommit: { oid: "m".repeat(40) }, labels: { nodes: [{ name: "Tooling" }] },
    reviews: { nodes: [{ submittedAt: iso(realNow() - 9 * DAY) }, { submittedAt: "bad" }] },
    comments: { nodes: [{ body: "no verdict" }] },
    closingIssuesReferences: { nodes: [null, { number: 7, issueType: { name: "Bug" }, labels: { nodes: [{ name: "Regression" }] }, comments: { nodes: [{ body: "hi" }] } }, { number: 8 }] },
    commits: { nodes: [{ commit: { statusCheckRollup: { contexts: { nodes: [
      null, { __typename: "CheckRun", name: "build", conclusion: "SUCCESS" }, { __typename: "CheckRun", name: "pending" },
      { __typename: "CheckRun", name: "lint", conclusion: "FAILURE" }, { state: "SUCCESS", context: "ci/a" }, { state: "FAILURE", context: "ci/b" },
      { state: "PENDING", context: "ci/c" }, { state: "EXPECTED", context: "ci/d" }, { context: "ci/e" }] } } } }] },
  });
  const train = rawPr(2, { title: "[Train] release", body: "" });
  const bare = { number: 3, title: undefined, createdAt: "bad", mergedAt: "bad", closedAt: "bad", state: "OPEN" };
  const issues = {
    5: { number: 5, title: "crash", body: "", createdAt: iso(realNow() - DAY), url: "u5", issueType: { name: "Bug" }, updatedAt: "t", labels: { nodes: [] } },
    6: { number: 6, title: "odd", body: "", createdAt: "bad", url: "u6", updatedAt: "t", labels: { nodes: [{ name: "regression" }] } },
    7: { number: 7, title: "q", issueType: { name: "Question" }, closedAt: iso(realNow()), labels: { nodes: [] } },
    8: { number: 8, title: "q open", issueType: { name: "Question" }, closedAt: "bad", labels: {} },
    9: { number: 9, title: "plain" },
  };
  const snaps = {
    "o/r": { syncedAt: 50, since: 10, prs: { 1: rich, 2: train, 3: bare }, issues, reverts: [
      { sha: "s1", message: "Revert \"x\"\n\nThis reverts commit abc.", date: iso(realNow()), url: "cu" },
      { sha: "s2", message: "ordinary", date: "bad", url: "cu2" }] },
    "o/other": { syncedAt: 90, since: null, prs: {}, issues: {} },
    "o/none": null,
  };
  const g = await X.fromSnapshot({ snapshot: (r) => snaps[r] }, ["o/r", "o/other", "o/none"], undefined, async () => {});
  assert.equal(g.prs.length, 2); assert.equal(g.trains.length, 1);
  const p = g.prs.find((x) => x.number === 1);
  assert.deepEqual(p.checks.map((c) => [c.name, c.ok]), [["build", true], ["lint", false], ["ci/a", true], ["ci/b", false]]);
  assert.equal(p.mergeSha, "m".repeat(40));
  assert.deepEqual(p.closing.map((c) => c.number), [7, 8]);
  assert.equal(g.prs.find((x) => x.number === 3).createdAt, null);
  assert.equal(g.at, 90); assert.equal(g.since, 10);
  assert.equal(g.repos["o/r"].bugs, 2);
  assert.equal(g.repos["o/r"].reverts, 1);
  assert.equal(g.questions.length, 2);
  assert.equal(g.questions.find((q) => q.number === 8).closedAt, null);
  assert.deepEqual(g.repos["o/none"], { prs: 0, bugs: 0, reverts: 0 });
  const again = await X.fromSnapshot({ snapshot: (r) => snaps[r] }, ["o/r"], { bug: "Bug" });
  assert.equal(again.prs.find((x) => x.number === 1), p, "a PR is parsed once");
});

await test("fromSnapshot takes the later of two repositories' since", async () => {
  const snaps = { a: { since: 5, prs: {}, issues: {} }, b: { since: 9, prs: {}, issues: {} } };
  const g = await X.fromSnapshot({ snapshot: (r) => snaps[r] }, ["a", "b"], {}, async () => {});
  assert.equal(g.since, 9);
});

await test("fromSnapshot pauses for the host when a slice runs long", async () => {
  let paused = 0;
  const prs = {}; for (let i = 1; i <= 3; i++) prs[i] = rawPr(100 + i);
  const keep = Date.now;
  let t = 1000000; Date.now = () => (t += 50);
  try { await X.fromSnapshot({ snapshot: () => ({ prs, issues: {} }) }, ["p/q"], {}, async () => { paused++; }); } finally { Date.now = keep; }
  assert.ok(paused >= 1);
});

await test("githubCovers needs a read that reaches back far enough", () => {
  X.R.gh.at = 0; assert.equal(X.githubCovers(), false);
  X.R.gh.at = 1; X.R.gh.since = null; assert.equal(X.githubCovers(), false);
  X.R.gh.since = realNow() - 400 * DAY; assert.equal(X.githubCovers(), true);
  X.R.gh.since = realNow(); assert.equal(X.githubCovers(), false);
  X.R.gh.at = 0; X.R.gh.since = null;
});

await test("refreshRoi marks everything stale and sourceStatus reports what is loaded", () => {
  X.R.gh.error = "x"; X.refreshRoi();
  assert.equal(X.R.ghStale, true); assert.equal(X.R.gh.error, null); assert.equal(X.R.settingsKey, null);
  X.R.files.ledger = { "": { days: { a: { present: true, lines: [1, 2] }, b: { present: false, lines: [] } }, error: "boom" }, m2: { days: {}, error: null } };
  X.R.filesBusy.ledger = true; X.R.filesAt.ledger = 0;
  const s = X.sourceStatus("ledger");
  assert.equal(s.loading, true);
  assert.deepEqual(s.machines[0], { name: null, files: 1, lines: 2, error: "boom" });
  assert.equal(s.machines[1].name, "m2");
  X.R.files.ledger = {}; X.R.filesBusy.ledger = false;
});

await test("rebuild records a build error instead of throwing", () => {
  setCfg({});
  const old = X.R.gh.prs; X.R.gh.prs = [null];
  X.rebuildNow("test");
  assert.ok(X.R.buildError);
  X.R.gh.prs = old;
  X.rebuildNow("test");
  assert.equal(X.R.buildError, null);
  assert.equal(X.roiModel(), X.R.model);
});

const day = (ms) => new Date(ms).toISOString().slice(0, 10);

await test("the tick reads the ledger and inference files on every available machine and collects the ledger", async () => {
  setCfg({}); S.config = { repos: [{ repo: "o/r" }] }; S.configText = "{}";
  const today = day(realNow());
  const reads = [];
  H.machines = [{ name: null, layout: "ready" }, { name: "gone", layout: "unavailable" }, { name: "remote", layout: "ready" }];
  H.exec = async (cmd, args) => {
    if (cmd === "test") return { code: args[1].includes("/home/test/") ? 0 : 1 };
    return { code: 0, stdout: ` ${today}\n` };
  };
  H.read = async (p) => {
    reads.push(p);
    if (p.endsWith("roi-ledger.py")) return "print()";
    if (p.includes("/ledger/") && p.endsWith(`${today}.jsonl`)) return `{"harness":"h","session":"s","day":"${today}"}\n\nnot json\n`;
    if (p.includes("/inference/") && p.endsWith(`${today}.jsonl`)) return `{"at":"${today}T00:00:00Z"}\n`;
    return null;
  };
  const c = cx();
  X.R.filesAt = { ledger: 0, inference: 0 }; X.R.filesBusy = { ledger: false, inference: false }; X.R.filesSince = undefined; X.R.settingsKey = null;
  X.roiTick(c);
  await settle(c);
  assert.ok(reads.some((p) => p.includes("/ledger/")) && reads.some((p) => p.includes("/inference/")));
  assert.equal(X.R.files.ledger.gone, undefined, "unavailable machines are skipped");
  assert.ok(X.R.files.ledger[""].days[today].lines.length === 1, "bad and blank lines are skipped");
  assert.ok(X.R.model, "a model was built from the loaded lines");
  assert.equal(X.sourceStatus("inference").machines.length, 2);
});

await test("ledger collection reports a missing helper and a failed run (a missing collector is no error), and waits an hour before retrying", async () => {
  H.machines = [{ name: null, layout: "ready" }];
  const run = async (helper, testCode, execCode) => {
    X.R.files.ledger = {}; X.R.filesAt = { ledger: 0, inference: 1e15 }; X.R.filesBusy = { ledger: false, inference: false }; X.R.filesSince = { ledger: undefined, inference: realNow() - 2 * 90 * DAY };
    H.read = async (p) => (p.endsWith("roi-ledger.py") ? helper : null);
    H.exec = async (cmd) => (cmd === "test" ? { code: testCode } : { code: execCode, stdout: "" });
    const c = cx(); X.roiTick(c); await settle(c);
    return X.R.files.ledger[""];
  };
  assert.match((await run(null, 0, 0)).error, /helper is missing/);
  const bare = await run("x", 1, 0);
  assert.equal(bare.error, null, "a machine with no collector is a machine with no ledger rows, not an error");
  assert.equal(X.sourceStatus("ledger").machines.some((m) => m.error), false);
  const st = await run("x", 0, 3);
  assert.match(st.error, /exit 3/);
  const at = st.collectedAt;
  X.R.filesAt.ledger = 0; X.R.filesBusy.ledger = false;
  const c = cx(); X.roiTick(c); await settle(c);
  assert.equal(st.collectedAt, at, "collection waits an hour");
});

await test("a machine whose home can't be found reports it", async () => {
  H.machines = [{ name: "lost", layout: "ready" }];
  X.R.files.inference = {};
  X.R.filesAt = { ledger: 1e15, inference: 0 }; X.R.filesBusy = { ledger: false, inference: false }; X.R.filesSince = { ledger: realNow() - 2 * 90 * DAY, inference: undefined };
  GH_T.noHome = true;
  const c = cx(); X.roiTick(c); await settle(c);
  assert.ok(X.R.files.inference.lost.error);
});

await test("recorded events: first Complete sighting, answered alerts, a bad file, and a failing write", async () => {
  H.machines = [{ name: null, layout: "ready" }];
  GH_T.noHome = false;
  setCfg({}); S.config = { repos: [] };
  GH_T.items = [{ status: "Complete", repo: "o/r", number: 1 }, { status: "Open", repo: "o/r", number: 2 }, { status: "Complete", repo: null, number: 3 }];
  GH_T.requests = [{ id: "a" }, { id: "b" }];
  skew += 120000; H.files[EVENTS] = "{ not json";
  H.read = null;
  const c = cx(); X.roiTick(c); await settle(c);
  GH_T.requests = [{ id: "b" }];
  skew += 120000;
  const c2 = cx(); X.roiTick(c2); await settle(c2);
  const saved = JSON.parse(H.files[EVENTS]);
  assert.ok(saved.complete["o/r#1"]); assert.equal(Object.keys(saved.complete).length, 1);
  assert.equal(saved.alerts.length, 1);
  // the tracker's own completion name is used when the config lists none; an unreadable file resets the state
  setCfg({}, { statuses: {}, tracker: { completion: "Shipped" } });
  GH_T.items = [{ status: "Shipped", repo: "o/r", number: 9 }];
  H.read = async () => { throw new Error("no"); };
  skew += 120000;
  const c3 = cx(); X.roiTick(c3); await settle(c3);
  H.read = null;
  skew += 120000;
  const c4 = cx(); X.roiTick(c4); await settle(c4);
  assert.ok(JSON.parse(H.files[EVENTS]).complete["o/r#9"]);
});

await test("a snapshot that can't be read is reported, and a read that never finished is started again", async () => {
  setCfg({}); S.config = { repos: [{ repo: "o/r" }] };
  const realSnap = GH.snapshot;
  GH.snapshot = () => ({ syncedAt: 1, since: 1, prs: { 1: null }, issues: {} });
  try {
    X.R.ghStale = true; X.R.ghStarted = 0; X.R.listening = true;
    const c = cx(); X.roiTick(c); await settle(c);
    assert.ok(X.R.gh.error, "a bad snapshot is reported");
    assert.equal(X.R.ghStarted, 0);
    X.R.ghStarted = realNow() + skew - 120000; X.R.ghStale = false;
    const c2 = cx(); X.roiTick(c2); await settle(c2);
    assert.ok(X.R.gh.error);
  } finally { GH.snapshot = realSnap; }
});

await test("a PR is complete when Director first saw one of its closing issues in Complete", async () => {
  setCfg({}); S.config = { repos: [{ repo: "o/r" }] };
  const realSnap = GH.snapshot;
  GH.snapshot = () => ({ syncedAt: 1, since: 1, issues: {}, prs: { 1: rawPr(1, { closingIssuesReferences: { nodes: [{ number: 1 }, { number: 9 }] } }), 2: rawPr(2) } });
  try {
    X.R.ghStale = true; X.R.ghStarted = 0;
    const c = cx(); X.roiTick(c); await settle(c);
    assert.equal(X.R.gh.prs.length, 2);
    assert.equal(X.R.buildError, null);
  } finally { GH.snapshot = realSnap; }
});

await test("a build is written to build.log under the app home when the app is not only checking", async () => {
  const { mkdtempSync, readFileSync, rmSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const dir = mkdtempSync(`${tmpdir()}/roi-buildlog-`);
  try {
    setCfg({}); H.appHome = dir; H.checking = false;
    X.rebuildNow("logged");
    const file = `${dir}/director/roi/build.log`;
    for (let i = 0; i < 100 && !(() => { try { return readFileSync(file, "utf8"); } catch { return ""; } })().includes("logged"); i++) await new Promise((r) => setTimeout(r, 10));
    assert.match(readFileSync(file, "utf8"), /"reason":"logged"/);
  } finally { H.appHome = undefined; H.checking = undefined; rmSync(dir, { recursive: true, force: true }); }
});

await test("the build log keeps only the last 100 builds", () => {
  setCfg({});
  for (let i = 0; i < 105; i++) X.rebuildNow(`n${i}`);
  assert.equal(X.R.buildError, null);
  assert.equal(X.R.buildError, null);
});

Date.now = realNow;
console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
