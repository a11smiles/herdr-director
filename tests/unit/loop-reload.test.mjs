// What a reload does to the refresh loops, as the engine documents it: saving any file reloads every copy, the old build's
// tasks and timers stop (a loop ends at its next cx use, a task stopped mid-await never reaches its finally) while the
// module code lives on for the copies that remain. A copy that owned the loops and was stopped mid-sync must not leave
// anything that blocks the sync, the ROI build or the loops themselves, across versions, mixed versions and rollbacks.
// Graphs: each is a copy of the lib folder (a distinct module instance of every file), as a save is; "legacy" has the
// previous head's store.js (4f3b0335: state per module, no keep.js) with the current modules, which is what the engine
// ran while the files of a multi-file install were being written one after another.
// Run: node --no-warnings tests/unit/loop-reload.test.mjs
import { register } from "node:module";
process.removeAllListeners("warning");
register("../render/hooks.mjs", import.meta.url);
const { test, after } = await import("node:test");
const assert = (await import("node:assert/strict")).default;
const { mkdtempSync, mkdirSync, rmSync, cpSync, copyFileSync, writeFileSync } = await import("node:fs");
const { tmpdir } = await import("node:os");
const { join } = await import("node:path");
const { AsyncLocalStorage } = await import("node:async_hooks");
const root = mkdtempSync(join(tmpdir(), "director-reload-"));
after(() => { Date.now = realNow; rmSync(root, { recursive: true, force: true }); });
const LIB = new URL("../../mods/director/lib/", import.meta.url).pathname;
const FIXTURE = new URL("./fixtures/store-4f3b0335.js", import.meta.url).pathname;
globalThis.__home = root; globalThis.__checking = false;

// ---- the engine: a clock, timers, tasks that stop with their build, host calls that never answer a stopped task ----
const realNow = Date.now;
let now = Date.parse("2026-12-19T21:29:00Z");
Date.now = () => now;
const als = new AsyncLocalStorage();
const timers = [];
const logs = [];             // sync.log lines
let gate = null;             // while set, `gh` calls wait for it
const hang = () => new Promise(() => {});
const alive = async (v) => { const b = als.getStore(); if (b?.dead) await hang(); return v; };
globalThis.__read = async (p) => { let v = null; try { v = await (await import("node:fs/promises")).readFile(p, "utf8"); } catch { /* none */ } return alive(v); };
globalThis.__exec = async (cmd, args) => {
  if (cmd === "gh" && gate) await gate.promise;
  if (cmd === "sh" && /sync\.log/.test(args.at(-1))) logs.push({ ...JSON.parse(args[3]), tick: now });
  return alive({ code: 0, stdout: "{}", stderr: "" });
};
const newBuild = (name) => {
  const b = { name, dead: false };
  const mk = () => ({
    spawn: (f) => { if (b.dead) throw new Error("stopped"); return als.run(b, () => Promise.resolve().then(() => f(mk()))).catch(() => {}); },
    notify() {},
    timer: { every: (ms, f) => { if (b.dead) throw new Error("stopped"); const t = { ms, f, next: now + ms, dead: false, b, mk, cancel() { t.dead = true; } }; timers.push(t); return t; } },
  });
  b.cx = mk;
  return b;
};
const stop = (...bs) => { for (const b of bs) b.dead = true; };
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r)); };
const advance = async (ms, step = 100) => {
  for (const end = now + ms; now < end;) {
    now += step;
    for (const t of timers.slice()) {
      if (t.dead || t.next > now) continue;
      t.next += t.ms;
      if (t.b.dead) { t.dead = true; try { t.f(t.mk()); } catch { /* ends at its next cx use */ } continue; } // runs until it uses cx, then never again
      t.f(t.mk());
    }
    await settle();
  }
};
const copies = (mod, n, name) => Array.from({ length: n }, (_, i) => { const b = newBuild(`${name}#${i}`); mod.ensureLoops(b.cx()); return b; });

