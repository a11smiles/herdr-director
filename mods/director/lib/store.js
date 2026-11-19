// Director's data: config, GitHub projects (gh), sessions from herdr spaces, agent requests,
// plan records, usage, machine stats and daily snapshots for the charts.
// One copy (the status bar) runs the refresh loops; every copy reads this module's state,
// and bump() re-renders them all through a tiny shared counter.
import { exec, hc, spaces, agents, terminals, machines, appHome, readTextFile, writeTextFile, setShared, checking, notify } from "herdr";
import * as fs from "fs/promises";
import { buildWanted, refreshBuilt } from "./models.js";

export const S = {
  config: null, configText: null, configError: null,
  projects: {}, projectErrors: {}, deps: {}, depErrors: {},
  repoOf: {}, prs: {}, typeColors: {}, specs: {}, ctx: {}, usage: [], machineStats: {}, snapshots: {},
  last: {}, busy: {}, rev: 0,
};

export function bump() {
  S.rev += 1;
  setShared("director.rev", S.rev);
}

const DEFAULTS = {
  repos: [],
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
  if (text === S.configText) return;
  try {
    const c = merge(DEFAULTS, normalize(JSON.parse(text)));
    // The GitHub projects to sync: one per repository that has one.
    c.projects = c.repos.filter((r) => r.repo && r.project?.owner && r.project?.number).map((r) => ({ repo: r.repo, project: r.project }));
    S.config = c;
    S.configText = text; S.configError = null;
  } catch (e) { S.configError = String(e?.message ?? e); }
}

// ---------- editing director/config.json from the UI ----------

