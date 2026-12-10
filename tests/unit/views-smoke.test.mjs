// Draws every Director view over a populated state (sessions, blocked agents, an issue, a project, usage, machines),
// fires each click handler with a fresh cx, and fails on anything el.mjs notes (unknown methods, NaN, empty
// children, missing ids) or on a thrown error. Uses the render stand-ins for gpui-kit, gpui-base and herdr.
import { register } from "node:module";
process.removeAllListeners("warning");
register("../render/hooks.mjs", import.meta.url);
const { test } = await import("node:test");
const assert = (await import("node:assert/strict")).default;
const { problems, reset, walk } = await import("../render/el.mjs");
const H = await import("../render/stubs/herdr.mjs");
const store = await import("../../mods/director/lib/store.js");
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
const { A } = await import("../../mods/director/lib/automations.js");
const models = await import("../../mods/director/lib/models.js");
const { default: Director } = await import("../../mods/director/main.js");

const now = Date.now(), D = 864e5;
const mkcx = (what, dead = () => false) => ({ notify() { if (dead()) problems.push(`${what}: notify on dead cx`); }, spawn(f) { Promise.resolve().then(() => f(mkcx(what + " task"))).catch(() => {}); }, stop_propagation() {}, open_url() {}, focus() {}, blur() {} });

function fixture(mode = "full") {
  fixtureFull();
  if (mode === "bare") bare(); else if (mode === "alt") alt(); else if (mode === "plain") plain();
}

