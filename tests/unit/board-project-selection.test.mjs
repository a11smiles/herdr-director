import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S } = await import("../../mods/director/lib/store.js");
const { setPick } = await import("../../mods/director/lib/nav.js");
const { selectedProject } = await import("../../mods/director/views/board.js");

test("switching the board switches its items and error to the selected project", () => {
  const projects = [1, 2].map((number) => ({ repo: "org/project" + number, project: { owner: "org", number } }));
  S.config = { projects };
  S.projects = { "org/1": { items: [1] } };
  S.projectErrors = { "org/2": "unavailable" };
  setPick("board.project", "org/2");
  assert.deepEqual(selectedProject("board.project"), { conf: projects[1], data: null, error: "unavailable" });
  setPick("board.project", "org/1");
  assert.deepEqual(selectedProject("board.project"), { conf: projects[0], data: S.projects["org/1"], error: undefined });
});

test("a stale board selection falls back to the first configured repository and skips templates", () => {
  const template = { repo: "OWNER/REPOSITORY", project: { owner: "OWNER", number: 1 } };
  const actual = { repo: "org/project", project: { owner: "org", number: 3 } };
  S.config = { projects: [template, actual] };
  setPick("board.project", "org/removed");
  assert.equal(selectedProject("board.project").conf, actual);
  S.config = { projects: [template] };
  assert.deepEqual(selectedProject("board.project"), { conf: null, data: null, error: null });
});
