// node tests/unit/compliance.test.mjs
// The compliance model: PR metadata coverage, retained-line attribution, assessments, who wrote the code, and commit notes.
import assert from "node:assert/strict";
import { parseNote, parseCommitLog, buildCompliance, passedLabel, passedWidth } from "../../mods/director/lib/compliance.js";

let pass = 0, fail = 0;
const test = (name, f) => { try { f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } };
const DAY = 86400000;
const NOW = Date.parse("2026-11-25T12:00:00Z");
const ago = (d) => NOW - d * DAY;

const agent = (role, harness, model, o = {}) => ({ id: `${role}-${model}`, role, harness, model, sessions: ["s"], commits: o.commits ?? 2, wallSeconds: 100, activeSeconds: o.active ?? 3600, tokens: null, lines: { added: o.added ?? 100, removed: o.removed ?? 10 } });
const meta = (o = {}) => ({ schemaVersion: 1, agents: o.agents ?? [agent("developer", "Claude Code", "claude-sonnet-5-5")],
  attribution: { contributionBand: o.band ?? "100%", retained: { agentLines: o.agentLines ?? 100, humanLines: o.humanLines ?? 0, unattributedLines: o.unLines ?? 0, totalLines: (o.agentLines ?? 100) + (o.humanLines ?? 0) + (o.unLines ?? 0) } },
  assessments: { confidence: { level: o.confidence ?? "unknown", limitations: o.climits ?? ["no approved confidence rubric yet, so the level is unknown"] }, risk: { level: o.risk ?? "unknown", domains: o.domains ?? ["tooling"], securityReview: o.security ?? "not-performed" } } });
let n = 0;
const pr = (o = {}) => ({ repo: "o/r", number: ++n, title: `PR ${n}`, url: `https://github.com/o/r/pull/${n}`, isTrain: false, mergedAt: ago(o.ago ?? 3), meta: o.meta === undefined ? null : o.meta });
const build = (prs, extra = {}) => buildCompliance({ now: NOW, periodDays: 30, prs, commits: [], ...extra });

test("a commit note is read; anything else is null", () => {
  const note = parseNote('{"schemaVersion":1,"agent":{"role":"developer","harness":"Claude Code","harnessVersion":"2.1","model":"claude-sonnet-5-5","effort":"high"},"session":{"id":"abc","started":"2026-11-25T17:06:40Z","activeSecondsAtCommit":47},"lines":{"added":6,"removed":2},"recordedAt":"2026-11-25T17:10:21Z"}');
  assert.deepEqual([note.harness, note.model, note.effort, note.role, note.added, note.removed, note.session], ["claude-code", "claude-sonnet-5-5", "high", "developer", 6, 2, "abc"]);
  assert.equal(parseNote(""), null); assert.equal(parseNote("not json"), null); assert.equal(parseNote("[1]"), null);
});

test("git log output with notes becomes commits; a note can span lines", () => {
  const rec = (sha, at, who, subj, note) => [sha, at, who, subj, note].join("\x1f");
  const out = [rec("a1", "2026-11-25T10:00:00Z", "Ann", "Fix x", '{"agent":{"harness":"codex","model":"gpt-6"},\n"lines":{"added":1,"removed":0}}\n'), rec("b2", "2026-11-24T10:00:00Z", "Bob", "Docs", "")].join("\x1e\n") + "\x1e\n";
  const c = parseCommitLog(out);
  assert.equal(c.length, 2); assert.equal(c[0].sha, "a1"); assert.equal(c[0].note.harness, "codex"); assert.equal(c[1].note, null); assert.equal(c[0].at, Date.parse("2026-11-25T10:00:00Z")); assert.equal(c[1].subject, "Docs");
});

test("coverage counts task PRs merged in the period that carry metadata; trains and old PRs don't count", () => {
  const m = build([pr({ meta: meta() }), pr({ meta: meta() }), pr(), pr(), pr({ ago: 60, meta: meta() }), { ...pr({ meta: null }), isTrain: true }, { ...pr(), mergedAt: null }]);
  assert.equal(m.prs.merged, 4); assert.equal(m.prs.withMeta, 2); assert.equal(m.prs.coverage, 0.5); assert.equal(m.prs.train, 1);
  assert.equal(m.prs.missing.length, 2);
});

test("agent-authored share adds retained lines over PRs with metadata and counts the bands", () => {
  const m = build([pr({ meta: meta({ agentLines: 900, humanLines: 100 }) }), pr({ meta: meta({ agentLines: 100, unLines: 100, band: "50-99%" }) }), pr()]);
  assert.deepEqual([m.retained.agentLines, m.retained.humanLines, m.retained.unattributedLines, m.retained.totalLines], [1000, 100, 100, 1200]);
  assert.ok(Math.abs(m.retained.agentShare - 1000 / 1200) < 1e-9);
  assert.deepEqual(m.retained.bands, { "100%": 1, "50-99%": 1 }); assert.equal(m.retained.withMeta, 2);
});

