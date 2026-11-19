// History (finished agents), Alerts (what blocked agents are asking), Machines.
import { div } from "gpui-kit";
import { h_flex, v_flex, InputState, Input } from "gpui-base";
import { theme, terminals, machines, run, openOverlay } from "herdr";
import { glyph, chip, pill, button, panel, page, empty, muted, bar, pctColor, ago, duration, STATUS_LABEL } from "../lib/ui.js";
import { S, cfg, sessionList, requests, answerKeysFor, sendKeys, sendText, readScreen, toastError, refreshMachines, bump, machineName, machineRealName, setMachineAlias } from "../lib/store.js";
import { pick, setPick, openSession } from "../lib/nav.js";

const screenBox = (text) => {
  const t = theme();
  return div().p(12).rounded(8).bg(t.canvas).border(1).border_color(t.border).font_family("JetBrains Mono").text_size(12)
    .text_color(t.foreground).line_height(1.45).child(text || " ");
};

// ---------- History ----------

function resumeArgv(x) {
  const r = cfg().resume ?? {};
  const k = `${x.program?.key ?? ""} ${x.report?.app ?? ""} ${(x.argv ?? []).join(" ")}`.toLowerCase();
  const hit = Object.keys(r).find((name) => k.includes(name));
  return hit ? r[hit] : null;
}

export const history = {
  init() { this.hist = { key: null, text: "" }; },
  render(cx) {
    const t = theme();
    const list = terminals().filter((x) => x.state === "finished" && (x.program?.agent || x.report));
    const sel = list.find((x) => x.address === pick("history", null)) ?? null;
    if (!sel) return empty(list.length ? "Pick a finished agent on the left." : "Finished agents show up here while herdr-core keeps them.");
    if (this.hist.key !== sel.address) {
      this.hist = { key: sel.address, text: "Loading the last screen…" };
      cx.spawn(async (cx) => { try { this.hist.text = await readScreen(sel.address, 40) || "(no output kept)"; } catch { this.hist.text = "(no output kept)"; } cx.notify(); });
    }
    const resume = resumeArgv(sel);
    const sessions = sessionList();
    const space = sessions.find((s) => s.space.id === sel.labels?.["herdr.space"] || s.id.endsWith(`/${sel.labels?.["herdr.space"]}`));
    const ran = sel.started_ms && sel.finished_ms ? duration(sel.finished_ms - sel.started_ms) : null;
    return page("history-page",
      h_flex().gap(10).items_center()
        .child(glyph(sel.exit_code ? "blocked" : "idle"))
        .child(div().text_size(18).font_semibold().child(sel.name || sel.program?.name || sel.address))
        .child(chip(sel.program?.name ?? sel.argv?.[0] ?? "program"))
        .child(chip(sel.exit_code ? `exit ${sel.exit_code}` : "exited cleanly", { color: sel.exit_code ? "#F7A69B" : undefined })),
      muted([sel.cwd, sel.machine ?? null, sel.finished_ms ? `finished ${ago(sel.finished_ms)}` : null, ran ? `ran ${ran}` : null].filter(Boolean).join(" · ")),
      sel.report?.msg ? panel("h-report", "Last report", div().text_size(13).child(sel.report.msg)) : null,
      panel("h-screen", "Last screen", screenBox(this.hist.text)),
      h_flex().gap(8)
        .child(button("h-resume", resume ? `Resume (${resume.join(" ")})` : "Resume", () => {
          if (!resume) return;
          if (space) run("tab.new", { space: space.space.id, folder: sel.cwd ?? undefined, argv: resume });
          else run("space.new", { folder: sel.cwd ?? undefined, machine: sel.machine ?? "", argv: resume });
        }, "primary", { disabled: !resume }))
        .when(Boolean(space), (el) => el.child(button("h-space", "Open its session", () => openSession(space.id))))
        .child(button("h-peek", "Show terminal", () => run("terminal.peek", { terminal: sel.address }))),
      resume ? null : muted("Add this harness to resume in director/config.json to resume it from here."));
  },
};

// ---------- Alerts ----------

