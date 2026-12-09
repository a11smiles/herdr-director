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
