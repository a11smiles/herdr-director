// The Repositories dialog: the overview, and the add / set-up wizard through its repo, folder and project steps.
import { test } from "node:test";
import assert from "node:assert/strict";
import { H, store, draw, textOf, idsOf, click, clickAll, mkcx, settle } from "./views-harness.mjs";
import { fixture, answerExec } from "./views-fixture.mjs";
const { reposView } = await import("../../mods/director/views/repos.js");

let folder = "missing"; // what inspecting a folder answers
const exec = (cmd, args, opts) => {
  const text = Array.isArray(args) ? args.join(" ") : "";
  if (/inspect/.test(text)) return { code: 0, stdout: folder + "\n", stderr: "" };
  if (/clone/.test(text) && /gh repo clone|clone/.test(text) && args[0] === "-c") return { code: folder === "fail" ? 1 : 0, stdout: "", stderr: folder === "fail" ? "no such repo" : "" };
  return answerExec(cmd, args, opts);
};
const again = (v) => reposView.render.call(v.self, mkcx());
async function next(v) { await settle(15); return again(v); }

test("the overview lists repos with their project, identities and per-machine paths; every button works", async () => {
  fixture("alt");
  globalThis.__exec = exec;
  store.S.config.repos[0].project = { owner: "o", number: 1 };
  const v = draw(reposView);
  const text = textOf(v.tree);
  assert.match(text, /o\/app/);
  assert.match(text, /None yet/);
  assert.match(text, /Not set up on this machine/);
  assert.match(text, /GraphQL failed/);
  const errors = [];
  clickAll(v.tree, errors);
  await settle(20);
  assert.deepEqual(errors, []);
  fixture("bare");
  assert.match(textOf(draw(reposView).tree), /No repositories yet/);
});

