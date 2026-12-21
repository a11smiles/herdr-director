// Data for the ROI view, for one project at a time: the repository picked in ROI's project pane (only
// repositories with a GitHub project are listed; one with none is never read or counted). Its PRs, trains and
// Bugs come from the shared GitHub snapshot (lib/ghsync.js), its sessions from the session ledger on every
// machine (rows whose repo is that repository), and the local-inference samples, which name no repository
// (CONTRACT §1 and §7). Only the picked project's PRs are parsed and only its model is held: every mod shares
// one script engine's memory (see lib/ghsync.js), so picking another project replaces both. The model is
// built as soon as the data changes (a sync that changed something, the cached load at startup, a
// file load, the period or the config), whether or not the view is open, so opening ROI only reads
// R.model. The status bar's timer calls roiTick(), which notices what changed and builds in a
// background task.
//
// The app's script engine cancels a background task that runs about 250 ms without awaiting the host,
// silently (only its own log says "interrupted"). So the snapshot is read in slices with a pause
// between them, each PR and issue is parsed once and reused until GitHub's copy changes, and a read
// that never finished is started again.
import { readTextFile, writeTextFile, machines, home, appHome, exec, checking } from "herdr";
import { S, cfg, bump, expandPath, editConfig, allItems, requests, GH, BILL, RUNS, billedRepos, pickedProject, identities, repoEntries } from "./store.js";
import { buildRoi, withAccounts, accountList, accountResolver, resolveRepos, parseBlock, parseVerdicts, parseTrainBody, evidenceOf, isoDay, DAY, sameRepo, ledgerOfRepo } from "./roi-math.js";
import { pick } from "./nav.js";
import { keep, nextVersion, onRelease, onUnstick, trimAll, isOom } from "./keep.js";
import * as fs from "fs/promises";
import { sameStatus, statusIn } from "./status.js";

// Published API prices, $ per million tokens (input, cached input, output), used for the API-equivalent
// figures only. Claude: Anthropic's model pricing (cached 2026-11-03); OpenAI: its API pricing page, standard
// tier (https://developers.openai.com/api/docs/pricing, checked 2026-12-09). A key matches any model name that starts with it; config.json "roi.apiEquivalent"
// overrides or adds entries.
export const DEFAULT_PRICES = {
  "claude-fable-5-2": { input: 8, cachedInput: 0.2, output: 40 },
  "claude-opus-5-5": { input: 4, cachedInput: 0.2, output: 20 },
  "claude-sonnet-5-5": { input: 2, cachedInput: 0.1, output: 10 },
  "claude-haiku-5-5": { input: 0.1, cachedInput: 0.01, output: 0.5 },
  "gpt-6-astra": { input: 10, cachedInput: 1, output: 50 },
  "gpt-6.2-astra": { input: 8, cachedInput: 0.4, output: 40 },
  "gpt-6.2-sol": { input: 2, cachedInput: 0.1, output: 10 },
  "gpt-6.1-terra": { input: 1, cachedInput: 0.05, output: 5 },
  "gpt-5.6-luna": { input: 0.2, cachedInput: 0.02, output: 1.2 },
  "gpt-6.1-sol": { input: 2, cachedInput: 0.1, output: 10 },
  "gpt-6-sol": { input: 2, cachedInput: 0.2, output: 10 },
  "gpt-6-luna": { input: 0.1, cachedInput: 0.01, output: 0.5 },
};

export const ROI_DEFAULTS = {
  stabilizationDays: 28,
  licenses: [],
  overages: 0,
  computeMonthly: 0,
  loadedRate: null,
  humanHoursMonthly: null,
  humanHoursPerOutcome: null,
  humanHoursNote: "",
  humanMinutes: { question: 10, merge: 5, train: 0, alert: 2 },
  oversightHoursWeekly: 0,
  enablementLabels: ["tooling", "stream:tools"],
  enablementLifeDays: 182,
  enablement: [],
  apiEquivalent: {},
  baselineUnitCost: null,
  baselineNote: "",
  trainChecks: { build: null, matrix: null },
  costAttribution: "active",
  localDisplaces: {},
  localDefaultDisplaces: null,
  localCost: {},
  sampleMinutes: 5,
};

