import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { answerOptions, S } = await import("../../mods/director/lib/store.js");

test("a waiting terminal can only be answered with choices from its own screen", () => {
  S.reqScreen = { t1: "1. Yes\n2. No" };
  assert.deepEqual(answerOptions({ address: "t2" }), []);
});

test("Cancel sends Escape when the screen offers Escape and has no rejection choice", () => {
  S.reqScreen = { t1: "1. Continue\n2. Inspect\nEsc to cancel" };
  assert.deepEqual(answerOptions({ address: "t1" }).at(-1),
    { id: "cancel", label: "Cancel", keys: ["esc"], kind: "danger" });
});

test("an explicit rejection is preserved as the only negative choice", () => {
  S.reqScreen = { t1: "1. Yes\n2. No\nEsc to cancel" };
  const options = answerOptions({ address: "t1" });
  assert.deepEqual(options.map(({ label, keys, kind }) => [label, keys, kind]), [
    ["Yes", ["1"], "primary"], ["No", ["2"], "danger"],
  ]);
});
