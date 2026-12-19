// lib/store.js refreshers: machine stats, usage meters, context files, request screens, history, resume lines,
// agent instruction checks and the loops' tick. Through the render stand-ins for herdr, with a temp app home.
import { register } from "node:module";
process.removeAllListeners("warning");
register("../render/hooks.mjs", import.meta.url);
const { test, beforeEach } = await import("node:test");
const assert = (await import("node:assert/strict")).default;
const { mkdtempSync, mkdirSync, writeFileSync, rmSync } = await import("node:fs");
const { tmpdir } = await import("node:os");
const { join } = await import("node:path");
const H = await import("../render/stubs/herdr.mjs");
const root = mkdtempSync(join(tmpdir(), "director-store-"));
process.once("exit", () => rmSync(root, { recursive: true, force: true }));
globalThis.__appHome = join(root, "app"); globalThis.__home = root;
const dir = join(root, "app/director");
mkdirSync(join(dir, "context"), { recursive: true });
const st = await import("../../mods/director/lib/store.js");
const { S } = st;

let calls, answers, files, notes;
beforeEach(() => {
  calls = []; answers = []; files = new Map(); notes = [];
  globalThis.__read = async (p) => files.get(p) ?? null;
  globalThis.__write = async (p, t) => { files.set(p, t); return null; };
  globalThis.__notify = (n) => { notes.push(n); };
  globalThis.__exec = async (cmd, args, opts) => {
    calls.push([cmd, args, opts]);
    const hit = answers.find(([m]) => m(cmd, args, opts));
    const r = hit ? (typeof hit[1] === "function" ? hit[1](cmd, args, opts) : hit[1]) : { code: 0, stdout: "", stderr: "" };
    if (r instanceof Error) throw r;
    return r;
  };
  globalThis.__machines = [{ name: null, layout: "ready" }];
  Object.assign(S, { config: null, machineStats: {}, usage: [], ctx: {}, history: null, histText: null, reqScreen: undefined, watch: undefined, last: {}, busy: {}, projects: {} });
  H.sessionData.spaces = []; H.sessionData.agents = []; H.sessionData.terminals = [];
});
const ok = (stdout) => ({ code: 0, stdout, stderr: "" });
const statsCall = (c, a) => c === "sh" && a[2] === "stats";

