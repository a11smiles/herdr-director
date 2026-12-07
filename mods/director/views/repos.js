// Repositories dialog. Director starts from a repository: where it's cloned on each machine
// (and where its worktrees go), then the one GitHub project linked to it.
//
// props().start (optional): { step: "folder", repo, machine } to set a repo up on a machine,
// or { step: "project", repo } to choose its project.
import { div } from "gpui-kit";
import { h_flex, v_flex, InputState, Input } from "gpui-base";
import { theme, props, closeOverlay, machines, pickFolder, notify } from "herdr";
import { chip, button, muted, glyph, ago, icon } from "../lib/ui.js";
import {
  S, projectKey, repoEntries, repoEntry, saveRepo, removeRepo, forgetRepoMachine, listGithubRepos, findGithubRepo, installProjectConfig,
  repoProjects, findGithubProject, identities, setRepoIdentity, inspectFolder, cloneRepo, excludeWorktrees, machineName, toastError, projectsFolder, tildify,
} from "../lib/store.js";

const close = () => { const id = props()?.overlay; if (id) closeOverlay(id); };
const label = (text) => div().text_size(11).font_semibold().text_color(theme().muted).child(text.toUpperCase());
const field = (state, w) => {
  const t = theme();
  return div().when(Boolean(w), (el) => el.w(w).flex_none()).when(!w, (el) => el.flex_1().min_w(0)).h(30).px(10).flex().items_center().rounded(7)
    .bg(t.canvas).border(1).border_color(t.input).text_size(12.5).font_family("JetBrains Mono").child(Input.new(state));
};
const repoName = (repo) => repo.split("/")[1] ?? repo;
const REPO_RE = /^[\w.-]+\/[\w.-]+$/;

