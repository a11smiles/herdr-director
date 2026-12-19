// Compliance: how well Director can show who (or what) wrote the code that merged and how it was assessed.
// From each merged PR's hidden pr-metadata block (GitHub snapshot) and each commit's agent note (git notes in the
// clones). The model is lib/compliance.js; lib/compliance-state.js reads the data. Drawn like the ROI view.
import { div, PathBuilder } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme } from "herdr";
import { button, chip, panel, muted, shortDate, ago } from "../lib/ui.js";
import { openRepos, setPick } from "../lib/nav.js";
import { LANES, laneNeeded, passedLabel, passedWidth } from "../lib/compliance.js";
import { PERIODS, periodDays, complianceModel, complianceRepo, complianceStatus, wantCompliance, refreshCompliance } from "../lib/compliance-state.js";
import { PALETTE, OTHER, compact, rate, plural, help, cards, frame, stackedBars, stackBar, bars, tableRow, seg, tile } from "./roi.js";

const GOOD = "#3FBFA0", WARN = "#E8A33D", BAD = "#F2705F";
let DIM = 0;
const dimLine = (text) => h_flex().gap(6).items_center().text_size(11.5).text_color(theme().dim).child(help(`cmp-d-${DIM++}`, text)).child("Details");
const hours = (s) => (s >= 3600 ? `${(s / 3600).toFixed(1)} h` : `${Math.round(s / 60)} min`);
const levelColor = (l) => ({ low: GOOD, medium: WARN, high: BAD }[String(l).toLowerCase()] ?? OTHER);
const pct = (n, d) => (d > 0 ? `${Math.round((n / d) * 100)}%` : "—");

// ---------- the headline numbers ----------

function kpis(M) {
  const w = M.prs.withMeta, a = M.assessments, c = M.commits;
  return h_flex().gap(14).flex_wrap().items_stretch()
    .child(tile("cmp-cov", "PR metadata", rate(M.prs.coverage), M.prs.merged ? `${w} of ${plural(M.prs.merged, "merged PR")} carry it` : "No merged PRs in this period",
      M.prs.merged - w > 0 ? `${plural(M.prs.merged - w, "PR")} merged without it` : null,
      "Every task PR should carry a hidden pr-metadata block (JSON in an HTML comment in its description): who wrote it, how many lines are theirs, and how it was assessed. Train PRs are not counted."))
    .child(tile("cmp-share", "Agent-authored lines", rate(M.retained.agentShare), M.retained.totalLines ? `of ${compact(M.retained.totalLines)} retained lines` : "No PR with metadata yet",
      M.retained.humanLines + M.retained.unattributedLines > 0 ? `${compact(M.retained.humanLines)} human · ${compact(M.retained.unattributedLines)} unattributed lines` : null,
      "The share of the lines that survived into the merged code that git blame ties to a commit with an agent note. A human edit made inside an agent's session counts as the agent's."))
    .child(tile("cmp-sec", "Security review", w ? `${a.security.performed} of ${w}` : "—", "PRs with a security review recorded", w && a.security.performed === 0 ? "None performed" : null,
      "From assessments.risk.securityReview in the PR metadata: performed, or not-performed."))
    .child(tile("cmp-risk", "Risk rated", w ? `${a.risk.rated} of ${w}` : "—", "PRs with a risk level other than unknown", w && a.risk.rated === 0 ? "None rated" : null,
      "From assessments.risk.level. Unknown means the architect had no approved risk rubric to apply."))
    .child(tile("cmp-conf", "Confidence rated", w ? `${a.confidence.rated} of ${w}` : "—", "PRs with a confidence level other than unknown", w && a.confidence.rated === 0 ? "None rated" : null,
      "From assessments.confidence.level. Unknown means there was no approved confidence rubric to apply."))
    .child(tile("cmp-notes", "Commit notes", rate(c.coverage), c.total ? `${c.withNote} of ${compact(c.total)} commits have an agent note` : "No commits read yet",
      c.total && c.coverage < 1 ? `${compact(c.total - c.withNote)} commits without a note` : null,
      "Each agent commit should carry a git note (refs/notes/agent) naming the agent, model, effort and session. Read from your clones; notes are not pushed to GitHub, so a clone that never fetched them shows none."));
}