/** What `gh` and the machine's shell answer while a view's clicks run: repositories, projects, a clone's remote. */
function answerExec(_cmd, args) {
  const text = Array.isArray(args) ? args.join(" ") : "";
  const gh = (data) => ({ code: 0, stdout: JSON.stringify({ data }), stderr: "" });
  if (/viewer \{ repositories/.test(text)) return gh({ viewer: { repositories: { nodes: [{ nameWithOwner: "o/app", description: "d", isPrivate: false, isArchived: false, pushedAt: "2026-01-01T00:00:00Z" }, { nameWithOwner: "o/new", description: null, isPrivate: true, isArchived: true, pushedAt: "2026-02-01T00:00:00Z" }] } } });
  if (/repository\(owner: \$owner, name: \$name\) \{ nameWithOwner/.test(text)) return gh({ repository: { nameWithOwner: "o/typed", isPrivate: false, pushedAt: "2026-01-01T00:00:00Z" } });
  if (/projectsV2\(first: 20/.test(text) && /repository\(/.test(text)) return gh({ repository: { projectsV2: { nodes: [{ number: 1, title: "Plan", url: "u", closed: false, updatedAt: "2026-01-01T00:00:00Z", owner: { login: "o" } }, { number: 2, title: "Old", url: "u", closed: true, updatedAt: "2025-01-01T00:00:00Z", owner: null }] } } });
  if (_cmd === "git" && /rev-parse/.test(text)) return { code: 0, stdout: "/c/app\n", stderr: "" };
  if (/printf "d/.test(text)) return { code: 0, stdout: "d\tsrc\nf\tREADME.md\nf\ta.js\nd\tdocs\n", stderr: "" };
  if (/inspect/.test(text)) return { code: 0, stdout: "git git@github.com:o/app.git\n", stderr: "" };
  if (/director-project/.test(text)) return { code: 0, stdout: JSON.stringify({ installed: [], created: true }), stderr: "" };
  if (/instruction|director:sessions/.test(text)) return { code: 0, stdout: "claude|yes\ncodex|no\ncopilot|none\n", stderr: "" };
  return { code: 0, stdout: "", stderr: "" };
}

function fixtureFull() {
  globalThis.__exec = answerExec;
  globalThis.__agents = [{ key: "claude", name: "Claude Code", installed: true }, { key: "codex", name: "Codex", installed: true }, { key: "pi", name: "Pi", installed: false }];
  globalThis.__picked = "/picked/folder";
  const proj = { owner: "o", number: 1 };
  store.S.config = { repos: [{ repo: "o/app", machines: { "": { clone: "/c/app", worktrees: "/c/app/.wt" } } }], projects: [{ repo: "o/app", project: proj }],
    types: { question: "Question", bug: "Bug", feature: "Feature", requirement: "Requirement", task: "Task" },
    statuses: { work: ["Todo", "In Progress", "Complete", "Done"], wip: ["In Progress"], done: ["Done"], question: { asked: "Asked", answered: "Answered", resolved: "Resolved" } },
    fields: { status: "Status", iteration: "Iteration", estimate: "Estimate", start: "Start", target: "Target" },
    branchIssuePattern: "(?:^|[/_-])(\\d+)(?:[-_]|$)", editor: ["micro"], identities: [], machineAliases: {}, projectsFolder: {},
    usage: [{ name: "Claude" }], refreshSeconds: { github: 120, machines: 15, usage: 300 }, resume: { claude: ["claude", "--continue"] }, answerKeys: { claude: { once: "1", session: "2", deny: "esc", labels: {} } } };
  store.S.configText = JSON.stringify(store.S.config);
  store.S.projectErrors = {}; store.S.depErrors = {}; store.S.configError = null;
  const its = [{ id: "I1", title: "Iteration 1", startDate: new Date(now - 14 * D).toISOString().slice(0, 10), duration: 14 }, { id: "I2", title: "Iteration 2", startDate: new Date(now).toISOString().slice(0, 10), duration: 14 }];
  store.S.projects["o/1"] = { id: "P", title: "Plan", url: "https://x", repoName: "o/app", fetchedAt: now, fullAt: now,
    status: { id: "F", options: [{ id: "a", name: "Todo", color: "GRAY" }, { id: "b", name: "In Progress", color: "YELLOW" }, { id: "c", name: "Done", color: "GREEN" }, { id: "d", name: "Asked" }, { id: "e", name: "Answered" }] },
    iterations: its,
    items: Array.from({ length: 8 }, (_x, i) => ({ itemId: `i${i}`, number: i + 1, title: `Item ${i + 1}`, url: "u", repo: "o/app", type: i === 0 ? "Question" : i === 1 ? "Bug" : "Task", status: i === 0 ? "Asked" : ["Todo", "In Progress", "Done"][i % 3],
      createdAt: now - 9 * D, updatedAt: now - D, statusAt: now - D, closedAt: i % 3 === 2 ? now - D : null, iteration: its[i % 2], estimate: 2, start: new Date(now - 3 * D).toISOString().slice(0, 10), target: new Date(now + 9 * D).toISOString().slice(0, 10), state: i === 7 ? "CLOSED" : "OPEN", labels: [], assignees: ["me"], body: "Body", parent: i > 2 ? { number: 3, title: "Item 3", repo: "o/app" } : null })) };
  H.sessionData.spaces = [
    { id: "s1", name: "app", branch: "feat-3-thing", folder: "/c/app/.wt/feat-3", machine: null, status: "blocked", active: true, tabs: [{ id: "tab1", name: "main", changed_at: now - 1000, working_since: now - 5000 }] },
    { id: "s2", name: "plain", branch: "main", folder: "/tmp/x", machine: "remote", status: "idle", tabs: [] },
    { id: "s3", name: "work", branch: null, folder: "/tmp/y", machine: null, status: "working", tabs: [{ changed_at: now - 500 }] },
  ];
  H.sessionData.agents = [
    { address: "t1", space: "s1", pane_name: "claude", program: { name: "claude", key: "claude", agent: true }, status: "blocked", focused: true },
    { address: "t3", space: "s3", pane_name: "codex", program: { name: "codex", key: "codex", agent: true }, status: "working", tabs: [{ changed_at: now - 500 }] },
  ];
  H.sessionData.terminals = [
    { address: "t1", state: "live", name: "claude", program: { name: "claude", key: "claude", agent: true }, report: { kind: "permission", title: "Run ls", msg: "ls -la", app: "claude" }, records: { "plan/1": { title: "Step one", state: "done" }, "plan/2": { title: "Step two", state: "running" } }, labels: {} },
    { address: "t2", state: "live", parent: "t1", name: "dev server", program: { name: "node" }, labels: { "herdr.space": "s1", "process.action": "x", "herdr.tab": "tab1" }, cwd: "/c/app", argv: ["node", "dev.js"] },
    { address: "t9", state: "exited", name: "old", program: { name: "claude", key: "claude", agent: true }, report: { msg: "done", app: "claude" }, started_ms: now - 5000, finished_ms: now - 1000, cwd: "/c/app", exit_code: 0 },
  ];
  store.S.reqScreen = { t1: "Do you want to proceed?\n 1. Yes\n 2. Yes, don't ask again\n 3. No\nEsc to cancel" };
  store.S.ctx = { t1: { pct: 52, tokens: 100 }, t3: { pct: 20 } };
  store.S.usage = [{ name: "Claude", window: "5h", pct: 40, resetAt: now + 3600e3, detail: "x" }, { name: "Claude", window: "7d", pct: 90, resetAt: null, stale: true, at: now - D },
    { name: "Copilot", metered: true, spend: 12.5, budget: 50, budgetFrom: "org", pct: 25 }, { name: "Copilot2", metered: true, spend: 3, budget: null, budgetNote: "none", pct: 0 }, { name: "Codex", missing: true, hint: "wait" }, { name: "Gem", error: "none" }, { name: "Q", quota: true, unlimited: true, window: "mo", pct: 0, detail: "none" }];
  const G = 2 ** 30;
  store.S.machineStats = { "": { host: "mac", os: "darwin", cpus: 8, cpu: 12, load: 1, mem: 50, memUsed: 8 * G, memTotal: 16 * G, disk: 50, gpu: 10, gpuInfo: { cores: 10 }, at: now }, remote: { error: "ssh failed" } };
  globalThis.__machines = [{ name: null, layout: "ready" }, { name: "remote", layout: "ready" }];
  store.S.prs = { "o/app@feat-3-thing": { number: 9, title: "PR", url: "u", state: "OPEN", checks: [{ name: "ci", state: "SUCCESS" }], reviews: [], comments: [], mergeable: "MERGEABLE" } };
  store.S.specs = { "o/app#3": { body: "# Spec\ntext", at: now } };
  store.S.history = [{ id: "h1", address: "t8", name: "claude", program: "claude", key: "claude", started: now - 9000, ended: now - 3000, exit: 0, msg: "done", cwd: "/c/app", session: "abc", screen: "bye" }];
  store.S.last = { github: now, machines: now, usage: now };
  store.S.snapshots = { "o/1": { data: { firstSeen: {}, days: Array.from({ length: 10 }, (_x, d) => ({ date: new Date(now - (10 - d) * D).toISOString().slice(0, 10), counts: { Todo: 5 - (d >> 2), "In Progress": 2, Done: d }, points: { Todo: 10, "In Progress": 4, Done: d * 2 } })) } } };
  store.S.deps = { "o/app": [["o/app#1", "o/app#2"], ["o/app#2", "o/app#3"], ["x/y#5", "o/app#4"], ["o/app#6", "o/app#5"]] };
  store.S.mergedPRs = { "o/app": [{ repo: "o/app", number: 20, title: "Merged", mergedAt: now - 2 * D, createdAt: now - 4 * D, additions: 10, deletions: 5, author: "me" }] };
  H.setShared("director.rev", 1);
  globalThis.__panes = [{ pane: "p1", terminal: "t1", tab: "tab1", program: { name: "claude" }, zoomed: false }, { pane: "p2", terminal: "t4", tab: "tab1", program: { shell: true }, cwd: "/c/app" }];
  globalThis.__focused = { terminal: "t1" };
  store.S.history.push({ id: "h2", address: "t11", name: "codex", program: "codex", key: "codex", started: now - 9000, ended: now - 3000, exit: 1, cwd: "/c/app", space: "s1", repo: "o/app", issue: 3, branch: "feat-3", machine: "remote" },
    { id: "h3", address: "t12", app: "copilot", argv: ["copilot"], ended: now - 3 * D }, { id: "h4", address: "t13", argv: ["weird"], ended: now - 9 * D, exit: 0, msg: "m", title: "Titled" });
  const base = { repo: "o/app", kind: "agent", agent: "claude", bypass: true, schedule: { cron: "0 * * * *" }, prompt: "Run the train.", active: true, created: now - D, machine: null };
  A.items = [{ ...base, id: "a1", name: "Hourly train", model: "claude-sonnet-5-5", reasoning: "high" },
    { ...base, id: "a2", name: "Failing", agent: "codex", schedule: { cron: "30 6 * * 1-5" } },
    { ...base, id: "a3", name: "Script", kind: "script", script: "echo hi", schedule: { cron: "*/15 * * * *" } },
    { ...base, id: "a4", name: "Once later", schedule: { once: now + 3600e3 }, agent: "copilot" },
    { ...base, id: "a5", name: "Once done", schedule: { once: now - 3600e3 } },
    { ...base, id: "a6", name: "Paused", active: false, repo: "o/other" }];
  A.state = { once: { a5: now - 3600e3 }, directors: {} };
  A.seen = {}; A.sched = { installed: true };
  // The files the app would hold, so a click that reloads the list sees the same automations.
  const DIR = "/Users/x/.config/herdr-app/director";
  const disk = new Map();
  globalThis.__read = async (p) => disk.get(p) ?? null;
  globalThis.__write = async (p, text) => { disk.set(p, text); return null; };
  A.text = `${JSON.stringify({ items: A.items })}\n`; disk.set(`${DIR}/automations.json`, A.text);
  disk.set(`${DIR}/automations/state.json`, JSON.stringify(A.state));
  A.runs = {
    a1: [{ id: "r1", state: "live", started: now - 60000, address: "t1", space: "s1", session: "abc", agent: "claude", repo: "o/app", branch: "b", worktree: "/w" }],
    a2: [{ id: "r2", state: "failed", started: now - 7200e3, ended: now - 7000e3, exit: 2, error: "boom", agent: "codex", kind: "agent", screen: "oops" }, { id: "r3", state: "done", started: now - 9000e3, ended: now - 8900e3, exit: 0, manual: true, kept: true, clone: "/c" }],
    a3: [{ id: "r4", state: "skipped", started: now - 1000 }, { id: "r5", state: "failed", schedulerRecovered: true, started: now - 5000, ended: now - 4000 }],
  };
  for (const [id, runs] of Object.entries(A.runs)) disk.set(`${DIR}/automations/runs/${id}.json`, JSON.stringify({ runs }));
}

const ALLOWED = { newSession: ['div.child("")'], pm: ['div.child("")'], automationsView: ['div.child("")'] };
// Known defects, kept as expected failures: the app rejects an empty child (see tests/render/README.md).
test("new-session dialog draws no empty child when no agent is installed", { todo: "views/dialogs.js:165 child(\"\") when no agent is known" }, async () => {
  fixture();
  assert.deepEqual((await drawAll("newSession", views.newSession, {}, {}, 1)).problems, []);
});
test("an automation's run list draws no empty child for a run that has not ended", { todo: "views/automations.js:294 child(\"\") when a run has no ended time" }, async () => {
  fixture();
  assert.deepEqual((await drawAll("automationsView", views.automationsView, {}, { "auto.sel": "a1" }, 1)).problems, []);
});
test("roadmap bars narrower than 80px draw no empty child", { todo: "views/pm.js:467 child(\"\") for a narrow bar" }, async () => {
  fixture();
  assert.deepEqual((await drawAll("pm", views.pm, {}, { "pm.tab": "roadmap" }, 1)).problems, []);
});
const SHARED_KEYS = ["view", "mode", "query", "nav.filter", "nav.terms", "alert", "auto.sel", "auto.run", "machine", "history", "q.filter", "q.project", "q.sel",
  "board.project", "board.iter", "board.type", "board.card", "board.menu", "pm.project", "pm.tab", "pm.metric", "pm.drill", "pm.burndown", "pm.menu", "dep.sel", "dep.linked", "dep.lane", "rm.zoom", "rm.tasks", "rm.done"];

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
    assert.deepEqual(r.problems.filter((p) => !(ALLOWED[name] ?? []).includes(p)), []);
    if (text && mode === "full") assert.ok(r.first.toLowerCase().includes(text.toLowerCase()), `expected "${text}" in: ${r.first.slice(0, 300)}`);
  });
}

/** Nothing known yet: no sessions, no config, no usage, no machine stats. */
function bare() {
  delete globalThis.__machines; globalThis.__agents = [];
  store.S.config = null; store.S.configText = null; store.S.configError = "missing";
  store.S.projects = {}; store.S.deps = {}; store.S.mergedPRs = {}; store.S.history = []; store.S.prs = {}; store.S.specs = {}; store.S.ctx = {};
  store.S.usage = []; store.S.machineStats = {}; store.S.snapshots = {}; store.S.reqScreen = {}; store.S.last = {};
  H.sessionData.spaces = []; H.sessionData.agents = []; H.sessionData.terminals = [];
}

/** The other side of the branches: errors, finished and idle work, merged and failing PRs, unreachable machines, a remote session. */
function alt() {
  store.S.projectErrors = { "o/1": "GraphQL failed" }; store.S.configError = "bad json";
  store.S.config.repos.push({ repo: "o/other" }, { repo: "x/rel", machines: { remote: { clone: "/r/rel", worktrees: "/r/rel/.wt" } } });
  store.S.config.projects.push({ repo: "o/other", project: { owner: "o", number: 2 } });
  store.S.config.identities = [{ key: "work", name: "Work", configDir: "/cfg" }];
  store.S.config.repos[0].identity = "work";
  store.S.config.machineAliases = { remote: "Build box" };
  H.sessionData.spaces = [
    { id: "s1", name: "app", branch: "feat-3-thing", folder: "/c/app/.wt/feat-3", machine: null, status: "done", active: false, tabs: [] },
    { id: "s2", name: "rem", branch: "fix-12", folder: "/r/rel/.wt/fix-12", machine: "remote", status: "idle", active: true, tabs: [{ changed_at: now - 99999999 }] },
    { id: "s4", name: "term", branch: null, folder: "/tmp/z", machine: null, status: "idle", active: false, tabs: [] },
  ];
  H.sessionData.agents = [
    { address: "remote:t5", space: "s2", pane_name: null, program: { name: "copilot", key: "copilot", agent: true }, status: "blocked" },
    { address: "t6", space: "s2", pane_name: null, program: { name: "codex", key: "codex", agent: true }, status: "idle" },
    { address: "t7", space: "s1", pane_name: "claude", program: { name: "claude", key: "claude", agent: true }, status: "done" },
  ];
  H.sessionData.terminals = [
    { address: "remote:t5", state: "live", name: "copilot", program: { name: "copilot", key: "copilot", agent: true }, report: { kind: "question", msg: "Which one?", app: "copilot" }, labels: {} },
    { address: "t6", state: "live", name: "codex", program: { name: "codex", key: "codex", agent: true }, labels: {} },
    { address: "t7", state: "live", name: "claude", program: { name: "claude", key: "claude", agent: true }, labels: {} },
    { address: "t8", state: "live", parent: "t6", name: "vite", program: { name: "vite" }, labels: {}, argv: ["vite"] },
    { address: "t10", state: "exited", name: "gone", program: { name: "codex", key: "codex", agent: true }, started_ms: now - 99999, finished_ms: now - 50000, exit_code: 1, cwd: "/c/app" },
  ];
  store.S.reqScreen = { "remote:t5": "Pick:\n 1. A\n 2. B\nEsc to cancel" };
  store.S.ctx = { t7: { pct: 75 }, t6: { pct: 10 } };
  const G = 2 ** 30;
  store.S.machineStats = { "": { host: "mac", os: "darwin", cpus: 8, cpu: 95, mem: 70, memUsed: 11 * G, memTotal: 16 * G, disk: 91, gpu: 99, gpuInfo: { count: 2 }, at: now }, remote: { os: "linux", cpus: 4, cpu: 5, mem: 20, memUsed: G, memTotal: 4 * G, gpu: 5, gpuInfo: {}, at: now - 99999999 }, down: { offline: true } };
  globalThis.__machines = [{ name: null, layout: "ready" }, { name: "remote", layout: "ready" }, { name: "down", layout: "unavailable" }];
  store.S.usage = [{ name: "Claude", window: "5h", pct: 99, resetAt: now + 60e3 }, { name: "Claude · Work", missing: true }];
  store.S.prs = { "o/app@feat-3-thing": { number: 9, title: "PR", url: "u", state: "MERGED", statusCheckRollup: [{ name: "ci", conclusion: "FAILURE" }, { context: "x", state: "PENDING" }, { name: "y", status: "IN_PROGRESS" }], reviewDecision: "CHANGES_REQUESTED", mergeable: "CONFLICTING", isDraft: true } };
  store.S.specs = { "o/app#3": { loading: true }, "o/app#12": { error: "nope" } };
  const proj = store.S.projects["o/1"];
  for (const it of proj.items) { it.iteration = null; it.estimate = null; it.status = it.status === "Done" ? "Todo" : "Done"; it.closedAt = null; it.assignees = []; it.labels = [{ name: "x", color: "ff0000" }]; it.start = null; it.target = null; }
  proj.items[0].type = "Question"; proj.items[0].status = "Answered";
  store.S.deps = { "o/app": [] };
  A.state = { directors: { "o/app": null }, once: {} }; A.sched = { installed: false, error: "no python" };
  A.items.push({ repo: "o/app", id: "a7", name: "Wide", kind: "agent", agent: "codex", schedule: { cron: "0 0 1 1 *" }, active: true, prompt: "p" });
  store.S.last = { github: null, machines: now - 99999999, usage: null };
}

/** The active session is a plain one: no repository, no issue, no pull request, a zoomed agent pane and no shell. */
function plain() {
  for (const sp of H.sessionData.spaces) sp.active = sp.id === "s3";
  globalThis.__panes = [{ pane: "p3", terminal: "t3", tab: "tab3", program: { name: "codex" }, zoomed: true }];
  globalThis.__focused = { terminal: "t3" };
  store.S.reqScreen = {}; store.S.prs = {};
  H.sessionData.terminals[0].report = { kind: "auth", msg: "", app: "claude" };
  store.S.history[1].screen = "kept screen";
}
