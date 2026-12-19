// Data for the Compliance view, for one project at a time: the repository picked in Compliance's project pane
// (only repositories with a GitHub project are listed; one with none is never read or counted). Its merged PRs
// and their pr-metadata come from the shared GitHub snapshot (lib/ghsync.js, no GitHub calls of its own), and
// each commit's agent note is read with `git log --notes=agent` from that repository's clone on every machine
// that has one. Notes live in the clone (they are not pushed to GitHub), so a machine that never fetched them
// shows commits without notes: the status line says which clones were read. Nothing is read until the view has
// been opened; the status bar's timer calls complianceTick(). Only the picked repository's PRs, commits and
// model are held (every mod shares one script engine's memory): picking another replaces them.
import { readTextFile, machines, appHome, exec } from "herdr";
import { S, cfg, bump, expandPath, repoPaths, GH, pickedProject } from "./store.js";
import { parseBlock, DAY } from "./roi-math.js";
import { buildCompliance, parseCommitLog } from "./compliance.js";
import { pick } from "./nav.js";
import { nextVersion, onRelease, onUnstick } from "./keep.js";

export const PERIODS = [30, 90, 180];
export const periodDays = () => { const p = Number(pick("compliance.period", 30)); return PERIODS.includes(p) ? p : 30; };
const NOTES_EVERY = 10 * 60000;      // re-read the clones this often while the view is in use
const HISTORY_DAYS = Math.max(...PERIODS) + 10;

/** The repository Compliance reports on: the one picked in its project pane ("owner/name"), or null when no repository has a project. */
export const complianceRepo = () => pickedProject("compliance.project")?.repo ?? null;
const keyNow = () => `${complianceRepo() ?? ""}:${periodDays()}`;

export const C = { wanted: false, model: null, key: null, ghStale: true, listening: false, building: false, error: null,
  commits: {}, commitsRepo: null, commitsAt: 0, commitsBusy: false, commitsVer: 0, builtVer: -1 }; // commits: the picked repository's only

const pause = () => readTextFile(`${appHome()}/director/roi/.pause`).catch(() => null); // yields to the host (long tasks get cancelled)

// Parsed PRs, by repo and number, kept until the snapshot's copy changes.
const PARSED = new Map();
let parsedRepo = null;
function derivePrs(r) {
  const out = [];
  if (parsedRepo !== r) { PARSED.clear(); parsedRepo = r; } // another project was picked: let go of the last one's
  if (r) {
    for (const n of GH.prs(r)) {
      if (!n.mergedAt) continue;
      const key = `${r}#${n.number}`, hit = PARSED.get(key);
      if (hit && hit.u === n.updatedAt) { out.push(hit.v); continue; }
      const isTrain = /^\s*\[train\]/i.test(n.title ?? "");
      const v = { repo: r, number: n.number, title: n.title, url: n.url, isTrain, lane: /^Lane:\s*(Trivial|Standard|High)\b/im.exec(n.body ?? "")?.[1] ?? null, mergedAt: Date.parse(n.mergedAt) || null, meta: isTrain ? null : parseBlock(n.body, "pr-metadata") };
      PARSED.set(key, { u: n.updatedAt, v });
      out.push(v);
    }
  }
  return out;
}