// ---------- coverage over time and line attribution ----------

function coverageChart(M) {
  const cols = M.weekly.map((wk) => ({ label: `wk ${shortDate(wk.start)}`, segs: [{ name: "With metadata", v: wk.withMeta, color: GOOD }, { name: "Without", v: wk.merged - wk.withMeta, color: WARN }] }));
  return frame("cmp-wk", "Metadata coverage by week", `Merged task PRs, with and without a pr-metadata block`, [["With metadata", GOOD, "box"], ["Without", WARN, "box"]],
    cols.some((c) => c.segs[0].v + c.segs[1].v > 0) ? stackedBars("cmp-wk-b", cols, (v) => String(Math.round(v))) : muted("No merged task PRs in this period."), null,
    "Each bar is a week of merged task PRs. Orange is PRs merged with no metadata block: the gap to close.");
}

function retainedChart(M) {
  const r = M.retained;
  const parts = [{ key: "agent", label: "Agent", v: r.agentLines, color: PALETTE[0] }, { key: "human", label: "Human", v: r.humanLines, color: PALETTE[1] }, { key: "un", label: "Unattributed", v: r.unattributedLines, color: OTHER }];
  const bands = Object.entries(r.bands).sort();
  return frame("cmp-ret", "Agent-authored share of retained lines", "Task PRs merged in this period, by git blame against per-commit agent notes (pr-metadata)", null,
    r.withMeta ? v_flex().gap(10).child(stackBar("cmp-ret-bar", parts, (v) => `${compact(v)} lines`))
      .child(div().text_size(12).text_color(theme().dim).child(`Agent share ${rate(r.agentShare)} of ${compact(r.totalLines)} retained lines.`))
      : muted(M.prs.merged ? `None of the ${M.prs.merged} merged PRs carry a pr-metadata block yet.` : "No merged task PRs in this period."),
    bands.length ? `Contribution bands: ${bands.map(([b, n]) => `${b} ${n}`).join(" · ")}. A human edit inside an agent's session counts as the agent's.` : null);
}

// ---------- assessments: one pie each ----------

const SLICE = 28;   // polygon points per full turn
/** A pie as native wedge paths (percent coordinates inside a square). */
function pie(id, slices, size = 128) {
  const t = theme(), total = slices.reduce((a, x) => a + x.v, 0);
  const wedge = (from, to) => {
    const n = Math.max(2, Math.ceil((to - from) * SLICE)), pts = [["50%", "50%"]];
    for (let i = 0; i <= n; i++) { const a = (from + ((to - from) * i) / n) * 2 * Math.PI - Math.PI / 2; pts.push([`${(50 + 50 * Math.cos(a)).toFixed(2)}%`, `${(50 + 50 * Math.sin(a)).toFixed(2)}%`]); }
    return PathBuilder.fill().add_polygon(pts, true).build();
  };
  let at = 0;
  const layers = total > 0 ? slices.filter((x) => x.v > 0).map((x) => { const f = x.v / total, l = window.paint_path(wedge(at, at + f), x.color).absolute().top(0).left(0).size_full(); at += f; return l; }) : [];
  return div().id(id).relative().size(size).flex_none().rounded_full().overflow_hidden().bg(t.input).children(layers);
}

const BANDS = ["0%", "1-24%", "25-49%", "50-74%", "75-99%", "100%", "unknown"];
const BAND_TIP = { "0%": "none", "unknown": "history can't support an estimate" };
const CONF = { C0: "Not verified, or a required check failed", C1: "Builds; static checks pass; no tests exercise the change", C2: "Existing suite passes; no test targets the changed behavior",
  C3: "New or updated tests for the changed behavior pass, plus static checks", C4: "C3, plus the full suite incl. integration/e2e, plus acceptance criteria verified by a human or a recorded manual check" };
