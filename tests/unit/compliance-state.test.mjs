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
  } }], projects: [{ repo, project: { owner: "org", number: 1 } }] };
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

test("Compliance reads only the picked project's clone: a repository with no project is never read, and another pick replaces what is held", async () => {
  const { setShared } = await import("../render/stubs/herdr.mjs");
  const clone = (name) => ({ machines: { "": { clone: `/local/${name}` } } });
  S.config = { repos: [{ repo: "org/multipli", ...clone("multipli") }, { repo: "me/herdr-director", ...clone("herdr-director") }, { repo: "me/glory", ...clone("glory") }],
    projects: [{ repo: "org/multipli", project: { owner: "org", number: 4 } }, { repo: "me/glory", project: { owner: "me", number: 2 } }] };
  globalThis.__machines = [{ name: null }];
  const reads = [];
  globalThis.__exec = async (_, args) => {
    if (args.includes("rev-parse")) return { code: 0 };
    reads.push(args[1]);
    return { code: 0, stdout: [args[1].padEnd(40, "0"), new Date().toISOString(), "author", "work", ""].join("\x1f") + "\x1e" };
  };
  const jobs = [];
  const tick = async () => { for (let i = 0; i < 3; i++) { complianceTick({ spawn: (job) => jobs.push(job) }); for (const job of jobs.splice(0)) await job(); } };
  wantCompliance();
  setShared("director.compliance.project", "org/4");
  await tick();
  assert.deepEqual(reads, ["/local/multipli"]);
  assert.deepEqual(Object.keys(C.commits), ["org/multipli"]);
  assert.equal(complianceModel().repo, "org/multipli");
  assert.deepEqual(complianceModel().commits.repos.map((r) => r.repo), ["org/multipli"]);
  setShared("director.compliance.project", "me/2");
  assert.equal(complianceModel(), null, "multipli's model is not shown as glory's while glory's is built");
  await tick();
  assert.deepEqual(reads, ["/local/multipli", "/local/glory"], "read at once on a new pick, and never the repository with no project");
  assert.deepEqual(Object.keys(C.commits), ["me/glory"], "the last pick's commits are let go");
  assert.equal(complianceModel().repo, "me/glory");
  S.config = { ...S.config, projects: [] };
  await tick();
  assert.equal(complianceModel(), null);
  assert.deepEqual(C.commits, {});
});
