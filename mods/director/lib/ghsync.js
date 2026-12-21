// One GitHub snapshot per repository, shared by every view: pull requests and issues, kept current by an
// incremental sync (only what changed since the last one) and saved to disk, so a restart needs no full read.
// The status bar's loop calls syncAll() every refreshSeconds.github; views read with the selectors below and
// never call GitHub themselves. listeners (onSynced) are told when a repository's snapshot changed.
//
// Snapshot file: <appHome>/director/cache/github/<owner>__<name>.json
//   { schemaVersion, repo, since, syncedAt, fullAt, typesAt, revertsAt, prs: {n: node}, issues: {n: node}, types: {}, reverts: [] }
// prs and issues hold GitHub's GraphQL nodes as returned (PR_FIELDS, ISSUE_FIELDS), keyed by number.

const DAY = 86400000;
const SCHEMA = 2;                       // 2: nodes are compacted (compactPr, compactIssue)
export const BACKFILL_DAYS = 370;      // ROI compares its longest period (180 days) with the one before it
export const FULL_EVERY = 7 * 24 * 3600000; // a weekly full re-read catches anything an incremental search missed
export const TYPES_EVERY = 24 * 3600000;
export const REVERTS_EVERY = 30 * 60000;
export const SAVE_IDLE = 30 * 60000;    // an unchanged snapshot is still written this often, so a restart resumes near now
const WINDOW_DAYS = 30;
const BATCH = 6;                       // searches per GraphQL request                // backfill in created-date windows: search returns at most 1,000 per query

export const PR_FIELDS = `number title url state createdAt mergedAt closedAt updatedAt headRefName headRefOid mergeCommit { oid } body
  labels(first: 20) { nodes { name } }
  reviews(first: 20, states: [CHANGES_REQUESTED]) { nodes { submittedAt } }
  comments(last: 20) { nodes { body createdAt } }
  closingIssuesReferences(first: 5) { nodes { number issueType { name } labels(first: 20) { nodes { name } } comments(last: 20) { nodes { body createdAt } } } }
  commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 60) { nodes { __typename ... on CheckRun { name conclusion } ... on StatusContext { context state } } } } } } }`;
// What's kept of each node: only what the views read, so a busy repository's snapshot stays a few MB (the raw
// nodes for 600 PRs and 1,700 issues are ~17 MB). Train PRs keep their whole body (ROI parses their PR lists);
// other PRs keep the start of the body and any metadata block; comments only when they carry a verdict; issue
// bodies only for bugs (the evidence that can take an acceptance back).
const BODY_KEEP = 4000, COMMENT_KEEP = 400;
const VERDICT = /review-verdict|not\s+ready|\bready\b/i;
const keepBlock = (body) => { const i = String(body ?? "").lastIndexOf("<!-- pr-metadata:"); return i >= 0 ? body.slice(i) : ""; };
// The kept start stops before the metadata block, so the block is kept once, whole (not also cut off in the start).
const trimBody = (body) => { const b = String(body ?? ""); if (b.length <= BODY_KEEP) return b; const block = keepBlock(b); return `${b.slice(0, block ? Math.min(BODY_KEEP, b.length - block.length) : BODY_KEEP)}\n…\n${block}`; };
const keepComments = (c) => ({ nodes: (c?.nodes ?? []).filter((x) => VERDICT.test(x?.body ?? "")).map((x) => ({ ...x, body: String(x.body).slice(0, COMMENT_KEEP) })) });

export function compactPr(n) {
  const train = /^\s*\[train\]/i.test(n.title ?? "");
  return { ...n, body: train ? n.body : trimBody(n.body), comments: keepComments(n.comments),
    closingIssuesReferences: { nodes: (n.closingIssuesReferences?.nodes ?? []).map((c) => ({ ...c, comments: keepComments(c.comments) })) } };
}
export function compactIssue(n) {
  const labels = (n.labels?.nodes ?? []).map((l) => l.name);
  const bug = /^bug$/i.test(n.issueType?.name ?? "") || labels.some((l) => /^(bug|regression)$/i.test(l));
  return { ...n, body: bug ? trimBody(n.body) : null };
}