/** Rewrites config.json with a change to its parsed contents, keeping everything else. */
async function editConfig(change) {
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

/** What's at a folder on a machine: missing, empty, a clone (and of which remote), or something else. */
export async function inspectFolder(machine, path, repo) {
  const script = `${EXPAND}; p=$(x "$1"); if [ ! -e "$p" ]; then echo missing; exit 0; fi; if [ ! -d "$p" ]; then echo file; exit 0; fi
if git -C "$p" rev-parse --show-toplevel >/dev/null 2>&1; then echo "git $(git -C "$p" remote get-url origin 2>/dev/null)"; exit 0; fi
if [ -z "$(ls -A "$p" 2>/dev/null)" ]; then echo empty; else echo other; fi`;
  const r = await exec("sh", ["-c", script, "inspect", path], { on: machine ?? undefined, timeout: 15000 });
  const out = r.stdout.trim();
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

async function graphql(query, vars = {}) {
  const args = ["api", "graphql", "-f", `query=${query}`];
  for (const [k, v] of Object.entries(vars)) {
    if (v === null || v === undefined) continue;
    args.push(typeof v === "number" ? "-F" : "-f", `${k}=${v}`);
  }
  const out = JSON.parse(await gh(args));
  if (out.errors?.length) throw new Error(out.errors.map((e) => e.message).join("; "));
  return out.data;
}

const PROJECT_QUERY = `query($owner: String!, $number: Int!, $cursor: String) {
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
        items(first: 100, after: $cursor) {
          pageInfo { hasNextPage endCursor }
          nodes { id
            fieldValues(first: 30) { nodes {
              __typename
              ... on ProjectV2ItemFieldSingleSelectValue { name optionId field { ... on ProjectV2FieldCommon { name } } }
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

const DEPS_QUERY = `query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    issues(states: OPEN, first: 100, after: $cursor) {
      pageInfo { hasNextPage endCursor }
      nodes { number blockedBy(first: 20) { nodes { number state repository { nameWithOwner } } } }
    }
  }
}`;

export const projectKey = (p) => `${p.project.owner}/${p.project.number}`;

async function fetchProject(p) {
  const f = cfg().fields;
  let cursor = null, page = 0, proj = null;
  const items = [];
  do {
    const data = await graphql(PROJECT_QUERY, { owner: p.project.owner, number: Number(p.project.number), cursor });
    const pv = data?.repositoryOwner?.projectV2;
    if (!pv) throw new Error(`Project ${projectKey(p)} not found or not visible to gh`);
    if (!proj) {
      const fields = {};
      for (const fl of pv.fields.nodes) if (fl?.name) fields[fl.name] = fl;
      proj = { id: pv.id, title: pv.title, url: pv.url, fields,
        status: fields[f.status] ?? null, iteration: fields[f.iteration] ?? null };
    }
    for (const n of pv.items.nodes) {
      const c = n.content;
      if (!c || c.__typename !== "Issue") continue;
      const it = { itemId: n.id, number: c.number, title: c.title, url: c.url, state: c.state,
        createdAt: Date.parse(c.createdAt), closedAt: c.closedAt ? Date.parse(c.closedAt) : null, updatedAt: Date.parse(c.updatedAt),
        repo: c.repository?.nameWithOwner, type: c.issueType?.name ?? null,
        parent: c.parent ? { number: c.parent.number, title: c.parent.title, type: c.parent.issueType?.name ?? null } : null,
        labels: (c.labels?.nodes ?? []).map((l) => ({ name: l.name, color: l.color })),
        status: null, iteration: null, estimate: null, start: null, target: null };
      for (const v of n.fieldValues.nodes) {
        const name = v?.field?.name;
        if (!name) continue;
        if (name === f.status) it.status = v.name;
        else if (name === f.iteration) it.iteration = { id: v.iterationId, title: v.title, startDate: v.startDate, duration: v.duration };
        else if (name === f.estimate) it.estimate = v.number ?? null;
        else if (name === f.start) it.start = v.date ?? null;
        else if (name === f.target) it.target = v.date ?? null;
      }
      items.push(it);
    }
    cursor = pv.items.pageInfo.hasNextPage ? pv.items.pageInfo.endCursor : null;
    page += 1;
  } while (cursor && page < 20);
  return { ...proj, repoName: p.repo, items, fetchedAt: Date.now() };
}

async function fetchDeps(repo) {
  const [owner, name] = repo.split("/");
  let cursor = null, page = 0;
  const edges = [];
  do {
    const data = await graphql(DEPS_QUERY, { owner, name, cursor });
    const iss = data.repository.issues;
    for (const n of iss.nodes) for (const b of n.blockedBy?.nodes ?? []) {
      if (b.state === "OPEN") edges.push([`${b.repository.nameWithOwner}#${b.number}`, `${repo}#${n.number}`]);
    }
    cursor = iss.pageInfo.hasNextPage ? iss.pageInfo.endCursor : null;
    page += 1;
  } while (cursor && page < 10);
  return edges;
}

export async function refreshGithub() {
  if (S.busy.github || !configured()) return;
  S.busy.github = true;
  try {
    for (const p of cfg().projects) {
      const key = projectKey(p);
      try { S.projects[key] = await fetchProject(p); S.projectErrors[key] = null; await snapshot(key); }
      catch (e) { S.projectErrors[key] = String(e?.message ?? e); }
      try { S.typeColors[p.repo] = await fetchIssueTypes(p.repo); } catch { /* keep the last ones, or the defaults */ }
      try { S.deps[p.repo] = await fetchDeps(p.repo); S.depErrors[p.repo] = null; }
      catch (e) { S.depErrors[p.repo] = String(e?.message ?? e); }
      bump();
    }
  } finally { S.busy.github = false; S.last.github = Date.now(); refreshBuilt(); }
}