/** The roi settings with defaults filled in. */
export function roiConf() {
  const c = withAccounts({ ...ROI_DEFAULTS, ...(cfg().roi ?? {}) });
  c.accounts = accountList(identities());
  c.enablementLabels = (Array.isArray(c.enablementLabels) ? c.enablementLabels : ROI_DEFAULTS.enablementLabels).map((l) => String(l).toLowerCase());
  c.trainChecks = { ...ROI_DEFAULTS.trainChecks, ...(c.trainChecks ?? {}) };
  c.apiEquivalent = { ...DEFAULT_PRICES, ...(c.apiEquivalent ?? {}) };
  c.localDefaultDisplaces = c.localDefaultDisplaces || "claude-haiku-5-5";
  for (const k of ["stabilizationDays", "enablementLifeDays"]) c[k] = Number(c[k]) > 0 ? Number(c[k]) : ROI_DEFAULTS[k];
  for (const k of ["loadedRate", "humanHoursMonthly", "humanHoursPerOutcome", "baselineUnitCost", "computeMonthly"]) c[k] = c[k] == null || c[k] === "" ? null : Number(c[k]) || 0;
  return c;
}

/** Writes roi settings into director/config.json (merging the given keys). */
export async function saveRoiConf(patch) {
  await editConfig((c) => {
    const roi = { ...(c.roi ?? {}) };
    for (const [k, v] of Object.entries(patch)) { if (v === undefined) delete roi[k]; else roi[k] = v; }
    c.roi = roi;
  });
  R.settingsKey = null;
}

export const PERIODS = [30, 90, 180];
export const periodDays = () => { const p = Number(pick("roi.period", 90)); return PERIODS.includes(p) ? p : 90; };

/** The repository ROI reports on: the one picked in its project pane ("owner/name"), or null when no repository has a project. */
export const roiRepo = () => pickedProject("roi.project")?.repo ?? null;

export const R = {
  ghStale: true, billStale: true, listening: false, ghStarted: 0, ver: 0, builtKey: null, model: null, buildError: null, builtAt: 0,
  gh: { repo: null, at: 0, since: null, loading: false, error: null, repos: {}, prs: [], trains: [], evidence: {}, notes: [] }, // the picked repository's only
  // kind -> machineKey -> { home, days: { day: { at, lines, sig, present } }, error, loading }. The rows are what a save of the
  // mod would otherwise read and parse again for each version (about 13 MiB for 8,000 sessions): one copy for all versions.
  files: keep("roi.files", () => ({ ledger: {}, inference: {} })),
  filesAt: { ledger: 0, inference: 0 }, filesBusy: { ledger: false, inference: false },
};

/** The picked project's model, or null while it is being built (the last pick's model is never shown as this one's). */
export const roiModel = () => (R.model && sameRepo(R.model.repo, roiRepo()) ? R.model : null);

const FILES_EVERY = 5 * 60000;

// ---------- GitHub ----------

const q = (s) => JSON.stringify(s);

