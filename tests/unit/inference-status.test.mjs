import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S } = await import("../../mods/director/lib/store.js");
const { I, refreshInference } = await import("../../mods/director/lib/inference.js");

afterEach(() => {
  delete globalThis.__exec;
  delete globalThis.__machines;
  S.config = null;
  Object.assign(I, { status: {}, busy: {}, last: 0 });
});

test("refresh reads each reachable machine once and marks disconnected machines offline", async () => {
  S.config = { inference: { servers: [{ id: "a" }, { id: "b" }, { id: "c", machine: "mini" }] } };
  globalThis.__machines = [{ name: null, layout: "ready" }, { name: "mini", layout: "unavailable" }];
  const calls = [];
  globalThis.__exec = async (_cmd, args, options) => {
    calls.push([args.at(-1), options.on]);
    return { code: 0, stdout: '{"servers":[{"id":"a"},{"id":"b"}]}', stderr: "" };
  };
  await refreshInference(true);
  assert.deepEqual(calls, [["status", undefined]]);
  assert.deepEqual(I.status[""].servers.map(s => s.id), ["a", "b"]);
  assert.equal(I.status.mini.offline, true);
});

test("a refresh in progress coalesces forced requests and caches its completed result", async () => {
  S.config = { inference: { servers: [{ id: "local" }] } };
  let finish;
  let calls = 0;
  globalThis.__exec = () => {
    calls++;
    return new Promise(resolve => { finish = resolve; });
  };
  const pending = refreshInference(true);
  await refreshInference(true);
  assert.equal(calls, 1);
  finish({ code: 0, stdout: '{"servers":[]}', stderr: "" });
  await pending;
  await refreshInference(false);
  assert.equal(calls, 1);
  assert.equal(I.busy.refresh, false);
});

test("one absent inference helper leaves another machine's fresh status visible", async () => {
  S.config = { inference: { servers: [{ id: "local" }, { id: "other", machine: "mini" }] } };
  globalThis.__machines = [{ name: null, layout: "ready" }, { name: "mini", layout: "ready" }];
  globalThis.__exec = async (_cmd, _args, options) => options.on === "mini"
    ? { code: 127, stderr: "No such file", stdout: "" }
    : { code: 0, stdout: '{"servers":[{"id":"local"}]}', stderr: "" };
  await refreshInference(true);
  assert.match(I.status.mini.error, /Set up helpers/);
  assert.deepEqual(I.status[""].servers, [{ id: "local" }]);
});

test("setting up helpers copies each helper that exists here, skips the missing ones, and reports a copy that fails", async () => {
  const { setUpHelpers } = await import("../../mods/director/lib/inference.js");
  globalThis.__read = async (p) => (p.endsWith("/inference-server") || p.endsWith("/gpu-usage") ? "#!/bin/sh\n" : null);
  const copied = [];
  globalThis.__exec = async (_cmd, args) => {
    if (args[0] === "-c" && args[2] === "copy") { copied.push(args[4]); return { code: 0, stdout: "", stderr: "" }; }
    return { code: 0, stdout: '{"tailscaleIp":"100.0.0.1"}', stderr: "" };
  };
  try {
    assert.deepEqual(await setUpHelpers("mini"), ["inference-server", "gpu-usage"]);
    assert.deepEqual(copied, ["inference-server", "gpu-usage"]);
    globalThis.__exec = async () => ({ code: 1, stdout: "", stderr: "no space" });
    await assert.rejects(setUpHelpers("mini"), /couldn't copy inference-server: no space/);
  } finally { delete globalThis.__read; }
});

test("sharing endpoints writes each reachable machine's file for the servers whose address and key are known", async () => {
  const { shareEndpoints } = await import("../../mods/director/lib/inference.js");
  S.config = { inference: { servers: [{ id: "up", port: 9000 }, { id: "nokey" }, { id: "down", machine: "mini" }] } };
  globalThis.__machines = [{ name: null, layout: "ready" }, { name: "mini", layout: "unavailable" }];
  const shared = [];
  globalThis.__exec = async (_cmd, args) => {
    if (args.includes("doctor")) return { code: 0, stdout: '{"tailscaleIp":"100.0.0.7"}', stderr: "" };
    if (args.includes("key")) return args.at(-1) === "up" ? { code: 0, stdout: "k1\n", stderr: "" } : { code: 1, stdout: "", stderr: "none" };
    shared.push(args);
    return { code: 0, stdout: "", stderr: "" };
  };
  const out = await shareEndpoints();
  assert.equal(out.endpoints, 1);
  assert.deepEqual(out.done, [""]);
  assert.deepEqual(out.failed, []);
  assert.match(shared[0][3], /"url": "http:\/\/100\.0\.0\.7:9000"/);
  globalThis.__exec = async (_cmd, args) => (args.includes("doctor") ? { code: 0, stdout: '{"tailscaleIp":"1.1.1.1"}', stderr: "" } : args.includes("key") ? { code: 0, stdout: "k", stderr: "" } : Promise.reject(new Error("offline")));
  assert.deepEqual((await shareEndpoints()).failed, [""]);
  assert.equal(I.busy.share, false);
});
