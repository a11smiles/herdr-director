import assert from "node:assert/strict";
import { register } from "node:module";
import { beforeEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S, identityArgv } = await import("../../mods/director/lib/store.js");

beforeEach(() => {
  S.config = {
    repos: [{ repo: "org/first", identity: "team" }, { repo: "org/second" }],
    identities: [{ key: "team", configDir: "/accounts/team" }],
  };
});

test("the selected project applies its configured identity to Claude", async () => {
  assert.deepEqual(await identityArgv(["claude"], "claude", "org/first", null),
    ["env", "CLAUDE_CONFIG_DIR=/accounts/team", "DIRECTOR_IDENTITY=team", "claude"]);
});

test("a project without an identity starts with the default Claude account", async () => {
  assert.deepEqual(await identityArgv(["claude"], "claude", "org/second", null), ["claude"]);
});

test("a project's Claude identity leaves its Codex command intact", async () => {
  assert.deepEqual(await identityArgv(["codex", "exec"], "codex", "org/first", null), ["codex", "exec"]);
});
