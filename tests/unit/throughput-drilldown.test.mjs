import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S, findPR } = await import("../../mods/director/lib/store.js");

test("throughput opens the selected repository's merged PR when issue numbers overlap", (t) => {
  const original = S.mergedPRs;
  t.after(() => { S.mergedPRs = original; });
  const first = { repo: "org/first", number: 42, title: "First change" };
  const second = { repo: "org/second", number: 42, title: "Second change" };
  S.mergedPRs = { [first.repo]: [first], [second.repo]: [second] };
  assert.equal(findPR(second.repo, 42), second);
  assert.equal(findPR("org/third", 42), null);
});
