// Local inference: llama-server on your machines, run by director/bin/inference-server on each
// one (as launchd jobs), and shared with the agents through ~/.process/machine.json.
//
// config.json "inference": { "servers": [ { "machine": "<herdr machine name, or \"\" for this
// computer>", ...inference-server spec (id, model, alias, host, port, ctx, parallel, extraArgs,
// hours, idleGraceMinutes), "tiers": ["local"] } ] }. Director never starts a model on its own:
// Apply, Start and Stop are buttons; local hours are kept by each machine's own reconcile job.
import { exec, machines, appHome, readTextFile } from "herdr";
import { S, cfg, bump, editConfig } from "./store.js";
import { nextVersion, onUnstick } from "./keep.js";

const HELPER = '"$HOME/.config/herdr-app/director/bin/inference-server"';
// The helpers a machine needs: the inference server, and the ones Director's meters read.
const HELPERS = ["inference-server", "gpu-usage", "agent-context", "claude-statusline", "codex-usage", "director-plan"];

export const I = { status: {}, doctor: {}, busy: {}, last: 0, shared: null };
onUnstick("inference", nextVersion(), () => { I.busy = {}; I.last = 0; }); // the loops restarted: what a stopped task left working is not

const mkey = (m) => m ?? "";
const onOf = (machine) => (machine ? machine : undefined);
export const servers = () => cfg().inference?.servers ?? [];
export const serversOn = (machine) => servers().filter((s) => mkey(s.machine) === mkey(machine));
const up = (machine) => machines().some((m) => mkey(m.name) === mkey(machine) && m.layout === "ready");

/** A spec as inference-server takes it (Director's own keys left out). */
const specOf = (s) => { const { machine: _m, tiers: _t, ...spec } = s; return spec; };

// Presets for the machines in this plan. Sizes are the Q4_K_M files; the 8-bit KV cache (with
// flash attention) lets the two mini models fit a 16GB M1's default GPU memory together.
export const PRESETS = [
  { key: "mini-fast", label: "Fast: Qwen3 4B (2.5 GB)", note: "Digests, extraction, classification. Always on.",
    spec: { id: "mini-fast", model: { hf: "unsloth/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M" }, alias: "qwen3-4b", host: "tailscale", port: 8080,
      ctx: 16384, parallel: 2, extraArgs: ["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"], hours: null, tiers: ["local"] } },
  { key: "mini-draft", label: "Drafts: Qwen3 8B (5 GB)", note: "Short drafts: commit messages, release notes. Always on.",
    spec: { id: "mini-draft", model: { hf: "Qwen/Qwen3-8B-GGUF:Q4_K_M" }, alias: "qwen3-8b", host: "tailscale", port: 8082,
      ctx: 16384, parallel: 1, extraArgs: ["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"], hours: null, tiers: ["local"] } },
  { key: "studio-night", label: "Night: Qwen3 Coder 30B-A3B (18.6 GB)", note: "Stronger local tier, 9pm to 8am only.",
    spec: { id: "studio-night", model: { hf: "unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF:Q4_K_M" }, alias: "qwen3-coder-30b-a3b", host: "tailscale", port: 8081,
      ctx: 65536, parallel: 2, extraArgs: ["-fa", "on"], hours: { start: "21:00", end: "08:00", timeZone: "America/New_York" }, idleGraceMinutes: 45, tiers: ["local", "local-strong"] } },
];

// This computer runs the helper from Director's own home (HERDR_APP_HOME may move it); other machines
// from their default home, where Set up helpers copies it.
const helperPath = (machine) => (machine ? HELPER : JSON.stringify(`${appHome()}/director/bin/inference-server`));

async function helper(machine, args, timeout = 30000) {
  const r = await exec("sh", ["-c", `${helperPath(machine)} "$@"`, "inference-server", ...args], { on: onOf(machine), timeout });
  if (r.code === 127 || /No such file/.test(r.stderr)) throw new Error("inference-server isn't on that machine yet: use Set up helpers");
  if (r.code !== 0) throw new Error((r.stderr || r.stdout || `exit ${r.code}`).trim().split("\n").pop());
  return r.stdout.trim();
}

/** Each machine's servers, as inference-server status reports them. Every 15 seconds. */
export async function refreshInference(force) {
  if (I.busy.refresh || (!force && Date.now() - I.last < 15000)) return;
  I.busy.refresh = true; I.last = Date.now();
  try {
    const wanted = [...new Set(servers().map((s) => mkey(s.machine)))];
    await Promise.allSettled(wanted.map(async (m) => {
      if (!up(m || null)) { I.status[m] = { offline: true, at: Date.now() }; return; }
      try { I.status[m] = { ...JSON.parse(await helper(m || null, ["status"], 15000)), at: Date.now() }; }
      catch (e) { I.status[m] = { error: String(e?.message ?? e), at: Date.now() }; }
    }));
  } finally { I.busy.refresh = false; bump(); }
}

export const statusOf = (s) => I.status[mkey(s.machine)]?.servers?.find((x) => x.id === s.id) ?? null;
export const machineInference = (machine) => I.status[mkey(machine)] ?? null;