test("no metadata at all gives no share, not zero", () => {
  const m = build([pr(), pr()]);
  assert.equal(m.retained.agentShare, null); assert.equal(m.prs.coverage, 0);
});

test("PRs merged before the first one with metadata are set apart, not flagged", () => {
  const m = build([pr({ ago: 20 }), pr({ ago: 15 }), pr({ ago: 5, meta: meta() }), pr({ ago: 2 })]);
  assert.equal(m.prs.before, 2); assert.equal(m.prs.merged, 2); assert.equal(m.prs.withMeta, 1);
  assert.equal(m.attention.length, 2, "the new PR without metadata, and the one with gaps");
  assert.equal(build([pr({ ago: 20 }), pr({ ago: 5, meta: meta() })], { since: ago(25) }).prs.before, 0, "an explicit since wins");
});

test("commits without a note are listed for the last 30 days only, whatever the period", () => {
  const c = (d, note) => ({ sha: `s${d}`, at: ago(d), author: "A", subject: "x", note: note ? { harness: "h", model: "m", added: 1, removed: 0 } : null });
  const m = buildCompliance({ now: NOW, periodDays: 90, prs: [], commits: [{ repo: "o/r", available: true, list: [c(2), c(29), c(31), c(80), c(5, true)] }] });
  assert.deepEqual(m.commits.missing.map((x) => x.sha), ["s2", "s29"]);
  assert.equal(m.commits.missingTotal, 2);
  assert.equal(m.commits.total, 5, "coverage still counts the whole period");
});

test("confidence evidence: risk x confidence, checks that passed or fell short, and who assessed", () => {
  const m1 = meta({ risk: "R2", confidence: "C0" }); m1.assessments.confidence.basis = ["CodeQL passed", "delivery-check passed"]; m1.assessments.confidence.limitations = ["pnpm test not run", "delivery-check failed", "Criterion 1: x", "Criterion 3: y"]; m1.assessments.confidence.assessor = "rev"; m1.assessments.risk.assessor = "rev";
  const m2 = meta({ risk: "R2", confidence: "C0" }); m2.assessments.confidence.basis = ["CodeQL passed"]; m2.assessments.confidence.limitations = ["pnpm test not run"];
  const m = buildCompliance({ now: NOW, periodDays: 30, prs: [pr({ meta: m1 }), pr({ meta: m2 })], commits: [] });
  assert.equal(m.assessments.matrix["R2|C0"], 2);
  const by = Object.fromEntries(m.assessments.checks.map((c) => [c.name, c]));
  assert.deepEqual([by["pnpm test"].notRun, by["pnpm test"].passed], [2, 0]);
  assert.deepEqual([by["CodeQL"].passed, by["CodeQL"].notRun], [2, 0]);
  assert.deepEqual([by["delivery-check"].passed, by["delivery-check"].failed], [0, 1], "a limitation outranks the same check once per PR");
  assert.equal(by["Acceptance criteria validated by QA"].notRun, 1, "counted once per PR, not per criterion");
  assert.equal(m.assessments.checks[0].name, "pnpm test", "least often passed first");
  assert.deepEqual(m.assessments.assessors, [{ name: "rev", count: 1 }]);
});

test("lane against risk: below the lane a risk requires, and PRs with no lane", () => {
  const withLane = (lane, risk) => ({ ...pr({ meta: meta({ risk, confidence: "C0" }) }), lane });
  const m = build([withLane("Standard", "R2"), withLane("Standard", "R1"), withLane("High", "R1"), withLane("Trivial", "R1"), withLane(null, "R0")]);
  assert.equal(m.assessments.laneRisk["Standard|R2"], 1);
  assert.deepEqual(m.assessments.laneBelow, { below: 2, none: 1 }, "Standard at R2 and Trivial at R1 are below; High at R1 is fine");
});

test("assessments count security review, risk, confidence and risk domains", () => {
  const m = build([
    pr({ meta: meta({ security: "performed", risk: "low", confidence: "high", domains: ["tooling", "auth"] }) }),
    pr({ meta: meta({ security: "not-performed", risk: "unknown", confidence: "unknown", domains: ["tooling"] }) }),
    pr({ meta: meta({ security: "not-performed", risk: "high", confidence: "medium" }) }),
  ]);
  assert.deepEqual([m.assessments.security.performed, m.assessments.security.notPerformed], [1, 2]);
  assert.deepEqual(m.assessments.risk.levels, { low: 1, unknown: 1, high: 1 }); assert.equal(m.assessments.risk.rated, 2);
  assert.deepEqual(m.assessments.confidence.levels, { high: 1, unknown: 1, medium: 1 }); assert.equal(m.assessments.confidence.rated, 2);
  assert.deepEqual(m.assessments.domains, [{ name: "tooling", count: 3 }, { name: "auth", count: 1 }]);
  assert.equal(m.assessments.limitations[0].count, 3);
});

