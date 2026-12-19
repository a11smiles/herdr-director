// What a save of the mod leaves behind: state shared by every module version, a version taking over from the one before
// it (its timers cancelled, what it derived dropped), the bounds on every growing collection, and the out-of-memory retry.
// Through the render stand-ins for herdr, with a temp app home. Run: node --no-warnings tests/unit/store-versions.test.mjs
import { register } from "node:module";
process.removeAllListeners("warning");
register("../render/hooks.mjs", import.meta.url);
const { test, beforeEach, after } = await import("node:test");
const assert = (await import("node:assert/strict")).default;
const { mkdtempSync, mkdirSync, rmSync } = await import("node:fs");
const { tmpdir } = await import("node:os");
const { join } = await import("node:path");
const H = await import("../render/stubs/herdr.mjs");
const root = mkdtempSync(join(tmpdir(), "director-versions-"));
after(() => rmSync(root, { recursive: true, force: true }));
globalThis.__appHome = join(root, "app"); globalThis.__home = root;
const dir = join(root, "app/director");
mkdirSync(join(dir, "context"), { recursive: true });
const keepMod = await import("../../mods/director/lib/keep.js");
const st1 = await import("../../mods/director/lib/store.js");
const roi1 = await import("../../mods/director/lib/roi.js");
const { S } = st1;
// A save of store.js and roi.js: the same source evaluated again, as the engine does for a new version of a file. It
// happens after the first version is running, so the test loads it when it needs it.
let second = null;
const save2 = async () => (second ??= { st2: await import("../../mods/director/lib/store.js?save2"), roi2: await import("../../mods/director/lib/roi.js?save2") });

let calls, answers, files;
beforeEach(() => {
  calls = []; answers = []; files = new Map();
  globalThis.__read = async (p) => files.get(p) ?? null;
  globalThis.__write = async (p, t) => { files.set(p, t); return null; };
  globalThis.__exec = async (cmd, args, opts) => {
    calls.push([cmd, args, opts]);
    const hit = answers.find(([m]) => m(cmd, args, opts));
    return hit ? (typeof hit[1] === "function" ? hit[1](cmd, args, opts) : hit[1]) : { code: 0, stdout: "", stderr: "" };
  };
  globalThis.__machines = [{ name: null, layout: "ready" }];
  globalThis.__checking = false;
});
const rig = () => {
  const c = { timers: [] };
  c.cx = { spawn: (f) => Promise.resolve().then(() => f(c.cx)), notify() {}, timer: { every: (ms, f) => { const t = { ms, f, dead: false, cancel() { t.dead = true; } }; c.timers.push(t); return t; } } };
  return c;
};
const live = (c) => c.timers.filter((t) => !t.dead);
const ok = (stdout) => ({ code: 0, stdout, stderr: "" });

test("a later save takes over: the old owner's timers stop at once, the old version cannot take the loops back", async () => {
  globalThis.__checking = false;
  files.set(`${dir}/config.json`, JSON.stringify({ repos: [] }));
  S.loopBeat = 0; S.loopOwner = null; S.loopVer = undefined; S.loopTasks = undefined;
  const a = rig(), b = rig();
  st1.ensureLoops(a.cx);
  assert.equal(live(a).length, 5, "the watch timer and the four loops");
  const { st2, roi2 } = await save2();
  assert.equal(st2.S, st1.S, "one state object for all versions");
  assert.equal(st2.GH.G.repos, st1.GH.G.repos, "one copy of the GitHub snapshots");
  assert.equal(st2.RUNS.W.repos, st1.RUNS.W.repos);
  assert.equal(roi2.R.files, roi1.R.files, "one copy of the ledger rows");
  assert.notEqual(roi2.R, roi1.R, "what is derived stays per version");
  // What the old version derived (a model, the picked project's PRs) and what is shared with every version (the ledger rows).
  roi1.R.files.ledger[""] = { days: { "2026-12-01": { present: true, lines: [{ a: 1 }, { a: 2 }] } }, error: null };
  roi1.R.model = { big: true }; roi1.R.gh = { ...roi1.R.gh, repo: "o/r", prs: [{ number: 1 }] };
  const before = S.loopOwner;
  st2.ensureLoops(b.cx);                         // the new version's copy starts: its beat is fresh, but it is a newer version
  assert.notEqual(S.loopOwner, before);
  assert.equal(live(a).filter((t) => t.ms !== 10000).length, 0, "the old loops were cancelled by the takeover, not left for their next tick");
  assert.equal(live(b).length, 5);
  assert.equal(roi1.R.model, null, "what the old version derived is dropped at the takeover");
  assert.deepEqual(roi1.R.gh.prs, []);
  assert.equal(roi2.R.files.ledger[""].days["2026-12-01"].lines.length, 2, "what is shared stays");
  const owner = S.loopOwner;
  S.loopBeat = 0;                                // even a stale beat does not give the loops back to the older version
  a.timers[0].f(a.cx);                           // the old copy's watch timer
  assert.equal(S.loopOwner, owner);
  assert.equal(a.timers[0].dead, true, "and it stops itself");
  assert.equal(live(b).length, 5);
});

test("releaseOld runs each name's older releases once and keeps the newest registered", () => {
  const ran = [];
  keepMod.onRelease("probe", 10, (k) => ran.push(["old", k]));
  keepMod.onRelease("probe", 11, (k) => ran.push(["new", k]));
  keepMod.releaseOld();
  assert.deepEqual(ran, [["old", "old"]]);
  keepMod.releaseOld();
  assert.deepEqual(ran, [["old", "old"]], "nothing runs twice");
  keepMod.trimAll();
  assert.deepEqual(ran.at(-1), ["new", "trim"], "a trim runs the current versions' releases");
});

