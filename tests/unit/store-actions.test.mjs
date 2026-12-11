// lib/store.js: loading and editing config.json, repositories, identities, the gh-backed GitHub reads and
// writes, session lookups and per-session PR and spec reads. Files live in memory and `exec` answers from a
// table, through the render stand-ins for herdr.
import { register } from "node:module";
process.removeAllListeners("warning");
register("../render/hooks.mjs", import.meta.url);
const { test, beforeEach } = await import("node:test");
const assert = (await import("node:assert/strict")).default;
const H = await import("../render/stubs/herdr.mjs");
const st = await import("../../mods/director/lib/store.js");
const { S } = st;

const CONFIG = "/Users/x/.config/herdr-app/director/config.json";
let files, calls, answers;
beforeEach(() => {
  files = new Map(); calls = []; answers = [];
  globalThis.__read = async (p) => files.get(p) ?? null;
  globalThis.__write = async (p, text) => { files.set(p, text); return null; };
  // answers: [predicate(cmd, args), result]; first match wins; default is an empty success.
  globalThis.__exec = async (cmd, args, opts) => {
    calls.push([cmd, args, opts]);
    const hit = answers.find(([match]) => match(cmd, args, opts));
    const r = hit ? (typeof hit[1] === "function" ? hit[1](cmd, args, opts) : hit[1]) : { code: 0, stdout: "", stderr: "" };
    if (r instanceof Error) throw r;
    return r;
  };
  Object.assign(S, { config: null, configText: null, configError: null, projects: {}, projectErrors: {}, repoIssues: {}, prs: {}, specs: {}, repoOf: {}, busy: {}, last: {}, usage: [], machineStats: {} });
  H.sessionData.spaces = []; H.sessionData.agents = []; H.sessionData.terminals = [];
});
const ok = (stdout) => ({ code: 0, stdout, stderr: "" });
const gh = (re, out) => [(c, a) => c === "gh" && re.test(a.join(" ")), typeof out === "function" ? out : ok(typeof out === "string" ? out : JSON.stringify(out))];
const config = (obj) => { files.set(CONFIG, JSON.stringify(obj)); };

test("loadConfig reads, merges defaults and derives projects; legacy projects become repos", async () => {
  config({ repos: [{ repo: "o/a", project: { owner: "o", number: 3 } }, { repo: "o/b" }], resume: { "claude-code": ["cc"] }, types: { bug: "Defect" } });
  await st.loadConfig();
  assert.deepEqual(st.cfg().projects, [{ repo: "o/a", project: { owner: "o", number: 3 } }]);
  assert.equal(st.cfg().types.bug, "Defect");
  assert.equal(st.cfg().types.task, "Task");
  assert.deepEqual(st.cfg().resume.claude, ["cc"]);
  assert.equal(S.configError, null);
  S.configText = null;
  config({ projects: [{ repo: "o/old", path: "/p/old/", project: { owner: "o", number: 1 } }, { repo: "OWNER/skip" }] });
  await st.loadConfig();
  assert.deepEqual(st.repoPaths("o/old", null), { clone: "/p/old/", worktrees: "/p/old/.worktrees" });
  assert.equal(st.repoEntries().length, 1);
});

test("loadConfig reports missing and unreadable files, and skips an unchanged one", async () => {
  await st.loadConfig();
  assert.equal(S.configError, "missing");
  assert.equal(S.config, null);
  files.set(CONFIG, "{nope");
  await st.loadConfig();
  assert.match(S.configError, /JSON/);
  config({ repos: [] });
  await st.loadConfig();
  assert.equal(S.configError, null);
  const kept = S.config;
  await st.loadConfig();
  assert.equal(S.config, kept);
});

