// The Compliance page over varied models: confidence/risk ratings, lanes, checks, many domains, unread clones, errors, long lists.
import { test } from "node:test";
import assert from "node:assert/strict";
import { store, draw, textOf, idsOf, clickAll, now, DAY } from "./views-harness.mjs";
const { complianceView } = await import("../../mods/director/views/compliance.js");
const { C } = await import("../../mods/director/lib/compliance-state.js");
const { buildCompliance } = await import("../../mods/director/lib/compliance.js");

const agent = (role, model) => ({ role, harness: "Claude Code", model, commits: 2, activeSeconds: 120, lines: { added: 10, removed: 1 } });
const meta = (o = {}) => ({ agents: [agent("developer", "m1")], attribution: { contributionBand: o.band ?? "100%", retained: { agentLines: 90, humanLines: o.human ?? 0, unattributedLines: o.un ?? 0, totalLines: 90 + (o.human ?? 0) + (o.un ?? 0) } },
  assessments: { confidence: { level: o.conf ?? "C3", assessor: "QA", basis: o.basis ?? ["Unit tests passed"], limitations: o.lim ?? [] }, risk: { level: o.risk ?? "R1", domains: o.domains ?? ["api"], securityReview: o.sec ?? "performed" } } });
const pr = (i, over = {}) => ({ repo: "o/app", number: i, title: `Change ${i}`, url: `https://example.test/${i}`, isTrain: false, mergedAt: now - (i + 1) * DAY, lane: "Standard", meta: meta(), ...over });
const model = (prs, commits = [], period = 30) => buildCompliance({ now, periodDays: period, prs, commits, repo: "o/app" });
function show(M, extra = () => {}) {
  store.S.config = { repos: [{ repo: "o/app" }], projects: [{ repo: "o/app", project: { owner: "o", number: 1 } }] };
  C.model = M; C.key = "o/app:30"; extra();
  return draw(complianceView, {}, { "compliance.period": 30 });
}
const period30 = 30;

test("ratings, lanes, checks, domains and a long attention list are drawn", () => {
  const prs = [
    pr(1, { mergedAt: now - 28 * DAY, meta: meta({ conf: "C0", risk: "R3", lim: ["Lint failed", "Browser tests not run", "criterion 2 can't be checked"], basis: ["Build passed"], domains: ["a", "b", "c", "d", "e", "f", "g", "h", "i"], band: "0%" }), lane: "Trivial" }),
    pr(2, { mergedAt: now - 27 * DAY, meta: meta({ conf: "C4", risk: "R0", sec: "not-performed", band: "unknown", human: 5, un: 3 }), lane: null }),
    pr(3, { mergedAt: now - 26 * DAY, meta: meta({ conf: "weird", risk: "R2" }), lane: "High" }),
    pr(4, { mergedAt: now - 25 * DAY, meta: meta({ conf: "unknown", risk: "unknown", basis: ["Build passed"] }) }),
    ...Array.from({ length: 20 }, (_x, i) => pr(10 + i, { meta: null })),
  ];
  const { tree } = show(model(prs));
  const text = textOf(tree);
  assert.match(text, /NEEDS ATTENTION · 20 PRS/);
  assert.match(text, /and 5 more\./);
  assert.match(text, /No Lane/);
  assert.match(text, /Most common limitation/);
  assert.match(text, /other/);
  assert.match(text, /Assessed by QA/);
  assert.match(text, /Lint|Browser tests|Acceptance criteria validated by QA/);
  assert.match(text, /lane that is too low/);
  const ids = idsOf(tree);
  assert.ok(ids.includes("cmp-as-band-pie") && ids.includes("cmp-att-0"));
  const errors = [];
  clickAll(tree, errors);
  assert.deepEqual(errors, []);
});

