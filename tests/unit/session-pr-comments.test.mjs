import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, beforeEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { sessionData } = await import("../render/stubs/herdr.mjs");
const { S, activeSession, loadPr } = await import("../../mods/director/lib/store.js");
const { pr } = await import("../../mods/director/views/session.js");
const { walk } = await import("../render/el.mjs");

beforeEach(() => {
  S.prs = {};
  S.repoOf = { "host/s1": { repo: "org/glory" } };
  sessionData.spaces = [{ id: "host/s1", name: "413", active: true, branch: "task/413-work" }];
  sessionData.terminals = [];
  sessionData.agents = [];
});
afterEach(() => { delete globalThis.__exec; });

async function displayedText(comments) {
  globalThis.__exec = async (_, args) => args[0] === "pr"
    ? { code: 0, stdout: JSON.stringify({ number: 440, state: "OPEN", title: "Task 413", headRefName: "task/413-work" }) }
    : comments;
  await loadPr(activeSession());
  const text = [];
  walk(pr.render({}), node => text.push(...node.kids.filter(k => typeof k === "string")));
  return text;
}

test("the PR view distinguishes unavailable review comments from an empty review", async () => {
  const text = await displayedText({ code: 1, stderr: "review comments unavailable" });
  assert.ok(text.includes("Task 413"));
  assert.ok(text.some(value => value.includes("review comments unavailable")));
  assert.ok(!text.includes("No review comments yet."));
});

test("the PR view shows the empty state after GitHub confirms there are zero review comments", async () => {
  assert.ok((await displayedText({ code: 0, stdout: "[]" })).includes("No review comments yet."));
});
