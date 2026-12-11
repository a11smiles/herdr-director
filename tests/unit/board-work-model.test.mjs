import assert from "node:assert/strict";
import test from "node:test";
import { buildWanted, model } from "../../mods/director/lib/models.js";
import { S } from "./stubs/stub-store.mjs";

function board(key, items) {
  S.projects ??= {};
  S.deps ??= {};
  S.mergedPRs ??= {};
  S.projects[key] = { repoName: key, fetchedAt: 1, items };
  model("board", key);
  buildWanted();
  return model("board", key);
}

function task(number, status, iteration) {
  return { number, status, iteration, type: "Task", state: "OPEN" };
}

test("each project's board contains its own tasks sorted within their tracker status", () => {
  board("org:other", [task(30, "Planned")]);
  const result = board("org:glory", [
    task(42, "Planned"), task(39, "Not Ready"), task(41, "Planned"),
    { ...task(44, "Asked"), type: "Question" },
  ]);
  assert.equal(result.count, 3);
  assert.deepEqual(result.byStatus.Planned.map((item) => item.number), [41, 42]);
  assert.deepEqual(result.byStatus["Not Ready"].map((item) => item.number), [39]);
  assert.equal(result.byStatus.Asked, undefined);
});

test("a previous iteration stays visible until its last open work item is finished", () => {
  const done = { title: "Previous complete", startDate: "2020-01-01", duration: 7 };
  const open = { title: "Previous unfinished", startDate: "2020-02-01", duration: 7 };
  const result = board("org:history", [
    { ...task(1, "Planned", done), state: "CLOSED" }, task(2, "Done", done),
    task(3, "Planned", open), task(4, "Done", open),
  ]);
  assert.deepEqual(result.menu.map(({ iter, open, total }) => [iter.title, open, total]),
    [["Previous unfinished", 1, 2]]);
});
