import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { C, complianceModel, complianceTick, wantCompliance } = await import("../../mods/director/lib/compliance-state.js");
const { S } = await import("../../mods/director/lib/store.js");

test("opening Compliance reads each available clone once and keeps the commit's attribution across machines", async () => {
  const repo = "org/glory";
  S.config = { repos: [{ repo, machines: {
    "": { clone: "/local/glory" }, remote: { clone: "/remote/glory" }, offline: { clone: "/offline/glory" },
  } }] };
  globalThis.__machines = [{ name: null }, { name: "remote" }, { name: "offline", layout: "unavailable" }];
  const reads = [];
  globalThis.__exec = async (_, args, options) => {
    if (args.includes("rev-parse")) return { code: options.on ? 1 : 0 };
    reads.push([args[1], args.at(-1)]);
    const note = options.on ? JSON.stringify({ agent: { role: "developer" } }) : "";
    return { code: 0, stdout: ["a".repeat(40), new Date().toISOString(), "author", "work", note].join("\x1f")+"\x1e" };
  };
  const jobs = [];
  const context = { spawn: job => jobs.push(job) };
  const tick = async () => {
    complianceTick(context);
    for (const job of jobs.splice(0)) await job();
  };
  await tick();
  assert.deepEqual(reads, []);
  wantCompliance();
  await tick();
  await tick();
  assert.deepEqual(reads, [["/local/glory", "origin/HEAD"], ["/remote/glory", "HEAD"]]);
  assert.equal(C.commits[repo].list.length, 1);
  assert.equal(C.commits[repo].list[0].note.role, "developer");
  assert.ok(complianceModel());
});
