// Keeps one slow or hung background run from blocking every later one. Pure: no app services.

/** One run at a time. begin(force) returns a token, or null while a younger run is going; a run older than
 *  stuckMs (or any run, when force is true) is abandoned, and end(token) of an abandoned run does nothing. */
export function runGuard(stuckMs, now = Date.now) {
  let current = null, id = 0;
  return {
    begin(force = false) {
      if (current && !force && now() - current.at < stuckMs) return null;
      current = { id: ++id, at: now() };
      return current.id;
    },
    /** True if the token was the live run (and frees the guard); false for an abandoned one. */
    end(token) { if (current?.id !== token) return false; current = null; return true; },
    /** Forgets the current run, as if it had been abandoned: its end() changes nothing. For a run whose task is known to be gone. */
    reset() { current = null; },
    get running() { return current !== null; },
  };
}

/** One guarded run of `work` (a function returning a promise). state: { busy, error, last }. Returns "skipped"
 *  while a younger run is going, else "ok"; a failure is kept in state.error and rethrown. A run
 *  that was abandoned (forced over, or stuck) leaves state alone when it finally ends. */
export async function guardedRun(guard, state, { force = false, work, now = Date.now }) {
  const token = guard.begin(force);
  if (token === null) return "skipped";
  state.busy = true;
  let error = null;
  try { await work(); }
  catch (e) { error = e; }
  if (guard.end(token)) { state.busy = false; state.last = now(); state.error = error ? String(error.message ?? error) : null; }
  if (error) throw error;
  return "ok";
}
