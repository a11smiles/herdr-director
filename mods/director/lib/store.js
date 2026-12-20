// Director's data: config, GitHub projects (gh), sessions from herdr spaces, agent requests,
// plan records, usage, machine stats and daily snapshots for the charts.
// One copy (the status bar) runs the refresh loops; every copy reads this module's state,
// and bump() re-renders them all through a tiny shared counter.
import { hcOk, replyArgs } from "./hcresult.js";
import { AGENT_INSTRUCTIONS } from "./instructions.js";
import { processInstructions } from "./process-update.js";
import { parseChoices } from "./choices.js";
import { runGuard, guardedRun } from "./runguard.js";
import { agentNameFrom, processAgentName } from "./agent-label.js";
import { createBilling } from "./ghbilling.js";
import { createRuns } from "./ghruns.js";
import { exec, hc, run, home, spaces, agents, terminals, machines, appHome, readTextFile, writeTextFile, shared, setShared, checking, notify } from "herdr";
import * as fs from "fs/promises";
import { buildWanted, refreshBuilt, modelCount } from "./models.js";
import { refreshIterations } from "./iterations.js";
import { automationOfSpace, automationOfTerminal, refreshAutomations, terminalInSpace } from "./automations.js";
import { refreshInference } from "./inference.js";
import { UNDER_WORK_SCRIPT, parseUnderWork, waitingRows } from "./waiting.js";
import { roiTick, roiFootprint } from "./roi.js";
import { complianceTick } from "./compliance-state.js";
import { createSync, mergedSince, dependencyEdges } from "./ghsync.js";
import { keep, nextVersion, onRelease, onUnstick, unstickAll, releaseOld, trimAll, isOom } from "./keep.js";
import { optionNamed, sameStatus } from "./status.js";
import { isAwaiting, compactComments, threadsQuery } from "./questions.js";

// This module version's number: a later save has a higher one, so an older version knows it was replaced.
const VERSION = nextVersion();
const initialState = () => ({
  config: null, configText: null, configError: null,
  projects: {}, projectErrors: {}, deps: {}, depErrors: {}, repoIssues: {}, mergedPRs: {},
  repoOf: {}, prs: {}, typeColors: {}, specs: {}, threads: {}, ctx: {}, usage: [], machineStats: {}, snapshots: {},
  last: {}, busy: {}, rev: 0,
});
// One state object for every version of this module (see keep.js): a save doesn't make a second copy of the project
// items, and the loops of the version being replaced and its replacement see the same owner.
export const S = keep("store.S", initialState);
for (const [k, v] of Object.entries(initialState())) if (!(k in S)) S[k] = v;

// In-flight flags kept in S outlive the module version and the task that set them: the engine stops an old build's tasks on a
// reload, and a task stopped mid-await never reaches its finally. So a flag names who set it (the loops' owner) and when, and
// is ignored once that owner is gone or it is older than BUSY_MAX_MS; startLoops also clears every one when it takes over.
export const BUSY_MAX_MS = 120000;
const busyNow = (name) => { const b = S.busy[name]; return Boolean(b && b.owner === S.loopOwner && Date.now() - b.at < BUSY_MAX_MS); };
const setBusy = (name) => { S.busy[name] = { at: Date.now(), owner: S.loopOwner }; };
const clearBusy = (name) => { delete S.busy[name]; };
export const isBusy = busyNow;

/** Keeps at most `max` entries of a keyed collection, dropping those whose `at` is oldest. Returns how many went. */
export function bound(obj, max, at = (v) => v?.at ?? v?.updatedAt ?? 0) {
  const keys = Object.keys(obj);
  if (keys.length <= max) return 0;
  const drop = keys.sort((a, b) => at(obj[a]) - at(obj[b])).slice(0, keys.length - max);
  for (const k of drop) delete obj[k];
  return drop.length;
}
export const BOUNDS = { threads: 200, prs: 60, specs: 100, history: 300 };

export function bump() {
  S.rev += 1;
  setShared("director.rev", S.rev);
}

const DEFAULTS = {
  repos: [],
  identities: [], // alternate Claude accounts: { key, name, configDir }
  projects: [], // derived from repos when the config loads
  fields: { status: "Status", iteration: "Iteration", estimate: "Estimate", start: "Start date", target: "Target date" },
  types: { question: "Question", bug: "Bug", feature: "Feature", requirement: "Requirement", task: "Task" },
  statuses: {
    work: ["Todo", "Planned", "In Progress", "Complete", "Ready", "Not Ready", "Needs Review", "Merged", "Done"],
    wip: ["In Progress", "Complete", "Needs Review", "Ready", "Not Ready"],
    done: ["Merged", "Done"],
    question: { asked: "Asked", answered: "Answered", resolved: "Resolved" },
  },
  branchIssuePattern: "(?:^|[/_-])(\\d+)(?:[-_]|$)",
  editor: ["micro"],
  answerKeys: {"copilot": {"once": "y", "session": "!", "deny": "n", "labels": {"once": "Allow once", "session": "Allow for this session", "deny": "Deny"}}, "claude": {"once": "1", "session": "2", "deny": "esc", "labels": {"once": "Yes", "session": "Yes, don't ask again", "deny": "No"}}, "codex": {"once": "y", "session": "a", "deny": "n", "labels": {"once": "Yes", "session": "Always", "deny": "No"}}},
  resume: { claude: ["claude", "--continue"], codex: ["codex", "resume", "--last"], copilot: ["copilot", "--continue"] },
  usage: [{"name": "Copilot", "provider": "github-copilot-billing", "_budget": "Optional. Director reads your Copilot budget from your GitHub orgs and enterprises. Set \"budget\": <dollars> here only to override it."}, {"name": "Claude", "provider": "command", "command": ["sh", "-c", "cat ~/.config/herdr-app/director/usage/claude.json 2>/dev/null"], "hint": "Waiting for Claude Code. Set director/bin/claude-statusline as its status line; numbers appear after the next reply (Pro and Max plans)."}, {"name": "Codex", "provider": "command", "command": ["sh", "-c", "~/.config/herdr-app/director/bin/codex-usage"], "hint": "No Codex session found yet. Numbers appear after your next Codex reply."}],
  refreshSeconds: { github: 120, machines: 15, usage: 300 },
  projectsFolder: {},
  machineAliases: {},
};

const merge = (a, b) => {
  if (!b || typeof b !== "object" || Array.isArray(b)) return b ?? a;
  const out = { ...a };
  for (const [k, v] of Object.entries(b)) out[k] = a && typeof a[k] === "object" && !Array.isArray(a[k]) ? merge(a[k], v) : v;
  return out;
};

export const cfg = () => S.config ?? DEFAULTS;
const dirHome = () => `${appHome()}/director`;

// The one GitHub snapshot every view reads (lib/ghsync.js): synced incrementally by refreshGithub below.
// Caches are read and written with fs, not readTextFile/writeTextFile: those are limited to 1 MiB, and a large
// repository's snapshot is several MB. Only the loop (one copy) writes them.
const readCache = async (path) => { try { return await fs.readFile(path, "utf8"); } catch { return null; } };
async function writeCache(path, text) {
  try { await fs.mkdir(path.slice(0, path.lastIndexOf("/")), { recursive: true }); } catch { /* exists */ }
  await fs.writeFile(path, text);
  return null;
}

export const GH = createSync({
  graphql: (q) => graphql(q),
  exec: (cmd, args, opts) => exec(cmd, args, opts),
  readTextFile: readCache,
  writeTextFile: (path, text) => writeCache(path, text),
  dir: () => `${dirHome()}/cache/github`,
}, keep("store.gh", () => ({ repos: {}, savedAt: {}, dirty: {} })));

// What GitHub bills the watched organizations (lib/ghbilling.js): read about every 6 hours by the same loop.
export const BILL = createBilling({
  gh: (args) => gh(args),
  readTextFile: readCache,
  writeTextFile: (path, text) => writeCache(path, text),
  dir: () => `${dirHome()}/cache/github/billing`,
}, keep("store.billing", () => ({ owners: {} })));
// Actions runner minutes per workflow run (lib/ghruns.js), for charging each PR and train its own CI. Only
// repositories an organization owns: a personal account's Actions are free.
export const RUNS = createRuns({
  gh: (args) => gh(args),
  readTextFile: readCache,
  writeTextFile: (path, text) => writeCache(path, text),
  dir: () => `${dirHome()}/cache/github/runs`,
}, keep("store.runs", () => ({ repos: {} })));
export const billedRepos = () => (cfg().repos ?? []).map((r) => String(r.repo ?? "")).filter((r) => r.includes("/") && BILL.owner(r.split("/")[0])?.kind === "org");

/** The owners (organizations or users) of the watched repositories. */
export const repoOwners = () => [...new Set((cfg().repos ?? []).map((r) => String(r.repo ?? "").split("/")[0]).filter(Boolean))];

// Older configs listed GitHub projects with a repo each ("projects"); Director now starts from
// repositories ("repos"), each with a local clone per machine and at most one project.
function normalize(obj) {
  if (!Array.isArray(obj.repos)) {
    obj.repos = (obj.projects ?? []).filter((p) => p?.repo && !String(p.repo).startsWith("OWNER/")).map((p) => ({
      repo: p.repo, project: p.project ?? null,
      machines: p.path ? { "": { clone: p.path, worktrees: `${p.path.replace(/\/$/, "")}/.worktrees` } } : {},
    }));
  }
  delete obj.projects;
  return obj;
}

const HARNESS_ALIASES = { "claude-code":"claude", "github-copilot":"copilot" };

export async function loadConfig() {
  let text = await readTextFile(`${dirHome()}/config.json`);
  if (text === null) {
    // First run after the rename from "hq": carry the old settings over.
    const old = await readTextFile(`${appHome()}/hq/config.json`).catch(() => null);
    if (old !== null && !checking()) {
      try {
        try { await fs.mkdir(dirHome(), { recursive: true }); } catch { /* exists */ }
        const moved = old.replaceAll("/herdr-app/hq/", "/herdr-app/director/").replaceAll("hq-plan", "director-plan");
        await writeTextFile(`${dirHome()}/config.json`, `${JSON.stringify(normalize(JSON.parse(moved)), null, 2)}\n`, null);
        text = await readTextFile(`${dirHome()}/config.json`);
      } catch { /* leave it missing */ }
    }
  }
  if (text === null) { S.config = null; S.configError = "missing"; return; }
  if (text === S.configText && !S.configError) return;
  try {
    const settings = normalize(JSON.parse(text.replaceAll("hq/bin/", "director/bin/")));
    for (const [alias, harness] of Object.entries(HARNESS_ALIASES)) {
      if (settings.resume?.[alias] && !Object.hasOwn(settings.resume, harness)) settings.resume[harness] = settings.resume[alias];
    }
    const c = merge(DEFAULTS, settings);
    // The GitHub projects to sync: one per repository that has one.
    c.projects = c.repos.filter((r) => r.repo && r.project?.owner && r.project?.number).map((r) => ({ repo: r.repo, project: r.project }));
    S.config = c;
    S.configText = text; S.configError = null;
  } catch (e) { S.configError = String(e?.message ?? e); }
}

// ---------- editing director/config.json from the UI ----------

/** Rewrites config.json with a change to its parsed contents, keeping everything else. */
export async function editConfig(change) {
  const path = `${dirHome()}/config.json`;
  const current = await readTextFile(path);
  let obj;
  try { obj = current ? JSON.parse(current) : {}; }
  catch (e) { throw new Error(`director/config.json isn't valid JSON (${e?.message ?? e}). Fix it in Director settings → Edit config.`); }
  normalize(obj);
  change(obj);
  if (current === null) { try { await fs.mkdir(dirHome(), { recursive: true }); } catch { /* exists */ } }
  const text = `${JSON.stringify(obj, null, 2)}\n`;
  await writeTextFile(path, text, current);
  await loadConfig();
  bump();
}

// ---------- repositories: clones per machine, one project each ----------

const mkey = (machine) => machine ?? "";
export const repoEntries = () => cfg().repos ?? [];

/** Where you keep your code on a machine: new clones default to <this>/<repo name>, and plain
 *  sessions start here. Set per machine in Director settings (projectsFolder in config.json). */
export const projectsFolder = (machine) => cfg().projectsFolder?.[mkey(machine)] || "~/code";
export async function setProjectsFolder(machine, path) {
  const value = String(path ?? "").trim().replace(/\/$/, "");
  await editConfig((c) => {
    const map = { ...(c.projectsFolder ?? {}) };
    if (value) map[mkey(machine)] = value; else delete map[mkey(machine)];
    c.projectsFolder = map;
  });
}
/** The editor files open in, as a command line ("micro", "nvim", "code --wait"). */
// ---------- agents' global instructions ----------

