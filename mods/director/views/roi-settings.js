// The ROI view's cost inputs (the "roi" key in director/config.json), as a dialog.
// Lists are typed one per line, so the dialog needs no add/remove rows.
import { div } from "gpui-kit";
import { h_flex, v_flex, InputState, TextareaState, Textarea } from "gpui-base";
import { theme, props, closeOverlay, run } from "herdr";
import { button, muted } from "../lib/ui.js";
import { cfg, toastError } from "../lib/store.js";
import { roiConf, saveRoiConf, configPath, roiModel } from "../lib/roi.js";
import { NOT_TIED, accountName } from "../lib/roi-math.js";
import { label, field, choice } from "./dialogs.js";
import { money } from "./roi.js";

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
const fmtLicenses = (ls) => (ls ?? []).map((l) => `${l.name} = ${l.monthly}${l.from ? ` since ${l.from}` : ""}`).join("\n");
const parseLicenses = (s) => lines(s).map((l) => {
  const i = l.lastIndexOf("=");
  if (i < 0) throw new Error(`Licenses: "${l}" needs "name = monthly"`);
  const m = /^(.*?)\s+since\s+(\S*)\s*$/i.exec(l.slice(i + 1));
  if (m && !/^\d{4}-(0[1-9]|1[0-2])$/.test(m[2])) throw new Error(`Licenses: "${l}" needs "since YYYY-MM"`);
  const rhs = m ? m[1] : l.slice(i + 1);
  return { name: l.slice(0, i).trim(), monthly: numOrNull(rhs, `Licenses: ${l}`) ?? 0, ...(m ? { from: m[2] } : {}) };
});
// One box per account holds its plans ("name = monthly") and its overages ("YYYY-MM provider = amount"); moving a
// line to another box moves it to that account.
const isOverage = (l) => /^\d{4}-\d{2}\s/.test(l);
const fmtAccount = (c, key) => [fmtLicenses((c.licenses ?? []).filter((l) => l.account === key)),
  fmtOverages((Array.isArray(c.overages) ? c.overages : []).filter((o) => o.account === key))].filter(Boolean).join("\n");