const RISK = { R0: "Localized UI, copy, styling, docs or test-only; no auth, data-handling or contract changes; trivially revertible", R1: "Business logic in non-sensitive areas, additive API changes, non-security dependency additions, limited config",
  R2: "Authn/authz, personal data, schema or data migrations, IaC, CI/CD, major dependency upgrades, breaking API changes, concurrency", R3: "Cryptography, secrets, security controls, regulated data (PHI/PCI), irreversible migrations, release signing or supply chain" };
const RAMP = (n, from, to) => (i) => { const f = n <= 1 ? 0 : i / (n - 1), c = (x) => Math.round(parseInt(from.slice(x, x + 2), 16) * (1 - f) + parseInt(to.slice(x, x + 2), 16) * f).toString(16).padStart(2, "0"); return `#${c(1)}${c(3)}${c(5)}`; };

/** Known keys first in their fixed order, anything else after, with colors by position. */
function ordered(counts, order, colorOf, tips) {
  const keys = [...order.filter((k) => counts[k]), ...Object.keys(counts).filter((k) => !order.includes(k)).sort()];
  return keys.map((k) => ({ name: k, v: counts[k], color: order.includes(k) ? colorOf(order.indexOf(k)) : OTHER, tip: tips?.[k] ?? null }));
}

function piePanelCard(id, title, slices, total, emptyNote) {
  const t = theme(), sum = slices.reduce((a, x) => a + x.v, 0);
  return v_flex().id(id).flex_basis(0).flex_grow(1).min_w(230).gap(12).p(14).rounded(10).bg(t.canvas).border(1).border_color(t.border).items_center()
    .child(div().text_size(11).font_semibold().text_color(t.muted).child(title.toUpperCase()))
    .child(sum > 0 ? pie(`${id}-pie`, slices) : div().size(128).flex_none().rounded_full().bg(t.input).flex().items_center().justify_center().text_size(11).text_color(t.dim).child(emptyNote ?? "none"))
    .child(v_flex().gap(4).w_full().children(slices.map((x, i) => h_flex().id(`${id}-k${i}`).gap(6).items_center().text_size(12).when(Boolean(x.tip), (el) => el.tooltip(`${x.name}: ${x.tip}`))
      .child(div().size(9).flex_none().rounded(2).bg(x.color)).child(div().flex_1().min_w(0).truncate().text_color(t.muted).child(x.name))
      .child(div().flex_none().font_family("JetBrains Mono").text_size(11.5).child(`${x.v} · ${pct(x.v, total || sum)}`)))));
}

function assessmentsPanel(M) {
  const a = M.assessments, w = M.prs.withMeta;
  if (!w) return frame("cmp-as", "Assessments", "Contribution, security review, confidence, risk and domains", null, muted("No merged PR carries metadata yet."));
  const bands = ordered(a.bands, BANDS, RAMP(BANDS.length - 1, "#9ec5f2", "#1f5fb8"), BAND_TIP).map((x) => x.name === "unknown" ? { ...x, color: OTHER } : x);
  const conf = ordered(a.confidence.levels, ["C0", "C1", "C2", "C3", "C4"], RAMP(5, "#F2705F", "#3FBFA0"), CONF);
  const risk = ordered(a.risk.levels, ["R0", "R1", "R2", "R3"], RAMP(4, "#3FBFA0", "#F2705F"), RISK);
  const sec = [{ name: "Performed", v: a.security.performed, color: GOOD }, { name: "Not performed", v: a.security.notPerformed, color: WARN }].filter((x) => x.v > 0);
  const dom = a.domains.slice(0, 7).map((d, i) => ({ name: d.name, v: d.count, color: PALETTE[i % PALETTE.length], tip: null }));
  const rest = a.domains.slice(7).reduce((n, d) => n + d.count, 0);
  if (rest) dom.push({ name: "other", v: rest, color: OTHER, tip: null });
  const lim = a.limitations[0], dTotal = a.domains.reduce((n, d) => n + d.count, 0);
  return frame("cmp-as", "Assessments", `${plural(w, "merged PR")} with metadata`, null,
    h_flex().gap(12).flex_wrap().items_stretch()
      .child(piePanelCard("cmp-as-band", "Agent contribution", bands, w))
      .child(piePanelCard("cmp-as-conf", "Confidence", conf, w))
      .child(piePanelCard("cmp-as-risk", "Risk", risk, w))
      .child(piePanelCard("cmp-as-sec", "Security review", sec, w))
      .child(piePanelCard("cmp-as-dom", "Domains", dom, dTotal, "no domains")),
    lim ? `Most common limitation (${lim.count} of ${w}): ${lim.text}` : null,
    "Hover a legend row for its rubric. Contribution is the agent-authored share of retained changed lines. Domains are the ones named in each PR's metadata (assessments.risk.domains). Unknown means no approved rubric was applied.");
}