// The block Director keeps in each agent's own global instructions (between the markers), so
// "start a new session in herdr" means the app's sidebar. Same text as director/agent-instructions.md.
export { AGENT_INSTRUCTIONS };

// Claude Code: ~/.claude/CLAUDE.md, Codex: $CODEX_HOME/AGENTS.md, Copilot CLI: ~/.copilot/copilot-instructions.md.
// An agent whose folder doesn't exist on that machine is "none". The first change keeps a
// <file>.director-bak; edits replace only the marked block.
const AGENT_INSTR_SH = `exec python3 -IB - "$1" "$2" <<'PY'
import fcntl, os, stat, sys, tempfile
from pathlib import Path
block, action = sys.argv[1].encode(), sys.argv[2]
opening, closing = b"<!-- director:sessions -->", b"<!-- /director:sessions -->"
home = Path.home()
targets = {"claude": home/".claude/CLAUDE.md",
           "codex": Path(os.environ.get("CODEX_HOME") or home/".codex")/"AGENTS.md",
           "copilot": home/".copilot/copilot-instructions.md"}
newline = bytes([10])

def update(path):
    if not path.parent.is_dir():
        return "none"
    if path.is_symlink() or path.exists() and not path.is_file():
        raise ValueError("instruction path is not a regular file")
    exists = path.exists()
    original = path.read_bytes() if exists else b""
    lines = original.splitlines(keepends=True)
    first = [i for i, line in enumerate(lines) if line.rstrip(bytes([13,10])) == opening]
    last = [i for i, line in enumerate(lines) if line.rstrip(bytes([13,10])) == closing]
    if first or last:
        if len(first) != 1 or len(last) != 1 or first[0] >= last[0]:
            raise ValueError("managed instruction markers need repair")
        before, after = b"".join(lines[:first[0]]), b"".join(lines[last[0]+1:])
        current = b"".join(lines[first[0]:last[0]+1]).rstrip(bytes([13,10]))
    else:
        before, after, current = original, b"", None
    if action == "check":
        return "yes" if current == block else "outdated" if current is not None else "no"
    if action == "remove":
        value = before + after
    else:
        if current is None and before:
            before += newline if before.endswith(newline) else newline*2
        value = before + block + newline + after
    if value != original:
        mode = stat.S_IMODE(path.stat().st_mode) if exists else 0o600
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            staged = Path(tmp.name)
        try:
            if exists:
                backup = path.with_name(path.name+".director-bak")
                if not backup.exists():
                    with tempfile.NamedTemporaryFile(dir=path.parent) as first_copy:
                        first_copy.write(original)
                        first_copy.flush()
                        os.fsync(first_copy.fileno())
                        os.link(first_copy.name, backup)
            with staged.open("wb") as stream:
                os.fchmod(stream.fileno(), mode)
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    if (path.read_bytes() if path.exists() else b"") != value:
        raise ValueError("instruction write could not be confirmed")
    return "yes" if action == "install" else "no"

if action not in {"check", "install", "remove"}:
    sys.exit(2)
for name, path in targets.items():
    try:
        if action != "check" and path.parent.is_dir():
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                status = update(path)
            finally:
                os.close(fd)
        else:
            status = update(path)
    except (OSError, ValueError):
        status = "error"
    print(name + "|" + status)
PY`;

/** {claude, codex, copilot} → "yes" | "no" | "none" on that machine, after doing `action`. */
export async function agentInstructions(machine, action = "check") {
  return processInstructions(machine, action, updateHarnessInstructions);
}

async function updateHarnessInstructions(machine, action) {
  const r = await exec("sh", ["-c", AGENT_INSTR_SH, "director", AGENT_INSTRUCTIONS, action], { on: machine, timeout: 15000 });
  if (r.code !== 0) throw new Error((r.stderr || "couldn't reach that machine").trim().split("\n").pop());
  const out = {};
  for (const line of r.stdout.trim().split("\n")) { const [k, v] = line.split("|"); if (k && v) out[k] = v; }
  return out;
}

export async function setEditor(line) {
  const argv = String(line ?? "").trim().split(/\s+/).filter(Boolean);
  await editConfig((c) => { if (argv.length) c.editor = argv; else delete c.editor; });
}
/** Shows a path with the home folder as "~" (pickFolder answers absolute paths). */
export const tildify = (p) => { const h = home(); return p && h && (p === h || p.startsWith(`${h}/`)) ? `~${p.slice(h.length)}` : p; };
export const repoEntry = (repo) => repoEntries().find((r) => r.repo === repo) ?? null;
/** Where a repo lives on a machine: { clone, worktrees }, or null if it isn't set up there. */
export const repoPaths = (repo, machine) => repoEntry(repo)?.machines?.[mkey(machine)] ?? null;

/** Adds a repo, or updates it: paths on one machine and, when given, its project. */
export async function saveRepo({ repo, machine, clone, worktrees, project }) {
  await editConfig((c) => {
    let r = c.repos.find((x) => x.repo === repo);
    if (!r) { r = { repo, project: null, machines: {} }; c.repos.push(r); }
    r.machines ??= {};
    if (clone) r.machines[mkey(machine)] = { clone, worktrees: worktrees || `${clone.replace(/\/$/, "")}/.worktrees` };
    if (project !== undefined) r.project = project;
  });
  S.last.github = 0; // sync on the next tick
}

export async function forgetRepoMachine(repo, machine) {
  await editConfig((c) => { const r = c.repos.find((x) => x.repo === repo); if (r?.machines) delete r.machines[mkey(machine)]; });
}

export async function removeRepo(repo) {
  const r = repoEntry(repo);
  await editConfig((c) => { c.repos = c.repos.filter((x) => x.repo !== repo); });
  if (r?.project) { const k = projectKey(r); delete S.projects[k]; delete S.projectErrors[k]; }
  bump();
}

// ---------- Claude identities ----------
// An alternate Claude account is its own config folder (CLAUDE_CONFIG_DIR), signed in once with
// `CLAUDE_CONFIG_DIR=<folder> claude`. A repository can pick one; sessions Director starts for it
// run Claude with that folder, so the usage lands on that account.

export const identities = () => cfg().identities ?? [];
export const identityFor = (repo) => { const k = repoEntry(repo)?.identity; return k ? identities().find((i) => i.key === k) ?? null : null; };

export async function addIdentity(name, configDir) {
  name = String(name ?? "").trim(); configDir = String(configDir ?? "").trim().replace(/\/$/, "");
  if (!name || !configDir) throw new Error("Give the identity a name and its Claude config folder");
  const base = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "identity";
  await editConfig((c) => {
    c.identities ??= [];
    if (c.identities.some((i) => i.name.toLowerCase() === name.toLowerCase())) throw new Error(`There is already an identity named ${name}`);
    let key = base, n = 2;
    while (c.identities.some((i) => i.key === key)) key = `${base}-${n++}`;
    c.identities.push({ key, name, configDir });
  });
  S.last.usage = 0; // read its usage on the next tick
  return setupIdentity({ name, configDir });
}

const STATUSLINE = "~/.config/herdr-app/director/bin/claude-statusline";
const PLAN_HOOK = "~/.config/herdr-app/director/bin/director-plan claude-todos";

/** Sets an identity's Claude settings up for Director: the status line (its usage on the dashboard)
 *  and the TodoWrite hook (Claude's todo list as the session's plan). Merges into
 *  <folder>/settings.json; never replaces a status line already set to something else, and never
 *  duplicates the hook. Returns a sentence saying what happened. */
export async function setupIdentity(i) {
  const dir = await expandPath(null, i.configDir);
  const path = `${dir}/settings.json`;
  const text = await readTextFile(path).catch(() => null);
  let obj = {};
  if (text && text.trim()) {
    try { obj = JSON.parse(text); } catch { return `${path} isn't valid JSON, so Director left it alone. Add statusLine and the TodoWrite hook to it by hand.`; }
  }
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) return `${path} isn't a JSON object, so Director left it alone.`;
  const did = [], notes = [];

  const cur = obj.statusLine?.command;
  if (typeof cur === "string" && cur.includes("claude-statusline")) { /* already set */ }
  else if (obj.statusLine) notes.push(`it already has a different statusLine, left as is (point it at ${STATUSLINE} to get usage)`);
  else { obj.statusLine = { type: "command", command: STATUSLINE }; did.push("status line"); }

  const post = obj.hooks?.PostToolUse;
  if (post !== undefined && !Array.isArray(post)) notes.push("hooks.PostToolUse isn't a list, so the plan hook was not added");
  else if (!(post ?? []).some((h) => (h?.hooks ?? []).some((x) => String(x?.command ?? "").includes("director-plan")))) {
    obj.hooks = obj.hooks && typeof obj.hooks === "object" ? obj.hooks : {};
    obj.hooks.PostToolUse = [...(post ?? []), { matcher: "TodoWrite", hooks: [{ type: "command", command: PLAN_HOOK }] }];
    did.push("TodoWrite plan hook");
  }

  if (did.length) {
    try { await fs.mkdir(dir, { recursive: true }); } catch { /* exists */ }
    await writeTextFile(path, `${JSON.stringify(obj, null, 2)}\n`, text);
  }
  const head = did.length ? `Added the ${did.join(" and ")} in ${path}.` : "Already set up.";
  return notes.length ? `${head} Note: ${notes.join("; ")}.` : head;
}

export async function removeIdentity(key) {
  await editConfig((c) => {
    c.identities = (c.identities ?? []).filter((i) => i.key !== key);
    for (const r of c.repos) if (r.identity === key) delete r.identity;
  });
  S.usage = S.usage.filter((u) => u.identity !== key);
  bump();
}

/** Picks the identity a repository runs Claude as (null: the default account). */
export async function setRepoIdentity(repo, key) {
  await editConfig((c) => { const r = c.repos.find((x) => x.repo === repo); if (r) { if (key) r.identity = key; else delete r.identity; } });
}

/** An agent's command with the repository's Claude identity applied. Only Claude changes; the rest
 *  of the harnesses, and repositories without an identity, come back as given. */
export async function identityArgv(argv, agentKey, repo, machine) {
  const id = repo && /claude/i.test(`${agentKey ?? ""} ${argv?.[0] ?? ""}`) ? identityFor(repo) : null;
  if (!id) return argv;
  const dir = await expandPath(machine ?? null, id.configDir);
  return ["env", `CLAUDE_CONFIG_DIR=${dir}`, `DIRECTOR_IDENTITY=${id.key}`, ...argv];
}

const REPOS_QUERY = `query {
  viewer { repositories(first: 100, ownerAffiliations: [OWNER, COLLABORATOR, ORGANIZATION_MEMBER], orderBy: { field: PUSHED_AT, direction: DESC }) {
    nodes { nameWithOwner description isPrivate isArchived pushedAt } } }
}`;

/** Repositories you can see, most recently pushed first. */
export async function listGithubRepos() {
  const data = await graphql(REPOS_QUERY);
  return (data?.viewer?.repositories?.nodes ?? []).filter(Boolean).map((r) => ({
    repo: r.nameWithOwner, description: r.description ?? "", private: r.isPrivate, archived: r.isArchived, pushedAt: Date.parse(r.pushedAt) || 0,
  }));
}

/** One repository by owner/name, to check it exists and gh can see it. */
export async function findGithubRepo(nameWithOwner) {
  const [owner, name] = nameWithOwner.split("/");
  const data = await graphql(`query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { nameWithOwner description isPrivate isArchived pushedAt } }`, { owner, name });
  const r = data?.repository;
  if (!r) throw new Error(`gh can't see ${nameWithOwner}`);
  return { repo: r.nameWithOwner, description: r.description ?? "", private: r.isPrivate, archived: r.isArchived, pushedAt: Date.parse(r.pushedAt) || 0 };
}

/** The GitHub projects a repository is linked to. */
export async function repoProjects(nameWithOwner) {
  const [owner, name] = nameWithOwner.split("/");
  const data = await graphql(`query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) {
    projectsV2(first: 20, orderBy: { field: UPDATED_AT, direction: DESC }) { nodes { number title url closed updatedAt
      owner { ... on Organization { login } ... on User { login } } } } } }`, { owner, name });
  return (data?.repository?.projectsV2?.nodes ?? []).filter(Boolean).map((n) => ({
    owner: n.owner?.login ?? owner, number: n.number, title: n.title, url: n.url, closed: n.closed, updatedAt: Date.parse(n.updatedAt) || 0,
  }));
}

