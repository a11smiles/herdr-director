// Automations: the selected automation (settings and past runs), or the form that adds or edits one.
// The list is in the navigation panel (views/nav.js).
import { div } from "gpui-kit";
import { h_flex, v_flex, InputState, TextareaState, Textarea } from "gpui-base";
import { theme, run, exec } from "herdr";
import { glyph, chip, pill, button, panel, page, empty, muted, ago, duration, clock, shortDate } from "../lib/ui.js";
import { repoEntries, repoPaths, identityFor, identityArgv, sessionList, toastError } from "../lib/store.js";
import { A, automations, automation, runsOf, liveRun, onceDone, lastFailed, saveAutomation, setActive, deleteAutomation, runNow, inFlight, markSeen, ensureScheduler, isBuiltIn, lastResult, builtInCronProblem } from "../lib/automations.js";
import { PRESETS, DAYS, toSchedule, fromSchedule, describe, nextCron } from "../lib/cron.js";
import { pick, setPick, go, openSession, openRepos } from "../lib/nav.js";
import { label, choice, field } from "./dialogs.js";
import { MODELS, LEVELS, checkModelFields, describeModel } from "../lib/agent-models.js";
import { DEFAULT_PRICES } from "../lib/roi.js";

const AGENTS = [["claude", "Claude Code"], ["codex", "Codex"], ["copilot", "Copilot CLI"]];
const agentName = (k) => AGENTS.find(([x]) => x === k)?.[1] ?? k;
const directorStopped = (a) => A.state.directors?.[a.repo] === null;

/** Active, Paused, Done (a once-automation that ran) or Last run failed: [text, GitHub color]. */
export function autoStatus(a) {
  if (a.active && !onceDone(a) && directorStopped(a)) return ["Director stopped", "GRAY"];
  if (liveRun(a.id)) return ["Running", "GREEN"];
  if (lastFailed(a.id)) return ["Last run failed", "RED"];
  if (onceDone(a)) return ["Done", "GRAY"];
  return a.active ? ["Active", "BLUE"] : ["Paused", "GRAY"];
}
/** The glyph for an automation in the list: working while a run is live, blocked when its last run failed. */
export const autoGlyph = (a) => (liveRun(a.id) ? "working" : lastFailed(a.id) ? "blocked" : a.active && !onceDone(a) ? "idle" : "done");

export function nextRun(a) {
  if (!a.active || directorStopped(a) || onceDone(a)) return null;
  if (a.schedule?.once != null) return a.schedule.once > Date.now() ? a.schedule.once : null;
  return a.schedule?.cron ? nextCron(a.schedule.cron) : null;
}
const took = (ms) => (ms < 60000 ? `${Math.max(0, Math.round(ms / 1000))}s` : duration(ms));
const when = (ms) => (ms ? `${new Date(ms).toDateString() === new Date().toDateString() ? "today" : shortDate(ms)} ${clock(ms)}` : "—");

const box = (text, mono = true) => {
  const t = theme();
  return div().p(12).rounded(8).bg(t.canvas).border(1).border_color(t.border).text_size(12).text_color(t.foreground).line_height(1.45)
    .when(mono, (el) => el.font_family("JetBrains Mono")).child(text || " ");
};

const row = (k, v) => {
  const t = theme();
  return h_flex().gap(12).items_start().text_size(12.5)
    .child(div().w(110).flex_none().text_color(t.muted).child(k))
    .child(div().flex_1().min_w(0).child(v));
};

