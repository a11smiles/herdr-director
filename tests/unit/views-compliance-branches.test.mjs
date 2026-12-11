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
const model = (prs, commits = [], period = 30) => buildCompliance({ now, periodDays: period, prs, commits });
function show(M, extra = () => {}) {
  store.S.config = { repos: [{ repo: "o/app" }] };
  C.model = M; C.key = period30; extra();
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
    { repo: "o/two", available: true, error: null, asOf: now - DAY, list: Array.from({ length: 4 }, (_x, i) => ({ sha: `abcdef${i}00000`, at: i === 3 ? null : now - i * DAY, author: "A", subject: `S${i}`, note: i === 0 ? { harness: "claude-code", model: "m", effort: null, role: "developer", added: 1, removed: 0 } : null })) },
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
  ({ tree } = show(model(good, [{ repo: "o/two", available: true, error: null, asOf: null, list: [{ sha: "a".repeat(40), at: now - DAY, author: "A", subject: "S", note: null }] }]), () => { C.commitsAt = 0; }));
  text = textOf(tree);
  assert.match(text, /No commit in this period has an agent note/);
  assert.match(text, /Waiting to read commit notes/);
  clickAll(tree);
  ({ tree } = show(model([], [{ repo: "o/two", available: true, error: null, asOf: null, list: [] }])));
  assert.match(textOf(tree), /No commits read yet|No commits read/);
});

test("a model that is still being built, no repositories, and the other periods", () => {
  store.S.config = { repos: [{ repo: "o/app" }] };
  C.model = null;
  assert.match(textOf(draw(complianceView).tree), /Reading pull requests/);
  store.S.config = { repos: [] };
  assert.match(textOf(draw(complianceView).tree), /Add a repository/);
  store.S.config = { repos: [{ repo: "o/app" }] };
  C.model = model([pr(1)], [], 90); C.key = 90;
  const { tree } = draw(complianceView, {}, { "compliance.period": 90 });
  assert.match(textOf(tree), /Last 90 days/);
  clickAll(tree);
});
