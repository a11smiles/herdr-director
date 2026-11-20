// Dialogs opened as overlays: New session, Director settings.
import { div } from "gpui-kit";
import { h_flex, v_flex, InputState, Input, TextareaState, Textarea } from "gpui-base";
import { theme, props, machines, knownAgents, closeOverlay, run, exec, settings, appHome, pickFolder, notify } from "herdr";
import { chip, pill, button, muted, glyph } from "../lib/ui.js";
import { openRepos } from "../lib/nav.js";
import { S, cfg, projectKey, sessionList, setStatus, statusColor, toastError, refreshNow, loadConfig, configured, loadRepoIssues, machineName, repoEntries, repoPaths, projectsFolder, setProjectsFolder, tildify, expandPath, setEditor, agentInstructions, identities, identityFor, identityArgv, addIdentity, removeIdentity, setupIdentity } from "../lib/store.js";

export const label = (text) => div().text_size(11).font_semibold().text_color(theme().muted).child(text.toUpperCase());
export const choice = (id, text, on, onClick, opts = {}) => {
  const t = theme();
  return h_flex().id(id).h(28).px(10).gap(6).items_center().rounded(7).cursor_pointer().text_size(12.5).flex_none()
    .bg(on ? t.selected : t.raised).border(1).border_color(on ? t.accent : t.border).text_color(on ? t.foreground : t.muted)
    .when(Boolean(opts.off), (el) => el.opacity(0.45)).on_click(onClick).child(text);
};
export const field = (state, h = 32) => {
  const t = theme();
  return div().w_full().h(h).px(10).flex().items_center().rounded(7).bg(t.canvas).border(1).border_color(t.input).text_size(13).child(Input.new(state));
};
const slug = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40);
const close = () => { const id = props()?.overlay; if (id) closeOverlay(id); };

// ---------- New session ----------