export const automationsView = {
  init() {
    this.af = null; // the form, while adding or editing
    this.del = null;
    // herdr only lets a view make input state in init() or an event handler, so the form's inputs
    // are made once here and refilled for each automation.
    const inp = (placeholder) => InputState.new({ placeholder });
    const area = (placeholder, rows) => TextareaState.new({ placeholder, rows });
    this.inputs = {
      name: inp("Nightly dependency check"),
      model: inp("Empty: the agent's own default"),
      prompt: area("What the agent should do. It runs with no one watching, so say what done looks like.", 5),
      script: area("#!/bin/bash\nnpm ci && npm test", 5),
      n: inp("15"), time: inp("09:00"), cron: inp("*/30 9-17 * * 1-5"), date: inp("2026-12-01"),
    };
  },

  // ---------- the form ----------
  // Call from an event handler or a spawned task, never from render.
  startForm(a) {
    const s = fromSchedule(a?.schedule), i = this.inputs;
    const fill = (st, v) => st.set_value(v == null ? "" : String(v));
    fill(i.name, a?.name); fill(i.prompt, a?.prompt); fill(i.script, a?.script); fill(i.model, a?.model);
    fill(i.n, s.n); fill(i.time, s.time); fill(i.cron, s.cron); fill(i.date, s.date);
    this.af = {
      for: a?.id ?? "new", id: a?.id ?? null, error: null, busy: false, builtIn: isBuiltIn(a), job: a?.processJob ?? null,
      repo: a?.repo ?? repoEntries()[0]?.repo ?? null, kind: a?.kind ?? "agent", agent: a?.agent ?? "claude", bypass: a?.bypass ?? true, reasoning: a?.reasoning ?? "",
      preset: s.preset, day: s.day, ...i,
    };
  },

  formFields() {
    const f = this.af;
    if (f.builtIn) { // only the schedule of a built-in job is the owner's to set
      const cron = f.cron.value().trim().split(/\s+/).join(" ");
      const problem = builtInCronProblem(f.job, cron);
      if (problem) throw new Error(problem);
      return { id: f.id, schedule: { cron } };
    }
    const name = f.name.value().trim();
    if (!name) throw new Error("Give it a name");
    if (!f.repo) throw new Error("Pick a repository");
    const body = f.kind === "script" ? f.script.value() : f.prompt.value();
    if (!body.trim()) throw new Error(f.kind === "script" ? "Write the script" : "Write the prompt");
    const schedule = toSchedule({ preset: f.preset, n: f.n.value(), time: f.time.value(), day: f.day, cron: f.cron.value(), date: f.date.value() });
    const mr = f.kind === "agent" ? checkModelFields(f.model.value(), f.reasoning) : { model: null, reasoning: null };
    return { ...(f.id ? { id: f.id } : {}), name, repo: f.repo, kind: f.kind, agent: f.kind === "agent" ? f.agent : null,
      model: mr.model, reasoning: mr.reasoning,
      bypass: f.bypass, schedule, prompt: f.kind === "agent" ? body : null, script: f.kind === "script" ? body : null };
  },

  /** Model and reasoning level for the agent: free text with suggestions (and their prices), and level chips. */
  modelBlock(f, set) {
    const t = theme();
    const price = (m) => { const p = DEFAULT_PRICES[m]; return p ? ` · $${p.input} / $${p.output}` : ""; };
    const typed = f.model.value().trim();
    return v_flex().gap(8).p(10).rounded(8).bg(t.canvas).border(1).border_color(t.border)
      .child(label("Model and reasoning"))
      .child(div().text_size(12).text_color(t.dim).child("Left empty, an unattended run uses the model the agent last used, or its config file's: easy to leave on the most expensive one. Set both to pin it."))
      .child(field(f.model))
      .child(h_flex().gap(6).flex_wrap().children(MODELS[f.agent].map((m) => choice(`af-m-${m}`, `${m}${price(m)}`, typed === m, (_e, cx) => { f.model.set_value(m); f.error = null; cx.notify(); }))))
      .child(h_flex().gap(6).flex_wrap().items_center().child(div().text_size(12).text_color(t.dim).child("Reasoning:"))
        .child(choice("af-r-default", "Default", !f.reasoning, set("reasoning", "")))
        .children(LEVELS[f.agent].map((l) => choice(`af-r-${l}`, l, f.reasoning === l, set("reasoning", l)))));
  },

  /** The form of a built-in job: its schedule, nothing else. The process takes it within a minute. */
  builtInForm(a, cx) {
    const t = theme(), f = this.af;
    const problem = builtInCronProblem(f.job, f.cron.value());
    const save = (_e, hcx) => {
      if (f.busy) return;
      let fields;
      try { fields = this.formFields(); } catch (e) { f.error = String(e?.message ?? e); hcx.notify(); return; }
      f.busy = true; hcx.notify();
      hcx.spawn(async (cx) => {
        try { await saveAutomation(fields, undefined); this.af = null; setPick("auto.sel", a.id); }
        catch (e) { f.error = String(e?.message ?? e); f.busy = false; }
        cx.notify();
      });
    };
    return page("auto-form",
      div().text_size(20).font_semibold().child(`Schedule of ${a.name}`),
      muted(`Built in: the process runs this job for ${a.repo}. The schedule you set here is the one the process uses, from its next check (within a minute).`),
      v_flex().gap(8).child(label("Schedule (minute hour day month weekday)")).child(field(f.cron))
        .child(div().text_size(12).text_color(problem ? "#F7A69B" : t.dim).child(problem ?? `${describe({ cron: f.cron.value().trim() })}${a.scheduleZone ? ` · ${a.scheduleZone} time` : ""}`))
        .child(div().text_size(12).text_color(t.dim).child(a.processJob === "train-promotion"
          ? "List the hours and minutes, e.g. 30 1,13 * * * promotes at 1:30 and 13:30. A time you remove still runs once if a train is open for it."
          : "Minutes and hours, e.g. 17 * * * * runs at :17 of every hour; 43 9 * * * once a day at 9:43.")),
      f.error ? div().text_size(12.5).text_color("#F7A69B").child(f.error) : null,
      h_flex().gap(8).pt(4)
        .child(button("af-discard", "Discard", (_e, cx) => { this.af = null; cx.notify(); }, null))
        .child(div().flex_1())
        .child(button("af-save", f.busy ? "Saving…" : "Save", save, "primary", { disabled: f.busy })));
  },

  form(cx) {
    const t = theme(), f = this.af;
    if (f.builtIn) return this.builtInForm(automation(f.id), cx);
    const set = (k, v) => (_e, cx) => { f[k] = v; f.error = null; cx.notify(); };
    const repos = repoEntries();
    const here = f.repo ? repoPaths(f.repo, null) : null;
    const ident = f.repo && f.kind === "agent" && f.agent === "claude" ? identityFor(f.repo) : null;
    let preview = null;
    try {
      const s = toSchedule({ preset: f.preset, n: f.n.value(), time: f.time.value(), day: f.day, cron: f.cron.value(), date: f.date.value() });
      const nx = s.once != null ? s.once : nextCron(s.cron);
      preview = div().text_size(12).text_color(t.dim).child(`${describe(s)} · next ${nx && nx > Date.now() ? when(nx) : s.once != null ? "never: that time has passed" : "—"}`);
    } catch (e) { preview = div().text_size(12).text_color("#F7A69B").child(String(e?.message ?? e)); }

    const save = (activate) => (_e, hcx) => {
      if (f.busy) return;
      let fields;
      try { fields = this.formFields(); } catch (e) { f.error = String(e?.message ?? e); hcx.notify(); return; }
      if (activate && !here) { f.error = `${f.repo} isn't set up on this computer, so it can't run yet. Save it, or set it up in Repositories.`; hcx.notify(); return; }
      f.busy = true; hcx.notify();
      hcx.spawn(async (cx) => {
        try {
          const a = await saveAutomation(fields, f.id ? (activate ? true : undefined) : activate);
          this.af = null; setPick("auto.sel", a.id); setPick("auto.run", null);
        } catch (e) { f.error = String(e?.message ?? e); f.busy = false; }
        cx.notify();
      });
    };
    const discard = (_e, cx) => { this.af = null; if (pick("auto.sel", null) === "new") setPick("auto.sel", automations()[0]?.id ?? null); cx.notify(); };

    return page("auto-form",
      div().text_size(20).font_semibold().child(f.id ? "Edit automation" : "New automation"),
      v_flex().gap(8).child(label("Name")).child(field(f.name)),
      v_flex().gap(8).child(label("Repository"))
        .child(repos.length ? h_flex().gap(6).flex_wrap().children(repos.map((r) => choice(`af-r-${r.repo}`, r.repo.split("/")[1], f.repo === r.repo, set("repo", r.repo))))
          : h_flex().gap(10).items_center().child(muted("Automations run in a repository. Add one first.")).child(button("af-addrepo", "Add a repository", () => openRepos(), null, { h: 26 })))
        .when(Boolean(f.repo) && !here, (el) => el.child(h_flex().gap(10).items_center().p(10).rounded(8).bg("#251E10").border(1).border_color("#5C4719")
          .child(div().flex_1().text_size(12.5).text_color(t.blocked).child(`${f.repo} isn't set up on this computer. Runs need its clone and worktree folder.`))
          .child(button("af-setup", "Set it up", () => openRepos({ step: "folder", repo: f.repo, machine: null }), "primary", { h: 26 }))))
        .child(div().text_size(12).text_color(t.dim).child("Each run gets a fresh worktree and branch (auto/<name>-<time>) from the repository's default branch.")),
      v_flex().gap(8).child(label("Runs"))
        .child(h_flex().gap(6).child(choice("af-k-agent", "An agent", f.kind === "agent", set("kind", "agent"))).child(choice("af-k-script", "A script", f.kind === "script", set("kind", "script"))))
        .when(f.kind === "agent", (el) => el
          .child(h_flex().gap(6).children(AGENTS.map(([k, l]) => choice(`af-a-${k}`, l, f.agent === k, (_e, cx) => {
            if (f.agent !== k) { f.agent = k; f.reasoning = ""; f.model.set_value(""); }
            f.error = null; cx.notify();
          }))))
          .child(this.modelBlock(f, set))
          .child(div().p(8).rounded(7).bg(t.canvas).border(1).border_color(t.input).text_size(12.5).child(Textarea.new(f.prompt)))
          .child(div().text_size(12).text_color(t.dim).child(`Runs once with this prompt (${f.agent === "codex" ? "codex exec" : `${f.agent} -p`}) and ends when the agent is done.${ident ? ` Uses ${f.repo}'s Claude identity: ${ident.name}.` : ""}`)))
        .when(f.kind === "script", (el) => el
          .child(div().p(8).rounded(7).bg(t.canvas).border(1).border_color(t.input).text_size(12.5).font_family("JetBrains Mono").child(Textarea.new(f.script)))
          .child(div().text_size(12).text_color(t.dim).child("Runs with bash in the run's worktree. A non-zero exit marks the run failed."))),
      f.kind === "agent" ? v_flex().gap(8).child(label("Permissions"))
        .child(h_flex().gap(6)
          .child(choice("af-p-skip", "Skip prompts", f.bypass, set("bypass", true)))
          .child(choice("af-p-normal", "Normal", !f.bypass, set("bypass", false))))
        .child(div().text_size(12).text_color(f.bypass ? t.blocked : t.dim).child(f.bypass
          ? `No one is there to approve anything, so the agent may edit files and run commands without asking (${f.agent === "claude" ? "--dangerously-skip-permissions" : f.agent === "codex" ? "--dangerously-bypass-approvals-and-sandbox" : "--allow-all"}). Its worktree keeps edits off your checkout, not its commands.`
          : "The agent's normal permissions. With no one to approve, anything that needs approval is refused, so the run may not finish its task.")) : null,
      v_flex().gap(8).child(label("Schedule"))
        .child(h_flex().gap(6).flex_wrap().children(PRESETS.map(([k, l]) => choice(`af-s-${k}`, l, f.preset === k, set("preset", k)))))
        .when(f.preset === "minutes" || f.preset === "hours", (el) => el.child(h_flex().gap(8).items_center()
          .child(div().w(80).child(field(f.n))).child(div().text_size(12.5).text_color(t.muted).child(f.preset === "minutes" ? "minutes" : "hours"))))
        .when(["daily", "weekdays", "weekly", "once"].includes(f.preset), (el) => el.child(h_flex().gap(8).items_center()
          .when(f.preset === "once", (e2) => e2.child(div().w(130).child(field(f.date))))
          .child(div().w(90).child(field(f.time))).child(div().text_size(12).text_color(t.dim).child(f.preset === "once" ? "YYYY-MM-DD and HH:MM (24-hour)" : "HH:MM (24-hour)"))))
        .when(f.preset === "weekly", (el) => el.child(h_flex().gap(6).flex_wrap().children(DAYS.map((d, i) => choice(`af-d-${i}`, d.slice(0, 3), f.day === i, set("day", i))))))
        .when(f.preset === "cron", (el) => el.child(field(f.cron)).child(div().text_size(12).text_color(t.dim).child("minute hour day month weekday, in this computer's time zone")))
        .child(preview)
        .child(div().text_size(12).text_color(t.dim).child("Runs on this computer, with the app open or not. A run missed while it was asleep or off runs once when it's back (within a day). If the last run is still going, the next one is skipped.")),
      f.error ? div().text_size(12.5).text_color("#F7A69B").child(f.error) : null,
      h_flex().gap(8).pt(4)
        .child(button("af-discard", "Discard", discard, null))
        .child(div().flex_1())
        .child(button("af-save", "Save", save(false), null, { disabled: f.busy }))
        .child(button("af-activate", f.busy ? "Saving…" : "Save and activate", save(true), "primary", { disabled: f.busy })));
  },

  // ---------- a run ----------
  resume(a, r) {
    return (_e, hcx) => hcx.spawn(async () => {
      try {
        const sess = sessionList().find((s) => s.space.id === r.space || s.id.endsWith(`/${r.space}`));
        if (r.state === "live") { if (sess) openSession(sess.id); return; }
        if (!r.worktree) throw new Error("This run never got a worktree.");
        // Put the worktree back on its branch if the run was archived without changes.
        const chk = await exec("sh", ["-c", '[ -d "$1" ] || git -C "$2" worktree add -q "$1" "$3"', "wt", r.worktree, r.clone, r.branch], { timeout: 60000 });
        if (chk.code !== 0) throw new Error((chk.stderr || "git worktree add failed").trim().split("\n").pop());
        let argv;
        if (r.kind !== "script") {
          argv = r.agent === "codex" ? (r.session ? ["codex", "resume", r.session] : ["codex", "resume", "--last"])
            : r.agent === "copilot" ? ["copilot", "--continue"]
            : r.session ? ["claude", "--resume", r.session] : ["claude", "--continue"];
          argv = await identityArgv(argv, r.agent, a.repo, null).catch(() => argv);
        }
        run("space.new", { name: `${a.name} · ${shortDate(r.started)} ${clock(r.started)}`.slice(0, 60), folder: r.worktree, machine: "", argv });
        go("sessions");
      } catch (e) { toastError("Couldn't resume the run", e); }
    });
  },

  runDetail(a, r) {
    const t = theme();
    const sess = r.state === "live" ? sessionList().find((s) => s.space.id === r.space || s.id.endsWith(`/${r.space}`)) : null;
    const ran = r.started && r.ended ? took(r.ended - r.started) : null;
    return panel("auto-run", null,
      h_flex().gap(10).items_center()
        .child(div().flex_1().text_size(11).font_semibold().text_color(t.muted).child(`RUN · ${when(r.started)}`))
        .when(r.state === "live", (el) => el.child(button("ar-open", "Open its session", (e, cx) => this.resume(a, r)(e, cx), "primary", { h: 26, disabled: !sess })))
        .when(r.state !== "live" && Boolean(r.worktree), (el) => el.child(button("ar-resume", r.kind === "script" ? "Open its worktree" : "Resume where it left off", this.resume(a, r), "primary", { h: 26 }))),
      muted([r.state === "failed" ? (r.exit != null ? `failed · exit ${r.exit}` : "failed") : r.state === "live" ? "running" : r.state === "refused" ? "not started" : `done${r.exit != null ? ` · exit ${r.exit}` : ""}`,
        ran ? `ran ${ran}` : null, r.branch, r.kept ? "worktree kept (it has changes)" : r.worktree && r.state !== "live" ? "worktree removed, branch kept" : null,
        r.schedulerRecovered ? `scheduler recovered ${when(r.schedulerRecovered)}` : null,
        r.manual ? "started by hand" : null].filter(Boolean).join(" · ")),
      r.error ? box(r.error, false) : null,
      r.state === "live" ? muted("Its last screen is kept here once it ends.") : box(r.screen || "(no output kept)"));
  },

  render(cx) {
    const t = theme();
    const sel = pick("auto.sel", null);
    if (sel === "new") {
      // "New automation" is clicked in the list panel, a different view, so the form is set up
      // here: in a spawned task, right after this render.
      if (this.af?.for !== "new" && !this.opening) {
        this.opening = true;
        cx.spawn(async (cx) => { this.startForm(null); this.opening = false; cx.notify(); });
      }
      return this.af?.for === "new" ? this.form(cx) : empty("Opening the form…");
    }
    const a = automation(sel) ?? automations()[0] ?? null;
    if (!a) { this.af = null; return empty("No automations yet. Add one with New automation."); }
    if (this.af?.for === a.id) return this.form(cx);
    this.af = null;

    const runs = runsOf(a.id);
    const r = runs.find((x) => x.id === pick("auto.run", null)) ?? runs.find((x) => x.state !== "skipped") ?? null;
    if (r?.state === "failed" && !A.seen[r.id]) cx.spawn(async () => { await markSeen([r.id]); });
    const [st, color] = autoStatus(a);
    const nx = nextRun(a);
    const ident = a.kind !== "script" && a.agent === "claude" ? identityFor(a.repo) : null;
    const confirmDel = this.del === a.id, builtIn = isBuiltIn(a), last = builtIn ? lastResult(a.id) : null;
    const act = (fn, what) => (_e, hcx) => { const run = fn(); hcx.notify(); hcx.spawn(async (cx) => { try { await run; } catch (e) { toastError(what, e); } cx.notify(); }); };

    return page("auto-page",
      h_flex().gap(10).items_center().flex_wrap()
        .child(glyph(autoGlyph(a)))
        .child(div().text_size(20).font_semibold().child(a.name))
        .child(pill(st, color, true))
        .child(chip(a.repo.split("/")[1], { mono: true }))
        .when(builtIn, (el) => el.child(chip("built in", {}))),
      h_flex().gap(8).flex_wrap()
        .child(button("au-run", inFlight(a) ? "Running…" : "Run now", act(() => runNow(a.id), "Couldn't start it"), "primary", { disabled: !repoPaths(a.repo, null) || directorStopped(a) || inFlight(a) }))
        .child(a.active
          ? button("au-pause", "Pause", act(() => setActive(a.id, false), "Couldn't pause it"))
          : button("au-resume", "Resume", act(() => setActive(a.id, true), "Couldn't resume it"), null, { disabled: !repoPaths(a.repo, null) }))
        .child(button("au-edit", "Edit", (_e, cx) => { this.startForm(a); cx.notify(); }))
        .child(div().flex_1())
        .when(!builtIn, (el) => el.child(confirmDel
          ? h_flex().gap(6).child(button("au-del-no", "Keep it", (_e, cx) => { this.del = null; cx.notify(); }))
            .child(button("au-del-yes", "Delete automation and its runs", act(async () => { this.del = null; await deleteAutomation(a.id); setPick("auto.sel", null); }, "Couldn't delete it"), "danger"))
          : button("au-del", "Delete", (_e, cx) => { this.del = a.id; cx.notify(); }, "danger"))),
      A.sched && !A.sched.installed && a.active ? h_flex().gap(10).items_center().p(10).rounded(8).bg("#251E10").border(1).border_color("#5C4719")
        .child(div().flex_1().text_size(12.5).text_color(t.blocked).child(`The scheduler job isn't installed${A.sched.error ? `: ${A.sched.error}` : ""}. Nothing runs on schedule until it is.`))
        .child(button("au-install", "Install it", act(() => ensureScheduler(true), "Couldn't install the scheduler job"), "primary", { h: 26 })) : null,
      panel("au-settings", "Settings",
        row("Repository", a.repo),
        builtIn ? row("Runs", "Built in: the process broker runs it on this schedule. Edit sets the schedule it uses.") : null,
        builtIn ? null : row("Runs", a.kind === "script" ? "A bash script" : `${agentName(a.agent)}, once with the prompt below${ident ? ` · as ${ident.name}` : ""}`),
        a.kind === "script" ? null : row("Model", describeModel(a)),
        a.kind === "script" ? null : row("Permissions", a.bypass === false ? "Normal: anything needing approval is refused" : "Skip prompts: it acts without asking"),
        row("Schedule", `${describe(a.schedule)}${builtIn && a.scheduleZone ? ` · ${a.scheduleZone} time` : ""}`),
        builtIn && a.scheduleError ? row("Not applied", div().text_color("#F7A69B").child(a.scheduleError)) : null,
        builtIn && a.scheduleNote ? row("Note", a.scheduleNote) : null,
        builtIn ? row("Last result", last ? `${last.line} · ${ago(last.r.ended ?? last.r.started)}` : "None yet") : null,
        builtIn ? null : row("Next run", a.active ? (onceDone(a) ? "None: it ran once" : when(nx)) : "Paused"),
        row("Last check", A.state.tick ? ago(A.state.tick) : "Not yet: the scheduler checks every minute"),
        builtIn ? muted("Command (read-only: what Run now runs)") : null,
        box(a.kind === "script" ? a.script : a.prompt, a.kind === "script")),
      panel("au-runs", `Runs (${runs.length})`,
        runs.length ? v_flex().gap(2).children(runs.map((x) => {
          const on = r?.id === x.id, skip = x.state === "skipped", refused = x.state === "refused";
          return h_flex().id(`ar-${x.id}`).gap(10).items_center().px(8).py(6).rounded(7).text_size(12.5)
            .bg(on ? t.selected : t.surface).when(!skip, (el) => el.cursor_pointer().hover((s) => s.bg(on ? t.selected : t.hover)).on_click(() => setPick("auto.run", x.id)))
            .child(skip ? div().size(8).flex_none().rounded_full().border(1).border_color(t.dim) : glyph(x.state === "live" ? "working" : x.state === "failed" ? "blocked" : "idle", 9))
            .child(div().w(150).flex_none().font_family("JetBrains Mono").text_color(t.dim).child(when(x.started ?? x.at)))
            .child(div().flex_1().min_w(0).truncate().text_color(skip ? t.dim : x.state === "failed" ? "#F7A69B" : t.foreground).child(
              skip ? `Skipped${x.count > 1 ? ` ${x.count} times` : ""}: the previous run was still going (last ${ago(x.at)})`
                : refused ? `Not started: ${x.reason}${x.count > 1 ? ` (${x.count} times)` : ""}`
                : x.state === "live" ? "Running" : x.state === "failed" ? (x.error ? `Failed: ${x.error}` : `Failed · exit ${x.exit ?? "?"}`) : "Done"))
            .child(div().text_size(11.5).text_color(t.dim).when(Boolean(x.started && x.ended), (el) => el.child(took(x.ended - x.started))))
            .when(!A.seen[x.id] && x.state === "failed", (el) => el.child(pill("new", "RED", true)));
        })) : muted(a.active ? "No runs yet." : "No runs yet. Resume it, or Run now."),
        r ? this.runDetail(a, r) : null));
  },
};
