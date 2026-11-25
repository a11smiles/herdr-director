// Data for the Compliance view: merged PRs and their pr-metadata from the shared GitHub snapshot (lib/ghsync.js,
// no GitHub calls of its own), and each commit's agent note, read with `git log --notes=agent` from the clone of
// every configured repository on every machine that has one. Notes live in the clone (they are not pushed to
// GitHub), so a machine that never fetched them shows commits without notes: the status line says which clones
// were read. Nothing is read until the view has been opened; the status bar's timer calls complianceTick().
import { readTextFile, machines, appHome, exec } from "herdr";
import { S, cfg, bump, expandPath, repoPaths, GH } from "./store.js";
import { parseBlock, DAY } from "./roi-math.js";
import { buildCompliance, parseCommitLog } from "./compliance.js";
import { pick } from "./nav.js";

export const PERIODS = [30, 90, 180];
export const periodDays = () => { const p = Number(pick("compliance.period", 30)); return PERIODS.includes(p) ? p : 30; };
const NOTES_EVERY = 10 * 60000;      // re-read the clones this often while the view is in use
const HISTORY_DAYS = Math.max(...PERIODS) + 10;

export const C = { wanted: false, model: null, key: null, ghStale: true, listening: false, building: false, error: null,
  commits: {}, commitsAt: 0, commitsBusy: false, commitsVer: 0, builtVer: -1 };

const pause = () => readTextFile(`${appHome()}/director/roi/.pause`).catch(() => null); // yields to the host (long tasks get cancelled)

// Parsed PRs, by repo and number, kept until the snapshot's copy changes.
const PARSED = new Map();
function derivePrs() {
  const out = [];
  for (const r of (cfg().repos ?? []).map((x) => x.repo).filter(Boolean)) {
    for (const n of GH.prs(r)) {
      if (!n.mergedAt) continue;
      const key = `${r}#${n.number}`, hit = PARSED.get(key);
      if (hit && hit.u === n.updatedAt) { out.push(hit.v); continue; }
      const isTrain = /^\s*\[train\]/i.test(n.title ?? "");
      const names = [...(n.labels?.nodes ?? []), ...(n.closingIssuesReferences?.nodes ?? []).flatMap((c) => c?.labels?.nodes ?? [])].map((l) => String(l?.name ?? ""));
      const only = cfg().compliance?.domainLabels;   // optional: restrict to these namespaces (e.g. ["stream"])
      const streams = [...new Set(names.filter((x) => /^[\w-]+:\S/.test(x) && (!only?.length || only.some((ns) => x.toLowerCase().startsWith(`${String(ns).toLowerCase()}:`)))).map((x) => x.toLowerCase()))];
      const v = { repo: r, number: n.number, title: n.title, url: n.url, isTrain, streams, mergedAt: Date.parse(n.mergedAt) || null, meta: isTrain ? null : parseBlock(n.body, "pr-metadata") };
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

async function loadCommits() {
  C.commitsBusy = true;
  try {
    for (const r of (cfg().repos ?? []).map((x) => x.repo).filter(Boolean)) C.commits[r] = await readRepo(r);
    C.commitsVer += 1;
  } finally { C.commitsAt = Date.now(); C.commitsBusy = false; } // a failed read waits its turn too, not a retry every second
}

function rebuild() {
  try {
    const repos = (cfg().repos ?? []).map((x) => x.repo).filter(Boolean);
    C.model = buildCompliance({ now: Date.now(), periodDays: periodDays(), prs: derivePrs(), since: Date.parse(cfg().compliance?.since ?? "") || null, commits: repos.map((r) => C.commits[r] ?? { repo: r, available: false, error: null, list: [] }) });
    C.error = null;
  } catch (e) { C.error = String(e?.message ?? e); }
  C.key = periodDays(); C.builtVer = C.commitsVer; C.ghStale = false;
  bump();
}

/** The model for the period on screen, or null while it is being built. */
export const complianceModel = () => (C.model && C.key === periodDays() ? C.model : null);
/** Called by the view each time it draws: nothing is read until it has been opened. */
export const wantCompliance = () => { C.wanted = true; };
export function refreshCompliance() { C.commitsAt = 0; C.ghStale = true; }
export const complianceStatus = () => ({ busy: C.commitsBusy, at: C.commitsAt, error: C.error });

export function complianceTick(cx) {
  if (!C.wanted || !S.config) return;
  if (!C.listening) { C.listening = true; GH.onSynced(() => { C.ghStale = true; }); }
  if (!C.commitsBusy && Date.now() - C.commitsAt > NOTES_EVERY) { C.commitsBusy = true; cx.spawn(async () => loadCommits()); }
  if (!C.building && (C.ghStale || C.key !== periodDays() || C.builtVer !== C.commitsVer)) {
    C.building = true;
    cx.spawn(async () => { try { rebuild(); } finally { C.building = false; } });
  }
}