function normPr(repo, n) {
  const closing = (n.closingIssuesReferences?.nodes ?? []).filter(Boolean).map((c) => ({
    number: c.number, type: c.issueType?.name ?? null, labels: (c.labels?.nodes ?? []).map((l) => l.name.toLowerCase()), comments: c.comments?.nodes ?? [],
  }));
  const isTrain = /^\s*\[train\]/i.test(n.title ?? "");
  const checks = [];
  for (const c of n.commits?.nodes?.[0]?.commit?.statusCheckRollup?.contexts?.nodes ?? []) {
    if (!c) continue;
    if (c.__typename === "CheckRun") { if (c.conclusion) checks.push({ name: c.name, ok: ["SUCCESS", "NEUTRAL", "SKIPPED"].includes(c.conclusion) }); }
    else if (c.state && c.state !== "PENDING" && c.state !== "EXPECTED") checks.push({ name: c.context, ok: c.state === "SUCCESS" });
  }
  return {
    repo, number: n.number, title: n.title, url: n.url, state: n.state,
    createdAt: Date.parse(n.createdAt) || null, mergedAt: Date.parse(n.mergedAt) || null, closedAt: Date.parse(n.closedAt) || null,
    headRefName: n.headRefName, headSha: n.headRefOid ?? null, mergeSha: n.mergeCommit?.oid ?? null,
    labels: (n.labels?.nodes ?? []).map((l) => l.name.toLowerCase()), isTrain,
    body: isTrain ? parseTrainBody(n.body) : null,
    meta: parseBlock(n.body, isTrain ? "train-metadata" : "pr-metadata"),
    changesRequested: (n.reviews?.nodes ?? []).map((r) => Date.parse(r.submittedAt) || null),
    verdicts: parseVerdicts([...(n.comments?.nodes ?? []), ...closing.flatMap((c) => c.comments)]),
    closing: closing.map(({ comments, ...c }) => c), checks,
  };
}

/**
 * ROI's GitHub inputs, derived from the shared snapshot (store's GH, lib/ghsync.js): ROI makes no GitHub calls
 * of its own. PRs and trains, the evidence that can take an acceptance back (non-train PRs, Bug issues by type
 * or label, revert commits), and Questions closed.
 */
// Parsed PRs and issues, by repo and number, kept until the snapshot's copy changes (updatedAt).
const PARSED = new Map();
function parsed(key, n, f) {
  const hit = PARSED.get(key);
  if (hit && hit.u === n.updatedAt && hit.n === n) return hit.v;
  const v = f();
  PARSED.set(key, { u: n.updatedAt, n, v });
  return v;
}
/** Awaits the host briefly (a missing file's read), so the engine doesn't cancel a long task. */
export const pauseForHost = () => readTextFile(`${appHome()}/director/roi/.pause`).catch(() => null);
const SLICE_MS = 40;

/** A closed Question the owner answered: one closed as a duplicate or as not planned (dropped) took none of their time. A node synced before stateReason was read has none and counts. */
export const answered = (n) => !/^(duplicate|not_planned)$/i.test(String(n?.stateReason ?? ""));

export async function fromSnapshot(GHs, repos, types, pause = pauseForHost) {
  let sliceAt = Date.now();
  const breathe = async () => { if (Date.now() - sliceAt >= SLICE_MS) { await pause(); sliceAt = Date.now(); } };
  const out = { prs: [], trains: [], evidence: {}, repos: {}, notes: [], questions: [], at: 0, since: null };
  const bugType = (types?.bug ?? "Bug").toLowerCase(), questionType = (types?.question ?? "Question").toLowerCase();
  for (const repo of repos) {
    const snap = GHs.snapshot(repo);
    out.evidence[repo] = []; out.repos[repo] = { prs: 0, bugs: 0, reverts: 0 };
    if (!snap) continue;
    out.at = Math.max(out.at, snap.syncedAt || 0);
    out.since = out.since == null ? snap.since : Math.max(out.since, snap.since ?? 0);
    for (const n of Object.values(snap.prs)) {
      await breathe();
      const { p, ev } = parsed(`${repo}#${n.number}`, n, () => {
        const p = normPr(repo, n);
        return { p, ev: p.isTrain ? null : evidenceOf({ kind: "pr", number: n.number, title: n.title, body: n.body, labels: p.labels, createdAt: p.createdAt, url: n.url }, repo) };
      });
      (p.isTrain ? out.trains : out.prs).push(p);
      if (ev) out.evidence[repo].push(ev);
      out.repos[repo].prs += 1;
    }
    for (const n of Object.values(snap.issues)) {
      const type = (n.issueType?.name ?? "").toLowerCase();
      if (type === questionType && n.closedAt && answered(n)) out.questions.push({ repo, number: n.number, closedAt: Date.parse(n.closedAt) || null });
      const labels = (n.labels?.nodes ?? []).map((l) => l.name);
      if (type === bugType || labels.some((l) => /^(bug|regression)$/i.test(l))) {
        await breathe();
        out.evidence[repo].push(parsed(`${repo}!${n.number}`, n, () => evidenceOf({ kind: "bug", number: n.number, title: n.title, body: n.body, labels, createdAt: Date.parse(n.createdAt) || 0, url: n.url }, repo)));
        out.repos[repo].bugs += 1;
      }
    }
    for (const c of snap.reverts ?? []) {
      const ev = evidenceOf({ kind: "commit", sha: c.sha, title: c.message.split("\n")[0], body: c.message, createdAt: Date.parse(c.date) || 0, url: c.url }, repo);
      if (ev.revert) { out.evidence[repo].push(ev); out.repos[repo].reverts += 1; }
    }
  }
  return out;
}

