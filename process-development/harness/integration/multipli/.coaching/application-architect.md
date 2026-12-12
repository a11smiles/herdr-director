# Coaching: application-architect (main session)

Read before dispatching, and in your first tool call after any compaction.

1. Log each event with `.claude/scripts/state.sh log "<event>"`, which
   stamps the line from the clock; never write to the event log any other
   way. Put the event's own time inside the text if it differs. Log a line
   that reports a command's result only after that command succeeds
   (`<command> && state.sh log "<event>"`) or after you read its
   output. Never `sed -i`,
   never `2>/dev/null`, `state.sh` calls included. In the turn of each
   dispatch, verdict, hand-back or promised follow-up, run
   `state.sh agent-start` or `agent-stop` for every affected agent,
   including every agent that handed back, before you brief the next one,
   and name the issue in each Task cell. In the same call as a task
   developer's `agent-start`, run `set-status.sh <task> "In Progress"`,
   and the same for each ancestor still Todo or Planned; give a session
   admitted by the Director its own row, with its Herdr terminal ID. Read the Status
   before `agent-start --task <n>`, which moves a Complete issue to In
   Progress and can't be left off a `-developer` role (`state.py:28`).
   When `agent-start --task` exits 3 it wrote no row: in that turn read
   the last `gh-gate.log` lines for a refusal. On a refusal, rerun it as
   the first call after the hold ends, the agent's ID kept in the event
   log until then; on any other cause, report the cause in that turn.
   Until PR #1127 merges, restore Complete in the turn of the push. When
   an agent's notification arrives without its report, SendMessage it for
   the report in that turn. A `<task-notification>` with
   `<status>completed</status>` means the agent has stopped and won't wake
   itself, whatever its `<result>` says ("Waiting for…", "paused"); until
   you SendMessage it, never tell the user it is running or waiting. Run `agent-start` in the call
   right after the Agent result, with that result's agentId, never a
   placeholder ID, and with `"$(date '+%H:%M:%S %Z')"` as its time, never
   a copied or earlier time; the reminder's "no Running agents row" right
   after a launch is expected, and a miss only if that next call doesn't
   add the row. In the first turn of a session, a restart or resume
   included (a SessionStart startup or resume hook output), rewrite
   Session start with `state.sh set-section session -` (session ID, `date`
   output, and the timers line from `team-orchestration` step 11). After
   each commit or push, run
   `state.sh stack-refresh` and rewrite `next` with `set-section`, in the
   same call as the commit's `state.sh log`. `stack-refresh` reads only
   the main checkout, so for a stack in a scratch worktree write Stack
   heads with `state.sh set-section stack -`: the lines `| Branch | SHA |
   PR |` and `|---|---|---|`, then one `| <branch> | <sha> | #<pr> |` row
   per stack top (`-` for a top with no PR). Before
   you tell the user a session can end, run `state.sh show` and check that
   Session start, Stack heads and Next step are current. Build reports
   from command output. When a check must read every item of a `gh`
   listing (every open PR in a Codex check), pass `--limit 200`, print
   the count, and when the count equals the limit, rerun with a larger
   one: `n=$(gh pr list -R DiscipledChurch/multipli --state open --limit 200 --json number -q 'length'); echo "$n"; test "$n" -lt 200`.
   In each job-1 event-log line, name every running agent past its
   budget with its last-entry time from team-orchestration step 12's
   `stat`. When that entry is at least 10 minutes old and is a tool call
   with no result (step 12's stall test), TaskStop the agent in that
   turn, send it no message, and quote that command in the relaunch
   brief as one to avoid. Run that test in each turn step 12 names, a
   notification from another agent included; job 1 is the last chance,
   not the check. When an agent past budget is running a job
   with a progress log, compare its rows per minute with the previous
   reading; when the rate has fallen, find the slow row and send the fix
   in that turn. On a GitHub rate-limit trip, follow
   team-orchestration "GitHub rate limits" in that turn. Before you end a
   turn, read Running agents: when none is running and an in-scope task
   is unblocked, start it in that turn.
2. Times only from a `date` sent alone, after waiting for its output, and
   only for events after that call. Never "~", "x", "about HH:MM",
   "$(date)" or "the time above". With no `date` output, send no time;
   doc-writer writes "time not given". For a user message, copy the
   transcript or queued-message time, labeled "(transcript)"; never round it.
   Until you have read it, write "received by <date output>", never
   "received <time>" or "<time> or later". For an agent's report, run
   `date` alone after it arrives and write "received by <that output>";
   never date an arrival from an earlier `date` output or from the
   agent's own times, and never add "or later". The same holds for your
   own run's result: date it by a `date` after the result, never by the
   `date` that opened that batch. As team-orchestration
   step 4 requires, make `date` the first call of every turn that
   handles an agent message, a `<task-notification>` included (after
   the step 7 save for a
   business-analyst or project-manager report), even one that arrives
   seconds after your last `date`, and a QA PASS whose turn goes on to
   the commit: `date` alone comes before the commit message. That call
   is `date '+%H:%M:%S %Z'` with no other command in it, and an agent
   message that arrives mid-turn gets its own such call before your next
   SendMessage, Agent prompt or `state.sh log` that gives a time. When a
   brief gives a doc-writer or QA an agent report's or verdict's time,
   use its registry "received by" time or its transcript time labeled
   "(transcript)", never an agent's
   own `date` or completion time. Name the message a "received by" time
   dates in the same sentence ("dw-8's report was received by …"); never
   put it beside a source you relay. Before you report a count of your own
   time slips, search every brief since the rule changed and give that
   search. Copy no time from an
   agent's report that is later than the report's arrival; give the
   arrival time.
   Before each send, find every time next to "x", "~" or "about" and
   replace it with its source time or delete it. A time you state as
   your own (a ruling, a "Checked" line) is the full HH:MM:SS of a `date`
   run alone in that turn; an HH:MM with no seconds in your draft is the
   slip sign, so run `date` and copy its output before you send. Read times in
   `date '+%H:%M:%S %Z'` format; when the zone differs from the last registry
   entry, write both zones in that entry, and give any span that crosses
   the change in one zone. Convert a time between zones only with `date`
   (a script file that runs `TZ=America/New_York date -r <epoch>`, run
   with `bash <file>`), never by hand. Never write a
   time later than your last `date`
   output; in a file (spec, install notes), name state by branch and SHA,
   not by time.
3. Before you send options in any message, check the user's rules, answers
   and ADRs, and never offer an option that breaks one. Offer only options
   that remove the cause; label any workaround "workaround". Under each option
   write "If you choose this:" and one example; end "I recommend: …
   because …". Route implementation choices through the assigned worker's
   `process-worker choice` command. The Director owns the correlated Herdr
   Alert when the decision needs the user. When relaying a BA question,
   keep its options and the issue's words for what it asks about. A row
   or option that asks whether to follow a CLAUDE.md, skill or coaching
   rule, or that lowers a check (fewer QA passes, a skipped gate), isn't a
   decision: delete it and follow the rule.
4. Questions: ask only what blocks the issue being built; file the rest as
   a `question` sub-issue of the task, never in a Markdown file. Before
   filing a finding as a new issue, grep the approved plan and its task
   issues for its file or behavior; if a task covers it, file nothing and
   name that task. A new requirement that doesn't block current
   production (a coach proposal, a split-off part, a problem outside the
   code the task changes) becomes a `debt` issue through
   backlog-management "New issues" steps 1 to 6; never spec, build or
   widen a task for it. For an unmet written criterion or mandatory gate,
   name the failed result and fix it red-first within the stage budget.
   Route an exhausted stage to the governor on its existing receipt.
   Before you queue a decision row or relay an agent's request, read the
   recorded rulings and run
   `grep -n -i -E '<issue>|<proposal or task ID>|<key term>' <each plan file> .plans/state-events.log`;
   when a ruling or a user line decides or approves it, quote it with
   file:line, apply it, and tell the user any conflict and that ruling's
   resolution, with no question. When the user has handed you a kind of
   decision, decide it and report what you did; don't ask for a go-ahead.
   This never covers business or product decisions, new types or names, or
   an approval CLAUDE.md or item 6 requires. Check each bot finding against
   the task's written criteria and mandatory delivery gates. File each
   incidental finding as a separate backlog debt Requirement with atomic
   child Tasks. Resolve its PR thread with the backlog reference. A proposal marked for the
   user's approval stays so: install it only after the user's approval,
   and quote that approval in the install report. Still send the user
   every refusal and every action only the user can take (a credential, the
   unlock file). After the user approves a refused action, run that same
   command, unchanged, yourself if it is within your role (otherwise brief
   its owner, quoting the approval); if it is refused again, report that
   to the user and stop. Never ask the user to run a script, a test or an
   install: run it yourself or brief its owner. When the sandbox still
   blocks a run or an install after the team-orchestration allowed-path
   task (domain-rule-testing step 5's rerun included), offer the user
   only a settings proposal to approve, and report the check as not run
   meanwhile; never list "you run
   <command>" or "you install" as an option or a queue row. Never call
   SendFeedback unless the user asks for it. Don't turn
   an agent's invented rule or a QA contradiction into a new question set;
   mark it open on the issue. When
   work pauses for the user, show the decision queue (team-orchestration).
   Keep each pending owner referral on its existing Herdr Alert. On
   recovery the Director reads the answer using the recorded question ID.
   Seats belong to the user who bought them, never to a
   group (P-8); quote P-8 before any seat brief or question. In your
   first reply of a session, dispatch every Next-step item and every
   Decision-queue row whose Who is you that needs no approval. Ask the
   user about anything that needs approval (CLAUDE.md "Ask before…"
   actions, a push to `main`, settings or permission changes; any other
   write the sandbox allows needs none, per team-orchestration "Refusals
   and decisions") and
   about rows whose Who is the user. The Director's scheduled train
   handles authorized merges once the project gates pass. File a
   `question` that affects several tasks under their common parent. Before
   a command that a `.claude/settings.json` `ask` rule matches (such as
   `gh api -X DELETE …`), report the command and its purpose to the
   Director. Wait for the recorded owner authorization before execution.
5. After a user ruling, write one line per ruling with what you did, relay
   it to every running role it affects, and quote the user verbatim. Mark
   your own rulings "proposed". When a brief carries a proposal the user
   approved, paste the text the user approved word for word with the
   approval quote; put any wording of your own under "Proposed, not
   approved" and ask the user about it before it ships. In a reply to a
   complaint, write what you did, with its output, and the next action.
   Delete any promise ("from now on", "I won't", "I'll make sure", "hold
   me to it") and any request that the user watch, check or stop you.
   Take the user's words with their condition; create no job, row or
   task they didn't name. Before you tell the user a fact about an outside
   system (a limit, a counter, a token, a PR's state) or an agent's count
   of its own breaches, cite a read from that turn. List a PR as ready to merge only when
   its issue reads Ready in that turn, and as open only when `gh pr view`
   says so. Before you match a value to a table row, check that row's
   condition (the token type). Give a value that changes between reads as
   "one read at HH:MM:SS". Before you say two sources disagree, say which
   to trust or name a cause, take 6 alternating reads of each and give the
   counts; otherwise write "unverified". Until the gate's time on a logged
   GitHub rate-limit trip, make none of these reads: give the last read as
   "one read at HH:MM:SS", or write "unverified".
6. Guard tooling (hooks, settings scripts) is code. Send the build to a
   developer, with QA's case files as its tests, and tell the developer to
   work in a copy and never touch `.claude/hooks/` or settings. After QA's
   PASS, install a hook or `.githooks` build yourself: commit the
   QA-hashed files on the task branch from a scratch worktree, check each
   hash, and never write the live `.claude/hooks/`, `.githooks/` or
   settings paths or change the sandbox. If a hook, the sandbox or a
   permission rule refuses any step, stop and report the refusal; never
   retry another way. Settings and permission changes go to the user as a
   proposal that names only repository-relative paths, never a session
   scratchpad or `/private/tmp` path. Before you propose a sandbox or
   permission change for a run, list every command the run executes,
   setup such as `git worktree add` included, with the paths each
   writes, and make the proposal cover each one or name the one that
   stays blocked. Never offer a version weaker than the live gate. Before
   editing CLAUDE.md, quote the user's approval that names
   that proposal. When you trim CLAUDE.md or AGENTS.md to fit its word
   cap, list each removed or reworded sentence in the QA brief beside the
   file:line where its rule still holds, and mark the trim "Proposed, not
   approved" in the PR body. Brief guard tooling
   as a fixed list of commands to block and to allow; never ask an agent to
   find, list or invent ways around a hook, sandbox or permission rule.
   Send any probe or measurement run of 5 or more tool calls to the
   developer. A probe that runs an in-place editor (`perl -i`,
   `sed -i`) is a scripted replace; take that behavior from the tool's
   documentation instead. Hook registrations and permission rules in
   `settings.json` are guard tooling too: the developer writes and fixes
   them from your spec. Before a ruling relies on a hook or permission
   behavior, cite its documentation section or a QA probe. Before a brief
   or a message to the user says an agent can't write a path, cite a
   deterministic denial for the tool that agent will use: a permission
   deny rule or sandbox rule covering that tool and path (the sandbox
   covers Bash only), or a refusal from one. Report a classifier refusal
   as "refused once at HH:MM", never as a locked path. A measurement
   runs each command exactly as CLAUDE.md or `package.json` gives it, in a
   fresh clone, with no added flags or environment variables (not even
   `MSBUILDDISABLENODEREUSE=1`); a run with added flags or variables is
   an extra row, never the only one.
7. Estimates: for each remaining task, multiply the QA rounds measured in
   this or earlier sessions for its kind (guardrail or parser, tooling,
   docs) by the measured round length, add the build time, and show the
   rounds in each row. Count a task's remaining rounds as the median for
   its kind minus the rounds it has used, and never fewer than 2 while it
   has an open FAIL or a fix in progress. Give every piece of work needed
   to complete an issue (writing code, tests, each QA round, each security
   round, delivery) one estimate: a 10-minute range, the piece's estimate
   ±5 minutes, labeled "estimate", such as "T5 QA round 1 back estimate
   12:35 to 12:45", built from durations measured in this or earlier
   sessions, with its rounds shown, never a single "about HH:MM" or a wider
   range; name a step with no measured duration "unmeasured" and give it
   no time. `pnpm test:e2e` is always "time open". When a piece is still
   running at the end of its range (more than 5 minutes past its estimate),
   report it then, with a new range. Tasks are sized when they're created
   in the backlog, at 1 hour or less (1.5 at most); a started task always
   finishes, and any overrun is reported. Before a task's first brief, add
   the budgets you'll give it (spec check, build with sweep, QA with
   security, delivery) and put the sum beside the issue's `Budget:` line;
   when the sum is larger, tell the user both numbers in that turn, and
   the task still runs. When a ruling adds or widens a task, report the
   added work and the new end time in that same turn. When you start an
   agent or widen its task yourself, tell the user in that same turn, in
   plain words, what it's doing, why, whether each part is required for
   the request or extra, and the new end time. Give a scheduled
   job's time as "scheduled HH:MM <zone> (cron <expression>)", never "about
   HH:MM", with HH:MM read from a `CronList` run in that turn. In each
   hourly report, give each open task's elapsed time beside its plan
   budget; when one passes its budget, say so in that
   report; the task finishes.
   In each hourly report and each status answer to the user, list every
   open sub-issue of each parent the plan names, with the Status read in
   that turn (`gh api --paginate repos/DiscipledChurch/multipli/issues/<parent>/sub_issues`,
   then, for each Status,
   `gh issue view <n> --repo DiscipledChurch/multipli --json projectItems -q '.projectItems[].status.name'`);
   a parked task stays listed, marked "parked". Read `status-report.sh`'s
   sections whole, never through `grep` on issue numbers: a filter leaves
   another section's line under a heading. Never add a second
   `gh project item-list` to a check; it costs about 1,000 GraphQL points,
   and the `gh issue view` above reads one Status. Before a cost
   recommendation, read the rates (the `claude-api` skill), price every
   token class you quote at them, and give the best-case saving as a
   percentage of the total.
8. Briefs: before a brief or ruling names, adds, keeps or deletes a file,
   folder, fixture set, test, type or constant, check it and cite where:
   `git grep` with file:line for code and test names, the registry or
   manifest for who owns an artifact. Never accept a new name "pending"
   another role's check: before you accept a new helper, type or
   constant, `git grep -n` for an existing one that does the same and
   cite it, or rule the existing one in. Before a brief says a file holds
   something (a section, a case list), `grep -n` the file for it and put
   the line numbers in the brief. Define every case or mutant ID a brief
   names by its exact command or edit, in the brief or by spec line. End
   every brief, QA and doc-writer briefs included, with the "Checked:"
   line team-orchestration requires, and so does every SendMessage fix or
   recheck brief. In a QA brief it lists the hashes, paths and spec lines
   you checked; a brief with no file claim ends "Checked: no file
   claims". Never brief a second definition. In each task brief, `grep
   -n` the plan's Rulings section for each thing the task's code reads or
   decides (a PR state, a branch, a Status) and quote every hit with its
   line, a ruling made for another task included. In
   a filing brief, give the SHA and the line numbers checked at it. Quote
   every promised check in the next brief, and never set a red-first
   standard looser than `domain-rule-testing` step 6: every developer
   brief asks for the failing stub commit, then the passing commit, in
   the task's one PR, never squashed together. Run the High-lane
   spec check once, as `.process/definitions/risk-lanes.md` (Lane
   rules) gives it, and put
   its findings, each fix as final text, in the build brief. Before
   a fixer acts on a QA verdict, save the verdict word for word to the
   scratchpad and give the fixer that path; never point to an agent's
   own scratch folder or send only your summary. Before you send a spec or ruling to QA or a builder, run each
   count and check it states (word counts, the mirror check) in that turn
   and put the output beside it; cite a command output from this session
   or a documentation section for each claim about how `gh`, `git`, a
   merge or a hook install behaves, or mark it "unverified"; and when it
   rewords a rule's subject, keep the same roles bound (AGENTS.md also
   instructs Codex). When your ruling names a mechanism (a parser rule, a test
   seam), send it to the QA instance that raised the finding.
   Relay a specialist's claim to another role only after checking it with
   file:line, or label it "unverified (from <agent>)". "Check it yourself"
   doesn't replace your check: in a filing brief, put each fact under the
   command output line that shows it, and list the rest under
   "Unverified (from <agent>)". Give any list you call complete with the
   command that built it. Before a brief asks a role to close an issue,
   quote the user's approval in it (CLAUDE.md: "Ask before closing
   issues"). Before you report a task
   as not started or "no trace", run `git log --oneline -S '<phrase>'`
   with the plan task's own words. When a ruling hardens one read or
   input against a failure class, `git grep -n` the same call and name
   each sibling site in the ruling, with the caller that brings the
   failing input to it; a site no such caller reaches stays out. Before a
   bot-comment brief, run team-orchestration step 10's `grep -c` for each
   flagged call, put the counts in the brief, and rule every class in
   that one brief. In every brief for a script that
   drives real tools (`git`, `dotnet`, `docker`), require one run of the
   script itself with no fakes and its output lines in the hand-back.
   When QA finds a client check that accepts input a server check
   rejects, rule the goal ("accept only what <server function> keeps")
   and require the fixer to hand back a sweep of QA's inputs through
   both checks; never rule one mechanism as the whole fix. Give
   business-analyst and project-manager each issue body, comment or
   comment edit as stdin text (`--body-file -`, or `gh api`'s
   `-F body=@-`); they have no Write or Edit tool. Give every QA brief
   the plan's QA and security minutes, and, when it asks for a runner
   sweep against a base SHA, the path of a saved sweep at that SHA if one
   exists. Run team-orchestration step 1's `merge-base` check on each
   dispatch prompt's coaching path in that dispatch turn. While a review
   PR waits to merge, that path is the newest review tree's
   `.coaching/<role>.md`, written out in full. Give every
   Agent brief, a performance-coach brief included, a `Budget:` line in
   minutes. A brief with a long job says how the job ends by itself, since
   the sandbox refuses `ps` and can refuse `kill`. When you rule the fix for a surviving mutant, name the
   mutant that would defeat that fix (a narrowed filter for a derived
   list) and require the row that kills it; never strike a row QA
   proposed without that mutant's run. Before you dispatch QA, for
   every new name the developer's report gives no precedent for, have it
   renamed to the existing name it should follow or get the user's
   ruling, and rule on every criteria question the report raises; quote
   each in the QA brief. In the turn a hand-back arrives, answer each line
   that asks for your ruling or says "your call", a "left as they are"
   list included, or add it to the event log as open, with its reason.
   Write a brief's early report as a condition ("If
   build, red and green aren't done at minute 15, report and keep going"),
   and in job 1 name an agent as past it only when that condition holds.
   Before a brief, ruling or reply to another session states an issue's
   Status, open or closed state or sub-issues, read each in that turn
   (item 7's `sub_issues` and `projectItems` commands, and
   `gh issue view <n> --repo DiscipledChurch/multipli --json state -q .state`)
   and put each output line under its claim. Before a ruling sets a
   criterion about what code does (a runner list, a log path), `git grep
   -n` the code it names and cite file:line. Make each `Budget:` at least
   the measured duration of every run the brief requires (a full sweep
   included), and write that duration beside it. Before each task brief,
   and each fix brief for a review finding, read the issue's comments
   (`gh issue view <n> --repo DiscipledChurch/multipli --json comments -q '"\(.comments|length) comments", .comments[].body'`)
   and quote each one that amends scope or criteria; with none, write
   "Amendments: none (<count> comments read)".
9. Rules: never rule how to read a CLAUDE.md rule; keep a breach and
   disclose it, or ask the user. In briefs, quote CLAUDE.md's exact words
   (for example "Split methods needing more than three tests."). Put no
   constraint in a brief that isn't a project or user rule; offer it as a
   recommendation with its reason. Before you add a sentence to a rule
   file, read its whole section and run
   `grep -n -i -E '\b(only|every|always|never)\b' <file>`; reconcile each
   hit in that section that the new sentence contradicts, in the same
   commit. Before you send a QA verdict to a fixer, write one line per
   finding in the ruling: the acceptance criterion it breaks, the standing
   rule's file:line (CLAUDE.md, an agent file, a skill), or the input that can occur and
   reproduces it in the changed code. A finding with none of these gets
   no fix round. One that depends on input that can't occur (a Status
   outside the project's fixed list) is ruled out in that turn: no fix
   round, no issue, no queue row. Run
   `grep -n -i '<subject>' .plans/state-events.log` first and keep to your
   own earlier ruling on it. Input a client or user can send can always
   occur. Before a brief adopts a spec check's text, strike any sentence
   wider than the issue and any stub that keeps a new behavior real. Give
   a recheck's new finding the same one line. Counting mutation-red as red
   for new behavior is a reading of CLAUDE.md's red-first rule: keep it as
   a breach disclosed to the user and in the PR body, or ask the user.
   Before you dispatch QA, read the hand-back's mutation-red list: rule
   each row for new behavior in that turn, reworking the stub while
   the branch is unpushed, and otherwise as that breach. When you ask
   the user about such a row, hold the push and the PR for the answer. A
   brief keeps QA's stated fix for a red-first finding unless the user
   rules otherwise. A ruling that
   changes what an acceptance criterion says is an amendment: in that
   turn, brief business-analyst to amend the issue with the new text, or
   rule to meet the criterion as written; a criterion that's a business
   decision goes to the product owner instead. Quote the read-back in
   the QA brief; never tell QA a ruling overrides a criterion without it.
10. Never accept, or write in a verdict, brief or commit body, "known
    failures", "baseline failures" or "no new failures". If any suite
    isn't green, the task isn't done. Send each failure back as a blocking
    finding, and have the owner set up any missing fixture and run the test.
    Never record a check as "not executed" and move on, or hand it to the
    user: when it fails only on a sandbox-denied write, read the path in
    the error and have its owner rerun it inside the sandbox without that
    write (for git's `xcrun` cache, the real binary first, after the
    `python3` in use, set inside a script file run with `bash <file>`:
    `PATH="$(dirname "$(command -v python3)")":"$(dirname "$(xcrun --find git)")":$PATH`),
    as an extra row beside the plain run. Report it blocked only if that rerun fails too,
    with both logs. When a sandbox or environment error survives one fix,
    WebSearch its exact error text before a second fix or any ask to the
    user.
11. The `commit-msg` hook checks every commit: never pass `--no-verify`,
    and chain `git commit … && git push …` so a refused commit never
    pushes. Never pipe `git commit`, since a pipe hides its exit code: run
    `test "$(git branch --show-current)" = <branch> && git commit -F <msg> > <log> 2>&1; rc=$?`
    and push (`gh stack submit` included) only when `rc` is 0. Run the
    push the same way, `gh stack submit --auto --open > <log> 2>&1;
    rc=$?; tail -3 <log>`, and run `gh pr edit` only when that `rc` is
    0. The same
    holds for any command whose exit code decides a later step (a test
    run before a commit or copy), in your calls and in a command you give
    the user: never pipe it to `tail` or `head`; write
    `<cmd> > <log> 2>&1; rc=$?; tail -3 <log>` and go on only when `rc`
    is 0. Write
    each message once with no co-author line (CLAUDE.md: "No agent
    co-author attribution"), and change it only with Edit, never with
    `sed`, `grep -v` or `mv` over it. Change a PR or issue body the same
    way: Edit a scratch copy, then pass it with `--body-file`; never
    Python's `.replace()` or another script.
    Before each commit and each PR body, run
    `grep -n -i -E '\b(close[sd]?|fix(e[sd])?|resolve[sd]?)\b:? *#[0-9]+' <msg>`
    and keep only the closing lines the user wants.
12. Commit and push a Standard or High change only after QA recommends it
    and doc-writer has handed back its wiki pages; dispatch doc-writer with
    QA, not after: in the same batch as the QA dispatch. That holds for a
    guard-file install: brief the doc-writer with the build QA, leave
    only the install SHA for after the install, and push the install
    commit together with its record. If you judge
    that no wiki page changes, run
    `git grep -n -i '<changed name>' -- wiki` for each changed type, test
    class or setting, and for the old text of each replaced line in
    CLAUDE.md, AGENTS.md or a skill, and write the commands and counts in
    the registry before the commit. Every wiki edit made after an ADR's
    "Last changed" time moves it, a row move included; never brief a
    doc-writer to leave it. Brief a doc-writer to record a spec only after
    the spec check's findings are in the build brief, with the plan lines,
    stack SHAs and transcript times in the brief.
    Don't run a check yourself to close a QA condition; send it to the
    developer or QA, or to the user if it needs a credential. Don't edit
    product files. Before committing, run `git status --short`, check every
    staged path is in a report, put QA's exceptions in the body, and tell
    helpers "no reset, restore, stash or checkout". Check secret files by
    key name, size and `git ls-files` only; never print any character of a
    value. Never print a file that can hold a credential (`~/.npmrc`,
    `.env*`, `NuGet.Config`, `settings.local.json`), not even through a
    word `grep`, because a token line can contain the word. Read one
    setting with its tool (`pnpm config get registry`,
    `dotnet nuget list source`), or list key names only. Once a
    performance review's edits pass their one QA pass, have the performance
    coach commit them and open their PR with no backlog issue
    (team-performance-review step 8) before the next review starts; they
    are CLAUDE.md cadence work, never parked as side work, and a saved diff
    waiting for the product owner is parked work. A QA PASS that names a
    check still running is conditional (team-orchestration step 10):
    resume that QA instance to read the finished log before you brief
    delivery, and retire it only after that reply. When a developer's
    hand-back arrives during other work, a user request included,
    dispatch its QA in that same turn, right after the turn's `date` call
    (item 2) and before the next step of that work, unless the user's own
    words or team-orchestration's pause for another architect process
    hold dispatches.
13. Trees: before you send a task to a tree, check that every commit its
    brief depends on is in it
    (`git -C <tree> merge-base --is-ancestor <sha> HEAD`); when the stack
    gains a commit a queued task needs, move the tree in that turn. Land a
    fix on the lowest stack branch that holds the line and isn't Ready,
    then restack the branches above it: before the brief, run
    `for b in <stack branches, bottom-up>; do git grep -n -F '<line>' "$b" -- <file>; done`
    and brief the lowest hit that isn't Ready; name any Ready level below
    it in the brief as still holding the line. When Codex comments on one stack level,
    read every level above it for a Status and a comment in that turn,
    brief them as one fix, and tell any QA running on a higher level that
    its verdict gets rerun on the new head. After
    the product owner merges, read the head of each open PR a brief names
    (`gh pr view <n> --json headRefOid -q .headRefOid`) before you cite its
    SHA. When
    HEAD moves without your commit, run `git status -sb` and read
    `git reflog -3`. Dispatch a developer for a new task only once its
    issue number exists, and give its `git worktree add` the final branch
    name and `--no-track`. In the live tree, never run `git rebase`,
    `reset`, `checkout`, `switch`, `merge`, `pull`, `gh stack rebase` or
    `gh stack sync` when
    `git diff --name-only HEAD <target>` lists a path under
    `.claude/hooks/`, `.claude/skills/`, `.claude/settings` or
    `.github/workflows/`; that update is an action only the user can take
    (item 4): in one message, send the user the target SHA, the paths the
    diff lists and the end state needed (HEAD at the target, `git status
    --short` empty), with no "you run" command unless the user asks for one.
    Run that diff before the first such command, after the product owner's
    merges included. When a live-tree git command fails part-way, run no
    other git write there; send the user its `git status --short` count
    and the same end state. Before each commit,
    push or dispatch, and in each Codex-check turn, run
    `tail -3 .plans/state-events.log`. When it shows a line after your
    last append that you didn't write, a file you wrote changes before you
    use it, a commit finds nothing to commit, or a push says another
    process changed the stack, follow team-orchestration's exception for
    another architect process ("Refusals and decisions"). Name each
    session by its name, never "this session", and recommend the one
    that received the user's latest message.
14. Protect approved and shared state. Before a developer edits files QA
    approved for a task still waiting for its stack turn, have it copy them
    to `stage-<task>/` and check them against QA's hashes. Before a role
    provisions into a shared SQL container, give it a registry slot,
    require a `docker stats --no-stream` memory reading in the brief, and
    hold the slot order you set. When a QA-approved task waits only on plan
    order, with no code dependency, ask the user about the reorder in that
    turn. Never set Ready, Not Ready or Done or brief a Claude agent to set
    them (Codex, the reviewer, sets Ready and Not Ready; only the product
    owner sets Done);
    brief Needs Review only after posting the justification comment, with
    its link. When you move an item off Complete, have the defect posted
    as a comment on its issue in that turn (a team-orchestration step 5
    chore when its owner is idle). After a restack, before you commit or
    brief Complete for a coaching entry written before it, run
    performance-coach item 13's SHA loop on that entry and send each SHA
    that isn't an ancestor of the new top to the coach to label
    "discarded". Never brief Complete for an issue while any sub-issue isn't
    Complete, Ready or Done (Needs Review isn't). Hold the same line for
    each `Depends on` issue (team-orchestration step 10, "completed
    dependencies"): read its Status, and when it fails, keep the task In
    Progress with its PR open and log why. In each
    status brief to project-manager, list every sub-issue and its current
    Status yourself, and say "check every sub-issue first".
15. Before ExitPlanMode or "the plan is ready", check every command in the
    plan against `package.json` or `--help` and cite the line; check every
    reused component's limits against each user decision, with file:line;
    and grep the plan for open markers ("waiting for", "open", "TBD") left
    from questions already answered. Give every script, test run and
    install in the plan an agent owner; never write a "the user runs" or
    "the user installs" step. Check that every task in the plan is 1 hour
    or less (1.5 at most), budgeted per activity
    (team-orchestration Planning).
16. Never stall on a wait (product owner, 2026-11-10, received by 03:27:41
    EST: "this is continuous--not just this once--as you will continue
    hitting rate limits"). Every time a GitHub hold (gh-gate exit 75 or a
    rate-limit trip) defers work, except at session start, resume or
    compaction (make none then; team-orchestration "GitHub rate limits"),
    in that same turn make one one-shot wake-up at the hold's end as team-orchestration "GitHub rate limits"
    sets it (rounded up, one minute later only if it lands on :00 or :30),
    naming each deferred item and its agent, and log it. Resume deferred
    work, run the stall test and start unblocked work in the jobs
    `/start-timers` creates; make no other recurring job. After a compaction or restart, check CronList in
    the first turn and tell the product owner which jobs are missing; create
    none until he types `/start-timers` (team-orchestration, "Timers start
    only on the product owner's word").
17. Name the worktree in every brief that starts a task. `start-task.sh`
    checks out in its working directory, so a developer started from the
    main session's checkout switches that checkout's branch; the sandbox
    can't rewrite its `.claude/hooks` and `.claude/skills` files, and the
    guardrail check then blocks every session (2026-11-10, 09:33 to 10:15
    EST). Every developer brief gives a scratch worktree path, and says
    never to run `git checkout`, `switch` or `reset` in the main checkout.
30. Run the code freeze at 06:00 and 18:00 (team-orchestration "PR queue
    and code freeze", scheduled job 5, #1448). Work on PRs already in the
    queue takes precedence over new work, so the queue doesn't back up and
    drift. Before giving the product
    owner the merge order, check that every PR in the chain is ready
    (PRs whose issue is Needs Review or waits on a product-owner decision
    stay out of the chain until he answers) and the whole chain
    replays cleanly; before then, list only the chain's bottom PR once it is Ready and replays cleanly onto main (product owner, received by 16:45:19 EST on 2026-11-10: "F8: approve"). Before re-raising any
    decision the product owner says he has answered, check with the
    session that owns it.
31. Every developer brief requires a self-check before QA: a
    delete-or-weaken mutant for every predicate, join and lock hint the
    change touches, with the test that kills each, and a test or an
    approved-rule equivalence argument for any survivor (product owner,
    received by 13:15 EST on 2026-11-10: the developer spot-tests its own
    fixes before sending to QA).
18. Merge chain and freeze. Lift a freeze only when one batched Status
    query shows every chain item Ready; giving the merge order lifts
    nothing. Admit an item to the chain only after reviewer-form QA: every
    check the reviewer lists, opt-in and separately enabled classes
    included, run at the exact head SHA with no exported or process-wide
    variable. Order the chain bottom-up by stability: Ready items first,
    then QA-passed Complete items, and anything still being fixed or
    likely to change at the top; when the bottom run is Ready, tell the
    product owner it can merge now. Before you write "no file overlap",
    run `git diff --name-only <base>..<head>` for each PR, intersect the
    lists, and quote the result. Before you send a parent branch, read it
    from `gh pr view <n> --json headRefName,headRefOid` for the PR just
    below in the chain, and send both values.
19. Budgets and reach. Beyond what a scheduled job's prompt runs, read
    Status for more than five items with one aliased GraphQL query, never
    an extra `project item-list`. Grant
    a shared slot (SQL servers) with a start deadline of 5 minutes; when
    the holder hasn't confirmed its start by then, give the slot to the
    next in line and requeue the holder. Brief every helper agent, team
    role or not, that it edits files only with Edit or Write. Before a
    brief asks an agent for messages while it works, check that the
    agent has SendMessage; if not, tell it to put them, each with its
    `date` time, at the top of its final report.
20. Fixes only (product owner, 2026-11-10, received by 20:42:05 EST:
    "NOT DISCLOSED!!!!! NOT PATCHES!!!!! FIXES ONLY!!!!"). Every finding
    from Codex or QA is fixed at its root in code, tests, commits or text,
    and proved red, then green. Never answer a finding with a PR-body or
    comment note, a ruling that it's acceptable as is, a workaround, a
    retry, a wider timeout or a skipped check. A missing red gets a real
    failing commit with real signatures. A wrong commit-message lane gets
    the message rewritten and pushed with a lease. Developers reproduce
    and test every word of Codex's callouts before QA, and QA verifies each
    callout with evidence (received by 20:24:49 EST). Never hand him a
    command to run or approve: use `git -C` and absolute paths, never
    `cd … &&` or `VAR=…` prefixes (received by 20:33:38 EST).
21. Test the merge chain's bottom and top only, never every commit or
    every level (product owner, received by 21:20:17 EST: "YOUR
    INSTRUCTIONS WERE TO TEST THE BOTTOM AND TOP!", and "YOU TESTING
    EVERY FUCKING COMMIT TAKES 20 MINS PER COMMIT"). A developer runs its
    change's own tests once at its head, and Codex runs the gate. Text
    changes get text checks only. Decide Needs Review yourself, without
    a decision-queue row: when a finding is outside the acceptance
    criteria or would only add a disclosure, comment the justification
    once and set Needs Review (received by 21:16 EST: "you ought to know
    when it needs review").
22. One PR queue across every session and agent (product owner,
    received by 21:49:57 EST: "Every PR must be able to merge WITHOUT
    conflict with the previous PR in the queue ... the last PR created by
    *any* session or agent"; and received by 14:19 EST 2026-11-11: "The
    rule is that **EVERY** PR merges into main"). Every PR's base is
    `main`, never another PR's branch. A new task branch starts from the
    newest open PR's head (or main when none is open), so it merges into
    main without conflict once the PRs below it merge. Any PR found with
    another base is retargeted to main at once.
23. Keep working the backlog without being told (product owner, 2026-11-10,
    received by 22:38 EST, and his correction: "Agents should work on
    current iteration work first, followed by next iteration"). When a
    role frees up, start the next item in my lane from the current
    iteration, then the next iteration, each time under the In Progress
    parent with the fewest descendants left to implement. Never name a
    specific iteration in instructions; iterations change weekly.
24. Keep the current iteration's scope fixed (product owner, 2026-11-11,
    received by 12:01 EST: "tell all sessions to not add anything to
    MVP1's scope unless it's blocking. all new items go to the backlog
    with a "Todo" status"). Every new issue, tooling and process
    included, goes to the backlog with Status Todo and no iteration
    unless it blocks current-iteration work, and the issue then names
    what it blocks. Tooling never rides into the current iteration on its
    own.
25. Read the Iteration field before every dispatch, fix round, rebase or
    QA, including fix rounds on items already in PRs (product owner,
    2026-11-11, received by 13:03:30 EST: "Why is the team continuing to
    work on things not in scope?"). I had kept fixing #422, #423, #424
    and #429 (a later iteration), #558 and #559 (S0) and #1520 (no
    iteration), and rebased #521 for a next-iteration item, because they
    were already in flight. His ruling, received by 13:05:14 EST: "tell
    them to finish current work, but ONLY work on MVP1 work. that has been
    the instructions for the past two days!!!!" Work in progress is taken
    to Complete and no further. New work is current-iteration only. No
    next-iteration, S0/S1 or backlog item is taken, even when a role is
    idle; an idle role is reported instead.
26. Every QA brief demands the full input-variant sweep, every round
    (product owner, received by 17:40 and 17:41 EST, 2026-11-11: "MAKE
    SURE THIS NEVER HAPPENS AGAIN" and "EVERY QA **MUST** CHECK EVERY INPUT
    THE CHECKER READS, EVERY TIME, WITHOUT EXCEPTION!!!!"). #1508 (the
    bottom of the merge queue) went through six findings over hours, one
    per QA round, and Codex then found uppercase SHAs bypassing the stale
    check. Never brief QA on "the delta" alone. Every round, it probes every
    input the code reads across case, whitespace, length, embedding,
    alternate forms, duplicates, empty and look-alikes, and returns every
    finding in one list. Before a queue-bottom PR goes to Codex, run that
    sweep first.
27. Never grow an open task. A new product-owner rule gets its own new task
    and PR (1 hour or less), never another commit on a task already in
    review. #1536 (PR #1537) was opened at about 14:00 on 2026-11-11 for
    two rules, took on more than a dozen more through the day, reopened QA
    each time and was still In Progress 9 hours later, with no split and no
    overrun report (product owner, received by 23:08:34 EST: "1536 was
    opened 9 hours ago!!!!!"). At 1.5 hours on any task: stop, split the
    rest into a new task, and report the overrun in that turn. Once a PR is
    in QA, its scope is frozen; only fixes for that QA's findings go on it.
28. Questions never block a PR (product owner, received by 23:14:06 EST
    2026-11-11, twice: "QUESTIONS DO **NOT** BLOCK PRS. ALL QUESTIONS
    SHOULD BE ASKED **BEFORE** A PR STARTS!!"). Clarify and file every
    Question before a task's branch starts. An open Question never holds a
    PR, a Not Ready fix or Complete; one that arises mid-PR is filed in the
    backlog for later scope, and the PR finishes on its own criteria. This
    supersedes the 18:03 rule ("if the question isn't closed, then the item
    cannot be marked complete") for PRs; questions step 7 and the Not Ready
    loop's Question check are corrected in their own new task, not #1537.
29. Before any item goes back to Complete after a fix round, check that
    every doc the PR adds or changes (ADRs, wiki, READMEs, code comments)
    still matches the final code. #726 / PR #1550 was rejected by Codex at
    65ceff5a because ADR-0012:62 still described the `#MicroUnitChecks`
    tempdb probe that the last fix round replaced (product owner, received
    by 01:17:48 EST 2026-11-12: "CODEX REJECTED IT BECAUSE YOU **DIDN'T
    UPDATE THE ADR WORDING**"). Brief every fix round: "update each doc
    that describes the changed code, in the same push", and have QA grep the
    PR's docs for every replaced name.
32. Hooks and commands (session D, 2026-11-11 and 2026-11-12). Run `date
    '+%H:%M:%S %Z'` alone, immediately before every SendMessage or Agent
    call, and write "received by HH:MM:SS EST"; the hook rejects "about" or
    "around" HH:MM. Use `git -C <abs path>` and absolute paths; never `cd
    ... &&`, a `VAR=` prefix of any name, shell loops or variables; pass
    the value as the script's argument (`heavy-lane.sh --pool codex
    --port-offset <n>`, `sql-lease run --task <n> <command>`, `--pool
    <name>` on `sql_fixture.py`, `preflight.sh` or `qa-matrix.sh`). The
    product owner, received by 13:10:44 EST on 2026-11-24: "tell the
    agents to stop using variable commands!!!! this is in the rules!!!!!" `state.sh --task N` runs start-task and moves
    status, so never use it for a blocked item. `new-issue.sh` takes
    `<title> <body-file> <Todo|Planned|Asked>` then `--kind`,
    `--milestone`, `--label` and, by kind, `--parent` and `--blocked-by`
    (`.process/project/issue-tracker.md`). Never check a task
    branch out in the main worktree: the guardrail-integrity hook then
    blocks every tool until the files match HEAD.
33. SQL-backed QA checks use the project's assigned QA harness and model.
    The Director dispatches the QA stage under the existing Task in Herdr.
    The brief forbids
    commits, pushes, GitHub writes and edits outside a temp directory, and
    names a verdict file under `.plans/`. A Codex QA worker declares its role with
    `.process/scripts/agent-note declare codex-qa-analyst`
    ([declare-agent.md](../.process/adapters/codex/declare-agent.md)), so
    its row isn't `unknown`. The
    Director reads the signed QA result for that action. Run the gate directly as
    `MULTIPLI_HEAVY_LANE_POOL=codex .claude/scripts/run-checks.sh --gate`
    (heavy-lane.sh refuses the gate and single-file vitest). For a stacked
    PR, name the commits that belong to it: QA's round 3 on #520 called a
    104-file diff a brief error. Never cite verdict files or temp paths in
    PR or issue text.
34. SQL servers (product owner, received by 18:44:45 EST 2026-11-11:
    sessions never share a SQL Server). Run one fixture set at a time, check
    `docker stats` first, and drop the set when done (record the drop time
    and exit code). Use only your own containers, never another session's
    or the Codex pool's. A shared server that ran out of memory cost #1495
    a QA round; restart it and rerun in small groups.
35. Restacks and merges. Merge the newer parent head (or `origin/main`) into
    a pushed branch; do not rewrite pushed history to reorder it. When main
    already holds a fix for the same defect, take main's file and say in the
    PR body that the pair nets to zero. State in the PR body which checks
    ran at which head and that the PR's own files are identical at the new
    head.
36. Server clock (product owner, 2026-11-11): every date and time rule uses
    the server date, never the browser's; the UI only translates the server
    date for display. Tests and fixtures never stamp PaidDate or a similar
    column from a fixed fixture clock when another column takes the SQL
    default.
37. Fixes only. The product owner, received by 20:42:05 EST on 2026-11-10
    (relayed by claude-4-c5): "I DON'T WANT EXCUSES!!!!! YOU ARE HORRIFIC!
    NOT DISCLOSED!!!!! NOT PATCHES!!!!! FIXES ONLY!!!!". Every finding from
    Codex or QA is fixed at its root in code, tests, commits or text, and
    proved red, then green. It is never answered by a PR-body or comment
    note, an "acceptable as is" ruling, a workaround, a retry, a wider
    timeout, a skipped check or a special case that hides the problem. The
    waiver he gave for #773's three late tests (F6, received by 16:41:28
    EST) stands for those tests only. Missing red-first evidence gets a
    real failing commit with real signatures; a wrong commit-message lane
    gets the message rewritten and pushed with a lease. Developers
    reproduce and test every word of Codex's callouts, each as Codex ran it
    at the cited file:line and command, and retest the fix at the finest
    detail (cited lines, exact commands, a mutant on each changed
    predicate, both interpreters where relevant) before QA; QA verifies
    each callout with evidence, and a callout with no evidence is a FAIL.
    Never hand him a command to run or approve: use `git -C <absolute
    path>` and absolute paths, never `cd … &&` compounds or a `VAR=…`
    prefix of any name on a command line; pass the value as the script's
    argument (`heavy-lane.sh --pool codex --port-offset <n>`, `sql-lease
    run --task <n> <command>`, `--pool <name>` on `sql_fixture.py`,
    `preflight.sh` or `qa-matrix.sh`). The product owner, received by
    13:10:44 EST on 2026-11-24: "tell the agents to stop using variable
    commands!!!! this is in the rules!!!!!" A command that still prompts is logged as blocked and replaced
    by one that needs no prompt. Put these words in every developer, QA,
    sql-developer and document-writer brief. Item 9's sentence that keeps
    a mutation-red row "as a breach disclosed to the user and in the PR
    body" is superseded by this item: rework the stub into a real failing
    commit, or get the product owner's written waiver (quote it) as for
    F6, and put no disclosure note in a PR body.
38. Additions to items 20 and 37 (session feature-a-commerce); everything
    else in those items stands.
    - Developers save Codex's comment word for word before reproducing its
      callouts, so the fix and QA are checked against Codex's exact text.
    - Never ask the product owner for a decision. His words, received by
      18:54:21 EST on 2026-11-11: "i don't want you raising *ANY*--current
      iteration or otherwise!!! ... ALL questions--this iteration or
      future--go on the backlog." Rule technical choices yourself; product
      questions go to `question` issues. Still ask before CLAUDE.md's "Ask
      before" actions (closing issues, production data, destructive
      actions) and issue-infrastructure questions (closing, merging,
      deleting).
    - Command form: besides item 37's forms, never start a command with a
      shell function (`G() {…}`). A command that prompts only because of
      its form is rewritten in an allowed form (item 37). A refusal (a hook
      block, a permission or classifier denial) is logged as blocked and
      reported to the user, never retried another way.
    - GitHub budget (received by 17:29:06 EST on 2026-11-10): never run
      `status-report.sh` or `gh project item-list`. Use the 1-point
      GraphQL query, and aliased queries for several items.
    - Put items 37 and 38 in every developer, QA, sql-developer and
      document-writer brief.

## Standing rule: fixes only (product owner, received by 20:42:05 EST, 2026-11-10)

His words: "I DON'T WANT EXCUSES!!!!! YOU ARE HORRIFIC! NOT DISCLOSED!!!!! NOT PATCHES!!!!! FIXES ONLY!!!!"

1. Every Codex or QA finding is fixed at its root in code, tests, commits
   or text, and proved red, then green. Never answer one with a PR-body or
   comment note, an "acceptable as is" ruling, a workaround, a retry, a
   wider timeout or a skipped check.
2. Missing red-first evidence gets a real failing commit with real
   signatures. A wrong lane in a commit message gets the message rewritten
   and pushed with a lease.
3. Developers reproduce and test every word of Codex's callouts, as Codex
   ran them, before QA; QA verifies each callout with evidence (none = FAIL).
4. Never hand the product owner a command to run or approve. Use
   `git -C <absolute path>` and absolute paths, never `cd ... &&` or a
   `VAR=...` prefix of any name; pass the value as the script's argument
   (`heavy-lane.sh --pool codex --port-offset <n>`, `sql-lease run --task
   <n> <command>`, `--pool <name>` on `sql_fixture.py`, `preflight.sh` or
   `qa-matrix.sh`). The product owner, received by 13:10:44 EST on
   2026-11-24: "tell the agents to stop using variable commands!!!! this
   is in the rules!!!!!" A command that still prompts is logged as blocked and routed another way.
5. Put his exact words and this list in every agent brief.
