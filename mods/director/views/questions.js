// Questions: issues of the Question type that aren't Resolved, grouped by iteration.
// Answering posts a comment on the issue and moves it to Answered.
import { div } from "gpui-kit";
import { h_flex, v_flex, TextareaState, Textarea, TextView } from "gpui-base";
import { theme } from "herdr";
import { pill, chip, button, page, panel, muted, ago, empty } from "../lib/ui.js";
import { cfg, allItems, statusColor, answerQuestion, setStatus, loadSpec, specOf, threadOf, syncThreads, toastError, configured } from "../lib/store.js";
import { isListed, isAwaiting, pendingFollowUp, shownBody, authorLabel } from "../lib/questions.js";
import { pick, setPick, openRepos } from "../lib/nav.js";
import { iterationsOf, fmtRange } from "./dashboard.js";
import { sameStatus } from "../lib/status.js";

export const questions = {
  init() {
    this.answers = new Map();
    this.editor = TextareaState.new({ placeholder: "Write an answer (posted as a comment)", rows: 4 });
    this.editorKey = pick("q.sel", null);
    this.sending = false;
  },
  render(cx) {
    const t = theme(), c = cfg(), q = c.statuses.question;
    if (!configured()) return v_flex().flex_1().items_center().justify_center().gap(12).p(24)
      .child(div().text_size(13).text_color(t.muted).child("Add a repository and its GitHub project to see its questions."))
      .child(button("q-first-project", "Add a repository", () => openRepos(), "primary", { icon: "plus" }));
    const filt = pick("q.filter", "open"), proj = pick("q.project", "all");
    // "open" is what awaits the owner (Asked), the same Questions every count in the app counts; Answered has its own filter.
    const list = allItems().filter((it) => isListed(it, c))
      .filter((it) => (filt === "open" ? isAwaiting(it, c) : sameStatus(it.status, filt)) && (proj === "all" || it.repo === proj))
      .sort((a, b) => (sameStatus(a.status, q.asked) ? 0 : 1) - (sameStatus(b.status, q.asked) ? 0 : 1) || a.createdAt - b.createdAt);
    const CAP = 80, shown = list.slice(0, CAP);
    const iters = iterationsOf(shown);
    const groups = [...iters.map((i) => [i, shown.filter((it) => it.iteration?.title === i.title)]), [null, shown.filter((it) => !it.iteration)]].filter(([, l]) => l.length);
    const selKey = pick("q.sel", null);
    const answer = this.editorKey === selKey ? this.editor : null;
    if (!answer && selKey && !this.switchPending) {
      this.switchPending = true;
      cx.spawn(async (cx) => {
        const nextKey = pick("q.sel", null);
        if (this.editorKey !== nextKey) {
          if (this.editorKey) this.answers.set(this.editorKey, this.editor.value());
          this.editor.set_value(this.answers.get(nextKey) ?? "");
          this.editorKey = nextKey;
        }
        this.switchPending = false;
        cx.notify();
      });
    }

    const send = (_e, hcx) => {
      const it = list.find((x) => `${x.repo}#${x.number}` === selKey);
      const text = answer?.value().trim();
      if (!it || !text || this.sending) return;
      this.sending = true;
      hcx.spawn(async (cx) => {
        try {
          await answerQuestion(it, text);
          await syncThreads(it.project, [it]).catch(() => {}); // the answer joins the conversation at once
          if (this.editorKey === selKey) {
            if (this.editor.value().trim() === text) this.editor.set_value("");
          } else if (this.answers.get(selKey)?.trim() === text) {
            this.answers.delete(selKey);
          }
        }
        catch (e) { toastError("Couldn't answer", e); }
        this.sending = false; cx.notify();
      });
    };

    const row = (it) => {
      const key = `${it.repo}#${it.number}`, open = key === selKey;
      const sp = open ? specOf(it.repo, it.number) : null;
      if (open && !sp) cx.spawn(async () => loadSpec(it.repo, it.number));
      const comments = threadOf(it.repo, it.number)?.comments ?? null;
      if (open && !comments && !this.threadAsked?.has(key)) { (this.threadAsked ??= new Set()).add(key); cx.spawn(async () => { await syncThreads(it.project, [it]).catch(() => {}); }); }
      const follow = comments ? pendingFollowUp(it, comments, c) : null;
      return v_flex().id(`q-${key}`).gap(10).p(14).rounded(10).bg(open ? t.selected : t.raised).border(1).border_color(open ? t.input : t.border)
        .child(h_flex().id(`qh-${key}`).gap(10).items_center().cursor_pointer().on_click(() => setPick("q.sel", open ? null : key))
          .child(pill(it.status ?? "No status", statusColor(it.project, it.status), true))
          .child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(`#${it.number}`))
          .child(div().flex_1().min_w(0).text_size(13.5).truncate().child(it.title))
          .when(Boolean(follow), (e2) => e2.child(chip("follow-up")))
          .child(chip(it.repo.split("/")[1], { mono: true }))
          .child(div().text_size(11.5).text_color(t.dim).child(ago(it.createdAt))))
        .when(open, (el) => el
          .when(Boolean(it.parent), (e2) => e2.child(muted(`About ${it.parent.type ?? "issue"} #${it.parent.number} · ${it.parent.title}`)))
          .child(div().text_size(13).child(sp?.error ? sp.error : sp && !sp.loading ? TextView.markdown(`qb-${key}`, sp.body || "_No description._") : "Loading…"))
          .children((comments ?? []).map((m) => {
            const now = m === follow;
            return v_flex().id(`qc-${key}-${m.id}`).gap(6).p(10).rounded(8).bg(t.canvas).border(1).border_color(now ? t.accent : t.border)
              .child(h_flex().gap(8).items_center()
                .child(div().text_size(12).font_semibold().text_color(now ? t.foreground : t.muted).child(now ? "Asked now" : authorLabel(m)))
                .when(now, (e2) => e2.child(div().text_size(12).text_color(t.muted).child(authorLabel(m))))
                .child(div().text_size(11.5).text_color(t.dim).child(ago(m.at))))
              .child(div().text_size(13).child(TextView.markdown(`qm-${key}-${m.id}`, shownBody(m) || "_Empty comment._")));
          }))
          .when(Boolean(answer), (body) => body.child(div().p(10).rounded(8).bg(t.canvas).border(1).border_color(t.input).text_size(13).child(Textarea.new(answer))))
          .child(h_flex().gap(8)
            .child(button(`qa-${key}`, this.sending ? "Sending…" : `Answer and mark ${q.answered}`, send, "primary", { disabled: this.sending || !answer }))
            .when(sameStatus(it.status, q.answered), (e2) => e2.child(button(`qr-${key}`, `Mark ${q.resolved}`, () => setStatus(it, q.resolved).catch((e) => toastError("Couldn't resolve", e)))))
            .child(div().flex_1())
            .child(button(`qg-${key}`, "Open on GitHub", (_e, cx) => cx.open_url(it.url), null, { icon: "external" }))));
    };

    return page("questions",
      h_flex().gap(10).items_center()
        .child(div().text_size(18).font_semibold().child("Questions"))
        .child(div().text_size(12.5).text_color(t.muted).child(`${list.filter((x) => sameStatus(x.status, q.asked)).length} ${q.asked.toLowerCase()} · ${list.filter((x) => sameStatus(x.status, q.answered)).length} ${q.answered.toLowerCase()}`)),
      groups.map(([i, l]) => v_flex().gap(8)
        .child(h_flex().gap(10).items_center()
          .child(div().text_size(13).font_semibold().child(i ? i.title : "No iteration"))
          .when(Boolean(i), (el) => el.child(chip(i.tag)).child(div().text_size(12).text_color(t.dim).child(fmtRange(i))))
          .child(div().font_family("JetBrains Mono").text_size(11.5).text_color(t.dim).child(String(l.length))))
        .children(l.map(row))),
      list.length > CAP ? muted(`Showing ${CAP} of ${list.length}: everything ${q.asked} first, then the oldest. Filter by project to see the rest.`) : null,
      list.length ? null : panel("q-none", null, muted(filt === "open" ? "No open questions." : `No questions are ${filt}.`)));
  },
};