// ---------- files on every machine (CONTRACT §1 ledger, §7 inference) ----------

const DIRS = { ledger: "~/.process/state/ledger", inference: "~/.process/state/inference" };

async function machineHome(name) {
  if (name == null) return home();
  const h = await expandPath(name, "~");
  return h && h !== "~" ? h : null;
}

// A host runs at most 16 execs at once, and the status bar's sync, the agent lists and every other view share
// that. The ledger and inference loads run side by side, so each machine's file reads go through one limit.
const READS_AT_ONCE = 6;
const slots = {};
async function limited(key, f) {
  const s = (slots[key] ??= { n: 0, waiting: [] });
  if (s.n >= READS_AT_ONCE) await new Promise((r) => s.waiting.push(r));
  s.n += 1;
  try { return await f(); } finally { s.n -= 1; s.waiting.shift()?.(); }
}

async function collectLedger(st, dir, machine) {
  // st is shared by every version: a collection whose task a reload stopped never reaches its finally, so `collecting` is
  // also cleared when the loops restart (onUnstick), and the hour is counted from the finish, not the start.
  if (st.collecting || Date.now() - (st.collectedAt ?? 0) < 60 * 60000) return null;
  st.collecting = true;
  const options = { on: machine, timeout: 600000 };
  try {
    const helper = await readTextFile(appHome() + "/director/bin/roi-ledger.py");
    if (!helper) throw new Error("ROI ledger helper is missing");
    const collector = st.home + "/.process/scripts/agent-ledger";
    const installed = await exec("test", ["-x", collector], options);
    // A machine with no collector is a machine with no ledger rows of its own: not an error.
    if (installed.code !== 0) { st.collectionError = null; st.noCollector = true; return null; }
    st.noCollector = false;
    const first = isoDay(Date.now() - 2 * Math.max(...PERIODS) * DAY);
    const result = await exec("python3", ["-I", "-c", helper, collector, dir, first, isoDay(Date.now())], options);
    if (result.code !== 0) throw new Error("Session ledger collection failed (exit " + result.code + ")");
    st.collectionError = null;
    return result.stdout.trim();
  } catch (e) { st.collectionError = String(e?.message ?? e); }
  finally { st.collectedAt = Date.now(); delete st.collecting; }
  return null;
}

