// What GitHub bills for the repositories Director watches: the organization billing usage report
// (Actions minutes, Code Quality AI credits and licenses, Code Security, Secret Protection, and Copilot
// when an organization pays for it), as metered line items with their net amounts. Read with the
// REST API (`gh api organizations/<org>/settings/billing/usage?year=&month=`), cached per owner in
// <dir>/<owner>.json, and kept up to date about every 6 hours: GitHub updates the report a few times a day.
//
// A personal account's repositories cost nothing here: the owner's own Actions and Copilot are free
// (GitHub staff), so user-owned repositories are skipped rather than read.
export const MONTHS_BACK = 13;                 // ROI's longest view: 180 days and the 180 before it
export const CURRENT_EVERY = 6 * 3600000;      // the current month, and last month until it settles
export const SETTLE_DAYS = 5;                  // last month's report can still change for a few days
export const ERROR_RETRY = 6 * 3600000;
export const SCHEMA = 1;

const monthKey = (y, m) => `${y}-${String(m).padStart(2, "0")}`;
/** The months from `back` months ago to this one, oldest first: [{ key, year, month }]. */
export function monthsUpTo(now, back = MONTHS_BACK) {
  const d = new Date(now);
  const out = [];
  for (let i = back - 1; i >= 0; i--) {
    const t = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() - i, 1));
    out.push({ key: monthKey(t.getUTCFullYear(), t.getUTCMonth() + 1), year: t.getUTCFullYear(), month: t.getUTCMonth() + 1, start: t.getTime() });
  }
  return out;
}

/** One usage line, compacted: day (ms), product, sku, repo ("" for organization-wide lines), quantity, unit, net and gross $. */
export const compactItem = (i) => ({
  at: Date.parse(i.date) || 0, product: i.product ?? "", sku: i.sku ?? "", repo: i.repositoryName ?? "",
  qty: Number(i.quantity) || 0, unit: i.unitType ?? "", net: Number(i.netAmount) || 0, gross: Number(i.grossAmount) || 0,
});

export function createBilling(deps, share = {}) {
  const B = { owners: share.owners ?? {}, busy: false, listeners: new Set(), texts: {} };
  const path = (owner) => `${deps.dir()}/${owner}.json`;
  const empty = (owner) => ({ schemaVersion: SCHEMA, owner, kind: null, months: {}, error: null, errorAt: 0, syncedAt: 0 });
  const tell = (owner) => { for (const f of B.listeners) { try { f(owner); } catch { /* a listener's problem */ } } };

  async function load(owner) {
    if (B.owners[owner]) return B.owners[owner];
    let doc = null;
    try { const text = await deps.readTextFile(path(owner)); doc = text ? JSON.parse(text) : null; } catch { doc = null; }
    B.owners[owner] = doc?.schemaVersion === SCHEMA && doc.owner === owner ? doc : empty(owner);
    return B.owners[owner];
  }
  async function save(owner) {
    try { await deps.writeTextFile(path(owner), JSON.stringify(B.owners[owner])); } catch { /* next time */ }
  }
  const api = async (p) => JSON.parse(await deps.gh(["api", "-X", "GET", p]));

  /** Which months need reading now. */
  function due(doc, now) {
    const months = monthsUpTo(now);
    const cur = months[months.length - 1].key, prev = months[months.length - 2]?.key;
    const settledPrev = now - months[months.length - 1].start > SETTLE_DAYS * 86400000;
    return months.filter(({ key }) => {
      const m = doc.months[key];
      if (!m) return true;
      if (key === cur || (key === prev && !m.final)) return now - m.at >= CURRENT_EVERY;
      return false;
    }).map((m) => ({ ...m, final: m.key !== cur && (m.key !== prev || settledPrev) }));
  }

  async function syncOwner(owner, now) {
    const doc = await load(owner);
    if (doc.error && now - doc.errorAt < ERROR_RETRY) return { skipped: "error" };
    let changed = false;
    try {
      if (!doc.kind) { doc.kind = (await api(`users/${owner}`)).type === "Organization" ? "org" : "user"; changed = true; }
      if (doc.kind !== "org") { if (changed) await save(owner); return { kind: doc.kind, changed }; }
      for (const m of due(doc, now)) {
        const r = await api(`organizations/${owner}/settings/billing/usage?year=${m.year}&month=${m.month}`);
        const items = (r.usageItems ?? []).map(compactItem);
        const before = doc.months[m.key];
        if (!before || JSON.stringify(before.items) !== JSON.stringify(items)) changed = true;
        doc.months[m.key] = { at: now, final: m.final, items };
      }
      // Months that dropped out of the window go.
      const keep = new Set(monthsUpTo(now).map((m) => m.key));
      for (const k of Object.keys(doc.months)) if (!keep.has(k)) { delete doc.months[k]; changed = true; }
      doc.error = null; doc.errorAt = 0;
    } catch (e) {
      // The report needs an organization owner or billing manager; keep the reason so the view can say it.
      doc.error = String(e?.message ?? e).slice(0, 300); doc.errorAt = now; changed = true;
    }
    doc.syncedAt = now;
    await save(owner);
    if (changed) tell(owner);
    return { kind: doc.kind, changed, error: doc.error };
  }

  /** Brings each owner's report up to date (never two runs at once). Cheap when nothing is due. */
  async function syncAll(owners, now = Date.now()) {
    if (B.busy) return null;
    B.busy = true;
    const out = {};
    try { for (const o of [...new Set(owners)].filter(Boolean)) out[o] = await syncOwner(o, now); }
    finally { B.busy = false; }
    return out;
  }

  /** Loads the saved reports (no network) and tells the listeners, so a restart shows costs at once. */
  async function loadAll(owners) {
    for (const o of [...new Set(owners)].filter(Boolean)) { const d = await load(o); if (d.syncedAt) tell(o); }
  }

  return {
    B, syncAll, loadAll, load,
    onChanged: (f) => { B.listeners.add(f); return () => B.listeners.delete(f); },
    owner: (o) => B.owners[o] ?? null,
    /** Every usage line for these owners, newest month last. */
    items: (owners) => [...new Set(owners)].flatMap((o) => Object.keys(B.owners[o]?.months ?? {}).sort().flatMap((k) => B.owners[o].months[k].items)),
  };
}

/**
 * GitHub's billed cost in [pStart, pEnd): lines dated inside it, for the watched repositories (by name)
 * and the organization-wide lines (licenses, which name no repository; their sum is also returned as orgWide).
 * Grouped by product for the view.
 */
export function githubCost(items, repoNames, pStart, pEnd) {
  const names = new Set(repoNames);
  const byProduct = {};
  let total = 0, orgWide = 0;
  for (const i of items ?? []) {
    if (!(i.at >= pStart && i.at < pEnd)) continue;
    if (i.repo && !names.has(i.repo)) continue;
    if (!i.net) continue;
    total += i.net;
    if (!i.repo) orgWide += i.net; // names no repository: it can't be put on one project
    const k = PRODUCT_NAMES[i.product] ?? i.product;
    byProduct[k] = (byProduct[k] ?? 0) + i.net;
  }
  return { total, byProduct, orgWide };
}
export const PRODUCT_NAMES = { actions: "Actions", code_quality: "Code Quality", ghas: "Advanced Security", copilot: "Copilot", packages: "Packages", git_lfs: "Git LFS", codespaces: "Codespaces" };
