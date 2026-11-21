// The ROI view's cost inputs (the "roi" key in director/config.json), as a dialog.
// Lists are typed one per line, so the dialog needs no add/remove rows.
import { div } from "gpui-kit";
import { h_flex, v_flex, InputState, TextareaState, Textarea } from "gpui-base";
import { theme, props, closeOverlay, run } from "herdr";
import { button, muted } from "../lib/ui.js";
import { cfg, toastError } from "../lib/store.js";
import { roiConf, saveRoiConf, configPath } from "../lib/roi.js";
import { label, field, choice } from "./dialogs.js";

const close = () => { const id = props()?.overlay; if (id) closeOverlay(id); };
const numOrNull = (s, what) => {
  const v = String(s ?? "").trim().replace(/[$,]/g, "");
  if (!v) return null;
  const n = Number(v);
  if (!Number.isFinite(n) || n < 0) throw new Error(`${what}: "${s}" isn't a number`);
  return n;
};
const lines = (s) => String(s ?? "").split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("#"));
const nums = (rhs, what, n) => {
  const parts = rhs.split("/").map((x) => x.trim());
  return parts.slice(0, n).map((p, i) => (p === "" ? null : numOrNull(p, `${what} (${i + 1})`)));
};

// "name = value" lines <-> config shapes.
const fmtLicenses = (ls) => (ls ?? []).map((l) => `${l.name} = ${l.monthly}`).join("\n");
const parseLicenses = (s) => lines(s).map((l) => {
  const i = l.lastIndexOf("=");
  if (i < 0) throw new Error(`Licenses: "${l}" needs "name = monthly"`);
  return { name: l.slice(0, i).trim(), monthly: numOrNull(l.slice(i + 1), `Licenses: ${l}`) ?? 0 };
});
const fmtPrices = (p) => Object.entries(p ?? {}).map(([m, v]) => `${m} = ${v.input ?? ""} / ${v.cachedInput ?? ""} / ${v.output ?? ""}`).join("\n");
const parsePrices = (s) => Object.fromEntries(lines(s).map((l) => {
  const i = l.indexOf("=");
  if (i < 0) throw new Error(`API prices: "${l}" needs "model = input / cachedInput / output"`);
  const [input, cachedInput, output] = nums(l.slice(i + 1), `API prices: ${l.slice(0, i).trim()}`, 3);
  const v = cachedInput != null ? { input: input ?? 0, cachedInput, output: output ?? 0 } : { input: input ?? 0, output: output ?? 0 };
  return [l.slice(0, i).trim(), v];
}));
// Overages: "YYYY-MM provider = amount", one per line.
const fmtOverages = (o) => (Array.isArray(o) ? o : []).map((x) => `${x.month ?? String(x.date ?? "").slice(0, 7)} ${x.provider ?? ""} = ${x.amount}`.replace(/  +/g, " ")).join("\n");
const parseOverages = (s) => lines(s).map((l) => {
  const m = /^(\d{4}-\d{2})\s+(.*?)\s*=\s*\$?([\d.,]+)$/.exec(l);
  if (!m) throw new Error(`Overages: "${l}" needs "YYYY-MM provider = amount", e.g. "2026-11 Claude = 45"`);
  return { month: m[1], provider: m[2].trim() || "other", amount: numOrNull(m[3], `Overages: ${l}`) ?? 0 };
});
const fmtMinutes = (m) => ["question", "merge", "train", "alert"].map((k) => `${k} = ${m?.[k] ?? ""}`).join("\n");
const parseMinutes = (s) => Object.fromEntries(lines(s).map((l) => {
  const i = l.indexOf("=");
  const k = l.slice(0, i).trim().toLowerCase();
  if (i < 0 || !["question", "merge", "train", "alert"].includes(k)) throw new Error(`Minutes per event: "${l}" needs "question|merge|train|alert = minutes"`);
  return [k, numOrNull(l.slice(i + 1), `Minutes per event: ${k}`) ?? 0];
}));