// Shell helpers run on the chosen machine: "~" means that machine's home.
const EXPAND = 'x() { case "$1" in "~") printf %s "$HOME";; "~/"*) printf %s "$HOME/${1#\\~/}";; *) printf %s "$1";; esac; }';

/** A path with "~" spelled out for that machine (herdr gets absolute folders). */
export async function expandPath(machine, path) {
  if (!path || !path.startsWith("~")) return path;
  const r = await exec("sh", ["-c", `${EXPAND}; x "$1"`, "expand", path], { on: machine ?? undefined, timeout: 15000 });
  return r.code === 0 && r.stdout.trim() ? r.stdout.trim() : path;
}

export async function installProjectConfig(machine, clone, repo) {
  const folder = await expandPath(machine, clone);
  const command = 'result=$("$HOME/.process/bin/process" init-project --project "$1" --repo "$2") || exit $?; "${HERDR_APP_HOME:-$HOME/.config/herdr-app}/director/bin/director-automation" onboard-process "$2" "$1" >&2 || exit $?; printf "%s\\n" "$result"';
  const result = await exec("sh", ["-c", command, "director-project", folder, repo], { on: machine ?? undefined, timeout: 60000 });
  if (result.code !== 0) throw new Error((result.stderr || "Project setup failed").trim());
  return JSON.parse(result.stdout);
}

/** What's at a folder on a machine: missing, empty, a clone (and of which remote), or something else. */
export async function inspectFolder(machine, path, repo) {
  const script = `${EXPAND}; p=$(x "$1"); if [ ! -e "$p" ]; then echo missing; exit 0; fi; if [ ! -d "$p" ]; then echo file; exit 0; fi
if git -C "$p" rev-parse --show-toplevel >/dev/null 2>&1; then echo "git $(git -C "$p" remote get-url origin 2>/dev/null)"; exit 0; fi
if [ -z "$(ls -A "$p" 2>/dev/null)" ]; then echo empty; else echo other; fi`;
  const r = await exec("sh", ["-c", script, "inspect", path], { on: machine ?? undefined, timeout: 15000 });
  const out = hcOk(r).trim();
  if (out.startsWith("git")) {
    const remote = out.slice(4).trim();
    const m = /github\.com[:/]([^/\s]+)\/([^/\s]+?)(?:\.git)?$/.exec(remote);
    const found = m ? `${m[1]}/${m[2]}` : null;
    return { state: "clone", remote, matches: Boolean(found && repo && found.toLowerCase() === repo.toLowerCase()) };
  }
  return { state: out || "missing" };
}

/** Clones a repo into a folder on a machine (gh, else git over https). */
export async function cloneRepo(machine, repo, path) {
  const script = `${EXPAND}; p=$(x "$1"); mkdir -p "$(dirname "$p")" || exit 1
if command -v gh >/dev/null 2>&1 && gh repo clone "$2" "$p" -- -q; then exit 0; fi
[ -d "$p/.git" ] || git clone -q "https://github.com/$2.git" "$p"`;
  const r = await exec("sh", ["-c", script, "clone", path, repo], { on: machine ?? undefined, timeout: 600000 });
  if (r.code !== 0) throw new Error((r.stderr || r.stdout || "clone failed").trim().split("\n").slice(-2).join(" "));
}

/** Keeps a worktree folder inside the clone out of git status (.git/info/exclude, never committed). */
export async function excludeWorktrees(machine, clone, worktrees) {
  const c = clone.replace(/\/$/, ""), w = worktrees.replace(/\/$/, "");
  if (!w.startsWith(`${c}/`)) return;
  const rel = `/${w.slice(c.length + 1)}/`;
  const script = `${EXPAND}; p=$(x "$1"); f="$(git -C "$p" rev-parse --git-common-dir 2>/dev/null)"; [ -n "$f" ] || exit 0
case "$f" in /*) ;; *) f="$p/$f";; esac; mkdir -p "$f/info"; grep -qxF "$2" "$f/info/exclude" 2>/dev/null || printf '%s\n' "$2" >> "$f/info/exclude"`;
  await exec("sh", ["-c", script, "exclude", clone, rel], { on: machine ?? undefined, timeout: 15000 });
}

const PROJECTS_QUERY = `query {
  viewer {
    login
    projectsV2(first: 30, orderBy: { field: UPDATED_AT, direction: DESC }) { nodes { number title url closed updatedAt repositories(first: 10) { nodes { nameWithOwner } } } }
    organizations(first: 50) { nodes { login
      projectsV2(first: 20, orderBy: { field: UPDATED_AT, direction: DESC }) { nodes { number title url closed updatedAt repositories(first: 10) { nodes { nameWithOwner } } } } } }
  }
}`;

/** Projects you can see: your own and your orgs', newest first. */
export async function listGithubProjects() {
  const data = await graphql(PROJECTS_QUERY);
  const v = data?.viewer ?? {};
  const out = [];
  const add = (owner, n) => out.push({ owner, number: n.number, title: n.title, url: n.url, closed: n.closed, updatedAt: Date.parse(n.updatedAt) || 0, repos: (n.repositories?.nodes ?? []).map((r) => r.nameWithOwner) });
  for (const n of v.projectsV2?.nodes ?? []) if (n) add(v.login, n);
  for (const o of v.organizations?.nodes ?? []) for (const n of o?.projectsV2?.nodes ?? []) if (n) add(o.login, n);
  return out.sort((a, b) => Number(a.closed) - Number(b.closed) || b.updatedAt - a.updatedAt);
}

/** One project by owner and number, for typing it in directly. */
export async function findGithubProject(owner, number) {
  const data = await graphql(`query($owner: String!, $number: Int!) { repositoryOwner(login: $owner) { ... on ProjectV2Owner {
    projectV2(number: $number) { number title url closed updatedAt repositories(first: 10) { nodes { nameWithOwner } } } } } }`, { owner, number: Number(number) });
  const n = data?.repositoryOwner?.projectV2;
  if (!n) throw new Error(`No project ${owner}/${number} that gh can see`);
  return { owner, number: n.number, title: n.title, url: n.url, closed: n.closed, updatedAt: Date.parse(n.updatedAt) || 0, repos: (n.repositories?.nodes ?? []).map((r) => r.nameWithOwner) };
}

export const configured = () => (cfg().projects ?? []).length > 0;

// ---------- GitHub through the gh CLI (the person's own auth) ----------

async function gh(args, opts = {}) {
  const r = await exec("gh", args, { timeout: 90000, ...opts });
  if (r.code !== 0) throw new Error((r.stderr || r.stdout || "gh failed").trim().split("\n").slice(-2).join(" "));
  return r.stdout;
}

export async function graphql(query, vars = {}) {
  if ("query" in vars) throw new Error("graphql(): a variable can't be named \"query\" (gh takes the document as -f query=…)");
  const args = ["api", "graphql", "-f", `query=${query}`];
  for (const [k, v] of Object.entries(vars)) {
    if (v === null || v === undefined) continue;
    args.push(typeof v === "number" ? "-F" : "-f", `${k}=${v}`);
  }
  const out = JSON.parse(await gh(args));
  if (out.errors?.length) throw new Error(out.errors.map((e) => e.message).join("; "));
  return out.data;
}

const PROJECT_QUERY = `query($owner: String!, $number: Int!, $cursor: String, $filter: String) {
  repositoryOwner(login: $owner) {
    ... on ProjectV2Owner {
      projectV2(number: $number) {
        id title url
        fields(first: 50) { nodes {
          ... on ProjectV2SingleSelectField { id name options { id name color description } }
          ... on ProjectV2IterationField { id name configuration {
            iterations { id title startDate duration }
            completedIterations { id title startDate duration } } }
          ... on ProjectV2Field { id name dataType }
        } }
        items(first: 100, after: $cursor, query: $filter) {
          pageInfo { hasNextPage endCursor }
          nodes { id
            fieldValues(first: 30) { nodes {
              __typename
              ... on ProjectV2ItemFieldSingleSelectValue { name optionId updatedAt field { ... on ProjectV2FieldCommon { name } } }
              ... on ProjectV2ItemFieldIterationValue { title startDate duration iterationId field { ... on ProjectV2FieldCommon { name } } }
              ... on ProjectV2ItemFieldNumberValue { number field { ... on ProjectV2FieldCommon { name } } }
              ... on ProjectV2ItemFieldDateValue { date field { ... on ProjectV2FieldCommon { name } } }
            } }
            content { __typename
              ... on Issue { number title url state createdAt closedAt updatedAt
                issueType { name } repository { nameWithOwner }
                parent { number title issueType { name } }
                labels(first: 10) { nodes { name color } } }
              ... on PullRequest { number title url state }
            }
          }
        }
      }
    }
  }
}`;


export const projectKey = (p) => `${p.project.owner}/${p.project.number}`;

/** The repositories that run the process: those with a GitHub project. The project panes list these, and ROI and
 *  Compliance report on these only, one at a time (a repository with no project is never read or counted). */
export const trackedProjects = () => (cfg().projects ?? []).filter((p) => p.repo && !p.repo.startsWith("OWNER/"));
/** The project picked in a view's project pane (shared key "director.<key>"), else the first one; null with none. */
export function pickedProject(key) {
  const ps = trackedProjects();
  const k = shared(`director.${key}`) ?? (ps[0] ? projectKey(ps[0]) : null);
  return ps.find((p) => projectKey(p) === k) ?? ps[0] ?? null;
}

// A full read every PROJECT_FULL_EVERY (and the first time); in between, only the items updated since the day
// before the last read (GitHub's project filter takes a date, not a time), merged into what we have. The full
// read also drops items removed from the project.
const PROJECT_FULL_EVERY = 6 * 3600000;

function projectItem(n, f) {
  const c = n.content;
  if (!c || c.__typename !== "Issue") return null;
  const it = { itemId: n.id, number: c.number, title: c.title, url: c.url, state: c.state,
    createdAt: Date.parse(c.createdAt), closedAt: c.closedAt ? Date.parse(c.closedAt) : null, updatedAt: Date.parse(c.updatedAt),
    repo: c.repository?.nameWithOwner, type: c.issueType?.name ?? null,
    parent: c.parent ? { number: c.parent.number, title: c.parent.title, type: c.parent.issueType?.name ?? null } : null,
    labels: (c.labels?.nodes ?? []).map((l) => ({ name: l.name, color: l.color })),
    status: null, statusAt: null, iteration: null, estimate: null, start: null, target: null };
  for (const v of n.fieldValues.nodes) {
    const name = v?.field?.name;
    if (!name) continue;
    if (name === f.status) { it.status = v.name; it.statusAt = Date.parse(v.updatedAt) || null; } // when the status was last set
    else if (name === f.iteration) it.iteration = { id: v.iterationId, title: v.title, startDate: v.startDate, duration: v.duration };
    else if (name === f.estimate) it.estimate = v.number ?? null;
    else if (name === f.start) it.start = v.date ?? null;
    else if (name === f.target) it.target = v.date ?? null;
  }
  return it;
}

async function fetchProject(p, prev) {
  const f = cfg().fields, now = Date.now();
  const incremental = Boolean(prev?.items && prev.fullAt && now - prev.fullAt < PROJECT_FULL_EVERY);
  // Named "filter", not "query": gh api graphql takes the document itself as -f query=…
  const filter = incremental ? `updated:>=${new Date(prev.fetchedAt - 86400000).toISOString().slice(0, 10)}` : null;
  let cursor = null, page = 0, proj = null;
  const items = [];
  do {
    const data = await graphql(PROJECT_QUERY, { owner: p.project.owner, number: Number(p.project.number), cursor, filter });
    const pv = data?.repositoryOwner?.projectV2;
    if (!pv) throw new Error(`Project ${projectKey(p)} not found or not visible to gh`);
    if (!proj) {
      const fields = {};
      for (const fl of pv.fields.nodes) if (fl?.name) fields[fl.name] = fl;
      proj = { id: pv.id, title: pv.title, url: pv.url, fields,
        status: fields[f.status] ?? null, iteration: fields[f.iteration] ?? null };
    }
    for (const n of pv.items.nodes) { const it = projectItem(n, f); if (it) items.push(it); }
    cursor = pv.items.pageInfo.hasNextPage ? pv.items.pageInfo.endCursor : null;
    page += 1;
  } while (cursor && page < 40);
  if (!incremental) { refreshIterations(items, proj.iteration); return { ...proj, repoName: p.repo, items, fetchedAt: now, fullAt: now }; }
  const byId = new Map(prev.items.map((it) => [it.itemId, it]));
  for (const it of items) byId.set(it.itemId, it);
  const all = [...byId.values()], renamed = refreshIterations(all, proj.iteration);
  return { ...proj, repoName: p.repo, items: all, fetchedAt: now, fullAt: prev.fullAt, ver: (prev.ver ?? 0) + (items.length || renamed ? 1 : 0) };
}

