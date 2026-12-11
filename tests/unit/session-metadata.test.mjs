import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { sessionMeta } = await import("../../mods/director/lib/store.js");

test("a session with a QA worker tab shows its harness before its primary agent appears", () => {
  const session = { machine: "machine-a", agents: [], kids: [{ program: { name: "Codex" } }] };
  assert.equal(sessionMeta(session), "Codex · machine-a · 1 agent");
});

test("a session lists each active harness once while counting all participating agents", () => {
  const claude = { program: { name: "Claude" } };
  const codex = { program: { name: "Codex" } };
  const session = { machine: "machine-a", agents: [claude], kids: [codex, claude] };
  assert.equal(sessionMeta(session), "Claude, Codex · machine-a · 3 agents");
});
