// Automations: Director keeps the list (director/automations.json); director/bin/director-automation,
// run every minute by the computer's scheduler, starts what's due and archives runs that ended
// (director/automations/runs/<id>.json, which only it writes). Director only reads the runs, and
// keeps which failures you've seen in director/automations/seen.json.
import { exec, appHome, readTextFile, writeTextFile, terminals } from "herdr";
import * as fs from "fs/promises";
import { bump, toastError } from "./store.js";
import { nextVersion, onUnstick } from "./keep.js";
import { setPick } from "./nav.js";

export const A = { items: null, text: null, runs: {}, state: {}, seenText: null, seen: {}, sched: null, busy: false };
onUnstick("automations", nextVersion(), () => { A.busy = false; }); // the loops restarted: an archive a stopped task left flagged is not running

const dir = () => `${appHome()}/director`;
const listPath = () => `${dir()}/automations.json`;
const seenPath = () => `${dir()}/automations/seen.json`;
const runner = () => `${dir()}/bin/director-automation`;
const parse = (text, fallback) => { try { return text ? JSON.parse(text) : fallback; } catch { return fallback; } };
const read = (p) => readTextFile(p).catch(() => null);

export const automations = () => A.items ?? [];
export const automation = (id) => automations().find((a) => a.id === id) ?? null;
export const runsOf = (id) => A.runs[id] ?? [];
export const liveRun = (id) => runsOf(id).find((r) => r.state === "live") ?? null;
/** Built in: a job the process runs itself. Herdr lists it here so its schedule can be set and it can be run now. */
export const isBuiltIn = (a) => Boolean(a?.processJob);
export const ownAutomations = () => automations().filter((a) => !isBuiltIn(a));
export const builtInAutomations = () => automations().filter(isBuiltIn);
/** What a built-in job's last run did, in one line: the words the process wrote for it. */
export const lastResult = (id) => {
  const r = runsOf(id).find((x) => x.state !== "live") ?? null;
  if (!r) return null;
  const line = String(r.screen ?? "").split("\n").find((x) => x.trim()) ?? r.state;
  return { r, line: line.replace(/^(Run now|Broker schedule receipt): /, "").replace(/ [^ ]+\/[^ ]+\/[0-9T:+-]+$/, "") };
};
/** Why a built-in job's schedule cannot be what was typed, or null. The process checks it again (and has the last word). */
export function builtInCronProblem(job, cron) {
  const f = String(cron ?? "").trim().split(/\s+/);
  if (f.length !== 5) return "A schedule is five fields: minute hour day month weekday";
  if (f[2] !== "*" || f[3] !== "*" || f[4] !== "*") return "The process runs its jobs every day: leave day, month and weekday as *";
  if (f[0] === "*") return "A job needs explicit minutes, not every minute";
  if (job === "train-promotion" && /[*\/]/.test(f[0] + f[1])) return "A promotion needs explicit times: list its hours and minutes, e.g. 30 1,13 * * *";
  return null;
}

/** A once-automation that already ran: nothing more is coming. */
export const onceDone = (a) => a.schedule?.once != null && A.state.once?.[a.id] === a.schedule.once;

export async function loadAutomations() {
  const text = await read(listPath());
  if (text !== A.text) { A.text = text; A.items = parse(text, { items: [] }).items ?? []; }
  A.items ??= [];
  A.state = parse(await read(`${dir()}/automations/state.json`), {});
  const seen = await read(seenPath());
  if (seen !== A.seenText) { A.seenText = seen; A.seen = parse(seen, {}); }
  const runs = {};
  await Promise.all(A.items.map(async (a) => { runs[a.id] = parse(await read(`${dir()}/automations/runs/${a.id}.json`), { runs: [] }).runs ?? []; }));
  A.runs = runs;
}

async function saveList(items) {
  const text = `${JSON.stringify({ items }, null, 2)}\n`;
  try { await fs.mkdir(dir(), { recursive: true }); } catch { /* exists */ }
  await writeTextFile(listPath(), text, A.text);
  A.text = text; A.items = items;
  bump();
}

const newId = () => `a${Date.now().toString(36)}${Math.floor(Math.random() * 1296).toString(36)}`;

/** Adds or updates an automation. activate: true turns it on (and installs the scheduler job);
 *  undefined keeps an existing one's state; a new one saved without activating starts paused. */
export async function saveAutomation(fields, activate) {
  await loadAutomations();
  const items = [...automations()];
  const i = fields.id ? items.findIndex((a) => a.id === fields.id) : -1;
  const prev = i >= 0 ? items[i] : null;
  const on = activate ?? prev?.active ?? false;
  const a = { ...(prev ?? { id: newId(), created: Date.now() }), ...fields, active: on };
  if (on && (!prev?.active || JSON.stringify(prev.schedule) !== JSON.stringify(a.schedule))) a.activeSince = Date.now();
  if (i >= 0) items[i] = a; else items.push(a);
  await saveList(items);
  if (on) await ensureScheduler(true);
  return a;
}

export async function setActive(id, on) {
  const a = automation(id);
  if (a) await saveAutomation({ id }, on);
}

export async function deleteAutomation(id) {
  await loadAutomations();
  await saveList(automations().filter((a) => a.id !== id));
  try { await fs.unlink(`${dir()}/automations/runs/${id}.json`); } catch { /* none */ }
  if (!automations().length) await callRunner(["uninstall"]).catch(() => {});
  A.sched = null;
}

