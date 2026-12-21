// Tasks the process has under work that have no terminal right now: waiting on you, on the process, on another Task
// or on a Question. The control panel shows them as waiting rows so a Task never vanishes between two leads.
//
// The rows come from the process broker's read-only `under-work` command (.process/runtime/foresee.py), one JSON line
// per registered project, read by a shell because the broker's files are outside the roots a mod's `fs` may read.

/** Prints each registered project's under-work JSON line; a broker that lacks the command prints nothing. */
export const UNDER_WORK_SCRIPT = 'for f in "$HOME"/.process/brokers/*.json; do [ -f "$f" ] && python3 -B "$HOME/.process/bin/process-broker" under-work --config "$f" 2>/dev/null; done; true';

/** The script's output as { "owner/repo": [row] }. A line that is no JSON or names no project is skipped. */
export function parseUnderWork(stdout) {
  const out = {};
  for (const line of String(stdout ?? "").split("\n")) {
    try {
      const v = JSON.parse(line);
      if (typeof v?.project === "string" && Array.isArray(v.rows)) out[v.project.toLowerCase()] = v.rows;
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
    for (const r of found) {
      if (live.has(`${slug}#${r.issue}`)) continue;
      const repo = repos.get(slug) ?? slug;
      rows.push({ repo, group: repo.split("/")[1] ?? repo, issue: r.issue, title: title(repo, r.issue) || "", text: waitText(r.who),
        since: r.since ? r.since * 1000 : null, reason: r.reason ?? "", who: r.who, place: r.place });
    }
  }
  return rows;
}
