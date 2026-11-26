// Keeps one slow or hung background run from blocking every later one. Pure: no app services.

/** withTimeout(promise, ms, label): the promise's result, or an Error after ms (the hung work is left behind). */
export function withTimeout(promise, ms, label) {
  let timer;
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(`${label} didn't finish in ${Math.round(ms / 1000)}s`)), ms); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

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
    get running() { return current !== null; },
  };
}