// ---- graphs ----
let graphN = 0;
const graph = async (kind = "current") => {
  const g = join(root, `g${graphN++}`);
  cpSync(LIB, g, { recursive: true });
  if (kind === "legacy") copyFileSync(FIXTURE, join(g, "store.js"));
  const m = await import(`${g}/store.js`);
  return { m, roi: await import(`${g}/roi.js`), keep: await import(`${g}/keep.js`), comp: await import(`${g}/compliance-state.js`), A: await import(`${g}/automations.js`), inf: await import(`${g}/inference.js`) };
};
// A fresh engine: no shared registry, no timers, and an app home of its own (so one test's cached snapshot is not the next one's).
let homeN = 0;
const newHome = () => {
  globalThis.__appHome = join(root, `app${homeN++}`);
  mkdirSync(join(globalThis.__appHome, "director"), { recursive: true });
  writeFileSync(join(globalThis.__appHome, "director/config.json"), JSON.stringify({ repos: [{ repo: "o/r", project: { owner: "o", number: 1 } }] }));
};
const newEngine = () => { delete globalThis.__directorKeep; logs.length = 0; gate = null; timers.length = 0; newHome(); };
const closeGate = () => { let open; gate = { promise: new Promise((r) => { open = r; }), open }; };
const openGate = () => { const g = gate; gate = null; g.open(); };

test("the copy that owns the loops is stopped in the middle of a sync: another copy restarts them and the sync runs again, within 40 s", async () => {
  newEngine();
  const g = await graph();
  closeGate();
  const [c1, c2, c3] = copies(g.m, 3, "B");   // the first copy to init starts the loops and a sync; the others only watch
  await advance(1000);
  assert.equal(g.m.GH.G.busy, true, "a sync is in flight, held by the first copy's task");
  stop(c1); openGate();                        // the engine stops that copy: the sync's continuation never runs
  await advance(5000);
  assert.equal(g.m.GH.G.busy, true, "nothing releases the flag: the task never reaches its finally");
  const t0 = now;
  await advance(40000);
  assert.ok(logs.length >= 1, `a sync ran again within 40 s of the stop (sync lines: ${logs.length})`);
  assert.ok(logs.every((l) => l.tick > t0), "and it is a new one");
  assert.ok(g.m.S.loopBeat && now - g.m.S.loopBeat < 1000, "the loops beat");
  stop(c2, c3);
});

test("a sync's in-flight flags never outlive the loops that started it: the guard, busy and loading flags of every store are cleared", async () => {
  newEngine();
  const g = await graph();
  const [c1, c2] = copies(g.m, 2, "B");
  await advance(2000);
  const { m, roi, comp, A, inf } = g;
  stop(c1);
  // What a stopped task left set, in every place a flag can survive.
  m.GH.G.busy = true; m.GH.G.loading = { "o/r": hang() }; m.BILL.B.busy = true; m.RUNS.W.busy = true;
  m.S.busy = { repos: { at: now, owner: {} }, reqScreens: { at: now - 1, owner: m.S.loopOwner }, github: { at: now, owner: {} } }; m.S.syncing = true;
  m.S.last.usage = now; m.S.last.machines = now; m.S.last.ctx = now;
  roi.R.building = true; roi.R.filesBusy = { ledger: true, inference: true }; roi.R.ghStarted = now; roi.R.ghStale = false;
  for (const kind of Object.values(roi.R.files)) for (const st of Object.values(kind)) st.collecting = true;
  comp.C.building = true; comp.C.commitsBusy = true; A.A.busy = true; inf.I.busy = { refresh: true, share: true };
  assert.equal(m.isBusy("repos"), false, "a flag set under another owner is ignored");
  assert.equal(m.isBusy("reqScreens"), true, "one under the live owner is honoured");
  const owner = m.S.loopOwner;
  await advance(45000);                       // the owner stopped beating: c2 restarts the loops, which clears every flag
  assert.notEqual(m.S.loopOwner, owner, "the loops were restarted");
  assert.equal(m.RUNS.W.busy, false); assert.equal(m.BILL.B.busy, false);
  assert.equal(m.S.syncing, false);
  assert.equal(m.S.busy.repos, undefined);
  assert.equal(m.S.busy.github === undefined || m.S.busy.github.owner === m.S.loopOwner, true, "only the new owner's flags");
  assert.equal(comp.C.building, false); assert.equal(A.A.busy, false); assert.equal(inf.I.busy.share, undefined);
  for (const kind of Object.values(roi.R.files)) for (const st of Object.values(kind)) assert.equal(st.collecting, undefined);
  assert.ok(logs.length >= 1, "and the sync ran");
  stop(c2);
});

