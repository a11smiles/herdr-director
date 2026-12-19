// Questions: the conversation on a Question's issue (a follow-up shows as what is asked now), and the one
// definition of "awaiting you" that the left panel, the rail badge and the dashboard share.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { questions } = await import("../../mods/director/views/questions.js");
const { nav } = await import("../../mods/director/views/nav.js");
const { rail } = await import("../../mods/director/views/chrome.js");
const Q = await import("../../mods/director/lib/questions.js");
const { S, cfg, threadOf, syncThreads } = await import("../../mods/director/lib/store.js");
const { setPick, go } = await import("../../mods/director/lib/nav.js");
const { walk } = await import("../render/el.mjs");
const { TextView } = await import("gpui-base");

const C = { types: { question: "Question" }, statuses: { question: { asked: "Asked", answered: "Answered", resolved: "Resolved" } } };
const REPO = "example/glory";
const MARK = "<!-- process-question-review:abc -->\n";
const item = (number, status, extra = {}) => ({ repo: REPO, number, itemId: `i${number}`, type: "Question", status, state: "OPEN", title: `Q${number}`, createdAt: 1, updatedAt: 5, ...extra });
const comment = (id, who, at, body) => ({ id, author: who, at, body });
const OWNER = (id, at) => comment(id, "owner", at, "Option A");
const FOLLOW = (id, at, body = "Which account identity should be kept?") => comment(id, "owner", at, MARK + body);

test("the count of Questions awaiting you: Asked in any case on an open issue, nothing else", () => {
  const items = [
    item(1, "Asked"), item(2, "asked "), item(3, "ASKED"),
    item(4, "Answered"), item(5, "Resolved"), item(6, null),
    item(7, "Asked", { state: "CLOSED" }), item(8, "Asked", { type: "Task" }),
    item(9, "Asked", { repo: "example/other" }),
  ];
  assert.deepEqual(Q.awaitingQuestions(items, C).map((x) => x.number), [1, 2, 3, 9]);
  assert.equal(Q.awaitingCount(items, C), 4);
  assert.equal(Q.awaitingCount(items, C, REPO), 3);
  assert.equal(Q.awaitingCount(items, C, "example/other"), 1);
  assert.equal(Q.awaitingCount([], C), 0);
  // The page's list is every open Question that is not Resolved.
  assert.deepEqual(items.filter((x) => Q.isListed(x, C)).map((x) => x.number), [1, 2, 3, 4, 6, 9]);
});

test("a follow-up is the process's last comment on a Question that is back at Asked", () => {
  const asked = item(1, "Asked"), answered = item(1, "Answered");
  const thread = [OWNER("a", 10), FOLLOW("b", 20)];
  assert.equal(Q.pendingFollowUp(asked, thread, C)?.id, "b");
  assert.equal(Q.pendingFollowUp(answered, thread, C), null, "an Answered Question is not waiting on the owner");
  assert.equal(Q.pendingFollowUp(asked, [...thread, OWNER("c", 30)], C), null, "the owner answered after the follow-up");
  assert.equal(Q.pendingFollowUp(asked, [OWNER("a", 10)], C), null);
  assert.equal(Q.pendingFollowUp(asked, [], C), null);
  assert.equal(Q.shownBody(FOLLOW("b", 20, "Text")), "Text", "the hidden marker is not shown");
});

test("comments are kept small: id, author, time and a capped body, the last twelve", () => {
  const nodes = Array.from({ length: 20 }, (_, i) => ({ id: `c${i}`, createdAt: new Date(1e12 + i * 1000).toISOString(), author: i % 2 ? null : { login: "u" }, body: "x".repeat(9000), extra: "dropped" }));
  const kept = Q.compactComments(nodes);
  assert.equal(kept.length, 12);
  assert.equal(kept[0].id, "c8");
  assert.equal(kept[1].author, "ghost");
  assert.equal(kept[0].body.length, 4000);
  assert.deepEqual(Object.keys(kept[0]), ["id", "author", "at", "body"]);
});

