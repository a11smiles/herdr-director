// History, Alerts and Machines pages: the resume routes, failed-run alerts, replies, renaming and the machine meters.
import { test } from "node:test";
import assert from "node:assert/strict";
import { H, store, draw, textOf, idsOf, click, handler, settle, mkcx, now } from "./views-harness.mjs";
import { fixture } from "./views-fixture.mjs";
const { history, alerts, machinesView } = await import("../../mods/director/views/more.js");
const { A } = await import("../../mods/director/lib/automations.js");

const histEntry = (over) => ({ id: "x1", address: "t1", name: "claude", program: "claude", key: "claude", started: now - 9000, ended: now - 3000, exit: 0, cwd: "/c/app", session: "abc", screen: "bye", ...over });
const resumeCalls = () => H.sessionData.commands.filter((c) => /^(pane\.focus|tab\.new|space\.new)$/.test(c[0]));

async function resumeFrom(entry, setup) {
  fixture("full");
  setup?.();
  store.S.history = [entry];
  H.sessionData.commands = [];
  const { tree } = draw(history, {}, { history: entry.id });
  click(tree, "h-resume");
  await settle(10);
  return resumeCalls();
}

test("resume goes back to the live shell terminal, the agent's pane, a new tab, or a new session", async () => {
  // A live terminal that is not an agent: the command line is typed into it.
  const typed = [];
  globalThis.__exec = async (c, a) => { typed.push(a); return { code: 0, stdout: "", stderr: "" }; };
  let calls = await resumeFrom(histEntry({ address: "t2", space: "s1" }), () => { H.sessionData.agents = []; });
  assert.ok(calls.some((c) => c[0] === "pane.focus"));
  // The agent is still running: focus it.
  calls = await resumeFrom(histEntry({ address: "t1", space: "s1" }));
  assert.deepEqual(calls.map((c) => c[0]), ["pane.focus"]);
  // Gone, but its session is open: a new tab in it.
  calls = await resumeFrom(histEntry({ address: "gone", space: "s1" }));
  assert.equal(calls[0][0], "tab.new");
  // Gone and no session: a new one.
  calls = await resumeFrom(histEntry({ address: "gone", space: "nope", cwd: undefined, machine: "remote" }));
  assert.equal(calls[0][0], "space.new");
  delete globalThis.__exec;
});

test("a history entry without a harness cannot resume; one without a screen offers the terminal and loads its last screen", async () => {
  fixture("full");
  store.S.history = [histEntry({ id: "n1", key: undefined, program: "weird", name: undefined, title: undefined, argv: ["weird"], session: undefined, screen: undefined, core: true, exit: 3, msg: "m", repo: "o/app", issue: 3, branch: "b", machine: "remote", started: undefined })];
  const { tree } = draw(history, {}, { history: "n1" });
  const text = textOf(tree);
  assert.match(text, /Add this harness to resume/);
  assert.match(text, /exit 3/);
  assert.match(text, /o\/app#3/);
  assert.throws(() => click(tree, "h-resume"), /no on_click/, "a disabled button has no handler");
  click(tree, "h-peek");
  assert.ok(H.sessionData.commands.some((c) => c[0] === "terminal.peek"));
  await settle(10);
  assert.match(textOf(draw(history, {}, { history: "n1" }).tree), /Loading the last screen|no output kept/);
  store.S.history = []; H.sessionData.terminals = [];
  assert.match(textOf(draw(history).tree), /Agents show up here/);
  store.S.history = [histEntry({})];
  H.setShared("director.history", undefined);
  assert.match(textOf(draw(history).tree), /Pick a past agent/);
});

test("a failed automation run is an alert you can open or dismiss", async () => {
  fixture("full");
  H.sessionData.agents = []; H.sessionData.terminals = [];
  const { tree } = draw(alerts, {}, { alert: "auto:r2" });
  const text = textOf(tree);
  assert.match(text, /Automation failed/);
  assert.match(text, /boom/);
  assert.match(text, /oops/);
  click(tree, "al-open-auto");
  click(tree, "al-dismiss");
  await settle(10);
  A.runs = {}; A.items = [];
  assert.match(textOf(draw(alerts).tree), /No agent is waiting on you/);
});

test("an agent's question: its options, reply box, refresh, and an unreadable prompt", async () => {
  fixture("full");
  const sent = [];
  globalThis.__exec = async (c, a) => { sent.push(a); return { code: 0, stdout: "", stderr: "" }; };
  const { tree, self } = draw(alerts, {}, { alert: "t1" });
  const ids = idsOf(tree);
  assert.ok(ids.some((i) => i.startsWith("al-") && !["al-msg", "al-screen", "al-answer", "al-reload", "al-send", "al-open", "al-focus", "al-open-auto", "al-dismiss"].includes(i)));
  click(tree, "al-reload");
  click(tree, "al-send");
  self.reply.set_value("  hello ");
  click(tree, "al-send");
  click(tree, "al-open");
  click(tree, "al-focus");
  for (const id of ids.filter((i) => /^al-(once|session|deny|\d)/.test(i))) click(tree, id);
  await settle(20);
  delete globalThis.__exec;
  // A prompt Director cannot read: no buttons, no reply box.
  store.S.reqScreen = {};
  H.sessionData.terminals[0].report = { kind: "other", msg: "", title: "", app: "zzz" };
  const text = textOf(draw(alerts, {}, { alert: "t1" }).tree);
  assert.match(text, /can't read/);
  assert.match(text, /Waiting/);
});

test("the machines page: rename, save, cancel, meters, an unreachable machine and one with an error", async () => {
  fixture("alt");
  const view = draw(machinesView, {}, { machine: "" });
  click(view.tree, "m-rename");
  const editing = view.self.renaming;
  assert.equal(editing, "");
  view.self.aliasIn.set_value("Laptop");
  const again = machinesView.render.call(view.self, mkcx());
  click(again, "m-alias-save");
  await settle(10);
  assert.equal(view.self.renaming, null);
  click(view.tree, "m-rename");
  click(machinesView.render.call(view.self, mkcx()), "m-alias-cancel");
  assert.equal(view.self.renaming, null);
  view.self.saveAlias(mkcx());
  assert.match(textOf(view.tree), /GPU: |Disk|CPU/);
  const down = textOf(draw(machinesView, {}, { machine: "down" }).tree);
  assert.match(down, /can't reach this machine/);
  assert.match(down, /No sessions here/);
  const remote = textOf(draw(machinesView, {}, { machine: "remote" }).tree);
  assert.match(remote, /linux · 4 CPUs/);
  store.S.machineStats.remote = { error: "ssh failed" };
  assert.match(textOf(draw(machinesView, {}, { machine: "remote" }).tree), /ssh failed/);
  store.S.machineStats.remote = {};
  assert.match(textOf(draw(machinesView, {}, { machine: "remote" }).tree), /Reading…/);
  globalThis.__machines = [];
  assert.match(textOf(draw(machinesView).tree), /No machines/);
  fixture("full");
  store.S.machineStats[""].gpu = null; store.S.machineStats[""].gpuInfo = { name: "G", cores: 4, count: 2 };
  assert.match(textOf(draw(machinesView, {}, { machine: "" }).tree), /GPU: G, 4 cores, 2 GPUs/);
  click(draw(machinesView, {}, { machine: "" }).tree, "m-refresh");
  click(draw(machinesView, {}, { machine: "" }).tree, "m-new");
  assert.equal(typeof handler(draw(machinesView, {}, { machine: "" }).tree, "m-rename"), "function");
});
