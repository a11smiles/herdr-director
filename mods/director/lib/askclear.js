// Clears a director-ask alert the person answered some other way: by talking to the asking agent in its own
// terminal. Director can't see keystrokes, only `hc ls`: each terminal's parent, status and turn count. A new
// turn of the asking agent while its question is open means someone typed to it, unless the typing was one of
// hc's own notes, which it types into a parent whenever a child of it blocks, finishes or exits. So each child
// event allows one new turn (for a while), and only turns beyond those clear the agent's open asks. Erring
// towards a note leaves an alert up; erring the other way would end a question nobody answered. Pure.

const NOTE_WINDOW = 2 * 60 * 1000;
const isAsk = (t) => t.agent === "director-ask" && t.state !== "exited" && Boolean(t.parent);

/** One sweep. state: what the last sweep saw (start with {}); terms: `hc ls` terminals. Returns the new state and
 *  the asks to end (their addresses). */
export function sweepAsks(state, terms, now) {
  const prev = state ?? {};
  const kids = {}; // parent -> { address: status }
  for (const t of terms) if (t.parent && t.state !== "exited") (kids[t.parent] ??= {})[t.address] = t.status ?? "";
  const turns = Object.fromEntries(terms.map((t) => [t.address, Number(t.turn ?? 0)]));
  const parents = {}, clear = [];
  const askParents = new Set(terms.filter((t) => isAsk(t) && t.status === "blocked").map((t) => t.parent));
  for (const p of askParents) {
    if (!(p in turns)) continue; // the asking agent isn't listed: nothing to compare
    const was = prev.parents?.[p];
    const now_kids = kids[p] ?? {};
    // Child events since the last sweep: a child that's new, gone, or changed status (each may type a note).
    let events = 0;
    if (was) {
      for (const [a, st] of Object.entries(now_kids)) if (was.kids[a] !== st) events++;
      for (const a of Object.keys(was.kids)) if (!(a in now_kids)) events++;
    }
    let allow = was && now < was.until ? was.allow : 0;
    let until = was?.until ?? 0;
    if (events) { allow += events; until = now + NOTE_WINDOW; }
    let extra = 0;
    if (was && turns[p] > was.turn) {
      const delta = turns[p] - was.turn, used = Math.min(delta, allow);
      allow -= used; extra = delta - used;
    }
    if (extra > 0) for (const [a, st] of Object.entries(now_kids)) {
      const t = terms.find((x) => x.address === a);
      if (t && isAsk(t) && st === "blocked") clear.push(a);
    }
    parents[p] = { turn: turns[p], kids: now_kids, allow, until };
  }
  return { state: { parents }, clear };
}
