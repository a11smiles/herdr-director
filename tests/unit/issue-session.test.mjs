import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { register } from "node:module";
import test from "node:test";
import { fileURLToPath } from "node:url";

register("../render/hooks.mjs", import.meta.url);
const { sessionData } = await import("../render/stubs/herdr.mjs");
const { sessionList, workSessions } = await import("../../mods/director/lib/store.js");
const { agentTabs } = await import("../../mods/director/views/session.js");
const { walk } = await import("../render/el.mjs");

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

test("the broker's Director-parented QA launch immediately appears under the issue", () => {
  const kit = fileURLToPath(new URL("../../.process", import.meta.url));
  const plan = JSON.parse(execFileSync("python3", ["-IB", "-c", [
    "import json, sys",
    "sys.path.insert(0, sys.argv[1])",
    "from runtime.herdr import helper",
    "print(json.dumps(helper('t1','qa-analyst-413','/work','a'*64,['worker'],project='example/glory',issue=413,role='qa-analyst')))",
  ].join("\n"), kit], { encoding: "utf8" }));
  const labels = Object.fromEntries(plan.flatMap((arg, i) => arg === "--label" ? [plan[i + 1].split("=")] : []));
  const issueSpace = "local/" + labels["herdr.space"];
  sessionData.spaces = [{ id: "local/director", name: "Director" }, { id: issueSpace, name: "#413" }];
  sessionData.agents = [{ space: "local/director", address: "t1" }];
  sessionData.terminals = [{
    address: "t2", name: plan[plan.indexOf("--name") + 1], parent: plan[plan.indexOf("--parent") + 1],
    labels, state: "live",
  }];
  const visible = workSessions();
  assert.deepEqual(visible.map((session) => session.id), ["local/director", issueSpace]);
  assert.deepEqual(visible[0].kids, []);
  assert.deepEqual(visible[1].kids.map((worker) => worker.name), ["qa-analyst-413"]);
});

test("clicking an issue worker opens its assigned Herdr tab", () => {
  sessionData.spaces = [{ id: "local/s1", active: true }];
  sessionData.agents = [];
  sessionData.terminals = [{
    address: "t2", name: "qa-analyst-413", parent: "t1", state: "live",
    labels: { "process.action": "a".repeat(64), "herdr.space": "s1", "herdr.tab": "agent-qa-413" },
  }];
  sessionData.commands = [];
  let worker;
  walk(agentTabs.render(), (element) => { if (element.id === "at-t2") worker = element; });
  assert.ok(worker?.kids.includes("qa-analyst-413"));
  const [, [click]] = worker.calls.find(([name]) => name === "on_click");
  click();
  assert.deepEqual(sessionData.commands, [["pane.focus", { terminal: "t2" }]]);
});