// ---------- confidence evidence: risk against confidence, and the checks behind it ----------

const RISKS = ["R0", "R1", "R2", "R3"], CONFS = ["C0", "C1", "C2", "C3", "C4"];

/** A nested panel inside a card (the pie cards' look), so neighboring charts don't run together. */
const sub = (id) => v_flex().id(id).gap(12).p(14).rounded(10).bg(theme().canvas).border(1).border_color(theme().border);

/** A small grid of counts: rows × columns, each cell tinted by tint(row index, column index) → color or null. */
function grid(title, rows, cols, count, tint, tip, foot) {
  const t = theme();
  const cell = (r, c, ri, ci) => {
    const n = count(r, c), color = n ? tint(ri, ci) : null;
    return div().id(`cmp-g-${title.slice(0, 4)}-${r}-${c}`).flex_basis(0).flex_grow(1).h(38).flex().items_center().justify_center().rounded(6).font_family("JetBrains Mono").text_size(13)
      .bg(color ? `${color}38` : t.surface).border(1).border_color(color ?? t.border).text_color(n ? t.foreground : t.dim)
      .tooltip(tip(r, c, n)).child(n ? String(n) : "·");
  };
  return sub(`cmp-gp-${title.slice(0, 4)}`).gap(6)
    .child(div().text_size(11).font_semibold().text_color(t.muted).child(title))
    .child(h_flex().gap(4).child(div().w(62).flex_none()).children(cols.map((c) => div().flex_basis(0).flex_grow(1).text_center().text_size(11).text_color(t.dim).child(c))))
    .children(rows.map((r, ri) => h_flex().gap(4).items_center().child(div().w(62).flex_none().text_size(11).text_color(t.dim).child(r)).children(cols.map((c, ci) => cell(r, c, ri, ci)))))
    .when(Boolean(foot), (el) => el.child(div().text_size(11.5).text_color(t.dim).line_height(1.45).child(foot)));
}

function matrixView(M) {
  const cells = M.assessments.matrix, w = M.prs.withMeta;
  const rated = RISKS.reduce((n, r) => n + CONFS.reduce((m, c) => m + (cells[`${r}|${c}`] ?? 0), 0), 0);
  const gridTint = (ri, ci) => (ri - ci >= 2 ? BAD : ri - ci === 1 ? WARN : GOOD);
  const L = M.assessments.laneRisk, LB = M.assessments.laneBelow;
  const lanes = [...LANES, "none"].filter((l) => l !== "none" || RISKS.some((r) => L[`none|${r}`]));
  return [grid("RISK × CONFIDENCE · MERGED PRs", RISKS, CONFS, (r, c) => cells[`${r}|${c}`] ?? 0, gridTint, (r, c, n) => `${r} risk at ${c} confidence: ${plural(n, "PR")}`,
      `Red: risk well above confidence (the gap to close). ${rated < w ? `${plural(w - rated, "PR")} not rated.` : ""}`),
    grid("LANE × RISK · MERGED PRs", lanes.map((l) => (l === "none" ? "No Lane" : l)), RISKS, (l, r) => L[`${l === "No Lane" ? "none" : l}|${r}`] ?? 0,
      (li, ci) => (lanes[li] === "none" ? WARN : LANES.indexOf(lanes[li]) < laneNeeded(RISKS[ci]) ? BAD : GOOD),
      (l, r, n) => `${l} lane, ${r} risk: ${plural(n, "PR")}`,
      `Red means the lane is lower than the risk calls for. Needed: any lane for R0, Standard or High for R1, High for R2 and R3. Orange means the PR has no Lane: line. ${LB.below + LB.none ? `${plural(LB.below, "PR")} ${LB.below === 1 ? "is" : "are"} in a lane that is too low, and ${LB.none} ${LB.none === 1 ? "has" : "have"} no lane.` : "No PR is in a lane that is too low."}`)];
}

