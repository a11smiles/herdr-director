import assert from "node:assert/strict";
import test from "node:test";
import { T } from "./stubs/stub-herdr.mjs";
import { A, automationOfSpace, deleteAutomation, ensureScheduler, failures, lastFailed, loadAutomations, markSeen, onceDone, runNow, saveAutomation } from "../../mods/director/lib/automations.js";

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