// 100 issues a page, oldest first (GitHub's default order). Dependencies are read per issue, so
// the newest issues past this cap would show up in the graph with no links at all, in the first
// column of their lane. 100 pages covers 10,000 open issues.


/** A merged PR from the Throughput fetch, for the graphs' drill-down. */
export function findPR(repo, num) {
  for (const l of Object.values(S.mergedPRs)) { const pr = l.find((x) => x.repo === repo && x.number === num); if (pr) return pr; }
  return null;
}


// ---------- cached data: views show what was last downloaded at once, then update as syncs land ----------

const projectCachePath = (key) => `${dirHome()}/cache/projects/${key.replace("/", "__")}.json`;

// A project is written when its items changed (every fetch that found something, a status edit), or every
// PROJECT_SAVE_IDLE otherwise, not on every two-minute sync: serialising 2,000 items is megabytes of strings each time.
const PROJECT_SAVE_IDLE = 30 * 60000;
const projectSaved = {};
async function saveProjectCache(key) {
  const p = S.projects[key];
  if (checking() || !p) return;
  const mark = `${p.ver ?? 0}:${p.fullAt}:${p.items?.length ?? 0}`, prev = projectSaved[key];
  if (prev && prev.mark === mark && Date.now() - prev.at < PROJECT_SAVE_IDLE) return;
  try { await writeCache(projectCachePath(key), JSON.stringify(p)); projectSaved[key] = { mark, at: Date.now() }; } catch { /* next fetch */ }
}

/** Throughput's merged PRs, the dependency edges and the issue-type colors, from the shared GitHub snapshot. */
function deriveRepoViews(repo, error) {
  const snap = GH.snapshot(repo);
  if (!snap) { if (error) S.depErrors[repo] = error; return; }
  if (snap.types && Object.keys(snap.types).length) S.typeColors[repo] = snap.types;
  S.deps[repo] = dependencyEdges(GH.issues(repo), repo); S.depErrors[repo] = error ?? null;
  S.mergedPRs[repo] = mergedSince(GH.prs(repo), repo, Date.now() - 91 * 86400000);
}

/** At startup: the saved GitHub snapshots and project items, no network, so every view has data at once. The
 *  first sync after that asks only for what changed since (however long Director was closed). */
async function loadCached() {
  if (checking()) return;
  const projects = cfg().projects ?? [];
  const repos = [...new Set([...projects.map((p) => p.repo), ...(cfg().repos ?? []).map((r) => r.repo)].filter(Boolean))];
  await GH.loadAll(repos);
  await BILL.loadAll(repoOwners());
  await RUNS.loadAll(billedRepos());
  for (const p of projects) {
    const key = projectKey(p);
    if (!S.projects[key]) {
      try { const text = await readCache(projectCachePath(key)); if (text) S.projects[key] = JSON.parse(text); }
      catch { /* no cache yet */ }
    }
    deriveRepoViews(p.repo);
  }
  // The status bar shows when the cached data was synced (not "not synced"); an old time also makes the
  // first sync due at once.
  const last = Math.max(0, ...repos.map((r) => GH.snapshot(r)?.syncedAt ?? 0), ...projects.map((p) => S.projects[projectKey(p)]?.fetchedAt ?? 0));
  if (last && !S.last.github) S.last.github = last;
  refreshBuilt(); bump();
}

const githubRun = runGuard(5 * 60 * 1000); // a sync takes seconds; one older than this never came back
// The guard's view of the shared state: busy and the finish time are S's, the error shows in the status bar.
const githubState = {
  get busy() { return busyNow("github"); }, set busy(v) { if (v) setBusy("github"); else clearBusy("github"); },
  get error() { return S.projectErrors.sync ?? null; }, set error(v) { S.projectErrors.sync = v; },
  get last() { return S.last.github; }, set last(v) { S.last.github = v; refreshBuilt(); },
};
/** Syncs GitHub. A run busy for over five minutes (or any run, with force) is abandoned, so a hung step can't
 *  block every later sync; a failure shows as an error in the status bar and in cache/github/sync.log. */
export async function refreshGithub(force = false) {
  if (!configured()) return;
  try { return await guardedRun(githubRun, githubState, { force, work: async () => { GH.G.busy = false; await githubWork(); } }); }
  catch (e) {
    exec("sh", ["-c", 'mkdir -p "$(dirname "$2")"; printf "%s\\n" "$1" >> "$2"', "log", JSON.stringify({ at: new Date().toISOString(), error: String(e?.message ?? e) }), `${dirHome()}/cache/github/sync.log`]).catch(() => {});
    throw e;
  }
}

async function githubWork() {
  {
    // One incremental sync per repository feeds Throughput, dependencies, issue types and ROI.
    const repos = [...new Set([...cfg().projects.map((p) => p.repo), ...(cfg().repos ?? []).map((r) => r.repo)].filter(Boolean))];
    const t0 = Date.now();
    let synced = (await GH.syncAll(repos)) ?? {};
    // Out of memory: everything that can be derived again goes (models, parsed caches), then the failed repositories
    // are tried once more, instead of leaving every page on the error until the app restarts.
    const lost = repos.filter((r) => synced[r]?.error != null && isOom(synced[r].error));
    if (lost.length) { trimAll(); INDEX = new WeakMap(); GH.G.busy = false; synced = { ...synced, ...((await GH.syncAll(lost)) ?? {}) }; }
    // One line per sync in cache/github/sync.log (the newest 200), so a failing sync is never silent. It carries an
    // approximate footprint (item counts per store), so an out-of-memory error can be traced to what was held.
    const mem = footprint();
    exec("sh", ["-c", 'mkdir -p "$(dirname "$2")"; printf "%s\\n" "$1" >> "$2"; tail -n 200 "$2" > "$2.tmp" && mv "$2.tmp" "$2"', "log",
      JSON.stringify({ at: new Date().toISOString(), ms: Date.now() - t0, repos, synced, mem, retried: lost.length ? lost : undefined }), `${dirHome()}/cache/github/sync.log`]).catch(() => {});
    for (const p of cfg().projects) {
      const key = projectKey(p);
      try { S.projects[key] = await fetchProject(p, S.projects[key]); S.projectErrors[key] = null; await snapshot(key); await saveProjectCache(key); }
      catch (e) { S.projectErrors[key] = String(e?.message ?? e); }
      await syncThreads(S.projects[key]).catch(() => {}); // the conversations are best effort: a failure keeps the last
      deriveRepoViews(p.repo, synced[p.repo]?.error);
      bump();
    }
    // Billing changes slowly: syncAll reads only what's due (the current month about every 6 hours).
    await BILL.syncAll(repoOwners());
    // Runner minutes: a bounded number of REST calls per sync, newest runs first.
    await RUNS.syncAll(billedRepos());
  }
}

/** Item counts per store, for the sync log: what this version of the mod holds (the sizes follow from the counts). */
export function footprint() {
  const n = (o) => Object.keys(o ?? {}).length;
  const gh = {};
  for (const r of Object.keys(GH.G.repos)) gh[r] = [n(GH.G.repos[r].prs), n(GH.G.repos[r].issues)];
  return { v: VERSION, gh, items: Object.fromEntries(Object.entries(S.projects).map(([k, p]) => [k, p.items?.length ?? 0])),
    threads: n(S.threads), prs: n(S.prs), specs: n(S.specs), history: S.history?.length ?? 0, snapshots: n(S.snapshots),
    runs: Object.fromEntries(Object.entries(RUNS.W.repos).map(([k, d]) => [k, n(d.runs)])), models: modelCount(), ...roiFootprint() };
}

/** The status bar's sync button: abandons a stuck refresh (and the billing/runs locks it left), then syncs now. */
export function forceGithubSync() {
  BILL.B.busy = false; RUNS.W.busy = false;
  S.syncing = true; bump();
  return refreshGithub(true).catch(() => {}).finally(() => { S.syncing = false; bump(); });
}

const TYPE_COLOR_DEFAULTS = { Task: "YELLOW", Bug: "RED", Feature: "BLUE", Requirement: "GREEN", Question: "PURPLE" };
/** An issue type's GitHub color name (GRAY, BLUE, GREEN, YELLOW, ORANGE, RED, PINK, PURPLE). */
export const typeColor = (repo, type) => (type ? S.typeColors[repo]?.[type] ?? cfg().typeColors?.[type] ?? TYPE_COLOR_DEFAULTS[type] ?? "GRAY" : "GRAY");

/** Open issues of a repository, for repos with no GitHub project attached (cached in S.repoIssues). */
export async function loadRepoIssues(repo) {
  const [owner, name] = repo.split("/");
  const items = [];
  let cursor = null, page = 0;
  do {
    const data = await graphql(`query($owner: String!, $name: String!, $cursor: String) { repository(owner: $owner, name: $name) {
      issues(states: OPEN, first: 100, after: $cursor, orderBy: { field: CREATED_AT, direction: DESC }) {
        pageInfo { hasNextPage endCursor }
        nodes { number title url state issueType { name } } } } }`, { owner, name, cursor });
    const iss = data.repository.issues;
    for (const n of iss.nodes) items.push({ number: n.number, title: n.title, url: n.url, state: n.state, repo, type: n.issueType?.name ?? null, status: null });
    cursor = iss.pageInfo.hasNextPage ? iss.pageInfo.endCursor : null;
    page += 1;
  } while (cursor && page < 5);
  S.repoIssues[repo] = items;
  bump();
  return items;
}

export const projectFor = (repo) => cfg().projects.find((p) => p.repo === repo) ?? null;
export const projectData = (p) => (p ? S.projects[projectKey(p)] ?? null : null);
// Views call these many times per render, so each project's items are indexed once per fetch
// (a fetch replaces the project object). Items are the originals, tagged with their project,
// so a status change made in place shows everywhere at once.
let INDEX = new WeakMap();
function indexOf(p) {
  let ix = INDEX.get(p);
  if (!ix) {
    const byKey = new Map();
    for (const it of p.items) {
      if (it.project !== p) Object.defineProperty(it, "project", { value: p, enumerable: false, configurable: true, writable: true });
      byKey.set(`${it.repo}#${it.number}`, it);
    }
    ix = { items: p.items, byKey };
    INDEX.set(p, ix);
  }
  return ix;
}
export const allItems = () => Object.values(S.projects).flatMap((p) => indexOf(p).items);
export function findIssue(repo, num) {
  for (const p of Object.values(S.projects)) { const it = indexOf(p).byKey.get(`${repo}#${num}`); if (it) return it; }
  return null;
}

export function statusOption(proj, name) {
  return optionNamed(proj?.status?.options, name);
}
export const statusColor = (proj, name) => statusOption(proj, name)?.color ?? "GRAY";

export async function setStatus(item, name) {
  const proj = item.project;
  const opt = statusOption(proj, name);
  if (!proj?.status || !opt) throw new Error(`No "${name}" option on the Status field`);
  const reply = await graphql(`mutation($p: ID!, $i: ID!, $f: ID!, $o: String!) {
    updateProjectV2ItemFieldValue(input: { projectId: $p, itemId: $i, fieldId: $f, value: { singleSelectOptionId: $o } }) { projectV2Item { id } } }`,
    { p: proj.id, i: item.itemId, f: proj.status.id, o: opt.id });
  if (!item.itemId || reply?.updateProjectV2ItemFieldValue?.projectV2Item?.id !== item.itemId) {
    throw new Error("GitHub did not confirm the selected project item");
  }
  const it = proj.items.find((x) => x.itemId === item.itemId);
  if (it) it.status = opt.name; // the project's own spelling
  proj.ver = (proj.ver ?? 0) + 1; // charts and the board rebuild
  bump();
}

export async function answerQuestion(item, text) {
  await gh(["issue", "comment", String(item.number), "-R", item.repo, "--body", text]);
  await setStatus(item, cfg().statuses.question.answered);
}

