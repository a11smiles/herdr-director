// Questions: what counts as one the owner still has to act on, and the conversation on its issue. Pure (no app
// state), so the left panel, the rail badge, the dashboard and the Questions page cannot disagree.
import { sameStatus } from "./status.js";

/** The marker the process puts on every comment it posts to a Question (follow-ups, the closing note). */
export const PROCESS_MARK = /<!--\s*process-question-review:[^>]*-->/;
const KEEP_COMMENTS = 12, KEEP_BODY = 4000;

/** A Question waiting on the owner: an open issue of the Question type whose status is Asked (any case). */
export const isAwaiting = (it, c) => Boolean(it) && it.type === c.types.question && it.state === "OPEN" && sameStatus(it.status, c.statuses.question.asked);

/** The Questions waiting on the owner among `items`, optionally of one repository. The one definition behind every count. */
export const awaitingQuestions = (items, c, repo = null) => items.filter((it) => isAwaiting(it, c) && (repo == null || it.repo === repo));
export const awaitingCount = (items, c, repo = null) => awaitingQuestions(items, c, repo).length;

/** A Question the page lists: open and not Resolved (Asked and Answered, plus any other status). */
export const isListed = (it, c) => it.type === c.types.question && it.state === "OPEN" && !sameStatus(it.status, c.statuses.question.resolved);

/** What is kept of GitHub's comment nodes: only what the page shows. */
export function compactComments(nodes) {
  return (nodes ?? []).filter((n) => n?.createdAt).slice(-KEEP_COMMENTS).map((n) => ({
    id: String(n.id ?? n.createdAt), author: n.author?.login ?? "ghost", at: Date.parse(n.createdAt),
    body: String(n.body ?? "").slice(0, KEEP_BODY) }));
}

/** A comment's text as shown: the process's hidden marker removed. */
/** Who a comment reads as: the process posts through the owner's GitHub account, so its marker, not the login, says it is the process's. */
export const authorLabel = (c) => (PROCESS_MARK.test(String(c?.body ?? "")) ? "Process" : c?.author);
export const shownBody = (c) => String(c?.body ?? "").replace(PROCESS_MARK, "").trim();

/**
 * The follow-up the process is waiting on the owner to answer: the thread's last comment when it is the process's
 * and the Question is back at Asked. null when there is none (never followed up, or the owner answered after it).
 */
export function pendingFollowUp(item, comments, c) {
  if (!sameStatus(item?.status, c.statuses.question.asked)) return null;
  const last = (comments ?? []).at(-1);
  return last && PROCESS_MARK.test(last.body) ? last : null;
}

/** The GraphQL read of the last comments of several issues: refs [{ repo, number }] -> one aliased query. */
export function threadsQuery(refs) {
  return `query {\n${refs.map((r, i) => {
    const [owner, name] = r.repo.split("/");
    return `t${i}: repository(owner: ${JSON.stringify(owner)}, name: ${JSON.stringify(name)}) { issue(number: ${Number(r.number)}) { updatedAt comments(last: ${KEEP_COMMENTS}) { nodes { id createdAt author { login } body } } } }`;
  }).join("\n")}\n}`;
}
