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

test("history without a session identifier resumes its identified harness", (t) => {
  const before = S.config;
  t.after(() => { S.config = before; });
  S.config = { resume: { claude:["claude","--continue"], copilot:["copilot","--continue"] } };
  assert.deepEqual(resumeArgv({ app:"github-copilot", argv:["copilot","--model","claude-opus"] }),
    ["copilot","--continue"]);
  S.config = { resume: { claude:["claude","--continue"], "github-copilot":["copilot","-i","resume"] } };
  const history = { app:"github-copilot", argv:["copilot","--model","claude-opus"] };
  assert.deepEqual(resumeArgv(history), ["copilot","-i","resume"]);
  delete S.config.resume["github-copilot"];
  assert.deepEqual(resumeArgv(history), ["copilot","--continue"]);
});