function checkRow(c, i, w, valW) {
  const t = theme(), n = c.passed + c.notRun + c.failed;
  const part = (v, color) => div().h_full().flex_basis(0).flex_grow(v).bg(color);
  return h_flex().id(`cmp-ck-${i}`).gap(12).items_center().text_size(12.5)
    .tooltip(`${c.name}: passed on ${c.passed}, not run on ${c.notRun}, failed on ${c.failed} of ${plural(w, "PR")} (${w - n} don't mention it)`)
    .child(div().w(250).flex_none().min_w(0).truncate().text_color(t.muted).child(c.name))
    .child(h_flex().flex_1().min_w(60).h(12).rounded(3).overflow_hidden().bg(t.input)
      .children([c.passed && part(c.passed, GOOD), c.notRun && part(c.notRun, WARN), c.failed && part(c.failed, BAD), w - n > 0 && part(w - n, t.input)].filter(Boolean)))
    .child(div().w(valW).flex_none().whitespace_nowrap().text_right().font_family("JetBrains Mono").text_size(11.5).text_color(c.passed === w ? GOOD : c.passed === 0 ? WARN : t.foreground).child(passedLabel(c, w)));
}

function evidencePanel(M) {
  const t = theme(), a = M.assessments, w = M.prs.withMeta, CAP = 20;
  if (!w) return null;
  const who = a.assessors.map((x) => `${x.name} (${plural(x.count, "PR")})`).join(" · ");
  return frame("cmp-ev", "What confidence rests on", "Each check a PR's confidence rating mentions: green is passed, orange not run, red failed, grey the PRs that don't mention the check", [["Passed", GOOD, "box"], ["Not run", WARN, "box"], ["Failed", BAD, "box"], ["Not mentioned", theme().input, "box"]],
    h_flex().gap(12).flex_wrap().items_stretch()
      .child(v_flex().gap(12).flex_basis(0).flex_grow(1).min_w(300).children(matrixView(M)))
      .child(sub("cmp-checks").flex_basis(0).flex_grow(2).min_w(380).gap(8)
        .child(div().text_size(11).font_semibold().text_color(t.muted).child(`CHECKS (TOP ${CAP}) · LEAST OFTEN PASSED FIRST`))
        .child(a.checks.length ? v_flex().gap(7).children(a.checks.slice(0, CAP).map((c, i, shown) => checkRow(c, i, w, passedWidth(shown, w)))) : muted("No PR names a check in its confidence basis or limitations."))),
    who ? `Assessed by ${who}.` : null,
    "From assessments.confidence in each PR's metadata: basis lists what passed, limitations what was not run or failed, and acceptance criteria QA couldn't validate. Each check counts once per PR.");
}

