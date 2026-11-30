// The app's hc() resolves with { code, stdout, stderr } and never throws, so a refused command looks like success
// unless its code is checked. Pure: no app services.

/** The command's stdout when it worked; otherwise throws with hc's own message (its JSON error, else the last line). */
export function hcOk(r) {
  if (r?.code === 0) return r.stdout ?? "";
  for (const text of [r?.stdout, r?.stderr]) {
    try { const m = JSON.parse(text ?? "")?.error?.message; if (m) throw new Error(m); }
    catch (e) { if (!(e instanceof SyntaxError)) throw e; }
  }
  throw new Error(String(r?.stderr || r?.stdout || "hc failed").trim().split("\n").pop());
}

/** hc's arguments for a reply the person typed to a waiting agent: pasted and submitted with Enter, even though
 *  the program is blocked on its prompt (answering that prompt is the point). */
export const replyArgs = (address, text) => ["send", "--force", address, text];
