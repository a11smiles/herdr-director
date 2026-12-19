// Actions runner time per workflow run, for charging each PR and train its own CI: the run list (REST,
// one day per request: a filtered list stops at 1,000 runs) and, once a run has finished, its jobs, whose
// runner time is billed per job rounded up to a whole minute. A finished run never changes, so each one is
// read once and cached per repository in <dir>/<owner>__<name>.json. Older runs are filled in a few
// at a time (CALLS_PER_SYNC), so a first sync never spends much of GitHub's hourly REST allowance.
export const BACKFILL_DAYS = 370;
export const CALLS_PER_SYNC = 80;    // REST calls per sync when the remaining allowance is unknown
export const MAX_CALLS = 300;
/** Calls for one 2-minute sync: at most 40% of what's left this hour, spread over its 30 syncs (about 65 on a
 *  standard 5,000-an-hour account, 200 on a 15,000 one), never more than MAX_CALLS. */
export const budgetFor = (remaining) => (Number.isFinite(remaining) ? Math.max(0, Math.min(MAX_CALLS, Math.floor(remaining * 0.4 / 30))) : CALLS_PER_SYNC);
export const RELIST_DAYS = 1;        // the last day is listed again each sync, for runs that just started
export const SCHEMA = 1;
const DAY = 86400000;
const isoDay = (ms) => new Date(ms).toISOString().slice(0, 10);

/** GitHub's per-minute price for a job's runner, relative to Linux (used to share the billed Actions dollars). */
export function runnerWeight(job) {
  const l = (job.labels ?? []).join(" ").toLowerCase();
  if (/macos/.test(l)) return 0.062 / 0.006;
  if (/windows/.test(l)) return 0.010 / 0.006;
  return 1;
}
/** Whether a job ran on GitHub's runners (billed) rather than a self-hosted one (free). */
export const hosted = (job) => !job.runner_group_name || job.runner_group_name === "GitHub Actions";

/** A finished run's billable minutes from its jobs: each job rounded up to a minute; self-hosted jobs cost nothing. */
export function runMinutes(jobs) {
  let minutes = 0, weighted = 0, selfHosted = 0;
  for (const j of jobs ?? []) {
    const a = Date.parse(j.started_at), b = Date.parse(j.completed_at);
    if (!Number.isFinite(a) || !Number.isFinite(b) || b <= a) continue;
    const m = Math.ceil((b - a) / 60000);
    if (!hosted(j)) { selfHosted += m; continue; }
    minutes += m; weighted += m * runnerWeight(j);
  }
  return { minutes, weighted, selfHosted };
}

/** The PR a run belongs to: its pull_requests, else "PR #n" in its name (code scanning's dynamic runs). */
export function runPr(run) {
  const n = run.pull_requests?.[0]?.number;
  if (n) return n;
  const m = /\bPR #(\d+)\b/.exec(run.name ?? "") ?? /\bPR #(\d+)\b/.exec(run.display_title ?? "");
  return m ? Number(m[1]) : null;
}

export const compactRun = (r) => ({
  id: r.id, at: Date.parse(r.run_started_at ?? r.created_at) || 0, name: String(r.name ?? "").slice(0, 120), event: r.event ?? "",
  branch: r.head_branch ?? "", pr: runPr(r), done: r.status === "completed", minutes: null, weighted: null, selfHosted: null,
});

