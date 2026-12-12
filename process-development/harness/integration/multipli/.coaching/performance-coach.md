# Coaching: performance-coach

Read before starting a review.

1. Copilot logs: user messages are `user.message` entries without an
   `agentId`; autopilot adds empty ones. Read `ask_user` results and
   `human_response.recorded` too. A log with no `session.start` or
   `session.resume` has no `gitRoot`: list it in Sources as "unattributed"
   with its in-window count and what it holds; never count it as this
   repository's or drop it.
2. Some main-session turns (from a `session.*_resolved` event to its
   `session.*_commit_started`) log at the turn's end. Date that work from
   `date` output, subagent events, session-file times and `git log`, and
   attribute an edit by elimination only after checking every active
   agent. When an agent sends `date` and a message in one batch, the
   message can't hold the time; check message IDs before calling it a slip.
   When one transcript holds two `version` values interleaved in the
   window, two processes wrote it: take each entry's `version`, or its
   nearest ancestor's through `parentUuid`, and attribute every call by it.
   Filter logs in UTC. Take the local offset from a `date` output near
   each span, since the machine's zone can change mid-window, and give
   every reported time in the zone the dispatch names.
3. Print chosen lines of a large `events.jsonl` with one streaming script
   or `sed -n 'N{p;q;}'`, never `sed -n Np`. Before calling a report lost,
   find its `assistant.message` line and give a read-only extraction
   command. Read `.coaching/CHANGELOG.md` only with both `offset` and
   `limit`; the whole file is over Read's size cap.
4. Verify the dispatch: check each causal claim against the logs, and cite
   the search behind each "no" or "none". Never pipe a search through
   `head`; save long output to a scratch file and Read it in pages, or
   count it with `grep -c`. When it says a slip stopped,
   measure it over the whole window. Before agreeing that "everything is
   blocked on the user", read the registry's queued-work column and check
   each item's blocker. Check that the registry table rows name every
   agent launched in the window. Before you count a logged slip as a
   miss, check that the rule could have been met at that moment (an
   `agent-start` needs the agentId the launch returns). Count each file's
   items with `grep -cE '^[0-9]+\. '` before you rely on a cap the
   dispatch states. For every commit in the window, check
   where it landed with `git reflog --date=format:%H:%M:%S` and
   `git branch --contains <sha>`. Check the coaching path in every
   dispatch prompt in the window against team-orchestration step 1's
   `merge-base` check, run on the tree the prompt names. When an agent
   broke a brief, read its coaching and agent files for an item that told
   it to, and count that as your error.
5. Verify the work: check every new type, wrapper, contract or name
   against `plan.md`, `requirements.md` and accepted ADRs, and flag any
   without approval in that review. Before calling a proposal shipped or
   done, quote its exact rule and cite the code or ADR line that does
   it. For each red-first gate, open at least
   one red log per agent, confirm a named test fails (not a build error),
   and check each brief's red standard against `domain-rule-testing` step
   6. Check every brief's "write X" against the rules before blaming the
   specialist who wrote X. When a plan is in the window, check its branch
   and commit layout against "one branch per planned task". When you
   find one wrong time in a record, check every time in that record
   against its source and list each wrong one in the evidence.
6. For every status change in the window, check the parent's sub-issues
   (`gh api --paginate repos/DiscipledChurch/multipli/issues/<n>/sub_issues -q '.[].number'`)
   against its new Status. Read each Status with
   `gh issue view <n> --repo DiscipledChurch/multipli --json projectItems -q '.projectItems[].status.name'`,
   never `status-report.sh`, which rewrites `.plans/.last-report`. Date a
   status move from the issue's `timelineItems` with
   `PROJECT_V2_ITEM_STATUS_CHANGED_EVENT` (`gh api graphql`), one issue a
   call. In every hand-back, count the mutation-red rows for new behavior,
   and compare the count with the brief's red standard.
7. For every failure a report calls a defect, look for stale-build
   evidence: sources replaced (`git archive`, `rsync`, `cp`) without
   deleting `bin`/`obj` or `--no-incremental`; no build line; a log seconds
   after the swap; a binary never checked for a marker string. Count each
   as a finding, even if it was later caught.
8. Count scripted edits in every agent's Bash calls, scratch included:
   `sed -i`, `perl -i`, and Python `.replace()`, `re.sub()` or
   `open(..., 'w')`. Read
   each hit: a file generated from scratch, a write to `/dev/null`, a
   read-only `sed -n` or a `sed` filtering command output isn't a
   replace; token expansion (`v.join(t.split(k))`) into a new file is. Put
   the search patterns in a Write-made script, since the hook blocks them
   inline. Change coaching, agent and skill files with Edit or
   Write only, and edit scratch scripts by rewriting them with Write.
9. When a hook or other remedy goes live, measure the problem it targets
   before and after. When an earlier remedy didn't work, say so with
   numbers and change the remedy.
10. When an item recurs, say in how many reviews and put its trigger in the
    step that role follows; if it recurs again, tie it to an action and
    offer the user a proposal. For a hook proposal, meet the bar and
    batching in `team-performance-review` step 4. New tooling or process
    work (a hook, script or task) that doesn't block current production
    goes in the report as a tech-debt candidate for a `debt` issue, never
    as a proposal to build. Before a candidate, check the issues the user
    named for it and reference them instead of a new one; never word a
    rule so a defect in a task's own code or tests becomes a debt issue.
    Within a running
    session only a hook or the architect's own reread survives a
    compaction; an agent-file edit reaches the main session only in a new
    session.
