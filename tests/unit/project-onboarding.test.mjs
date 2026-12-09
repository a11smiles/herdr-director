import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { register } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { installProjectConfig } = await import("../../mods/director/lib/store.js");
let root;
let setupExit;
let schedulerExit;

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "onboard-project-"));
  setupExit = schedulerExit = 0;
  const kit = join(root, ".process/bin");
  const mod = join(root, "herdr/director/bin");
  mkdirSync(kit, { recursive: true });
  mkdirSync(mod, { recursive: true });
  writeFileSync(join(kit, "process"), '#!/bin/sh\nprintf "%s\\n" "$@" >> "$HOME/calls"\necho \'{"configured":true}\'\nexit "$SETUP_EXIT"\n', { mode: 0o700 });
  writeFileSync(join(mod, "director-automation"), '#!/bin/sh\nprintf "%s\\n" "$@" >> "$HOME/calls"\necho "schedule setup" >&2\nexit "$SCHEDULER_EXIT"\n', { mode: 0o700 });
  globalThis.__exec = async (program, args, options) => {
    assert.equal(options.on, "selected-machine");
    const child = spawnSync(program, args, { encoding: "utf8", env: {
      PATH: process.env.PATH, HOME: root, HERDR_APP_HOME: join(root, "herdr"),
      SETUP_EXIT: String(setupExit), SCHEDULER_EXIT: String(schedulerExit),
    } });
    return { code: child.status, stdout: child.stdout, stderr: child.stderr };
  };
});
afterEach(() => { delete globalThis.__exec; rmSync(root, { recursive: true, force: true }); });

function install() { return installProjectConfig("selected-machine", "~/project with spaces", "org/glory"); }
function calls() { return readFileSync(join(root, "calls"), "utf8").trimEnd().split("\n"); }

test("Install initializes the selected checkout and onboards its automations on that machine", async () => {
  assert.deepEqual(await install(), { configured: true });
  const folder = join(root, "project with spaces");
  assert.deepEqual(calls(), ["init-project", "--project", folder, "--repo", "org/glory", "onboard-process", "org/glory", folder]);
});

test("failed project initialization leaves scheduling untouched", async () => {
  setupExit = 1;
  await assert.rejects(install(), /Project setup failed/);
  assert.equal(calls().includes("onboard-process"), false);
});

test("a scheduling failure is reported even when the project initializer succeeds", async () => {
  schedulerExit = 1;
  await assert.rejects(install(), /schedule setup/);
});
