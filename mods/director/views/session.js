// One session = one herdr space. Its header, its session bar (Agents, Plan, Spec, Worktree,
// Changes, Servers, PR), the agent tabs above its terminals, and the panel views.
import { div } from "gpui-kit";
import { h_flex, v_flex, TextView, InputState, Input } from "gpui-base";
import { theme, run, exec, terminals, focused, notify, panes } from "herdr";
import { glyph, icon, chip, pill, button, panel, empty, bar, pctColor, STATUS_LABEL, duration, page, muted } from "../lib/ui.js";
import { S, cfg, activeSession, requests, answerKeysFor, sendKeys, bump, planOf, ctxOf, loadPr, prOf, loadSpec, specOf, sendText, statusColor, toastError, machineName, sessionLabel } from "../lib/store.js";
import { currentMode, setMode, go, setPick } from "../lib/nav.js";

const noSession = () => empty("Pick a session in the list, or start one with New session.");
const typeLine = (s) => s.item ? [s.item.type ?? "Issue", ...(s.item.parent ? [`${s.item.parent.type ?? "Parent"} #${s.item.parent.number}`] : [])].join(" · ") : null;

export const sessionHeader = {
  render() {
    const t = theme(), s = activeSession();
    if (!s) return h_flex().size_full().px(16).items_center().text_color(t.muted).child("No session selected");
    const since = Math.min(...s.space.tabs.map((tb) => tb.working_since ?? Infinity));
    const waiting = requests().filter((r) => r.session.id === s.id);
    const primary = s.agents[0];
    return v_flex().size_full().justify_center().px(16).bg(t.surface).border_b(1).border_color(t.border)
      .child(h_flex().gap(10).items_center().min_w(0)
        .child(glyph(s.status))
        .child(div().text_size(14).font_semibold().truncate().child(sessionLabel(s)))
        .when(Boolean(typeLine(s)), (el) => el.child(chip(typeLine(s))))
        .when(Boolean(s.item?.status), (el) => el.child(pill(s.item.status, statusColor(s.item.project, s.item.status), true)))
        .child(chip(STATUS_LABEL[s.status] ?? s.status))
        .children([...new Set(s.agents.map((a) => a.program?.name).filter(Boolean))].map((h) => chip(h, { mono: true })))
        .child(chip(machineName(s.machine), { mono: true }))
        .when(Boolean(s.branch), (el) => el.child(chip(s.branch, { mono: true })))
        .child(div().flex_1())
        .when(waiting.length > 0, (el) => el.child(h_flex().id("hdr-wait").gap(6).items_center().px(10).h(28).rounded(7).bg("#251E10").border(1).border_color("#5C4719")
          .text_size(12).text_color(t.blocked).cursor_pointer().on_click(() => { setPick("alert", waiting[0].id); go("alerts"); })
          .child(glyph("blocked", 8)).child(`${waiting[0].agent} is waiting on you`)))
        .when(Number.isFinite(since), (el) => el.child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(duration(Date.now() - since))))
        .when(Boolean(primary), (el) => el.child(button("stop", "Stop", () => exec("hc", ["interrupt", primary.address]), null, { icon: "stop", h: 28 })))
        .when(Boolean(s.item?.url), (el) => el.child(button("issue", "Issue", (_e, cx) => cx.open_url(s.item.url), null, { icon: "external", h: 28 }))));
  },
};

const MODES = [["agents", "Agents"], ["plan", "Plan"], ["spec", "Spec"], ["worktree", "Worktree"], ["changes", "Changes"], ["servers", "Servers"], ["pr", "PR"]];