const fmtMap = (m) => Object.entries(m ?? {}).map(([k, v]) => `${k} = ${v}`).join("\n");
const parseMap = (s, what) => Object.fromEntries(lines(s).map((l) => {
  const i = l.indexOf("=");
  if (i < 0) throw new Error(`${what}: "${l}" needs "local model = paid model"`);
  return [l.slice(0, i).trim(), l.slice(i + 1).trim()];
}));
const fmtLocalCost = (m) => Object.entries(m ?? {}).map(([k, v]) => `${k} = ${v.watts ?? ""} / ${v.kwhPrice ?? ""} / ${v.hardware ?? ""} / ${v.lifeMonths ?? ""}`).join("\n");
const parseLocalCost = (s) => Object.fromEntries(lines(s).map((l) => {
  const i = l.lastIndexOf("=");
  if (i < 0) throw new Error(`Local running cost: "${l}" needs "machine = watts / kWh price / hardware / life months"`);
  const [watts, kwhPrice, hardware, lifeMonths] = nums(l.slice(i + 1), `Local running cost: ${l.slice(0, i).trim()}`, 4);
  return [l.slice(0, i).trim(), { watts: watts ?? 0, kwhPrice: kwhPrice ?? 0, hardware: hardware ?? 0, lifeMonths: lifeMonths ?? 36 }];
}));

