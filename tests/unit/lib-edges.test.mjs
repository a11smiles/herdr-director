// Pure lib edge inputs: hc results, plain dates, cron schedules, prompt choices and fuzzy scores.
import { test } from "node:test";
import assert from "node:assert/strict";
import { hcOk, replyArgs } from "../../mods/director/lib/hcresult.js";
import { dateOnly, addDays, rangeLabel } from "../../mods/director/lib/dates.js";
import { parseCron, nextCron, toSchedule, fromSchedule, describe } from "../../mods/director/lib/cron.js";
import { parseChoices } from "../../mods/director/lib/choices.js";

test("hcOk returns stdout on success and throws hc's own message otherwise", () => {
  assert.equal(hcOk({ code: 0, stdout: "out" }), "out");
  assert.equal(hcOk({ code: 0 }), "");
  assert.throws(() => hcOk({ code: 1, stdout: JSON.stringify({ error: { message: "no such terminal" } }) }), /no such terminal/);
  assert.throws(() => hcOk({ code: 1, stdout: "{}", stderr: JSON.stringify({ error: { message: "from stderr" } }) }), /from stderr/);
  assert.throws(() => hcOk({ code: 1, stderr: "first\nlast line" }), /^Error: last line$/);
  assert.throws(() => hcOk({ code: 2, stdout: "only stdout" }), /only stdout/);
  assert.throws(() => hcOk(undefined), /hc failed/);
  assert.deepEqual(replyArgs("t1", "yes"), ["send", "--force", "t1", "yes"]);
});

test("dateOnly reads plain dates as local days and refuses impossible ones; ranges span the duration", () => {
  assert.equal(new Date(dateOnly("2026-11-09")).getDate(), 9);
  assert.ok(Number.isNaN(dateOnly("2026-02-30")));
  assert.ok(Number.isNaN(dateOnly(undefined)));
  assert.ok(Number.isNaN(dateOnly("nope")));
  assert.equal(new Date(addDays(dateOnly("2026-11-30"), 1)).getMonth(), 11);
  assert.equal(rangeLabel({ startDate: "2026-11-09", duration: 14 }), "Nov 9 – Nov 22");
});

test("parseCron rejects a short expression; nextCron finds the next time, skips impossible days and gives up after a year", () => {
  assert.throws(() => parseCron("* * *"), /5 fields/);
  assert.throws(() => parseCron(undefined), /5 fields/);
  assert.equal(parseCron("0 0 * * 7").dow.has(0), true);
  const from = new Date(2026, 0, 5, 10, 30).getTime();
  assert.equal(new Date(nextCron("15 11 * * *", from)).getHours(), 11);
  assert.equal(new Date(nextCron("0 9 * * 1", from)).getDay(), 1);
  assert.equal(new Date(nextCron("0 0 13 * 5", from)).getTime() > from, true);
  assert.equal(nextCron("0 0 31 2 *", from), null);
  assert.equal(nextCron("bad", from), null);
  assert.equal(new Date(nextCron("0 3 1 6 *", from)).getMonth(), 5);
});

test("toSchedule builds each preset's cron or once time and refuses incomplete forms", () => {
  const t = (f) => toSchedule({ n: "1", time: "09:05", day: 2, cron: "*/5 * * * *", date: "2026-03-04", ...f });
  assert.deepEqual([t({ preset: "minutes" }), t({ preset: "minutes", n: "5" }), t({ preset: "hours" }), t({ preset: "hours", n: "6" })].map((x) => x.cron), ["* * * * *", "*/5 * * * *", "0 * * * *", "0 */6 * * *"]);
  assert.deepEqual([t({ preset: "daily" }), t({ preset: "weekdays" }), t({ preset: "weekly" }), t({ preset: "weekly", day: "x" })].map((x) => x.cron), ["5 9 * * *", "5 9 * * 1-5", "5 9 * * 2", "5 9 * * 0"]);
  assert.equal(t({ preset: "cron", cron: "  0   1 * * * " }).cron, "0 1 * * *");
  assert.equal(new Date(t({ preset: "once" }).once).getMonth(), 2);
  for (const bad of [{ preset: "minutes", n: "0" }, { preset: "minutes", n: "60" }, { preset: "hours", n: "24" }, { preset: "daily", time: "25:00" }, { preset: "weekdays", time: "" }, { preset: "weekly", time: "9" }, { preset: "once", date: "x" }, { preset: "once", time: "" }, { preset: "cron", cron: "x" }, { preset: "nope" }]) assert.throws(() => t(bad), undefined, JSON.stringify(bad));
});

test("fromSchedule reads presets back out of a cron, and describe says them in words", () => {
  const cases = [[null, "daily", "No schedule"], [{ cron: "* * * * *" }, "minutes", "Every minute"], [{ cron: "*/15 * * * *" }, "minutes", "Every 15 minutes"], [{ cron: "0 * * * *" }, "hours", "Every hour"], [{ cron: "0 */4 * * *" }, "hours", "Every 4 hours"],
    [{ cron: "30 14 * * *" }, "daily", "Daily at 2:30 PM"], [{ cron: "0 9 * * 1-5" }, "weekdays", "Weekdays at 9:00 AM"], [{ cron: "0 0 * * 0" }, "weekly", "Sundays at 12:00 AM"], [{ cron: "0 9 * * 7" }, "weekly", "Sundays at 9:00 AM"], [{ cron: "5 4 1 * *" }, "cron", "cron 5 4 1 * *"], [{}, "cron", "cron undefined"]];
  for (const [s, preset, words] of cases) { assert.equal(fromSchedule(s).preset, preset, JSON.stringify(s)); assert.equal(describe(s), words); }
  const once = new Date(2026, 10, 30, 14, 0).getTime();
  assert.deepEqual([fromSchedule({ once }).date, fromSchedule({ once }).time], ["2026-11-30", "14:00"]);
  assert.equal(describe({ once }), "Once, Nov 30 at 2:00 PM");
});

test("parseChoices reads numbered and marked prompts, cancel hints and typed-number prompts, and refuses plain text", () => {
  assert.equal(parseChoices(undefined), null);
  assert.equal(parseChoices("just text\nno list"), null);
  const numbered = parseChoices("Do it?\n│ 1. Yes │\n│ 2. Yes, always │\n    wrapped line\n│ 3. No │\nEsc to cancel");
  assert.deepEqual(numbered.options.map((o) => [o.label, o.keys, o.tone]), [["Yes", ["1"], "yes"], ["Yes, always", ["2"], "yes"], ["No", ["3"], "no"]]);
  assert.equal(numbered.cancel, "esc");
  const typed = parseChoices("Pick\n1) Alpha\n2) Beta\nType a number then press Enter");
  assert.deepEqual(typed.options[0].keys, ["1", "enter"]);
  assert.equal(typed.cancel, null);
  const marked = parseChoices("Choose\n  Trust this folder\n❯ No, exit\n  Other thing\nenter to confirm");
  assert.deepEqual(marked.options.map((o) => o.keys), [["up", "enter"], ["enter"], ["down", "enter"]]);
  assert.equal(parseChoices("❯ only one"), null);
  assert.equal(parseChoices("1. first\nplain line in between\n2. second").options.length, 1);
});
