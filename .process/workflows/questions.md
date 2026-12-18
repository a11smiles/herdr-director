# Questions workflow

How a role asks the product owner a question through the backlog, follows up,
and marks it closed. This file is the only definition; every role, skill and
harness points here.

The product owner answers questions in the backlog, not in conversation: the
product owner cannot answer questions all day nor track what questions each
session has, so sessions add questions to the backlog.

## Statuses

Where the project's tracker has statuses (`tracker.statuses` in
`project.json`), a Question's status is only ever Asked, Answered or Resolved
(these are the only three statuses a BA may use for the Questions issue
type).

- The business analyst sets Asked and Resolved, using the project's status
  tool.
- Only the product owner sets Answered; agents read it and never set it.
- A Question is never planned, started, put In Progress, set Complete or
  given an iteration for development (a Question has only the three statuses
  above; work can reference a Question, but a Question is not planned or
  developed). Work
  refers to it with `Refs #<n>`; no change closes a Question.

A project without `tracker.statuses` in `project.json` skips this section and
every status step below: filing with status Asked and reading it back (rule
2), setting Answered (rule 4), Asked (rules 5 and 7) or Resolved (rules 6 and
7), and the status parts of Ownership. Its Questions follow the rest
unchanged, and the comments still carry each answer, follow-up and
`Closed YYYY-MM-DD.` stamp.

## Rules

1. **Every question is a backlog issue.** Blocking and non-blocking alike, each
   question is its own issue of the tracker's Question type (marked with
   `labels.question` in `project.json` where the project marks it by label).
   Never ask it only in a message, a Markdown file or a comment on another
   issue.
2. **Parent: the smallest issue it concerns.** Link the Question to the
   Feature, Requirement or Bug it applies to with the tracker's sub-issue
   link, choosing the smallest: a question about one requirement goes under that Requirement, not
   its Feature, and a question about a bug goes under that Bug. Never under a
   Task.
   **Every Question meets all three, at filing and after any parent change**
   (a Question has labels, the same iteration as its parent, and a link to
   its parent):
   - **Linked:** a sub-issue of that parent, using the tracker's sub-issue link. A body reference alone is
     not a link.
   - **Labeled:** the question label (`labels.question` in `project.json`,
     where the project has it), the parent's area labels and, where the
     project has `labels.stream` in `project.json`, its workstream's label
     ("Ensure the workstream is added as a tag on the new questions"; with
     no single workstream, it carries each of its parent's stream labels).
   - **Same iteration as its parent:** where the tracker has iterations
     (`project.json` has no key for them yet, so this applies only where the
     tracker has an iteration field), set the Question's iteration to the parent's, and change it whenever the
     parent's changes. A parent in the backlog means no iteration on the
     Question. The iteration only shows when the answer is needed; the
     Question itself is never developed. When the project provides a `backlog-management` skill, it uses
     `.claude/scripts/iteration-cascade.sh <issue>` to apply permitted changes. A Question
     moving into the current iteration prevents the entire batch from running.
     A Question whose parent is in the
     current iteration is filed there by `new-issue.sh`: a Question is not
     work, and a Task under work must be able to ask.
     If the Feature step would move an existing Question into the current
     iteration, it stops with exit 3 and names the Question and the created
     Requirement.

   The parent rule applies to new backlog items only: an existing Question
   already under a Task stays where it is, at that Task's iteration (the rule
   applies only to new backlog items).

   File it with status Asked, and read all three and the status back. A
   question about a parentless Task goes under the Feature, Requirement or Bug
   that Task's work belongs to; if none exists, ask the architect, who has one
   filed.
3. **Write it to be answered without context:** the question, why it matters,
   the options with what each means, the recommended default if any, and what
   it blocks. Quote any earlier product-owner words it relies on, with their
   time. The question template is
   [question-issue.md](../templates/question-issue.md).
4. **Answers come as comments.** The product owner answers as time allows by
   commenting on the Question, and sets its status to Answered. Read new
   comments on Answered Questions before building on them.