export const newSession = {
  init() {
    const p = props() ?? {};
    const c = cfg();
    const first = repoEntries().find((r) => r.repo === p.repo) ?? repoEntries()[0] ?? null;
    this.ns = {
      machine: p.machine ?? null, repo: first?.repo ?? null, issue: p.issue ?? null,
      agent: null, agents: null, agentsFor: undefined, worktree: true, moveStatus: true, busy: false, error: null,
    };
    this.find = InputState.new({ placeholder: "Filter issues" });
    this.find.on("change", (_e, cx) => cx.notify());
    this.path = InputState.new({ placeholder: "Folder to start in, e.g. ~/code/app" });
    this.task = TextareaState.new({ placeholder: "First message for the agent (optional)", rows: 3 });
    this.syncPath();
    this.pickIssue(p.issue ?? null);
  },
  // The repo's clone on the chosen machine (set in Repositories) is where sessions start and branch from.
  syncPath() {
    const n = this.ns;
    this.path.set_value((n.repo ? repoPaths(n.repo, n.machine)?.clone : null) ?? projectsFolder(n.machine));
  },
  pickIssue(num) {
    const n = this.ns, c = cfg();
    n.issue = num;
    const proj = c.projects.find((x) => x.repo === n.repo);
    const it = proj ? S.projects[projectKey(proj)]?.items.find((x) => x.number === num) : (S.repoIssues[n.repo] ?? []).find((x) => x.number === num);
    this.task.set_value(it ? `Work on ${it.type ?? "issue"} #${it.number}: ${it.title}. Read it with \`gh issue view ${it.number} -R ${n.repo}\` and plan before you change code.` : "");
  },
  render(cx) {
    const t = theme(), c = cfg(), n = this.ns;
    const ms = machines().filter((m) => m.layout !== "unavailable");
    // Agents installed on the chosen machine.
    if (n.agentsFor !== n.machine) {
      n.agentsFor = n.machine; n.agents = null;
      cx.spawn(async (cx) => {
        try { n.agents = (await knownAgents({ on: n.machine })).filter((a) => a.installed); }
        catch (e) { n.agents = []; n.error = `Couldn't list agents: ${e?.message ?? e}`; }
        if (!n.agents.find((a) => a.key === n.agent)) n.agent = n.agents[0]?.key ?? null;
        cx.notify();
      });
    }
    const proj = c.projects.find((x) => x.repo === n.repo) ?? null;
    const data = proj ? S.projects[projectKey(proj)] : null;
    // No project attached: fall back to the repository's own open issues.
    if (n.repo && !proj && S.repoIssues[n.repo] === undefined && n.issuesFor !== n.repo) {
      n.issuesFor = n.repo;
      const repo = n.repo;
      cx.spawn(async (cx) => {
        try { await loadRepoIssues(repo); } catch (e) { S.repoIssues[repo] = []; n.error = `Couldn't list issues: ${e?.message ?? e}`; }
        cx.notify();
      });
    }
    const paths = n.repo ? repoPaths(n.repo, n.machine) : null;
    const notSetUp = Boolean(n.repo && !paths); // a hint only: the session can still start in the folder below
    const q = this.find.value().trim().toLowerCase();
    const open = (data?.items ?? (proj ? [] : S.repoIssues[n.repo] ?? [])).filter((it) => it.state === "OPEN" && it.type !== c.types.question && !c.statuses.done.includes(it.status))
      .filter((it) => !q || `#${it.number} ${it.title}`.toLowerCase().includes(q))
      .sort((a, b) => (c.statuses.work.indexOf(a.status) - c.statuses.work.indexOf(b.status)) || a.number - b.number).slice(0, 40);
    const issue = (data?.items ?? (proj ? [] : S.repoIssues[n.repo] ?? [])).find((it) => it.number === n.issue) ?? null;
    const branch = issue ? `${issue.number}-${slug(issue.title)}` : null;
    const agent = (n.agents ?? []).find((a) => a.key === n.agent) ?? null;

    // Runs with the click's own cx: one kept from render is dead by the time you click.
    const create = (_e, hcx) => {
      if (n.busy || !agent) return;
      n.busy = true; n.error = null; hcx.notify();
      hcx.spawn(async (cx) => {
        try {
          let folder = (await expandPath(n.machine, this.path.value().trim())) || undefined;
          if (issue && n.worktree && folder) {
            // Worktrees go where the repo says (Repositories); else herdr's worktree directory.
            const base = paths?.worktrees ? paths.worktrees.replace(/\/$/, "") : `${settings()?.worktrees?.directory ?? "~/.herdr/worktrees"}/${n.repo.split("/")[1]}`;
            const script = 'src="$1"; dir="$2"; br="$3"; case "$src" in "~"*) src="$HOME${src#\\~}";; esac; case "$dir" in "~"*) dir="$HOME${dir#\\~}";; esac; mkdir -p "$(dirname "$dir")"; if [ -d "$dir" ]; then echo "$dir"; exit 0; fi; git -C "$src" fetch -q origin 2>/dev/null; if git -C "$src" show-ref -q --verify "refs/heads/$br"; then git -C "$src" worktree add "$dir" "$br" >&2; else git -C "$src" worktree add -b "$br" "$dir" >&2; fi && echo "$dir"';
            const r = await exec("sh", ["-c", script, "wt", folder, `${base}/${branch}`, branch], { on: n.machine, timeout: 60000 });
            if (r.code !== 0) throw new Error((r.stderr || "git worktree add failed").trim().split("\n").pop());
            folder = r.stdout.trim().split("\n").pop();
          }
          run("space.new", {
            name: issue ? `#${issue.number} ${issue.title}`.slice(0, 60) : undefined,
            folder, machine: n.machine ?? "", argv: await identityArgv(agent.run, agent.key, n.repo, n.machine), task: this.task.value().trim() || undefined,
          });
          if (issue && data && n.moveStatus && issue.status !== "In Progress" && c.statuses.wip[0]) {
            setStatus({ ...issue, project: data }, c.statuses.wip[0]).catch((e) => toastError("Session started, but the status didn't change", e));
          }
          close();
        } catch (e) { n.error = String(e?.message ?? e); n.busy = false; cx.notify(); }
      });
    };

    return v_flex().size_full().bg(t.popover)
      .child(h_flex().h(52).px(20).items_center().border_b(1).border_color(t.border)
        .child(div().flex_1().text_size(15).font_semibold().child("New session"))
        .child(div().id("ns-x").cursor_pointer().text_color(t.dim).on_click(() => close()).child("✕")))
      .child(v_flex().id("ns-body").flex_1().min_h(0).overflow_y_scrollbar().px(20).py(16).gap(16)
        .child(v_flex().gap(8).child(label("Machine"))
          .child(h_flex().gap(6).flex_wrap().children(ms.map((m) => choice(`nm-${m.name ?? "here"}`, machineName(m.name), (m.name ?? null) === (n.machine ?? null), (_e, cx) => { n.machine = m.name ?? null; this.syncPath(); cx.notify(); })))))
        .child(v_flex().gap(8).child(label("Repository"))
          .child(h_flex().gap(6).flex_wrap()
            .children(repoEntries().map((r) => choice(`np-${r.repo}`, r.repo.split("/")[1], r.repo === n.repo, (_e, cx) => { n.repo = r.repo; this.syncPath(); this.pickIssue(null); cx.notify(); })))
            .child(choice("np-none", "None", n.repo === null, (_e, cx) => { n.repo = null; this.syncPath(); this.pickIssue(null); cx.notify(); })))
          .when(notSetUp, (el) => el.child(h_flex().gap(10).items_center().p(10).rounded(8).bg("#251E10").border(1).border_color("#5C4719")
            .child(div().flex_1().text_size(12.5).text_color(t.blocked).child(`${n.repo} isn't set up on ${machineName(n.machine)}. You can still start in the folder below, or set it up so Director knows its clone and worktrees.`))
            .child(button("ns-setup", "Set it up", () => { close(); openRepos({ step: "folder", repo: n.repo, machine: n.machine }); }, "primary", { h: 26 }))))
          .when(repoEntries().length === 0, (el) => el.child(h_flex().gap(10).items_center()
            .child(div().flex_1().text_size(12.5).text_color(t.dim).child("No repositories yet. A plain session starts in the folder below."))
            .child(button("ns-addrepo", "Add a repository", () => { close(); openRepos(); }, null, { h: 26 })))))
        .when(Boolean(n.repo), (el) => el.child(v_flex().gap(8).child(label("Issue"))
          .child(field(this.find))
          .child(v_flex().id("ns-issues").max_h(170).min_h(0).overflow_y_scroll().gap(2).rounded(8).border(1).border_color(t.border).p(4)
            .child(h_flex().id("ni-none").h(30).px(8).gap(8).items_center().rounded(6).cursor_pointer().bg(n.issue === null ? t.selected : t.popover)
              .on_click((_e, cx) => { this.pickIssue(null); cx.notify(); })
              .child(div().text_size(12.5).text_color(t.muted).child("No issue: a plain session")))
            .children(open.map((it) => h_flex().id(`ni-${it.number}`).h(30).px(8).gap(8).items_center().rounded(6).cursor_pointer()
              .bg(n.issue === it.number ? t.selected : t.popover).hover((s) => s.bg(n.issue === it.number ? t.selected : t.hover))
              .on_click((_e, cx) => { this.pickIssue(it.number); cx.notify(); })
              .child(div().font_family("JetBrains Mono").text_size(11.5).text_color(t.dim).w(48).child(`#${it.number}`))
              .child(div().flex_1().min_w(0).truncate().text_size(12.5).child(it.title))
              .when(Boolean(it.status), (e2) => e2.child(pill(it.status, statusColor(data, it.status), true)))))
            .when(!data && Boolean(proj), (e2) => e2.child(div().p(8).text_size(12).text_color(t.dim).child("Loading issues…")))
            .when(!proj && S.repoIssues[n.repo] === undefined, (e2) => e2.child(div().p(8).text_size(12).text_color(t.dim).child("Loading issues…")))
            .when(!proj && S.repoIssues[n.repo]?.length === 0, (e2) => e2.child(div().p(8).text_size(12).text_color(t.dim).child("No open issues in this repository."))))))
        .child(v_flex().gap(8).child(label("Agent"))
          .child(n.agents === null ? muted("Checking what's installed…")
            : n.agents.length ? h_flex().gap(6).flex_wrap().children(n.agents.map((a) => choice(`na-${a.key}`, a.name, a.key === n.agent, (_e, cx) => { n.agent = a.key; cx.notify(); })))
            : muted("No agents found on this machine. herdr reads them from programs.json.")))
        .child(v_flex().gap(8).child(label("Folder"))
          .child(h_flex().gap(8).items_center().child(div().flex_1().min_w(0).child(field(this.path)))
            .when(!n.machine, (el) => el.child(button("ns-browse", "Browse…", (_e, cx) => cx.spawn(async (cx) => {
              const p = await pickFolder({ prompt: "Start here" }).catch(() => null);
              if (p) { this.path.set_value(tildify(p)); cx.notify(); }
            }), null, { h: 32 }))))
          .when(Boolean(issue), (el) => el
            .child(h_flex().id("ns-wt").gap(8).items_center().cursor_pointer().on_click((_e, cx) => { n.worktree = !n.worktree; cx.notify(); })
              .child(check(n.worktree)).child(div().text_size(12.5).truncate().child(`New worktree on branch ${branch}${paths?.worktrees ? ` in ${paths.worktrees}` : ""}`)))
            .when(Boolean(data), (e3) => e3.child(h_flex().id("ns-st").gap(8).items_center().cursor_pointer().on_click((_e, cx) => { n.moveStatus = !n.moveStatus; cx.notify(); })
              .child(check(n.moveStatus)).child(div().text_size(12.5).child(`Move the issue to ${c.statuses.wip[0] ?? "In Progress"}`))))))
        .child(v_flex().gap(8).child(label("First message"))
          .child(div().p(8).rounded(7).bg(t.canvas).border(1).border_color(t.input).text_size(12.5).child(Textarea.new(this.task)))))
      .child(h_flex().h(60).px(20).gap(10).items_center().border_t(1).border_color(t.border)
        .child(div().flex_1().text_size(12).text_color(n.error ? "#F2705F" : t.dim).child(n.error ?? (agent ? `${agent.name} on ${machineName(n.machine)}${/claude/i.test(agent.key ?? "") && n.repo && identityFor(n.repo) ? ` · as ${identityFor(n.repo).name}` : ""}` : "")))
        .child(button("ns-cancel", "Cancel", () => close()))
        .child(button("ns-go", n.busy ? "Starting…" : "Start session", create, "primary", { disabled: n.busy || !agent })));
  },
};