function attentionPanel(M) {
  const t = theme(), list = M.attention, CAP = 15;
  const row = (p, i) => h_flex().id(`cmp-att-${i}`).gap(10).items_center().py(6).cursor_pointer().border_b(1).border_color(t.border).text_size(12.5)
    .hover((s) => s.bg(t.hover)).on_click((_e, cx) => cx.open_url(p.url))
    .child(div().w(54).flex_none().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(`#${p.number}`))
    .child(div().flex_1().min_w(0).truncate().child(p.title))
    .child(h_flex().gap(6).flex_none().flex_wrap().justify_end().children(p.reasons.map((r) => chip(r, { color: r === "No metadata" ? BAD : WARN, h: 20 }))))
    .child(div().w(54).flex_none().text_right().text_size(11.5).text_color(t.dim).child(shortDate(p.mergedAt)));
  return panel("cmp-att", `Needs attention · ${plural(list.length, "PR")}`,
    list.length ? v_flex().children(list.slice(0, CAP).map(row)) : div().text_size(12.5).text_color(GOOD).child("Every merged task PR is fully documented: metadata, risk and confidence rated, security review done, and no human or unattributed lines."),
    h_flex().gap(8).flex_wrap()
      .when(list.length > CAP, (el) => el.child(muted(`and ${list.length - CAP} more.`)))
      .when(M.prs.before > 0, (el) => el.child(muted(`${plural(M.prs.before, "PR")} merged before ${shortDate(M.prs.adoptedAt)}, when metadata began${M.repo ? ` in ${M.repo}` : ""}, aren't counted.`))),
    dimLine("Merged task PRs in this period that are missing something: no metadata at all, risk or confidence still unknown, no security review, or lines that git blame ties to a human or to no agent note. PRs with the most gaps come first. Click one to open it."));
}

// ---------- who wrote the code ----------

function authorsPanels(M) {
  const A = M.authors;
  const W = [0, 50, 70, 80, 80, 80];
  const head = (first) => tableRow([first, "PRs", "Commits", "Added", "Removed", "Active"], W, { head: true });
  const line = (name, r, id) => tableRow([name, r.prs, compact(r.commits), compact(r.added), compact(r.removed), hours(r.activeSeconds)], W).id(id);
  return cards(
    panel("cmp-by-agent", "Who wrote the code · by harness and model",
      A.byAgent.length ? v_flex().child(head("Harness · model")).children(A.byAgent.map((r, i) => line(r.key, r, `cmp-ag-${i}`))) : muted("No PR metadata in this period."),
      dimLine("From agents[] in each PR's metadata: the agents that worked on the PR, with the commits and lines (added, removed) credited to them and the time they were active. A PR can list several agents.")),
    panel("cmp-by-role", "Who wrote the code · by role",
      A.byRole.length ? v_flex().child(head("Role")).children(A.byRole.map((r, i) => line(r.role, r, `cmp-ro-${i}`))) : muted("No PR metadata in this period.")));
}

// ---------- commit notes ----------

function notesPanel(M) {
  const t = theme(), c = M.commits;
  const W = [0, 90, 70, 80, 80];
  const unread = c.repos.filter((r) => !r.available);
  const byAgent = c.byAgent.length ? v_flex().child(tableRow(["Harness · model", "Effort", "Commits", "Added", "Removed"], W, { head: true }))
    .children(c.byAgent.map((r, i) => tableRow([r.key, r.effort ?? "—", compact(r.commits), compact(r.added), compact(r.removed)], W).id(`cmp-cn-${i}`)))
    : muted(c.total ? "No commit in this period has an agent note." : "No commits read yet.");
  const missing = c.missing.length ? v_flex().gap(2)
    .child(div().text_size(11).font_semibold().text_color(t.muted).child(`LATEST COMMITS WITHOUT A NOTE · LAST 30 DAYS · ${compact(c.missingTotal)}`))
    .children(c.missing.map((m, i) => h_flex().id(`cmp-cm-${i}`).gap(10).items_center().py(5).cursor_pointer().border_b(1).border_color(t.border).text_size(12.5)
      .hover((s) => s.bg(t.hover)).on_click((_e, cx) => cx.open_url(`https://github.com/${m.repo}/commit/${m.sha}`))
      .child(div().w(60).flex_none().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(m.sha.slice(0, 7)))
      .child(div().flex_1().min_w(0).truncate().child(m.subject))
      .child(div().w(130).flex_none().truncate().text_size(11.5).text_color(t.dim).child(m.author))
      .child(div().w(54).flex_none().text_right().text_size(11.5).text_color(t.dim).child(m.at ? shortDate(m.at) : "")))) : null;
  return panel("cmp-notes-p", "Commit notes",
    v_flex().gap(4)
      .child(div().text_size(13).font_semibold().child(c.total ? `${rate(c.coverage)} of ${compact(c.total)} commits have an agent note` : "No commits read"))
      .child(div().text_size(12).text_color(t.muted).child(unread.length ? `No clone could be read for ${unread.map((r) => r.repo).join(", ")}. Add its folder in Repositories, on a machine that is connected.` : `${c.repos.map((r) => `${r.repo}: ${compact(r.total)} commits${r.asOf ? `, newest ${ago(r.asOf)}` : ""}`).join(" · ")} (as of each clone's last fetch).`)),
    byAgent, missing,
    dimLine("Read with git log --notes=agent from the clone of each repository on each connected machine, merged by commit. Merge commits are left out. The note names the agent, model, effort and session that made the commit. Notes are not pushed to GitHub, so only commits your machines hold a note for are counted; fetch refs/notes/agent in a clone to see more."));
}