async function loadFiles(kind, since) {
  R.filesBusy[kind] = true;
  const days = [];
  for (let t = Date.parse(isoDay(since)); t <= Date.now(); t += DAY) days.push(isoDay(t));
  const recent = isoDay(Date.now() - 2 * DAY);
  const ms = machines().filter((m) => m.layout !== "unavailable");
  let changed = false;
  await Promise.allSettled(ms.map(async (m) => {
    const key = m.name ?? "";
    const st = (R.files[kind][key] ??= { home: null, days: {}, error: null });
    try {
      st.home ??= await machineHome(m.name);
      if (!st.home) throw new Error("couldn't find its home folder");
      const dir = DIRS[kind].replace("~", st.home);
      const collectedSince = kind === "ledger" ? await collectLedger(st, dir, m.name) : null;
      const todo = days.filter((d) => !st.days[d] || d >= recent || (collectedSince && d >= collectedSince));
      for (let i = 0; i < todo.length; i += 8) {
        await Promise.all(todo.slice(i, i + 8).map(async (d) => {
          const text = await limited(key, () => readTextFile(`${dir}/${d}.jsonl`, { on: m.name ?? undefined }));
          // A day is told apart by its length and a hash, not kept as text: the text would double what the rows weigh.
          const sig = text == null ? null : `${text.length}:${hash(text)}`, had = st.days[d];
          if (had && had.sig === sig) { had.at = Date.now(); return; }
          const lines = [];
          if (text) for (const ln of text.split("\n")) { if (!ln.trim()) continue; try { lines.push(JSON.parse(ln)); } catch { /* skip a bad line */ } }
          changed = true;
          st.days[d] = { at: Date.now(), lines, sig, present: text != null };
        }));
      }
      for (const d of Object.keys(st.days)) if (d < isoDay(since)) delete st.days[d]; // days before the window are never read again
      st.error = st.collectionError ?? null;
    } catch (e) { st.error = String(e?.message ?? e); }
  }));
  R.filesAt[kind] = Date.now();
  R.filesBusy[kind] = false;
  if (changed) { R.ver += 1; rebuild(kind); } // the files are append-only: same line counts, same data
}

function allLines(kind, since) {
  const sinceDay = isoDay(since);
  const out = [], seen = new Set();
  for (const st of Object.values(R.files[kind])) for (const [d, v] of Object.entries(st.days)) {
    if (d < sinceDay) continue;
    for (const l of v.lines) {
      if (kind === "ledger") {
        const k = `${l.harness}|${l.session}|${l.day}`;
        if (seen.has(k)) continue;
        seen.add(k);
      }
      out.push(l);
    }
  }
  return out;
}

/** What each source has loaded, for the view's status line and empty states. */
export function sourceStatus(kind) {
  const ms = Object.entries(R.files[kind]);
  return {
    loading: R.filesBusy[kind] && !R.filesAt[kind], at: R.filesAt[kind],
    machines: ms.map(([name, st]) => ({ name: name || null, files: Object.values(st.days).filter((d) => d.present).length, lines: Object.values(st.days).reduce((a, d) => a + d.lines.length, 0), error: st.error })),
  };
}

// ---------- what Director sees happen: tasks reaching Complete, alerts you answer ----------
// GitHub keeps no history of a project's Status field, so Director notes the first time it sees each task
// in the completion status, and each alert (an agent waiting on you) that goes away. Saved in
// director/roi/events.json; it runs whether or not the ROI view is open.
const EVENT_KEEP_DAYS = 2 * Math.max(...PERIODS) + 40;
const EV = { text: undefined, data: null, at: 0, open: new Set(), dirty: false, busy: false };
const evPath = () => `${appHome()}/director/roi/events.json`;

async function recordEvents() {
  if (EV.busy || Date.now() - EV.at < 30000) return;
  EV.busy = true; EV.at = Date.now();
  try {
    if (EV.data === null) {
      EV.text = await readTextFile(evPath()).catch(() => null);
      try { EV.data = EV.text ? JSON.parse(EV.text) : null; } catch { EV.data = null; }
      EV.data ??= { schemaVersion: 1, complete: {}, alerts: [] };
    }
    const done = statusIn(cfg().statuses?.work, "Complete") ? "Complete" : (cfg().tracker?.completion ?? "Complete");
    const now = Date.now();
    for (const it of allItems()) {
      if (sameStatus(it.status, done) && it.repo && it.number) {
        const k = `${it.repo}#${it.number}`;
        if (!EV.data.complete[k]) { EV.data.complete[k] = now; EV.dirty = true; }
      }
    }
    const open = new Set(requests().map((r) => r.id));
    for (const id of EV.open) if (!open.has(id)) { EV.data.alerts.push({ at: now }); EV.dirty = true; }
    EV.open = open;
    if (EV.data.alerts.length > 5000) EV.data.alerts = EV.data.alerts.slice(-5000);
    // Nothing reads a completion older than the longest period and the one before it.
    for (const [k, at] of Object.entries(EV.data.complete)) if (now - at > EVENT_KEEP_DAYS * DAY) { delete EV.data.complete[k]; EV.dirty = true; }
    if (EV.dirty) {
      const text = `${JSON.stringify(EV.data)}\n`;
      try { await fs.mkdir(`${appHome()}/director/roi`, { recursive: true }); } catch { /* exists */ }
      await writeTextFile(evPath(), text, EV.text ?? null);
      EV.text = text; EV.dirty = false;
    }
  } catch { EV.data = null; /* reread next time (a stale snapshot or a bad file) */ }
  finally { EV.busy = false; }
}

