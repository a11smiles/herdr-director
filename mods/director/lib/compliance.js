// The compliance model: how well Director can show who (or what) wrote the code that merged, and how it was
// assessed. Pure: pull requests (with the pr-metadata block parsed from the body) and commits (with their git
// notes) in, one model out. lib/compliance-state.js reads git and the GitHub snapshot and calls this.
//
// pr-metadata (JSON in an HTML comment in the PR body): agents[], attribution { contributionBand, retained },
// assessments { confidence, risk { level, domains, securityReview } }.
// Commit notes (git notes --ref=agent): { agent { role, harness, model, effort }, session { id }, lines { added, removed } }.
import { harnessName, sameRepo } from "./roi-math.js";

const DAY = 86400000;
const num = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0);

/** One commit note's JSON, flattened; null when it isn't one. */
export function parseNote(text) {
  const s = String(text ?? "").trim();
  if (!s) return null;
  let j;
  try { j = JSON.parse(s); } catch { return null; }
  if (!j || typeof j !== "object" || Array.isArray(j)) return null;
  const a = j.agent ?? {};
  return { harness: harnessName(a.harness), model: a.model ?? "unknown", effort: a.effort ?? null, role: a.role ?? "unknown",
    session: j.session?.id ?? null, added: num(j.lines?.added), removed: num(j.lines?.removed), recordedAt: Date.parse(j.recordedAt) || null };
}

/**
 * `git log --notes=agent --format=%H%x1f%cI%x1f%an%x1f%s%x1f%N%x1e` output as commits.
 * (%N is the note, which can span lines; %x1e ends each commit.)
 */
export function parseCommitLog(stdout) {
  const out = [];
  for (const rec of String(stdout ?? "").split("\x1e")) {
    const r = rec.replace(/^\n+/, "");
    if (!r.trim()) continue;
    const [sha, at, author, subject, ...note] = r.split("\x1f");
    if (!sha) continue;
    out.push({ sha: sha.trim(), at: Date.parse(at) || null, author: author ?? "", subject: subject ?? "", note: parseNote(note.join("\x1f")) });
  }
  return out;
}

const tally = (counts, key) => { counts[key] = (counts[key] ?? 0) + 1; };
const byCount = (m) => Object.entries(m).map(([name, count]) => ({ name, count })).sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
const performed = (v) => /^(performed|done|complete)/i.test(String(v ?? ""));
const unknown = (v) => v == null || /^(unknown|none|n\/a|)$/i.test(String(v).trim());

/**
 * input: { now, periodDays,
 *   prs: [{ repo, number, title, url, isTrain, mergedAt, meta }],
 *   commits: [{ repo, available, error, asOf, list: [{ sha, at, author, subject, note }] }],
 *   repo: "owner/name" (optional) }
 * With `repo` the model is that one repository's: only its PRs and its commits are counted, so the day metadata
 * began (the first merged task PR that carries it) is that repository's own, never another's.
 */