export const sessionBar = {
  render() {
    const t = theme(), s = activeSession(), mode = currentMode();
    const counts = {};
    if (s) {
      const all = [...s.agents, ...s.kids];
      counts.agents = String(all.length);
      const steps = all.flatMap((a) => planOf(a.address));
      counts.plan = steps.length ? `${steps.filter((x) => x.state === "done").length}/${steps.length}` : "—";
      counts.servers = String(serverTerminals(s).length);
      const p = prOf(s);
      counts.pr = p?.pr ? `#${p.pr.number}` : "none";
    }
    const blocked = s && [...s.agents, ...s.kids].some((a) => a.status === "blocked");
    return h_flex().size_full().px(8).gap(2).items_end().bg(t.canvas).border_b(1).border_color(t.border)
      .children(MODES.map(([id, label]) => {
        const on = mode === id;
        return h_flex().id(`mode-${id}`).h_full().px(12).gap(7).items_center().cursor_pointer().text_size(12.5)
          .text_color(on ? t.foreground : t.muted).hover((st) => st.text_color(t.foreground))
          .when(on, (el) => el.border_b(2).border_color(t.accent))
          .on_click(() => setMode(id))
          .child(icon(id === "agents" ? "agents" : id, 15))
          .child(label)
          .when(counts[id] !== undefined, (el) => el.child(div().px(5).rounded(5).bg(t.raised).border(1).border_color(t.border).font_family("JetBrains Mono").text_size(11).text_color(t.muted).child(counts[id])))
          .when(id === "agents" && blocked, (el) => el.child(glyph("blocked", 8)));
      }));
  },
};

function ctxMeter(address) {
  const t = theme(), c = ctxOf(address);
  if (!c) return div().id(`ctx-${address}`).font_family("JetBrains Mono").text_size(11).text_color(t.dim).child("ctx —").tooltip("No context reading for this agent yet. Claude Code, Codex and Copilot CLI report after their next reply.");
  return h_flex().id(`ctx-${address}`).gap(5).items_center().tooltip(`Context used: ${Math.round(c.pct)}%${c.tokens && c.window ? ` (${kTok(c.tokens)} of ${kTok(c.window)} tokens)` : ""}${c.source ? ` · from ${c.source}` : ""}`)
    .child(div().w(28).child(bar(c.pct, pctColor(c.pct), 4)))
    .child(div().font_family("JetBrains Mono").text_size(11).text_color(c.pct >= 70 ? pctColor(c.pct) : t.muted).child(`${Math.round(c.pct)}%`));
}
const kTok = (n) => n >= 1e6 ? `${+(n / 1e6).toFixed(n % 1e6 ? 1 : 0)}M` : `${Math.round(n / 1000)}k`;

export const agentTabs = {
  render() {
    const t = theme(), s = activeSession();
    if (!s) return div();
    const f = focused();
    const tabs = [...s.agents.map((a, i) => ({ ...a, label: i === 0 ? `primary · ${a.program?.name ?? ""}` : a.name })), ...s.kids.map((k) => ({ ...k, label: k.name, sub: true }))];
    return h_flex().size_full().gap(2).items_end().overflow_x_scrollbar().border_b(1).border_color(t.border)
      .children(tabs.map((a) => {
        const on = f?.terminal === a.address;
        return h_flex().id(`at-${a.address}`).h(34).px(12).gap(8).items_center().flex_none().cursor_pointer().text_size(12.5)
          .bg(on ? t.surface : t.canvas).text_color(on ? t.foreground : t.muted).when(on, (el) => el.border_b(2).border_color(t.accent))
          .hover((st) => st.text_color(t.foreground))
          .on_click(() => (a.sub ? run("terminal.peek", { terminal: a.address }) : run("pane.focus", { terminal: a.address })))
          .tooltip(a.sub ? "Sub-agent: opens a peek" : "Focus this agent's terminal")
          .child(glyph(a.status, 9)).child(a.label).child(ctxMeter(a.address));
      }))
      .when(tabs.length === 0, (el) => el.child(div().px(12).pb(10).text_size(12.5).text_color(t.muted).child("No agent running in this session.")));
  },
};

