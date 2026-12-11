import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S, loadConfig, resumeArgv } = await import("../../mods/director/lib/store.js");

test("a Copilot session using a Claude model resumes in Copilot", () => {
  assert.deepEqual(resumeArgv({ harness:"copilot", argv:["copilot","--model","claude-opus"], session:"saved" }),
    ["copilot", "--resume", "saved"]);
});

test("saved sessions resume by their own identifier in all three harnesses", () => {
  for (const [app, expected] of [["claude-code",["claude","--resume"]], ["codex",["codex","resume"]],
                                ["github-copilot",["copilot","--resume"]]]) {
    assert.deepEqual(resumeArgv({ app, session:"saved" }), [...expected, "saved"]);
  }
});

test("history without a session identifier uses that harness's explicitly configured continuation command", async (t) => {
  const before = S.config;
  t.after(() => { S.config = before; delete globalThis.__read; });
  const resume = { "claude-code":["claude","custom"], "github-copilot":["copilot","-i","resume"] };
  globalThis.__read = async () => JSON.stringify({ resume });
  await loadConfig();
  const history = { app:"github-copilot", argv:["copilot","--model","claude-opus"] };
  assert.deepEqual(resumeArgv(history), ["copilot","-i","resume"]);
  assert.deepEqual(resumeArgv({ app:"claude-code" }), ["claude","custom"]);
  resume.copilot = ["copilot","canonical"];
  await loadConfig();
  assert.deepEqual(resumeArgv(history), ["copilot","canonical"]);
  delete resume.copilot;
  delete resume["github-copilot"];
  await loadConfig();
  assert.deepEqual(resumeArgv(history), ["copilot","--continue"]);
});