export const roiSettings = {
  init() {
    const c = roiConf();
    const inp = (placeholder, value) => InputState.new({ placeholder, value: value == null ? "" : String(value) });
    const area = (placeholder, value, rows = 3) => { const a = TextareaState.new({ placeholder, rows }); a.set_value(value ?? ""); return a; };
    this.rs = { busy: false, error: null, attribution: c.costAttribution === "tokens" ? "tokens" : "active", overageText: typeof c.overages === "number" ? String(c.overages || "") : "" };
    this.f = {
      licenses: area("Claude Max = 200\nCopilot Business = 19", fmtLicenses(c.licenses)),
      overages: area("2026-11 Claude = 45\n2026-11 Codex credits = 20", Array.isArray(c.overages) ? fmtOverages(c.overages) : (c.overages ? `${new Date().toISOString().slice(0, 7)} other = ${c.overages}` : "")),
      computeMonthly: inp("0", c.computeMonthly),
      loadedRate: inp("100", c.loadedRate),
      humanMinutes: area("question = 10\nmerge = 5\ntrain = 0\nalert = 2", fmtMinutes(c.humanMinutes), 4),
      oversightHoursWeekly: inp("e.g. 5", c.oversightHoursWeekly || ""),
      stabilizationDays: inp("28", (cfg().roi ?? {}).stabilizationDays),
      enablementLifeDays: inp("182", (cfg().roi ?? {}).enablementLifeDays),
      enablementLabels: inp("tooling, stream:tools", c.enablementLabels.join(", ")),
      baselineUnitCost: inp("e.g. 1400", c.baselineUnitCost),
      baselineNote: inp("How U₀ was derived: scope, period, method", c.baselineNote),
      apiEquivalent: area("claude-opus-5-5 = 15 / 1.5 / 75\nclaude-haiku-5-5 = 1 / 0.1 / 5", fmtPrices(c.apiEquivalent), 4),
      localDefaultDisplaces: inp("claude-haiku-5-5", c.localDefaultDisplaces),
      localDisplaces: area("qwen3-coder-30b-a3b = claude-sonnet-5-5", fmtMap(c.localDisplaces)),
      localCost: area("mac-studio = 120 / 0.15 / 4000 / 36", fmtLocalCost(c.localCost)),
    };
  },

  collect() {
    const f = this.f;
    const v = (k) => f[k].value();
    const labels = v("enablementLabels").split(",").map((x) => x.trim().toLowerCase()).filter(Boolean);
    const patch = {
      licenses: parseLicenses(v("licenses")),
      computeMonthly: numOrNull(v("computeMonthly"), "Compute") ?? 0,
      loadedRate: numOrNull(v("loadedRate"), "Loaded rate"),
      humanMinutes: parseMinutes(v("humanMinutes")),
      oversightHoursWeekly: numOrNull(v("oversightHoursWeekly"), "Oversight hours a week") ?? 0,
      // The sampled-hours inputs are retired: the owner's time is counted from events now.
      humanHoursMonthly: null, humanHoursPerOutcome: null, humanHoursNote: "",
      overages: parseOverages(v("overages")),
      stabilizationDays: numOrNull(v("stabilizationDays"), "Stabilization days") ?? undefined,
      enablementLifeDays: numOrNull(v("enablementLifeDays"), "Enablement life") ?? undefined,
      enablementLabels: labels.length ? labels : undefined,
      baselineUnitCost: numOrNull(v("baselineUnitCost"), "Baseline U₀"),
      baselineNote: v("baselineNote").trim(),
      apiEquivalent: parsePrices(v("apiEquivalent")),
      localDefaultDisplaces: v("localDefaultDisplaces").trim() || null,
      localDisplaces: parseMap(v("localDisplaces"), "Local displaces"),
      localCost: parseLocalCost(v("localCost")),
      costAttribution: this.rs.attribution,
    };
    if (patch.baselineUnitCost != null && !patch.baselineNote) throw new Error("Say how the baseline U₀ was derived (its scope and period): N isn't shown without it.");
    return patch;
  },

  render() {
    const t = theme(), rs = this.rs, f = this.f;
    const sect = (title, text) => v_flex().gap(4).pt(10).child(div().text_size(13.5).font_semibold().child(title)).when(Boolean(text), (el) => el.child(muted(text, 12)));
    // A field title with a (?) whose tooltip explains the input in plain words.
    const head = (lbl, help) => h_flex().gap(6).items_center().child(label(lbl))
      .when(Boolean(help), (el) => el.child(div().id(`rs-help-${lbl.replace(/[^a-z0-9]+/gi, "-").toLowerCase()}`).size(16).flex().items_center().justify_center()
        .rounded_full().border(1).border_color(t.input).text_size(10).font_semibold().text_color(t.dim).cursor_pointer().tooltip(help)
        .hover((st) => st.text_color(t.foreground).border_color(t.accent)).child("?")));
    const one = (lbl, key, hint, w, help) => v_flex().gap(6).flex_1().min_w(w ?? 150).child(head(lbl, help)).child(field(f[key], 30)).when(Boolean(hint), (el) => el.child(div().text_size(11.5).text_color(t.dim).child(hint)));
    const many = (lbl, key, hint, help) => v_flex().gap(6).child(head(lbl, help))
      .child(div().p(8).rounded(7).bg(t.canvas).border(1).border_color(t.input).text_size(12.5).font_family("JetBrains Mono").child(Textarea.new(f[key])))
      .when(Boolean(hint), (el) => el.child(div().text_size(11.5).text_color(t.dim).child(hint)));
    const save = (_e, hcx) => {
      if (rs.busy) return;
      let patch;
      try { patch = this.collect(); } catch (e) { rs.error = String(e?.message ?? e); hcx.notify(); return; }
      rs.busy = true; rs.error = null; hcx.notify();
      hcx.spawn(async (cx) => {
        try { await saveRoiConf(patch); close(); }
        catch (e) { rs.error = String(e?.message ?? e); rs.busy = false; toastError("Couldn't save the cost inputs", e); }
        cx.notify();
      });
    };
    return v_flex().size_full().bg(t.popover)
      .child(h_flex().h(52).px(20).items_center().border_b(1).border_color(t.border)
        .child(div().flex_1().text_size(15).font_semibold().child("ROI cost inputs"))
        .child(div().id("rs-x").cursor_pointer().text_color(t.dim).on_click(() => close()).child("✕")))
      .child(v_flex().id("rs-body").flex_1().min_h(0).overflow_y_scrollbar().px(24).py(16).gap(12)
        .child(v_flex().gap(6).p(12).rounded(9).bg(t.canvas).border(1).border_color(t.border)
          .child(div().text_size(12.5).font_semibold().child("How this works"))
          .child(muted("Unit cost U = everything agent delivery cost you in the period (TCAD) ÷ the PRs that were accepted and held (A). TCAD is five lines: licenses (what you pay for plans), overages (anything billed beyond them), compute (CI), your own time, and enablement (the tooling work that makes agents useful, spread over its life). Agents running 24/7 cost you their plans and overages, not hours: only your time is C_hum.", 12))
          .child(muted("Hover any (?) for what a field means. Monthly figures are spread over the period you pick in the view. Everything is saved under \"roi\" in director/config.json.", 12)))
        .child(sect("What you pay · C_lic, C_tok", null))
        .child(many("Plans and seats: name = $ a month", "licenses", "e.g. Claude Max = 200", "C_lic. Each subscription or seat you pay for, one per line, with its monthly price. Used for every month, spread over the period. On subscriptions your token use costs nothing extra, so this is where most of the cash is."))
        .child(many("Overages: YYYY-MM provider = $", "overages", "Only months you were billed extra; leave other months out.", "C_tok cash. Anything billed beyond your plans, entered for the month it was billed, e.g. \"2026-11 Claude = 45\" or \"2026-11 Codex credits = 20\". A month counts only for the days of it that fall in the period, so a month with no line costs $0."))
        .child(one("Compute, $ a month", "computeMonthly", "GitHub Actions minutes, runners, re-runs.", null, "C_cmp. What CI and other build compute costs you each month. Leave 0 if it's free or covered elsewhere. Local model hardware and power go under Local models below, not here."))
        .child(sect("Your time · C_hum", "Counted from what Director sees you do, not sampled and not agent runtime."))
        .child(h_flex().gap(12).flex_wrap().items_start()
          .child(one("Your loaded rate, $ an hour", "loadedRate", "Salary or billing rate plus overhead.", null, "What an hour of your time is worth to the business: salary or billing rate plus overhead. Every minute below is charged at this rate."))
          .child(one("Oversight hours a week", "oversightHoursWeekly", "Time that leaves no event.", null, "Hours a week you spend directing agents that Director can't see as an event: reading reports, planning, steering sessions. A rough weekly figure is fine; it's added for every week of the period.")))
        .child(many("Minutes per event: kind = minutes", "humanMinutes", "question: a Question you answered · merge: a task PR merged · train: a train merged · alert: an agent prompt you answered", "Director counts your events in the period and charges these minutes for each. question = Question issues closed; merge = task PRs merged; train = merge-train PRs merged (0 if the train merges itself); alert = permission or input prompts you answered (counted from now on). Adjust them once you've timed a few."))
        .child(sect("Acceptance and enablement · R, C_ena", null))
        .child(h_flex().gap(12).flex_wrap().items_start()
          .child(one("Stabilization window, days", "stabilizationDays", "Default 28.", null, "How long a merged PR must stand before it counts as accepted: no revert and no bug attributing cause to it in this many days. Shorter counts sooner but trusts merges more."))
          .child(one("Enablement life, days", "enablementLifeDays", "Default 182 (two quarters).", null, "Tooling and process work (the labels below) is an investment, not delivery: its cost is spread over this many days instead of landing in one period.")))
        .child(one("Enablement labels", "enablementLabels", "Comma separated.", null, "PRs with any of these labels count as enablement: their agent time is costed and spread over the enablement life."))
        .child(v_flex().gap(6).child(head("Share cost among harness · model groups by", "For the escalation table: how TCAD is split among Claude, Codex, Copilot and each model. Active time is the default; tokens weights heavy-context models more."))
          .child(h_flex().gap(6)
            .child(choice("rs-at-active", "Agent active time", rs.attribution === "active", (_e, cx) => { rs.attribution = "active"; cx.notify(); }))
            .child(choice("rs-at-tokens", "Tokens", rs.attribution === "tokens", (_e, cx) => { rs.attribution = "tokens"; cx.notify(); }))))
        .child(sect("Baseline · U₀ for N", "Optional. Without it the view shows U but not N."))
        .child(h_flex().gap(12).flex_wrap().items_start()
          .child(one("Baseline U₀, $ per accepted outcome", "baselineUnitCost", null, 220, "What one accepted PR cost before agents (U₀), on the same cost lines as U. N = A × (U₀ − U) is then the cost avoided: not cash, and only as good as this number."))
          .child(one("How it was derived", "baselineNote", null, 280, "Required with U₀: the period, the cost lines and the method you used, so the figure can be checked later.")))
        .child(sect("API prices · for estimates only", "Never added to TCAD."))
        .child(many("model = input / cachedInput / output ($ per million tokens)", "apiEquivalent", "A key matches any model name that starts with it.", "Public API prices per million tokens. Used for two estimates: what your token use would cost at API rates, and what local models saved by standing in for a paid model. Leave empty to show tokens only."))
        .child(sect("Local models", "Estimated savings; never cash, never in TCAD or N."))
        .child(one("Displaces by default", "localDefaultDisplaces", null, null, "The paid model a local model's tokens would otherwise have gone to, for the savings estimate, e.g. claude-haiku-5-5."))
        .child(many("Local model = paid model it displaces", "localDisplaces", null, "Per local model, when it stands in for a different paid model than the default, e.g. qwen3-coder-30b-a3b = claude-sonnet-5-5."))
        .child(many("Running cost: machine = watts / $ per kWh / hardware $ / life months", "localCost", "Machine names as the inference samples record them.", "What running local models costs, subtracted from the savings: power for the hours a server was up, plus the machine's price spread over its life, e.g. Mac mini = 15 / 0.15 / 800 / 36.")))
      .child(h_flex().h(60).px(20).gap(10).items_center().border_t(1).border_color(t.border)
        .when(Boolean(rs.error), (el) => el.child(div().flex_1().min_w(0).text_size(12).text_color("#F2705F").child(rs.error)))
        .when(!rs.error, (el) => el.child(div().flex_1()))
        .child(button("rs-edit", "Edit config", () => { run("tab.new", { name: "Director config", argv: [...cfg().editor, configPath()] }); close(); }))
        .child(button("rs-cancel", "Cancel", () => close()))
        .child(button("rs-save", rs.busy ? "Saving…" : "Save", save, "primary", { disabled: rs.busy })));
  },
};