// ---------- question conversations: the last comments of each Question waiting on someone ----------
// Only Questions that are open and Asked or Answered are read; one aliased GraphQL request per THREAD_BATCH of
// them, and only those whose issue changed (its updatedAt moved) since the last read, so a quiet project costs no
// request. Kept in memory only (a few KB: id, author, time and text of at most 12 comments each); a restart reads
// them again with the first sync. refreshSeconds.github (120 s) paces it, as it does the project items.
const THREAD_BATCH = 10;
export const threadOf = (repo, number) => S.threads[`${repo}#${number}`] ?? null;

/** Reads the conversations of `only` (default: every open Asked or Answered Question of the project) that are
 *  missing or older than their issue. */
export async function syncThreads(proj, only = null) {
  const c = cfg(), q = c.statuses.question;
  const wanted = (proj?.items ?? []).filter((it) => it.type === c.types.question && it.state === "OPEN" && (isAwaiting(it, c) || sameStatus(it.status, q.answered)));
  const keys = new Set(wanted.map((it) => `${it.repo}#${it.number}`));
  for (const k of Object.keys(S.threads)) if (k.split("#")[0] === proj?.repoName && !keys.has(k)) delete S.threads[k];
  const due = (only ?? wanted).filter((it) => only || S.threads[`${it.repo}#${it.number}`]?.updatedAt !== it.updatedAt);
  let changed = false;
  for (let i = 0; i < due.length; i += THREAD_BATCH) {
    const batch = due.slice(i, i + THREAD_BATCH);
    const data = await graphql(threadsQuery(batch));
    batch.forEach((it, j) => {
      const issue = data?.[`t${j}`]?.issue;
      if (!issue) return;
      S.threads[`${it.repo}#${it.number}`] = { updatedAt: Date.parse(issue.updatedAt) || it.updatedAt, comments: compactComments(issue.comments?.nodes) };
      changed = true;
    });
  }
  bound(S.threads, BOUNDS.threads);
  if (changed) bump();
}

export async function commentIssue(repo, number, text) {
  await gh(["issue", "comment", String(number), "-R", repo, "--body", text]);
}

// ---------- sessions: one herdr space each ----------

export function issueNumber(branch) {
  if (!branch) return null;
  try { const m = new RegExp(cfg().branchIssuePattern).exec(branch); return m ? Number(m[1]) : null; }
  catch { return null; }
}

function parseRemote(url) {
  const m = /github\.com[:/]([^/\s]+)\/([^/\s]+?)(?:\.git)?\s*$/.exec(url || "");
  return m ? `${m[1]}/${m[2]}` : null;
}

/** The repo whose clone or worktrees hold this folder (from Repositories), with no git call:
 *  a new session groups under its repo at once. "~" is resolved for this computer only. */
export function repoForFolder(machine, folder) {
  if (!folder) return null;
  const localHome = machine ? null : home();
  const normalize = (path) => {
    if (!path) return null;
    const expanded = localHome && (path === "~" || path.startsWith("~/")) ? localHome + path.slice(1) : path;
    return expanded.replace(/\/+$/, "") || "/";
  };
  const current = normalize(folder);
  let selected = null;
  let longest = 0;
  for (const r of repoEntries()) {
    const m = r.machines?.[mkey(machine)];
    if (!m) continue;
    for (const base of [normalize(m.clone), normalize(m.worktrees)]) {
      if (base && base.length > longest && (current === base || current.startsWith(base === "/" ? "/" : base + "/"))) {
        selected = r.repo;
        longest = base.length;
      }
    }
  }
  return selected;
}

export async function resolveRepos() {
  if (busyNow("repos")) return;
  setBusy("repos");
  try { await resolveReposNow(); } finally { clearBusy("repos"); }
}
async function resolveReposNow() {
  for (const sp of spaces()) {
    const known = S.repoOf[sp.id];
    if (known && (known.repo || Date.now() - known.at < 300000)) continue;
    try {
      const r = await exec("git", ["remote", "get-url", "origin"], { cwd: sp.folder || undefined, on: sp.machine, timeout: 10000 });
      S.repoOf[sp.id] = { repo: r.code === 0 ? parseRemote(r.stdout) : null, at: Date.now() };
    } catch { S.repoOf[sp.id] = { repo: null, at: Date.now() }; }
  }
}

const kidStatus = (k) => (k.status === "error" ? "blocked" : k.status === "done" ? "idle" : k.status || "idle");
/** A machine's name for people: herdr's name for it, or this computer's own host name. */
/** The name a machine actually has: herdr's name for it, or this computer's host name. */
export const machineRealName = (name) => name ?? S.machineStats[""]?.host ?? "This computer";
/** The name to show: your alias for it (machineAliases in config.json), else its real name. */
export const machineName = (name) => cfg().machineAliases?.[name ?? ""] || machineRealName(name);

/** Sets or clears (empty alias) the name Director shows for a machine. "" is this computer. */
export async function setMachineAlias(name, alias) {
  const key = name ?? "", value = String(alias ?? "").trim();
  await editConfig((c) => {
    const map = { ...(c.machineAliases ?? {}) };
    if (value) map[key] = value; else delete map[key];
    c.machineAliases = map;
  });
}
export const agentName = (a) => a.pane_name || a.program?.name || a.app || a.address;

export function sessionList() {
  const ag = agents(), ts = terminals(), placed = new Set(ag.map((a) => a.address));
  return spaces().map((sp) => {
    const repo = S.repoOf[sp.id]?.repo ?? repoForFolder(sp.machine, sp.folder);
    const issue = issueNumber(sp.branch);
    const item = repo && issue ? findIssue(repo, issue) : null;
    const own = ag.filter((a) => a.space === sp.id);
    const addrs = new Set(own.map((a) => a.address));
    // A child with its own issue space stays there. Herdr may report its terminal before its agent.
    const kids = ts.filter((t) => {
      if (t.state !== "live" || !t.parent || placed.has(t.address)) return false;
      if (!t.labels?.["herdr.space"]) return addrs.has(t.parent);
      return terminalInSpace(t, sp.id, sp.machine) && (addrs.has(t.parent) || Boolean(t.labels["process.action"] && t.labels["herdr.tab"]));
    })
      .map((t) => ({ address: t.address, name: processAgentName(t) || t.name || t.program?.name || t.address, program: t.program,
        status: kidStatus(t), parent: t.parent, tab: t.labels?.["herdr.tab"] }));
    return {
      id: sp.id, space: sp, repo, group: repo ? repo.split("/")[1] : machineName(sp.machine),
      issue, item, title: item?.title ?? sp.name, status: sp.status ?? "idle", machine: sp.machine,
      branch: sp.branch, folder: sp.folder, automation: automationOfSpace(sp.id, sp.machine),
      agents: own.map((a) => ({ address: a.address, name: agentNameFrom(a, ts.find((t) => t.address === a.address)), program: a.program, status: a.status, primary: true, focused: a.focused })),
      kids,
    };
  });
}

/** A space with no agent and no issue: just a shell (herdr opens one by default). Hidden from
 *  the sessions list and counts unless you ask to see terminals. */
export const isPlainTerminal = (s) => s.agents.length === 0 && s.kids.length === 0 && !s.issue;
export const workSessions = () => sessionList().filter((s) => !isPlainTerminal(s));
/** Every agent in the sessions: their own agents plus the live child terminals running as agents. The status bar, the
 *  dashboard tile and the session cards all count this way, so they agree. */
export const participantCount = (sessions = workSessions()) => sessions.reduce((n, s) => n + s.agents.length + s.kids.length, 0);

/** How a session reads in lists: "#123 Fix login" for an issue, else its name (repo or folder). */
export const sessionLabel = (s) => (s.issue ? `#${s.issue} ${s.title}` : s.title || s.space?.name || "Session");
/** The line under a session's name in lists: "claude, codex · mac-mini · 3 agents". */
export function sessionMeta(s) {
  const participants = [...s.agents, ...s.kids];
  const harnesses = new Set(participants.map((agent) => agent.program?.name).filter(Boolean));
  const n = participants.length;
  return `${[...harnesses].join(", ") || "no agent"} · ${machineName(s.machine)} · ${n} agent${n === 1 ? "" : "s"}`;
}

export const activeSession = () => sessionList().find((s) => s.space.active) ?? null;

// ---------- what blocked agents are asking (OSC 7501 kind + msg) ----------

/** Every live blocked terminal is an Alert: those in a session (`session` set) and those in none, such as a
 *  director-ask opened from a service or a detached shell (`session` null, `repo` derived from its folder). */
export function requests() {
  const all = terminals(), ts = new Map(all.map((t) => [t.address, t]));
  const out = [], placed = new Set();
  for (const s of sessionList()) {
    for (const a of [...s.agents, ...s.kids]) {
      placed.add(a.address);
      if (a.status !== "blocked") continue;
      const rep = ts.get(a.address)?.report ?? null;
      out.push({ id: a.address, address: a.address, session: s, repo: s.repo ?? null, machine: s.machine ?? null, agent: a.name, program: a.program,
        kind: rep?.kind ?? null, title: rep?.title ?? "", msg: rep?.msg ?? "", app: rep?.app ?? a.program?.key ?? "" });
    }
  }
  for (const t of all) {
    if (placed.has(t.address) || t.state !== "live" || kidStatus(t) !== "blocked") continue;
    placed.add(t.address);
    const rep = t.report ?? null, machine = t.machine ?? null;
    out.push({ id: t.address, address: t.address, session: null, machine,
      repo: t.labels?.["process.repo"] ?? repoForFolder(machine, t.cwd), agent: processAgentName(t) || t.name || t.program?.name || t.address, program: t.program,
      kind: rep?.kind ?? null, title: rep?.title ?? "", msg: rep?.msg ?? "", app: rep?.app ?? t.program?.key ?? "" });
  }
  return out;
}

/** Where an Alert comes from: its session, else its project, else "No session". */
export const requestWhere = (r) => (r.session ? sessionLabel(r.session) : r.repo ? r.repo.split("/")[1] : "No session");

export function answerKeysFor(program) {
  const keys = cfg().answerKeys ?? {};
  const k = (program?.key ?? "").toLowerCase();
  const hit = Object.keys(keys).find((name) => k.includes(name));
  return hit ? keys[hit] : null;
}

// hc() never throws: hcOk turns a refused command into an error, so the views keep the person's text and say why.
export const sendKeys = async (address, keys) => hcOk(await hc(["keys", address, ...keys]));
export const sendText = async (address, text) => hcOk(await hc(["send", address, text]));
/** A reply the person typed into an alert: forced into the waiting prompt (sendText refuses a blocked terminal). */
export const sendReply = async (address, text) => hcOk(await hc(replyArgs(address, text)));
export const readScreen = async (address, lines = 14) => {
  const r = await hc(["read", address, "--lines", String(lines)]);
  return r.code === 0 ? r.stdout : "";
};


/** What to offer for a waiting agent: only the choices actually on its screen. Never guessed from
 *  configured keys: a key sent to a prompt that isn't the one expected could approve the wrong thing. */
export function answerOptions(r) {
  const parsed = parseChoices(S.reqScreen?.[r.address]);
  if (!parsed) return [];
  const out = parsed.options.map((o, i) => ({ id: `c${i}`, label: o.label, keys: o.keys, kind: o.tone === "yes" ? "primary" : o.tone === "no" ? "danger" : null }));
  if (parsed.cancel && !out.some((o) => o.kind === "danger")) out.push({ id: "cancel", label: "Cancel", keys: [parsed.cancel], kind: "danger" });
  return out;
}

/** Keeps a copy of each blocked agent's screen, so its prompt can be shown as buttons that work. */
export async function refreshRequestScreens() {
  S.reqScreen ??= {};
  const rs = requests();
  let changed = false;
  for (const r of rs) {
    const text = await readScreen(r.address, 40).catch(() => "");
    if (text !== S.reqScreen[r.address]) { S.reqScreen[r.address] = text; changed = true; }
  }
  for (const a of Object.keys(S.reqScreen)) if (!rs.some((r) => r.address === a)) { delete S.reqScreen[a]; changed = true; }
  if (changed) bump();
}


// ---------- history: agents Director saw finish ----------
// herdr-core forgets a terminal once its pane closes, and an agent that quits back to its shell is
// still a live terminal, so Director keeps its own record: every agent it sees, written to
// director/history.json once it stops being an agent (quit, exited, closed), with its last screen.

