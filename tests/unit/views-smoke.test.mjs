// Draws every Director view over a populated state (sessions, blocked agents, an issue, a project, usage, machines),
// fires each click handler with a fresh cx, and fails on anything el.mjs notes (unknown methods, NaN, empty
// children, missing ids) or on a thrown error. Uses the render stand-ins for gpui-kit, gpui-base and herdr.
// The fixtures live only in views-fixture.mjs, shared with the views-*-branches tests.
import { H, store, problems, reset, walk, now } from "./views-harness.mjs";
import { fixture } from "./views-fixture.mjs";
const { test } = await import("node:test");
const assert = (await import("node:assert/strict")).default;
const views = {
  ...(await import("../../mods/director/views/chrome.js")),
  ...(await import("../../mods/director/views/nav.js")),
  ...(await import("../../mods/director/views/dashboard.js")),
  ...(await import("../../mods/director/views/control.js")),
  ...(await import("../../mods/director/views/session.js")),
  ...(await import("../../mods/director/views/board.js")),
  ...(await import("../../mods/director/views/questions.js")),
  ...(await import("../../mods/director/views/more.js")),
  ...(await import("../../mods/director/views/dialogs.js")),
  ...(await import("../../mods/director/views/repos.js")),
  ...(await import("../../mods/director/views/menu.js")),
  ...(await import("../../mods/director/views/automations.js")),
  ...(await import("../../mods/director/views/compliance.js")),
  ...(await import("../../mods/director/views/pm.js")),
};
const models = await import("../../mods/director/lib/models.js");
const { default: Director } = await import("../../mods/director/main.js");

const mkcx = (what, dead = () => false) => ({ notify() { if (dead()) problems.push(`${what}: notify on dead cx`); }, spawn(f) { Promise.resolve().then(() => f(mkcx(what + " task"))).catch(() => {}); }, stop_propagation() {}, open_url() {}, focus() {}, blur() {} });

// The app rejects an empty child (see tests/render/README.md), so these three views must not draw one.
test("new-session dialog draws no empty child when no agent is installed", async () => {
  fixture();
  assert.deepEqual((await drawAll("newSession", views.newSession, {}, {}, 1)).problems, []);
});
test("an automation's run list draws no empty child for a run that has not ended", async () => {
  fixture();
  assert.deepEqual((await drawAll("automationsView", views.automationsView, {}, { "auto.sel": "a1" }, 1)).problems, []);
});
test("roadmap bars narrower than 80px draw no empty child", async () => {
  fixture();
  assert.deepEqual((await drawAll("pm", views.pm, {}, { "pm.tab": "roadmap" }, 1)).problems, []);
});
test("the board shows a column in the project's own spelling when it differs only in case from the config", async () => {
  await new Promise((res) => setTimeout(res, 50)); // an earlier test's Refresh may still be answering: let it finish before the state is set up
  fixture();
  const proj = store.S.projects["o/1"];
  proj.status.options = proj.status.options.map((o) => (o.name === "In Progress" ? { ...o, name: "In progress" } : o));
  proj.items = proj.items.map((it) => (it.status === "In Progress" ? { ...it, status: "In progress" } : it));
  const wip = proj.items.filter((it) => it.status === "In progress" && it.type !== "Question").length;
  assert.ok(wip > 0, "the fixture has work in progress");
  const r = await drawAll("board", views.board, {}, { "board.iter": "all" }, 1);
  assert.deepEqual(r.problems, []);
  const text = r.first; // before the final draw: nothing is clicked, and a reload may fail by then
  assert.match(text, /In progress/);
  assert.doesNotMatch(text, /In Progress/);
});
const SHARED_KEYS = ["view", "mode", "query", "nav.filter", "nav.terms", "alert", "auto.sel", "auto.run", "machine", "history", "q.filter", "q.project", "q.sel",
  "board.project", "roi.project", "compliance.project", "board.iter", "board.type", "board.card", "board.menu", "pm.project", "pm.tab", "pm.metric", "pm.drill", "pm.burndown", "pm.menu", "dep.sel", "dep.linked", "dep.lane", "rm.zoom", "rm.tasks", "rm.done"];

