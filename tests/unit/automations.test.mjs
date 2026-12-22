import assert from "node:assert/strict";
import test from "node:test";
import { T } from "./stubs/stub-herdr.mjs";
import { A, automationOfSpace, deleteAutomation, ensureScheduler, failures, lastFailed, loadAutomations, markSeen, onceDone, runNow, inFlight, saveAutomation, isBuiltIn, ownAutomations, builtInAutomations, lastResult, builtInCronProblem } from "../../mods/director/lib/automations.js";

test("saving a new schedule without activation persists it paused without invoking the scheduler", async () => {
  T.files = {};
  const calls = [];
  T.exec = async (...args) => { calls.push(args); };
  const entry = await saveAutomation({ name: "Train", schedule: { once: 1000 } });
  assert.equal(entry.active, false);
  assert.deepEqual(JSON.parse(T.files["/home/test/.config/herdr-app/director/automations.json"]).items, [entry]);
  assert.deepEqual(calls, []);
});

test("editing an active schedule's name preserves its activation time and other project schedules", async () => {
  const path = "/home/test/.config/herdr-app/director/automations.json";
  const train = { id: "train", active: true, activeSince: 10, schedule: { once: 1000 } };
  const repair = { id: "repair", active: false };
  T.files = { [path]: JSON.stringify({ items: [train, repair] }) };
  T.exec = async () => ({ code: 0, stdout: '{"installed":true}' });
  await saveAutomation({ id: "train", name: "Hourly train" });
  assert.deepEqual(JSON.parse(T.files[path]).items, [{ ...train, name: "Hourly train" }, repair]);
});

test("a missing scheduler is installed for active automations and reused on the next refresh", async () => {
  A.sched = null;
  A.items = [{ id: "train", active: true }];
  const operations = [];
  T.exec = async (_python, args) => {
    const operation = args.at(-1);
    operations.push(operation);
    return { code: 0, stdout: JSON.stringify({ installed: operation === "install" }) };
  };
  assert.equal((await ensureScheduler(false)).installed, true);
  assert.equal((await ensureScheduler(false)).installed, true);
  assert.deepEqual(operations, ["status", "install"]);
});

test("checking an entirely inactive schedule does not install a job", async () => {
  A.sched = null;
  A.items = [{ id: "train", active: false }];
  const operations = [];
  T.exec = async (_python, args) => {
    operations.push(args.at(-1));
    return { code: 0, stdout: '{"installed":false}' };
  };
  assert.equal((await ensureScheduler(false)).installed, false);
  assert.deepEqual(operations, ["status"]);
});

test("an automation failure reports the runner error and executes the scheduled action once", async () => {
  const attempts = [];
  T.exec = async (python, args) => {
    attempts.push([python, ...args.slice(1)]);
    return { code: 1, stderr: "train-promotion: project configuration not found", stdout: "" };
  };
  await assert.rejects(runNow("train-promotion"), { message: "train-promotion: project configuration not found" });
  assert.deepEqual(attempts, [["python3", "run", "train-promotion"]]);
});

test("an unavailable interpreter falls back to one that can launch the automation", async () => {
  const attempts = [];
  T.exec = async (python) => {
    attempts.push(python);
    return python === "python3" ? { code: 127, stderr: "python3: command not found" } : { code: 0, stdout: "" };
  };
  await runNow("review-repair");
  assert.deepEqual(attempts, ["python3", "python"]);
});

test("a lost runner connection cannot repeat the action", async () => {
  let attempts = 0;
  T.exec = async () => { attempts++; throw new Error("connection closed"); };
  await assert.rejects(runNow("train-promotion"), { message: "connection closed" });
  assert.equal(attempts, 1);
});

test("a run remains associated with its Herdr space when an unlabeled terminal is first", () => {
  T.terminals = [
    { labels: { "herdr.space": "qa" } },
    { labels: { "herdr.space": "qa", "director.automation": "completed-work-review" } },
    { labels: { "herdr.space": "train", "director.automation": "train-build" } },
  ];
  assert.equal(automationOfSpace("qa"), "completed-work-review");
  assert.equal(automationOfSpace("local/train"), "train-build");
  assert.equal(automationOfSpace("other"), null);
});

test("each machine shows only its own scheduled run when two issue spaces share a local ID", () => {
  T.terminals = [
    { machine: "worker", labels: { "herdr.space": "s1", "director.automation": "review-repair" } },
    { machine: null, labels: { "herdr.space": "s1", "director.automation": "train-promotion" } },
  ];
  assert.equal(automationOfSpace("local/s1", null), "train-promotion");
  assert.equal(automationOfSpace("worker/s1", "worker"), "review-repair");
  assert.equal(automationOfSpace("another/s1", "another"), null);
});