export const plan = {
  render() {
    const t = theme(), s = activeSession();
    if (!s) return noSession();
    const all = [...s.agents.map((a, i) => ({ ...a, label: i === 0 ? `primary · ${a.program?.name ?? ""}` : a.name })), ...s.kids.map((k) => ({ ...k, label: k.name }))];
    return page("plan",
      muted("Each agent's steps, as it reports them to herdr in status records (plan/1, plan/2, …)."),
      all.map((a) => {
        const steps = planOf(a.address), done = steps.filter((x) => x.state === "done").length;
        return panel(`plan-${a.address}`, null,
          h_flex().gap(10).items_center().child(glyph(a.status)).child(div().font_semibold().child(a.label))
            .when(steps.length > 0, (el) => el.child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(`${done}/${steps.length}`)).child(div().w(120).child(bar((done / steps.length) * 100, t.working))))
            .child(div().flex_1())
            .child(button(`open-${a.address}`, "Open agent", () => run("pane.focus", { terminal: a.address }), null, { h: 26 })),
          steps.length ? v_flex().gap(7).children(steps.map((st) => h_flex().gap(10).items_start().text_size(13)
            .child(div().mt(3).size(14).flex_none().rounded(4).border(1.5).border_color(st.state === "done" ? t.working : st.state === "working" ? t.blocked : t.input)
              .bg(st.state === "done" ? t.working : st.state === "working" ? t.blocked : t.surface))
            .child(div().text_color(st.state === "done" ? t.dim : t.foreground).when(st.state === "done", (el) => el.line_through()).child(st.title))))
            : div().text_size(12.5).text_color(t.dim).child(`No plan steps reported. They appear when the ${a.program?.name ?? "agent"} plan hook sends them (see Director settings).`));
      }),
      all.length ? null : div().text_size(12.5).text_color(t.muted).child("No agents in this session."));
  },
};

export const spec = {
  render(cx) {
    const t = theme(), s = activeSession();
    if (!s) return noSession();
    if (!s.repo || !s.issue) return empty("This session isn't linked to a GitHub issue (its branch has no issue number).");
    const sp = specOf(s.repo, s.issue);
    if (!sp) cx.spawn(async () => loadSpec(s.repo, s.issue));
    const chain = s.item ? [...(s.item.parent ? [`${s.item.parent.type ?? "Parent"} #${s.item.parent.number} · ${s.item.parent.title}`] : []), `${s.item.type ?? "Issue"} #${s.issue}`] : [];
    return page("spec",
      h_flex().gap(6).flex_wrap().items_center().children(chain.map((c) => chip(c)))
        .children((sp?.labels ?? []).map((l) => chip(l.name)))
        .child(div().flex_1())
        .when(Boolean(sp?.url), (el) => el.child(button("edit-issue", "Edit on GitHub", (_e, cx) => cx.open_url(sp.url), null, { icon: "external" }))),
      div().text_size(21).font_semibold().child(sp?.title ?? s.title),
      sp?.error ? div().text_color("#F2705F").text_size(12.5).child(sp.error)
        : sp?.loading || !sp ? muted("Loading the issue…")
        : div().text_size(13.5).text_color(t.foreground).child(TextView.markdown(`spec-${s.repo}-${s.issue}`, sp.body || "_No description._")),
      div().text_size(12).text_color(t.dim).child("From the GitHub issue body. Agents in this session work from this brief."));
  },
};

// ---------- Worktree: a light file tree; files open in micro beside the agent ----------

async function listDir(path, on) {
  const script = 'for p in "$1"/* "$1"/.[!.]*; do [ -e "$p" ] || continue; n=${p##*/}; [ "$n" = .git ] && continue; if [ -d "$p" ]; then printf "d\\t%s\\n" "$n"; else printf "f\\t%s\\n" "$n"; fi; done';
  const r = await exec("sh", ["-c", script, "ls", path], { on, timeout: 10000 });
  return r.stdout.split("\n").filter(Boolean).map((l) => ({ dir: l[0] === "d", name: l.slice(2) }))
    .sort((a, b) => Number(b.dir) - Number(a.dir) || a.name.localeCompare(b.name)).slice(0, 400);
}