export function buildCompliance({ now, periodDays, prs = [], commits = [], since = null, repo = null }) {
  if (repo) { prs = prs.filter((p) => sameRepo(p.repo, repo)); commits = commits.filter((c) => sameRepo(c.repo, repo)); }
  const start = now - periodDays * DAY;
  const merged = prs.filter((p) => p.mergedAt != null && p.mergedAt >= start && p.mergedAt <= now);
  // Metadata only started at some point: PRs merged before the first one that carries it (or before `since`, if
  // the caller sets one) can't be held to it, so they're counted apart instead of flagged.
  const firstMeta = prs.filter((p) => p.meta && !p.isTrain && p.mergedAt != null).reduce((m, p) => Math.min(m, p.mergedAt), Infinity);
  const adopted = since ?? (Number.isFinite(firstMeta) ? firstMeta : null);
  const early = adopted == null ? [] : merged.filter((p) => !p.isTrain && p.mergedAt < adopted);
  const tasks = merged.filter((p) => !p.isTrain && !(adopted != null && p.mergedAt < adopted)), trains = merged.filter((p) => p.isTrain);
  const withMeta = tasks.filter((p) => p.meta);
  const brief = (p, extra = {}) => ({ repo: p.repo, number: p.number, title: p.title, url: p.url, mergedAt: p.mergedAt, ...extra });

  // Line attribution.
  const retained = { agentLines: 0, humanLines: 0, unattributedLines: 0, totalLines: 0, withMeta: 0, bands: {} };
  for (const p of withMeta) {
    const r = p.meta.attribution?.retained;
    if (!r) continue;
    retained.withMeta += 1;
    tally(retained.bands, p.meta.attribution?.contributionBand ?? "unknown");
    for (const k of ["agentLines", "humanLines", "unattributedLines", "totalLines"]) retained[k] += num(r[k]);
  }
  retained.agentShare = retained.totalLines > 0 ? retained.agentLines / retained.totalLines : null;

  // Assessments.
  const sec = { performed: 0, notPerformed: 0 }, risk = { levels: {}, rated: 0 }, conf = { levels: {}, rated: 0 }, domains = {}, limits = {}, matrix = {}, laneRisk = {}, assessors = {}, checks = {};
  for (const p of withMeta) {
    const a = p.meta.assessments ?? {};
    if (performed(a.risk?.securityReview)) sec.performed += 1; else sec.notPerformed += 1;
    const rl = String(a.risk?.level ?? "unknown"), cl = String(a.confidence?.level ?? "unknown");
    tally(risk.levels, rl); if (!unknown(rl)) risk.rated += 1;
    tally(conf.levels, cl); if (!unknown(cl)) conf.rated += 1;
    for (const l of a.confidence?.limitations ?? []) tally(limits, l);
    const lv = (x) => String(x ?? "").trim().toUpperCase();
    tally(matrix, `${lv(a.risk?.level)}|${lv(a.confidence?.level)}`);
    tally(laneRisk, `${p.lane ?? "none"}|${lv(a.risk?.level)}`);
    for (const who of new Set([a.confidence?.assessor, a.risk?.assessor].filter(Boolean))) tally(assessors, who);
    // What the confidence rests on: each check named in basis ("… passed") or limitations ("… not run" / "… failed",
    // or an acceptance criterion QA couldn't validate), once per PR.
    const seen = new Map();
    const note = (name, state) => { if (!seen.has(name) || state !== "passed") seen.set(name, state); };
    for (const b of a.confidence?.basis ?? []) { const m = /^(.*\S)\s+(passed)$/i.exec(b); if (m) note(m[1], "passed"); }
    for (const l of a.confidence?.limitations ?? []) {
      if (/^criterion\s+\d+/i.test(l)) { note("Acceptance criteria validated by QA", "notRun"); continue; }
      const m = /^(.*\S)\s+(not run|failed)$/i.exec(l); if (m) note(m[1], /failed/i.test(m[2]) ? "failed" : "notRun");
    }
    for (const [name, state] of seen) { const c = (checks[name] ??= { name, passed: 0, notRun: 0, failed: 0 }); c[state] += 1; }
  }

  // Domains are the ones each PR's metadata names under assessments.risk.domains, once per PR.
  for (const p of tasks) for (const d of new Set(p.meta?.assessments?.risk?.domains ?? [])) tally(domains, d);

  // PRs that need a look, most reasons first, then newest.
  const attention = [];
  for (const p of tasks) {
    const reasons = [];
    if (!p.meta) reasons.push("No metadata");
    else {
      const a = p.meta.assessments ?? {}, r = p.meta.attribution?.retained;
      if (unknown(a.risk?.level)) reasons.push("Risk not rated");
      if (unknown(a.confidence?.level)) reasons.push("Confidence not rated");
      if (!performed(a.risk?.securityReview)) reasons.push("No security review");
      if (num(r?.humanLines) > 0) reasons.push("Human-written lines");
      if (num(r?.unattributedLines) > 0) reasons.push("Unattributed lines");
    }
    if (reasons.length) attention.push(brief(p, { reasons }));
  }
  attention.sort((a, b) => b.reasons.length - a.reasons.length || b.mergedAt - a.mergedAt);

  // Who wrote the code, from each PR's agents[].
  const agents = new Map(), roles = new Map();
  const add = (map, key, base, prKey, a) => {
    const r = map.get(key) ?? { ...base, prSet: new Set(), commits: 0, added: 0, removed: 0, activeSeconds: 0 };
    r.prSet.add(prKey); r.commits += num(a.commits); r.added += num(a.lines?.added); r.removed += num(a.lines?.removed); r.activeSeconds += num(a.activeSeconds);
    map.set(key, r);
  };
  for (const p of withMeta) for (const a of p.meta.agents ?? []) {
    const h = harnessName(a.harness), model = a.model ?? "unknown", prKey = `${p.repo}#${p.number}`;
    add(agents, `${h} · ${model}`, { key: `${h} · ${model}`, harness: h, model }, prKey, a);
    add(roles, a.role ?? "unknown", { role: a.role ?? "unknown" }, prKey, a);
  }
  const finish = (map, sortBy) => [...map.values()].map(({ prSet, ...r }) => ({ ...r, prs: prSet.size })).sort((a, b) => b[sortBy] - a[sortBy]);
  const authors = { byAgent: finish(agents, "added"), byRole: finish(roles, "added") };

  // Coverage week by week, oldest first.
  const weekly = [];
  for (let t = start; t < now; t += 7 * DAY) {
    const end = Math.min(now, t + 7 * DAY);
    const inWeek = tasks.filter((p) => p.mergedAt >= t && p.mergedAt < end || (end === now && p.mergedAt === now));
    weekly.push({ start: t, end, merged: inWeek.length, withMeta: inWeek.filter((p) => p.meta).length });
  }

  // Commit notes.
  const repos = [], noted = new Map(), missing = [];
  let total = 0, withNote = 0;
  for (const c of commits) {
    const list = (c.list ?? []).filter((x) => x.at != null && x.at >= start && x.at <= now);
    const wn = list.filter((x) => x.note).length;
    repos.push({ repo: c.repo, available: Boolean(c.available), error: c.error ?? null, asOf: c.asOf ?? null, total: list.length, withNote: wn });
    total += list.length; withNote += wn;
    // Commits without a note are only worth chasing while they're recent: the last 30 days, whatever the period.
    for (const x of c.list ?? []) if (!x.note && x.at != null && x.at >= now - 30 * DAY && x.at <= now) missing.push({ repo: c.repo, sha: x.sha, at: x.at, author: x.author, subject: x.subject });
    for (const x of list) {
      if (!x.note) { continue; }
      const key = `${x.note.harness} · ${x.note.model}`, k2 = `${key}|${x.note.effort ?? ""}`;
      const r = noted.get(k2) ?? { key, harness: x.note.harness, model: x.note.model, effort: x.note.effort, commits: 0, added: 0, removed: 0 };
      r.commits += 1; r.added += x.note.added; r.removed += x.note.removed;
      noted.set(k2, r);
    }
  }
  missing.sort((a, b) => b.at - a.at);
  const cm = { repos, total, withNote, coverage: total > 0 ? withNote / total : null, byAgent: [...noted.values()].sort((a, b) => b.commits - a.commits), missing: missing.slice(0, 15), missingTotal: missing.length };

  return {
    repo,
    period: { start, end: now, days: periodDays },
    prs: { before: early.length, adoptedAt: adopted, merged: tasks.length, train: trains.length, withMeta: withMeta.length, coverage: tasks.length ? withMeta.length / tasks.length : null,
      missing: tasks.filter((p) => !p.meta).sort((a, b) => b.mergedAt - a.mergedAt).map((p) => brief(p)) },
    retained,
    assessments: { matrix, laneRisk, laneBelow: laneBelow(laneRisk), assessors: byCount(assessors), checks: Object.values(checks).sort((x, y) => (x.passed / (x.passed + x.notRun + x.failed)) - (y.passed / (y.passed + y.notRun + y.failed)) || (y.notRun + y.failed) - (x.notRun + x.failed) || x.name.localeCompare(y.name)), bands: retained.bands, security: sec, risk, confidence: conf, domains: byCount(domains), limitations: byCount(limits).map(({ name, count }) => ({ text: name, count })) },
    attention, authors, weekly, commits: cm,
  };
}

