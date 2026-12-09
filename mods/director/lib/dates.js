// GitHub's iteration starts and the project's Start/Target dates are plain dates ("2026-11-09"). Date.parse reads
// those as midnight UTC, which is the evening before in the Americas, so every label, range and "current
// iteration" check built on it was a day early there. Director reads them as the local day instead.
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "2026-11-09" -> that day at local midnight (ms); NaN when it isn't a date. */
export function dateOnly(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s ?? ""));
  if (!m) return NaN;
  const year = Number(m[1]), month = Number(m[2]) - 1, day = Number(m[3]);
  const date = new Date(2000, 0, 1);
  date.setFullYear(year, month, day);
  return date.getFullYear() === year && date.getMonth() === month && date.getDate() === day
    ? date.getTime() : NaN;
}

/** The local midnight n whole days after a local midnight (a day is 23 or 25 hours when the clocks change). */
export function addDays(ms, n) {
  const d = new Date(ms);
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n).getTime();
}

const label = (ms) => { const d = new Date(ms); return `${MONTHS[d.getMonth()]} ${d.getDate()}`; };

/** "Nov 9 – Nov 25": an iteration's first and last day. */
export const rangeLabel = (i) => `${label(dateOnly(i.startDate))} – ${label(addDays(dateOnly(i.startDate), i.duration - 1))}`;