const histPath = () => `${dirHome()}/history.json`;
export async function loadHistory() {
  if (S.history) return S.history;
  let text = null;
  try { text = await readTextFile(histPath()); } catch { /* none yet */ }
  S.histText = text ?? null;
  try { S.history = text ? JSON.parse(text).items ?? [] : []; } catch { S.history = []; }
  return S.history;
}

async function trackHistory() {
  await loadHistory();
  const ts = new Map(terminals().map((t) => [t.address, t]));
  const down = new Set(machines().filter((m) => m.layout === "unavailable").map((m) => m.name ?? ""));
  const sessions = sessionList(), live = new Set();
  S.watch ??= {};
  for (const a of agents()) {
    // Automation runs keep their own record (Automations), not History.
    if (automationOfTerminal(ts.get(a.address))) continue;
    live.add(a.address);
    const t = ts.get(a.address) ?? {}, sess = sessions.find((x) => x.space.id === a.space);
    const w = (S.watch[a.address] ??= { address: a.address, started: t.started_ms ?? Date.now() });
    const c = ctxOf(a.address);
    Object.assign(w, {
      name: agentNameFrom(a, t), program: a.program?.name ?? a.app ?? null, key: a.program?.key ?? a.app ?? null, app: a.app ?? null,
      argv: t.argv ?? w.argv ?? null, cwd: t.cwd ?? sess?.folder ?? w.cwd ?? null, machine: sess?.machine ?? null,
      space: a.space, title: sess ? sessionLabel(sess) : a.space_name, repo: sess?.repo ?? null, issue: sess?.issue ?? null,
      branch: sess?.branch ?? null, msg: t.report?.msg ?? w.msg ?? null, seen: Date.now(), missed: 0,
      session: c?.session ?? w.session ?? null, harness: c?.source ?? w.harness ?? null,
    });
  }
  const ended = [];
  for (const w of Object.values(S.watch)) {
    if (live.has(w.address) || down.has(w.machine ?? "")) continue;
    if (++w.missed < 2) continue; // gone two passes in a row, not a blip
    delete S.watch[w.address];
    const t = ts.get(w.address);
    let screen = null;
    try { screen = (await readScreen(w.address, 60)) || null; } catch { /* already gone */ }
    const { missed, seen, ...rec } = w;
    ended.push({ ...rec, id: `${w.address}-${w.started}`, ended: t?.finished_ms ?? seen ?? Date.now(), exit: t?.exit_code ?? null, screen });
  }
  if (!ended.length) return;
  S.history = [...ended, ...S.history.filter((h) => !ended.some((e) => e.id === h.id))].slice(0, BOUNDS.history);
  const text = JSON.stringify({ items: S.history });
  try { await writeTextFile(histPath(), text, S.histText); S.histText = text; }
  catch { S.histText = (await readTextFile(histPath()).catch(() => null)) ?? null; }
  bump();
}

/** Past agents, newest first: Director's own record plus anything herdr-core still lists as ended. */
export function historyList() {
  const own = S.history ?? [];
  const core = terminals().filter((x) => x.state && x.state !== "live" && (x.program?.agent || x.report) && !automationOfTerminal(x))
    .filter((x) => !own.some((h) => h.address === x.address
      && (h.started == null || x.finished_ms == null || h.started <= x.finished_ms)
      && (x.started_ms == null || h.ended == null || x.started_ms <= h.ended)
      && Math.abs((h.ended ?? 0) - (x.finished_ms ?? 0)) < 120000))
    .map((x) => ({ id: `${x.address}-${x.started_ms ?? 0}`, address: x.address, name: x.name || x.program?.name || x.argv?.[0] || x.address,
      program: x.program?.name ?? null, key: x.program?.key ?? null, app: x.report?.app ?? null, argv: x.argv ?? null, cwd: x.cwd ?? null,
      machine: x.machine ?? null, space: x.labels?.["herdr.space"] ?? null, started: x.started_ms ?? null, ended: x.finished_ms ?? Date.now(),
      exit: x.exit_code ?? null, msg: x.report?.msg ?? null, core: true }));
  return [...own, ...core].sort((a, b) => (b.ended ?? 0) - (a.ended ?? 0));
}

/** How to pick a past agent back up: its own session when we know it, else the config's resume line. */
export function resumeArgv(h) {
  const sources = [h.harness, h.app, h.key, ...(h.argv ?? [])].filter(Boolean);
  const command = sources.map(value => String(value).split("/").pop().toLowerCase())
    .map(name => HARNESS_ALIASES[name] ?? name)
    .find(name => ["claude", "codex", "copilot"].includes(name));
  if (h.session && command) return [command, command === "codex" ? "resume" : "--resume", h.session];
  const r = cfg().resume ?? {};
  if (command) return r[command] ?? DEFAULTS.resume[command];
  const k = sources.join(" ").toLowerCase();
  const hit = Object.keys(r).find((name) => k.includes(name));
  return hit ? r[hit] : null;
}

// ---------- plan steps: OSC 7501 child records "plan/N" ----------

export function planOf(address) {
  const t = terminals().find((x) => x.address === address);
  const rec = t?.records ?? {};
  return Object.entries(rec).filter(([id]) => id.startsWith("plan/"))
    .sort(([a], [b]) => (Number(a.slice(5)) || 0) - (Number(b.slice(5)) || 0) || a.localeCompare(b))
    .map(([id, r]) => ({ id, title: r.title || r.msg || id.slice(5), state: r.state }));
}

// ---------- context: files written by per-harness helpers ----------

// Keys are herdr terminal IDs; an agent on another machine has that ID after its machine prefix.
export const ctxOf = (address) => S.ctx[address] ?? S.ctx[String(address).split(/[:/]/).pop()] ?? null;

// Codex and Copilot CLI don't have a status-line hook: agent-context finds their running sessions
// and reads each one's session log on that machine.
const ctxAgent = (a) => !/claude/i.test(`${a.app ?? ""} ${a.program?.key ?? ""} ${a.program?.name ?? ""}`);
async function harnessContext() {
  const own = agents().filter(ctxAgent);
  if (!own.length) return {};
  const out = {};
  for (const m of machines()) {
    if (m.layout === "unavailable") continue;
    try {
      const r = await exec("sh", ["-c", '"$HOME/.config/herdr-app/director/bin/agent-context"'], { on: m.name, timeout: 15000 });
      if (r.code === 0) Object.assign(out, JSON.parse(r.stdout.trim() || "{}"));
    } catch { /* helper missing on that machine */ }
  }
  return out;
}

// Hosted workers' Claude sessions run without a status line, so the process writes their readings itself: one
// <terminal>.json each, same shape, in this folder of the user's private temp directory (the same directory the
// process resolves in .process/runtime/context_meter.py). A folder that is a link or belongs to someone else is ignored.
// A mod's `fs` reads only inside the roots Herdr grants it, and the temp directory is outside them all, so a
// shell lists the folder instead: one `<name>.json<TAB><its one line of JSON>` per file.
// Each listing also stamps CONTEXT_PANEL_ACK in that folder. The process keeps its own copies in Herdr's context folder
// until that stamp is fresh: only a panel that is really running this code, not a file that names it, ends them.
// The script's one argument replaces the temp directory; only the tests pass it.
export const CONTEXT_TEMP_DIR = "herdr-context";
export const CONTEXT_PANEL_ACK = ".panel-reads";
export const CONTEXT_TEMP_FILES = `d="\${1:-}"; [ -n "$d" ] || d=$( (getconf DARWIN_USER_TEMP_DIR || /usr/bin/getconf DARWIN_USER_TEMP_DIR) 2>/dev/null); d="\${d:-\${TMPDIR:-/tmp}}"; d="\${d%/}/${CONTEXT_TEMP_DIR}"; [ -d "$d" ] && [ ! -L "$d" ] && [ -O "$d" ] || exit 0; for f in "$d"/*.json; do [ -f "$f" ] && [ ! -L "$f" ] || continue; printf '%s\\t' "\${f##*/}"; head -c 4096 "$f" | tr -d '\\n'; echo; done; a="$d/${CONTEXT_PANEL_ACK}"; [ -L "$a" ] || : > "$a"`;

// One fresh numeric reading into `next`; where the terminal already has one, the newer `at` wins.
function keepReading(next, name, text) {
  try {
    const v = JSON.parse(text ?? "null");
    const term = name.slice(0, -5).replaceAll("__", "/");
    if (v && typeof v.pct === "number" && Date.now() - (v.at ?? 0) < 6 * 3600000 && (!next[term] || (v.at ?? 0) > (next[term].at ?? 0))) next[term] = v;
  } catch { /* a helper mid-write */ }
}

/** Tasks the process has under work that have no terminal now, from the broker's `under-work` reading. A failed
 *  reading keeps the last good one: a Task must not disappear from the panel because one read failed. */
export async function refreshUnderWork() {
  const r = await exec("sh", ["-c", UNDER_WORK_SCRIPT], { timeout: 20000 });
  if (r.code === 0) S.underWork = parseUnderWork(r.stdout);
}
export const waitingTasks = () => waitingRows(S.underWork, sessionList(), (repo, n) => findIssue(repo, n)?.title);

export async function refreshContext() {
  const dir = `${dirHome()}/context`;
  const next = {};
  let names = [];
  try { names = await fs.readdir(dir); } catch { names = []; }
  for (const name of names.filter((n) => n.endsWith(".json"))) {
    try { keepReading(next, name, await readTextFile(`${dir}/${name}`)); } catch { /* a helper mid-write */ }
  }
  try {
    const r = await exec("sh", ["-c", CONTEXT_TEMP_FILES], { timeout: 5000 });
    for (const line of r.code === 0 ? r.stdout.split("\n") : []) {
      const tab = line.indexOf("\t");
      if (tab > 5 && line.slice(0, tab).endsWith(".json")) keepReading(next, line.slice(0, tab), line.slice(tab + 1));
    }
  } catch { /* no temp readings this time */ }
  try {
    for (const [term, v] of Object.entries(await harnessContext())) if (!next[term] || (v.at ?? 0) > (next[term].at ?? 0)) next[term] = v;
  } catch { /* keep what the files say */ }
  S.ctx = next;
}

// ---------- usage (plans, budgets) ----------

