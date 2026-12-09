import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { sessionData } = await import("../render/stubs/herdr.mjs");
const { walk } = await import("../render/el.mjs");
const { plan, sessionBar } = await import("../../mods/director/views/session.js");

function selectIssue() {
  sessionData.spaces = [{ id: "local/one", active: true }, { id: "local/two" }];
  sessionData.agents = [];
  sessionData.terminals = [
    { address: "t11", name: "application-architect-11", state: "live", parent: "t1",
      labels: { "herdr.space": "one", "herdr.tab": "architect-11", "process.action": "a".repeat(64) },
      records: { "plan/10": { state: "working", title: "Publish result" }, "plan/2": { state: "done", title: "Read criteria" } } },
    { address: "t12", name: "application-architect-12", state: "live", parent: "t1",
      labels: { "herdr.space": "two", "herdr.tab": "architect-12", "process.action": "b".repeat(64) },
      records: { "plan/1": { state: "done", title: "Other issue" } } },
  ];
}

test("the session plan lists only its own worker steps in numeric order", () => {
  selectIssue();
  const text = [];
  walk(plan.render(), (element) => text.push(...element.kids.filter((value) => typeof value === "string")));
  assert.ok(text.includes("Read criteria"));
  assert.ok(text.indexOf("Publish result") > text.indexOf("Read criteria"));
  assert.equal(text.includes("Other issue"), false);
});

test("the session bar shows the selected issue's completed and total steps", () => {
  selectIssue();
  const text = [];
  walk(sessionBar.render(), (element) => text.push(...element.kids.filter((value) => typeof value === "string")));
  assert.ok(text.includes("1/2"));
});