const textOf = (tree) => { const out = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") out.push(k); }); return out.join(" | "); };

/** Draws a view, lets the model builder run, draws again, then fires every click handler. Returns what a person could see. */
async function drawAll(name, v, P = {}, sh = {}, rounds = 2) {
  for (const k of SHARED_KEYS) H.setShared(`director.${k}`, undefined);
  for (const [k, val] of Object.entries(sh)) H.setShared(`director.${k}`, val);
  reset(); H.setProps({ view: name, ...P });
  const self = Object.create(null);
  for (const [k, f] of Object.entries(v)) if (typeof f === "function" && k !== "init" && k !== "render") self[k] = f.bind(self);
  let dead = false;
  const cx = mkcx(name, () => dead);
  v.init?.call(self, cx);
  v.render.call(self, cx);
  models.buildWanted(10);
  const first = textOf(v.render.call(self, cx));
  let tree, clicks = 0;
  for (let round = 0; round < rounds; round++) {
    dead = false;
    tree = v.render.call(self, cx);
    dead = true;
    const ids = new Set();
    walk(tree, (st) => { if (st.id) { if (ids.has(st.id)) problems.push("duplicate id " + st.id); ids.add(st.id); } });
    const handlers = [];
    walk(tree, (st) => { for (const [n, a] of st.calls) if (n === "on_click") handlers.push([st.id, a[0]]); });
    for (const [id, fn] of handlers) { clicks++; try { const r = fn({}, mkcx(name + " click " + id)); if (r?.catch) r.catch(() => {}); } catch (e) { problems.push(`click ${id}: ${e.message}`); } }
    models.buildWanted(10);
    await new Promise((res) => setTimeout(res, 2));
  }
  dead = false; tree = v.render.call(self, cx);
  return { tree, first, clicks, self, problems: [...new Set(problems)] };
}

const MENU = { key: "k", title: "T", options: [{ value: 1, label: "One", on: true, sub: "s" }, { value: 2, label: "Two" }] };
// [label, view, props, shared picks, text the drawing must contain]
const SCENARIOS = [
  ["rail", "rail"], ["topbar", "topbar"], ["status", "status"], ["dashboard", "dashboard"], ["control", "control"], ["controlMachines", "controlMachines"], ["controlUsage", "controlUsage"],
  ["nav sessions", "nav", {}, { view: "sessions" }, "Waiting on you"],
  ["nav sessions blocked + terminals", "nav", {}, { view: "sessions", "nav.filter": "blocked", "nav.terms": true }, "Blocked"],
  ["nav sessions search", "nav", {}, { view: "sessions", query: "zzz" }, "No sessions"],
  ["nav board", "nav", {}, { view: "board" }, "Board"], ["nav pm", "nav", {}, { view: "pm" }, "Project management"],
  ["nav roi", "nav", {}, { view: "roi" }, "Only repositories with a GitHub project are tracked"], ["nav compliance", "nav", {}, { view: "compliance" }, "Compliance"],
  ["nav questions", "nav", {}, { view: "questions" }, "Questions"], ["nav questions answered", "nav", {}, { view: "questions", "q.filter": "Answered", "q.project": "o/app" }],
  ["nav alerts", "nav", {}, { view: "alerts" }, "Run ls"], ["nav machines", "nav", {}, { view: "machines" }, "Machines"],
  ["nav automations", "nav", {}, { view: "automations" }, "Automations"], ["nav history", "nav", {}, { view: "history" }, "History"], ["nav other", "nav", {}, { view: "nope" }],
  ["sessionHeader", "sessionHeader"], ["sessionBar", "sessionBar"], ["sessionBar plan mode", "sessionBar", {}, { mode: "plan" }], ["agentTabs", "agentTabs"], ["plan", "plan"], ["spec", "spec"],
  ["worktree", "worktree"], ["servers", "servers"], ["pr", "pr"], ["agentRequest", "agentRequest"], ["termBar", "termBar"],
  ["board", "board", {}, {}, "Item"], ["board all", "board", {}, { "board.iter": "all", "board.type": "Bug", "board.card": "o/app#2", "board.menu": true }],
  ["board iteration 1", "board", {}, { "board.iter": "Iteration 1", "board.card": "o/app#5" }],
  ["questions", "questions"], ["questions selected", "questions", {}, { "q.sel": "o/app#1", "q.filter": "Asked" }],
  ["pm graphs", "pm", {}, { "pm.tab": "graphs" }], ["pm graphs points", "pm", {}, { "pm.tab": "graphs", "pm.metric": "points", "pm.burndown": "Iteration 1", "pm.menu": true }],
  ["pm graphs drill", "pm", {}, { "pm.tab": "graphs", "pm.drill": { title: "T", total: 2, keys: ["o/app#2", "o/app#3", "o/app#999"] } }],
  ["pm deps", "pm", {}, { "pm.tab": "deps" }], ["pm deps linked", "pm", {}, { "pm.tab": "deps", "dep.linked": true, "dep.sel": "o/app#2" }],
  ["pm roadmap", "pm", {}, { "pm.tab": "roadmap" }], ["pm roadmap tasks", "pm", {}, { "pm.tab": "roadmap", "rm.zoom": "week", "rm.tasks": true, "rm.done": true }],
  ["history", "history"], ["history selected", "history", {}, { history: "h1" }], ...["h2", "h3", "h4", `t9-${now - 5000}`, `t10-${now - 99999}`].map((id) => [`history ${id}`, "history", {}, { history: id }]), ["alerts", "alerts"], ["alerts selected", "alerts", {}, { alert: "t1" }], ["alerts remote", "alerts", {}, { alert: "remote:t5" }], ["machines", "machinesView"], ["machines remote", "machinesView", {}, { machine: "remote" }],
  ["newSession", "newSession"], ["settings", "settingsView"], ["repos", "reposView"], ["repos start", "reposView", { start: { step: "folder", repo: "o/app", machine: null } }],
  ["menu", "menuView", MENU], ["automations", "automationsView"], ["automations new", "automationsView", {}, { "auto.sel": "new" }],
  ...["a1", "a2", "a3", "a4", "a5", "a6", "a7"].map((id) => [`automation ${id}`, "automationsView", {}, { "auto.sel": id }]), ["automation run", "automationsView", {}, { "auto.sel": "a2", "auto.run": "r2" }],
  ["automation live run", "automationsView", {}, { "auto.sel": "a1", "auto.run": "r1" }],
  ["nav automations list", "nav", {}, { view: "automations", "auto.sel": "a2" }], ["alerts failed run", "alerts", {}, { alert: "auto:r2" }], ["nav alerts auto", "nav", {}, { view: "alerts", alert: "auto:r2" }], ["compliance", "complianceView"],
];
const VIEW_OF = { rail: "rail", topbar: "topbar", status: "status", nav: "nav", dashboard: "dashboard", control: "control", controlMachines: "controlMachines", controlUsage: "controlUsage" };
const MODES = ["full", "bare", "alt", "plain"];
for (const mode of MODES) for (const [label, name, P = {}, sh = {}, text] of SCENARIOS) {
  test(`${label} draws cleanly and its click handlers run (${mode})`, async () => {
    fixture(mode);
    const v = views[name];
    assert.ok(v, `no view ${name}`);
    const r = await drawAll(name, v, P, sh);
    await new Promise((res) => setTimeout(res, 5));
    assert.deepEqual(r.problems, []);
    if (text && mode === "full") assert.ok(r.first.toLowerCase().includes(text.toLowerCase()), `expected "${text}" in: ${r.first.slice(0, 300)}`);
  });
}