async function callRunner(args, timeout = 60000) {
  let last = null;
  for (const py of ["python3", "python", "py"]) {
    let r;
    try { r = await exec(py, [runner(), ...args], { timeout }); }
    catch (error) {
      if (error?.code !== "ENOENT") throw error;
      last = { stderr: String(error.message) };
      continue;
    }
    if (r.code === 127 && (r.stderr ?? "").includes(py) && /not found|No such file|cannot find/i.test(r.stderr)) { last = r; continue; }
    if (r.code !== 0) throw new Error((r.stderr || r.stdout || `director-automation ${args[0]} failed`).trim().split("\n").pop());
    return r.stdout;
  }
  throw new Error(`Python 3 isn't on PATH (${(last?.stderr ?? "").trim()})`);
}

/** The automations whose Run now was clicked and has not answered yet: shown as running from the click. */
export const starting = new Set();

/** What the runner answered, if it answered in JSON (a script automation's run prints its own record). */
const answerOf = (text) => { try { const a = JSON.parse(String(text ?? "").trim().split("\n").pop()); return a && typeof a === "object" ? a : null; } catch { return null; } };

/** Starts a run now (skipped and noted if the last one is still live). A managed job answers with the run it
 *  started (selected at once) or with the words of why it started nothing, which are thrown to be shown. */
export async function runNow(id) {
  if (starting.has(id)) return null;
  starting.add(id); bump();
  let answer;
  try {
    answer = answerOf(await callRunner(["run", id], 420000));
    await loadAutomations();
  } finally { starting.delete(id); bump(); }
  if (answer?.run) setPick("auto.run", answer.run);
  bump();
  if (answer?.refused) throw new Error(answer.reason || "nothing was started");
  return answer;
}

/** A managed job whose manual or scheduled slot is still unfinished: Run now would only be refused. */
export const inFlight = (a) => starting.has(a?.id) || (Boolean(a?.processJob) && Boolean(liveRun(a.id)));

/** Is the every-minute job installed? force: install it whatever the last check said. */
export async function ensureScheduler(force) {
  if (!force && A.sched?.installed) return A.sched;
  try {
    A.sched = JSON.parse(await callRunner(["status"]));
    if ((force || !A.sched.installed) && automations().some((a) => a.active)) A.sched = JSON.parse(await callRunner(["install"]));
  } catch (e) { A.sched = { installed: false, error: String(e?.message ?? e) }; }
  bump();
  return A.sched;
}

// ---------- in the rest of Director ----------

const labelOf = (t, k) => t?.labels?.[k] ?? null;
/** The automation a terminal belongs to, if a run started it. */
export const automationOfTerminal = (t) => labelOf(t, "director.automation");
export function terminalInSpace(terminal, spaceId, machine) {
  if ((terminal.machine ?? null) !== (machine ?? null)) return false;
  const space = labelOf(terminal, "herdr.space");
  return Boolean(space && (space === spaceId || String(spaceId).endsWith(`/${space}`)));
}
/** The automation a herdr space is a run of (its terminals carry director.automation). */
export function automationOfSpace(spaceId, machine = null) {
  for (const terminal of terminals()) {
    const id = automationOfTerminal(terminal);
    if (id && terminalInSpace(terminal, spaceId, machine)) return id;
  }
  return null;
}

/** Failed runs you haven't opened yet: they show in Alerts and badge the rail. */
export function failures() {
  return automations().flatMap((a) => runsOf(a.id).filter((r) => r.state === "failed" && !r.schedulerRecovered && !A.seen[r.id]).map((r) => ({ a, r })));
}
export function lastFailed(id) {
  const last = runsOf(id).find((r) => r.state !== "skipped" && r.state !== "live");
  return last?.state === "failed" && !last.schedulerRecovered;
}

export async function markSeen(runIds) {
  const ids = runIds.filter((id) => !A.seen[id]);
  if (!ids.length) return;
  const next = { ...A.seen };
  for (const id of ids) next[id] = Date.now();
  // Only failures still on file: the runner prunes old runs.
  const keep = new Set(automations().flatMap((a) => runsOf(a.id).map((r) => r.id)));
  for (const k of Object.keys(next)) if (!keep.has(k)) delete next[k];
  const text = JSON.stringify(next);
  try { await fs.mkdir(`${dir()}/automations`, { recursive: true }); } catch { /* exists */ }
  try { await writeTextFile(seenPath(), text, A.seenText); A.seenText = text; A.seen = next; }
  catch (e) { A.seenText = await read(seenPath()); A.seen = parse(A.seenText, {}); toastError("Couldn't save that you've seen it", e); }
  bump();
}

/** Called by the refresh loop: reload, archive runs whose session just ended (so it goes away
 *  within seconds, not on the next minute's tick), and install the job if it went missing. */
export async function refreshAutomations() {
  await loadAutomations();
  // herdr drops a finished terminal from its list right away, so look for runs on file as live
  // whose terminal isn't live any more.
  const live = new Set(terminals().filter((t) => !t.state || t.state === "live").map((t) => t.address));
  const ended = automations().some((a) => runsOf(a.id).some((r) => r.state === "live" && r.address && !live.has(r.address) && Date.now() - (r.started ?? 0) > 5000));
  if (ended && !A.busy) {
    A.busy = true;
    try { await callRunner(["archive"]); await loadAutomations(); } catch { /* the next tick archives it */ } finally { A.busy = false; }
  }
  if (!A.sched && automations().some((a) => a.active)) await ensureScheduler(false);
}