/** A PR's completeAt: the earliest time Director saw one of its closing issues in Complete. */
function withComplete(prs) {
  const c = EV.data?.complete ?? {};
  return prs.map((p) => {
    const ts = (p.closing ?? []).map((x) => c[`${p.repo}#${x.number}`]).filter(Boolean);
    return ts.length ? { ...p, completeAt: Math.min(...ts) } : p;
  });
}

// ---------- the tick (status bar timer) ----------

export function roiTick(cx) {
  // Like every build, in a background task: a build inside the timer callback could run past the app's budget for it.
  if (buildDue(Date.now())) cx.spawn(async () => flushBuild());
  if (S.config && !EV.busy && Date.now() - EV.at >= 30000) cx.spawn(async () => recordEvents());
  if (!S.config) return;
  // The snapshot says when a sync (or the cached load at startup) changed a repository; a sync that
  // changed nothing doesn't rebuild.
  if (!R.listening) { R.listening = true; GH.onSynced(() => { R.ghStale = true; }); BILL.onChanged(() => { R.billStale = true; }); RUNS.onChanged(() => { R.billStale = true; }); }
  if (R.billStale) { R.billStale = false; cx.spawn(async () => rebuild("billing")); }
  const P = periodDays();
  const since = Date.now() - 2 * P * DAY; // this period and the one before it
  const repo = roiRepo();
  // Another project was picked: let go of the last one's PRs (parsed and derived) and read this one's.
  if (R.gh.repo !== repo) {
    PARSED.clear();
    Object.assign(R.gh, { repo, at: 0, since: null, error: null, repos: {}, prs: [], trains: [], evidence: {}, notes: [], questions: [] });
    R.ghStale = true;
  }
  // A read that was cancelled never says so: after a minute, start it again.
  if (R.ghStarted && Date.now() - R.ghStarted > 60000) { logBuild({ at: new Date().toISOString(), reason: "github", error: "reading the snapshot didn't finish: started again" }); R.ghStarted = 0; R.ghStale = true; }
  if (R.ghStale && !R.ghStarted && repo && GH.snapshot(repo)) {
    R.ghStale = false; R.ghStarted = Date.now();
    cx.spawn(async () => {
      const t0 = Date.now();
      try {
        const g = await fromSnapshot(GH, [repo], cfg().types);
        // The pick can change while this reads: what was read is then the wrong project's, and is dropped.
        if (R.gh.repo !== repo) { R.ghStale = true; return; }
        Object.assign(R.gh, g, { repo, loading: false, error: null });
        logBuild({ at: new Date(t0).toISOString(), reason: "snapshot", repo, ms: Date.now() - t0, prs: g.prs.length });
      } catch (e) { R.gh.error = String(e?.message ?? e); logBuild({ at: new Date(t0).toISOString(), reason: "snapshot", repo, error: R.gh.error }); }
      finally { R.ghStarted = 0; }
      await pauseForHost();
      R.ver += 1; rebuild("github");
    });
  }
  for (const kind of ["ledger", "inference"]) {
    // Reload every FILES_EVERY, or sooner when a longer period needs days not read yet. (Checking for the
    // period's first day re-read every file each second when the data starts later than the period.)
    const covered = R.filesSince?.[kind] != null && R.filesSince[kind] <= since + DAY;
    if (!R.filesBusy[kind] && (Date.now() - R.filesAt[kind] > FILES_EVERY || !covered)) {
      R.filesBusy[kind] = true; (R.filesSince ??= {})[kind] = since; cx.spawn(async () => loadFiles(kind, since));
    }
  }
  // The model is built when data arrives (end of each load) or when the period or the config changes, always in
  // a background task: the timer only notices the change. Building in the timer callback itself could run past
  // the app's per-callback budget and leave a stale model with no error.
  const key = `${P}:${repo ?? ""}:${S.configText?.length ?? 0}:${S.configText ? hash(S.configText) : ""}`;
  if (key !== R.settingsKey) { R.settingsKey = key; cx.spawn(async () => rebuild("settings")); }
}