export const worktree = {
  init() { this.wt = { key: null, root: null, open: new Set(), entries: new Map(), error: null }; },
  render(cx) {
    const t = theme(), s = activeSession();
    if (!s) return noSession();
    const w = this.wt, key = `${s.machine ?? ""}:${s.folder}`;
    if (w.key !== key) {
      Object.assign(w, { key, root: null, open: new Set(), entries: new Map(), error: null });
      cx.spawn(async (cx) => {
        try {
          const r = await exec("git", ["rev-parse", "--show-toplevel"], { cwd: s.folder || undefined, on: s.machine, timeout: 10000 });
          w.root = r.code === 0 ? r.stdout.trim() : s.folder;
          w.entries.set("", await listDir(w.root, s.machine));
        } catch (e) { w.error = String(e?.message ?? e); }
        cx.notify();
      });
    }
    const toggle = (rel) => (_e, cx) => {
      if (w.open.has(rel)) { w.open.delete(rel); cx.notify(); return; }
      w.open.add(rel);
      if (!w.entries.has(rel)) cx.spawn(async (cx) => { try { w.entries.set(rel, await listDir(`${w.root}/${rel}`, s.machine)); } catch { w.entries.set(rel, []); } cx.notify(); });
      cx.notify();
    };
    // Files open in the editor (micro by default) as a terminal beside the agent, on the session's
    // machine. Check it's installed there first: a missing program only shows as a failed split.
    const openFile = (rel) => (_e, hcx) => hcx.spawn(async () => {
      const ed = cfg().editor;
      const r = await exec("sh", ["-c", 'command -v "$1" >/dev/null 2>&1', "check", ed[0]], { on: s.machine ?? undefined, timeout: 10000 }).catch(() => ({ code: 1 }));
      if (r.code !== 0) {
        notify({ title: `${ed[0]} isn't installed on ${machineName(s.machine)}`, level: "warning",
          body: ed[0] === "micro" ? "Install it with `brew install micro` (macOS) or your package manager, or pick another editor in Director settings → Editor." : `Install ${ed[0]}, or pick another editor in Director settings → Editor.` });
        return;
      }
      run("pane.split", { direction: "right", argv: [...ed, `${w.root}/${rel}`] });
    });
    const rows = [];
    const walk = (rel, depth) => {
      for (const e of w.entries.get(rel) ?? []) {
        const path = rel ? `${rel}/${e.name}` : e.name;
        rows.push(h_flex().id(`f-${path}`).h(26).gap(7).items_center().rounded(5).cursor_pointer().pl(8 + depth * 14).pr(6).text_size(12.5)
          .text_color(t.foreground).hover((st) => st.bg(t.hover))
          .on_click(e.dir ? toggle(path) : openFile(path))
          .child(icon(e.dir ? (w.open.has(path) ? "chevron-down" : "chevron-right") : "file", 13, t.dim))
          .child(div().when(!e.dir, (el) => el.font_family("JetBrains Mono")).truncate().child(e.name)));
        if (e.dir && w.open.has(path)) walk(path, depth + 1);
      }
    };
    walk("", 0);
    return v_flex().size_full()
      .child(v_flex().px(14).pt(12).pb(8).gap(4).flex_none()
        .child(h_flex().items_center().justify_between()
          .child(div().text_size(11).font_semibold().text_color(t.muted).child("WORKTREE"))
          .child(div().text_size(11.5).text_color(t.dim).child(`${cfg().editor[0]} · ${machineName(s.machine)}`)))
        .child(div().font_family("JetBrains Mono").text_size(11).text_color(t.dim).truncate().child(w.root ?? s.folder ?? ""))
        .child(div().text_size(11.5).text_color(t.blocked).child("Files open in an editor terminal beside the agent. Your edits bypass agent hooks.")))
      .child(v_flex().id("tree").flex_1().min_h(0).overflow_y_scrollbar().px(6).pb(10).children(rows))
      .when(Boolean(w.error), (el) => el.child(div().p(12).text_size(12).text_color("#F2705F").child(w.error)));
  },
};

// ---------- Servers: the session's non-agent, non-shell terminals ----------

const localId = (id) => (id.includes("/") ? id.split("/").pop() : id);
export function serverTerminals(s) {
  const sid = localId(s.id);
  return terminals().filter((x) => x.state === "live" && x.labels?.["herdr.space"] === sid && !x.program?.agent && !x.program?.shell && !(x.argv ?? []).includes(cfg().editor[0]));
}