// ---- the page and the panels, drawn with the real views over a project in the real store ----
const shown = [];
const deep = (st) => { const out = []; walk({ __st: st }, (x) => { for (const k of x.kids) if (typeof k === "string") out.push(k); }); return out; };
function draw(view, cx = { spawn() {}, notify() {} }) { const tree = view.render(cx); return tree; }
const texts = (tree) => { const out = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") out.push(k); }); return out; };
const ids = (tree) => { const out = []; walk(tree, (st) => { if (st.id) out.push(st.id); }); return out; };

function setup(t, items, threads) {
  S.config = { ...cfg(), projects: [{ repo: REPO, project: { owner: "o", number: 1 } }] };
  S.projects = { "o/1": { repoName: REPO, items, status: { id: "s", options: [] } } };
  S.threads = Object.fromEntries(Object.entries(threads).map(([n, comments]) => [`${REPO}#${n}`, { updatedAt: 5, comments }]));
  S.specs = {};
  for (const n of Object.keys(threads)) S.specs[`${REPO}#${n}`] = { body: `Original question ${n}`, at: Date.now() };
  shown.length = 0;
  t.mock.method(TextView, "markdown", (id, text) => { shown.push([id, text]); return { __st: { kids: [], calls: [], kind: "md", id } }; });
  setPick("q.filter", "open"); setPick("q.project", "all");
}

test("a follow-up after the owner's answer is shown as what is asked now, in order, and tagged in the list", (t) => {
  setup(t, [item(695, "Asked"), item(701, "Asked")], {
    695: [OWNER("a", 10), FOLLOW("b", 20, "Follow-up: which identity?")],
    701: [OWNER("c", 10)],
  });
  setPick("q.sel", `${REPO}#695`);
  const view = Object.create(questions); view.init();
  const tree = draw(view);
  const all = texts(tree);
  assert.ok(all.includes("Asked now"), "the latest follow-up is labelled as the current question");
  assert.deepEqual(shown.filter(([id]) => id.startsWith("qm-")).map(([, text]) => text), ["Option A", "Follow-up: which identity?"], "the conversation in order, marker removed");
  assert.ok(shown.some(([id, text]) => id.startsWith("qb-") && text === "Original question 695"), "the original question stays");
  const rows = ids(tree);
  // exactly one list row carries the tag: the one with the follow-up
  const tagged = []; for (const n of [695, 701]) { let has = false; walk(tree, (st) => { if (st.id === `qh-${REPO}#${n}`) for (const k of st.kids) walk(k, (s2) => { if (s2.kids.includes("follow-up")) has = true; }); }); if (has) tagged.push(n); }
  assert.deepEqual(tagged, [695]);
  assert.ok(rows.includes(`qc-${REPO}#695-b`));
});

test("a Question answered after its follow-up is not tagged and shows no current follow-up", (t) => {
  setup(t, [item(695, "Asked")], { 695: [OWNER("a", 10), FOLLOW("b", 20), OWNER("c", 30)] });
  setPick("q.sel", `${REPO}#695`);
  const view = Object.create(questions); view.init();
  const tree = draw(view);
  assert.ok(!texts(tree).includes("Asked now"));
  let tagged = false; walk(tree, (st) => { if (st.kids.includes("follow-up")) tagged = true; });
  assert.equal(tagged, false);
  assert.equal(shown.filter(([id]) => id.startsWith("qm-")).length, 3, "the whole exchange is still shown");
});

test("the page lists Asked under Awaiting you and Answered under its own filter", (t) => {
  setup(t, [item(1, "Asked"), item(2, "Answered"), item(3, "Resolved")], {});
  const view = Object.create(questions); view.init();
  const listed = (filt) => { setPick("q.filter", filt); return ids(draw(view)).filter((i) => i.startsWith("qh-")).sort(); };
  assert.deepEqual(listed("open"), [`qh-${REPO}#1`]);
  assert.deepEqual(listed("Answered"), [`qh-${REPO}#2`]);
});

test("the left panel, the rail badge and the dashboard count the same Questions", async (t) => {
  setup(t, [item(695, "Answered"), item(701, "Answered"), item(708, "Asked"), item(9, "Asked", { state: "CLOSED" }), item(10, "Resolved")], {});
  go("questions");
  const panel = texts(nav.render());
  assert.ok(panel.includes("1 awaiting you"), panel.join("|"));
  const counts = {}; walk(nav.render(), (st) => { if (/^q[sp]-/.test(st.id ?? "")) counts[st.id] = deep(st); });
  const num = (id) => counts[id].filter((x) => /^\d+$/.test(x));
  assert.deepEqual(num("qs-open"), ["1"], "Awaiting you counts Asked only");
  assert.deepEqual(num("qs-Answered"), ["2"]);
  assert.deepEqual(num("qp-all"), ["1"]);
  assert.deepEqual(num(`qp-${REPO}`), ["1"], "the project row counts what is awaiting, not Answered");
  const badge = []; walk(rail.render(), (st) => { for (const k of st.kids) if (typeof k === "string") badge.push(k); });
  assert.ok(badge.includes("1"), `rail badge shows the awaiting count, got ${badge}`);
  // One function: no view compares the Asked status itself.
  for (const f of ["nav", "chrome", "dashboard"]) {
    const src = readFileSync(new URL(`../../mods/director/views/${f}.js`, import.meta.url), "utf8");
    assert.match(src, /awaiting(Count|Questions)/, `${f}.js uses the shared count`);
    assert.doesNotMatch(src, /question\.asked\)\)\.length|sameStatus\([^)]*\b(q|qs)\.asked\)/, `${f}.js does not count Asked itself`);
  }
});