test("the automation alerts show only unseen failures that still require attention", async () => {
  const root = "/home/test/.config/herdr-app/director";
  T.files = {
    [root + "/automations.json"]: JSON.stringify({ items: [{ id: "train" }] }),
    [root + "/automations/state.json"]: JSON.stringify({ once: { train: 90 } }),
    [root + "/automations/seen.json"]: JSON.stringify({ seen: 10 }),
    [root + "/automations/runs/train.json"]: JSON.stringify({ runs: [
      { id: "busy", state: "live" }, { id: "skip", state: "skipped" },
      { id: "open", state: "failed" }, { id: "seen", state: "failed" },
      { id: "fixed", state: "failed", schedulerRecovered: true },
    ] }),
  };
  await loadAutomations();
  assert.deepEqual(failures().map(({ r }) => r.id), ["open"]);
  assert.equal(lastFailed("train"), true);
  assert.equal(onceDone({ ...A.items[0], schedule: { once: 90 } }), true);
  assert.equal(onceDone({ ...A.items[0], schedule: { once: 95 } }), false);
});

test("removing one schedule keeps the machine scheduler available until the last schedule is removed", async () => {
  const path = "/home/test/.config/herdr-app/director/automations.json";
  T.files = { [path]: JSON.stringify({ items: [{ id: "train" }, { id: "repair" }] }) };
  const operations = [];
  T.exec = async (_python, args) => {
    operations.push(args.at(-1));
    return { code: 0, stdout: "" };
  };
  await deleteAutomation("train");
  assert.deepEqual(JSON.parse(T.files[path]).items, [{ id: "repair" }]);
  assert.deepEqual(operations, []);
  await deleteAutomation("repair");
  assert.deepEqual(JSON.parse(T.files[path]).items, []);
  assert.deepEqual(operations, ["uninstall"]);
});

test("acknowledging one automation alert survives refresh and leaves other unseen failures visible", async () => {
  const root = "/home/test/.config/herdr-app/director";
  T.files = {
    [root + "/automations.json"]: JSON.stringify({ items: [{ id: "train" }] }),
    [root + "/automations/runs/train.json"]: JSON.stringify({ runs: [
      { id: "first", state: "failed" }, { id: "second", state: "failed" },
    ] }),
  };
  await loadAutomations();
  await markSeen(["first"]);
  const saved = JSON.parse(T.files[root + "/automations/seen.json"]);
  assert.deepEqual(Object.keys(saved), ["first"]);
  A.seenText = null;
  A.seen = {};
  await loadAutomations();
  assert.deepEqual(failures().map(({ r }) => r.id), ["second"]);
});

const ROOT = "/home/test/.config/herdr-app/director";
const { automation, automationOfTerminal, refreshAutomations, setActive, terminalInSpace } = await import("../../mods/director/lib/automations.js");
const { T: StoreT } = await import("./stubs/stub-store.mjs");

test("an unreadable list or run file loads as empty, and an unchanged list file is not parsed again", async () => {
  A.text = null; A.items = null;
  T.read = async (p) => { if (p.endsWith("/automations.json")) throw new Error("EIO"); return null; };
  await loadAutomations();
  assert.deepEqual(A.items, []);
  T.read = null;
  T.files = { [ROOT + "/automations.json"]: "{not json", [ROOT + "/automations/seen.json"]: "{" };
  A.text = null; A.seenText = null;
  await loadAutomations();
  assert.deepEqual(A.items, []);
  const same = A.items;
  await loadAutomations();
  assert.equal(A.items, same);
  T.files = { [ROOT + "/automations.json"]: JSON.stringify({ items: [{ id: "x" }] }), [ROOT + "/automations/runs/x.json"]: "{" };
  await loadAutomations();
  assert.deepEqual(A.runs, { x: [] });
  assert.equal(automation("missing"), null);
});

