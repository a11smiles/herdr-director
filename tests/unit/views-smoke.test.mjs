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
const { default: Director } = await import("../../mods/director/main.js");

const now = Date.now(), D = 864e5;
const mkcx = (what, dead = () => false) => ({ notify() { if (dead()) problems.push(`${what}: notify on dead cx`); }, spawn(f) { Promise.resolve().then(() => f(mkcx(what + " task"))).catch(() => {}); }, stop_propagation() {}, open_url() {}, focus() {}, blur() {} });

function fixture() {
  const proj = { owner: "o", number: 1 };
  store.S.config = { repos: [{ repo: "o/app", machines: { "": { clone: "/c/app", worktrees: "/c/app/.wt" } } }], projects: [{ repo: "o/app", project: proj }],
    types: { question: "Question", bug: "Bug", feature: "Feature", requirement: "Requirement", task: "Task" },
    statuses: { work: ["Todo", "In Progress", "Complete", "Done"], wip: ["In Progress"], done: ["Done"], question: { asked: "Asked", answered: "Answered", resolved: "Resolved" } },
    fields: { status: "Status", iteration: "Iteration", estimate: "Estimate", start: "Start", target: "Target" },
    branchIssuePattern: "(?:^|[/_-])(\\d+)(?:[-_]|$)", editor: ["micro"], identities: [], machineAliases: {}, projectsFolder: {},
    usage: [{ name: "Claude" }], refreshSeconds: { github: 120, machines: 15, usage: 300 }, resume: { claude: ["claude", "--continue"] }, answerKeys: { claude: { once: "1", session: "2", deny: "esc", labels: {} } } };
  store.S.configText = JSON.stringify(store.S.config);
  const its = [{ title: "Iteration 1", startDate: new Date(now - 14 * D).toISOString().slice(0, 10), duration: 14 }, { title: "Iteration 2", startDate: new Date(now).toISOString().slice(0, 10), duration: 14 }];
  store.S.projects["o/1"] = { id: "P", title: "Plan", url: "https://x", repoName: "o/app", fetchedAt: now, fullAt: now,
    status: { id: "F", options: [{ id: "a", name: "Todo", color: "GRAY" }, { id: "b", name: "In Progress", color: "YELLOW" }, { id: "c", name: "Done", color: "GREEN" }, { id: "d", name: "Asked" }, { id: "e", name: "Answered" }] },
    iterations: its,
    items: Array.from({ length: 8 }, (_x, i) => ({ itemId: `i${i}`, number: i + 1, title: `Item ${i + 1}`, url: "u", repo: "o/app", type: i === 0 ? "Question" : i === 1 ? "Bug" : "Task", status: i === 0 ? "Asked" : ["Todo", "In Progress", "Done"][i % 3],
      createdAt: now - 9 * D, updatedAt: now - D, statusAt: now - D, closedAt: i % 3 === 2 ? now - D : null, iteration: its[i % 2], estimate: 2, labels: [], assignees: ["me"], body: "Body", parent: i > 2 ? { number: 3, repo: "o/app" } : null })) };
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
  store.S.machineStats = { "": { host: "mac", cpu: 12, mem: 40, disk: 50, gpu: 10, at: now, memUsed: 8, memTotal: 16 }, remote: { cpu: 5, at: now } };
  store.S.prs = { "o/app@feat-3-thing": { number: 9, title: "PR", url: "u", state: "OPEN", checks: [{ name: "ci", state: "SUCCESS" }], reviews: [], comments: [], mergeable: "MERGEABLE" } };
  store.S.specs = { "o/app#3": { body: "# Spec\ntext", at: now } };
  store.S.history = [{ id: "h1", address: "t8", name: "claude", program: "claude", key: "claude", started: now - 9000, ended: now - 3000, exit: 0, msg: "done", cwd: "/c/app", session: "abc", screen: "bye" }];
  store.S.last = { github: now, machines: now, usage: now };
  store.S.snapshots = {};
  H.setShared("director.rev", 1);
}

function drawAll(name, v, P = {}, vw = null) {
  reset(); H.setProps({ view: name, ...P });
  const self = Object.create(null);
  for (const [k, f] of Object.entries(v)) if (typeof f === "function" && k !== "init" && k !== "render") self[k] = f.bind(self);
  let dead = false;
  const cx = mkcx(name, () => dead);
  v.init?.call(self, cx);
  const tree = v.render.call(self, cx);
  dead = true;
  const ids = new Set(); let clicks = 0;
  walk(tree, (st) => { if (st.id) { if (ids.has(st.id)) problems.push("duplicate id " + st.id); ids.add(st.id); } });
  walk(tree, (st) => { for (const [n, a] of st.calls) if (n === "on_click") { clicks++; try { const r = a[0]({}, mkcx(name + " click " + st.id)); if (r?.catch) r.catch(() => {}); } catch (e) { problems.push(`click ${st.id}: ${e.message}`); } } });
  return { tree, clicks, self, problems: [...new Set(problems)] };
}

const CASES = {
  rail: {}, topbar: {}, status: {}, nav: {}, dashboard: {}, control: {}, controlMachines: {}, controlUsage: {},
  sessionHeader: {}, sessionBar: {}, agentTabs: {}, plan: {}, spec: {}, worktree: {}, servers: {}, pr: {}, agentRequest: {}, termBar: {},
  board: {}, questions: {}, pm: {}, history: {}, alerts: {}, machinesView: {}, newSession: {}, settingsView: {}, reposView: {}, menuView: { key: "k", title: "T", options: [{ value: 1, label: "One", on: true, sub: "s" }, { value: 2, label: "Two" }] },
  automationsView: {}, complianceView: {},
};
// The new-session dialog draws an empty status line until herdr reports an installed agent (the stand-in reports none).
const ALLOWED = { newSession: ['div.child("")'] };
for (const [name, P] of Object.entries(CASES)) {
  test(`${name} draws cleanly and its click handlers run`, async () => {
    fixture();
    const v = views[name];
    assert.ok(v, `no view ${name}`);
    const r = drawAll(name, v, P);
    await new Promise((res) => setTimeout(res, 5));
    assert.deepEqual(r.problems.filter((p) => !(ALLOWED[name] ?? []).includes(p)), []);
  });
}