/** The lane each risk level requires (R0 Trivial or higher, R1 Standard or higher, R2 and R3 High), as a rank. */
export const LANES = ["Trivial", "Standard", "High"];
export const laneNeeded = (risk) => ({ R0: 0, R1: 1, R2: 2, R3: 2 }[String(risk).toUpperCase()] ?? null);
/** PRs whose Lane: is below what their risk requires, and those with no Lane: line. */
function laneBelow(laneRisk) {
  let below = 0, none = 0;
  for (const [k, n] of Object.entries(laneRisk)) {
    const [lane, risk] = k.split("|"), need = laneNeeded(risk);
    if (lane === "none") none += n; else if (need != null && LANES.indexOf(lane) < need) below += n;
  }
  return { below, none };
}

/** A check row's count label ("1,234 of 5,678 passed"), and the width (px) of that column: sized to the longest
 *  label among the rows shown, in JetBrains Mono at 11.5 px (about 7 px a character; 7.2 leaves room), so no count
 *  wraps and every row's bar ends in the same place. */
const thousands = (n) => Number(n).toLocaleString("en-US");
export const passedLabel = (c, w) => `${thousands(c.passed)} of ${thousands(w)} passed`;
export const passedWidth = (checks, w) => Math.ceil(Math.max(0, ...checks.map((c) => passedLabel(c, w).length)) * 7.2) + 6;
