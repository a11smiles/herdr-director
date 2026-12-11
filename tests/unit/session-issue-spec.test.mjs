import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, beforeEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S, loadSpec, specOf } = await import("../../mods/director/lib/store.js");
beforeEach(() => { S.specs = {}; });
afterEach(() => { delete globalThis.__exec; });

test("an issue session reads its written requirements from its own repository", async () => {
  const calls = [];
  globalThis.__exec = async (program, args) => {
    calls.push([program, ...args]);
    return { code: 0, stdout: JSON.stringify({ title: args[4], body: "The written criterion", labels: [], state: "OPEN" }) };
  };
  for (const repo of ["org/glory", "org/multipli"]) await loadSpec(repo, 413);
  assert.deepEqual(calls.map(args => args.slice(0, 6)), [
    ["gh", "issue", "view", "413", "-R", "org/glory"],
    ["gh", "issue", "view", "413", "-R", "org/multipli"],
  ]);
  assert.equal(specOf("org/glory", 413).body, "The written criterion");
  assert.equal(specOf("org/multipli", 413).title, "org/multipli");
  assert.equal(specOf("org/glory", 414), null);
});

test("reopening the same session uses the cached issue until the spec refresh is due", async () => {
  let requests = 0;
  globalThis.__exec = async () => ({ code: 0, stdout: JSON.stringify({ body: String(++requests) }) });
  await loadSpec("org/glory", 413);
  await loadSpec("org/glory", 413);
  assert.equal(specOf("org/glory", 413).body, "1");
  S.specs["org/glory#413"].at = 0;
  await loadSpec("org/glory", 413);
  assert.equal(specOf("org/glory", 413).body, "2");
});

test("an unavailable issue exposes the tracker diagnostic to its session", async () => {
  globalThis.__exec = async () => ({ code: 1, stderr: "Issue unavailable" });
  await loadSpec("org/glory", 413);
  assert.equal(specOf("org/glory", 413).error, "Issue unavailable");
  assert.equal(specOf("org/glory", 413).loading, undefined);
});
