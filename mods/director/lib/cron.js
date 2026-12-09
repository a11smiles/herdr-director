// Cron for automation schedules: minute hour day-of-month month day-of-week, the same rules
// director/bin/director-automation runs them by. Presets are cron underneath.

function field(text, lo, hi) {
  const out = new Set();
  for (let part of text.split(",")) {
    if (!/^(?:\*|[0-9]+(?:-[0-9]+)?)(?:\/[0-9]+)?$/.test(part)) throw new Error(`Invalid cron field "${text}"`);
    let step = 1;
    if (part.includes("/")) { const [p, s] = part.split("/"); part = p; step = Number(s); }
    let a, b;
    if (part === "*") { a = lo; b = hi; }
    else if (part.includes("-")) { [a, b] = part.split("-").map(Number); }
    else { a = Number(part); b = step > 1 ? hi : a; }
    if (![a, b, step].every(Number.isInteger) || a < lo || b > hi || a > b || step < 1) throw new Error(`"${text}" isn't valid here (${lo}–${hi})`);
    for (let i = a; i <= b; i += step) out.add(i);
  }
  return out;
}

/** Parses a cron expression; throws with a reason when it isn't valid. */
export function parseCron(expr) {
  const f = String(expr ?? "").trim().split(/\s+/);
  if (f.length !== 5) throw new Error("A cron expression has 5 fields: minute hour day month weekday");
  const dow = field(f[4], 0, 7);
  if (dow.has(7)) { dow.delete(7); dow.add(0); }
  return { mi: field(f[0], 0, 59), ho: field(f[1], 0, 23), dom: field(f[2], 1, 31), mon: field(f[3], 1, 12), dow, domSet: f[2] !== "*", dowSet: f[4] !== "*" };
}

function matches(c, d) {
  if (!c.mi.has(d.getMinutes()) || !c.ho.has(d.getHours()) || !c.mon.has(d.getMonth() + 1)) return false;
  const day = c.dom.has(d.getDate()), wd = c.dow.has(d.getDay());
  return c.domSet && c.dowSet ? day || wd : day && wd;
}

/** The next time (ms) the expression comes due after `from`, within a year; null if never. */
export function nextCron(expr, from = Date.now()) {
  let c;
  try { c = parseCron(expr); } catch { return null; }
  const d = new Date(from); d.setSeconds(0, 0); d.setMinutes(d.getMinutes() + 1);
  const deadline = new Date(from);
  deadline.setFullYear(deadline.getFullYear() + 1);
  while (d <= deadline) {
    if (matches(c, d)) return d.getTime();
    // Skip whole hours or days that can't match, so a yearly schedule doesn't take 500k steps.
    const day = c.dom.has(d.getDate()), wd = c.dow.has(d.getDay());
    if (!c.mon.has(d.getMonth() + 1) || !(c.domSet && c.dowSet ? day || wd : day && wd)) {
      d.setHours(0, 0, 0, 0); d.setDate(d.getDate() + 1); continue;
    }
    if (!c.ho.has(d.getHours())) { d.setMinutes(0); d.setHours(d.getHours() + 1); continue; }
    d.setMinutes(d.getMinutes() + 1);
  }
  return null;
}

export const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const pad = (n) => String(n).padStart(2, "0");
const hhmm = (time) => { const m = /^(\d{1,2}):(\d{2})$/.exec(String(time ?? "").trim()); return m && Number(m[1]) < 24 && Number(m[2]) < 60 ? [Number(m[1]), Number(m[2])] : null; };

/** Presets as the form edits them, and the cron each one is. */
export const PRESETS = [
  ["minutes", "Every N minutes"], ["hours", "Every N hours"], ["daily", "Daily"], ["weekdays", "Weekdays"],
  ["weekly", "Weekly"], ["cron", "Cron"], ["once", "Once"],
];

