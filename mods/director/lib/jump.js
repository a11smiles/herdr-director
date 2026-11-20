// The top bar's Jump search: fuzzy-matches sessions, issues and machines, best first.
import { machines } from "herdr";
import { S, cfg, allItems, workSessions, sessionLabel, machineName, machineRealName, projectKey } from "./store.js";
import { go, openSession, setPick } from "./nav.js";

export const JUMP_MIN = 3, JUMP_MAX = 5;

/**
 * How well `q` matches `text`, or 0 for no match. A whole substring beats letters found in
 * order; starting a word, and starting early, rank higher; scattered letters rank lowest.
 */
export function fuzzyScore(q, text) {
  const s = text.toLowerCase();
  const at = s.indexOf(q);
  if (at >= 0) {
    const wordStart = at === 0 || /[\s#/·._-]/.test(s[at - 1]);
    return 1000 + (wordStart ? 200 : 0) - Math.min(at, 100) - Math.min(s.length, 200) / 10;
  }
  // Letters in order: reward runs of adjacent letters and letters that start words.
  let score = 0, run = 0, j = 0;
  for (let i = 0; i < s.length && j < q.length; i++) {
    if (s[i] !== q[j]) { run = 0; continue; }
    run += 1; j += 1;
    score += 10 * run + (i === 0 || /[\s#/·._-]/.test(s[i - 1]) ? 15 : 0);
  }
  return j === q.length ? Math.max(1, score - Math.min(s.length, 200) / 10) : 0;
}

/** Up to JUMP_MAX results for `query`, each { key, kind, label, sub, score, open() }. */
export function jumpResults(query) {
  const q = query.trim().toLowerCase();
  if (q.length < JUMP_MIN) return [];
  const out = [];
  const add = (r, ...texts) => {
    const score = Math.max(...texts.filter(Boolean).map((x) => fuzzyScore(q, x)));
    if (score > 0) out.push({ ...r, score });
  };

  const sessions = workSessions();
  const withSession = new Set();
  for (const s of sessions) {
    if (s.repo && s.issue) withSession.add(`${s.repo}#${s.issue}`);
    add({ key: `s:${s.id}`, kind: "Session", label: sessionLabel(s), sub: [s.group, machineName(s.machine), s.branch].filter(Boolean).join(" · "),
      open: () => openSession(s.id) },
      sessionLabel(s), s.space?.name, s.branch, s.repo, machineName(s.machine));
  }

  // Issues on the projects Director tracks. One with a session opens that instead (above).
  const keyOf = new Map(cfg().projects.filter((p) => S.projects[projectKey(p)]).map((p) => [S.projects[projectKey(p)], projectKey(p)]));
  const isQ = (it) => it.type === cfg().types.question;
  for (const it of allItems()) {
    const k = `${it.repo}#${it.number}`;
    if (withSession.has(k) || !it.repo) continue;
    const repoShort = it.repo.split("/")[1];
    add({ key: `i:${k}`, kind: isQ(it) ? "Question" : "Issue", label: `#${it.number} ${it.title}`,
      sub: [repoShort, it.type, it.status, it.iteration?.title].filter(Boolean).join(" · "),
      open: () => {
        if (isQ(it)) { setPick("q.sel", k); go("questions"); return; }
        const pk = keyOf.get(it.project);
        if (pk) setPick("board.project", pk);
        setPick("board.iter", "all"); setPick("board.type", "all"); setPick("board.card", k);
        go("board");
      } },
      `#${it.number} ${it.title}`, `${repoShort}#${it.number}`, String(it.number));
  }

  for (const m of machines()) {
    const name = m.name ?? "";
    add({ key: `m:${name}`, kind: "Machine", label: machineName(m.name), sub: m.layout === "unavailable" ? "unavailable" : machineRealName(m.name),
      open: () => { setPick("machine", name); go("machines"); } },
      machineName(m.name), machineRealName(m.name));
  }

  // Sessions, then issues, then machines, when two score the same.
  const order = { Session: 0, Issue: 1, Question: 1, Machine: 2 };
  return out.sort((a, b) => b.score - a.score || order[a.kind] - order[b.kind] || a.label.localeCompare(b.label)).slice(0, JUMP_MAX);
}