test("every merged PR documented, nothing read yet, unread clones and commit lists", () => {
  const good = Array.from({ length: 3 }, (_x, i) => pr(i, { meta: meta({ band: "75-99%" }) }));
  const commits = [
    { repo: "o/app", available: false, error: "x: git failed", asOf: null, list: [] },
    { repo: "o/app", available: true, error: null, asOf: now - DAY, list: Array.from({ length: 4 }, (_x, i) => ({ sha: `abcdef${i}00000`, at: i === 3 ? null : now - i * DAY, author: "A", subject: `S${i}`, note: i === 0 ? { harness: "claude-code", model: "m", effort: null, role: "developer", added: 1, removed: 0 } : null })) },
  ];
  let { tree } = show(model(good, commits), () => { C.error = "boom"; C.commitsBusy = true; });
  let text = textOf(tree);
  assert.match(text, /Every merged task PR is fully documented/);
  assert.match(text, /No clone could be read for o\/app/);
  assert.match(text, /Reading commit notes…/);
  assert.match(text, /couldn't build: boom/);
  assert.match(text, /o\/app: x: git failed/);
  assert.match(text, /LATEST COMMITS WITHOUT A NOTE/);
  C.error = null; C.commitsBusy = false; C.commitsAt = now;
  ({ tree } = show(model(good, [{ repo: "o/app", available: true, error: null, asOf: null, list: [{ sha: "a".repeat(40), at: now - DAY, author: "A", subject: "S", note: null }] }]), () => { C.commitsAt = 0; }));
  text = textOf(tree);
  assert.match(text, /No commit in this period has an agent note/);
  assert.match(text, /Waiting to read commit notes/);
  clickAll(tree);
  ({ tree } = show(model([], [{ repo: "o/app", available: true, error: null, asOf: null, list: [] }])));
  assert.match(textOf(tree), /No commits read yet|No commits read/);
});

test("a model that is still being built, no repositories, and the other periods", () => {
  store.S.config = { repos: [{ repo: "o/app" }], projects: [{ repo: "o/app", project: { owner: "o", number: 1 } }] };
  C.model = null;
  assert.match(textOf(draw(complianceView).tree), /Reading pull requests/);
  store.S.config = { repos: [] };
  assert.match(textOf(draw(complianceView).tree), /Add a repository/);
  store.S.config = { repos: [{ repo: "o/app" }], projects: [{ repo: "o/app", project: { owner: "o", number: 1 } }] };
  C.model = model([pr(1)], [], 90); C.key = "o/app:90";
  const { tree } = draw(complianceView, {}, { "compliance.period": 90 });
  assert.match(textOf(tree), /Last 90 days/);
  clickAll(tree);
});

test("Compliance is one project's: it names the repository, its own adoption day, and tracks nothing without a project", () => {
  const PROJECTS = [{ repo: "o/app", project: { owner: "o", number: 1 } }, { repo: "o/two", project: { owner: "o", number: 2 } }];
  const prs = [pr(1, { mergedAt: now - 20 * DAY, meta: null }), pr(2, { mergedAt: now - 10 * DAY }), pr(3, { repo: "o/two", mergedAt: now - 25 * DAY }), pr(4, { repo: "o/untracked", mergedAt: now - 5 * DAY, meta: null })];
  const of = (repo) => buildCompliance({ now, periodDays: 30, prs, commits: [], repo });
  store.S.config = { repos: [{ repo: "o/app" }, { repo: "o/two" }, { repo: "o/untracked" }], projects: PROJECTS };
  C.model = of("o/app"); C.key = "o/app:30";
  let text = textOf(draw(complianceView, {}, { "compliance.period": 30, "compliance.project": "o/1" }).tree);
  assert.match(text, /o\/app/);
  assert.match(text, /1 PR merged before .*, when metadata began in o\/app, aren't counted/);
  assert.match(text, /1 of 1 merged PR carry it/);
  // picking the other project never shows the first one's model as its own
  text = textOf(draw(complianceView, {}, { "compliance.period": 30, "compliance.project": "o/2" }).tree);
  assert.match(text, /Reading pull requests/);
  C.model = of("o/two"); C.key = "o/two:30";
  text = textOf(draw(complianceView, {}, { "compliance.period": 30, "compliance.project": "o/2" }).tree);
  assert.match(text, /o\/two/); assert.doesNotMatch(text, /when metadata began/);
  store.S.config = { repos: [{ repo: "o/untracked" }], projects: [] };
  assert.match(textOf(draw(complianceView).tree), /Compliance tracks the repositories that have a GitHub project/);
});
