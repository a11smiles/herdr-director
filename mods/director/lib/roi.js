// Data for the ROI view: task and train PRs and Bug issues from GitHub (batched GraphQL, at most
// every 15 minutes), the session ledger and local-inference samples from every machine
// (CONTRACT §1 and §7, read with readTextFile on each machine). The status bar's timer calls
// roiTick(), which loads what's due and rebuilds the model with lib/roi-math.js; the view only reads.
import { readTextFile, writeTextFile, machines, home, appHome, exec } from "herdr";
import { S, cfg, bump, graphql, expandPath, editConfig, allItems, requests } from "./store.js";
import { buildRoi, parseBlock, parseVerdicts, parseTrainBody, evidenceOf, isoDay, DAY } from "./roi-math.js";
import { pick } from "./nav.js";
import * as fs from "fs/promises";

// Published API prices, $ per million tokens (input, cached input, output), used for the API-equivalent
// figures only. Claude: Anthropic's model pricing (cached 2026-11-03); OpenAI: its API pricing page, standard
// tier (read 2026-11-20). A key matches any model name that starts with it; config.json "roi.apiEquivalent"
// overrides or adds entries.
export const DEFAULT_PRICES = {
  "claude-fable-5-2": { input: 8, cachedInput: 0.2, output: 40 },
  "claude-opus-5-5": { input: 4, cachedInput: 0.2, output: 20 },
  "claude-sonnet-5-5": { input: 2, cachedInput: 0.1, output: 10 },
  "claude-haiku-5-5": { input: 0.1, cachedInput: 0.01, output: 0.5 },
  "gpt-6-astra": { input: 10, cachedInput: 1, output: 50 },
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
  const c = { ...ROI_DEFAULTS, ...(cfg().roi ?? {}) };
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

export const R = {
  wanted: false, ver: 0, builtKey: null, model: null, buildError: null, builtAt: 0,
  gh: { at: 0, since: null, loading: false, error: null, repos: {}, prs: [], trains: [], evidence: {}, notes: [] },
  files: { ledger: {}, inference: {} }, // kind -> machineKey -> { home, days: { day: { at, lines } }, error, loading }
  filesAt: { ledger: 0, inference: 0 }, filesBusy: { ledger: false, inference: false },
};

/** Render calls this: the ROI view is in use, so keep its data loading. */
export function wantRoi() { R.wanted = true; }
export const roiModel = () => R.model;

const GH_EVERY = 15 * 60000, FILES_EVERY = 5 * 60000;

// ---------- GitHub ----------

const PR_FIELDS = `number title url state createdAt mergedAt closedAt headRefName headRefOid mergeCommit { oid } body
  labels(first: 20) { nodes { name } }
  reviews(first: 20, states: [CHANGES_REQUESTED]) { nodes { submittedAt } }
  comments(last: 20) { nodes { body createdAt } }
  closingIssuesReferences(first: 5) { nodes { number issueType { name } labels(first: 20) { nodes { name } } comments(last: 20) { nodes { body createdAt } } } }
  commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 60) { nodes { __typename ... on CheckRun { name conclusion } ... on StatusContext { context state } } } } } } }`;
const BUG_FIELDS = "number title url createdAt body issueType { name } labels(first: 20) { nodes { name } }";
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

/** Task PRs, train PRs and Bug issues created since `since` in every configured repo, one batched query per page. */
async function fetchGithub(since) {
  const repos = (cfg().repos ?? []).map((r) => r.repo).filter((r) => r && /^[^/\s]+\/[^/\s]+$/.test(r));
  const bugType = cfg().types?.bug ?? "Bug";
  const day = isoDay(since);
  const jobs = [];
  repos.forEach((repo, i) => {
    jobs.push({ alias: `p${i}`, repo, kind: "pr", query: `repo:${repo} is:pr created:>=${day}`, first: 25, fields: `... on PullRequest { ${PR_FIELDS} }` });
    jobs.push({ alias: `b${i}`, repo, kind: "bug", query: `repo:${repo} is:issue label:bug created:>=${day}`, first: 50, fields: `... on Issue { ${BUG_FIELDS} }` });
    jobs.push({ alias: `t${i}`, repo, kind: "bug", query: `repo:${repo} is:issue type:${q(bugType)} created:>=${day}`, first: 50, fields: `... on Issue { ${BUG_FIELDS} }` });
    jobs.push({ alias: `g${i}`, repo, kind: "bug", query: `repo:${repo} is:issue label:regression created:>=${day}`, first: 50, fields: `... on Issue { ${BUG_FIELDS} }` });
    jobs.push({ alias: `q${i}`, repo, kind: "question", query: `repo:${repo} is:issue type:${q(cfg().types?.question ?? "Question")} closed:>=${day}`, first: 100, fields: "... on Issue { number closedAt }" });
  });
  const out = { prs: [], trains: [], evidence: {}, repos: {}, notes: [], questions: [] };
  const seenBug = new Set();
  for (const r of repos) { out.evidence[r] = []; out.repos[r] = { prs: 0, bugs: 0, reverts: 0 }; }
  let pending = jobs.map((j) => ({ ...j, cursor: null, pages: 0 }));
  while (pending.length) {
    const body = pending.map((j) => `${j.alias}: search(type: ISSUE, first: ${j.first}, query: ${q(j.query)}${j.cursor ? `, after: ${q(j.cursor)}` : ""}) { pageInfo { hasNextPage endCursor } nodes { ${j.fields} } }`).join("\n");
    const data = await graphql(`query {\n${body}\n}`);
    const next = [];
    for (const j of pending) {
      const res = data?.[j.alias];
      for (const n of res?.nodes ?? []) {
        if (!n?.number) continue;
        if (j.kind === "question") { out.questions.push({ repo: j.repo, number: n.number, closedAt: Date.parse(n.closedAt) || null }); continue; }
        if (j.kind === "pr") {
          const p = normPr(j.repo, n);
          (p.isTrain ? out.trains : out.prs).push(p);
          // Any non-train PR may be a revert or a fix that names its cause.
          if (!p.isTrain) out.evidence[j.repo].push(evidenceOf({ kind: "pr", number: n.number, title: n.title, body: n.body, labels: p.labels, createdAt: p.createdAt, url: n.url }, j.repo));
          out.repos[j.repo].prs += 1;
        } else {
          const k = `${j.repo}#${n.number}`;
          if (seenBug.has(k)) continue;
          seenBug.add(k);
          out.evidence[j.repo].push(evidenceOf({ kind: "bug", number: n.number, title: n.title, body: n.body, labels: (n.labels?.nodes ?? []).map((l) => l.name), createdAt: Date.parse(n.createdAt) || 0, url: n.url }, j.repo));
          out.repos[j.repo].bugs += 1;
        }
      }
      j.pages += 1;
      if (res?.pageInfo?.hasNextPage && j.pages < 40) next.push({ ...j, cursor: res.pageInfo.endCursor });
    }
    pending = next;
  }
  // Revert commits pushed straight to a branch (no PR): GitHub's commit search, one call per repo.
  for (const repo of repos) {
    try {
      const r = await exec("gh", ["api", "-X", "GET", "search/commits", "-f", `q=repo:${repo} revert committer-date:>=${day}`, "-f", "per_page=100"], { timeout: 60000 });
      if (r.code !== 0) throw new Error((r.stderr || r.stdout).trim().split("\n").pop());
      for (const c of JSON.parse(r.stdout).items ?? []) {
        const msg = c.commit?.message ?? "";
        const ev = evidenceOf({ kind: "commit", sha: c.sha, title: msg.split("\n")[0], body: msg, createdAt: Date.parse(c.commit?.committer?.date) || 0, url: c.html_url }, repo);
        if (ev.revert) { out.evidence[repo].push(ev); out.repos[repo].reverts += 1; }
      }
    } catch (e) { out.notes.push(`${repo}: revert commits not read (${String(e?.message ?? e)})`); }
  }
  return out;
}

async function loadGithub(since) {
  const g = R.gh;
  g.loading = true; bump();
  try {
    const out = await fetchGithub(since);
    Object.assign(g, out, { at: Date.now(), since, error: null });
  } catch (e) { g.error = String(e?.message ?? e); g.at = Date.now(); }
  g.loading = false; R.ver += 1; rebuild();
}

// ---------- files on every machine (CONTRACT §1 ledger, §7 inference) ----------

const DIRS = { ledger: "~/.process/state/ledger", inference: "~/.process/state/inference" };

async function machineHome(name) {
  if (name == null) return home();
  const h = await expandPath(name, "~");
  return h && h !== "~" ? h : null;
}

async function loadFiles(kind, since) {
  R.filesBusy[kind] = true;
  const days = [];
  for (let t = Date.parse(isoDay(since)); t <= Date.now(); t += DAY) days.push(isoDay(t));
  const recent = isoDay(Date.now() - 2 * DAY);
  const ms = machines().filter((m) => m.layout !== "unavailable");
  await Promise.allSettled(ms.map(async (m) => {
    const key = m.name ?? "";
    const st = (R.files[kind][key] ??= { home: null, days: {}, error: null });
    try {
      st.home ??= await machineHome(m.name);
      if (!st.home) throw new Error("couldn't find its home folder");
      const dir = DIRS[kind].replace("~", st.home);
      const todo = days.filter((d) => !st.days[d] || d >= recent);
      for (let i = 0; i < todo.length; i += 8) {
        await Promise.all(todo.slice(i, i + 8).map(async (d) => {
          const text = await readTextFile(`${dir}/${d}.jsonl`, { on: m.name ?? undefined });
          const lines = [];
          if (text) for (const ln of text.split("\n")) { if (!ln.trim()) continue; try { lines.push(JSON.parse(ln)); } catch { /* skip a bad line */ } }
          st.days[d] = { at: Date.now(), lines, present: text != null };
        }));
      }
      st.error = null;
    } catch (e) { st.error = String(e?.message ?? e); }
  }));
  R.filesAt[kind] = Date.now();
  R.filesBusy[kind] = false;
  R.ver += 1; rebuild();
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
    const done = cfg().statuses?.work?.includes("Complete") ? "Complete" : (cfg().tracker?.completion ?? "Complete");
    const now = Date.now();
    for (const it of allItems()) {
      if (it.status === done && it.repo && it.number) {
        const k = `${it.repo}#${it.number}`;
        if (!EV.data.complete[k]) { EV.data.complete[k] = now; EV.dirty = true; }
      }
    }
    const open = new Set(requests().map((r) => r.id));
    for (const id of EV.open) if (!open.has(id)) { EV.data.alerts.push({ at: now }); EV.dirty = true; }
    EV.open = open;
    if (EV.data.alerts.length > 5000) EV.data.alerts = EV.data.alerts.slice(-5000);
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
  if (S.config && !EV.busy && Date.now() - EV.at >= 30000) cx.spawn(async () => recordEvents());
  if (!R.wanted || !S.config) return;
  const P = periodDays();
  const since = Date.now() - 2 * P * DAY; // this period and the one before it
  const g = R.gh;
  if (!g.loading && (Date.now() - g.at > GH_EVERY || (g.since && since < g.since - DAY))) {
    g.loading = true;
    cx.spawn(async () => loadGithub(since));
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
  const key = `${P}:${S.configText?.length ?? 0}:${S.configText ? hash(S.configText) : ""}`;
  if (key !== R.settingsKey) { R.settingsKey = key; cx.spawn(async () => rebuild()); }
}

/** Builds the model from what's loaded. Called by each load when it finishes, and when the period or config change. */
export function rebuild() {
  const P = periodDays(), g = R.gh;
  const since = Date.now() - 2 * P * DAY;
  try {
    const ledger = allLines("ledger", since);
    const inference = allLines("inference", since);
    const earliestDay = [...ledger.map((l) => l.day), ...inference.map((l) => String(l.at ?? "").slice(0, 10))].filter(Boolean).sort()[0];
    R.model = buildRoi({ now: Date.now(), periodDays: P, conf: roiConf(), prs: withComplete(g.prs), trains: g.trains, evidence: g.evidence, ledger, inference,
      questions: g.questions ?? [], alerts: EV.data?.alerts ?? [],
      earliest: earliestDay ? Date.parse(earliestDay) : null });
    R.buildError = null; R.builtAt = Date.now();
  } catch (e) { R.buildError = String(e?.message ?? e); }
  bump();
}

const hash = (s) => { let h = 0; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return h; };

/** True once GitHub has been read back far enough for the period picked (so empty means empty). */
export function githubCovers() {
  const g = R.gh;
  if (!g.at || !g.since) return false;
  return g.since <= Date.now() - 2 * periodDays() * DAY + DAY;
}

/** Forces a GitHub and file reload on the next tick. */
export function refreshRoi() { R.gh.at = 0; R.gh.error = null; R.filesAt.ledger = 0; R.filesAt.inference = 0; R.settingsKey = null; }
export const configPath = () => `${appHome()}/director/config.json`;
