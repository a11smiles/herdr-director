import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { inspectFolder } = await import("../../mods/director/lib/store.js");
afterEach(() => { delete globalThis.__exec; });

test("an unavailable machine reports an error while inspecting its checkout", async () => {
  globalThis.__exec = async () => ({ code: 1, stderr: "machine unavailable", stdout: "" });
  await assert.rejects(inspectFolder("remote", "/project", "org/glory"), /machine unavailable/);
});

test("a confirmed missing checkout is offered for cloning", async () => {
  globalThis.__exec = async () => ({ code: 0, stdout: "missing\n" });
  assert.deepEqual(await inspectFolder("remote", "/project", "org/glory"), { state: "missing" });
});

test("an existing SSH clone identifies the registered repository on the selected machine", async () => {
  globalThis.__exec = async (_cmd, _args, options) => {
    assert.equal(options.on, "remote");
    return { code: 0, stdout: "git git@github.com:Org/Glory.git\n" };
  };
  assert.deepEqual(await inspectFolder("remote", "/project", "org/glory"),
    { state:"clone", remote:"git@github.com:Org/Glory.git", matches:true });
});
