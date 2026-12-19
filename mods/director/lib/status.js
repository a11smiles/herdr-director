// Status names, compared the way people write them. The config's statuses (cfg().statuses.work, wip, done and
// question) and GitHub's option names ("In progress" vs "In Progress") rarely agree on case or stray spaces, so every
// comparison of one with the other goes through here: case and surrounding whitespace never matter. What is shown is
// the project's own spelling (its option's name, or the item's status), never the config's.

/** The comparison form of a status name: trimmed and lower-cased ("" for none). */
export const statusKey = (s) => (s == null ? "" : String(s).trim().toLowerCase());

/** True when two status names are the same status (a missing one is never the same as anything). */
export const sameStatus = (a, b) => { const k = statusKey(a); return k !== "" && k === statusKey(b); };

/** True when `name` is one of `list`. */
export const statusIn = (list, name) => (list ?? []).some((n) => sameStatus(n, name));

/** The position of `name` in `list`, -1 when it is not there. */
export const statusIndex = (list, name) => (list ?? []).findIndex((n) => sameStatus(n, name));

/** A set of status names that answers has() by comparison form. */
export function statusSet(list) {
  const keys = new Set((list ?? []).map(statusKey).filter(Boolean));
  return { has: (name) => keys.has(statusKey(name)), size: keys.size };
}

/** The option of a project's Status field that `name` names, in the project's spelling; null when it has none. */
export const optionNamed = (options, name) => (options ?? []).find((o) => sameStatus(o.name, name)) ?? null;

/**
 * The configured statuses that the project has, each as the project's own spelling, in the config's order and
 * without repeats. `wanted` is a list of config names; `options` is the project's Status options.
 */
export function ownNames(wanted, options) {
  const out = [], seen = new Set();
  for (const n of wanted ?? []) {
    const o = optionNamed(options, n);
    if (o && !seen.has(statusKey(o.name))) { seen.add(statusKey(o.name)); out.push(o.name); }
  }
  return out;
}

/** The value kept under `name` in an object keyed by status names (snapshot counts), whatever its spelling; sums repeats. */
export function countFor(obj, name) {
  const k = statusKey(name);
  let total, found = false;
  for (const key of Object.keys(obj ?? {})) if (statusKey(key) === k) { total = (total ?? 0) + (Number(obj[key]) || 0); found = true; }
  return found ? total : undefined;
}

/** The earliest time kept under `name` in an object keyed by status names (when an item was first seen there); null when none. */
export function firstAt(obj, name) {
  const k = statusKey(name);
  let best = null;
  for (const key of Object.keys(obj ?? {})) if (statusKey(key) === k && obj[key] && (best === null || obj[key] < best)) best = obj[key];
  return best;
}
