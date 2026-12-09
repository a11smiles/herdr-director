import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S, repoForFolder } = await import("../../mods/director/lib/store.js");

test("a session inside overlapping registered checkouts belongs to the nearest checkout", () => {
  S.config = { repos: [
    { repo: "sample/parent", machines: { "": { clone: "/work", worktrees: "/branches" } } },
    { repo: "sample/child", machines: { "": { clone: "/work/child", worktrees: "/branches/child" } } },
  ] };
  assert.equal(repoForFolder(null, "/work/child/src"), "sample/child");
  assert.equal(repoForFolder(null, "/branches/child/fix"), "sample/child");
  assert.equal(repoForFolder(null, "/work/childish"), "sample/parent");
});

test("relative-to-home registrations on a remote machine match only that machine's session", () => {
  S.config = { repos: [
    { repo: "sample/one", machines: { mini: { clone: "~/project", worktrees: "~/branches" } } },
  ] };
  assert.equal(repoForFolder("mini", "~/project/src"), "sample/one");
  assert.equal(repoForFolder("mini", "~/branches/fix"), "sample/one");
  assert.equal(repoForFolder("other", "~/project/src"), null);
});