test("the runner is tried on python3, then python, then py; a missing interpreter is skipped but other launch errors are not", async () => {
  T.files = { [ROOT + "/automations.json"]: JSON.stringify({ items: [{ id: "t", active: true }] }) };
  const tried = [];
  T.exec = async (py) => {
    tried.push(py);
    if (py === "python3") throw Object.assign(new Error("spawn python3 ENOENT"), { code: "ENOENT" });
    if (py === "python") return { code: 127, stderr: "python: command not found" };
    return { code: 0, stdout: "ran" };
  };
  await runNow("t");
  assert.deepEqual(tried, ["python3", "python", "py"]);
  T.exec = async () => { throw Object.assign(new Error("spawn python3 ENOENT"), { code: "ENOENT" }); };
  await assert.rejects(runNow("t"), /Python 3 isn't on PATH \(spawn python3 ENOENT\)/);
  T.exec = async () => { throw Object.assign(new Error("denied"), { code: "EACCES" }); };
  await assert.rejects(runNow("t"), { message: "denied" });
  T.exec = async () => ({ code: 2, stderr: "", stdout: "" });
  await assert.rejects(runNow("t"), { message: "director-automation run failed" });
});

test("a scheduler status that cannot be read is recorded as an error, and a forced check installs it", async () => {
  A.sched = null; A.items = [{ id: "t", active: true }];
  T.exec = async () => ({ code: 1, stderr: "boom", stdout: "" });
  assert.deepEqual(await ensureScheduler(true), { installed: false, error: "boom" });
  const ops = [];
  T.exec = async (_p, args) => { ops.push(args.at(-1)); return { code: 0, stdout: '{"installed":true}' }; };
  assert.equal((await ensureScheduler(true)).installed, true);
  assert.deepEqual(ops, ["status", "install"]);
});

test("changing an active schedule restarts its activation time, and turning an unknown automation on does nothing", async () => {
  T.files = { [ROOT + "/automations.json"]: JSON.stringify({ items: [{ id: "t", active: true, activeSince: 5, schedule: { once: 1 } }] }) };
  T.exec = async () => ({ code: 0, stdout: '{"installed":true}' });
  assert.equal((await saveAutomation({ id: "t", schedule: { once: 1 } })).activeSince, 5);
  assert.ok((await saveAutomation({ id: "t", schedule: { once: 2 } })).activeSince > 5);
  const before = T.files[ROOT + "/automations.json"];
  await setActive("nope", true);
  assert.equal(T.files[ROOT + "/automations.json"], before);
});

test("deleting an automation tolerates a failing uninstall, and spaces match terminals on the same machine only", async () => {
  T.files = { [ROOT + "/automations.json"]: JSON.stringify({ items: [{ id: "t" }] }) };
  T.exec = async () => { throw new Error("no scheduler"); };
  await deleteAutomation("t");
  assert.deepEqual(A.items, []);
  const term = { machine: "m1", labels: { "herdr.space": "s1", "director.automation": "t" } };
  assert.equal(automationOfTerminal({}), null);
  assert.equal(terminalInSpace(term, "m1/s1", "m1"), true);
  assert.equal(terminalInSpace(term, "s1", "m2"), false);
  assert.equal(terminalInSpace({ labels: {} }, "s1", null), false);
  T.terminals = [term];
  assert.equal(automationOfSpace("m1/s1", "m1"), "t");
  assert.equal(automationOfSpace("other", "m1"), null);
  T.terminals = [];
  assert.equal(lastFailed("none"), false);
});

test("marking seen ignores already-seen runs, forgets runs the runner pruned, and tells the user when saving fails", async () => {
  T.files = {
    [ROOT + "/automations.json"]: JSON.stringify({ items: [{ id: "t" }] }),
    [ROOT + "/automations/runs/t.json"]: JSON.stringify({ runs: [{ id: "r1", state: "failed" }, { id: "r2", state: "failed" }] }),
    [ROOT + "/automations/seen.json"]: JSON.stringify({ old: 1, r1: 2 }),
  };
  A.text = null; A.seenText = null;
  await loadAutomations();
  const writes = T.writes.length;
  await markSeen([]);
  await markSeen(["r1"]);
  assert.equal(T.writes.length, writes, "nothing new to save");
  await markSeen(["r2"]);
  assert.deepEqual(Object.keys(JSON.parse(T.files[ROOT + "/automations/seen.json"])).sort(), ["r1", "r2"], "the run no longer on file is forgotten");
  T.writeError = new Error("read-only");
  try {
    await markSeen(["r3"]);
  } finally { T.writeError = null; }
  assert.ok(StoreT.lastError, "the failure was shown");
  assert.equal(A.seen.r3, undefined);
});

test("refreshing archives a run whose terminal ended once, leaves a failing archive for the next tick, and installs a missing job", async () => {
  T.files = {
    [ROOT + "/automations.json"]: JSON.stringify({ items: [{ id: "t", active: true }] }),
    [ROOT + "/automations/runs/t.json"]: JSON.stringify({ runs: [{ id: "r", state: "live", address: "gone", started: Date.now() - 60000 }] }),
  };
  T.terminals = [{ address: "other", state: "live" }];
  A.sched = null; A.busy = false;
  const ops = [];
  T.exec = async (_p, args) => { ops.push(args.at(-1)); if (args.at(-1) === "archive") throw new Error("busy"); return { code: 0, stdout: '{"installed":true}' }; };
  await refreshAutomations();
  assert.deepEqual(ops, ["archive", "status"]);
  assert.equal(A.busy, false);
  A.busy = true; ops.length = 0;
  await refreshAutomations();
  assert.deepEqual(ops, [], "an archive already under way is not started twice, and the job is known");
  A.busy = false; T.terminals = [];
});

test("Run now of a managed job selects the run the runner started and reloads the run list", async () => {
  const ROOTDIR = "/home/test/.config/herdr-app/director";
  const id = "process-1";
  const slot = "o/r/train-build/2026-12-07T19:17:42+00:00";
  T.shared = new Map();
  T.files = { [ROOTDIR + "/automations.json"]: JSON.stringify({ items: [{ id, active: true, processJob: "train-build", repo: "o/r" }] }) };
  T.exec = async () => {
    T.files[ROOTDIR + `/automations/runs/${id}.json`] = JSON.stringify({ runs: [{ id: slot, state: "live", manual: true, processSlot: slot }] });
    return { code: 0, stdout: JSON.stringify({ started: true, run: slot, state: "live" }) + "\n" };
  };
  const answer = await runNow(id);
  assert.equal(answer.run, slot);
  assert.equal(T.shared.get("director.auto.run"), slot);
  assert.deepEqual(A.runs[id].map((r) => r.id), [slot]);
  assert.equal(inFlight(A.items[0]), true);
  assert.equal(inFlight({ id: "x", processJob: "train-build" }), false);
  assert.equal(inFlight({ id, active: true }), false);
});

test("Run now of a managed job that started nothing throws the runner's words and shows the recorded refusal", async () => {
  const ROOTDIR = "/home/test/.config/herdr-app/director";
  const id = "process-2";
  T.shared = new Map();
  T.files = { [ROOTDIR + "/automations.json"]: JSON.stringify({ items: [{ id, active: true, processJob: "train-build", repo: "o/r" }] }) };
  T.exec = async () => {
    T.files[ROOTDIR + `/automations/runs/${id}.json`] = JSON.stringify({ runs: [{ id: "refused-1", state: "refused", reason: "already running: train-build 19:17 (reserved)" }] });
    return { code: 0, stdout: JSON.stringify({ refused: true, reason: "already running: train-build 19:17 (reserved)", run: "refused-1" }) };
  };
  await assert.rejects(runNow(id), { message: "already running: train-build 19:17 (reserved)" });
  assert.equal(T.shared.get("director.auto.run"), "refused-1");
  assert.equal(A.runs[id][0].state, "refused");
});

test("the process's own jobs are listed apart from the owner's, with the last result in the process's words", async () => {
  A.items = [{ id: "mine", name: "Nightly" }, { id: "process-1", name: "train-promotion", processJob: "train-promotion" }];
  A.runs = { "process-1": [{ id: "r", state: "done", started: 1, ended: 2, screen: "Run now: nothing is eligible for a train\no/r/train-promotion/2026-12-21T18:30:00+00:00" }] };
  assert.deepEqual([ownAutomations().map((a) => a.id), builtInAutomations().map((a) => a.id)], [["mine"], ["process-1"]]);
  assert.equal(isBuiltIn(A.items[1]), true);
  assert.equal(lastResult("process-1").line, "nothing is eligible for a train");
  assert.equal(lastResult("mine"), null);
});

test("a built-in schedule is checked the way the process checks it, and says why in words", () => {
  assert.equal(builtInCronProblem("train-promotion", "30 1,13 * * *"), null);
  assert.equal(builtInCronProblem("train-build", "*/20 * * * *"), null);
  assert.match(builtInCronProblem("train-promotion", "30 * * * *"), /explicit times/);
  assert.match(builtInCronProblem("progress", "* * * * *"), /explicit minutes/);
  assert.match(builtInCronProblem("progress", "17 * * * 1-5"), /every day/);
  assert.match(builtInCronProblem("progress", "soon"), /five fields/);
});