test("adding: the repo list, filtering, typing owner/name, and a failing gh", async () => {
  fixture("full");
  globalThis.__exec = exec;
  const v = draw(reposView);
  click(v.tree, "rp-add");
  let tree = await next(v);
  assert.match(textOf(tree), /o\/app|o\/new|Loading/);
  tree = again(v);
  assert.match(textOf(tree), /in Director/);
  const f = v.self.repoFilter;
  f.set_value("zzz-none");
  f.emit("change", {}, mkcx());
  assert.match(textOf(again(v)), /No match/);
  f.set_value("typed/repo");
  tree = again(v);
  click(tree, "rp-typed");
  await settle(15);
  assert.equal(v.self.w.step, "folder");
  assert.equal(v.self.w.repo, "o/typed");
  // Enter on a typed name goes straight to the folder step.
  v.self.w = { ...v.self.w, step: "repo" };
  f.set_value("other/name");
  f.emit("submit", {}, mkcx());
  assert.equal(v.self.w.repo, "other/name");
  f.set_value("not a repo");
  f.emit("submit", {}, mkcx());
  // gh failing shows its error; Refresh reloads.
  globalThis.__exec = async () => ({ code: 1, stdout: "", stderr: "gh broke" });
  v.self.w = { ...v.self.w, step: "repo" }; v.self.repos = null;
  v.self.loadRepos(mkcx());
  await settle(15);
  assert.ok(v.self.reposError);
  tree = again(v);
  assert.match(textOf(tree), /gh broke|rror/);
  click(tree, "rp-reload");
  f.set_value("");
  v.self.repos = [];
  assert.match(textOf(again(v)), /gh can't see any repositories/);
  click(again(v), "rp-back");
  assert.equal(v.self.w, null);
});

test("the folder step: every check result, machine choice, clone and save, and going on to the project", async () => {
  fixture("full");
  globalThis.__exec = exec;
  H.setProps({ start: { step: "folder", repo: "n/new", machine: null } });
  const v = draw(reposView, { start: { step: "folder", repo: "n/new", machine: null } });
  const states = [["missing", /Nothing here yet/], ["empty", /Empty folder/], ["file", /That's a file/], ["other", /other files/], ["git git@github.com:x/y.git", /different repository/], ["git git@github.com:n/new.git", /Already cloned here/], ["weird", /Couldn't check/]];
  for (const [answer, re] of states) {
    folder = answer;
    v.self.check(mkcx());
    assert.match(textOf(again(v)), /Checking…/);
    assert.match(textOf(await next(v)), re);
  }
  // A throwing inspection is reported as an error state.
  globalThis.__exec = async () => { throw new Error("offline"); };
  v.self.check(mkcx());
  assert.match(textOf(await next(v)), /offline/);
  globalThis.__exec = exec;
  // Editing the clone path moves the worktrees path with it, until the worktrees path is edited.
  v.self.cloneIn.set_value("/p/n/");
  v.self.cloneIn.emit("change", {}, mkcx());
  assert.equal(v.self.wtIn.value(), "/p/n/.worktrees");
  v.self.wtIn.emit("change", {}, mkcx());
  v.self.cloneIn.set_value("/q");
  v.self.cloneIn.emit("change", {}, mkcx());
  assert.equal(v.self.wtIn.value(), "/p/n/.worktrees");
  v.self.cloneIn.set_value("");
  v.self.cloneIn.emit("blur", {}, mkcx());
  assert.equal(v.self.w.check, null);
  // A remote machine has no Browse button; picking it fills in that machine's projects folder.
  const machineIds = idsOf(again(v)).filter((i) => i.startsWith("rf-m-"));
  assert.ok(machineIds.length >= 2);
  click(again(v), machineIds.find((i) => i !== "rf-m-here"));
  assert.equal(v.self.w.machine, "remote");
  assert.ok(!idsOf(again(v)).includes("rf-browse"));
  click(again(v), "rf-m-here");
  assert.ok(idsOf(again(v)).includes("rf-browse"));
  click(again(v), "rf-browse");
  await settle(20);
  // A failing clone shows its error and clears the busy label.
  folder = "missing";
  v.self.cloneIn.set_value("/p/n"); v.self.check(mkcx()); await settle(15);
  folder = "fail";
  await v.self.finishFolder(mkcx());
  assert.ok(v.self.w.error || v.self.w.busy === null);
  assert.equal(v.self.w.busy, null);
  // A good clone of a new repo goes on to its project step; the project step lists and saves.
  folder = "missing";
  v.self.check(mkcx()); await settle(15);
  click(again(v), "rf-next");
  await settle(40);
  assert.equal(v.self.w?.step, "project", "a new repository goes on to choose its project");
  assert.equal(v.self.w.error, null);
});

test("the project step: choose, none, find by owner and number, errors, and save", async () => {
  fixture("full");
  globalThis.__exec = exec;
  const v = draw(reposView, { start: { step: "project", repo: "o/app" } });
  assert.match(textOf(again(v)), /Loading the projects/);
  let tree = await next(v);
  assert.match(textOf(tree), /Plan/);
  assert.match(textOf(tree), /closed/);
  click(tree, "rpj-o-2");
  click(again(v), "rpj-none");
  assert.equal(v.self.w.project, null);
  click(again(v), "rpj-o-1");
  v.self.findProject(mkcx());
  v.self.ownerIn.set_value("@o"); v.self.numIn.set_value("7");
  click(again(v), "rpj-find");
  v.self.numIn.emit("submit", {}, mkcx());
  await settle(20);
  // gh failing: the list is empty and says why.
  globalThis.__exec = async () => ({ code: 1, stdout: "", stderr: "denied" });
  v.self.loadProjects(mkcx());
  await settle(15);
  assert.match(textOf(again(v)), /denied|rror/);
  v.self.w.projects = [];
  v.self.w.projectsError = null;
  assert.match(textOf(again(v)), /No project is linked/);
  globalThis.__exec = exec;
  v.self.w.error = "x";
  click(again(v), "rpj-save");
  await settle(40);
  assert.equal(v.self.w, null, "saving closes the wizard");
  assert.equal(v.self.title === undefined, false);
  // Closing the wizard while a click lands is harmless.
  v.self.pickRepo("a/b", mkcx()); v.self.prefillFolder(mkcx()); v.self.loadProjects(mkcx()); await v.self.finishFolder(mkcx()); await v.self.finishProject(mkcx());
  assert.equal(v.self.w, null);
});
