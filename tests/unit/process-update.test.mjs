import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { processInstructions } from "../../mods/director/lib/process-update.js";
import { T } from "./stubs/stub-herdr.mjs";

afterEach(() => { delete T.exec; });

test("Update installs the bundle on the selected machine before applying agent instructions", async () => {
  const calls = [];
  T.exec = async (_program, args, options) => {
    calls.push([options.on, args.at(-1)]);
    return { code: 0, stdout: "verified-release\n" };
  };
  const result = await processInstructions("workstation", "install", async (machine, action) => {
    calls.push([machine, action, "instructions"]);
    return { claude: "yes", codex: "yes", copilot: "yes" };
  });
  assert.deepEqual(calls, [["workstation", "install"], ["workstation", "install", "instructions"]]);
  assert.deepEqual(result, { claude: "yes", codex: "yes", copilot: "yes", runtime: "verified-release" });
});

test("a rejected process bundle leaves the existing harness instructions in place", async () => {
  T.exec = async () => ({ code: 1, stderr: "untrusted process release\n" });
  await assert.rejects(processInstructions("workstation", "install",
    () => assert.fail("unexpected instruction update")), /untrusted process release/);
});

test("removing harness instructions preserves the shared installation", async () => {
  T.exec = async () => assert.fail("unexpected runtime operation");
  const result = await processInstructions("workstation", "remove", async (machine, action) => {
    assert.deepEqual([machine, action], ["workstation", "remove"]);
    return { codex: "no" };
  });
  assert.deepEqual(result, { codex: "no" });
});
