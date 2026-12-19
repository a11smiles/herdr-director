import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { currentMode, currentView, go, openRepos, openSession, setMode } from "../../mods/director/lib/nav.js";
import { T } from "./stubs/stub-herdr.mjs";

beforeEach(() => {
  T.commands = [];
  T.shared = new Map();
  delete T.overlay;
});

test("moving from the full-width control panel to an issue session restores its navigation", () => {
  assert.equal(currentView(), "dashboard");
  go("control");
  assert.deepEqual(T.commands.at(-1), ["layout.hide", { id: "nav" }]);
  openSession("issue-413", "changes");
  assert.equal(currentView(), "sessions");
  assert.equal(currentMode(), "changes");
  assert.deepEqual(T.commands.slice(2), [
    ["space.select", { id: "issue-413" }],
    ["layout.select", { stack: "content", child: "sessions" }],
    ["layout.show", { id: "nav" }],
    ["layout.select", { stack: "session-body", child: "changes" }],
  ]);
});

test("clearing the session panel makes Agents both visible and selected", () => {
  setMode("changes");
  setMode("");
  assert.deepEqual(T.commands.at(-1), ["layout.select", { stack: "session-body", child: "agents" }]);
  assert.equal(currentMode(), "agents");
});

test("the repository dialog opens for the selected project on the selected machine", () => {
  const start = { step: "project", repo: "example/glory", machine: "worker" };
  openRepos(start);
  assert.equal(T.overlay.kind, "dialog");
  assert.equal(T.overlay.mod, "director");
  assert.deepEqual(T.overlay.props, { view: "repos", start });
});

test("ROI and Compliance keep the navigation panel: it holds their project pane", () => {
  go("control");
  for (const view of ["roi", "compliance", "board", "pm"]) {
    go(view);
    assert.deepEqual(T.commands.slice(-2), [["layout.select", { stack: "content", child: view }], ["layout.show", { id: "nav" }]], view);
  }
});