// Issue type colors, as set in GitHub (org settings → Issue types). Read per repository; the
// defaults below are only for before the first sync or if GitHub won't say.
async function fetchIssueTypes(repo) {
  const [owner, name] = repo.split("/");
  const data = await graphql(`query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { issueTypes(first: 25) { nodes { name color } } } }`, { owner, name });
  const out = {};
  for (const n of data?.repository?.issueTypes?.nodes ?? []) if (n?.name) out[n.name] = n.color ?? "GRAY";
  return out;
}
const TYPE_COLOR_DEFAULTS = { Task: "YELLOW", Bug: "RED", Feature: "BLUE", Requirement: "GREEN", Question: "PURPLE" };
/** An issue type's GitHub color name (GRAY, BLUE, GREEN, YELLOW, ORANGE, RED, PINK, PURPLE). */
export const typeColor = (repo, type) => (type ? S.typeColors[repo]?.[type] ?? cfg().typeColors?.[type] ?? TYPE_COLOR_DEFAULTS[type] ?? "GRAY" : "GRAY");

export const projectFor = (repo) => cfg().projects.find((p) => p.repo === repo) ?? null;
export const projectData = (p) => (p ? S.projects[projectKey(p)] ?? null : null);
// Views call these many times per render, so each project's items are indexed once per fetch
// (a fetch replaces the project object). Items are the originals, tagged with their project,
// so a status change made in place shows everywhere at once.
const INDEX = new WeakMap();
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
  return proj?.status?.options?.find((o) => o.name === name) ?? null;
}
export const statusColor = (proj, name) => statusOption(proj, name)?.color ?? "GRAY";

export async function setStatus(item, name) {
  const proj = item.project;
  const opt = statusOption(proj, name);
  if (!proj?.status || !opt) throw new Error(`No "${name}" option on the Status field`);
  await graphql(`mutation($p: ID!, $i: ID!, $f: ID!, $o: String!) {
    updateProjectV2ItemFieldValue(input: { projectId: $p, itemId: $i, fieldId: $f, value: { singleSelectOptionId: $o } }) { projectV2Item { id } } }`,
    { p: proj.id, i: item.itemId, f: proj.status.id, o: opt.id });
  const it = proj.items.find((x) => x.itemId === item.itemId);
  if (it) it.status = name;
  proj.ver = (proj.ver ?? 0) + 1; // charts and the board rebuild
  bump();
}