export const reposView = {
  init(cx) {
    this.w = null; // the add / set-up wizard, when open
    this.repoFilter = InputState.new({ placeholder: "Filter, or type owner/name" });
    this.repoFilter.on("change", (_e, cx) => cx.notify());
    this.repoFilter.on("submit", (_e, cx) => { const v = this.repoFilter.value().trim(); if (REPO_RE.test(v)) this.pickRepo(v, cx); });
    this.cloneIn = InputState.new({ placeholder: "~/code/repo" });
    this.cloneIn.on("change", (_e, cx) => { if (this.w && !this.w.wtEdited) this.wtIn.set_value(`${this.cloneIn.value().replace(/\/$/, "")}/.worktrees`); if (this.w) this.w.check = null; cx.notify(); });
    this.cloneIn.on("blur", (_e, cx) => this.check(cx));
    this.wtIn = InputState.new({ placeholder: "~/code/repo/.worktrees" });
    this.wtIn.on("change", (_e, cx) => { if (this.w) this.w.wtEdited = true; cx.notify(); });
    this.ownerIn = InputState.new({ placeholder: "owner" });
    this.numIn = InputState.new({ placeholder: "number" });
    this.numIn.on("submit", (_e, cx) => this.findProject(cx));
    this.repos = null; this.reposError = null;
    const start = props()?.start;
    if (start?.repo) this.open(start.step ?? "folder", cx, start.repo, start.machine ?? null);
  },

  // ----- wizard steps: repo → folder → project -----
  open(step, cx, repo = null, machine = null) {
    this.w = { step, repo, machine, existing: Boolean(repo && repoEntry(repo)), check: null, wtEdited: false, projects: null, projectsError: null, project: undefined, busy: null, error: null };
    if (step === "repo" && this.repos === null) this.loadRepos(cx);
    if (step === "folder") this.prefillFolder(cx);
    if (step === "project") this.loadProjects(cx);
    cx.notify();
  },
  loadRepos(cx) {
    this.repos = null; this.reposError = null;
    cx.spawn(async (cx) => {
      try { this.repos = await listGithubRepos(); } catch (e) { this.repos = []; this.reposError = String(e?.message ?? e); }
      cx.notify();
    });
  },
  pickRepo(repo, cx) {
    if (!this.w) return; // the wizard closed before this click landed
    this.w.repo = repo;
    this.w.existing = Boolean(repoEntry(repo));
    this.w.step = "folder";
    this.prefillFolder(cx);
    cx.notify();
  },
  prefillFolder(cx) {
    if (!this.w) return; // the wizard closed before this click landed
    const w = this.w, have = repoEntry(w.repo)?.machines ?? {};
    const mine = have[w.machine ?? ""];
    const other = Object.values(have)[0];
    const clone = mine?.clone ?? (other?.clone && !w.machine ? other.clone : null) ?? `${projectsFolder(w.machine)}/${repoName(w.repo)}`;
    this.cloneIn.set_value(clone);
    this.wtIn.set_value(mine?.worktrees ?? `${clone.replace(/\/$/, "")}/.worktrees`);
    w.wtEdited = Boolean(mine?.worktrees && mine.worktrees !== `${clone.replace(/\/$/, "")}/.worktrees`);
    this.check(cx);
  },
  check(cx) {
    const w = this.w;
    if (!w || w.step !== "folder") return;
    const path = this.cloneIn.value().trim(), machine = w.machine, repo = w.repo;
    if (!path) { w.check = null; cx.notify(); return; }
    w.check = { state: "checking" };
    cx.notify();
    cx.spawn(async (cx) => {
      let res;
      try { res = await inspectFolder(machine, path, repo); } catch (e) { res = { state: "error", error: String(e?.message ?? e) }; }
      if (this.w === w && this.cloneIn.value().trim() === path && w.machine === machine) { w.check = res; cx.notify(); }
    });
  },
  canUseFolder() {
    const c = this.w?.check;
    return Boolean(c && (c.state === "missing" || c.state === "empty" || (c.state === "clone" && c.matches)));
  },
  async finishFolder(cx) {
    if (!this.w) return; // the wizard closed before this click landed
    const w = this.w, clone = this.cloneIn.value().trim(), worktrees = this.wtIn.value().trim();
    if (!this.canUseFolder() || w.busy) return;
    w.error = null;
    try {
      if (w.check.state !== "clone") { w.busy = `Cloning ${w.repo}…`; cx.notify(); await cloneRepo(w.machine, w.repo, clone); }
      w.busy = "Saving…"; cx.notify();
      await excludeWorktrees(w.machine, clone, worktrees).catch(() => {});
      await saveRepo({ repo: w.repo, machine: w.machine, clone, worktrees });
      await installProjectConfig(w.machine, clone, w.repo);
      w.busy = null;
      // A new repo goes on to its project; setting up another machine is done here.
      if (!w.existing && !repoEntry(w.repo)?.project) { w.step = "project"; this.loadProjects(cx); } else this.w = null;
    } catch (e) { w.busy = null; w.error = String(e?.message ?? e); }
    cx.notify();
  },
  loadProjects(cx) {
    if (!this.w) return; // the wizard closed before this click landed
    const w = this.w;
    w.projects = null; w.projectsError = null;
    w.project = repoEntry(w.repo)?.project ?? null; // a project is optional: "No project" until you pick one
    cx.spawn(async (cx) => {
      try { w.projects = await repoProjects(w.repo); } catch (e) { w.projects = []; w.projectsError = String(e?.message ?? e); }
      cx.notify();
    });
  },
  findProject(cx) {
    const w = this.w, owner = this.ownerIn.value().trim().replace(/^@/, ""), num = Number(this.numIn.value().trim());
    if (!w || !owner || !num) return;
    cx.spawn(async (cx) => {
      try { const p = await findGithubProject(owner, num); w.projects = [p, ...(w.projects ?? []).filter((x) => !(x.owner === p.owner && x.number === p.number))]; w.project = { owner: p.owner, number: p.number }; }
      catch (e) { toastError("Couldn't find that project", e); }
      cx.notify();
    });
  },
  async finishProject(cx) {
    if (!this.w) return; // the wizard closed before this click landed
    const w = this.w;
    if (w.busy) return;
    w.busy = "Saving…"; cx.notify();
    try { await saveRepo({ repo: w.repo, project: w.project ?? null }); this.w = null; }
    catch (e) { w.busy = null; w.error = String(e?.message ?? e); }
    cx.notify();
  },

  // ----- drawing -----
  render(cx) {
    const t = theme();
    const body = this.w ? this.wizard(cx) : this.overview(cx);
    return v_flex().size_full().bg(t.popover)
      .child(h_flex().h(52).px(20).gap(10).items_center().border_b(1).border_color(t.border)
        .when(Boolean(this.w), (el) => el.child(div().id("rp-back").cursor_pointer().text_color(t.dim).hover((s) => s.text_color(t.foreground))
          .on_click((_e, cx) => { this.w = null; cx.notify(); }).child("‹ Repositories")))
        .child(div().flex_1().text_size(15).font_semibold().child(this.w ? this.title() : "Repositories"))
        .child(div().id("rp-x").cursor_pointer().text_color(t.dim).on_click(() => close()).child("✕")))
      .child(v_flex().id("rp-body").flex_1().min_h(0).overflow_y_scrollbar().px(20).py(16).gap(16).child(body))
      .child(h_flex().h(52).px(20).gap(10).items_center().border_t(1).border_color(t.border)
        .child(div().flex_1().text_size(11.5).text_color(t.dim).child("Saved to director/config.json."))
        .child(button("rp-done", "Done", () => close(), this.w ? null : "primary")));
  },

  title() {
    const w = this.w;
    if (w.step === "repo") return "Add a repository";
    if (w.step === "folder") return `${repoName(w.repo)} · where it lives`;
    return `${repoName(w.repo)} · project`;
  },

  overview() {
    const t = theme();
    const list = repoEntries();
    const ms = machines();
    return v_flex().gap(14)
      .child(h_flex().items_center().child(div().flex_1().child(label("In Director")))
        .child(button("rp-add", "Add a repository", (_e, cx) => this.open("repo", cx), "primary", { icon: "plus", h: 28 })))
      .children(list.map((r) => {
        const k = r.project ? projectKey(r) : null, d = k ? S.projects[k] : null, err = k ? S.projectErrors[k] : null;
        return v_flex().id(`rp-${r.repo}`).gap(8).p(12).rounded(10).bg(t.raised).border(1).border_color(t.border)
          .child(h_flex().gap(10).items_center()
            .child(icon("branch", 15, t.muted))
            .child(div().flex_1().min_w(0).truncate().font_family("JetBrains Mono").text_size(13).font_semibold().child(r.repo))
            .child(button(`rp-rm-${r.repo}`, "Remove", (_e, cx) => cx.spawn(async () => { try { await removeRepo(r.repo); } catch (e) { toastError("Couldn't remove it", e); } }), "danger", { h: 26 })))
          .child(h_flex().gap(8).items_center().text_size(12.5)
            .child(div().w(70).flex_none().text_color(t.dim).child("Project"))
            .child(r.project
              ? h_flex().flex_1().min_w(0).gap(6).items_center().child(glyph(err ? "blocked" : d ? "working" : "idle", 8))
                .child(div().truncate().child(d ? `${d.title} · ${d.items.length} items` : `${r.project.owner} #${r.project.number}`))
                .when(Boolean(err), (el) => el.child(div().truncate().text_color("#F2705F").child(err)))
              : div().flex_1().text_color(t.dim).child("None yet"))
            .child(button(`rp-proj-${r.repo}`, r.project ? "Change" : "Choose", (_e, cx) => this.open("project", cx, r.repo), null, { h: 24 })))
          .when(identities().length > 0, (el) => el.child(h_flex().gap(8).items_center().text_size(12.5)
            .child(div().w(70).flex_none().text_color(t.dim).child("Claude"))
            .child(h_flex().flex_1().min_w(0).gap(6).flex_wrap().children([{ key: null, name: "Default" }, ...identities()].map((i) => {
              const on = (r.identity ?? null) === i.key;
              return h_flex().id(`rp-id-${r.repo}-${i.key ?? "default"}`).h(24).px(10).items_center().rounded(7).text_size(12).cursor_pointer()
                .bg(on ? t.selected : t.popover).border(1).border_color(on ? t.accent : t.border).text_color(on ? t.foreground : t.muted)
                .on_click(() => setRepoIdentity(r.repo, i.key).catch((e) => toastError("Couldn't change it", e))).child(i.name);
            })))))
          .children(ms.map((m) => {
            const p = r.machines?.[m.name ?? ""];
            return h_flex().gap(8).items_center().text_size(12.5)
              .child(div().w(70).flex_none().text_color(t.dim).truncate().child(machineName(m.name)))
              .child(p
                ? v_flex().flex_1().min_w(0).gap(1).font_family("JetBrains Mono").text_size(11.5)
                  .child(div().truncate().child(p.clone))
                  .child(div().truncate().text_color(t.dim).child(`worktrees: ${p.worktrees}`))
                : div().flex_1().text_color(t.dim).child("Not set up on this machine"))
              .child(button(`rp-m-${r.repo}-${m.name ?? "here"}`, p ? "Edit" : "Set up", (_e, cx) => this.open("folder", cx, r.repo, m.name ?? null), p ? null : "primary", { h: 24, disabled: m.layout === "unavailable" }))
              .when(Boolean(p), (el) => el.child(button(`rp-config-${r.repo}-${m.name ?? "here"}`, "Install project process", (_e, cx) => cx.spawn(async () => {
                try {
                  const result = await installProjectConfig(m.name, p.clone, r.repo);
                  if (!Array.isArray(result.installed)) throw new Error("Update Agent Instructions on this machine to install the train validator.");
                  notify({ title: result.created || result.installed.length ? "Project process installed" : "Project process already installed", body: p.clone });
                } catch (e) { toastError("Couldn't install project process", e); }
              }), null, { h: 24, disabled: m.layout === "unavailable" })))
              .when(Boolean(p), (el) => el.child(button(`rp-mf-${r.repo}-${m.name ?? "here"}`, "Forget", () => forgetRepoMachine(r.repo, m.name ?? null).catch((e) => toastError("Couldn't change it", e)), null, { h: 24 })));
          }));
      }))
      .when(list.length === 0, (el) => el.child(muted("No repositories yet. Add one: Director clones it (or uses your clone), then you pick its GitHub project.")));
  },

  wizard(cx) {
    const w = this.w;
    if (w.step === "repo") return this.stepRepo();
    if (w.step === "folder") return this.stepFolder();
    return this.stepProject();
  },

  stepRepo() {
    const t = theme();
    const q = this.repoFilter.value().trim().toLowerCase();
    const have = new Set(repoEntries().map((r) => r.repo.toLowerCase()));
    const list = (this.repos ?? []).filter((r) => !r.archived && (!q || `${r.repo} ${r.description}`.toLowerCase().includes(q))).slice(0, 80);
    const typed = REPO_RE.test(this.repoFilter.value().trim()) && !list.some((r) => r.repo.toLowerCase() === q) ? this.repoFilter.value().trim() : null;
    return v_flex().gap(10)
      .child(muted("Pick the GitHub repository. Next you'll choose where it's cloned and where its worktrees go, then its project."))
      .child(h_flex().gap(8).child(field(this.repoFilter)).child(button("rp-reload", "Refresh", (_e, cx) => this.loadRepos(cx), null, { icon: "refresh", h: 30 })))
      .when(Boolean(typed), (el) => el.child(button("rp-typed", `Use ${typed}`, (_e, cx) => cx.spawn(async (cx) => {
        try { const r = await findGithubRepo(typed); this.pickRepo(r.repo, cx); } catch (e) { toastError("Can't use that repository", e); }
      }), "primary", { h: 28 })))
      .child(this.repos === null ? muted("Loading the repositories gh can see…")
        : this.reposError ? div().text_size(12.5).text_color("#F2705F").child(this.reposError)
        : v_flex().id("rp-list").max_h(380).min_h(0).overflow_y_scroll().gap(2).rounded(8).border(1).border_color(t.border).p(4)
          .children(list.map((r) => h_flex().id(`rl-${r.repo}`).gap(10).items_center().px(8).py(6).rounded(6).cursor_pointer()
            .bg(t.popover).hover((s) => s.bg(t.hover))
            .on_click((_e, cx) => this.pickRepo(r.repo, cx))
            .child(v_flex().flex_1().min_w(0).gap(2)
              .child(h_flex().gap(6).items_center().child(div().font_family("JetBrains Mono").text_size(12.5).truncate().child(r.repo))
                .when(r.private, (el) => el.child(chip("private", { h: 18 })))
                .when(have.has(r.repo.toLowerCase()), (el) => el.child(chip("in Director", { h: 18 }))))
              .child(div().text_size(11.5).text_color(t.dim).truncate().child([r.description, r.pushedAt ? `pushed ${ago(r.pushedAt)}` : null].filter(Boolean).join(" · "))))))
          .when(list.length === 0, (el) => el.child(div().p(8).text_size(12).text_color(t.dim).child(q ? "No match. Type owner/name and press Enter." : "gh can't see any repositories."))));
  },

  stepFolder() {
    const t = theme(), w = this.w, ms = machines();
    const c = w.check;
    const status = !c ? null
      : c.state === "checking" ? [t.dim, "Checking…"]
      : c.state === "missing" ? [t.foreground, "Nothing here yet: Director will clone the repository into this folder."]
      : c.state === "empty" ? [t.foreground, "Empty folder: Director will clone the repository into it."]
      : c.state === "clone" && c.matches ? ["#3FBFA0", "Already cloned here. Director will use this clone."]
      : c.state === "clone" ? ["#F2705F", `A different repository is cloned here (${c.remote || "no origin"}). Pick another folder.`]
      : c.state === "file" ? ["#F2705F", "That's a file, not a folder."]
      : c.state === "other" ? ["#F2705F", "This folder has other files in it and isn't a clone. Pick an empty or new folder."]
      : ["#F2705F", c.error ?? "Couldn't check this folder on that machine."];
    const willClone = c && (c.state === "missing" || c.state === "empty");
    return v_flex().gap(14)
      .child(h_flex().gap(8).items_center().child(icon("branch", 15, t.muted)).child(div().font_family("JetBrains Mono").text_size(13).child(w.repo)))
      .child(v_flex().gap(6).child(label("Machine"))
        .child(h_flex().gap(6).flex_wrap().children(ms.map((m) => {
          const on = (m.name ?? null) === (w.machine ?? null), off = m.layout === "unavailable";
          return h_flex().id(`rf-m-${m.name ?? "here"}`).h(28).px(10).items_center().rounded(7).text_size(12.5).cursor_pointer()
            .bg(on ? t.selected : t.raised).border(1).border_color(on ? t.accent : t.border).text_color(on ? t.foreground : t.muted)
            .when(off, (el) => el.opacity(0.45))
            .on_click((_e, cx) => { if (off) return; w.machine = m.name ?? null; this.prefillFolder(cx); cx.notify(); })
            .child(machineName(m.name));
        }))))
      .child(v_flex().gap(6).child(label("Clone"))
        .child(h_flex().gap(8).child(field(this.cloneIn))
          .when(!w.machine, (el) => el.child(button("rf-browse", "Browse…", (_e, cx) => cx.spawn(async (cx) => {
            const p = await pickFolder({ prompt: "Use this folder" }).catch(() => null);
            if (p && this.w === w) { this.cloneIn.set_value(tildify(p)); if (!w.wtEdited) this.wtIn.set_value(`${tildify(p).replace(/\/$/, "")}/.worktrees`); this.check(cx); }
          }), null, { h: 30 })))
          .child(button("rf-check", "Check", (_e, cx) => this.check(cx), null, { h: 30 })))
        .child(div().text_size(11.5).text_color(t.dim).child(`Pick an existing clone, or a new folder to clone into. New repos default to your projects folder on this machine (${projectsFolder(w.machine)}), set in Director settings.`))
        .when(Boolean(status), (el) => el.child(div().text_size(12).text_color(status[0]).child(status[1]))))
      .child(v_flex().gap(6).child(label("Worktrees"))
        .child(field(this.wtIn))
        .child(div().text_size(11.5).text_color(t.dim).child("New sessions branch into <this folder>/<branch>. Inside the clone, Director adds it to .git/info/exclude so git ignores it (nothing is committed).")))
      .when(Boolean(w.error), (el) => el.child(div().text_size(12.5).text_color("#F2705F").child(w.error)))
      .child(h_flex().gap(8).items_center()
        .child(button("rf-next", w.busy ?? (willClone ? "Clone and continue" : w.existing ? "Save" : "Continue"), (_e, cx) => cx.spawn(async (cx) => this.finishFolder(cx)), "primary", { disabled: !this.canUseFolder() || Boolean(w.busy) }))
        .when(!w.existing, (el) => el.child(button("rf-backrepo", "Back", (_e, cx) => { w.step = "repo"; if (this.repos === null) this.loadRepos(cx); cx.notify(); }, null)))
        .child(div().text_size(11.5).text_color(t.dim).child(`Runs on ${machineName(w.machine)}${willClone ? " with its gh (or git) login" : ""}.`)));
  },

  stepProject() {
    const t = theme(), w = this.w;
    const sel = w.project;
    const isSel = (p) => sel && sel.owner === p.owner && Number(sel.number) === Number(p.number);
    return v_flex().gap(12)
      .child(h_flex().gap(8).items_center().child(icon("branch", 15, t.muted)).child(div().font_family("JetBrains Mono").text_size(13).child(w.repo)))
      .child(muted("The GitHub project for this repository's board, questions, graphs, dependencies and roadmap."))
      .child(w.projects === null ? muted("Loading the projects linked to this repository…")
        : w.projectsError ? div().text_size(12.5).text_color("#F2705F").child(w.projectsError)
        : v_flex().gap(2).rounded(8).border(1).border_color(t.border).p(4)
          .children(w.projects.map((p) => h_flex().id(`rpj-${p.owner}-${p.number}`).gap(10).items_center().px(8).py(7).rounded(6).cursor_pointer()
            .bg(isSel(p) ? t.selected : t.popover).hover((s) => s.bg(isSel(p) ? t.selected : t.hover))
            .on_click((_e, cx) => { w.project = { owner: p.owner, number: p.number }; cx.notify(); })
            .child(div().w(14).flex_none().child(isSel(p) ? icon("check", 14, t.accent) : div()))
            .child(v_flex().flex_1().min_w(0).gap(2)
              .child(h_flex().gap(6).items_center().child(div().text_size(13).truncate().child(p.title)).when(p.closed, (el) => el.child(chip("closed", { h: 18 }))))
              .child(div().text_size(11.5).text_color(t.dim).child(`${p.owner} #${p.number}${p.updatedAt ? ` · updated ${ago(p.updatedAt)}` : ""}`)))))
          .child(h_flex().id("rpj-none").gap(10).items_center().px(8).py(7).rounded(6).cursor_pointer()
            .bg(sel === null ? t.selected : t.popover).hover((s) => s.bg(t.hover))
            .on_click((_e, cx) => { w.project = null; cx.notify(); })
            .child(div().w(14).flex_none().child(sel === null ? icon("check", 14, t.accent) : div()))
            .child(div().text_size(13).text_color(t.muted).child("No project (you can choose one later)")))
          .when(w.projects.length === 0, (el) => el.child(div().p(8).text_size(12).text_color(t.dim).child("No project is linked to this repository. Link one in GitHub, or find it by owner and number below."))))
      .child(h_flex().gap(8).items_center()
        .child(div().text_size(12).text_color(t.dim).child("Not listed? By owner and number:"))
        .child(field(this.ownerIn, 160)).child(field(this.numIn, 80))
        .child(button("rpj-find", "Find", (_e, cx) => this.findProject(cx), null, { h: 30 })))
      .when(Boolean(w.error), (el) => el.child(div().text_size(12.5).text_color("#F2705F").child(w.error)))
      .child(h_flex().gap(8)
        .child(button("rpj-save", w.busy ?? "Save", (_e, cx) => cx.spawn(async (cx) => this.finishProject(cx)), "primary", { disabled: Boolean(w.busy) })));
  },
};
