import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S, resumeArgv } = await import("../../mods/director/lib/store.js");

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

test("history without a session identifier uses the configured harness fallback", () => {
  S.config = { resume: { claude:["claude","--continue"], copilot:["copilot","--continue"] } };
  assert.deepEqual(resumeArgv({ app:"github-copilot", argv:["copilot","--model","claude-opus"] }),
    ["copilot","--continue"]);
});
