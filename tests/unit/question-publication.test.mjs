import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { answerQuestion } = await import("../../mods/director/lib/store.js");
afterEach(() => { delete globalThis.__exec; });

function question() {
  const item = { number: 42, repo: "org/glory", itemId: "item", status: "Asked" };
  item.project = { id: "board", status: { id: "status", options: [{ name: "Answered", id: "answered" }] }, items: [item] };
  return item;
}

test("publishing the owner's answer records it on the issue before moving the board item to Answered", async () => {
  const item = question();
  const commands = [];
  globalThis.__exec = async (program, args) => {
    commands.push([program, args]);
    return { code: 0, stdout: JSON.stringify({ data: { updateProjectV2ItemFieldValue: { projectV2Item: { id: item.itemId } } } }) };
  };
  await answerQuestion(item, "East US 2 only");
  assert.deepEqual(commands[0], ["gh", ["issue", "comment", "42", "-R", "org/glory", "--body", "East US 2 only"]]);
  assert.equal(commands.length, 2);
  assert.deepEqual(commands[1][1].slice(-8), ["-f", "p=board", "-f", "i=item", "-f", "f=status", "-f", "o=answered"]);
  assert.equal(item.status, "Answered");
});

test("a rejected answer comment keeps the question open without sending a board update", async () => {
  const item = question();
  const commands = [];
  globalThis.__exec = async (_, args) => {
    commands.push(args[0]);
    return { code: 1, stderr: "comment rejected" };
  };
  await assert.rejects(answerQuestion(item, "East US 2 only"), /comment rejected/);
  assert.deepEqual(commands, ["issue"]);
  assert.equal(item.status, "Asked");
});

test("a failed board update is surfaced and preserves the displayed question status", async () => {
  const item = question();
  globalThis.__exec = async (_, args) => args[0] === "issue"
    ? { code: 0, stdout: "comment published" }
    : { code: 0, stdout: JSON.stringify({ errors: [{ message: "board update rejected" }] }) };
  await assert.rejects(answerQuestion(item, "East US 2 only"), /board update rejected/);
  assert.equal(item.status, "Asked");
});