export const alerts = {
  init() {
    this.reply = InputState.new({ placeholder: "Type a reply and press Enter" });
    this.reply.on("submit", () => this.sendReply?.());
    this.al = { key: null, screen: "" };
  },
  render(cx) {
    const t = theme();
    const list = requests();
    const r = list.find((x) => x.id === pick("alert", null)) ?? list[0];
    if (!r) return empty("No agent is waiting on you.");
    const loadScreen = () => cx.spawn(async (cx) => { this.al.screen = await readScreen(r.address, 18).catch(() => ""); cx.notify(); });
    if (this.al.key !== r.id) { this.al = { key: r.id, screen: "Reading the agent's screen…" }; loadScreen(); }
    const keys = answerKeysFor(r.program);
    const L = keys?.labels ?? {};
    const press = (k) => () => sendKeys(r.address, [k]).then(() => bump()).catch((e) => toastError("Couldn't answer", e));
    this.sendReply = () => {
      const text = this.reply.value().trim();
      if (!text) return;
      sendText(r.address, text).then(() => { this.reply.set_value(""); bump(); }).catch((e) => toastError("Couldn't send", e));
    };
    const s = r.session;
    return page("alerts-page",
      h_flex().gap(10).items_center().flex_wrap()
        .child(glyph("blocked"))
        .child(pill(r.kind === "permission" ? "Permission" : r.kind === "question" ? "Question" : r.kind === "auth" ? "Sign-in" : "Waiting", "YELLOW"))
        .child(div().text_size(18).font_semibold().child(r.title || "The agent is waiting on you")),
      muted(`${r.agent}${r.program?.name ? ` (${r.program.name})` : ""} · ${s.issue ? `#${s.issue} ` : ""}${s.title} · ${machineName(s.machine)}`),
      r.msg ? panel("al-msg", "What it says", div().text_size(13.5).child(r.msg)) : null,
      panel("al-screen", null,
        h_flex().items_center().child(div().flex_1().text_size(11).font_semibold().text_color(t.muted).child("ITS SCREEN"))
          .child(button("al-reload", "Refresh", () => loadScreen(), null, { icon: "refresh", h: 26 })),
        screenBox(this.al.screen)),
      panel("al-answer", "Answer",
        keys
          ? h_flex().gap(8).flex_wrap()
            .when(Boolean(keys.once), (el) => el.child(button("al-once", `${L.once ?? "Allow once"}  [${keys.once}]`, press(keys.once), "primary")))
            .when(Boolean(keys.session), (el) => el.child(button("al-session", `${L.session ?? "Allow for this session"}  [${keys.session}]`, press(keys.session))))
            .when(Boolean(keys.deny), (el) => el.child(button("al-deny", `${L.deny ?? "Deny"}  [${keys.deny}]`, press(keys.deny), "danger")))
          : muted(`No answer keys set for ${r.program?.name ?? "this harness"}. Add them under answerKeys in director/config.json, or reply below.`),
        h_flex().gap(8).items_center()
          .child(div().flex_1().h(32).px(10).flex().items_center().rounded(7).bg(t.canvas).border(1).border_color(t.input).text_size(13).child(Input.new(this.reply)))
          .child(button("al-send", "Send", () => this.sendReply(), null)),
        div().text_size(11.5).text_color(t.dim).child("Keys and text go straight to the agent's terminal, as if typed there.")),
      h_flex().gap(8)
        .child(button("al-open", "Open the session", () => openSession(s.id), null, { icon: "sessions" }))
        .child(button("al-focus", "Go to the agent", () => { openSession(s.id); run("pane.focus", { terminal: r.address }); }, null)),
      list.length > 1 ? muted(`${list.length - 1} more waiting.`) : null);
  },
};

// ---------- Machines ----------

const GiB = 1024 ** 3;
function meter(label, p, value) {
  const t = theme();
  return h_flex().gap(10).items_center().text_size(12.5)
    .child(div().w(60).flex_none().text_color(t.muted).child(label))
    .child(div().flex_1().child(bar(p ?? 0, pctColor(p ?? 0), 8)))
    .child(div().w(170).flex_none().font_family("JetBrains Mono").text_color(t.foreground).child(value));
}

export const machinesView = {
  init() {
    this.renaming = null; // the machine key being renamed
    this.aliasIn = InputState.new({ placeholder: "A name for this machine" });
    this.aliasIn.on("submit", (_e, cx) => this.saveAlias(cx));
  },
  saveAlias(cx) {
    const key = this.renaming;
    if (key === null) return;
    const value = this.aliasIn.value();
    this.renaming = null; cx.notify();
    cx.spawn(async () => { try { await setMachineAlias(key || null, value); } catch (e) { toastError("Couldn't rename it", e); } });
  },
  render(cx) {
    const t = theme(), ms = machines();
    const key = pick("machine", ""), m = ms.find((x) => (x.name ?? "") === key) ?? ms[0];
    if (!m) return empty("No machines.");
    const st = S.machineStats[m.name ?? ""] ?? {};
    const up = m.layout !== "unavailable";
    const here = sessionList().filter((s) => (s.machine ?? "") === (m.name ?? ""));
    return page("machine-page",
      h_flex().gap(10).items_center()
        .child(up ? glyph("working") : div().size(10).rounded_full().border(2).border_color(t.unknown))
        .when(this.renaming !== (m.name ?? ""), (el) => el
          .child(div().text_size(18).font_semibold().child(machineName(m.name)))
          .when(machineName(m.name) !== machineRealName(m.name), (e2) => e2.child(div().text_size(12.5).text_color(t.dim).child(machineRealName(m.name))))
          .child(div().id("m-rename").text_size(12).text_color(t.dim).cursor_pointer().hover((s) => s.text_color(t.foreground))
            .on_click((_e, cx) => { this.renaming = m.name ?? ""; this.aliasIn.set_value(cfg().machineAliases?.[m.name ?? ""] ?? ""); this.aliasIn.focus(); cx.notify(); })
            .child("Rename")))
        .when(this.renaming === (m.name ?? ""), (el) => el
          .child(div().w(260).h(32).px(10).flex().items_center().rounded(7).bg(t.canvas).border(1).border_color(t.accent).text_size(14).child(Input.new(this.aliasIn)))
          .child(button("m-alias-save", "Save", (_e, cx) => this.saveAlias(cx), "primary", { h: 30 }))
          .child(button("m-alias-cancel", "Cancel", (_e, cx) => { this.renaming = null; cx.notify(); }, null, { h: 30 }))
          .child(div().text_size(11.5).text_color(t.dim).child(`Leave empty to use "${machineRealName(m.name)}".`)))
        .child(chip(up ? (st.os ? `${st.os} · ${st.cpus} CPUs` : m.layout) : "unavailable"))
        .child(div().flex_1())
        .child(button("m-refresh", "Refresh", () => cx.spawn(async (cx) => { await refreshMachines(); bump(); cx.notify(); }), null, { icon: "refresh" }))
        .child(button("m-new", "New session here", () => openOverlay({ mod: "director", props: { view: "new-session", machine: m.name ?? "" }, kind: "dialog", width: 560, height: 600 }), "primary", { icon: "plus", disabled: !up })),
      up ? panel("m-stats", "Now",
        st.error ? muted(st.error) : st.cpus ? [
          meter("Load", st.cpu, `${st.load.toFixed(2)} on ${st.cpus} CPUs`),
          meter("Memory", st.mem, `${(st.memUsed / GiB).toFixed(1)} of ${(st.memTotal / GiB).toFixed(0)} GiB`),
          meter("Disk", st.disk, st.disk != null ? `${st.disk}% of home's disk` : "—"),
          div().text_size(11.5).text_color(t.dim).child(`Read ${ago(st.at)} over herdr's machine connection.`),
        ] : muted("Reading…"))
        : panel("m-off", null, muted("herdr can't reach this machine's core. Check that it's on and `hc machine ls` lists it.")),
      panel("m-sessions", `Sessions on ${machineName(m.name)}`,
        here.length ? here.map((s) => h_flex().id(`ms-${s.id}`).gap(10).items_center().py(6).cursor_pointer().on_click(() => openSession(s.id))
          .child(glyph(s.status))
          .child(div().flex_1().min_w(0).truncate().text_size(13).child(s.issue ? `#${s.issue} ${s.title}` : s.title))
          .child(div().text_size(12).text_color(t.dim).child(`${s.agents.length + s.kids.length} agents · ${STATUS_LABEL[s.status] ?? s.status}`)))
          : muted("No sessions here.")),
      panel("m-agents", "Agents",
        here.flatMap((s) => s.agents).length ? here.flatMap((s) => s.agents.map((a) => h_flex().gap(10).items_center().text_size(12.5)
          .child(glyph(a.status, 9)).child(div().flex_1().child(a.name)).child(div().text_color(t.dim).child(a.program?.name ?? ""))))
          : muted("No agents running here.")));
  },
};