export async function answerQuestion(item, text) {
  await gh(["issue", "comment", String(item.number), "-R", item.repo, "--body", text]);
  await setStatus(item, cfg().statuses.question.answered);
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

export async function resolveRepos() {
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
  const ag = agents(), ts = terminals();
  return spaces().map((sp) => {
    const repo = S.repoOf[sp.id]?.repo ?? null;
    const issue = issueNumber(sp.branch);
    const item = repo && issue ? findIssue(repo, issue) : null;
    const own = ag.filter((a) => a.space === sp.id);
    const addrs = new Set(own.map((a) => a.address));
    const kids = ts.filter((t) => t.state === "live" && t.parent && addrs.has(t.parent) && !addrs.has(t.address))
      .map((t) => ({ address: t.address, name: t.name || t.program?.name || t.address, program: t.program, status: kidStatus(t), parent: t.parent }));
    return {
      id: sp.id, space: sp, repo, group: repo ? repo.split("/")[1] : machineName(sp.machine),
      issue, item, title: item?.title ?? sp.name, status: sp.status ?? "idle", machine: sp.machine,
      branch: sp.branch, folder: sp.folder,
      agents: own.map((a) => ({ address: a.address, name: agentName(a), program: a.program, status: a.status, primary: true, focused: a.focused })),
      kids,
    };
  });
}

export const activeSession = () => sessionList().find((s) => s.space.active) ?? null;

// ---------- what blocked agents are asking (OSC 7501 kind + msg) ----------

export function requests() {
  const ts = new Map(terminals().map((t) => [t.address, t]));
  const out = [];
  for (const s of sessionList()) {
    for (const a of [...s.agents, ...s.kids]) {
      if (a.status !== "blocked") continue;
      const rep = ts.get(a.address)?.report ?? null;
      out.push({ id: a.address, address: a.address, session: s, agent: a.name, program: a.program,
        kind: rep?.kind ?? null, title: rep?.title ?? "", msg: rep?.msg ?? "", app: rep?.app ?? a.program?.key ?? "" });
    }
  }
  return out;
}

export function answerKeysFor(program) {
  const keys = cfg().answerKeys ?? {};
  const k = (program?.key ?? "").toLowerCase();
  const hit = Object.keys(keys).find((name) => k.includes(name));
  return hit ? keys[hit] : null;
}

export const sendKeys = (address, keys) => hc(["keys", address, ...keys]);
export const sendText = (address, text) => hc(["send", address, text]);
export const readScreen = async (address, lines = 14) => {
  const r = await hc(["read", address, "--lines", String(lines)]);
  return r.code === 0 ? r.stdout : "";
};

// ---------- plan steps: OSC 7501 child records "plan/N" ----------

export function planOf(address) {
  const t = terminals().find((x) => x.address === address);
  const rec = t?.records ?? {};
  return Object.entries(rec).filter(([id]) => id.startsWith("plan/"))
    .sort(([a], [b]) => (Number(a.slice(5)) || 0) - (Number(b.slice(5)) || 0) || a.localeCompare(b))
    .map(([id, r]) => ({ id, title: r.title || r.msg || id.slice(5), state: r.state }));
}

// ---------- context: files written by per-harness helpers ----------

export const ctxOf = (address) => S.ctx[address] ?? null;

export async function refreshContext() {
  const dir = `${dirHome()}/context`;
  let names = [];
  try { names = await fs.readdir(dir); } catch { return; }
  const next = {};
  for (const name of names.filter((n) => n.endsWith(".json"))) {
    try {
      const v = JSON.parse((await readTextFile(`${dir}/${name}`)) ?? "null");
      if (v && typeof v.pct === "number" && Date.now() - (v.at ?? 0) < 6 * 3600000) next[name.slice(0, -5).replaceAll("__", "/")] = v;
    } catch { /* a helper mid-write */ }
  }
  S.ctx = next;
}

// ---------- usage (plans, budgets) ----------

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
  const label = /credit/i.test(key) ? "AI credits" : key === "premium_interactions" ? "premium requests" : key.replaceAll("_", " ");
  if (q.unlimited) return { label, pct: 0, unlimited: true, resetAt, detail: "unlimited on your plan" };
  const pctLeft = typeof q.percent_remaining === "number" ? q.percent_remaining : q.entitlement ? (q.remaining / q.entitlement) * 100 : null;
  if (pctLeft === null) return null;
  const detail = q.entitlement ? `${Math.max(0, Math.round(q.entitlement - (q.remaining ?? 0)))} of ${q.entitlement} used${q.overage_count ? ` · ${q.overage_count} over` : ""}` : null;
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
    for (const b of list.budgets ?? list ?? []) {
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

const toMs = (x) => (x === null || x === undefined || x === "" ? null : typeof x === "number" ? (x < 1e12 ? x * 1000 : x) : Date.parse(x) || null);

export async function refreshUsage() {
  const next = [];
  for (const u of cfg().usage ?? []) {
    try {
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
        if (!wins.length) next.push({ name: u.name, missing: true, hint: u.hint ?? null });
        for (const w of wins) {
          // The figures are from the agent's last reply. A window that has reset since then
          // has had no use from that agent, so it's back to 0.
          const resetAt = toMs(w.resets_at), reset = resetAt !== null && resetAt <= Date.now();
          next.push({ name: u.name, window: w.name ?? null, pct: reset ? 0 : w.used_pct, resetAt: reset ? null : resetAt, wasReset: reset, at: v.at ?? null });
        }
      }
    } catch (e) { next.push({ name: u.name, error: String(e?.message ?? e) }); }
  }
  S.usage = next;
}

// ---------- machines ----------

const STATS = `if [ -r /proc/meminfo ]; then
n=$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1); l=$(cut -d' ' -f1 /proc/loadavg)
t=$(awk '/MemTotal/{print $2}' /proc/meminfo); a=$(awk '/MemAvailable/{print $2}' /proc/meminfo)
d=$(df -Pk "$HOME" | awk 'NR==2{print $5}')
echo "linux $n $l $((t*1024)) $(((t-a)*1024)) $d"
hostname 2>/dev/null || cat /etc/hostname
else
n=$(sysctl -n hw.ncpu); l=$(sysctl -n vm.loadavg | awk '{print $2}'); t=$(sysctl -n hw.memsize)
p=$(sysctl -n hw.pagesize 2>/dev/null || echo 16384)
u=$(vm_stat | awk -v ps="$p" '/Pages active/{a=$3}/Pages wired/{w=$4}/occupied by compressor/{c=$5} END{gsub(/[.]/,"",a);gsub(/[.]/,"",w);gsub(/[.]/,"",c);print (a+w+c)*ps}')
d=$(df -Pk "$HOME" | awk 'NR==2{print $5}')
echo "darwin $n $l $t $u $d"
scutil --get ComputerName 2>/dev/null || hostname -s
fi`;

export async function refreshMachines() {
  for (const m of machines()) {
    if (m.layout === "unavailable") { S.machineStats[m.name ?? ""] = { offline: true }; continue; }
    try {
      const r = await exec("sh", ["-c", STATS], { on: m.name, timeout: 10000 });
      const [line, host] = r.stdout.trim().split("\n");
      const [os, n, load, total, used, disk] = (line ?? "").trim().split(/\s+/);
      if (r.code !== 0 || !["linux", "darwin"].includes(os) || !Number(total)) throw new Error((r.stderr || "couldn't read this machine's stats").trim().split("\n").pop());
      const cpus = Number(n) || 1;
      S.machineStats[m.name ?? ""] = { os, cpus, load: Number(load), cpu: Math.min(100, (Number(load) / cpus) * 100),
        host: (host ?? "").trim() || null, memTotal: Number(total), memUsed: Number(used), mem: (Number(used) / Number(total)) * 100, disk: Number(String(disk).replace("%", "")) || null, at: Date.now() };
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
    let comments = [];
    try { comments = JSON.parse(await gh(["api", `repos/${session.repo}/pulls/${pr.number}/comments`])); } catch { /* none */ }
    S.prs[key] = { pr, comments, at: Date.now() };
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

// ---------- the loops (run by one copy) ----------

export function startLoops(cx) {
  if (checking() || S.loopsStarted) return;
  S.loopsStarted = true;
  const due = (name, seconds) => Date.now() - (S.last[name] ?? 0) >= seconds * 1000;
  const tick = (cx) => cx.spawn(async () => {
    await loadConfig();
    const r = cfg().refreshSeconds;
    const jobs = [];
    if (due("repos", 30)) { S.last.repos = Date.now(); jobs.push(resolveRepos()); }
    if (due("ctx", 10)) { S.last.ctx = Date.now(); jobs.push(refreshContext()); }
    if (due("machines", r.machines)) { S.last.machines = Date.now(); jobs.push(refreshMachines()); }
    if (due("usage", r.usage)) { S.last.usage = Date.now(); jobs.push(refreshUsage()); }
    if (due("github", r.github)) jobs.push(refreshGithub());
    await Promise.allSettled(jobs);
    bump();
  });
  tick(cx);
  cx.timer.every(5000, tick);
  // Heavy view models (charts, dependencies, roadmap, board) are built here, outside render.
  cx.timer.every(250, () => { buildWanted(); });
}

export async function refreshNow() {
  S.last = {};
  await refreshGithub();
  bump();
}

export function toastError(title, e) {
  notify({ title, body: String(e?.message ?? e), level: "error" });
}
