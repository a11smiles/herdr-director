import assert from "node:assert/strict";
import { register } from "node:module";
import { beforeEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { sessionData } = await import("../render/stubs/herdr.mjs");
const { jumpResults } = await import("../../mods/director/lib/jump.js");
const { S, cfg } = await import("../../mods/director/lib/store.js");
const { currentView, pick, setPick } = await import("../../mods/director/lib/nav.js");

beforeEach(() => {
  sessionData.spaces = [];
  sessionData.agents = [];
  sessionData.terminals = [];
  sessionData.commands = [];
  S.projects = {};
  S.config = null;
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

test("jump to a task on another board selects its project and clears filters that hide the task", () => {
  S.config = { ...cfg(), projects: [{ project: { owner: "org", number: 12 } }] };
  S.projects["org/12"] = { items: [{ repo: "org/glory", number: 413, title: "Color", type: "Task" }] };
  setPick("board.project", "org/34");
  setPick("board.iter", "MVP2");
  setPick("board.type", "Bug");
  const [task] = jumpResults("color");
  task.open();
  assert.equal(currentView(), "board");
  assert.equal(pick("board.project"), "org/12");
  assert.equal(pick("board.iter"), "all");
  assert.equal(pick("board.type"), "all");
  assert.equal(pick("board.card"), "org/glory#413");
});

const { fuzzyScore } = await import("../../mods/director/lib/jump.js");

test("fuzzyScore ranks a word-start substring over a mid-word one, scattered letters lowest, and 0 for no match", () => {
  const wordStart = fuzzyScore("col", "Pick a color");
  const midWord = fuzzyScore("lor", "Pick a color");
  const scattered = fuzzyScore("pcr", "Pick a color");
  assert.ok(wordStart > midWord && midWord > scattered && scattered > 0);
  assert.equal(fuzzyScore("zzz", "Pick a color"), 0);
  assert.equal(fuzzyScore("pickz", "Pick a color"), 0, "letters must all be found in order");
});

test("a query shorter than the minimum finds nothing", () => {
  S.projects = { glory: { items: [{ repo: "org/glory", number: 1, title: "Color", type: "Task" }] } };
  assert.deepEqual(jumpResults("co"), []);
});

test("machines are found by name, an unavailable one says so, and issues rank before machines", () => {
  globalThis.__machines = [{ name: "alpha-box", layout: "unavailable" }, { name: "beta-box", layout: "ready" }];
  try {
    S.projects = { glory: { items: [{ repo: "org/glory", number: 9, title: "box", type: "Task", status: "Todo", iteration: { title: "It 1" } }] } };
    const hits = jumpResults("box");
    const found = hits.filter((h) => h.kind === "Machine");
    assert.equal(found.length, 2);
    assert.equal(found.find((h) => h.key === "m:alpha-box").sub, "unavailable");
    assert.ok(hits.findIndex((h) => h.kind === "Issue") < hits.findIndex((h) => h.kind === "Machine"));
    assert.match(hits.find((h) => h.kind === "Issue").sub, /Todo · It 1/);
    found[0].open();
    assert.equal(currentView(), "machines");
  } finally {
    delete globalThis.__machines;
  }
});