/** GitHub's billed lines for the picked repository's owner, and the repository's name (the report names a
 *  repository without its owner). Lines that name another repository are left out by the model; lines that name
 *  none (the organization's licenses) can't be put on one project, and the view says so. Personal accounts have
 *  none: their Actions and Copilot are free. */
function githubBilling(repo) {
  const [owner, name] = String(repo ?? "").split("/");
  if (!owner || !name) return { items: [], repos: [], owners: [] };
  return { items: BILL.items([owner]), repos: [name], owners: [{ owner, kind: BILL.owner(owner)?.kind ?? null, error: BILL.owner(owner)?.error ?? null }] };
}

// Loads, syncs, the ledger and the settings each ask for a build as they finish, often within a second of each other
// (build.log showed seven builds in four seconds). A request only records its reason; the tick builds once, when no
// request has come for COALESCE_MS (or the first one has waited MAX_WAIT_MS), and never while a build is going.
export const COALESCE_MS = 1000, MAX_WAIT_MS = 5000;

/** Asks for the model to be built from what's loaded: called by each load when it finishes, and when the period or config change. */
export function rebuild(reason = "") {
  const now = Date.now();
  const p = (R.pending ??= { reasons: [], first: now, at: now });
  if (reason && !p.reasons.includes(reason)) p.reasons.push(reason);
  p.at = now;
}

/** Builds now if a request is pending and the burst is over (`now` is for tests). Returns whether it built. */
const buildDue = (now) => Boolean(R.pending) && !R.building && (now - R.pending.at >= COALESCE_MS || now - R.pending.first >= MAX_WAIT_MS);
export function flushBuild(now = Date.now()) {
  if (!buildDue(now)) return false;
  const p = R.pending;
  R.pending = null;
  rebuildNow(p.reasons.join("+"));
  return true;
}