test("PRs needing attention list their reasons, most reasons first", () => {
  const worst = pr({ meta: meta({ humanLines: 50, unLines: 10 }) }), none = pr(), ok = pr({ meta: meta({ security: "performed", risk: "low", confidence: "high" }) });
  const m = build([ok, none, worst]);
  assert.equal(m.attention.length, 2, "the fully documented PR isn't listed");
  assert.equal(m.attention[0].number, worst.number);
  assert.deepEqual(m.attention[0].reasons, ["Risk not rated", "Confidence not rated", "No security review", "Human-written lines", "Unattributed lines"]);
  assert.deepEqual(m.attention[1].reasons, ["No metadata"]);
});

test("who wrote the code: by harness · model and by role, across PRs (a harness is one name)", () => {
  const m = build([
    pr({ meta: meta({ agents: [agent("developer", "Claude Code", "sonnet", { commits: 4, added: 100, removed: 10, active: 3600 }), agent("architect", "Claude Code", "opus", { commits: 1, added: 0, removed: 5, active: 600 })] }) }),
    pr({ meta: meta({ agents: [agent("developer", "claude-code", "sonnet", { commits: 6, added: 50, removed: 0, active: 1800 })] }) }),
  ]);
  const son = m.authors.byAgent.find((r) => r.key === "claude-code · sonnet");
  assert.deepEqual([son.prs, son.commits, son.added, son.removed, son.activeSeconds], [2, 10, 150, 10, 5400]);
  assert.equal(m.authors.byAgent.length, 2);
  const dev = m.authors.byRole.find((r) => r.role === "developer");
  assert.deepEqual([dev.prs, dev.added], [2, 150]);
});

test("weekly coverage splits each week's merged task PRs into with and without metadata", () => {
  const m = build([pr({ ago: 2, meta: meta() }), pr({ ago: 3 }), pr({ ago: 20, meta: meta() })]);
  assert.equal(m.weekly.reduce((a, w) => a + w.merged, 0), 3); assert.equal(m.weekly.reduce((a, w) => a + w.withMeta, 0), 2);
  assert.ok(m.weekly.length >= 4 && m.weekly.length <= 6);
  assert.ok(m.weekly.every((w, i, a) => i === 0 || w.start > a[i - 1].start));
});

test("commit notes: coverage per repo, who made the noted commits, and the latest commits without one", () => {
  const note = (h, model, effort, added) => ({ harness: h, model, effort, role: "developer", added, removed: 0, session: "s" });
  const list = [
    { sha: "c1", at: ago(1), author: "Ann", subject: "one", note: note("claude-code", "sonnet", "high", 10) },
    { sha: "c2", at: ago(2), author: "Ann", subject: "two", note: note("claude-code", "sonnet", "high", 5) },
    { sha: "c3", at: ago(3), author: "Bob", subject: "three", note: null },
    { sha: "c4", at: ago(40), author: "Bob", subject: "too old", note: null },
  ];
  const m = build([], { commits: [{ repo: "o/r", available: true, error: null, asOf: ago(0), list }, { repo: "o/other", available: false, error: null, list: [] }] });
  assert.equal(m.commits.total, 3); assert.equal(m.commits.withNote, 2); assert.ok(Math.abs(m.commits.coverage - 2 / 3) < 1e-9);
  assert.deepEqual(m.commits.repos.map((r) => [r.repo, r.available, r.total, r.withNote]), [["o/r", true, 3, 2], ["o/other", false, 0, 0]]);
  assert.deepEqual(m.commits.byAgent.map((r) => [r.key, r.effort, r.commits, r.added]), [["claude-code · sonnet", "high", 2, 15]]);
  assert.deepEqual(m.commits.missing.map((c) => c.sha), ["c3"]);
});

test("no commit data gives no coverage figure", () => {
  const m = build([], { commits: [] });
  assert.equal(m.commits.total, 0); assert.equal(m.commits.coverage, null);
});

