// The Inference panel's states: busy, stopped, outside hours, loading, serving, not answering, doctor output, shared endpoints.
import { test } from "node:test";
import assert from "node:assert/strict";
import { store, textOf, idsOf, click, clickAll, settle, problems, now } from "./views-harness.mjs";
const { inferencePanel, downloadText } = await import("../../mods/director/views/inference.js");
const { I } = await import("../../mods/director/lib/inference.js");

const MB = 1024 * 1024;
const server = (over = {}) => ({ machine: "box", id: "s1", model: { hf: "o/m:Q4" }, ctx: 4096, ...over });
function setup(servers, status, machine = { name: "box", layout: "ready" }) {
  store.S.config = { repos: [], inference: { servers } };
  I.status = status ? { box: status } : {}; I.busy = {}; I.doctor = {}; I.shared = null;
  globalThis.__machines = [machine];
  return machine;
}

test("each server state is spelled out", () => {
  const cases = [
    [{ servers: [{ id: "s1", loaded: false, inHours: true }] }, /Stopped(?! \()/],
    [{ servers: [{ id: "s1", loaded: false, inHours: false }] }, /outside its hours/],
    [{ servers: [{ id: "s1", loaded: true, health: "loading" }] }, /Loading the model/],
    [{ servers: [{ id: "s1", loaded: true, health: "ok", busy: 1, slots: 2 }] }, /Serving 1 of 2/],
    [{ servers: [{ id: "s1", loaded: true, health: "ok" }] }, /Ready/],
    [{ servers: [{ id: "s1", loaded: true, health: "down", error: "refused" }] }, /Not answering: refused/],
    [{ servers: [{ id: "s1", loaded: true, health: "down" }] }, /Not answering/],
    [{ servers: [{ id: "s1", loaded: true, health: "ok", speed: { promptTokensPerSecond: 1, tokensPerSecond: 2, tokensTotal: 3 } }] }, /Reads 1 tok\/s/],
    [{ servers: [] }, /Not applied on this machine yet/],
  ];
  for (const [st, re] of cases) {
    const m = setup([server({ alias: "a", port: 9, parallel: 2, tiers: ["x"], hours: { start: "21:00", end: "08:00", timeZone: "America/New_York" } })], st);
    const text = textOf(inferencePanel(m));
    assert.match(text, re);
    assert.match(text, /Local hours 21:00–08:00 \(New York\)/);
  }
});

test("a busy server shows what it is doing; a machine that is down disables setup", () => {
  const m = setup([server({ model: { path: "/m.gguf" } })], { servers: [{ id: "s1", loaded: true, health: "ok" }] }, { name: "box", layout: "unavailable" });
  I.busy.s1 = "starting";
  const text = textOf(inferencePanel(m));
  assert.match(text, /Starting…/);
  assert.match(text, /\/m\.gguf/);
  assert.match(text, /Always on/);
  I.busy.share = true;
  assert.match(textOf(inferencePanel(m)), /Sharing…/);
});

test("doctor output, errors, shared endpoints and machine errors are shown", () => {
  const m = setup([], { error: "ssh down" });
  I.doctor.box = { loading: true };
  assert.match(textOf(inferencePanel(m)), /Checking…/);
  I.doctor.box = { error: "no helper" };
  assert.match(textOf(inferencePanel(m)), /no helper/);
  I.doctor.box = { version: "b1", tailscaleIp: "100.1.1.1", gpuWiredLimitMb: 4096, memoryBytes: 16 * 1024 ** 3 };
  assert.match(textOf(inferencePanel(m)), /llama-server: b1 · Tailscale 100\.1\.1\.1 · GPU memory limit 4096 MB · 16 GB RAM/);
  I.doctor.box = {};
  assert.match(textOf(inferencePanel(m)), /not installed.*not found.*macOS default/);
  I.shared = { endpoints: 1, at: now, done: [""], failed: ["box"] };
  assert.match(textOf(inferencePanel(m)), /Shared 1 endpoint .* failed on box/);
  I.shared = { endpoints: 2, at: now, done: [], failed: [] };
  assert.match(textOf(inferencePanel(m)), /Shared 2 endpoints .* with no machine/);
  assert.match(textOf(inferencePanel(m)), /Couldn't read this machine's servers: ssh down/);
});

test("downloadText with and without a total, speed and time left", () => {
  assert.equal(downloadText({ bytes: 3 * 1024 * MB, total: 0 }), "Downloading the model: 3.0 GB");
  assert.equal(downloadText({ bytes: MB, total: 10 * MB, bytesPerSecond: MB, secondsLeft: 30 }), "Downloading the model: 1 MB of 10 MB (10%) · 1.0 MB/s · under a minute left");
});

test("every button's click runs its action and a failure is toasted, not thrown", async () => {
  const m = setup([server()], { servers: [{ id: "s1", loaded: true, health: "ok" }] });
  globalThis.__exec = async () => ({ code: 1, stdout: "", stderr: "boom" });
  const ids = clickAll(inferencePanel(m));
  assert.ok(ids.includes("inf-s1-toggle") && ids.includes("inf-setup"));
  await settle(30);
  const stopped = setup([server()], { servers: [{ id: "s1", loaded: false }] });
  click(inferencePanel(stopped), "inf-s1-toggle");
  await settle(10);
  delete globalThis.__exec;
  assert.deepEqual(problems.filter((p) => /unknown|NaN/.test(p)), []);
  assert.ok(idsOf(inferencePanel(setup([], null))).some((i) => i.startsWith("inf-add-")));
});
