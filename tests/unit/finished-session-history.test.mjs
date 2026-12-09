import assert from "node:assert/strict";
import { register } from "node:module";
import { beforeEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { sessionData } = await import("../render/stubs/herdr.mjs");
const { S, historyList } = await import("../../mods/director/lib/store.js");

const archived = { id: "t1-100", address: "t1", started: 100, ended: 1100, name: "architect-413" };
const terminal = { address: "t1", state: "finished", started_ms: 100, finished_ms: 1100, program: { agent: true } };
beforeEach(() => { S.history = [archived]; sessionData.terminals = []; });

test("history keeps both sessions when Herdr reuses an address after the first agent exits", () => {
  sessionData.terminals = [{ ...terminal, name: "qa-analyst-415", started_ms: 2000, finished_ms: 3000 }];
  assert.deepEqual(historyList().map(row => row.name), ["qa-analyst-415", "architect-413"]);
});

test("history shows one entry when Herdr and Director record the same completed session", () => {
  sessionData.terminals = [terminal];
  assert.deepEqual(historyList(), [archived]);
});

test("history leaves live agents and scheduled jobs in their owning views", () => {
  sessionData.terminals = [{ ...terminal, state: "live", address: "t2" },
    { ...terminal, labels: { "director.automation": "train-promotion" }, address: "t3" }];
  assert.deepEqual(historyList(), [archived]);
});
