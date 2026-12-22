// Tasks the process has under work that have no terminal right now: waiting on you, on the process, on another Task
// or on a Question. The control panel shows them as waiting rows so a Task never vanishes between two leads.
//
// The rows come from the process broker's read-only `under-work` command (.process/runtime/foresee.py), one JSON line
// per registered project, read by a shell because the broker's files are outside the roots a mod's `fs` may read.

/** Prints each registered project's under-work JSON line; a broker that lacks the command prints nothing. */
export const UNDER_WORK_SCRIPT = 'for f in "$HOME"/.process/brokers/*.json; do [ -f "$f" ] && "$HOME/.process/bin/process-broker" under-work --config "$f" 2>/dev/null; done; true';

/** The script's output as { "owner/repo": [row] }. A line that is no JSON or names no project is skipped. */
export function parseUnderWork(stdout) {
  const out = {};
  for (const line of String(stdout ?? "").split("\n")) {
    try {
      const v = JSON.parse(line);
      // `rows` are the seated Tasks and the queue (each with its `position` and what it `waitsFor`); `ownerWait` are Tasks that wait
      // for the owner's answer, which stay on the panel as "Waiting on you". `blocked` and `processFix` Tasks are not waiting
      // for a seat and are not shown here.
      if (typeof v?.project === "string" && Array.isArray(v.rows)) {
        const owner = Array.isArray(v.ownerWait) ? v.ownerWait.map((r) => ({ ...r, who: "owner" })) : [];
        out[v.project.toLowerCase()] = [...v.rows, ...owner];
      }
    } catch { /* not a reading */ }
  }
  return out;
}

/** The Task numbers a session stands for: its branch's issue, and its agents' names ("application-architect-346"). */
const TASK_NAME = /-(\d+)(?:-\d+)?$/;
export function liveTasks(sessions) {
  const live = new Set();
  for (const s of sessions) {
    const repo = String(s.repo ?? "").toLowerCase();
    if (s.issue) live.add(`${repo}#${s.issue}`);
    for (const a of [...s.agents, ...s.kids]) {
      const m = TASK_NAME.exec(a.name ?? "");
      if (m) live.add(`${repo}#${m[1]}`);
    }
  }
  return live;
}

/** Who a Task waits on, in words for a person. `who` is the broker's: owner, process, lead, "Task #N", "Question #N". */
export function waitText(who) {
  if (who === "owner") return "Waiting on you";
  if (who === "process") return "Waiting on the process";
  if (who === "lead") return "Waiting for its lead to start";
  return `Waiting on ${who}`;
}

/** One waiting row for each Task under work that none of `sessions` stands for. title: (repo, number) -> its title. */
export function waitingRows(underWork, sessions, title = () => "") {
  const live = liveTasks(sessions), repos = new Map(sessions.filter((s) => s.repo).map((s) => [s.repo.toLowerCase(), s.repo]));
  const rows = [];
  for (const [slug, found] of Object.entries(underWork ?? {})) {
    // A project with no session open (its Director is not running) is not on the panel at all.
    const repo = repos.get(slug);
    if (!repo) continue;
    for (const r of found) {
      if (live.has(`${slug}#${r.issue}`)) continue;
      rows.push({ repo, group: repo.split("/")[1] ?? repo, issue: r.issue, title: title(repo, r.issue) || "", text: waitText(r.who),
        since: r.since ? r.since * 1000 : null, who: r.who, place: r.place, position: r.position ?? null,
        reason: (r.position ? `Queue position ${r.position}${r.waitsFor ? `, waiting for ${r.waitsFor}` : ""}. ` : "") + (r.reason ?? "") });
    }
  }
  return rows;
}

/** Who a Task waits on, as the short tail of "waiting on ...". */
export function waitOn(who) {
  if (who === "owner") return "you";
  if (who === "process") return "the process";
  if (who === "lead") return "its lead to start";
  return String(who);
}

/** The order of a waiting list: on you, then its lead to start, then Tasks and Questions, then the process. */
const waitRank = (who) => (who === "owner" ? 0 : who === "lead" ? 1 : who === "process" ? 3 : 2);

/** Rows in display order: by who they wait on, oldest first within each, an unknown age last. */
export function sortWaiting(rows) {
  return [...rows].sort((a, b) => waitRank(a.who) - waitRank(b.who) || (a.since ?? Infinity) - (b.since ?? Infinity) || a.issue - b.issue);
}

/** "3 on you · 2 waiting to start · 9 on the process · 5 on other Tasks", leaving out a reason nobody has. */
export function waitSummary(rows) {
  const n = [0, 0, 0, 0];
  for (const r of rows) n[waitRank(r.who)]++;
  return [[n[0], "on you"], [n[1], "waiting to start"], [n[3], "on the process"], [n[2], "on other Tasks"]]
    .filter(([c]) => c).map(([c, l]) => `${c} ${l}`).join(" · ");
}

/** A short age: "5m", "2h", "3d"; "" when unknown. */
export function waitAge(ms, now = Date.now()) {
  if (!ms) return "";
  const m = Math.max(0, Math.floor((now - ms) / 60000));
  return m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m / 60)}h` : `${Math.floor(m / 1440)}d`;
}
