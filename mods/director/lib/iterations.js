// Keeping each item's copy of its iteration current. Pure.

/** Items carry a copy of their iteration (title, start, length) from when they were read, and editing an iteration in
 *  GitHub doesn't touch its items, so an incremental read would keep the old copy. Re-apply the project's current
 *  iteration definitions (by id) to every item. Returns true if anything changed. */
export function refreshIterations(items, field) {
  const cfgs = field?.configuration;
  const byId = new Map([...(cfgs?.iterations ?? []), ...(cfgs?.completedIterations ?? [])].map((i) => [i.id, i]));
  let changed = false;
  for (const it of items) {
    const cur = it.iteration && byId.get(it.iteration.id);
    if (cur && (cur.title !== it.iteration.title || cur.startDate !== it.iteration.startDate || cur.duration !== it.iteration.duration)) {
      it.iteration = { id: cur.id, title: cur.title, startDate: cur.startDate, duration: cur.duration }; changed = true;
    }
  }
  return changed;
}


/** The iterations a project defines (current and upcoming, then completed), as { id, title, startDate, duration }. */
export function definedIterations(field) {
  const c = field?.configuration;
  return [...(c?.iterations ?? []), ...(c?.completedIterations ?? [])].filter((i) => i?.title && i.startDate);
}