const percent = (x) => `${Math.round(x * 1000) / 10}%`;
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
    const keys = [...c.accounts.map((a) => a.key), ...[...(c.licenses ?? []), ...(Array.isArray(c.overages) ? c.overages : [])].map((x) => x.account).filter((k) => k && !c.accounts.some((a) => a.key === k))];
    this.accountKeys = [...new Set(keys)];
    this.rs = { compute: c.computeAccount ?? "claude", busy: false, error: null, advanced: false, attribution: c.costAttribution === "tokens" ? "tokens" : "active", overageText: typeof c.overages === "number" ? String(c.overages || "") : "" };
    this.f = {
      ...Object.fromEntries(this.accountKeys.map((k, i) => [`acct${i}`, area("Claude Max = 200\n2026-11 Claude = 45", fmtAccount(c, k) + (k === "claude" && !Array.isArray(c.overages) && c.overages ? `${fmtAccount(c, k) ? "\n" : ""}${new Date().toISOString().slice(0, 7)} other = ${c.overages}` : ""), 3)])),
      computeMonthly: inp("0", c.computeMonthly),
      loadedRate: inp("100", c.loadedRate),
      humanMinutes: area("question = 10\nmerge = 5\ntrain = 0\nalert = 2", fmtMinutes(c.humanMinutes), 4),
      oversightHoursWeekly: inp("e.g. 5", c.oversightHoursWeekly || ""),
      stabilizationDays: inp("28", (cfg().roi ?? {}).stabilizationDays),
      enablementLifeDays: inp("182", (cfg().roi ?? {}).enablementLifeDays),
      enablementLabels: inp("tooling, stream:tools", c.enablementLabels.join(", ")),
    };
  },

  collectAccounts() {
    const licenses = [], overages = [];
    this.accountKeys.forEach((account, i) => {
      const text = this.f[`acct${i}`].value();
      licenses.push(...parseLicenses(lines(text).filter((l) => !isOverage(l)).join("\n")).map((l) => ({ ...l, account })));
      overages.push(...parseOverages(lines(text).filter(isOverage).join("\n")).map((o) => ({ ...o, account })));
    });
    return { licenses, overages };
  },

  collect() {
    const f = this.f;
    const v = (k) => f[k].value();
    const labels = v("enablementLabels").split(",").map((x) => x.trim().toLowerCase()).filter(Boolean);
    const patch = {
      ...this.collectAccounts(),
      computeAccount: this.rs.compute,
      computeMonthly: numOrNull(v("computeMonthly"), "Compute") ?? 0,
      loadedRate: numOrNull(v("loadedRate"), "Loaded rate"),
      humanMinutes: parseMinutes(v("humanMinutes")),
      oversightHoursWeekly: numOrNull(v("oversightHoursWeekly"), "Oversight hours a week") ?? 0,
      // The sampled-hours inputs are retired: the owner's time is counted from events now.
      humanHoursMonthly: null, humanHoursPerOutcome: null, humanHoursNote: "",
      stabilizationDays: numOrNull(v("stabilizationDays"), "Stabilization days") ?? undefined,
      enablementLifeDays: numOrNull(v("enablementLifeDays"), "Enablement life") ?? undefined,
      enablementLabels: labels.length ? labels : undefined,
      costAttribution: this.rs.attribution,
    };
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
        .child(muted("Four things drive the numbers: what you pay for plans, any overages, compute, and your hourly rate. Hover a (?) for details.", 12.5))
        .child(sect("What you pay", null))
        .children(this.accountKeys.map((key, i) => {
          const row = roiModel()?.scope?.accounts?.find((a) => a.account === key);
          return many(`${accountName(key, roiConf().accounts)}: plans (name = $ a month [since YYYY-MM]) and overages (YYYY-MM provider = $)`, `acct${i}`,
            row ? `This period ${money(row.cost)} · this project uses ${percent(row.share)} · charged ${money(row.charged)}${row.note ? ` · ${row.note}` : ""}` : null,
            "C_lic and C_tok cash. What you pay for this account: each plan or seat with its monthly price, and any month billed beyond it (e.g. \"2026-11 Claude = 45\"), one per line. Every project pays the share of this account's tokens its sessions used in the period.");
        }))
        .child(one("Compute, $ a month", "computeMonthly", "GitHub Actions minutes, runners, re-runs.", null, "C_cmp. What CI and other build compute costs you each month. Leave 0 if it's free or covered elsewhere. Local model hardware and power go under Local models below, not here."))
        .child(v_flex().gap(6).child(head("Compute belongs to", "The account whose usage splits the compute cost between projects, or none to charge it whole to every project."))
          .child(h_flex().gap(6).flex_wrap()
            .children([...this.accountKeys.map((k) => [k, accountName(k, roiConf().accounts)]), [NOT_TIED, "Not tied to an account"]].map(([k, n]) => choice(`rs-cmp-${k}`, n, rs.compute === k, (_e, cx) => { rs.compute = k; cx.notify(); })))))
        .child(sect("Your time", "Counted from what you do (Questions, merges, prompts), never from agent runtime."))
        .child(h_flex().gap(12).flex_wrap().items_start()
          .child(one("Your loaded rate, $ an hour", "loadedRate", "Salary or billing rate plus overhead.", null, "What an hour of your time is worth to the business: salary or billing rate plus overhead. Every minute below is charged at this rate."))
          .child(one("Oversight hours a week", "oversightHoursWeekly", "Time that leaves no event.", null, "Hours a week you spend directing agents that Director can't see as an event: reading reports, planning, steering sessions. A rough weekly figure is fine; it's added for every week of the period.")))
        .child(h_flex().id("rs-adv").gap(6).items_center().pt(8).cursor_pointer().text_size(12.5).text_color(t.muted)
          .on_click((_e, cx) => { rs.advanced = !rs.advanced; cx.notify(); })
          .child(rs.advanced ? "▾" : "▸").child("Advanced: minutes per event, acceptance window, enablement"))
        .when(rs.advanced, (el) => el
          .child(many("Minutes per event: kind = minutes", "humanMinutes", "question · merge · train · alert", "Director counts your events in the period and charges these minutes for each. question = Question issues closed; merge = task PRs you merged by hand (merges within 5 minutes of another merge are an automated batch and aren't counted); train = merge-train PRs merged (0 if the train merges itself); alert = agent prompts you answered (counted from now on)."))
          .child(h_flex().gap(12).flex_wrap().items_start()
            .child(one("Acceptance window, days", "stabilizationDays", "Default 28.", null, "How long a merged PR must stand before it counts as accepted: no revert and no bug blaming it in this many days."))
            .child(one("Enablement life, days", "enablementLifeDays", "Default 182.", null, "Tooling and process work is an investment: its cost is spread over this many days instead of landing in one period.")))
          .child(one("Enablement labels", "enablementLabels", "Comma separated.", null, "PRs with any of these labels count as enablement (tooling) rather than delivery."))
          .child(v_flex().gap(6).child(head("Split cost between models by", "For the by-model table: how total cost is shared among Claude, Codex, Copilot and each model."))
            .child(h_flex().gap(6)
              .child(choice("rs-at-active", "Agent active time", rs.attribution === "active", (_e, cx) => { rs.attribution = "active"; cx.notify(); }))
              .child(choice("rs-at-tokens", "Tokens", rs.attribution === "tokens", (_e, cx) => { rs.attribution = "tokens"; cx.notify(); })))))
        .child(muted("API prices for Claude and OpenAI models are built in (for the value-for-money figures). To override one, add it under \"roi.apiEquivalent\" in config.json.", 11.5)))
      .child(h_flex().h(60).px(20).gap(10).items_center().border_t(1).border_color(t.border)
        .when(Boolean(rs.error), (el) => el.child(div().flex_1().min_w(0).text_size(12).text_color("#F2705F").child(rs.error)))
        .when(!rs.error, (el) => el.child(div().flex_1()))
        .child(button("rs-edit", "Edit config", () => { run("tab.new", { name: "Director config", argv: [...cfg().editor, configPath()] }); close(); }))
        .child(button("rs-cancel", "Cancel", () => close()))
        .child(button("rs-save", rs.busy ? "Saving…" : "Save", save, "primary", { disabled: rs.busy })));
  },
};