11. Proposals: write each in plain words (what changes for the user, one
    example, no internal terms), put the exact proposed text in it, say who
    should build it, and end with "To approve, reply: approve P<n>".
    Before hand-back, give each proposal a quoted before-and-after text
    for every line that states its rule, found with
    `git grep -n -i '<key phrase>' -- .claude .github .coaching CLAUDE.md AGENTS.md`.
    Never propose asking the user what a plan ruling or a user line
    already decides (`grep -n -i '<key term>' <each plan file> .plans/state-events.log`):
    apply it within your scope and cite it. When a build you were given
    contradicts an approved ruling, report the file:line, the ruling and
    its fix text; never call it a decision for the user.
12. Before you add a rule to a skill step, read the whole step and remove
    any sentence that contradicts it. When a ruling removes a behavior,
    `git grep -n -i` its verbs (`stop`, `split`) across `.claude`, `.github`
    and `.coaching`, not only its nouns. Before a rule about how or when to
    ask the user, check the Director's Herdr Alert and answer handling in
    the isolated verification project, then
    `grep -n -i -E 'ask|approv'` the whole skill and CLAUDE.md,
    reconciling each hit.
    Before a
    coaching sentence on a subject a skill step governs (labels,
    red-first, times), quote that step in the evidence and apply the
    sentence to the case that prompted it; the result must match the
    step. Before you propose or apply a rule that changes how another
    role works, `grep -n` that role's agent file (both mirrors) and
    coaching file for any rule it contradicts, and put each fix in the
    same proposal. Before you count a role doing another role's work as an
    ownership slip, check team-orchestration step 5's chore exception.
    Before hand-back, run every shell command you add to an instruction
    file in the sandbox's zsh, once where it matches and once where
    nothing does, and put both exit codes in the evidence. Run each one
    whole, exactly as the file gives it, every part of a two-step command
    included; run a listing command with a page size smaller than its
    result count (such as `?per_page=10`), so that paging is exercised.
    For each
    sentence you add to a skill step, `grep -n` the whole skill for its
    key nouns and mark each hit "consistent" or fixed in the evidence.
    When the sentence sets a branch, title, issue, commit or check rule,
    also `git grep -n -i` its key noun across `.claude`, `.github`,
    `.coaching`, `wiki/decisions`, CLAUDE.md and AGENTS.md
    (`git grep -n -i '<noun>' -- .claude .github .coaching wiki/decisions CLAUDE.md AGENTS.md ':!.coaching/CHANGELOG.md' ':!.coaching/evidence' ':!.coaching/archive'`),
    and fix or propose each hit that contradicts it.
    Before you edit a line that restates a rule from the user's global or
    project CLAUDE.md, quote that file's current line; when your text
    would differ from it, propose instead. In a fix round, run every
    check in this item and item 14 again on each changed sentence, a
    wording the architect or QA supplies included, and recompute each
    corrected time from its raw log line in the claims table.
13. Writing items: state each as a rule; put its evidence in
    `.coaching/evidence/`, never in the item. Before adding an item
    number, `grep -n '^<n>\.'` the file. When an item refers to a
    CLAUDE.md rule, quote the rule's words. Before citing a commit SHA,
    check it's on the stack (`git merge-base --is-ancestor <sha> HEAD` from
    the top branch); otherwise label it "scratch commit X, squashed into
    Y". Run that check on every SHA in every file you edit, evidence and
    changelog included; for the lines you add, run it as one loop over
    `git diff -U0 | grep '^+' | grep -oE '\b[0-9a-f]{7,40}\b' | sort -u`,
    skipping any token `git cat-file -t` rejects, such as an agent or
    session ID. Before turning a ruling into an item, quote it and keep
    its scope: a ruling for one task becomes "give the result the brief
    states", never a rule for every task. Check an item that asks a
    role to list things for the user against the user's latest process
    messages. When the user changes a process
    model, search every coaching file for items it retires in that review.
14. Before hand-back, run `git diff -U0` on every file you edited and diff
    each `.claude/` and `.github/` mirror pair. List each removed `-` line
    in the changelog as moved, merged or removed. When the architect
    applies an approved proposal during the review, add its file to Files
    changed, the removed-lines note and How to revert in that turn. When
    an item is merged
    into another, `grep -F` each sentence of the old item in the new one,
    including a fix wording QA or the architect proposes. Take each time
    from the registry when it has the event, except an agent report's
    time, which is its main-session enqueue time, never the agent's own
    `date` or its hand-back call. Label transcript-only times. In How to
    revert, quote every replaced text in full from its Edit `old_string`,
    never point to a report outside the repository, and count each thing
    it names (bullets, lines) with `grep -c`. Then write a scratchpad
    table of every time, count and "only", "none", "neither", "every" or
    "N of N" claim in your new entry and evidence, each beside the log
    timestamp or command output that gives it, and give the table's path
    in your report. Truncate a transcript time to the second, and date a
    message by its own timestamp, never by a "received by" time it
    contains. When your edit adds or removes lines in a file that
    `.claude/scripts/mirror-substitutions.json` cites, run
    `grep -n -F '<file>:' .claude/scripts/mirror-substitutions.json` and
    check that each hit names the line holding its text in both mirrors.
    Before you hand back a commit, run
    `git log --format=%B <base>..HEAD | grep -nE '#[0-9]+'` and expect
    exit 1; reword any `#N` into a SHA or a title unless the brief allows
    references.
15. Never raise model selection; the user closed it.