/** Builds the model from what's loaded, at once. An out-of-memory failure drops what can be derived again and tries once more. */
export function rebuildNow(reason = "", retried = false) {
  if (R.building) return;
  const t0 = Date.now();
  const P = periodDays(), repo = roiRepo();
  R.building = true;
  // Until the picked project's PRs are read, R.gh still holds nothing of it (roiTick empties it on a new pick).
  const g = R.gh.repo === repo ? R.gh : { prs: [], trains: [], evidence: {}, questions: [] };
  const since = Date.now() - 2 * P * DAY;
  try {
    if (!repo) R.model = null; // no repository has a project: nothing is tracked
    else {
      const entries = repoEntries();
      const folders = entries.map((r) => ({ repo: r.repo, names: Object.values(r.machines ?? {}).map((m) => String(m.clone ?? "").replace(/\/+$/, "").split("/").pop()).filter(Boolean) }));
      const ledger = resolveRepos(allLines("ledger", since), folders); // every repository's rows: the model keeps this one's and counts the rest
      const inference = allLines("inference", since);
      const earliestDay = [...ledgerOfRepo(ledger, repo).map((l) => l.day), ...inference.map((l) => String(l.at ?? "").slice(0, 10))].filter(Boolean).sort()[0];
      const billed = billedRepos().filter((r) => sameRepo(r, repo));
      const byRepo = (r) => entries.find((e) => String(e.repo).toLowerCase() === String(r).toLowerCase());
      const accountOf = accountResolver({ identities: identities(), home: home(), repoIdentity: (r) => { const e = byRepo(r); return e ? e.identity ?? null : undefined; } });
      R.model = buildRoi({ now: Date.now(), periodDays: P, conf: roiConf(), repo, accountOf, trackedRepos: entries.map((e) => e.repo), prs: withComplete(g.prs), trains: g.trains, evidence: g.evidence, ledger, inference,
        questions: g.questions ?? [], alerts: EV.data?.alerts ?? [], github: githubBilling(repo), ci: { runs: RUNS.runs(billed), ...RUNS.coverage(billed) },
        earliest: earliestDay ? Date.parse(earliestDay) : null });
    }
    R.buildError = null; R.builtAt = Date.now();
  } catch (e) {
    if (isOom(e) && !retried) { R.building = false; trimAll(); return rebuildNow(`${reason}+retry`, true); }
    R.buildError = isOom(e) ? "out of memory" : String(e?.message ?? e);
  }
  R.building = false;
  logBuild({ at: new Date(t0).toISOString(), reason, repo: repo ?? undefined, ms: Date.now() - t0, prs: g.prs.length, error: R.buildError ?? undefined });
  bump();
}

// The last 100 builds, newest last, in director/roi/build.log: what started each one and how long it took.
const BUILDS = [];
function logBuild(row) {
  BUILDS.push(row);
  if (BUILDS.length > 100) BUILDS.splice(0, BUILDS.length - 100);
  if (checking()) return;
  const dir = `${appHome()}/director/roi`;
  fs.mkdir(dir, { recursive: true }).then(() => fs.writeFile(`${dir}/build.log`, `${BUILDS.map((r) => JSON.stringify(r)).join("\n")}\n`)).catch(() => {});
}

const hash = (s) => { let h = 0; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return h; };

/** True once GitHub has been read back far enough for the period picked (so empty means empty). */
export function githubCovers() {
  const g = R.gh;
  if (!g.repo || g.repo !== roiRepo() || !g.at || !g.since) return false;
  return g.since <= Date.now() - 2 * periodDays() * DAY + DAY;
}

/** Forces a GitHub and file reload on the next tick. */
export function refreshRoi() { R.ghStale = true; R.gh.error = null; R.filesAt.ledger = 0; R.filesAt.inference = 0; R.settingsKey = null; }
export const configPath = () => `${appHome()}/director/config.json`;

/** Item counts of what ROI holds, for the sync log. */
export function roiFootprint() {
  let days = 0, rows = 0;
  for (const kind of Object.values(R.files)) for (const st of Object.values(kind)) for (const d of Object.values(st.days)) { days += 1; rows += d.lines.length; }
  return { ledgerDays: days, ledgerRows: rows, roiPrs: R.gh.prs.length, parsedPrs: PARSED.size, model: R.model ? 1 : 0, builds: BUILDS.length };
}

// What a newer version of this module drops (everything it derived, never the shared files) or an out-of-memory retry
// drops (the model and parsed PRs, which the next build makes again).
const VERSION = nextVersion();
onRelease("roi", VERSION, (kind) => {
  R.model = null; R.pending = null; PARSED.clear();
  if (kind === "old") { R.gh = { repo: null, at: 0, since: null, loading: false, error: null, repos: {}, prs: [], trains: [], evidence: {}, notes: [] }; BUILDS.length = 0; EV.data = null; }
  else R.settingsKey = null;
});

// The loops restarted: whatever a stopped task left flagged as running is not running, so the next tick starts it again.
onUnstick("roi", VERSION, () => {
  R.building = false; R.filesBusy = { ledger: false, inference: false }; EV.busy = false;
  if (R.ghStarted) { R.ghStarted = 0; R.ghStale = true; }
  for (const kind of Object.values(R.files)) for (const st of Object.values(kind)) delete st.collecting;
});