export const ISSUE_FIELDS = `number title url state stateReason createdAt closedAt updatedAt body issueType { name } labels(first: 20) { nodes { name } }
  blockedBy(first: 50) { nodes { number state repository { nameWithOwner } } }`;

/** The engine. deps: { graphql(query) -> data, exec(cmd, args, opts), readTextFile(path), writeTextFile(path, text), dir() }. */
export function createSync(deps, share = {}) {
  // Memory matters: mods share one 256 MiB engine, and a large snapshot is ~18 MiB parsed and ~12 MiB as text. So
  // only the parsed snapshot is kept (never its text), and it's written only when something changed (or every
  // SAVE_IDLE, so a restart resumes from near now), not on every two-minute sync.
  // dirty: a repository whose in-memory snapshot holds a change not yet saved; unannounced: one whose change the
  // listeners haven't been told about. Both are cleared only after a successful save, so a failed save (a full
  // disk) is retried by the next sync, which then also tells the listeners. loading: one read of a file per repository.
  // share: { repos, savedAt, dirty } objects that outlive this module version (lib/keep.js), so a save of the mod keeps one copy of the snapshots.
  const G = { repos: share.repos ?? {}, busy: false, listeners: new Set(), savedAt: share.savedAt ?? {}, dirty: share.dirty ?? {}, unannounced: {}, loading: {} };
  for (const k of Object.keys(G.repos)) if (G.repos[k]?.schemaVersion !== SCHEMA) { delete G.repos[k]; delete G.savedAt[k]; } // another version's layout
  const q = (s) => JSON.stringify(s);
  const path = (repo) => `${deps.dir()}/${repo.replace("/", "__")}.json`;
  const empty = (repo) => ({ schemaVersion: SCHEMA, repo, since: null, syncedAt: 0, fullAt: 0, typesAt: 0, revertsAt: 0, prs: {}, issues: {}, types: {}, reverts: [] });

  /** The repository's snapshot object. Concurrent calls share one read, so there is only ever one object per repository. */
  function load(repo) {
    if (G.repos[repo]) return Promise.resolve(G.repos[repo]);
    return G.loading[repo] ??= (async () => {
      let snap = null;
      try {
        const text = await deps.readTextFile(path(repo));
        snap = text ? JSON.parse(text) : null;
      } catch { snap = null; }
      G.repos[repo] = snap?.schemaVersion === SCHEMA && snap.repo === repo ? snap : empty(repo);
      G.savedAt[repo] = G.repos[repo].syncedAt;
      return G.repos[repo];
    })().finally(() => { delete G.loading[repo]; });
  }

  /** Writes the snapshot. A failure (e.g. out of memory) is thrown: it shows as this repository's error. */
  async function save(repo, now = Date.now()) {
    await deps.writeTextFile(path(repo), JSON.stringify(G.repos[repo]));
    G.savedAt[repo] = now;
    delete G.dirty[repo];
  }
  function announce(repo) {
    delete G.unannounced[repo];
    for (const f of G.listeners) { try { f(repo); } catch { /* a listener's problem */ } }
  }


  /** Runs search queries (aliased, all pages) and returns nodes per alias. jobs: [{ alias, query, fields, first }]. */
  async function search(jobs) {
    const out = Object.fromEntries(jobs.map((j) => [j.alias, []]));
    let pending = jobs.map((j) => ({ ...j, cursor: null, pages: 0 }));
    while (pending.length) {
      // A few searches per request keeps each GraphQL request small.
      const batch = pending.slice(0, BATCH), rest = pending.slice(BATCH);
      pending = batch;
      const body = pending.map((j) => `${j.alias}: search(type: ISSUE, first: ${j.first ?? 50}, query: ${q(j.query)}${j.cursor ? `, after: ${q(j.cursor)}` : ""}) { pageInfo { hasNextPage endCursor } nodes { ${j.fields} } }`).join("\n");
      const data = await deps.graphql(`query {\n${body}\n}`);
      const next = [];
      for (const j of pending) {
        const res = data?.[j.alias];
        for (const n of res?.nodes ?? []) if (n?.number) out[j.alias].push(n);
        j.pages += 1;
        if (res?.pageInfo?.hasNextPage && j.pages < 20) next.push({ ...j, cursor: res.pageInfo.endCursor });
      }
      pending = [...next, ...rest];
    }
    return out;
  }

  const isoDay = (ms) => new Date(ms).toISOString().slice(0, 10);
  const isoTime = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");

  /** Brings one repository's snapshot up to date. Returns how many PRs and issues changed. */
  async function syncRepo(repo, now = Date.now()) {
    const s = await load(repo);
    const full = !s.syncedAt || now - s.fullAt >= FULL_EVERY;
    const jobs = [];
    if (full) {
      // Backfill (or the daily full read): every open issue and PR, plus everything created in the window,
      // in created-date windows so no query passes search's 1,000-result cap.
      const since = now - BACKFILL_DAYS * DAY;
      jobs.push({ alias: "openI", query: `repo:${repo} is:issue is:open`, fields: `... on Issue { ${ISSUE_FIELDS} }`, first: 100 });
      jobs.push({ alias: "openP", query: `repo:${repo} is:pr is:open`, fields: `... on PullRequest { ${PR_FIELDS} }`, first: 25 });
      for (let a = since, w = 0; a < now; a += WINDOW_DAYS * DAY, w++) {
        const range = `${isoDay(a)}..${isoDay(Math.min(now, a + WINDOW_DAYS * DAY))}`;
        jobs.push({ alias: `i${w}`, query: `repo:${repo} is:issue created:${range}`, fields: `... on Issue { ${ISSUE_FIELDS} }`, first: 100 });
        jobs.push({ alias: `p${w}`, query: `repo:${repo} is:pr created:${range}`, fields: `... on PullRequest { ${PR_FIELDS} }`, first: 25 });
      }
    } else {
      // Incremental: whatever changed since the last sync (a minute of overlap for clock skew). After a gap (Director
      // closed for days), one-day windows, so no search passes the 1,000-result cap however long the gap.
      const from = s.syncedAt - 60000;
      const windows = [];
      for (let a = from; a < now; a += DAY) windows.push([a, Math.min(now, a + DAY)]);
      windows.forEach(([a, b], w) => {
        const range = windows.length === 1 ? `>=${isoTime(a)}` : `${isoTime(a)}..${isoTime(b)}`;
        jobs.push({ alias: `ui${w}`, query: `repo:${repo} is:issue updated:${range}`, fields: `... on Issue { ${ISSUE_FIELDS} }`, first: 100 });
        jobs.push({ alias: `up${w}`, query: `repo:${repo} is:pr updated:${range}`, fields: `... on PullRequest { ${PR_FIELDS} }`, first: 25 });
      });
    }
    const res = await search(jobs);
    let changed = 0;
    for (const [alias, nodes] of Object.entries(res)) {
      const into = alias.startsWith("p") || alias.startsWith("up") || alias === "openP" ? s.prs : s.issues;
      const compact = into === s.prs ? compactPr : compactIssue;
      for (const n of nodes) { if (into[n.number]?.updatedAt !== n.updatedAt) changed++; into[n.number] = compact(n); }
    }
    if (full) { s.fullAt = now; s.since = now - BACKFILL_DAYS * DAY; }
    s.syncedAt = now;
    if (changed || full) { G.dirty[repo] = true; G.unannounced[repo] = true; }
    let extra = false; // types or reverts were read again
    // Issue types (colors) change rarely; revert commits pushed without a PR, every half hour.
    if (now - s.typesAt >= TYPES_EVERY) {
      try {
        const [owner, name] = repo.split("/");
        const d = await deps.graphql(`query { repository(owner: ${q(owner)}, name: ${q(name)}) { issueTypes(first: 25) { nodes { name color } } } }`);
        s.types = Object.fromEntries((d?.repository?.issueTypes?.nodes ?? []).filter((x) => x?.name).map((x) => [x.name, x.color ?? "GRAY"]));
        s.typesAt = now; extra = true; G.dirty[repo] = true;
      } catch { /* keep the last */ }
    }
    if (now - s.revertsAt >= REVERTS_EVERY) {
      try {
        const r = await deps.exec("gh", ["api", "-X", "GET", "search/commits", "-f", `q=repo:${repo} revert committer-date:>=${isoDay(now - BACKFILL_DAYS * DAY)}`, "-f", "per_page=100"], { timeout: 60000 });
        if (r.code === 0) {
          s.reverts = (JSON.parse(r.stdout).items ?? []).map((c) => ({ sha: c.sha, message: c.commit?.message ?? "", date: c.commit?.committer?.date ?? null, url: c.html_url }));
          s.revertsAt = now; extra = true; G.dirty[repo] = true;
        }
      } catch { /* next time */ }
    }
    if (G.dirty[repo] || now - (G.savedAt[repo] ?? 0) >= SAVE_IDLE) await save(repo, now);
    if (G.unannounced[repo]) announce(repo);
    return { changed, full };
  }

  /** Syncs each repository in turn (never two runs at once). */
  async function syncAll(repos, now = Date.now()) {
    if (G.busy) return null;
    G.busy = true;
    const out = {};
    try {
      for (const r of [...new Set(repos)].filter(Boolean)) {
        try { out[r] = await syncRepo(r, now); if (G.repos[r]) G.repos[r].lastError = null; }
        catch (e) {
          // Keep the error with the snapshot, so it shows in Director and survives a restart.
          out[r] = { error: String(e?.message ?? e) };
          const snap = await load(r).catch(() => null);
          if (snap) { snap.lastError = { at: now, message: out[r].error.slice(0, 500) }; await save(r).catch(() => {}); } // best effort: the error is already reported
        }
      }
    }
    finally { G.busy = false; }
    return out;
  }

  /** Loads the saved snapshots (no network), so views can show the last data at once, before any sync. */
  async function loadAll(repos) {
    if (G.busy) return []; // a sync is running: it loads (and then owns) each snapshot itself
    const loaded = [];
    for (const r of [...new Set(repos)].filter(Boolean)) { const snap = await load(r); if (snap.syncedAt) loaded.push(r); }
    for (const r of loaded) announce(r);
    return loaded;
  }

  return {
    G, syncRepo, syncAll, load, loadAll,
    onSynced: (f) => { G.listeners.add(f); return () => G.listeners.delete(f); },
    snapshot: (repo) => G.repos[repo] ?? null,
    prs: (repo) => Object.values(G.repos[repo]?.prs ?? {}),
    issues: (repo) => Object.values(G.repos[repo]?.issues ?? {}),
  };
}

// ---------- selectors (pure: snapshot nodes in, plain values out) ----------

/** PRs merged since a time: { number, title, url, mergedAt, repo } (what Throughput needs). */
export function mergedSince(prs, repo, sinceMs) {
  return prs.filter((p) => p.mergedAt && Date.parse(p.mergedAt) >= sinceMs)
    .map((p) => ({ number: p.number, title: p.title, url: p.url, mergedAt: Date.parse(p.mergedAt), repo }));
}

/** Open dependency edges [blocker, blocked] as "owner/name#n" keys (what the dependency graph needs). */
export function dependencyEdges(issues, repo) {
  const edges = [];
  for (const n of issues) {
    if (n.state !== "OPEN") continue;
    for (const b of n.blockedBy?.nodes ?? []) if (b.state === "OPEN") edges.push([`${b.repository?.nameWithOwner ?? repo}#${b.number}`, `${repo}#${n.number}`]);
  }
  return edges;
}
