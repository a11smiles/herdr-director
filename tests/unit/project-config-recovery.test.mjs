import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, beforeEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S, loadConfig } = await import("../../mods/director/lib/store.js");
const original = JSON.stringify({ repos: [{ repo: "org/glory", project: { owner: "org", number: 1 } }] });
let contents;

beforeEach(async () => {
  Object.assign(S, { config: null, configText: null, configError: null });
  contents = original;
  globalThis.__read = async path => path.endsWith("/director/config.json") ? contents : null;
  await loadConfig();
});
afterEach(() => { delete globalThis.__read; });

test("restoring the same settings after a missing file restores the project list", async () => {
  contents = null;
  await loadConfig();
  assert.equal(S.configError, "missing");
  contents = original;
  await loadConfig();
  assert.equal(S.configError, null);
  assert.deepEqual(S.config.projects, [{ repo: "org/glory", project: { owner: "org", number: 1 } }]);
});

test("restoring the last valid settings clears a parse error", async () => {
  contents = "{";
  await loadConfig();
  assert.ok(S.configError);
  contents = original;
  await loadConfig();
  assert.equal(S.configError, null);
});