function check(on) {
  const t = theme();
  return div().size(16).flex_none().rounded(4).border(1.5).border_color(on ? t.accent : t.input).bg(on ? t.accent : t.canvas)
    .flex().items_center().justify_center().text_color(t.accent_foreground).text_size(11).child(on ? "✓" : "");
}

// ---------- Settings ----------

export const settingsView = {
  init() {
    this.editorIn = InputState.new({ placeholder: "micro", value: cfg().editor.join(" ") });
    this.editorIn.on("submit", (_e, cx) => cx.spawn(async () => { try { await setEditor(this.editorIn.value()); } catch (e) { toastError("Couldn't save it", e); } }));
    this.folderIn = {};
    for (const m of machines()) {
      const k = m.name ?? "";
      this.folderIn[k] = InputState.new({ placeholder: "~/code", value: cfg().projectsFolder?.[k] ?? "" });
      this.folderIn[k].on("submit", (_e, cx) => this.saveFolder(m.name ?? null, cx));
    }
    this.ai = {};
    this.idName = InputState.new({ placeholder: "Name, e.g. Acme" });
    this.idDir = InputState.new({ placeholder: "~/.claude-acme" });
    this.idDir.on("submit", (_e, cx) => this.addId(cx));
  },
  addId(cx) {
    const name = this.idName.value(), dir = this.idDir.value();
    cx.spawn(async (cx) => {
      try { const msg = await addIdentity(name, dir); this.idName.set_value(""); this.idDir.set_value(""); notify({ title: `Added ${name.trim()}`, body: msg, level: "info" }); }
      catch (e) { toastError("Couldn't add it", e); }
      cx.notify();
    });
  },
  // Which agents on a machine have Director's instructions: checked once per machine per opening.
  aiState(m, cx) {
    const k = m.name ?? "";
    if (!this.ai[k]) {
      this.ai[k] = { busy: true };
      cx.spawn(async (cx) => {
        try { this.ai[k] = { state: await agentInstructions(m.name ?? null) }; }
        catch (e) { this.ai[k] = { error: String(e?.message ?? e) }; }
        cx.notify();
      });
    }
    return this.ai[k];
  },
  aiDo(m, action, cx) {
    const k = m.name ?? "";
    this.ai[k] = { ...this.ai[k], busy: true }; cx.notify();
    cx.spawn(async (cx) => {
      try { this.ai[k] = { state: await agentInstructions(m.name ?? null, action) }; }
      catch (e) { this.ai[k] = { error: String(e?.message ?? e) }; toastError("Couldn't update the instructions", e); }
      cx.notify();
    });
  },
  saveFolder(machine, cx) {
    const k = machine ?? "", st = this.folderIn[k];
    if (!st) return;
    cx.spawn(async () => { try { await setProjectsFolder(machine, st.value()); } catch (e) { toastError("Couldn't save it", e); } });
  },
  render(cx) {
    const t = theme(), c = cfg();
    const path = `${appHome()}/director/config.json`;
    const row = (k, v) => h_flex().gap(10).items_start().text_size(12.5).child(div().w(140).flex_none().pt(1).text_color(t.muted).child(k)).child(div().flex_1().min_w(0).pr(4).child(v));
    const state = (p) => { const k = projectKey(p), e = S.projectErrors[k], d = S.projects[k];
      return h_flex().gap(8).items_center().child(glyph(e ? "blocked" : d ? "working" : "idle", 9))
        .child(div().font_family("JetBrains Mono").child(`${p.repo} → project ${k}`))
        .child(div().text_color(e ? "#F2705F" : t.dim).truncate().child(e ?? (d ? `${d.items.length} items` : "not loaded yet"))); };
    return v_flex().size_full().bg(t.popover)
      .child(h_flex().h(52).px(20).items_center().border_b(1).border_color(t.border)
        .child(div().flex_1().text_size(15).font_semibold().child("Director settings"))
        .child(div().id("set-x").cursor_pointer().text_color(t.dim).on_click(() => close()).child("✕")))
      .child(v_flex().id("set-body").flex_1().min_h(0).overflow_y_scrollbar().px(24).py(16).gap(14)
        .child(muted("Director reads one file. Edit it by hand, or ask an agent to (\"add my project 3 for acme/app to Director\"). It reloads within a few seconds."))
        .child(row("Config", div().font_family("JetBrains Mono").child(path)))
        .child(row("State", S.configError === "missing" ? "not created yet: Director writes it when you add a repository" : S.configError ? div().text_color("#F2705F").child(S.configError) : configured() ? "loaded" : "loaded, no projects yet"))
        .child(row("Projects", v_flex().gap(4).children(c.projects.map(state))))
        .child(row("GitHub", `through gh (${S.last.github ? `synced ${Math.round((Date.now() - S.last.github) / 60000)}m ago` : "not synced"}); every ${c.refreshSeconds.github}s`))
        .child(row("Projects folder", v_flex().gap(6)
          .child(div().text_size(11.5).text_color(t.dim).child("Where you keep code on each machine. New repositories clone to <folder>/<repo>, and sessions without a repository start here."))
          .children(machines().filter((m) => this.folderIn[m.name ?? ""]).map((m) => v_flex().gap(6).w_full().min_w(0)
            .child(h_flex().gap(8).items_center().text_size(12)
              .child(div().flex_1().min_w(0).truncate().text_color(t.muted).child(machineName(m.name)))
              .child(div().flex_none().text_size(11).text_color(t.dim).child(c.projectsFolder?.[m.name ?? ""] ? "saved" : "default ~/code")))
            .child(h_flex().gap(8).items_center().w_full().min_w(0)
              .child(div().flex_1().min_w(0).h(28).px(8).flex().items_center().overflow_hidden().rounded(6).bg(t.canvas).border(1).border_color(t.input).font_family("JetBrains Mono").text_size(12).child(Input.new(this.folderIn[m.name ?? ""])))
              .when(!m.name, (el) => el.child(button("set-pf-browse", "Browse…", (_e, cx) => cx.spawn(async (cx) => {
                const p = await pickFolder({ prompt: "Use this folder" }).catch(() => null);
                if (p) { this.folderIn[""].set_value(tildify(p)); await setProjectsFolder(null, tildify(p)).catch((e) => toastError("Couldn't save it", e)); cx.notify(); }
              }), null, { h: 28 })))
              .child(button(`set-pf-${m.name ?? "here"}`, "Save", (_e, cx) => this.saveFolder(m.name ?? null, cx), null, { h: 28 })))))))
        .child(row("Editor", v_flex().gap(6)
          .child(h_flex().gap(8).items_center()
            .child(div().flex_1().min_w(0).h(28).px(8).flex().items_center().rounded(6).bg(t.canvas).border(1).border_color(t.input).font_family("JetBrains Mono").text_size(12).child(Input.new(this.editorIn)))
            .child(button("set-editor", "Save", (_e, cx) => cx.spawn(async () => { try { await setEditor(this.editorIn.value()); } catch (e) { toastError("Couldn't save it", e); } }), null, { h: 26 })))
          .child(div().text_size(11.5).text_color(t.dim).child("Worktree files open in this, in a terminal beside the agent. It must be installed on the session's machine (micro: brew install micro)."))))
        .child(row("Answer keys", Object.keys(c.answerKeys ?? {}).join(", ") || "none"))
        .child(row("Claude identities", v_flex().gap(8)
          .child(div().text_size(11.5).text_color(t.dim).child("Extra Claude accounts, one per customer you bill. Each is its own config folder: sign in once with CLAUDE_CONFIG_DIR=<folder> claude. Director adds its status line (the account's usage on the dashboard) and its TodoWrite hook (Claude's todo list as the plan) to <folder>/settings.json. It won't replace a status line you already set. Choose an identity per repository in Repositories; its Claude sessions then run as that account. Everything else uses your default Claude."))
          .children(identities().map((i) => h_flex().id(`id-${i.key}`).gap(8).items_center().text_size(12.5)
            .child(div().w(110).flex_none().truncate().child(i.name))
            .child(div().flex_1().min_w(0).truncate().font_family("JetBrains Mono").text_size(11.5).text_color(t.dim).child(i.configDir))
            .child(button(`id-su-${i.key}`, "Set up Claude", (_e, cx) => cx.spawn(async () => { try { notify({ title: i.name, body: await setupIdentity(i), level: "info" }); } catch (e) { toastError("Couldn't set it up", e); } }), null, { h: 24 }))
            .child(button(`id-rm-${i.key}`, "Remove", (_e, cx) => cx.spawn(async (cx) => { try { await removeIdentity(i.key); } catch (e) { toastError("Couldn't remove it", e); } cx.notify(); }), "danger", { h: 24 }))))
          .child(h_flex().gap(8).items_center()
            .child(div().w(110).flex_none().h(28).px(8).flex().items_center().rounded(6).bg(t.canvas).border(1).border_color(t.input).text_size(12).child(Input.new(this.idName)))
            .child(div().flex_1().min_w(0).h(28).px(8).flex().items_center().rounded(6).bg(t.canvas).border(1).border_color(t.input).font_family("JetBrains Mono").text_size(12).child(Input.new(this.idDir)))
            .child(button("id-add", "Add", (_e, cx) => this.addId(cx), null, { h: 28 })))))
        .child(row("Usage meters", (c.usage ?? []).map((u) => u.name).join(", ") || "none"))
        .child(div().h(1).bg(t.border))
        .child(div().text_size(13).font_semibold().child("Agent instructions"))
        .child(muted("Adds a short section to each agent's own global instructions (Claude Code's CLAUDE.md, Codex's AGENTS.md, Copilot CLI's copilot-instructions.md), so \"start a new session in herdr\" opens it in this app's sidebar instead of the TUI or as a sub-agent. Only Director's marked section is changed; the first change keeps a .director-bak copy. New agent sessions pick it up."))
        .child(v_flex().gap(8).children(machines().filter((m) => m.layout !== "unavailable").map((m) => {
          const k = m.name ?? "", st = this.aiState(m, cx), got = st.state ?? {};
          const present = ["claude", "codex", "copilot"].filter((a) => got[a] && got[a] !== "none");
          const done = present.length > 0 && present.every((a) => got[a] === "yes"), any = present.some((a) => got[a] === "yes");
          const name = { claude: "Claude Code", codex: "Codex", copilot: "Copilot CLI" };
          return h_flex().id(`ai-${k || "here"}`).gap(10).items_center().px(12).py(10).rounded(8).bg(t.raised).border(1).border_color(t.border)
            .child(div().w(130).flex_none().truncate().text_size(12.5).text_color(t.foreground).child(machineName(m.name)))
            .child(h_flex().flex_1().min_w(0).gap(6).flex_wrap().items_center()
              .when(Boolean(st.error), (el) => el.child(div().text_size(12).text_color("#F2705F").child(st.error)))
              .when(!st.error && !st.state, (el) => el.child(div().text_size(12).text_color(t.dim).child("Checking…")))
              .when(Boolean(st.state), (el) => el.children(["claude", "codex", "copilot"].map((a) =>
                chip(`${got[a] === "yes" ? "✓" : got[a] === "none" ? "–" : "○"} ${name[a]}${got[a] === "none" ? " not installed" : ""}`, { h: 22 })))))
            .child(button(`ai-do-${k || "here"}`, st.busy ? "Working…" : done ? "Update" : "Install", (_e, cx) => this.aiDo(m, "install", cx), done ? null : "primary", { h: 28, disabled: st.busy || !st.state || present.length === 0 }))
            .when(any, (el) => el.child(button(`ai-rm-${k || "here"}`, "Remove", (_e, cx) => this.aiDo(m, "remove", cx), null, { h: 28, disabled: st.busy })));
        })))
        .child(div().text_size(11.5).text_color(t.dim).child("New sessions start with director/bin/director-session, which must be on that machine (it is on this one; copy director/bin to others)."))
        .child(div().h(1).bg(t.border))
        .child(div().text_size(13).font_semibold().child("Helpers for agents"))
        .child(muted("Small helpers in director/bin feed Director's meters:"))
        .child(v_flex().gap(4).font_family("JetBrains Mono").text_size(12).text_color(t.foreground)
          .child("claude-statusline   Claude Code context and plan usage (set as its statusLine)")
          .child("agent-context       Codex and Copilot CLI context, from their session logs")
          .child("codex-usage         Codex plan usage")
          .child("gpu-usage           Apple Silicon GPU usage")
          .child("director-session    starts an agent as its own session in the app")
          .child("director-plan       plan steps as herdr status records")))
      .child(h_flex().h(60).px(20).gap(10).items_center().border_t(1).border_color(t.border)
        .child(div().flex_1())
        .child(button("set-repos", "Repositories…", () => { close(); openRepos(); }))
        .child(button("set-edit", "Edit config", () => { run("tab.new", { name: "Director config", argv: [...c.editor, path] }); close(); }))
        .child(button("set-reload", "Reload and sync now", (_e, hcx) => hcx.spawn(async (cx) => { await loadConfig(); await refreshNow().catch((e) => toastError("Sync failed", e)); cx.notify(); }), "primary", { icon: "refresh" })));
  },
};
