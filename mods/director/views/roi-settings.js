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
      overages: inp("0", this.rs.overageText),
      computeMonthly: inp("0", c.computeMonthly),
      loadedRate: inp("100", c.loadedRate),
      humanHoursMonthly: inp("e.g. 40", c.humanHoursMonthly),
      humanHoursPerOutcome: inp("e.g. 0.5", c.humanHoursPerOutcome),
      humanHoursNote: inp("How the hours were sampled, e.g. two-week review log, Oct 2026", c.humanHoursNote),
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
      humanHoursMonthly: numOrNull(v("humanHoursMonthly"), "Human hours a month"),
      humanHoursPerOutcome: numOrNull(v("humanHoursPerOutcome"), "Human hours per attempt"),
      humanHoursNote: v("humanHoursNote").trim(),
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
    // A list of dated overages (hand-edited) is kept unless a monthly figure is typed here.
    const ov = v("overages").trim();
    if (ov || !Array.isArray(cfg().roi?.overages)) patch.overages = numOrNull(ov, "Overages") ?? 0;
    if (patch.baselineUnitCost != null && !patch.baselineNote) throw new Error("Say how the baseline U₀ was derived (its scope and period): N isn't shown without it.");
    return patch;
  },

  render() {
    const t = theme(), rs = this.rs, f = this.f;
    const sect = (title, text) => v_flex().gap(4).pt(6).child(div().text_size(13).font_semibold().child(title)).when(Boolean(text), (el) => el.child(muted(text, 12)));
    const one = (lbl, key, hint, w) => v_flex().gap(6).flex_1().min_w(w ?? 150).child(label(lbl)).child(field(f[key], 30)).when(Boolean(hint), (el) => el.child(div().text_size(11.5).text_color(t.dim).child(hint)));
    const many = (lbl, key, hint) => v_flex().gap(6).child(label(lbl))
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
        .child(muted("Monthly amounts are apportioned to the period you pick. Saved under \"roi\" in director/config.json; anything not here (an enablement register, dated overages, train check names) is edited there."))
        .child(sect("Licenses and compute · C_lic, C_cmp, C_tok", null))
        .child(many("Licenses, one per line: name = monthly dollars", "licenses", "Seats and subscriptions. On subscriptions, tokens are volume; their cash is here and in overages."))
        .child(h_flex().gap(12).flex_wrap()
          .child(one("Overages, $ a month", "overages", Array.isArray(cfg().roi?.overages) ? "A dated list is set in config.json; typing a figure here replaces it." : "Usage billed beyond plans (C_tok cash)."))
          .child(one("Compute, $ a month", "computeMonthly", "CI minutes, runners, re-runs.")))
        .child(sect("Human time · C_hum", "Sampled, not timesheets (§7): a periodic sample of review and correction time."))
        .child(h_flex().gap(12).flex_wrap()
          .child(one("Loaded rate, $ an hour", "loadedRate"))
          .child(one("Sampled hours a month", "humanHoursMonthly", "Used when set."))
          .child(one("Or hours per attempt", "humanHoursPerOutcome", "× O in the period.")))
        .child(one("How it was sampled", "humanHoursNote"))
        .child(sect("Acceptance and enablement · R, C_ena", null))
        .child(h_flex().gap(12).flex_wrap()
          .child(one("Stabilization window, days", "stabilizationDays", "Default 28."))
          .child(one("Enablement life, days", "enablementLifeDays", "Default 182 (two quarters).")))
        .child(one("Enablement labels", "enablementLabels", "PRs with any of these labels are enablement: costed, capitalized and amortized."))
        .child(v_flex().gap(6).child(label("Share cost among harness · model groups by"))
          .child(h_flex().gap(6)
            .child(choice("rs-at-active", "Agent active time", rs.attribution === "active", (_e, cx) => { rs.attribution = "active"; cx.notify(); }))
            .child(choice("rs-at-tokens", "Tokens", rs.attribution === "tokens", (_e, cx) => { rs.attribution = "tokens"; cx.notify(); }))))
        .child(sect("Baseline · U₀ for N", "N = A × (U₀ − U) is cost avoidance, not cash. U₀ must be on the same cost scope as U."))
        .child(h_flex().gap(12).flex_wrap()
          .child(one("Baseline U₀, $ per accepted outcome", "baselineUnitCost", null, 220))
          .child(one("How it was derived", "baselineNote", null, 280)))
        .child(sect("API-equivalent prices", "Per million tokens. Used for the shadow token cost (never in TCAD) and for local-model savings."))
        .child(many("model = input / cachedInput / output", "apiEquivalent", "Model keys match the ledger's model names (a key matches any model that starts with it)."))
        .child(sect("Local models", "Estimated API-equivalent cost avoided; never cash, never in TCAD or N."))
        .child(one("Displaces by default", "localDefaultDisplaces", "The paid model a local model stands in for when it isn't listed below."))
        .child(many("Local model = paid model it displaces", "localDisplaces", null))
        .child(many("Running cost: machine = watts / kWh price / hardware $ / life months", "localCost", "Power counts for hours a server was up; hardware is spread over its life. Machine names as the inference samples record them.")))
      .child(h_flex().h(60).px(20).gap(10).items_center().border_t(1).border_color(t.border)
        .when(Boolean(rs.error), (el) => el.child(div().flex_1().min_w(0).text_size(12).text_color("#F2705F").child(rs.error)))
        .when(!rs.error, (el) => el.child(div().flex_1()))
        .child(button("rs-edit", "Edit config", () => { run("tab.new", { name: "Director config", argv: [...cfg().editor, configPath()] }); close(); }))
        .child(button("rs-cancel", "Cancel", () => close()))
        .child(button("rs-save", rs.busy ? "Saving…" : "Save", save, "primary", { disabled: rs.busy })));
  },
};