test("bound keeps the newest entries of a keyed collection", () => {
  const o = {};
  for (let i = 0; i < 10; i++) o[`k${i}`] = { at: i };
  assert.equal(st1.bound(o, 4), 6);
  assert.deepEqual(Object.keys(o).sort(), ["k6", "k7", "k8", "k9"]);
  assert.equal(st1.bound(o, 4), 0);
});

test("per-session PR details and issue specs are bounded, newest kept", async () => {
  S.prs = {}; S.specs = {};
  answers.push([(c, a) => c === "gh" && a[0] === "pr", ok(JSON.stringify({ number: 1 }))]);
  answers.push([(c, a) => c === "gh" && a[0] === "api", ok("[]")]);
  answers.push([(c, a) => c === "gh" && a[0] === "issue", ok(JSON.stringify({ title: "t" }))]);
  for (let i = 0; i < st1.BOUNDS.prs + 15; i++) await st1.loadPr({ repo: "o/r", branch: `b${i}` });
  assert.equal(Object.keys(S.prs).length, st1.BOUNDS.prs);
  assert.ok(S.prs[`o/r@b${st1.BOUNDS.prs + 14}`], "the newest is kept");
  for (let i = 0; i < st1.BOUNDS.specs + 15; i++) await st1.loadSpec("o/r", i + 1);
  assert.equal(Object.keys(S.specs).length, st1.BOUNDS.specs);
  assert.ok(S.specs[`o/r#${st1.BOUNDS.specs + 15}`]);
});

test("Question threads are bounded", async () => {
  files.set(`${dir}/config.json`, JSON.stringify({ repos: [] }));
  S.configText = null; await st1.loadConfig();
  S.threads = {};
  const items = Array.from({ length: st1.BOUNDS.threads + 30 }, (_, i) => ({ repo: "o/a", number: i + 1, type: S.config.types.question, state: "OPEN", status: S.config.statuses.question.asked, updatedAt: i + 1 }));
  answers.push([(cmd, a) => cmd === "gh" && a.join(" ").includes("issue(number"), (cmd, a) => {
    const out = {};
    for (const m of a.join(" ").matchAll(/(t\d+): repository/g)) out[m[1]] = { issue: { updatedAt: "2026-01-01T00:00:00Z", comments: { nodes: [] } } };
    return ok(JSON.stringify({ data: out }));
  }]);
  await st1.syncThreads({ repoName: "o/a", items });
  assert.equal(Object.keys(S.threads).length, st1.BOUNDS.threads);
});

const projectReply = (items) => ({ data: { repositoryOwner: { projectV2: { id: "P", title: "Plan", url: "u",
  fields: { nodes: [{ id: "F", name: "Status", options: [{ id: "o1", name: "Todo" }] }] }, items: { pageInfo: { hasNextPage: false }, nodes: items } } } } });

test("an out-of-memory sync drops what can be derived and retries once; the sync log carries the footprint", async () => {
  files.set(`${dir}/config.json`, JSON.stringify({ repos: [{ repo: "o/a", project: { owner: "o", number: 1 } }] }));
  S.configText = null; S.projects = {}; await st1.loadConfig();
  let searches = 0, dropped = 0;
  keepMod.onRelease("probe-trim", 99, (k) => { if (k === "trim") dropped++; });
  answers.push([(c, a) => c === "gh" && a.join(" ").includes("search(type"), (c, a) => {
    if (searches++ === 0) return { code: 1, stdout: "", stderr: "out of memory" };
    const out = {};
    for (const m of a.join(" ").matchAll(/(\w+): search\(/g)) out[m[1]] = { pageInfo: { hasNextPage: false }, nodes: [] };
    return ok(JSON.stringify({ data: out }));
  }]);
  answers.push([(c, a) => c === "gh" && a.join(" ").includes("projectV2(number"), ok(JSON.stringify(projectReply([])))]);
  await st1.refreshGithub(true);
  assert.equal(dropped, 1, "the recomputable caches were dropped once");
  assert.ok(searches >= 2, "and the repository was tried again");
  const log = calls.filter((c) => c[0] === "sh" && /sync\.log/.test(c[1].at(-1))).map((c) => JSON.parse(c[1][3]));
  assert.equal(log.length, 1);
  assert.equal(log[0].synced["o/a"].error, undefined, "the retry succeeded");
  assert.deepEqual(log[0].retried, ["o/a"]);
  assert.ok(log[0].mem && "gh" in log[0].mem && "ledgerRows" in log[0].mem && "threads" in log[0].mem, "item counts per store");
});

test("a failure that is not out of memory is not retried", async () => {
  let searches = 0;
  answers.push([(c, a) => c === "gh" && a.join(" ").includes("search(type"), () => { searches++; return { code: 1, stdout: "", stderr: "HTTP 502" }; }]);
  answers.push([(c, a) => c === "gh" && a.join(" ").includes("projectV2(number"), ok(JSON.stringify(projectReply([])))]);
  await st1.refreshGithub(true);
  assert.equal(searches, 1);
});

test("a project is written when it changed, not on every sync", async () => {
  mkdirSync(join(dir, "cache/projects"), { recursive: true });
  answers.push([(c, a) => c === "gh" && a.join(" ").includes("projectV2(number"), ok(JSON.stringify(projectReply([])))]);
  const { statSync, utimesSync } = await import("node:fs");
  const file = join(dir, "cache/projects/o__1.json");
  S.projects = {};
  await st1.refreshGithub(true);                       // first read: written
  const old = new Date(Date.now() - 3600000);
  utimesSync(file, old, old);
  await st1.refreshGithub(true);                       // nothing changed since: not written again
  assert.equal(statSync(file).mtimeMs, old.getTime());
});