/** A form's schedule ({ preset, n, time, day, cron, date }) as stored: { cron } or { once }. Throws when it's incomplete. */
export function toSchedule(f) {
  const n = Number(f.n);
  const t = hhmm(f.time);
  switch (f.preset) {
    case "minutes": if (!Number.isInteger(n) || n < 1 || n > 59) throw new Error("Minutes must be 1–59"); return { cron: n === 1 ? "* * * * *" : `*/${n} * * * *` };
    case "hours": if (!Number.isInteger(n) || n < 1 || n > 23) throw new Error("Hours must be 1–23"); return { cron: `0 ${n === 1 ? "*" : `*/${n}`} * * *` };
    case "daily": if (!t) throw new Error("Time must be HH:MM"); return { cron: `${t[1]} ${t[0]} * * *` };
    case "weekdays": if (!t) throw new Error("Time must be HH:MM"); return { cron: `${t[1]} ${t[0]} * * 1-5` };
    case "weekly": if (!t) throw new Error("Time must be HH:MM"); return { cron: `${t[1]} ${t[0]} * * ${Number(f.day) || 0}` };
    case "cron": parseCron(f.cron); return { cron: String(f.cron).trim().split(/\s+/).join(" ") };
    case "once": {
      const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(f.date ?? "").trim());
      if (!m || !t) throw new Error("Date must be YYYY-MM-DD and time HH:MM");
      return { once: new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), t[0], t[1]).getTime() };
    }
    default: throw new Error("Pick a schedule");
  }
}

/** The form fields for a stored schedule (reads presets back out of their cron). */
export function fromSchedule(s) {
  const base = { preset: "daily", n: "15", time: "09:00", day: 1, cron: "0 9 * * *", date: "" };
  if (!s) return base;
  if (s.once != null) { const d = new Date(s.once); return { ...base, preset: "once", date: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`, time: `${pad(d.getHours())}:${pad(d.getMinutes())}` }; }
  const c = s.cron ?? "", f = c.split(" ");
  let m;
  if (c === "* * * * *") return { ...base, preset: "minutes", n: "1", cron: c };
  if ((m = /^\*\/(\d+) \* \* \* \*$/.exec(c))) return { ...base, preset: "minutes", n: m[1], cron: c };
  if (c === "0 * * * *") return { ...base, preset: "hours", n: "1", cron: c };
  if ((m = /^0 \*\/(\d+) \* \* \*$/.exec(c))) return { ...base, preset: "hours", n: m[1], cron: c };
  if (f.length === 5 && /^\d+$/.test(f[0]) && /^\d+$/.test(f[1]) && f[2] === "*" && f[3] === "*") {
    const time = `${pad(f[1])}:${pad(f[0])}`;
    if (f[4] === "*") return { ...base, preset: "daily", time, cron: c };
    if (f[4] === "1-5") return { ...base, preset: "weekdays", time, cron: c };
    if (/^[0-7]$/.test(f[4])) return { ...base, preset: "weekly", time, day: Number(f[4]) % 7, cron: c };
  }
  return { ...base, preset: "cron", cron: c };
}

const clock = (h, m) => `${h % 12 || 12}:${pad(m)} ${h < 12 ? "AM" : "PM"}`;

/** "Weekdays at 9:00 AM", "Every 15 minutes", "Once, Nov 30 at 2:00 PM", or the cron itself. */
export function describe(s) {
  if (!s) return "No schedule";
  if (s.once != null) { const d = new Date(s.once); return `Once, ${d.toDateString().slice(4, 10)} at ${clock(d.getHours(), d.getMinutes())}`; }
  const f = fromSchedule(s), t = hhmm(f.time);
  switch (f.preset) {
    case "minutes": return f.n === "1" ? "Every minute" : `Every ${f.n} minutes`;
    case "hours": return f.n === "1" ? "Every hour" : `Every ${f.n} hours`;
    case "daily": return `Daily at ${clock(...t)}`;
    case "weekdays": return `Weekdays at ${clock(...t)}`;
    case "weekly": return `${DAYS[f.day]}s at ${clock(...t)}`;
    default: return `cron ${s.cron}`;
  }
}