test("editConfig rewrites config.json keeping other keys, and refuses invalid JSON", async () => {
  config({ repos: [], keep: 1 });
  await st.editConfig((c) => { c.added = true; });
  assert.deepEqual(JSON.parse(files.get(CONFIG)), { repos: [], keep: 1, added: true });
  files.set(CONFIG, "{bad");
  await assert.rejects(st.editConfig(() => {}), /isn't valid JSON/);
  files.delete(CONFIG);
  await st.editConfig((c) => { c.fresh = 1; });
  assert.equal(JSON.parse(files.get(CONFIG)).fresh, 1);
});

test("repositories: saveRepo, forget a machine, remove, and the folder and editor settings", async () => {
  config({ repos: [] });
  await st.saveRepo({ repo: "o/app", machine: null, clone: "/c/app/", project: { owner: "o", number: 2 } });
  assert.deepEqual(st.repoPaths("o/app", null), { clone: "/c/app/", worktrees: "/c/app/.worktrees" });
  assert.equal(st.repoEntry("o/app").project.number, 2);
  assert.equal(S.last.github, 0);
  await st.saveRepo({ repo: "o/app", machine: "r", clone: "/r/app", worktrees: "/r/wt" });
  assert.deepEqual(st.repoPaths("o/app", "r"), { clone: "/r/app", worktrees: "/r/wt" });
  await st.forgetRepoMachine("o/app", "r");
  assert.equal(st.repoPaths("o/app", "r"), null);
  await st.forgetRepoMachine("nobody", "r");
  S.projects["o/2"] = { items: [] }; S.projectErrors["o/2"] = "x";
  await st.removeRepo("o/app");
  assert.equal(st.repoEntry("o/app"), null);
  assert.equal(S.projects["o/2"], undefined);
  await st.setProjectsFolder("r", "/code/");
  assert.equal(st.projectsFolder("r"), "/code");
  await st.setProjectsFolder("r", "");
  assert.equal(st.projectsFolder("r"), "~/code");
  await st.setEditor("code --wait");
  assert.deepEqual(st.cfg().editor, ["code", "--wait"]);
  await st.setEditor("");
  assert.deepEqual(st.cfg().editor, ["micro"]);
  await st.setMachineAlias("r", " Box ");
  assert.equal(st.machineName("r"), "Box");
  await st.setMachineAlias("r", "");
  assert.equal(st.machineName("r"), "r");
});

test("tildify and repoForFolder pick the longest matching clone or worktree folder", async () => {
  assert.equal(st.tildify("/Users/x/code/a"), "~/code/a");
  assert.equal(st.tildify("/Users/x"), "~");
  assert.equal(st.tildify("/other"), "/other");
  assert.equal(st.tildify(""), "");
  config({ repos: [{ repo: "o/a", machines: { "": { clone: "~/a", worktrees: "~/a/.wt" } } }, { repo: "o/b", machines: { "": { clone: "/Users/x/a/b", worktrees: "/" } }, }, { repo: "o/c", machines: { r: { clone: "/r/c/", worktrees: "/r/c/wt" } } }, { repo: "o/d" }] });
  await st.loadConfig();
  assert.equal(st.repoForFolder(null, "/Users/x/a/sub"), "o/a");
  assert.equal(st.repoForFolder(null, "~/a/.wt/feat"), "o/a");
  assert.equal(st.repoForFolder(null, "/Users/x/a/b/deep"), "o/b");
  assert.equal(st.repoForFolder("r", "/r/c/wt/x"), "o/c");
  assert.equal(st.repoForFolder("r", "/nope"), null);
  assert.equal(st.repoForFolder(null, ""), null);
});

test("identities: add, set up Claude settings, pick per repository, build argv, remove", async () => {
  config({ repos: [{ repo: "o/a" }] });
  await assert.rejects(st.addIdentity("", "/x"), /Give the identity/);
  const said = await st.addIdentity("Work Acct", "/cfg/work/");
  assert.match(said, /Added the status line and TodoWrite plan hook/);
  assert.deepEqual(st.identities().map((i) => [i.key, i.configDir]), [["work-acct", "/cfg/work"]]);
  const settings = JSON.parse(files.get("/cfg/work/settings.json"));
  assert.equal(settings.statusLine.command.includes("claude-statusline"), true);
  assert.equal(settings.hooks.PostToolUse[0].matcher, "TodoWrite");
  assert.equal(await st.setupIdentity({ configDir: "/cfg/work" }), "Already set up.");
  await assert.rejects(st.addIdentity("work acct", "/y"), /already an identity/);
  await st.setRepoIdentity("o/a", "work-acct");
  assert.equal(st.identityFor("o/a").name, "Work Acct");
  assert.deepEqual(await st.identityArgv(["claude", "-p"], "claude", "o/a", null), ["env", "CLAUDE_CONFIG_DIR=/cfg/work", "DIRECTOR_IDENTITY=work-acct", "claude", "-p"]);
  assert.deepEqual(await st.identityArgv(["codex"], "codex", "o/a", null), ["codex"]);
  assert.deepEqual(await st.identityArgv(["claude"], "claude", null, null), ["claude"]);
  S.usage = [{ name: "a", identity: "work-acct" }, { name: "b" }];
  await st.removeIdentity("work-acct");
  assert.equal(st.identityFor("o/a"), null);
  assert.deepEqual(S.usage.map((u) => u.name), ["b"]);
  await st.setRepoIdentity("o/a", null);
});

test("setupIdentity leaves foreign or invalid settings alone and says why", async () => {
  files.set("/c1/settings.json", "{oops");
  assert.match(await st.setupIdentity({ configDir: "/c1" }), /isn't valid JSON/);
  files.set("/c2/settings.json", "[1]");
  assert.match(await st.setupIdentity({ configDir: "/c2" }), /isn't a JSON object/);
  files.set("/c3/settings.json", JSON.stringify({ statusLine: { command: "other" }, hooks: { PostToolUse: "x" } }));
  const out = await st.setupIdentity({ configDir: "/c3" });
  assert.match(out, /different statusLine/);
  assert.match(out, /isn't a list/);
  files.set("/c4/settings.json", JSON.stringify({ statusLine: { command: "x/claude-statusline" }, hooks: { PostToolUse: [{ hooks: [{ command: "director-plan" }] }] } }));
  assert.equal(await st.setupIdentity({ configDir: "/c4" }), "Already set up.");
});

test("GitHub lists: repositories, one repository, its projects, all projects and one project", async () => {
  const repoNode = { nameWithOwner: "o/a", description: null, isPrivate: true, isArchived: false, pushedAt: "2026-01-01T00:00:00Z" };
  answers.push(gh(/viewer \{ repositories/, { data: { viewer: { repositories: { nodes: [repoNode, null] } } } }));
  assert.deepEqual(await st.listGithubRepos(), [{ repo: "o/a", description: "", private: true, archived: false, pushedAt: Date.parse("2026-01-01T00:00:00Z") }]);
  answers.length = 0;
  answers.push(gh(/repository\(owner: \$owner, name: \$name\) \{ nameWithOwner/, { data: { repository: repoNode } }));
  assert.equal((await st.findGithubRepo("o/a")).repo, "o/a");
  answers.length = 0;
  answers.push(gh(/repository/, { data: { repository: null } }));
  await assert.rejects(st.findGithubRepo("o/zzz"), /can't see/);
  answers.length = 0;
  answers.push(gh(/projectsV2\(first: 20, orderBy: \{ field: UPDATED_AT, direction: DESC \}\) \{ nodes \{ number title url closed updatedAt\n/, { data: { repository: { projectsV2: { nodes: [{ number: 4, title: "P", url: "u", closed: false, updatedAt: "2026-02-01T00:00:00Z", owner: null }, null] } } } }));
  const ps = await st.repoProjects("o/a");
  assert.deepEqual(ps.map((p) => [p.owner, p.number]), [["o", 4]]);
  answers.length = 0;
  const pn = (n, closed, at) => ({ number: n, title: `P${n}`, url: "u", closed, updatedAt: at, repositories: { nodes: [{ nameWithOwner: "o/a" }] } });
  answers.push(gh(/viewer/, { data: { viewer: { login: "me", projectsV2: { nodes: [pn(1, true, "2026-01-01T00:00:00Z"), null] }, organizations: { nodes: [{ login: "org", projectsV2: { nodes: [pn(2, false, "2026-03-01T00:00:00Z")] } }, null] } } } }));
  assert.deepEqual((await st.listGithubProjects()).map((p) => [p.owner, p.number]), [["org", 2], ["me", 1]]);
  answers.length = 0;
  answers.push(gh(/repositoryOwner/, { data: { repositoryOwner: { projectV2: pn(9, false, "2026-03-01T00:00:00Z") } } }));
  assert.equal((await st.findGithubProject("o", "9")).number, 9);
  answers.length = 0;
  answers.push(gh(/repositoryOwner/, { data: { repositoryOwner: null } }));
  await assert.rejects(st.findGithubProject("o", 9), /No project/);
});

test("graphql passes variables, refuses a variable named query, and surfaces errors", async () => {
  await assert.rejects(st.graphql("q", { query: 1 }), /can't be named/);
  answers.push([() => true, ok(JSON.stringify({ data: { a: 1 } }))]);
  assert.deepEqual(await st.graphql("q", { s: "x", n: 3, skip: null, none: undefined }), { a: 1 });
  assert.deepEqual(calls[0][1].slice(4), ["-f", "s=x", "-F", "n=3"]);
  answers.length = 0;
  answers.push([() => true, ok(JSON.stringify({ errors: [{ message: "bad" }, { message: "worse" }] }))]);
  await assert.rejects(st.graphql("q"), /bad; worse/);
  answers.length = 0;
  answers.push([() => true, { code: 1, stdout: "", stderr: "a\nb\nc" }]);
  await assert.rejects(st.graphql("q"), /b c/);
});

test("machine helpers: expandPath, inspectFolder, cloneRepo, excludeWorktrees and installProjectConfig", async () => {
  assert.equal(await st.expandPath(null, "/abs"), "/abs");
  assert.equal(await st.expandPath(null, ""), "");
  answers.push([(c, a) => a[2] === "expand", ok("/home/u/code\n")]);
  assert.equal(await st.expandPath("r", "~/code"), "/home/u/code");
  answers.length = 0;
  answers.push([(c, a) => a[2] === "expand", { code: 1, stdout: "", stderr: "" }]);
  assert.equal(await st.expandPath("r", "~/code"), "~/code");
  answers.length = 0;
  const inspect = (out) => { answers.length = 0; answers.push([(c, a) => a[2] === "inspect", ok(out)]); };
  inspect("git git@github.com:O/App.git\n");
  assert.deepEqual(await st.inspectFolder(null, "/p", "o/app"), { state: "clone", remote: "git@github.com:O/App.git", matches: true });
  inspect("git https://example.com/x");
  assert.equal((await st.inspectFolder(null, "/p", "o/app")).matches, false);
  inspect("empty");
  assert.deepEqual(await st.inspectFolder(null, "/p", "o/app"), { state: "empty" });
  inspect("");
  assert.deepEqual(await st.inspectFolder(null, "/p", "o/app"), { state: "missing" });
  answers.length = 0;
  await st.cloneRepo(null, "o/a", "/p");
  answers.push([(c, a) => a[2] === "clone", { code: 1, stdout: "", stderr: "x\ny\nz" }]);
  await assert.rejects(st.cloneRepo(null, "o/a", "/p"), /y z/);
  calls.length = 0;
  await st.excludeWorktrees(null, "/c/app/", "/c/app/.wt/");
  assert.equal(calls[0][1][4], "/.wt/");
  await st.excludeWorktrees(null, "/c/app", "/elsewhere");
  assert.equal(calls.length, 1);
  answers.length = 0;
  answers.push([(c, a) => a[2] === "director-project", ok('{"ok":true}')]);
  assert.deepEqual(await st.installProjectConfig(null, "/c/app", "o/app"), { ok: true });
  answers.length = 0;
  answers.push([(c, a) => a[2] === "director-project", { code: 2, stdout: "", stderr: " no kit " }]);
  await assert.rejects(st.installProjectConfig(null, "/c/app", "o/app"), /no kit/);
});

const project = () => ({ id: "P", status: { id: "F", options: [{ id: "o1", name: "Todo" }, { id: "o2", name: "Done" }, { id: "o3", name: "Answered" }] },
  items: [{ itemId: "i1", number: 1, title: "One", repo: "o/a", status: "Todo", labels: [] }] });
function seed() {
  config({ repos: [{ repo: "o/a", project: { owner: "o", number: 1 } }] });
  const p = project();
  S.projects["o/1"] = p;
  return p;
}

test("issues: lookups, setStatus confirms the item, answerQuestion comments then moves it, and typeColor falls back", async () => {
  const p = seed();
  await st.loadConfig();
  S.projects["o/1"] = p;
  const it = st.findIssue("o/a", 1);
  assert.equal(it.project, p);
  assert.equal(st.findIssue("o/a", 99), null);
  assert.equal(st.allItems().length, 1);
  assert.equal(st.statusColor(p, "Todo"), "GRAY");
  assert.equal(st.statusOption(null, "Todo"), null);
  await assert.rejects(st.setStatus(it, "Nope"), /No "Nope" option/);
  answers.push(gh(/updateProjectV2ItemFieldValue/, { data: { updateProjectV2ItemFieldValue: { projectV2Item: { id: "other" } } } }));
  await assert.rejects(st.setStatus(it, "Done"), /did not confirm/);
  answers.length = 0;
  answers.push(gh(/updateProjectV2ItemFieldValue/, { data: { updateProjectV2ItemFieldValue: { projectV2Item: { id: "i1" } } } }), gh(/issue comment/, ""));
  await st.setStatus(it, "Done");
  assert.equal(it.status, "Done"); assert.equal(p.ver, 1);
  await st.answerQuestion(it, "yes");
  assert.equal(it.status, "Answered");
  assert.deepEqual(calls.find((c) => c[1][0] === "issue")[1], ["issue", "comment", "1", "-R", "o/a", "--body", "yes"]);
  await st.commentIssue("o/a", 1, "hi");
  assert.equal(st.typeColor("o/a", "Bug"), "RED");
  assert.equal(st.typeColor("o/a", "Odd"), "GRAY");
  assert.equal(st.typeColor("o/a", null), "GRAY");
  S.typeColors["o/a"] = { Bug: "PINK" };
  assert.equal(st.typeColor("o/a", "Bug"), "PINK");
  assert.equal(st.projectFor("o/a").repo, "o/a");
  assert.equal(st.projectFor("zzz"), null);
  assert.equal(st.projectData(null), null);
});

test("loadRepoIssues pages through open issues", async () => {
  await st.loadConfig();
  let page = 0;
  answers.push(gh(/issues\(states/, () => ok(JSON.stringify({ data: { repository: { issues: { pageInfo: { hasNextPage: page++ === 0, endCursor: "c" }, nodes: [{ number: page, title: "T", url: "u", state: "OPEN", issueType: page === 1 ? { name: "Bug" } : null }] } } } }))));
  const items = await st.loadRepoIssues("o/a");
  assert.deepEqual(items.map((i) => [i.number, i.type]), [[1, "Bug"], [2, null]]);
  assert.equal(S.repoIssues["o/a"].length, 2);
});

test("issueNumber reads the configured branch pattern", async () => {
  config({ repos: [], branchIssuePattern: "issue-(\\d+)" });
  await st.loadConfig();
  assert.equal(st.issueNumber("issue-42-x"), 42);
  assert.equal(st.issueNumber("main"), null);
  assert.equal(st.issueNumber(null), null);
  config({ repos: [], branchIssuePattern: "(" });
  S.configText = null;
  await st.loadConfig();
  assert.equal(st.issueNumber("a"), null);
});

test("resolveRepos asks git once per space and remembers misses for a while", async () => {
  H.sessionData.spaces = [{ id: "s1", folder: "/c/a", machine: null }, { id: "s2", folder: "/c/b", machine: "r" }, { id: "s3", folder: "/c/c", machine: null }];
  answers.push([(c, a, o) => c === "git" && o.cwd === "/c/a", ok("git@github.com:o/a.git\n")],
    [(c, a, o) => c === "git" && o.cwd === "/c/b", { code: 128, stdout: "", stderr: "" }],
    [(c, a, o) => c === "git" && o.cwd === "/c/c", new Error("offline")]);
  await st.resolveRepos();
  assert.deepEqual([S.repoOf.s1.repo, S.repoOf.s2.repo, S.repoOf.s3.repo], ["o/a", null, null]);
  calls.length = 0;
  await st.resolveRepos();
  assert.equal(calls.length, 0);
  S.busy.repos = true;
  await st.resolveRepos();
  assert.equal(calls.length, 0);
});

test("loadPr reads a PR with its comments, caches it, and tells no-PR from an error", async () => {
  const s = { repo: "o/a", branch: "feat-1" };
  await st.loadPr({ repo: null, branch: "b" });
  assert.equal(st.prOf(s), null);
  answers.push(gh(/pr view/, { number: 7, title: "T" }), gh(/pulls\/7\/comments/, { not: "list" }));
  await st.loadPr(s);
  assert.equal(st.prOf(s).pr.number, 7);
  calls.length = 0;
  await st.loadPr(s);
  assert.equal(calls.length, 0);
  answers.length = 0;
  answers.push(gh(/pr view/, { number: 7 }), gh(/comments/, { code: 1, stderr: "denied" }));
  answers[1][1] = { code: 1, stdout: "", stderr: "denied" };
  await st.loadPr(s, true);
  assert.match(st.prOf(s).commentsError, /denied/);
  answers.length = 0;
  answers.push(gh(/pr view/, () => ({ code: 1, stdout: "", stderr: "no pull requests found for branch" })));
  await st.loadPr(s, true);
  assert.equal(st.prOf(s).none, true);
  assert.equal(st.prOf(s).error, null);
  answers.length = 0;
  answers.push(gh(/pr view/, () => ({ code: 1, stdout: "", stderr: "boom" })));
  await st.loadPr(s, true);
  assert.equal(st.prOf(s).error, "boom");
});

test("loadSpec reads an issue once per two minutes and records a failure", async () => {
  await st.loadSpec(null, 1);
  assert.equal(st.specOf("o/a", 1), null);
  answers.push(gh(/issue view/, { title: "T", body: "B" }));
  await st.loadSpec("o/a", 1);
  assert.equal(st.specOf("o/a", 1).body, "B");
  calls.length = 0;
  await st.loadSpec("o/a", 1);
  assert.equal(calls.length, 0);
  answers.length = 0;
  answers.push(gh(/issue view/, () => ({ code: 1, stdout: "", stderr: "gone" })));
  await st.loadSpec("o/a", 2);
  assert.equal(st.specOf("o/a", 2).error, "gone");
});