// 11137.69 → "11,137" (no toLocaleString: it's slow in the mod runtime)
const fmtNum = (n) => String(Math.round(Number(n) || 0)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");

let ghLogin = null;
const login = async () => (ghLogin ??= (await gh(["api", "user", "--jq", ".login"])).trim());
const isCopilot = (x) => /copilot/i.test(`${x.product ?? ""} ${x.sku ?? ""} ${x.model ?? ""}`) || /copilot/i.test((x.budget_product_skus ?? [x.budget_product_sku]).join(" "));

/** This month's Copilot spend on your own account: AI credit usage, else the general usage report. */
async function copilotSpend() {
  const me = await login();
  const d = new Date(), q = `year=${d.getFullYear()}&month=${d.getMonth() + 1}`;
  for (const path of [`/users/${me}/settings/billing/ai_credit/usage?${q}`, `/users/${me}/settings/billing/usage?${q}`]) {
    try {
      const out = JSON.parse(await gh(["api", path]));
      let spend = 0;
      for (const u of out.usageItems ?? []) if (path.includes("ai_credit") || isCopilot(u)) spend += Number(u.netAmount) || 0;
      return spend;
    } catch { /* try the next report */ }
  }
  throw new Error("GitHub didn't return your Copilot usage");
}

// Your own Copilot allowance, the way the Copilot clients read it (VS Code, Copilot CLI): it
// covers seats from an org or enterprise, which the billing APIs only show to admins.
// The endpoint isn't part of GitHub's documented REST API, so Director reads it defensively and
// falls back to billing when it isn't there.
async function copilotQuota() {
  const r = JSON.parse(await gh(["api", "/copilot_internal/user"]));
  const snaps = r?.quota_snapshots ?? {};
  const keys = Object.keys(snaps);
  const key = keys.find((k) => /credit/i.test(k)) ?? (snaps.premium_interactions ? "premium_interactions" : keys.find((k) => !snaps[k]?.unlimited));
  const q = key ? snaps[key] : null;
  if (!q) return null;
  const resetAt = toMs(r.quota_reset_date_utc ?? r.quota_reset_date ?? null);
  // Copilot moved from premium requests to AI credits, but the quota kept its old key: it's
  // credits when the key says so or GitHub marks the account (or quota) as token-based billing.
  const credits = /credit/i.test(key) || Boolean(q.token_based_billing ?? r.token_based_billing) || typeof q.credits_used === "number";
  const label = credits ? "AI credits" : key === "premium_interactions" ? "premium requests" : key.replaceAll("_", " ");
  if (q.unlimited) return { label, pct: 0, unlimited: true, resetAt, detail: "unlimited on your plan" };
  const pctLeft = typeof q.percent_remaining === "number" ? q.percent_remaining : q.entitlement ? (q.remaining / q.entitlement) * 100 : null;
  if (pctLeft === null) return null;
  const used = typeof q.credits_used === "number" ? q.credits_used : q.entitlement - (q.remaining ?? 0);
  const detail = q.entitlement ? `${fmtNum(Math.max(0, Math.round(used)))} of ${fmtNum(q.entitlement)}${credits ? " credits" : ""} used${q.overage_count ? ` · ${fmtNum(q.overage_count)} over` : ""}` : null;
  return { label, pct: Math.max(0, 100 - pctLeft), unlimited: false, resetAt, detail };
}

// Budgets: GitHub's budgets API exists for organizations and enterprises, not personal accounts.
// Director looks for a Copilot budget that applies to you (a user-scoped one first, then the org's or
// enterprise's), in every org and enterprise you belong to. Reading them needs admin or billing
// manager rights there, so a plain member may see none. Looked up hourly.
let budgetCache = { at: 0, value: null };
async function copilotBudget() {
  if (Date.now() - budgetCache.at < 3600000) return budgetCache.value;
  const me = await login();
  const places = [];
  try { for (const o of JSON.parse(await gh(["api", "user/orgs", "--paginate"]))) places.push({ kind: "org", name: o.login, path: `/organizations/${o.login}/settings/billing/budgets` }); } catch { /* none */ }
  try {
    const data = await graphql(`query { viewer { enterprises(first: 20, membershipType: ALL) { nodes { slug } } } }`);
    for (const e of data?.viewer?.enterprises?.nodes ?? []) places.push({ kind: "enterprise", name: e.slug, path: `/enterprises/${e.slug}/settings/billing/budgets` });
  } catch { /* field or scope not available */ }
  let best = null, denied = 0;
  const rank = (b) => (b.budget_scope === "user" ? 0 : b.budget_scope === "multi_user_customer" ? 1 : b.budget_scope === "cost_center" ? 2 : b.budget_scope === "organization" ? 3 : 4);
  for (const pl of places) {
    let list;
    try { list = JSON.parse(await gh(["api", `${pl.path}?per_page=100`])); } catch { denied += 1; continue; }
    for (const b of Array.isArray(list?.budgets) ? list.budgets : Array.isArray(list) ? list : []) {
      if (!isCopilot(b) && b.budget_type !== "BundlePricing") continue;
      if (b.budget_scope === "user" && ![b.budget_entity_name, b.user].includes(me)) continue;
      if (!["user", "organization", "enterprise", "multi_user_customer", "cost_center"].includes(b.budget_scope)) continue;
      const cand = { amount: Number(b.budget_amount) || 0, scope: b.budget_scope, where: `${pl.kind} ${pl.name}`, hard: Boolean(b.prevent_further_usage) };
      if (cand.amount > 0 && (!best || rank(b) < best.rank)) best = { ...cand, rank: rank(b) };
    }
  }
  budgetCache = { at: Date.now(), value: { budget: best, checked: places.length, denied } };
  return budgetCache.value;
}

// Why the Claude meter is empty, from what claude-statusline saw on its last run.
async function claudeDiagnosis(u = {}) {
  let hb = null;
  try { hb = JSON.parse((await readTextFile(`${dirHome()}/usage/claude-statusline${u.identity ? `-${u.identity}` : ""}.json`)) ?? "null"); } catch { /* none */ }
  if (!hb && u.identity) return `Claude hasn't run Director's status line for this identity yet. Press "Set up Claude" for it in Director settings (or add statusLine to ${u.configDir}/settings.json, pointing at ~/.config/herdr-app/director/bin/claude-statusline), then start a session for one of its repositories and send a message.`;
  if (!hb) return "Claude Code hasn't run Director's status line yet. Point statusLine in ~/.claude/settings.json at ~/.config/herdr-app/director/bin/claude-statusline, start a new Claude session and send a message.";
  const d = new Date(hb.at), when = `${d.toDateString().slice(4, 10)} at ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  if (hb.error) return `The status line failed on its last run (${when}): ${hb.error}`;
  if (!hb.rate_limits) return `Claude Code last ran the status line ${when}${hb.version ? ` (v${hb.version})` : ""} but sent no plan usage. It only sends it for claude.ai Pro and Max sign-ins, after the first reply in a session; not for API keys or enterprise gateways.`;
  return null;
}

const toMs = (x) => (x === null || x === undefined || x === "" ? null : typeof x === "number" ? (x < 1e12 ? x * 1000 : x) : Date.parse(x) || null);

// Command meters (Claude, Codex) read local files, so they refresh every 30 s; GitHub billing
// calls the API, so it refreshes on refreshSeconds.usage (5 min). Pass billing=false to keep
// the last billing rows.
export async function refreshUsage(billing = true) {
  const next = [];
  // Each alternate Claude identity gets a meter of its own, read from the file its status line writes.
  const mine = identities().map((i) => ({ name: `Claude · ${i.name}`, provider: "command", identity: i.key, configDir: i.configDir,
    command: ["sh", "-c", `cat "$HOME/.config/herdr-app/director/usage/claude-${i.key}.json" 2>/dev/null`] }));
  for (const u of [...(cfg().usage ?? []), ...mine]) {
    try {
      if (u.provider === "github-copilot-billing" && !billing) {
        next.push(...S.usage.filter((x) => x.name === u.name));
        continue;
      }
      if (u.provider === "github-copilot-billing") {
        const quota = await copilotQuota().catch(() => null);
        if (quota && !(Number(u.budget) > 0)) {
          next.push({ name: u.name, quota: true, window: quota.label, pct: quota.pct, resetAt: quota.resetAt, detail: quota.detail, unlimited: quota.unlimited });
          continue;
        }
        const spend = await copilotSpend().catch(() => 0);
        const found = await copilotBudget().catch(() => null);
        // A "budget" in config.json still wins, for anyone who wants to pin it.
        const b = Number(u.budget) > 0 ? { amount: Number(u.budget), where: "director/config.json" } : found?.budget ?? null;
        next.push({ name: u.name, metered: true, spend, budget: b?.amount ?? null, budgetFrom: b ? `${b.scope === "user" ? "your budget in " : "budget for "}${b.where}${b.hard ? " · stops at limit" : ""}` : null,
          budgetNote: b ? null : found?.checked ? `No Copilot budget visible to you in your ${found.checked} org${found.checked === 1 ? "" : "s"} and enterprises${found.denied ? " (budgets need admin or billing-manager access)" : ""}` : "GitHub has no budgets API for personal accounts",
          pct: b?.amount ? (spend / b.amount) * 100 : 0 });
      } else if (u.provider === "command" && Array.isArray(u.command)) {
        const r = await exec(u.command[0], u.command.slice(1), { timeout: 20000 });
        const v = JSON.parse(r.stdout.trim() || "null");
        // {windows: [{name, used_pct, resets_at}]} from the director/bin helpers, or one {used_pct, reset, window}.
        const wins = (Array.isArray(v?.windows) ? v.windows : v && typeof v.used_pct === "number" ? [{ name: v.window ?? null, used_pct: v.used_pct, resets_at: v.reset ?? null }] : [])
          .filter((w) => typeof w.used_pct === "number");
        if (!wins.length) next.push({ name: u.name, identity: u.identity, missing: true, hint: (/claude/i.test(u.name) ? await claudeDiagnosis(u) : null) ?? u.hint ?? null });
        // Credits beyond the plan (Codex reports them alongside its windows).
        const cr = v?.credits;
        const bal = Number(cr?.balance);
        const credits = cr?.unlimited ? "unlimited credits" : cr?.has ? (Number.isFinite(bal) ? `${fmtNum(Math.floor(bal))} credits left` : "using credits") : null;
        for (const w of wins) {
          // The figures are from the agent's last reply on this computer. Once a window has reset
          // since, they say nothing about now: the agent may have been used elsewhere (web, IDE,
          // another machine). Show that it's unknown rather than guessing 0%.
          const resetAt = toMs(w.resets_at), reset = resetAt !== null && resetAt <= Date.now();
          next.push({ name: u.name, identity: u.identity, window: w.name ?? null, pct: w.used_pct, resetAt: reset ? null : resetAt, stale: reset, at: v.at ?? null, detail: credits, reached: v.reached ?? null });
        }
      }
    } catch (e) { next.push({ name: u.name, identity: u.identity, error: String(e?.message ?? e) }); }
  }
  S.usage = next;
}

// ---------- machines ----------

const STATS = `if [ -r /proc/meminfo ]; then
n=$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1); l=$(cut -d' ' -f1 /proc/loadavg)
t=$(awk '/MemTotal/{print $2}' /proc/meminfo); a=$(awk '/MemAvailable/{print $2}' /proc/meminfo)
d=$(df -Pk "$HOME" | awk 'NR==2{print $5}')
# CPU busy %: the share of non-idle time across all cores over half a second.
s1=$(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8+$9, $5+$6}' /proc/stat); sleep 0.5
s2=$(awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8+$9, $5+$6}' /proc/stat)
c=$(echo "$s1 $s2" | awk '{dt=$3-$1; di=$4-$2; if (dt>0) printf "%.1f", 100*(dt-di)/dt; else print 0}')
echo "linux $n $l $((t*1024)) $(((t-a)*1024)) $d $c"
hostname 2>/dev/null || cat /etc/hostname
# GPU (NVIDIA only on Linux): "gpu|<util %>|<cores>|<name>|<count>"
if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi --query-gpu=name,utilization.gpu --format=csv,noheader,nounits 2>/dev/null | awk -F', ' '{n++; u+=$2; nm=$1} END{if(n) printf "gpu|%d||%s|%d\n", u/n, nm, n}'
fi
else
n=$(sysctl -n hw.ncpu); l=$(sysctl -n vm.loadavg | awk '{print $2}'); t=$(sysctl -n hw.memsize)
p=$(sysctl -n hw.pagesize 2>/dev/null || echo 16384)
u=$(vm_stat | awk -v ps="$p" '/Pages active/{a=$3}/Pages wired/{w=$4}/occupied by compressor/{c=$5} END{gsub(/[.]/,"",a);gsub(/[.]/,"",w);gsub(/[.]/,"",c);print (a+w+c)*ps}')
d=$(df -Pk "$HOME" | awk 'NR==2{print $5}')
# CPU busy %: every process's recent CPU share, summed and spread over the cores. (The load
# average isn't this: macOS counts waiting threads too, so it often runs at 2-3x the core count.)
c=$(ps -A -o %cpu= | awk -v n="$n" '{s+=$1} END{if (n>0) printf "%.1f", s/n; else print 0}')
echo "darwin $n $l $t $u $d $c"
scutil --get ComputerName 2>/dev/null || hostname -s
# GPU: how hard it's working, from its power-state residency weighted by clock (Director's
# gpu-usage helper reads IOReport like macmon, no sudo). Falls back to macmon if it's installed,
# then to the IOAccelerator's "Device Utilization %", which only says whether cores are engaged.
# Cores and model come from system_profiler, which is slow, so only when asked ($1 = "full").
g=; ga=; gm=
h="$HOME/.config/herdr-app/director/bin/gpu-usage"
if [ -x "$h" ] && command -v python3 >/dev/null 2>&1; then
  j=$("$h" 400 2>/dev/null)
  g=$(printf '%s' "$j" | sed -n 's/.*"usage": *\\([0-9.]*\\).*/\\1/p'); ga=$(printf '%s' "$j" | sed -n 's/.*"active": *\\([0-9.]*\\).*/\\1/p'); gm=$(printf '%s' "$j" | sed -n 's/.*"mhz": *\\([0-9]*\\).*/\\1/p')
fi
if [ -z "$g" ] && command -v macmon >/dev/null 2>&1; then
  j=$(macmon pipe -s 1 -i 400 2>/dev/null | head -1)
  g=$(printf '%s' "$j" | sed -n 's/.*"gpu_usage": *\\[ *\\([0-9.]*\\) *, *\\([0-9.eE-]*\\).*/\\2/p' | awk '{if($1!="") printf "%.1f", $1*100}')
  gm=$(printf '%s' "$j" | sed -n 's/.*"gpu_usage": *\\[ *\\([0-9.]*\\).*/\\1/p' | awk '{if($1!="") printf "%d", $1}')
fi
[ -z "$g" ] && g=$(ioreg -r -d 1 -w 0 -c IOAccelerator 2>/dev/null | grep -o '"Device Utilization %"=[0-9]*' | head -1 | cut -d= -f2)
if [ "$1" = full ]; then
  sp=$(system_profiler SPDisplaysDataType 2>/dev/null)
  c=$(printf '%s\n' "$sp" | awk -F': ' '/Total Number of Cores/{print $2; exit}')
  nm=$(printf '%s\n' "$sp" | awk -F': ' '/Chipset Model/{print $2; exit}')
fi
[ -n "$g$c" ] && echo "gpu|$g|$c|$nm|1|$ga|$gm"
fi`;

export async function refreshMachines() {
  for (const m of machines()) {
    if (m.layout === "unavailable") { S.machineStats[m.name ?? ""] = { offline: true }; continue; }
    try {
      const key = m.name ?? "", prev = S.machineStats[key] ?? {};
      // GPU cores and model only change with the hardware: read them once per machine.
      const full = !prev.gpuInfo;
      const r = await exec("sh", ["-c", STATS, "stats", full ? "full" : "quick"], { on: m.name, timeout: full ? 30000 : 10000 });
      const lines = r.stdout.trim().split("\n");
      const [line, host] = lines;
      const gl = lines.find((l) => l.startsWith("gpu|"));
      let gpu = null, gpuActive = null, gpuMhz = null, gpuInfo = prev.gpuInfo ?? null;
      if (gl) {
        const [, util, cores, name, count, active, mhz] = gl.split("|");
        if (full || !gpuInfo) gpuInfo = { cores: Number(cores) || null, name: name || null, count: Number(count) || 1 };
        gpu = util === "" ? null : Number(util);
        gpuActive = active ? Number(active) : null; gpuMhz = mhz ? Number(mhz) : null;
      } else if (full) gpuInfo = { cores: null, name: null, count: 0, none: true };
      const [os, n, load, total, used, disk, busy] = (line ?? "").trim().split(/\s+/);
      if (r.code !== 0 || !["linux", "darwin"].includes(os) || !Number(total)) throw new Error((r.stderr || "couldn't read this machine's stats").trim().split("\n").pop());
      const cpus = Number(n) || 1;
      S.machineStats[m.name ?? ""] = { os, cpus, load: Number(load), cpu: Math.min(100, Math.max(0, Number(busy) || 0)),
        host: (host ?? "").trim() || null, memTotal: Number(total), memUsed: Number(used), mem: (Number(used) / Number(total)) * 100, disk: Number(String(disk).replace("%", "")) || null,
        gpu, gpuActive, gpuMhz, gpuInfo, at: Date.now() };
    } catch (e) { S.machineStats[m.name ?? ""] = { error: String(e?.message ?? e) }; }
  }
}

// ---------- per-session GitHub details, on demand ----------

export async function loadPr(session, force) {
  const key = `${session.repo}@${session.branch}`;
  const cached = S.prs[key];
  if (!session.repo || !session.branch || (!force && cached && Date.now() - cached.at < 60000)) return;
  S.prs[key] = { ...(cached ?? {}), loading: true, at: Date.now() };
  try {
    const out = await gh(["pr", "view", session.branch, "-R", session.repo, "--json",
      "number,title,state,isDraft,url,mergeable,reviewDecision,statusCheckRollup,headRefName"]);
    const pr = JSON.parse(out);
    let comments = [], commentsError = null;
    try { comments = JSON.parse(await gh(["api", `repos/${session.repo}/pulls/${pr.number}/comments`])); }
    catch (error) { commentsError = String(error?.message ?? error); }
    S.prs[key] = { pr, comments, commentsError, at: Date.now() };
    bound(S.prs, BOUNDS.prs);
  } catch (e) {
    const msg = String(e?.message ?? e);
    S.prs[key] = { pr: null, none: /no pull requests found/i.test(msg), error: /no pull requests found/i.test(msg) ? null : msg, at: Date.now() };
  }
  bump();
}
export const prOf = (s) => S.prs[`${s.repo}@${s.branch}`] ?? null;

export async function loadSpec(repo, number) {
  const key = `${repo}#${number}`;
  if (!repo || !number || S.specs[key]?.at > Date.now() - 120000) return;
  S.specs[key] = { loading: true, at: Date.now() };
  try { S.specs[key] = { ...JSON.parse(await gh(["issue", "view", String(number), "-R", repo, "--json", "title,body,labels,url,state"])), at: Date.now() }; }
  catch (e) { S.specs[key] = { error: String(e?.message ?? e), at: Date.now() }; }
  bound(S.specs, BOUNDS.specs);
  bump();
}
export const specOf = (repo, number) => S.specs[`${repo}#${number}`] ?? null;