/** The commits of one repository from every machine that has a clone, merged by sha (a note found anywhere counts). */
async function readRepo(repo) {
  const bySha = new Map(), errors = [];
  let read = 0;
  const since = new Date(Date.now() - HISTORY_DAYS * DAY).toISOString();
  for (const m of machines().filter((x) => x.layout !== "unavailable")) {
    const paths = repoPaths(repo, m.name);
    if (!paths?.clone) continue;
    const on = m.name ?? undefined, where = m.name ?? "this computer";
    try {
      const clone = await expandPath(m.name, paths.clone);
      const ref = (await exec("git", ["-C", clone, "rev-parse", "--verify", "-q", "origin/HEAD"], { on, timeout: 20000 })).code === 0 ? "origin/HEAD" : "HEAD";
      const r = await exec("git", ["-C", clone, "log", "--no-merges", `--since=${since}`, "--notes=agent", "--format=%H%x1f%cI%x1f%an%x1f%s%x1f%N%x1e", ref], { on, timeout: 120000 });
      if (r.code !== 0) { errors.push(`${where}: ${(r.stderr || "git log failed").trim().split("\n").pop()}`); continue; }
      read += 1;
      const recs = r.stdout.split("\x1e");
      for (let i = 0; i < recs.length; i += 400) {
        for (const c of parseCommitLog(recs.slice(i, i + 400).join("\x1e"))) { const had = bySha.get(c.sha); if (!had || (!had.note && c.note)) bySha.set(c.sha, c); }
        await pause();
      }
    } catch (e) { errors.push(`${where}: ${String(e?.message ?? e)}`); }
  }
  const list = [...bySha.values()].sort((a, b) => (b.at ?? 0) - (a.at ?? 0));
  return { repo, available: read > 0, error: read === 0 && errors.length ? errors.join("; ") : errors.length ? `partly read: ${errors.join("; ")}` : null, asOf: list[0]?.at ?? null, list };
}

async function loadCommits(repo) {
  C.commitsBusy = true;
  try {
    C.commits = repo ? { [repo]: await readRepo(repo) } : {}; // the last pick's commits go
    C.commitsVer += 1;
  } finally { C.commitsRepo = repo; C.commitsAt = Date.now(); C.commitsBusy = false; } // a failed read waits its turn too, not a retry every second
}

function rebuild() {
  const key = keyNow(), repo = complianceRepo();
  try {
    C.model = repo ? buildCompliance({ now: Date.now(), periodDays: periodDays(), repo, prs: derivePrs(repo), since: Date.parse(cfg().compliance?.since ?? "") || null,
      commits: [C.commits[repo] ?? { repo, available: false, error: null, list: [] }] }) : null;
    C.error = null;
  } catch (e) { C.error = String(e?.message ?? e); }
  C.key = key; C.builtVer = C.commitsVer; C.ghStale = false;
  bump();
}

// What a newer version of this module (or an out-of-memory retry) drops: the model and the parsed PRs are derived.
const VERSION = nextVersion();
onRelease("compliance", VERSION, () => { PARSED.clear(); parsedRepo = null; C.model = null; C.key = null; C.ghStale = true; });
// The loops restarted: a read or build that a stopped task left flagged as running is not running (see keep.js onUnstick).
onUnstick("compliance", VERSION, () => { C.building = false; C.commitsBusy = false; });

/** The model for the project and period on screen, or null while it is being built. */
export const complianceModel = () => (C.model && C.key === keyNow() ? C.model : null);
/** Called by the view each time it draws: nothing is read until it has been opened. */
export const wantCompliance = () => { C.wanted = true; };
export function refreshCompliance() { C.commitsAt = 0; C.ghStale = true; }
export const complianceStatus = () => ({ busy: C.commitsBusy, at: C.commitsAt, error: C.error });

export function complianceTick(cx) {
  if (!C.wanted || !S.config) return;
  if (!C.listening) { C.listening = true; GH.onSynced(() => { C.ghStale = true; }); }
  const repo = complianceRepo();
  // Read the picked repository's clones every NOTES_EVERY, and at once when another project is picked.
  if (!C.commitsBusy && (Date.now() - C.commitsAt > NOTES_EVERY || C.commitsRepo !== repo)) { C.commitsBusy = true; cx.spawn(async () => loadCommits(repo)); }
  if (!C.building && (C.ghStale || C.key !== keyNow() || C.builtVer !== C.commitsVer)) {
    C.building = true;
    cx.spawn(async () => { try { rebuild(); } finally { C.building = false; } });
  }
}
