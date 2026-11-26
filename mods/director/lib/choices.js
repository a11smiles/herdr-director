// Reads the choices off a waiting agent's screen. Pure: no app services.

/** Reads the choices off a harness prompt's screen: numbered ("1. Yes") or a plain list with a
 *  marker on the highlighted line ("❯ No, exit"). Each choice carries the keys that pick it:
 *  its number, or arrows to move the marker and then enter. Null when no prompt is found. */
export function parseChoices(screen) {
  const lines = String(screen ?? "").split("\n").map((l) => l.replace(/\s*[│┃]\s*$/, "").replace(/^(\s*)[│┃]/, "$1 ").replace(/\s+$/, ""));
  const mark = /^(\s*)([❯›❱▸▶>])\s+(\S.*)$/;
  const num = /^(\s*)(?:[❯›❱▸▶>]\s*)?(\d{1,2})[.)]\s+(\S.*)$/;
  const tone = (label) => (/^(yes|allow|trust|approve|accept|continue|ok)\b/i.test(label) ? "yes" : /^(no|deny|reject|cancel|decline|exit)\b/i.test(label) ? "no" : "other");
  let last = -1;
  for (let i = lines.length - 1; i >= 0 && last < 0; i--) if (num.test(lines[i]) || mark.test(lines[i])) last = i;
  if (last < 0) return null;
  const tail = lines.slice(Math.max(0, last - 12)).join("\n");
  const cancel = /esc(?:ape)?\s+to\s+(?:cancel|exit|go back|dismiss)/i.test(tail) ? "esc" : null;
  // "Type a number …, then press Enter": the digit is only typed, so it needs an Enter. Claude's own menus act on
  // the digit alone, and an extra Enter there could answer the next prompt.
  const submit = /type (?:a number|your own)[^\n]*\benter\b/i.test(tail);
  // Numbered list: take the run of numbered lines that ends at the last one.
  if (num.test(lines[last])) {
    const opts = [];
    for (let i = last; i >= 0; i--) {
      const m = num.exec(lines[i]);
      if (m) opts.unshift({ label: m[3].trim(), keys: submit ? [m[2], "enter"] : [m[2]], tone: tone(m[3].trim()) });
      else if (lines[i].trim() === "" || /^\s{4,}\S/.test(lines[i])) continue; // wrapped text or a gap
      else break;
    }
    return opts.length ? { options: opts, cancel } : null;
  }
  // Marked list: the marker line and the lines lined up with it.
  let cur = -1;
  for (let i = last; i >= 0 && cur < 0; i--) if (mark.test(lines[i])) cur = i;
  const m0 = mark.exec(lines[cur]);
  const col = m0[1].length + m0[2].length + 1; // where the label text starts
  const rows = [];
  const lined = (l) => l.trim() !== "" && l.search(/\S/) === col && !/^\s*(enter|esc|press|use|↑|↓)/i.test(l.trim());
  for (let i = cur - 1; i >= 0 && lined(lines[i]); i--) rows.unshift(lines[i].trim());
  const at = rows.length;
  rows.push(m0[3].trim());
  for (let i = cur + 1; i < lines.length && lined(lines[i]); i++) rows.push(lines[i].trim());
  if (rows.length < 2) return null;
  const opts = rows.map((label, i) => ({ label, tone: tone(label),
    keys: [...Array(Math.abs(i - at)).fill(i > at ? "down" : "up"), "enter"] }));
  return { options: opts, cancel };
}