// ---------- daily snapshots: chart history builds up from install day ----------

const today = () => new Date().toISOString().slice(0, 10);

async function loadSnapshots(key) {
  if (S.snapshots[key]) return S.snapshots[key];
  const path = `${dirHome()}/snapshots/${key.replace("/", "_")}.json`;
  const text = await readTextFile(path);
  S.snapshots[key] = { path, text, data: text ? JSON.parse(text) : { days: [], firstSeen: {} } };
  return S.snapshots[key];
}

async function snapshot(key) {
  if (checking()) return;
  const proj = S.projects[key];
  if (!proj) return;
  try {
    const snap = await loadSnapshots(key);
    const d = snap.data, day = today(), now = Date.now();
    const counts = {}, points = {};
    for (const it of proj.items) {
      if (!it.status) continue;
      counts[it.status] = (counts[it.status] ?? 0) + 1;
      points[it.status] = (points[it.status] ?? 0) + (it.estimate ?? 0);
      const seen = (d.firstSeen[it.itemId] ??= {});
      if (!seen[it.status]) seen[it.status] = now;
    }
    d.days = d.days.filter((x) => x.date !== day).concat([{ date: day, counts, points }]).slice(-120);
    try { await fs.mkdir(`${dirHome()}/snapshots`, { recursive: true }); } catch { /* exists */ }
    const text = JSON.stringify(d);
    await writeTextFile(snap.path, text, snap.text ?? null);
    snap.text = text;
  } catch { delete S.snapshots[key]; }
}
export const snapshotsOf = (key) => S.snapshots[key]?.data ?? null;
export async function ensureSnapshots(key) { try { await loadSnapshots(key); } catch { /* none yet */ } }

// ---------- the loops (run by one copy, taken over by another when it stops) ----------
// A reload can end the copy that runs the loops (its timers stop) while the module, and every other copy, lives on;
// or leave copies on a module whose loops never started. So the loops are not tied to one view: the running timers
// write a heartbeat into module state, and every copy, of any view, checks it at init and on its own slow timer.
// When no tick has run here for LOOP_STALE_MS that copy starts the loops with its own cx and becomes the owner. A loop
// whose token is no longer S.loopOwner cancels its timers on its next tick, so two never run at once in a module.

export const LOOP_STALE_MS = 30000;
const LOOP_WATCH_MS = 10000;

/** True while a later save of this module runs the loops: this version's timers have nothing to do. A newer version that has
 *  not beaten for LOOP_STALE_MS (its copy was closed, its timers were stopped) does not count: liveness wins over version
 *  order, so an older version takes the loops (a rollback, or a newer build that never got going). */
const beating = () => Boolean(S.loopBeat) && Date.now() - S.loopBeat < LOOP_STALE_MS;
const replaced = () => (S.loopVer ?? 0) > VERSION && beating();

export function ensureLoops(cx) {
  if (checking()) return;
  startLoops(cx);
  // Never cancelled: the version that owns the loops may stop beating at any time, and then a copy of any version restarts them.
  cx.timer.every(LOOP_WATCH_MS, (cx) => { startLoops(cx); });
}

export function startLoops(cx) {
  if (checking()) return;
  if (replaced()) return; // a newer save of the mod runs the loops
  if (S.loopVer === VERSION && beating()) return;
  // Taking over from another version (or from a stale owner): stop its timers now rather than at its next tick, and
  // let go of what the versions before this one derived (their models and parsed caches; the shared data stays).
  for (const t of S.loopTasks ?? []) { try { t.cancel?.(); } catch { /* already stopped */ } }
  if ((S.loopVer ?? 0) < VERSION) releaseOld(); // a version's own loops restarting (a stale beat), or an older version taking over from a dead newer one, must not drop what is in use
  unstickAll(); // whatever the owner before this one (or its stopped tasks) left flagged as running is not running
  const token = {};
  S.loopOwner = token;
  S.loopVer = VERSION;
  S.loopBeat = Date.now();
  const tasks = [];
  S.loopTasks = tasks;
  // Every loop timer goes through here: a replaced owner stops, the owner proves it is alive.
  const every = (ms, f) => {
    tasks.push(cx.timer.every(ms, (cx) => {
      if (S.loopOwner !== token) { for (const t of tasks) t.cancel?.(); return; }
      S.loopBeat = Date.now();
      f(cx);
    }));
  };
  const due = (name, seconds) => Date.now() - (S.last[name] ?? 0) >= seconds * 1000;
  cx.spawn(async () => { await loadConfig(); await loadCached(); });
  const tick = (cx) => cx.spawn(async () => {
    await loadConfig();
    const r = cfg().refreshSeconds;
    const jobs = [];
    if (due("repos", 30)) { S.last.repos = Date.now(); jobs.push(resolveRepos()); }
    if (due("ctx", 5)) { S.last.ctx = Date.now(); jobs.push(refreshContext().then(() => trackHistory()).catch(() => {})); }
    if (due("underWork", 15)) { S.last.underWork = Date.now(); jobs.push(refreshUnderWork().catch(() => {})); }
    if (due("automations", 5)) { S.last.automations = Date.now(); jobs.push(refreshAutomations().catch(() => {})); }
    if (due("machines", r.machines)) { S.last.machines = Date.now(); jobs.push(refreshMachines()); }
    if (due("usage", r.usage)) { S.last.usage = Date.now(); S.last.usageLocal = Date.now(); jobs.push(refreshUsage(true)); }
    else if (due("usageLocal", 30)) { S.last.usageLocal = Date.now(); jobs.push(refreshUsage(false)); }
    if (due("github", r.github)) jobs.push(refreshGithub());
    if (cfg().inference?.servers?.length) jobs.push(refreshInference().catch(() => {}));
    await Promise.allSettled(jobs);
    bump();
  });
  tick(cx);
  every(5000, tick);
  // Heavy view models (charts, dependencies, roadmap, board) are built here, outside render.
  every(250, () => { buildWanted(); });
  // The ROI view's data and model (lib/roi.js), once that view has been opened.
  every(1000, (cx) => { roiTick(cx); complianceTick(cx); });
  // The request card above the agent's terminal takes room only while that session's agent waits on you.
  every(700, (cx) => {
    // A new space gets its repo looked up within a second, not on the next 30-second pass.
    if (!busyNow("repos") && spaces().some((sp) => !S.repoOf[sp.id])) cx.spawn(async () => { await resolveRepos(); bump(); });
    if (!busyNow("reqScreens")) { setBusy("reqScreens"); cx.spawn(async () => { try { await refreshRequestScreens(); } finally { clearBusy("reqScreens"); } }); }
    const s = activeSession();
    const show = Boolean(s && requests().some((r) => r.session?.id === s.id));
    if (show !== S.reqShown) { S.reqShown = show; run(show ? "layout.show" : "layout.hide", { id: "agent-request" }); }
  });
}

export async function refreshNow() {
  S.last = {};
  await refreshGithub(true);
  bump();
}

export function toastError(title, e) {
  notify({ title, body: String(e?.message ?? e), level: "error" });
}

// The loops restarted: the flags of a run whose task was stopped (the guard's current run, busy, loading) are cleared, and the
// jobs the tick throttles by "last started" (set before the job runs) are due again, so nothing waits out a dead run's turn.
onUnstick("store", VERSION, () => {
  githubRun.reset(); GH.G.busy = false; GH.G.loading = {}; BILL.B.busy = false; RUNS.W.busy = false;
  S.busy = {}; S.syncing = false;
  for (const k of ["repos", "ctx", "automations", "machines", "usage", "usageLocal"]) delete S.last[k];
});

// What this version derived from the shared data, for the version after it (or an out-of-memory retry) to drop.
onRelease("store", VERSION, () => { INDEX = new WeakMap(); budgetCache = { at: 0, value: null }; });
