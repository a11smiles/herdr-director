// The agent total: one count (agents plus live child terminals, plain terminals out) shared by the status bar and the dashboard tile.
import { test } from "node:test";
import assert from "node:assert/strict";
import { H, store, draw, textOf } from "./views-harness.mjs";
import { fixture } from "./views-fixture.mjs";
const { status } = await import("../../mods/director/views/chrome.js");
const { dashboard } = await import("../../mods/director/views/dashboard.js");

const space = (id) => ({ id, name: id, branch: null, folder: `/tmp/${id}`, machine: null, status: "working", tabs: [] });
const agent = (address, sp) => ({ address, space: sp, pane_name: "claude", program: { name: "claude", key: "claude", agent: true }, status: "working" });
const kid = (address, parent, sp) => ({ address, state: "live", parent, name: "helper", program: { name: "node" }, labels: { "herdr.space": sp, "process.action": "x", "herdr.tab": "tab1" } });

test("a session with one agent and one kid counts two; a plain terminal counts nothing", () => {
  fixture("full");
  H.sessionData.spaces = [space("a"), space("plain")];
  H.sessionData.agents = [agent("t1", "a")];
  H.sessionData.terminals = [{ address: "t1", state: "live", name: "claude", program: { name: "claude" }, labels: {} }, kid("t2", "t1", "a")];
  assert.equal(store.workSessions().length, 1);
  assert.equal(store.participantCount(), 2);
  assert.equal(store.participantCount([]), 0);
});

test("the status bar and the dashboard tile show the same total, singular and plural", () => {
  fixture("full");
  H.sessionData.spaces = [space("a")];
  H.sessionData.agents = [agent("t1", "a")];
  H.sessionData.terminals = [];
  assert.match(textOf(draw(status).tree), /1 session · 1 agent(?! ?s)/);
  H.sessionData.terminals = [kid("t2", "t1", "a")];
  H.sessionData.spaces = [space("a"), space("b")];
  H.sessionData.agents = [agent("t1", "a"), agent("t3", "b")];
  assert.match(textOf(draw(status).tree), /2 sessions · 3 agents/);
  const tile = textOf(draw(dashboard).tree);
  assert.match(tile, /AGENTS \| 3 \|/);
});
