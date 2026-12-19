// State that outlives a module version. The engine keeps every version of a module's code (and what its module-level
// variables hold) alive after a save, so a big structure built per version is paid for once per save until the engine
// restarts. What is expensive and plain data (the GitHub snapshots, the session ledger, the project items) is kept
// here, once, and every version uses the same object; what is derived from it (models, parsed caches) is per version
// and its release function is registered here, so the next version to take over empties the old one's.
// The registry is on globalThis (the one engine) and holds no code of its own: a version that can't see it just
// keeps its own copy, as before.

const K = (globalThis.__directorKeep ??= { state: {}, seq: 0, releases: [] });
K.unstick ??= []; // a registry made by a build without this field (a rollback, a half-written save) still works

/** The state called `name`, made by `make` the first time any version asks. */
export const keep = (name, make) => (K.state[name] ??= make());

/** This module version's number: later saves get higher numbers, so an older version can tell it was replaced. */
export const nextVersion = () => (K.seq += 1);

/** Registers how this version of `name` lets go of what it derived: fn("old") when a newer version takes over (drop it all),
 *  fn("trim") for a version still in use (drop only what it can build again without waiting for anything). */
export function onRelease(name, version, fn) { K.releases.push({ name, version, fn }); }

/** Runs and forgets the release of every version older than the newest one registered for its name. */
export function releaseOld() {
  const newest = new Map();
  for (const r of K.releases) if (!newest.has(r.name) || r.version > newest.get(r.name).version) newest.set(r.name, r);
  const old = K.releases.filter((r) => newest.get(r.name) !== r);
  K.releases = K.releases.filter((r) => newest.get(r.name) === r);
  for (const r of old) { try { r.fn("old"); } catch { /* a version that is already gone */ } }
  return old.length;
}

/** Registers how this version of `name` clears the in-flight flags it keeps (busy, loading, building, a guard's current run).
 *  A task the engine stops on a reload never reaches its `finally`, so a flag it set stays set while the module lives on. */
export function onUnstick(name, version, fn) {
  K.unstick = K.unstick.filter((r) => !(r.name === name && r.version === version));
  K.unstick.push({ name, version, fn });
  const mine = K.unstick.filter((r) => r.name === name).sort((a, b) => b.version - a.version);
  for (const r of mine.slice(8)) K.unstick = K.unstick.filter((x) => x !== r); // keeps the newest few: the live version is among them
}

/** The loops are (re)starting, so nothing started by an earlier owner can be trusted to still be running: every registered
 *  version clears its flags. Returns how many ran. */
export function unstickAll() {
  let n = 0;
  for (const r of K.unstick.slice()) { try { r.fn(); n += 1; } catch { /* a version that is already gone */ } }
  return n;
}

export const releaseCount = () => K.releases.length;

/** Runs every release in the registry, keeping them registered: the current versions drop what they can derive again
 *  (after an out-of-memory error, before a retry). */
export function trimAll() {
  for (const r of K.releases) { try { r.fn("trim"); } catch { /* best effort */ } }
}

/** An out-of-memory failure as it reaches a catch: the engine says so in words, or throws nothing readable at all. */
export const isOom = (e) => e == null || /out of memory/i.test(String(e?.message ?? e)) || String(e?.message ?? e) === "null";
