import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { A } = await import("../../mods/director/lib/automations.js");
const { autoGlyph, autoStatus } = await import("../../mods/director/views/automations.js");

test("a train running after a failed attempt shows Running in the list and detail view", () => {
  const train = { id: "train", repo: "org/repo", active: true };
  A.runs.train = [{ id: "new", state: "live" }, { id: "old", state: "failed" }];
  assert.equal(autoGlyph(train), "working");
  assert.deepEqual(autoStatus(train), ["Running", "GREEN"]);
});