5. **Follow up in a new comment.** When an answer needs clarity, add a comment
   with the follow-up. Never edit the original question to change its meaning.
   A follow-up that waits on the product owner again sets status Asked.
6. **Mark it closed.** Once the answer is clear and understood, add a final
   comment: `Closed YYYY-MM-DD.` (the date stamp), and only then set its status
   to Resolved, with no Asked step. Record the decision where it applies, such
   as the parent's criteria (business analyst). The product owner closes the
   issue; agents never close Question issues.
7. **Questions come before work.** Questions are asked and answered before
   any work on a Requirement or Bug starts. No Task under a Requirement or
   Bug is started or dispatched while any Question under that Requirement or
   Bug is open. An open Question doesn't hold back Complete (the gate is before any work on
   the requirement starts, not before a PR starts; if work on the requirement
   is prevented until all questions are answered, blocking a Complete is
   moot). This replaces the earlier rule that held an item back from Complete
   while a Question was open. When a Question counts as answered, and which Questions
   hold back a task, are defined in
   [definition-of-ready.md](../definitions/definition-of-ready.md), rule 1
   (architect defaults, time not given).
   - **Sweep:** where the project schedules a Question sweep (`project.json`
     has no key for it yet, so this applies only where the project installs
     one), it lists only the Questions in Answered for its workstream, in
     every iteration.
   Every Not Ready check (where the project has a separate reviewer: `codex`
   in `project.json`; this applies only when `project.json` has `codex`) still
   reads the item's Questions, sets Asked on each follow-up, and posts
   `Closed`, then Resolved, where the answer is clear
   (issue-lifecycle.md (`.process/workflows/issue-lifecycle.md`)).
8. **Never raise a product question in a session.** File as many Questions
   as needed, each with the correct iteration where the tracker has iterations; the product owner answers them
   from the backlog. No product question, of this iteration or any other, is
   ever asked, listed or mentioned to him in chat, a notification, a report or
   a decision queue. The only questions raised with him in a session are
   issue-infrastructure ones: closing an issue, merging, deleting and the
   like (every product question goes on the backlog, categorized with the
   correct iteration, whether of this iteration or a future one; the product
   owner's focus is the current iteration, and other questions may be answered
   later). Work that depends on an open Question waits before it
   starts (rule 7).
9. **A Question a Task raises blocks that Task.** The process links the
   Question as blocked-by on the Task, ends the Task's running turn, releases
   its team and holds the whole Task until the product owner answers: nothing
   is built or delivered on the Question's recommended default. One Alert and
   one notice on the Task point him at the Question; they ask no product
   question themselves. Once the answer is recorded the link is removed and
   the Task resumes with the answer as a binding instruction. Other Tasks keep
   going meanwhile.

## Ownership

The business analyst writes Questions and their follow-ups, sets their
workstream label (where the project has one) and sets Asked or Resolved; the
product owner sets Answered; the project manager sets type, parent, links and
other labels. Any role that finds a question routes it to them.

## Sources

- Questions go in the backlog: the product owner cannot answer questions in
  conversation all day nor track which questions each session has, so
  sessions add them to the backlog.
- The three statuses: a Question has only Asked, Answered or Resolved, and the
  product owner sets Answered. Work can reference a Question, but a Question
  is not planned or developed.
- Labels, iteration and parent: a Question is labeled, takes its parent's
  iteration and is linked to its parent. No new work except Tasks is added to
  the current iteration. The workstream-label wording is an architect default.
- Questions before work: Questions are answered before any work on the
  requirement starts, so blocking a Complete on an open Question is moot. This
  replaced the earlier rule that held an item back from Complete while a
  Question was open. The sweep bullet, and the hold-back defaults now in
  definition-of-ready.md rule 1, are architect defaults.
- Never raise a product question in a session: only issue-infrastructure
  questions (closing, merging, deleting) are raised in a session; every
  product question goes on the backlog with the correct iteration, and the
  product owner works through the current iteration first.