test("reading conversations asks only for Asked and Answered Questions whose issue changed, ten to a request", async () => {
  S.config = { ...cfg(), projects: [] };
  const items = [item(1, "Asked", { updatedAt: 7 }), item(2, "Answered", { updatedAt: 7 }), item(3, "Resolved"), item(4, "Asked", { state: "CLOSED" }),
    ...Array.from({ length: 12 }, (_, i) => item(100 + i, "Asked", { updatedAt: 7 }))];
  const proj = { repoName: REPO, items };
  S.threads = {};
  const queries = [];
  globalThis.__exec = async (_c, args) => {
    const q = args.find((a) => a.startsWith("query=")); queries.push(q);
    const data = {}; [...q.matchAll(/(t\d+): repository/g)].forEach((m) => { data[m[1]] = { issue: { updatedAt: new Date(7).toISOString(), comments: { nodes: [{ id: "c", createdAt: new Date(10).toISOString(), author: { login: "u" }, body: "hi" }] } } }; });
    return { code: 0, stdout: JSON.stringify({ data }) };
  };
  try {
    await syncThreads(proj);
    assert.equal(queries.length, 2, "14 changed Questions in two requests");
    assert.equal(threadOf(REPO, 1).comments[0].body, "hi");
    assert.equal(threadOf(REPO, 3), null);
    assert.equal(threadOf(REPO, 4), null);
    await syncThreads(proj);
    assert.equal(queries.length, 2, "nothing changed, nothing asked");
    proj.items[0].updatedAt = 8;
    await syncThreads(proj);
    assert.equal(queries.length, 3, "one changed Question, one request");
    proj.items[1].status = "Resolved";
    await syncThreads(proj);
    assert.equal(threadOf(REPO, 2), null, "a Resolved Question's conversation is dropped");
  } finally { delete globalThis.__exec; }
});

test("a comment carrying the process's marker is labelled Process, the owner's keeps their login", (t) => {
  setup(t, [item(695, "Asked")], { 695: [OWNER("a", 10), FOLLOW("b", 20)] });
  setPick("q.sel", `${REPO}#695`);
  const view = Object.create(questions); view.init();
  const all = texts(draw(view));
  assert.ok(all.includes("owner"), "the owner's answer keeps the login");
  assert.ok(all.filter((x) => x === "Process").length >= 1, "the follow-up reads Process");
  assert.equal(Q.authorLabel(FOLLOW("b", 20)), "Process");
  assert.equal(Q.authorLabel(OWNER("a", 10)), "owner");
});
