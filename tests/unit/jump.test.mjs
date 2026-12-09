import assert from "node:assert/strict";
import { register } from "node:module";
import { beforeEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { sessionData } = await import("../render/stubs/herdr.mjs");
const { jumpResults } = await import("../../mods/director/lib/jump.js");
const { S } = await import("../../mods/director/lib/store.js");
const { currentView, pick } = await import("../../mods/director/lib/nav.js");

beforeEach(() => {
  sessionData.spaces = [];
  sessionData.agents = [];
  sessionData.terminals = [];
  sessionData.commands = [];
  S.projects = {};
  S.repoOf = {};
});

test("jump to an active issue opens its existing session once and preserves the other project's issue", () => {
  const item = (repo) => ({ repo, number: 413, title: "Color", type: "Task" });
  S.projects = { glory: { items: [item("org/glory")] }, multipli: { items: [item("org/multipli")] } };
  S.repoOf = { "host/s1": { repo: "org/glory" } };
  sessionData.spaces = [{ id: "host/s1", branch: "task/413-color", name: "Color" }];
  const hits = jumpResults("413");
  assert.deepEqual(hits.map(hit => hit.key).sort(), ["i:org/multipli#413", "s:host/s1"]);
  hits.find(hit => hit.kind === "Session").open();
  assert.deepEqual(sessionData.commands[0], ["space.select", { id: "host/s1" }]);
  assert.equal(currentView(), "sessions");
});

test("jump to a backlog question opens that question for the owner", () => {
  S.projects = { glory: { items: [{ repo: "org/glory", number: 72, title: "Which color?", type: "Question" }] } };
  const hits = jumpResults("  WHICH ");
  assert.equal(hits.length, 1);
  hits[0].open();
  assert.equal(currentView(), "questions");
  assert.equal(pick("q.sel"), "org/glory#72");
});