export const servers = {
  init() {
    this.urls = {};
    this.cmd = InputState.new({ placeholder: "npm run dev" });
    this.cmd.on("submit", () => this.startCmd?.());
  },
  render(cx) {
    const t = theme(), s = activeSession();
    if (!s) return noSession();
    const list = serverTerminals(s);
    for (const x of list) if (!(x.address in this.urls)) {
      this.urls[x.address] = [];
      cx.spawn(async (cx) => {
        const r = await exec("hc", ["read", x.address, "--lines", "60"]);
        this.urls[x.address] = [...new Set((r.stdout.match(/https?:\/\/(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::\]):\d+[^\s"']*/g) ?? []))].slice(0, 3);
        cx.notify();
      });
    }
    const start = () => {
      const c = this.cmd.value().trim();
      if (!c) return;
      run("terminal.open", { argv: ["sh", "-c", c], folder: s.folder || undefined, place: "tab" });
      this.cmd.set_value("");
    };
    this.startCmd = start;
    return page("servers",
      h_flex().gap(10).items_center().flex_wrap()
        .child(div().flex_1().min_w(240).text_size(12.5).text_color(t.muted).child(`Programs running in this session's terminals on ${machineName(s.machine)}${s.machine ? ". Links point at that machine." : "."}`))
        .child(div().w(220).h(30).px(10).flex().items_center().rounded(7).bg(t.canvas).border(1).border_color(t.input).text_size(12.5).child(Input.new(this.cmd)))
        .child(button("start-cmd", "Start", start, null, { icon: "plus" })),
      list.map((x) => panel(`srv-${x.address}`, null,
        h_flex().gap(10).items_center().flex_wrap()
          .child(glyph("working"))
          .child(div().font_family("JetBrains Mono").font_semibold().child(x.program?.name ?? x.argv?.[0] ?? x.address))
          .child(chip((x.argv ?? []).join(" "), { mono: true }))
          .child(div().flex_1())
          .children((this.urls[x.address] ?? []).map((u, i) => button(`u-${x.address}-${i}`, u.replace(/^https?:\/\//, ""), (_e, cx) => cx.open_url(u), null, { icon: "external", h: 28 })))
          .child(button(`peek-${x.address}`, "Show", () => run("terminal.peek", { terminal: x.address }), null, { h: 28 }))
          .child(button(`kill-${x.address}`, "Stop", () => run("terminal.kill", { terminal: x.address }), "danger", { h: 28 })))),
      list.length ? null : panel("srv-none", null, muted("Nothing else is running in this session.")));
  },
};

// ---------- PR ----------

function checksOf(pr) {
  return (pr.statusCheckRollup ?? []).map((c) => ({
    name: c.name ?? c.context ?? "check",
    result: (c.conclusion ?? c.state ?? c.status ?? "").toUpperCase(),
  }));
}

export const pr = {
  render(cx) {
    const t = theme(), s = activeSession();
    if (!s) return noSession();
    if (!s.repo || !s.branch) return empty("This session has no GitHub repo or branch yet.");
    const p = prOf(s);
    if (!p || (Date.now() - p.at > 60000 && !p.loading)) cx.spawn(async () => loadPr(s));
    const primary = s.agents[0];
    const ask = (text) => () => primary ? sendText(primary.address, text).catch((e) => toastError("Couldn't send", e)) : null;
    if (!p || p.loading && !p.pr) return page("pr", muted("Looking for a pull request…"));
    if (p.error) return page("pr", panel("pr-err", null, div().text_color("#F2705F").text_size(12.5).child(p.error)));
    if (!p.pr) return page("pr", panel("pr-none", null,
      div().text_size(17).font_semibold().child("No pull request yet"),
      muted(`Branch ${s.branch} on ${s.repo}.`),
      h_flex().gap(8).child(button("ask-pr", "Ask primary to open one", ask("Open a pull request for this branch when the work is ready."), "primary", { disabled: !primary }))
        .child(button("changes", "Review changes first", () => setMode("changes")))));
    const x = p.pr, checks = checksOf(x);
    const ok = (r) => ["SUCCESS", "NEUTRAL", "SKIPPED"].includes(r), bad = (r) => ["FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED"].includes(r);
    return page("pr",
      h_flex().gap(10).items_center().flex_wrap()
        .child(pill(x.isDraft ? "Draft" : x.state === "OPEN" ? "Open" : x.state === "MERGED" ? "Merged" : "Closed", x.state === "MERGED" ? "PURPLE" : x.state === "OPEN" ? "GREEN" : "GRAY"))
        .child(div().font_family("JetBrains Mono").text_color(t.dim).child(`#${x.number}`))
        .child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(`${x.headRefName} → base`))
        .child(div().flex_1())
        .child(button("pr-refresh", "Refresh", () => loadPr(s, true), null, { icon: "refresh" }))
        .child(button("pr-open", "Open on GitHub", (_e, cx) => cx.open_url(x.url), "primary", { icon: "external" })),
      div().text_size(20).font_semibold().child(x.title),
      muted(`${x.reviewDecision ? x.reviewDecision.replaceAll("_", " ").toLowerCase() : "no review yet"} · ${checks.filter((c) => bad(c.result)).length} failing check(s) · mergeable: ${String(x.mergeable ?? "unknown").toLowerCase()}`),
      panel("pr-checks", "Checks", checks.length ? checks.map((c) => h_flex().gap(10).items_center().text_size(13)
        .child(ok(c.result) ? icon("check", 14, t.working) : bad(c.result) ? div().size(10).rounded(2).bg("#F2705F") : glyph("blocked", 10))
        .child(div().flex_1().child(c.name))
        .child(div().text_color(ok(c.result) ? t.working : bad(c.result) ? "#F2705F" : t.blocked).child(c.result.toLowerCase() || "pending"))) : muted("No checks reported.")),
      panel("pr-reviews", "Review comments", (p.comments ?? []).length ? p.comments.slice(0, 20).map((c) => v_flex().gap(8).p(12).rounded(9).bg(t.raised).border(1).border_color(t.border)
        .child(h_flex().gap(8).items_center().text_size(12.5).child(div().font_semibold().child(`@${c.user?.login ?? "reviewer"}`))
          .child(div().font_family("JetBrains Mono").text_color(t.dim).child(`${c.path}:${c.line ?? c.original_line ?? ""}`)))
        .child(div().text_size(13).child(c.body))
        .child(div().child(button(`send-${c.id}`, "Send to primary", ask(`Review comment on ${c.path}:${c.line ?? ""} from @${c.user?.login}: ${c.body}`), null, { h: 26, disabled: !primary }))))
        : muted("No review comments yet.")));
  },
};

// ---------- Request card: above the agent's terminal while it waits on you ----------
// Shown and hidden by the status bar's timer (layout block "agent-request"), so it only takes
// room while an agent in the shown session is blocked.

export const agentRequest = {
  init() {
    this.reply = InputState.new({ placeholder: "Or type a reply and press Enter" });
    this.reply.on("submit", (_e, cx) => this.sendReply?.(cx));
  },
  render() {
    const t = theme(), s = activeSession();
    const r = s ? requests().find((x) => x.session.id === s.id) : null;
    if (!r) return div();
    const keys = answerKeysFor(r.program), L = keys?.labels ?? {};
    const press = (k) => () => sendKeys(r.address, [k]).then(() => bump()).catch((e) => toastError("Couldn't answer", e));
    this.sendReply = () => {
      const text = this.reply.value().trim();
      if (!text) return;
      sendText(r.address, text).then(() => { this.reply.set_value(""); bump(); }).catch((e) => toastError("Couldn't send", e));
    };
    const kind = r.kind === "permission" ? "Permission" : r.kind === "question" ? "Question" : r.kind === "auth" ? "Sign-in" : "Waiting on you";
    return v_flex().size_full().gap(8).p(14).rounded(10).bg("#15130D").border(1).border_color("#5C4719").overflow_hidden()
      .child(h_flex().gap(8).items_center()
        .child(glyph("blocked"))
        .child(chip(kind, { color: t.blocked, border: "#5C4719" }))
        .child(div().text_size(12).text_color(t.dim).child(r.agent))
        .child(div().flex_1())
        .child(div().id("req-alerts").text_size(12).text_color(t.dim).cursor_pointer().hover((st) => st.text_color(t.foreground))
          .on_click(() => { setPick("alert", r.id); go("alerts"); }).child("Open in Alerts →")))
      .child(div().text_size(14).font_semibold().truncate().child(r.title || `${r.agent} is waiting on you`))
      .when(Boolean(r.msg), (el) => el.child(div().text_size(12.5).text_color(t.muted).truncate().child(r.msg)))
      .child(h_flex().gap(8).items_center()
        .when(Boolean(keys?.once), (el) => el.child(button("rq-once", `${L.once ?? "Allow once"}  [${keys.once}]`, press(keys.once), "primary", { h: 28 })))
        .when(Boolean(keys?.session), (el) => el.child(button("rq-session", `${L.session ?? "Allow for this session"}  [${keys.session}]`, press(keys.session), null, { h: 28 })))
        .when(Boolean(keys?.deny), (el) => el.child(button("rq-deny", `${L.deny ?? "Deny"}  [${keys.deny}]`, press(keys.deny), "danger", { h: 28 })))
        .child(div().flex_1().min_w(160).h(28).px(10).flex().items_center().rounded(7).bg(t.canvas).border(1).border_color(t.input).text_size(12.5).child(Input.new(this.reply)))
        .child(button("rq-send", "Send", (_e, cx) => this.sendReply(cx), null, { h: 28 })));
  },
};

// ---------- Terminal bar: a shell under the agent, only when you open one ----------
// The shell is a real herdr pane split below the agent in the session's tab. "Hide" zooms the
// agent's pane (the shell keeps running); "Show" unzooms; "Close" ends the shell.

function sessionPanes(s) {
  const all = panes();
  const primary = s?.agents[0];
  const agentPane = primary ? all.find((p) => p.terminal === primary.address) : null;
  const tab = agentPane?.tab ?? null;
  const shell = tab ? all.find((p) => p.tab === tab && p.terminal && p.terminal !== primary.address && p.program?.shell) : null;
  return { agentPane, shell };
}

export const termBar = {
  render() {
    const t = theme(), s = activeSession();
    const { agentPane, shell } = sessionPanes(s);
    const open = Boolean(shell) && !agentPane?.zoomed;
    const folder = shell?.cwd ?? s?.folder ?? "";
    return h_flex().size_full().px(10).gap(8).items_center().text_size(12).text_color(t.muted)
      .child(div().id("tb-toggle").h(26).px(10).gap(8).flex().items_center().rounded(6).cursor_pointer()
        .text_color(open ? t.foreground : t.muted).hover((st) => st.bg(t.hover).text_color(t.foreground))
        .when(!agentPane, (el) => el.opacity(0.45))
        .on_click(() => {
          if (!agentPane) return;
          if (!shell) run("pane.split", { direction: "down", pane: agentPane.pane });
          else run("pane.zoom", { pane: agentPane.pane }); // zoomed agent = terminal hidden; again = shown
        })
        .child(icon(open ? "chevron-down" : "chevron-right", 13))
        .child(div().font_semibold().child("Terminal"))
        .when(Boolean(folder), (el) => el.child(div().font_family("JetBrains Mono").text_size(11.5).text_color(t.dim).truncate().child(folder))))
      .child(div().flex_1())
      .when(Boolean(shell), (el) => el.child(div().id("tb-close").h(24).px(8).flex().items_center().rounded(6).cursor_pointer().text_color(t.dim)
        .hover((st) => st.bg(t.hover).text_color(t.foreground)).on_click(() => run("terminal.kill", { terminal: shell.terminal })).child("Close")))
      .when(!agentPane && Boolean(s), (el) => el.child(div().text_size(11.5).text_color(t.dim).child("Start an agent to open a terminal beside it")));
  },
};
