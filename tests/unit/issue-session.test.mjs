import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { sessionData } = await import("../render/stubs/herdr.mjs");
const { sessionList } = await import("../../mods/director/lib/store.js");

test("a worker tab belongs to its issue even before Herdr reports it in agents()", () => {
  sessionData.spaces = [{ id: "local/s1", name: "413" }, { id: "local/s2", name: "415" }];
  sessionData.agents = [{ space: "local/s1", address: "architect" }];
  const terminal = (address, space) => ({
    address, name: address, parent: "architect", state: "live", labels: { "herdr.space": space },
  });
  sessionData.terminals = [
    terminal("qa-analyst-413", "s1"),
    terminal("qa-analyst-415", "s2"),
  ];
  const [issue] = sessionList();
  assert.deepEqual(issue.kids.map((worker) => worker.name), ["qa-analyst-413"]);
  sessionData.agents.push({ space: "local/s1", address: "qa-analyst-413" });
  const [updated] = sessionList();
  assert.equal(updated.agents.filter((worker) => worker.address === "qa-analyst-413").length, 1);
  assert.deepEqual(updated.kids, []);
});