test("a check's count column is sized to the longest count shown, so it never wraps", () => {
  const rows = [{ passed: 0 }, { passed: 54 }, { passed: 125 }];
  assert.equal(passedLabel(rows[2], 126), "125 of 126 passed");
  assert.ok(passedWidth(rows, 126) >= 17 * 7.2, `fits 17 characters: ${passedWidth(rows, 126)}`);
  assert.ok(passedWidth(rows, 126) > 116, "wider than the old 116 px that wrapped");
  assert.equal(passedLabel({ passed: 9999 }, 9999), "9,999 of 9,999 passed");
  assert.ok(passedWidth([{ passed: 9999 }], 9999) >= 21 * 7.2, "fits '9,999 of 9,999 passed'");
  assert.ok(passedWidth([{ passed: 9 }], 9) < passedWidth(rows, 126), "small numbers, narrower column");
});

// ---------- one project at a time: buildCompliance({ repo }) ----------
{
  const P = (repo, number, daysAgo, m) => ({ repo, number, title: `PR ${number}`, url: `https://github.com/${repo}/pull/${number}`, isTrain: false, mergedAt: ago(daysAgo), meta: m });
  // multipli adopted metadata 20 days ago, glory 5 days ago; herdr-director never did.
  const prs = [P("org/multipli", 1, 25, null), P("org/multipli", 2, 20, meta()), P("org/multipli", 3, 10, null), P("org/multipli", 4, 3, meta()),
    P("me/glory", 1, 15, null), P("me/glory", 2, 8, null), P("me/glory", 3, 5, meta({ humanLines: 40 })), P("me/glory", 4, 2, null),
    P("me/herdr-director", 9, 6, null), { ...P("me/glory", 50, 4, null), isTrain: true }];
  const C = (repo, shas, noted) => ({ repo, available: true, error: null, asOf: ago(1), list: shas.map((sha, i) => ({ sha, at: ago(i + 1), author: "A", subject: `c ${sha}`,
    note: i < noted ? { harness: "claude-code", model: "m", effort: null, role: "developer", session: "s", added: 5, removed: 1 } : null })) });
  const commits = [C("org/multipli", ["m1", "m2", "m3", "m4"], 3), C("me/glory", ["g1", "g2"], 1), C("me/herdr-director", ["h1", "h2", "h3"], 0)];

  test("a project's compliance counts only its own PRs and commits", () => {
    const m = buildCompliance({ now: NOW, periodDays: 30, prs, commits, repo: "org/multipli" });
    assert.equal(m.repo, "org/multipli");
    assert.equal(m.prs.merged, 3); assert.equal(m.prs.withMeta, 2); assert.equal(m.prs.train, 0);
    assert.deepEqual(m.prs.missing.map((p) => `${p.repo}#${p.number}`), ["org/multipli#3"]);
    assert.ok(m.attention.every((p) => p.repo === "org/multipli"));
    assert.deepEqual(m.commits.repos.map((r) => r.repo), ["org/multipli"]);
    assert.equal(m.commits.total, 4); assert.equal(m.commits.withNote, 3);
    assert.deepEqual(m.commits.missing.map((c) => c.sha), ["m4"]);
    assert.equal(m.retained.humanLines, 0, "the other project's human lines are not this one's");
  });

  test("the day metadata began is each repository's own first PR that carries it", () => {
    const a = buildCompliance({ now: NOW, periodDays: 30, prs, commits, repo: "org/multipli" });
    const b = buildCompliance({ now: NOW, periodDays: 30, prs, commits, repo: "me/glory" });
    assert.equal(a.prs.adoptedAt, ago(20)); assert.equal(a.prs.before, 1);
    assert.equal(b.prs.adoptedAt, ago(5)); assert.equal(b.prs.before, 2, "glory's PRs before its own first metadata, not before multipli's");
    assert.equal(b.prs.merged, 2); assert.equal(b.prs.withMeta, 1); assert.equal(b.prs.train, 1);
    assert.equal(b.retained.humanLines, 40);
    assert.equal(b.commits.total, 2);
    // Every repository together would hold glory to multipli's earlier date: the mistake a project's own model avoids.
    assert.equal(buildCompliance({ now: NOW, periodDays: 30, prs, commits }).prs.adoptedAt, ago(20));
  });

  test("a repository with no metadata yet has no adoption date, and one nobody merged into is empty", () => {
    const h = buildCompliance({ now: NOW, periodDays: 30, prs, commits, repo: "me/herdr-director" });
    assert.equal(h.prs.adoptedAt, null); assert.equal(h.prs.before, 0); assert.equal(h.prs.merged, 1); assert.equal(h.prs.coverage, 0);
    const none = buildCompliance({ now: NOW, periodDays: 30, prs, commits, repo: "x/none" });
    assert.equal(none.prs.merged, 0); assert.equal(none.commits.total, 0); assert.deepEqual(none.commits.repos, []);
  });
}

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