test("a busy flag of another owner, or older than its bound, is ignored", async () => {
  newEngine();
  const g = await graph();
  const [c1] = copies(g.m, 1, "B");
  const { m } = g;
  m.S.busy.x = { at: now, owner: m.S.loopOwner }; assert.equal(m.isBusy("x"), true);
  m.S.busy.x = { at: now - m.BUSY_MAX_MS - 1, owner: m.S.loopOwner }; assert.equal(m.isBusy("x"), false, "too old");
  m.S.busy.x = { at: now, owner: {} }; assert.equal(m.isBusy("x"), false, "another owner");
  stop(c1);
});

test("mixed versions: the legacy store (state per module) with the new modules runs, and the full new version takes over within 10 s", async () => {
  newEngine();
  const legacy = await graph("legacy");
  const lb = copies(legacy.m, 2, "legacy");
  await advance(3000);
  assert.ok(logs.length >= 1, "the old store works against the new ghsync, roi and models exports");
  assert.equal(legacy.keep.releaseCount() >= 0, true);
  stop(...lb);                                 // the reload: the old build's tasks and timers stop
  const seq = globalThis.__directorKeep.seq;
  const g = await graph();
  assert.ok(globalThis.__directorKeep.seq > seq, "the new graph took later version numbers than the intermediate one");
  logs.length = 0; newHome();                  // the new version has no snapshot yet, so its first sync is due at once
  const cb = copies(g.m, 2, "B");
  await advance(10000);
  assert.ok(logs.length >= 1, "the newest version's loops run and sync within 10 s");
  assert.equal(g.m.S.loopVer > 0, true);
  stop(...cb);
});

test("mixed versions, then the first new copy is stopped mid-sync: the loops come back and nothing is blocked", async () => {
  newEngine();
  const legacy = await graph("legacy");
  const lb = copies(legacy.m, 1, "legacy");
  await advance(2000); stop(...lb);
  const g = await graph();
  newHome(); closeGate();
  const cb = copies(g.m, 3, "B");
  await advance(500);
  stop(cb[0]); openGate();
  logs.length = 0;
  await advance(45000);
  assert.ok(logs.length >= 1, "synced again after the owner stopped");
  stop(cb[1], cb[2]);
});

test("rollback: an older graph takes the loops when the newer one stopped beating, and does not while it beats", async () => {
  newEngine();
  const older = await graph(), newer = await graph();      // the older file set evaluated first (a lower version), both alive
  const ob = copies(older.m, 1, "old"); const nb = copies(newer.m, 1, "new");
  await advance(2000);
  assert.equal(older.m.S, newer.m.S, "one state for both");
  assert.equal(older.m.S.loopVer > 0, true);
  const owner = older.m.S.loopOwner;
  await advance(25000);
  assert.equal(older.m.S.loopOwner, owner, "a beating owner is not taken from");
  stop(...nb);                                              // the newer version's copies are gone (a rollback closes them)
  await advance(45000);
  assert.notEqual(older.m.S.loopOwner, owner, "the older version's copy took the loops once the newer stopped beating");
  assert.ok(now - older.m.S.loopBeat < 1000, "and they beat");
  stop(...ob);
});

test("a newer version that never started any loops does not keep an older one out", async () => {
  newEngine();
  const older = await graph(); const newer = await graph();
  const ob = copies(older.m, 1, "old");                     // the older version's copy is the only one that ever initialised
  older.m.S.loopVer = 10 ** 6; older.m.S.loopBeat = now - 1;  // a dead newer owner's mark: highest version, beat about to go stale
  stop(...ob);
  const wb = copies(older.m, 1, "old2");
  await advance(45000);
  assert.ok(older.m.S.loopVer !== 10 ** 6, "the loops were taken back");
  assert.ok(now - older.m.S.loopBeat < 1000);
  stop(...wb); void newer;
});

test("the keep registry survives a registry from before unstick existed (a rollback to an older keep.js)", async () => {
  newEngine();
  globalThis.__directorKeep = { state: {}, seq: 5, releases: [] };   // as an older keep.js left it: no unstick list
  const g = await graph();
  g.keep.onUnstick("probe", 1, () => {});
  assert.equal(g.keep.unstickAll() >= 1, true);
});