export async function doctor(machine) {
  I.doctor[mkey(machine)] = { loading: true };
  bump();
  try { I.doctor[mkey(machine)] = { ...JSON.parse(await helper(machine, ["doctor"], 20000)), at: Date.now() }; }
  catch (e) { I.doctor[mkey(machine)] = { error: String(e?.message ?? e) }; }
  bump();
}

/** Copies Director's helpers from this computer to that machine's ~/.config/herdr-app/director/bin. */
export async function setUpHelpers(machine) {
  const src = `${appHome()}/director/bin`;
  const copied = [];
  for (const name of HELPERS) {
    const text = await readTextFile(`${src}/${name}`);
    if (text === null) continue;
    const r = await exec("sh", ["-c", 'd="$HOME/.config/herdr-app/director/bin"; mkdir -p "$d" && printf "%s" "$1" > "$d/$2.tmp" && chmod +x "$d/$2.tmp" && mv "$d/$2.tmp" "$d/$2"',
      "copy", text, name], { on: onOf(machine), timeout: 20000 });
    if (r.code !== 0) throw new Error(`couldn't copy ${name}: ${(r.stderr || "").trim()}`);
    copied.push(name);
  }
  await doctor(machine);
  return copied;
}

async function saveServer(server) {
  await editConfig((c) => {
    c.inference ??= {}; c.inference.servers ??= [];
    const i = c.inference.servers.findIndex((x) => x.id === server.id);
    if (i >= 0) c.inference.servers[i] = server; else c.inference.servers.push(server);
  });
}

/** Adds a preset (or any spec) to config.json and applies it on its machine. */
export async function addServer(machine, spec) {
  const server = { machine: mkey(machine), ...spec };
  if (servers().some((s) => s.id === server.id && mkey(s.machine) !== mkey(machine))) throw new Error(`${server.id} already runs on another machine`);
  await saveServer(server);
  return applyServer(server);
}

export async function applyServer(s) {
  I.busy[s.id] = "applying"; bump();
  try { await helper(s.machine || null, ["apply", JSON.stringify(specOf(s))], 120000); }
  finally { delete I.busy[s.id]; await refreshInference(true); }
}

export async function startStop(s, start) {
  I.busy[s.id] = start ? "starting" : "stopping"; bump();
  try { await helper(s.machine || null, [start ? "start" : "stop", s.id], 60000); }
  finally { delete I.busy[s.id]; await refreshInference(true); }
}

export async function removeServer(s) {
  I.busy[s.id] = "removing"; bump();
  try {
    if (up(s.machine || null)) await helper(s.machine || null, ["remove", s.id], 60000).catch(() => {});
    await editConfig((c) => { if (c.inference?.servers) c.inference.servers = c.inference.servers.filter((x) => x.id !== s.id); });
  } finally { delete I.busy[s.id]; await refreshInference(true); }
}

/** Writes ~/.process/machine.json and each server's key on every reachable machine, so the process
 *  kit's agents there can call the servers. URLs use each server machine's Tailscale address. */
export async function shareEndpoints() {
  I.busy.share = true; bump();
  try {
    const list = servers();
    const ips = {}, keys = {};
    for (const m of [...new Set(list.map((s) => mkey(s.machine)))]) {
      if (!up(m || null)) continue;
      const d = JSON.parse(await helper(m || null, ["doctor"], 20000));
      ips[m] = d.tailscaleIp;
    }
    for (const s of list) {
      if (!up(s.machine || null)) continue;
      keys[s.id] = await helper(s.machine || null, ["key", s.id], 15000).catch(() => null);
    }
    const endpoints = list.filter((s) => ips[mkey(s.machine)] && keys[s.id]).map((s) => ({
      id: s.id, url: `http://${ips[mkey(s.machine)]}:${s.port ?? 8080}`, model: s.alias ?? s.id, tiers: s.tiers ?? ["local"],
      keyFile: `~/.process/keys/${s.id}.key`, hours: s.hours ?? null }));
    const doc = `${JSON.stringify({ schemaVersion: 1, endpoints, writtenBy: "Director", at: new Date().toISOString() }, null, 2)}\n`;
    const done = [], failed = [];
    for (const m of machines().filter((x) => x.layout === "ready")) {
      const args = [doc, ...endpoints.flatMap((e) => [e.id, keys[e.id]])];
      const r = await exec("sh", ["-c", 'umask 077; mkdir -p "$HOME/.process/keys" && printf "%s" "$1" > "$HOME/.process/machine.json.tmp" && mv "$HOME/.process/machine.json.tmp" "$HOME/.process/machine.json"; shift; while [ $# -ge 2 ]; do printf "%s\\n" "$2" > "$HOME/.process/keys/$1.key"; shift 2; done',
        "share", ...args], { on: onOf(m.name), timeout: 20000 }).catch((e) => ({ code: 1, stderr: String(e?.message ?? e) }));
      (r.code === 0 ? done : failed).push(m.name ?? "");
    }
    I.shared = { at: Date.now(), endpoints: endpoints.length, done, failed };
    return I.shared;
  } finally { I.busy.share = false; bump(); }
}