test("refreshMachines reads a mac, a linux box with an NVIDIA GPU, an unreachable machine and a bad reply", async () => {
  globalThis.__machines = [{ name: null, layout: "ready" }, { name: "lin", layout: "ready" }, { name: "down", layout: "unavailable" }, { name: "bad", layout: "ready" }, { name: "weird", layout: "ready" }];
  answers.push([(c, a, o) => statsCall(c, a) && o.on === null, ok("darwin 8 1.5 17179869184 8589934592 42% 12.5\nMy Mac\ngpu|37|10|Apple M3|1|50|1200\n")],
    [(c, a, o) => statsCall(c, a) && o.on === "lin", ok("linux 4 0.2 8589934592 2147483648 30% 150\nbox\ngpu|80||RTX|2\n")],
    [(c, a, o) => statsCall(c, a) && o.on === "bad", { code: 1, stdout: "", stderr: "ssh: refused\nsecond" }],
    [(c, a, o) => statsCall(c, a) && o.on === "weird", ok("plan9 1 0 0 0 0% 0\nhost\n")]);
  await st.refreshMachines();
  const mac = S.machineStats[""];
  assert.deepEqual([mac.os, mac.cpus, mac.cpu, mac.mem, mac.disk, mac.gpu, mac.gpuInfo.cores, mac.gpuActive, mac.gpuMhz, mac.host], ["darwin", 8, 12.5, 50, 42, 37, 10, 50, 1200, "My Mac"]);
  const lin = S.machineStats.lin;
  assert.deepEqual([lin.cpu, lin.gpu, lin.gpuInfo.count, lin.gpuInfo.cores], [100, 80, 2, null]);
  assert.deepEqual(S.machineStats.down, { offline: true });
  assert.match(S.machineStats.bad.error, /second/);
  assert.match(S.machineStats.weird.error, /couldn't read/);
  await st.refreshMachines();
  assert.equal(calls.filter((c) => c[2]?.on === null).at(-1)[1][3], "quick");
});

test("refreshUsage reads command meters: windows, a flat reading, a stale window, missing data and errors", async () => {
  const future = Math.floor(Date.now() / 1000) + 3600, past = Math.floor(Date.now() / 1000) - 3600;
  const cmd = (name, out) => ({ name, provider: "command", command: ["sh", "-c", name] });
  st.cfg().usage; // defaults exist before a config loads
  S.config = { ...st.cfg(), identities: [], usage: [cmd("a"), cmd("b"), cmd("c"), cmd("d"), cmd("e"), { name: "skip", provider: "other" }] };
  const reply = { a: { windows: [{ name: "5h", used_pct: 40, resets_at: future }, { name: "7d", used_pct: 90, resets_at: past }, { name: "x", used_pct: "no" }], credits: { has: true, balance: 12345.6 }, at: 5 },
    b: { used_pct: 10, reset: future, window: "5h", credits: { unlimited: true } }, c: null, d: { windows: [] } };
  answers.push([(c, a) => c === "sh" && ["a", "b", "c", "d"].includes(a[1]), (c, a) => ok(JSON.stringify(reply[a[1]]))], [(c, a) => a[1] === "e", new Error("exec failed")]);
  await st.refreshUsage(true);
  const by = (n) => S.usage.filter((u) => u.name === n);
  assert.deepEqual(by("a").map((u) => [u.window, u.pct, u.stale, u.detail]), [["5h", 40, false, "12,345 credits left"], ["7d", 90, true, "12,345 credits left"]]);
  assert.equal(by("b")[0].detail, "unlimited credits");
  assert.equal(by("b")[0].window, "5h");
  assert.equal(by("c")[0].missing, true);
  assert.equal(by("d")[0].missing, true);
  assert.match(by("e")[0].error, /exec failed/);
  assert.equal(by("skip").length, 0);
});

test("refreshUsage explains a silent Claude meter from the status line's heartbeat, and keeps billing rows when told", async () => {
  S.config = { ...st.cfg(), identities: [{ key: "w", name: "Work", configDir: "/cfg" }], usage: [{ name: "Claude", provider: "command", command: ["sh", "-c", "x"] }, { name: "Copilot", provider: "github-copilot-billing" }] };
  S.usage = [{ name: "Copilot", metered: true, spend: 1, pct: 1 }];
  answers.push([(c, a) => a[1] === "-c", ok("")]);
  await st.refreshUsage(false);
  const claude = S.usage.filter((u) => u.name === "Claude");
  assert.match(claude[0].hint, /hasn't run Director's status line/);
  assert.match(S.usage.find((u) => u.name === "Claude · Work").hint, /Set up Claude/);
  assert.equal(S.usage.find((u) => u.name === "Copilot").spend, 1);
  for (const [hb, want] of [[{ at: Date.now(), error: "bad" }, /failed on its last run/], [{ at: Date.now(), version: "2" }, /sent no plan usage/]]) {
    files.set(`${dir}/usage/claude-statusline.json`, JSON.stringify(hb));
    await st.refreshUsage(false);
    assert.match(S.usage.find((u) => u.name === "Claude").hint, want);
  }
});

test("refreshContext keeps fresh numeric readings from files and merges non-Claude harness readings", async () => {
  writeFileSync(join(dir, "context/term__1.json"), JSON.stringify({ pct: 30, at: Date.now() }));
  writeFileSync(join(dir, "context/old.json"), JSON.stringify({ pct: 30, at: 1 }));
  writeFileSync(join(dir, "context/bad.json"), "{");
  writeFileSync(join(dir, "context/skip.txt"), "x");
  files.set(`${dir}/context/term__1.json`, JSON.stringify({ pct: 30, at: Date.now() }));
  files.set(`${dir}/context/old.json`, JSON.stringify({ pct: 30, at: 1 }));
  files.set(`${dir}/context/bad.json`, "{");
  H.sessionData.agents = [{ address: "cx", space: "s", program: { name: "codex", key: "codex" } }, { address: "cl", space: "s", program: { name: "claude", key: "claude" } }];
  answers.push([(c, a) => a[1]?.includes("agent-context"), ok(JSON.stringify({ cx: { pct: 12, at: Date.now() } }))]);
  await st.refreshContext();
  assert.deepEqual(Object.keys(S.ctx).sort(), ["cx", "term/1"]);
  assert.equal(st.ctxOf("1") ?? null, null);
  assert.equal(st.ctxOf("x:cx").pct, 12);
  answers.length = 0;
  answers.push([(c, a) => a[1]?.includes("agent-context"), new Error("nope")]);
  await st.refreshContext();
  assert.deepEqual(Object.keys(S.ctx), ["term/1"]);
});

test("refreshContext also reads the process's meters from the user's temp folder through a shell, the newer reading winning", async () => {
  const now = Date.now();
  for (const [name, v] of [["both", { pct: 10, at: now - 5000 }], ["kept", { pct: 20, at: now }]]) {
    writeFileSync(join(dir, `context/${name}.json`), JSON.stringify(v));
    files.set(`${dir}/context/${name}.json`, JSON.stringify(v));
  }
  for (const name of ["term__1", "old", "bad"]) rmSync(join(dir, `context/${name}.json`), { force: true });
  const listed = [["both.json", { pct: 44, at: now }], ["kept.json", { pct: 99, at: now - 9000 }], ["stale.json", { pct: 5, at: 1 }],
    ["mac__t7.json", { pct: 61.5, at: now, source: "claude-code", by: "process" }], ["note.txt", { pct: 1, at: now }]]
    .map(([name, v]) => `${name}\t${JSON.stringify(v)}`).concat(["torn.json\t{", "no tab here", ""]).join("\n");
  const temp = (c, a) => c === "sh" && a[1] === st.CONTEXT_TEMP_FILES;
  calls.length = 0;
  answers.push([temp, ok(listed)]);
  await st.refreshContext();
  // fs reads only inside the mod's granted roots, so the temp folder is never given to it: the shell lists it
  assert.equal(calls.filter(([c, a]) => temp(c, a)).length, 1);
  assert.match(st.CONTEXT_TEMP_FILES, /DARWIN_USER_TEMP_DIR.*\/herdr-context".*\[ ! -L "\$d" \] && \[ -O "\$d" \] \|\| exit 0.*\.panel-reads/);
  assert.equal(st.CONTEXT_TEMP_DIR, "herdr-context");
  assert.deepEqual(Object.keys(S.ctx).sort(), ["both", "kept", "mac/t7"]);
  assert.equal(st.ctxOf("both").pct, 44);
  assert.equal(st.ctxOf("kept").pct, 20);
  assert.equal(st.ctxOf("mac/t7").pct, 61.5);
  for (const answer of [{ code: 1, stdout: listed, stderr: "" }, new Error("no shell")]) {
    answers.length = 0;
    answers.push([temp, answer]);
    await st.refreshContext();
    assert.deepEqual(Object.keys(S.ctx).sort(), ["both", "kept"]);
    assert.equal(st.ctxOf("both").pct, 10);
  }
  answers.length = 0;
});

test("refreshContext's own shell command, run for real, lists a temp folder's readings and stamps it for the process", async () => {
  const { spawnSync } = await import("node:child_process");
  const { existsSync, symlinkSync, renameSync, statSync, utimesSync } = await import("node:fs");
  const base = join(root, "real-temp"), temp = join(base, "herdr-context"), stamp = join(temp, st.CONTEXT_PANEL_ACK);
  mkdirSync(temp, { recursive: true });
  const now = Date.now();
  writeFileSync(join(temp, "t7.json"), JSON.stringify({ pct: 61.5, at: now, source: "claude-code", by: "process" }));
  writeFileSync(join(temp, "mac__t8.json"), `{"pct": 7,\n "at": ${now}}\n`);
  writeFileSync(join(temp, "old.json"), JSON.stringify({ pct: 5, at: 1 }));
  writeFileSync(join(temp, "torn.json"), "{");
  writeFileSync(join(temp, "note.txt"), JSON.stringify({ pct: 1, at: now }));
  symlinkSync(join(temp, "t7.json"), join(temp, "link.json"));
  for (const name of ["both", "kept"]) rmSync(join(dir, `context/${name}.json`), { force: true });
  // The stand-in for Herdr's exec really runs the command the mod asked for, against this folder in place of the user's.
  globalThis.__exec = async (cmd, args, opts) => {
    calls.push([cmd, args, opts]);
    if (cmd !== "sh" || args[1] !== st.CONTEXT_TEMP_FILES) return { code: 0, stdout: "{}", stderr: "" };
    const r = spawnSync(cmd, [...args, "refresh", base], { encoding: "utf8", timeout: opts.timeout });
    return { code: r.status, stdout: r.stdout, stderr: r.stderr };
  };
  await st.refreshContext();
  assert.deepEqual(calls.filter(([c, a]) => a[1] === st.CONTEXT_TEMP_FILES).map(([, a, o]) => [a.length, o]), [[2, { timeout: 5000 }]]);
  assert.deepEqual(Object.keys(S.ctx).sort(), ["mac/t8", "t7"]);
  assert.equal(st.ctxOf("t7").pct, 61.5);
  assert.equal(st.ctxOf("mac/t8").pct, 7);
  assert.equal(st.CONTEXT_PANEL_ACK, ".panel-reads");
  assert.equal(statSync(stamp).size, 0);
  utimesSync(stamp, 1, 1);
  await st.refreshContext();
  assert.ok(Date.now() - statSync(stamp).mtimeMs < 60000, "every listing stamps the folder again");
  // A folder that is a link is neither read nor stamped.
  rmSync(stamp);
  renameSync(temp, join(base, "elsewhere"));
  symlinkSync(join(base, "elsewhere"), temp);
  await st.refreshContext();
  assert.deepEqual(Object.keys(S.ctx), []);
  assert.equal(existsSync(join(base, "elsewhere", st.CONTEXT_PANEL_ACK)), false);
});

test("request screens are read for blocked agents and turned into answer buttons", async () => {
  H.sessionData.spaces = [{ id: "s1", name: "a", branch: null, folder: "/x", machine: null, status: "blocked" }];
  H.sessionData.agents = [{ address: "t1", space: "s1", program: { name: "claude", key: "claude" }, status: "blocked" }];
  H.sessionData.terminals = [{ address: "t1", state: "live", report: { kind: "permission", title: "T", msg: "M" } }];
  answers.push([(c) => Array.isArray(c) && c[0] === "read", ok("Proceed?\n 1. Yes\n 2. No\nEsc to cancel")]);
  await st.refreshRequestScreens();
  const [r] = st.requests();
  assert.deepEqual([r.kind, r.title, r.msg], ["permission", "T", "M"]);
  const opts = st.answerOptions(r);
  assert.deepEqual(opts.map((o) => o.label).slice(0, 2), ["Yes", "No"]);
  assert.ok(opts.some((o) => o.kind === "danger"));
  assert.deepEqual(st.answerOptions({ address: "none" }), []);
  assert.equal(st.answerKeysFor({ key: "Claude-Code" }).once, "1");
  assert.equal(st.answerKeysFor({ key: "other" }), null);
  H.sessionData.agents = [];
  await st.refreshRequestScreens();
  assert.deepEqual(S.reqScreen, {});
  answers.length = 0;
  answers.push([() => true, { code: 1, stdout: "x", stderr: "" }]);
  assert.equal(await st.readScreen("t1"), "");
});

test("history: loaded once from disk, merged with ended terminals, and resume lines come from the record or config", async () => {
  files.set(`${dir}/history.json`, JSON.stringify({ items: [{ id: "h1", address: "a1", started: 10, ended: 100, key: "claude", session: "sess" }] }));
  assert.equal((await st.loadHistory()).length, 1);
  assert.equal(await st.loadHistory(), S.history);
  H.sessionData.terminals = [
    { address: "a1", state: "exited", program: { agent: true, name: "claude" }, started_ms: 10, finished_ms: 100 },
    { address: "a2", state: "exited", program: { agent: true, name: "codex", key: "codex" }, started_ms: 20, finished_ms: 300, exit_code: 3, report: { msg: "m", app: "codex" }, labels: { "herdr.space": "s2" }, argv: ["codex"], cwd: "/c", machine: "r" },
    { address: "a3", state: "exited", name: "shell" }, { address: "a4", state: "live", program: { agent: true } },
    { address: "a5", state: "closed", report: { msg: "x" }, labels: { "director.automation": "auto" } },
  ];
  assert.deepEqual(st.historyList().map((h) => h.address), ["a2", "a1"]);
  assert.deepEqual(st.historyList()[0].exit, 3);
  S.history = null; S.histText = null;
  files.set(`${dir}/history.json`, "{bad");
  assert.deepEqual(await st.loadHistory(), []);
  assert.deepEqual(st.resumeArgv({ key: "claude", session: "s1" }), ["claude", "--resume", "s1"]);
  assert.deepEqual(st.resumeArgv({ harness: "codex", session: "s2" }), ["codex", "resume", "s2"]);
  assert.deepEqual(st.resumeArgv({ app: "claude-code" }), ["claude", "--continue"]);
  assert.deepEqual(st.resumeArgv({ argv: ["/usr/bin/copilot", "x"] }), ["copilot", "--continue"]);
  assert.equal(st.resumeArgv({ key: "mystery" }), null);
  S.config = { ...st.cfg(), resume: { zed: ["zed", "--again"] } };
  assert.deepEqual(st.resumeArgv({ name: "x", argv: ["zed-editor"] }), ["zed", "--again"]);
  assert.equal(st.resumeArgv({ argv: ["nothing"] }), null);
  assert.deepEqual(st.resumeArgv({ app: "zed" }), ["zed", "--again"]);
});

test("planOf orders plan steps numerically and falls back through title, msg and id", () => {
  H.sessionData.terminals = [{ address: "t", records: { "plan/10": { title: "ten", state: "x" }, "plan/2": { msg: "two" }, "plan/b": { }, "plan/a": {}, other: { title: "no" } } }];
  assert.deepEqual(st.planOf("t").map((p) => [p.id, p.title]), [["plan/a", "a"], ["plan/b", "b"], ["plan/2", "two"], ["plan/10", "ten"]]);
  assert.deepEqual(st.planOf("missing"), []);
});

test("agentInstructions asks the machine, reports its failure, and adds the Process runtime version", async () => {
  answers.push([(c, a) => a[2] === "director-process", ok("v9\n")], [(c, a) => a[2] === "director" && a[4] === "check", ok("claude|yes\ncodex|none\nbad line\ncopilot|\n")]);
  assert.deepEqual(await st.agentInstructions("r", "check"), { claude: "yes", codex: "none", runtime: "v9" });
  answers.length = 0;
  answers.push([(c, a) => a[2] === "director", { code: 1, stdout: "", stderr: "unreachable\nlast line" }]);
  await assert.rejects(st.agentInstructions(null, "remove"), /last line/);
});

test("toastError notifies with the message; sessionMeta, kids and statuses describe a session", () => {
  st.toastError("Title", new Error("why"));
  st.toastError("T2", "plain");
  assert.deepEqual(notes.map((n) => [n.title, n.body, n.level]), [["Title", "why", "error"], ["T2", "plain", "error"]]);
  H.sessionData.spaces = [{ id: "s1", name: "n", branch: "x", folder: "/f", machine: null, status: "working" }];
  H.sessionData.agents = [{ address: "a", space: "s1", pane_name: "p", program: { name: "claude" }, status: "working" }];
  H.sessionData.terminals = [{ address: "a", state: "live" }, { address: "k1", state: "live", parent: "a", name: "kid", status: "error", program: { name: "node" } }, { address: "k2", state: "live", parent: "a", status: "done" }, { address: "k3", state: "dead", parent: "a" }];
  const [s] = st.sessionList();
  assert.deepEqual(s.kids.map((k) => [k.name, k.status]), [["kid", "blocked"], ["k2", "idle"]]);
  assert.equal(st.sessionMeta(s), "claude, node · This computer · 3 agents");
  assert.equal(st.sessionMeta({ agents: [], kids: [] }), "no agent · This computer · 0 agents");
  assert.equal(st.sessionLabel({ issue: 3, title: "T" }), "#3 T");
  assert.equal(st.sessionLabel({ space: { name: "sp" } }), "sp");
  assert.equal(st.sessionLabel({}), "Session");
  assert.equal(st.isPlainTerminal({ agents: [], kids: [], issue: null }), true);
  assert.equal(st.activeSession(), null);
});

test("startLoops runs once, ticks every job through its stand-ins and marks the request card", async () => {
  globalThis.__checking = false;
  try {
    const timers = [], tasks = [];
    const cx = { spawn(f) { const p = Promise.resolve().then(() => f(cx)); tasks.push(p); return p; }, notify() {}, timer: { every: (ms, f) => timers.push([ms, f]) } };
    files.set(`${dir}/config.json`, JSON.stringify({ repos: [] }));
    H.sessionData.spaces = [{ id: "s1", name: "n", branch: null, folder: "/f", machine: null, status: "blocked", active: true }];
    H.sessionData.agents = [{ address: "t1", space: "s1", program: { name: "claude" }, status: "blocked" }];
    H.sessionData.terminals = [{ address: "t1", state: "live", report: { kind: "question" } }];
    st.startLoops(cx);
    st.startLoops(cx);
    assert.deepEqual(timers.map((t) => t[0]), [5000, 250, 1000, 700]);
    await Promise.all(tasks.splice(0));
    assert.ok(S.last.machines && S.last.usage && S.last.ctx && S.last.repos);
    for (const [, f] of timers) f(cx);
    await Promise.all(tasks.splice(0));
    assert.equal(S.reqShown, true);
    assert.ok(H.sessionData.commands.some(([name, arg]) => name === "layout.show" && arg.id === "agent-request"));
    H.sessionData.agents = [];
    timers.find(([ms]) => ms === 700)[1](cx);
    await Promise.all(tasks.splice(0));
    assert.equal(S.reqShown, false);
    S.last = { github: 1 };
    await st.refreshNow();
    assert.deepEqual(S.last, {});
  } finally { globalThis.__checking = true; S.loopBeat = 0; }
});

const projectReply = (items, hasNext = false) => ({ data: { repositoryOwner: { projectV2: { id: "P", title: "Plan", url: "u",
  fields: { nodes: [null, { id: "F", name: "Status", options: [{ id: "o1", name: "Todo" }, { id: "o2", name: "Done" }] },
    { id: "I", name: "Iteration", configuration: { iterations: [{ id: "i1", title: "It 1", startDate: "2026-01-01", duration: 14 }], completedIterations: [] } }] },
  items: { pageInfo: { hasNextPage: hasNext, endCursor: "c1" }, nodes: items } } } } });
const issueNode = (n, extra = {}) => ({ id: `item${n}`, fieldValues: { nodes: [null, { field: { name: "Status" }, name: "Todo", updatedAt: "2026-01-02T00:00:00Z" },
  { field: { name: "Iteration" }, title: "It 1", startDate: "2026-01-01", duration: 14, iterationId: "i1" }, { field: { name: "Estimate" }, number: 3 },
  { field: { name: "Start date" }, date: "2026-01-01" }, { field: { name: "Target date" }, date: "2026-01-09" }, { field: {} }] },
  content: { __typename: "Issue", number: n, title: `I${n}`, url: "u", state: "OPEN", createdAt: "2026-01-01T00:00:00Z", closedAt: null, updatedAt: "2026-01-03T00:00:00Z",
    issueType: { name: "Task" }, repository: { nameWithOwner: "o/a" }, parent: { number: 1, title: "P", issueType: null }, labels: { nodes: [{ name: "x", color: "fff" }] }, ...extra } });

test("refreshGithub pages a project, rebuilds iterations, caches it and reuses it on an incremental read", async () => {
  globalThis.__checking = false;
  try {
    files.set(`${dir}/config.json`, JSON.stringify({ repos: [{ repo: "o/a", project: { owner: "o", number: 1 } }, { repo: "o/b" }], fields: { status: "Status", iteration: "Iteration", estimate: "Estimate", start: "Start date", target: "Target date" } }));
    await st.loadConfig();
    assert.equal(st.configured(), true);
    let page = 0;
    const seen = [];
    answers.push([(c, a) => c === "gh" && a.join(" ").includes("projectV2(number"), (c, a) => {
      seen.push(a.filter((x) => x.startsWith("filter=") || x.startsWith("cursor=")));
      return ok(JSON.stringify(page++ === 0 ? projectReply([issueNode(1), { id: "pr", content: { __typename: "PullRequest" } }, { id: "none", fieldValues: { nodes: [] }, content: null }], true) : projectReply([issueNode(2)])));
    }]);
    await st.refreshGithub(true);
    const proj = S.projects["o/1"];
    assert.deepEqual(proj.items.map((i) => [i.number, i.status, i.estimate, i.iteration?.title, i.start, i.parent?.number]), [[1, "Todo", 3, "It 1", "2026-01-01", 1], [2, "Todo", 3, "It 1", "2026-01-01", 1]]);
    assert.equal(S.projectErrors["o/1"], null);
    assert.equal(proj.fullAt, proj.fetchedAt);
    assert.deepEqual(seen[1], ["cursor=c1"]);
    page = 5;
    answers.length = 0;
    answers.push([(c, a) => c === "gh" && a.join(" ").includes("projectV2(number"), ok(JSON.stringify(projectReply([issueNode(2, { title: "I2 changed" })])))]);
    await st.refreshGithub(true);
    assert.equal(S.projects["o/1"].items.length, 2);
    assert.equal(S.projects["o/1"].items.find((i) => i.number === 2).title, "I2 changed");
    assert.equal(S.projects["o/1"].ver, 1);
    answers.length = 0;
    answers.push([(c, a) => c === "gh" && a.join(" ").includes("projectV2(number"), ok(JSON.stringify({ data: { repositoryOwner: { projectV2: null } } }))]);
    S.projects["o/1"].fullAt = 0;
    await st.refreshGithub(true);
    assert.match(S.projectErrors["o/1"], /not found or not visible/);
    S.configText = null; files.set(`${dir}/config.json`, JSON.stringify({ repos: [] }));
    await st.loadConfig();
    assert.equal(await st.refreshGithub(true), undefined);
  } finally { globalThis.__checking = true; }
});

test("forceGithubSync marks the sync busy and clears it after, and failures reach the sync log", async () => {
  globalThis.__checking = false;
  try {
    files.set(`${dir}/config.json`, JSON.stringify({ repos: [{ repo: "o/a", project: { owner: "o", number: 1 } }] }));
    S.configText = null; await st.loadConfig();
    answers.push([(c, a) => c === "gh", { code: 1, stdout: "", stderr: "offline" }]);
    const done = st.forceGithubSync();
    assert.equal(S.syncing, true);
    await done;
    assert.equal(S.syncing, false);
    assert.match(S.projectErrors["o/1"], /offline/);
    assert.ok(calls.some((c) => c[0] === "sh" && /sync\.log/.test(c[1].at(-1))));
  } finally { globalThis.__checking = true; }
});

test("loadCached shows saved snapshots and project items without a network call", async () => {
  globalThis.__checking = false;
  try {
    const { mkdirSync: mk, writeFileSync: wf } = await import("node:fs");
    mk(join(dir, "cache/projects"), { recursive: true });
    wf(join(dir, "cache/projects/o__1.json"), JSON.stringify({ title: "Cached", fetchedAt: 1234, items: [], repoName: "o/a" }));
    files.set(`${dir}/config.json`, JSON.stringify({ repos: [{ repo: "o/a", project: { owner: "o", number: 1 } }] }));
    S.configText = null; S.projects = {}; S.last = {};
    const timers = [], tasks = [];
    const cx = { spawn(f) { const p = Promise.resolve().then(() => f(cx)); tasks.push(p); return p; }, notify() {}, timer: { every: (ms, f) => timers.push([ms, f]) } };
    S.loopBeat = 0;
    st.startLoops(cx);
    await Promise.all(tasks.splice(0, 1));
    assert.equal(S.projects["o/1"].title, "Cached");
    assert.equal(S.last.github, 1234);
  } finally { globalThis.__checking = true; S.loopBeat = 0; }
});

// A reload can stop the copy that ran the loops, or leave the module with none: any copy must be able to start them.
const loopRig = () => {
  const mk = () => {
    const c = { timers: [], cancelled: 0 };
    c.cx = { spawn: (f) => Promise.resolve().then(() => f(c.cx)), notify() {}, timer: { every: (ms, f) => { const t = { ms, f, cancel() { c.cancelled++; t.dead = true; } }; c.timers.push(t); return t; } } };
    return c;
  };
  return mk;
};
const live = (c) => c.timers.filter((t) => !t.dead);

test("a module with no loop gets one from a non-status copy once the stale window has passed, and a live loop is not duplicated", async () => {
  globalThis.__checking = false;
  const realNow = Date.now; let clock = realNow();
  Date.now = () => clock;
  try {
    files.set(`${dir}/config.json`, JSON.stringify({ repos: [] }));
    S.loopBeat = 0; S.loopOwner = null;
    const mk = loopRig(), a = mk(), b = mk();
    st.ensureLoops(a.cx);                      // first copy: nothing ticks yet, so it starts them
    assert.deepEqual(a.timers.map((t) => t.ms).slice(0, 4), [5000, 250, 1000, 700]);
    const nA = a.timers.length;
    st.ensureLoops(b.cx);                      // another copy while a loop ticks: only its watch timer
    assert.deepEqual(b.timers.map((t) => t.ms), [10000]);
    clock += 10000; a.timers[0].f(a.cx);       // the owner's tick beats
    clock += 25000; b.timers[0].f(b.cx);       // 25s after the beat: still live
    assert.equal(b.timers.length, 1);
    assert.equal(a.timers.length, nA);
  } finally { Date.now = realNow; globalThis.__checking = true; S.loopBeat = 0; S.loopOwner = null; }
});

test("an owner that stops ticking is replaced by another copy, and the old loop exits when it wakes late", async () => {
  globalThis.__checking = false;
  const realNow = Date.now; let clock = realNow();
  Date.now = () => clock;
  try {
    files.set(`${dir}/config.json`, JSON.stringify({ repos: [] }));
    S.loopBeat = 0; S.loopOwner = null;
    const mk = loopRig(), a = mk(), b = mk();
    st.ensureLoops(a.cx); st.ensureLoops(b.cx);
    const ownerA = S.loopOwner;
    clock += st.LOOP_STALE_MS + 1000;          // A's copy is gone: no tick for longer than the window
    b.timers[0].f(b.cx);                       // B's watch timer notices
    assert.notEqual(S.loopOwner, ownerA);
    assert.deepEqual(b.timers.slice(1).map((t) => t.ms), [5000, 250, 1000, 700]);
    const beat = S.loopBeat;
    clock += 1000; a.timers[0].f(a.cx);        // A wakes late: it must not tick, and cancels its timers
    assert.equal(S.loopBeat, beat);
    assert.equal(live(a).length, 1, "only its watch timer is left");
    assert.equal(live(b).length, 5);
    clock += 1000; b.timers[1].f(b.cx);        // the new owner beats
    assert.ok(S.loopBeat > beat);
  } finally { Date.now = realNow; globalThis.__checking = true; S.loopBeat = 0; S.loopOwner = null; }
});

test("under herdr-app check no loop and no watch timer starts", () => {
  globalThis.__checking = true; S.loopBeat = 0; S.loopOwner = null;
  const c = loopRig()();
  st.ensureLoops(c.cx); st.startLoops(c.cx);
  assert.equal(c.timers.length, 0);
  assert.equal(S.loopOwner, null);
});