// ---------- the page ----------

function statusLine(M) {
  const t = theme(), st = complianceStatus();
  const errs = (M?.commits.repos ?? []).filter((r) => r.error);
  return h_flex().gap(10).items_center().flex_wrap().text_size(12).text_color(st.error ? BAD : t.dim)
    .child(div().child(st.busy ? "Reading commit notes…" : st.at ? `Commit notes read ${ago(st.at)}` : "Waiting to read commit notes"))
    .when(Boolean(st.error), (el) => el.child(div().text_color(BAD).child(`· couldn't build: ${st.error}`)))
    .when(errs.length > 0, (el) => el.child(div().text_color(BAD).child(`· ${errs.map((r) => `${r.repo}: ${r.error}`).join("; ")}`)));
}

export const complianceView = {
  init() {},
  render() {
    const t = theme();
    DIM = 0;
    wantCompliance();
    const P = periodDays(), M = complianceModel();
    const repo = complianceRepo();
    const header = v_flex().flex_none().px(28).pt(20).pb(14).gap(10).border_b(1).border_color(t.border)
      .child(h_flex().gap(10).items_center().flex_wrap()
        .child(div().text_size(18).font_semibold().child("Compliance"))
        .when(Boolean(repo), (el) => el.child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(repo)))
        .child(div().text_size(12).text_color(t.dim).child(`Last ${P} days (${shortDate(Date.now() - P * 86400000)} – today)`))
        .child(div().flex_1())
        .child(h_flex().gap(6).children(PERIODS.map((d) => seg(`cmp-p-${d}`, `${d} days`, P === d, () => setPick("compliance.period", d)))))
        .child(button("cmp-refresh", "Refresh", () => refreshCompliance(), null, { icon: "refresh", h: 28 })))
      .child(statusLine(M));
    let body;
    if (!repo) body = [panel("cmp-norepo", null, muted("Compliance tracks the repositories that have a GitHub project (the ones that run the process), one at a time. None has one yet: add a repository, or give one its project."), h_flex().child(button("cmp-addrepo", "Add a repository", () => openRepos(), "primary", { icon: "plus" })))];
    else if (!M) body = [muted("Reading pull requests and commit notes…")];
    else body = [
      kpis(M),
      cards(coverageChart(M), retainedChart(M)),
      assessmentsPanel(M).min_w(0),
      evidencePanel(M),
      attentionPanel(M),
      authorsPanels(M),
      notesPanel(M),
    ];
    return v_flex().size_full()
      .child(header)
      .child(v_flex().id("cmp-body").flex_1().min_h(0).overflow_y_scrollbar().px(28).py(20).gap(14).children(body.filter(Boolean)));
  },
};
