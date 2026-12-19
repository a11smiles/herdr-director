// ROI's builds and what it holds: one build per burst of requests (never two at once), an out-of-memory build dropping
// what it can derive and trying once more, the ledger rows kept without their text and without days outside the window.
// Run: node --import ./tests/unit/stubs/register.mjs tests/unit/roi-coalesce.test.mjs
import assert from "node:assert/strict";
import { T as GH_T, S } from "./stubs/stub-store.mjs";
import { T as H } from "./stubs/stub-herdr.mjs";
import * as X from "../../mods/director/lib/roi.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.stack ?? e.message}`); } }
const DAY = 86400000;
const cx = () => { const jobs = []; return { jobs, spawn: (f) => jobs.push(Promise.resolve().then(f)) }; };
const settle = async (c) => { while (c.jobs.length) await Promise.allSettled(c.jobs.splice(0)); };
GH_T.cfg = { repos: [{ repo: "o/r" }], projects: [{ repo: "o/r", project: { owner: "o", number: 1 } }], types: { bug: "Bug", question: "Question" }, statuses: { work: ["Complete"], done: ["Done"] }, roi: {} };
X.R.gh.repo = "o/r";

await test("completions older than the longest period and the one before it are forgotten", async () => {
  S.config = { repos: [{ repo: "o/r" }] };
  const EVENTS = "/home/test/.config/herdr-app/director/roi/events.json";
  const now = Date.now();
  H.read = null;
  H.files[EVENTS] = JSON.stringify({ schemaVersion: 1, complete: { "o/r#1": now - 600 * DAY, "o/r#2": now - 10 * DAY }, alerts: [] });
  GH_T.items = []; GH_T.requests = [];
  const c = cx(); X.roiTick(c); await settle(c); // the first tick reads the file
  const saved = JSON.parse(H.files[EVENTS]);
  assert.deepEqual(Object.keys(saved.complete), ["o/r#2"]);
});

await test("seven requests within a second build once, after the burst", () => {
  const t = Date.now();
  X.R.pending = null; X.R.model = null;
  for (const r of ["billing", "settings", "snapshot", "github", "inference", "ledger", "github"]) X.rebuild(r);
  assert.equal(X.R.model, null, "a request alone builds nothing");
  assert.equal(X.flushBuild(t + 500), false, "the burst is not over");
  assert.equal(X.R.model, null);
  assert.equal(X.flushBuild(t + X.COALESCE_MS + 10), true);
  assert.ok(X.R.model, "built");
  assert.equal(X.R.pending, null);
  assert.equal(X.flushBuild(t + 10 * X.COALESCE_MS), false, "nothing left to build");
});

await test("requests that never pause are built once MAX_WAIT_MS has passed", () => {
  X.R.pending = null;
  const t0 = Date.now();
  X.rebuild("a");
  X.R.pending.first = t0 - X.MAX_WAIT_MS - 1; // the first request is old, the last one is new
  X.R.pending.at = t0;
  assert.equal(X.flushBuild(t0 + 10), true);
});

await test("a build never starts while another is going", () => {
  X.R.pending = null;
  X.rebuild("a");
  X.R.building = true;
  assert.equal(X.flushBuild(Date.now() + 10 * X.COALESCE_MS), false);
  assert.ok(X.R.pending, "the request waits");
  X.rebuildNow("direct");                 // a direct call while building is ignored too
  X.R.building = false;
  assert.equal(X.flushBuild(Date.now() + 10 * X.COALESCE_MS), true);
});

await test("the tick starts the build in a background task, not in the timer callback", async () => {
  X.R.pending = null; X.R.settingsKey = undefined;
  X.rebuild("a");
  const before = X.R.model;
  const c = cx();
  X.R.pending.at -= 2 * X.COALESCE_MS; X.R.pending.first -= 2 * X.COALESCE_MS;
  X.roiTick(c);
  assert.equal(X.R.model, before, "not built inside the tick");
  assert.ok(c.jobs.length >= 1, "a task was started");
  await settle(c);
  assert.notEqual(X.R.model, before, "built by the task");
});

await test("an out-of-memory build drops what can be derived and builds again; one that keeps failing says so, not null", () => {
  const prs = X.R.gh.prs;
  let n = 0;
  X.R.gh.prs = [{ number: 1, get closing() { if (n++ === 0) throw null; return []; } }];
  X.R.buildError = "x";
  X.rebuildNow("oom");
  assert.equal(X.R.buildError, null, "the retry built it");
  assert.ok(X.R.model);
  X.R.gh.prs = [{ number: 1, get closing() { throw null; } }];
  X.rebuildNow("oom again");
  assert.equal(X.R.buildError, "out of memory", "not the string null");
  X.R.gh.prs = prs;
  X.rebuildNow("fine again");
  assert.equal(X.R.buildError, null);
});

await test("a failure that is not out of memory is reported as it is, without a retry", () => {
  const prs = X.R.gh.prs;
  let n = 0;
  X.R.gh.prs = [{ number: 1, get closing() { n++; throw new Error("bad data"); } }];
  X.rebuildNow("bad");
  assert.equal(X.R.buildError, "bad data");
  assert.equal(n, 1);
  X.R.gh.prs = prs;
  X.rebuildNow("ok");
});

const day = (ms) => new Date(ms).toISOString().slice(0, 10);

await test("ledger days are kept as rows only (no text), unchanged days are not parsed again, and days before the window go", async () => {
  S.config = { repos: [{ repo: "o/r" }] }; S.configText = "{}";
  const today = day(Date.now());
  const old = day(Date.now() - 400 * DAY);
  H.machines = [{ name: null, layout: "ready" }];
  let text = `{"harness":"h","session":"s","day":"${today}"}\n`;
  H.exec = async (cmd) => (cmd === "test" ? { code: 1 } : { code: 0, stdout: "" });
  H.read = async (p) => (p.includes("/ledger/") && p.endsWith(`${today}.jsonl`) ? text : p.endsWith("roi-ledger.py") ? "x" : null);
  X.R.files.ledger = { "": { home: "/home/test", days: { [old]: { at: 1, lines: [{}], sig: "1:1", present: true } }, error: null } };
  X.R.filesAt = { ledger: 0, inference: 1e15 }; X.R.filesBusy = { ledger: false, inference: false }; X.R.filesSince = undefined;
  const c = cx(); X.roiTick(c); await settle(c);
  const st = X.R.files.ledger[""];
  const d = st.days[today];
  assert.equal(d.lines.length, 1);
  assert.equal(d.text, undefined, "the file's text is not kept next to its rows");
  assert.match(d.sig, /^\d+:-?\d+$/);
  assert.equal(st.days[old], undefined, "a day outside the window is dropped");
  const rows = d.lines;
  X.R.filesAt.ledger = 0; X.R.filesBusy.ledger = false;
  const c2 = cx(); X.roiTick(c2); await settle(c2);
  assert.equal(st.days[today].lines, rows, "an unchanged day keeps its parsed rows");
  text += `{"harness":"h","session":"s2","day":"${today}"}\n`;
  X.R.filesAt.ledger = 0; X.R.filesBusy.ledger = false;
  const c3 = cx(); X.roiTick(c3); await settle(c3);
  assert.equal(st.days[today].lines.length, 2, "a changed day is read again");
});

await test("the footprint counts what is held", () => {
  const f = X.roiFootprint();
  for (const k of ["ledgerDays", "ledgerRows", "roiPrs", "parsedPrs", "model", "builds"]) assert.equal(typeof f[k], "number", k);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
