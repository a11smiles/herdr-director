// lib/status.js: status names compare without regard to case or surrounding whitespace, and what is shown is the project's spelling.
import assert from "node:assert/strict";
import test from "node:test";
import { statusKey, sameStatus, statusIn, statusIndex, statusSet, optionNamed, ownNames, countFor, firstAt } from "../../mods/director/lib/status.js";

test("two names are the same status whatever their case or stray spaces; a missing one matches nothing", () => {
  assert.equal(statusKey("  In Progress "), "in progress");
  assert.equal(sameStatus("In progress", "In Progress"), true);
  assert.equal(sameStatus(" done", "DONE "), true);
  assert.equal(sameStatus("Done", "Done now"), false);
  assert.equal(sameStatus(null, null), false);
  assert.equal(sameStatus("", ""), false);
  assert.equal(sameStatus(undefined, "Done"), false);
});

test("lists and sets find a name by its comparison form", () => {
  const list = ["Todo", "In Progress", "Done"];
  assert.equal(statusIn(list, " in progress"), true);
  assert.equal(statusIn(list, "Blocked"), false);
  assert.equal(statusIn(undefined, "Done"), false);
  assert.equal(statusIndex(list, "DONE"), 2);
  assert.equal(statusIndex(list, "x"), -1);
  const set = statusSet(list);
  assert.equal(set.has("TODO "), true);
  assert.equal(set.has(null), false);
});

test("the configured names that a project has come back in the project's own spelling, once each", () => {
  const options = [{ name: "todo" }, { name: "In progress" }, { name: "DONE" }];
  assert.deepEqual(optionNamed(options, "In Progress"), options[1]);
  assert.equal(optionNamed(options, "Blocked"), null);
  assert.deepEqual(ownNames(["Todo", "In Progress", "in progress", "Blocked", "Done"], options), ["todo", "In progress", "DONE"]);
  assert.deepEqual(ownNames(undefined, options), []);
});

test("snapshot counts and first-seen times are read under any spelling of the status", () => {
  assert.equal(countFor({ "In progress": 2, "in Progress ": 1, Done: 5 }, "In Progress"), 3);
  assert.equal(countFor({ Done: 5 }, "In Progress"), undefined);
  assert.equal(firstAt({ "In progress": 30, "IN PROGRESS": 20 }, "In Progress"), 20);
  assert.equal(firstAt({}, "In Progress"), null);
});