export function createRuns(deps, share = {}) {
  const W = { repos: share.repos ?? {}, busy: false, listeners: new Set() };
  const path = (repo) => `${deps.dir()}/${repo.replace("/", "__")}.json`;
  const empty = (repo) => ({ schemaVersion: SCHEMA, repo, listedTo: null, listedFrom: null, runs: {}, syncedAt: 0, error: null });
  const tell = (repo) => { for (const f of W.listeners) { try { f(repo); } catch { /* a listener's problem */ } } };

  async function load(repo) {
    if (W.repos[repo]) return W.repos[repo];
    let doc = null;
    try { const t = await deps.readTextFile(path(repo)); doc = t ? JSON.parse(t) : null; } catch { doc = null; }
    W.repos[repo] = doc?.schemaVersion === SCHEMA && doc.repo === repo ? doc : empty(repo);
    return W.repos[repo];
  }
  const save = async (repo) => { try { await deps.writeTextFile(path(repo), JSON.stringify(W.repos[repo])); } catch { /* next time */ } };
  const api = async (p) => JSON.parse(await deps.gh(["api", "-X", "GET", p]));

  async function syncRepo(repo, now, budget) {
    const doc = await load(repo);
    let changed = false;
    try {
      // 1. List, one day per request: first the days since the last sync (the last RELIST_DAYS again), then
      //    further back, a day at a time, until BACKFILL_DAYS are listed. Newest first, so the current period
      //    fills in first. At most half the budget, so measuring always moves on too.
      const listBudget = { left: Math.ceil(budget.left / 2) };
      const listDay = async (d) => {
        const day = isoDay(d);
        for (let page = 1; listBudget.left > 0; page++) {
          listBudget.left -= 1; budget.left -= 1;
          const r = await api(`repos/${repo}/actions/runs?created=${day}&per_page=100&page=${page}`);
          for (const run of r.workflow_runs ?? []) {
            const prev = doc.runs[run.id];
            if (prev?.minutes != null) continue; // finished and measured: never changes
            const c = compactRun(run);
            if (!prev || prev.done !== c.done) { doc.runs[run.id] = c; changed = true; }
          }
          if ((r.workflow_runs ?? []).length < 100) return true;
        }
        return false; // out of budget part way through the day: list it again next time
      };
      const today = Date.parse(isoDay(now));
      const recentFrom = doc.listedTo == null ? today : Math.min(doc.listedTo, today - RELIST_DAYS * DAY);
      for (let d = today; d >= recentFrom && listBudget.left > 0; d -= DAY) if (await listDay(d) && d === today) doc.listedTo = today;
      if (doc.listedTo == null) doc.listedTo = today;
      if (doc.listedFrom == null) doc.listedFrom = recentFrom;
      const oldest = Date.parse(isoDay(now - BACKFILL_DAYS * DAY));
      while (doc.listedFrom > oldest && listBudget.left > 0) {
        const d = doc.listedFrom - DAY;
        if (!(await listDay(d))) break;
        doc.listedFrom = d; changed = true;
      }
      // 2. Measure finished runs, newest first (they matter most to the current period).
      const todo = Object.values(doc.runs).filter((r) => r.done && r.minutes == null).sort((a, b) => b.at - a.at);
      for (const run of todo) {
        if (budget.left <= 0) break;
        budget.left -= 1;
        const r = await api(`repos/${repo}/actions/runs/${run.id}/jobs?per_page=100&filter=latest`);
        Object.assign(run, runMinutes(r.jobs));
        changed = true;
      }
      // 3. Runs still going when listed more than a day ago: ask for each one again.
      for (const run of Object.values(doc.runs).filter((r) => !r.done && now - r.at > RELIST_DAYS * DAY)) {
        if (budget.left <= 0) break;
        budget.left -= 1;
        try { const r = await api(`repos/${repo}/actions/runs/${run.id}`); if (r.status === "completed") { run.done = true; changed = true; } }
        catch { delete doc.runs[run.id]; changed = true; } // deleted run
      }
      for (const [id, r] of Object.entries(doc.runs)) if (r.at < now - BACKFILL_DAYS * DAY) { delete doc.runs[id]; changed = true; }
      doc.error = null;
    } catch (e) { doc.error = String(e?.message ?? e).slice(0, 300); changed = true; }
    doc.syncedAt = now;
    if (changed) { await save(repo); tell(repo); }
    return { changed, error: doc.error, pending: Object.values(doc.runs).filter((r) => r.minutes == null).length };
  }

  /** Brings each repository's runs up to date within one shared call budget (never two runs at once). */
  async function syncAll(repos, now = Date.now(), calls = null) {
    if (W.busy) return null;
    W.busy = true;
    if (calls == null) {
      // GitHub's rate_limit endpoint doesn't count against the allowance.
      try { calls = budgetFor(JSON.parse(await deps.gh(["api", "rate_limit"])).resources?.core?.remaining); } catch { calls = CALLS_PER_SYNC; }
    }
    const out = {}, budget = { left: calls };
    try { for (const r of [...new Set(repos)].filter(Boolean)) out[r] = await syncRepo(r, now, budget); }
    finally { W.busy = false; }
    return out;
  }

  async function loadAll(repos) { for (const r of [...new Set(repos)].filter(Boolean)) { const d = await load(r); if (d.syncedAt) tell(r); } }

  return {
    W, syncAll, loadAll, load,
    onChanged: (f) => { W.listeners.add(f); return () => W.listeners.delete(f); },
    doc: (repo) => W.repos[repo] ?? null,
    /** Every measured run, with its repository. */
    runs: (repos) => [...new Set(repos)].flatMap((repo) => Object.values(W.repos[repo]?.runs ?? {}).filter((r) => r.minutes != null).map((r) => ({ ...r, repo }))),
    /** From when every run is listed and measured (runs are measured newest first, so everything after the
     *  newest unmeasured run is complete), and how many runs wait. null until a repository has been listed. */
    coverage: (repos) => {
      let from = 0, pending = 0;
      for (const repo of repos) {
        const d = W.repos[repo];
        if (!d?.listedFrom) return { from: null, pending: null };
        let newestPending = 0;
        for (const r of Object.values(d.runs)) if (r.minutes == null && r.done) { pending += 1; newestPending = Math.max(newestPending, r.at); }
        from = Math.max(from, d.listedFrom, newestPending ? newestPending + 1 : 0);
      }
      return { from: repos.length ? from : null, pending };
    },
  };
}
