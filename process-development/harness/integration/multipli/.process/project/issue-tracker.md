# Issue tracker

The commands and label notes behind
[the project manager's role](../roles/project-manager.md). The repository and
the project board are in `tracker` and `repository` of `../project.json`.

## Commands

Use the GitHub tools or CLI against the repository named in `repository.slug`.

- Search and view: `gh issue list|view` (search open and closed with
  `gh issue list --state all --search '<file or test name>'`). Reads through
  `gh api` (GET) stay.
- Create issues only with `.claude/scripts/new-issue.sh`: `new-issue.sh <title>
  <body-file> <Todo|Planned|Asked> --kind
  <Feature|Requirement|Task|Bug|Question> --milestone <title> --label <name>
  [--label <name>]... [--parent <n>] [--blocked-by <n>]... [--tasks <n>]`. It sets the type,
  labels, native parent, native blocked-by links, project 2 membership,
  milestone, Status and the iteration it computes, and reads each back. The
  iteration is computed and never supplied. An `--iteration*` option is refused with the rule
  that only a Task of a Requirement under work is placed in the current
  iteration, the one whose dates contain today. Placement follows the issue's
  own labels and its parent: a Task or Question takes its parent's iteration,
  except that a Question, or a Task whose parent isn't a Requirement, under a
  parent in the current iteration is refused naming the rule before anything
  is created (#2337); a Bug goes to current + 2; a
  general Requirement goes to current + 2, a `debt` Requirement to current + 3
  and a `stream:security` Requirement to current + 1 (`stream:security` wins
  over `debt`); a Feature goes to the backlog, and its Requirements follow its
  iteration when that is after the current one, else current + 1 (the backlog
  when it has none); a result past the last defined iteration goes to the
  backlog. The capacity rule applies to every Bug and Requirement: an
  iteration holds the cap (`tracker.iterationTaskCap` in `../project.json`,
  checked against `../project.schema.json`) in Tasks (open and closed, read at
  placement time), and the issue goes to the first iteration at or after its
  target with room for all its Tasks (`--tasks <n>`, default 1, refused above
  the cap; a full iteration is skipped), else the backlog; `--tasks` is the caller's count, so the cap is
  planning margin, not a guarantee. A Task or Question is never refused for
  capacity. A Feature follows its furthest Requirement: its iteration is set to
  the latest of its Requirements' after each is placed, from a fresh read of the
  Feature, repeated (at most 3 reads) while it or its furthest Requirement
  changes, counting the new Requirement at the iteration that read shows for
  it; a Feature that is not on the project is never set or added, but named in
  an exit 3 with what to do; the Feature's Questions (by type or by label, in any repository)
  are set to its iteration and read back, and one that is not on the project is
  never added: it is named in an exit 3 once the others are settled. If either a
  Feature or a Question write targets the current iteration, the Feature step
  stops with exit 3 and names the rule and the created Requirement. It prints the
  iteration, each count and the rule before the create. `--parent` is required for a Task, Requirement or Question and
  refused for a Feature or Bug. The parent
  and each blocker are plain open issue numbers of this repository. A Bug gets
  the `bug` label and a Question the `question` label itself. A field that
  reads back empty or different exits 3 naming it and the issue. The body is
  built from the kind's template in `.process/templates/`
  (`<kind>-issue.md`): every section on the template's `Required sections:`
  line must be a `### <Section>` heading of the body, or the script refuses
  before creating anything and names the missing section, and a Task's
  criteria must be unticked `- [ ] n. Given..., when..., then...` lines
  followed by the template's ticking paragraph word for word, and a Task's
  `Lane:` line must stand on its own with Trivial, Standard or High first, as
  delivery-check.sh reads it. Sections must
  follow the template's order and may not repeat, a required section may not be empty (blank,
  only comments or only `<...>` placeholders), and
  the read-back confirms the created body (`Body: matches the body file`).
  The valid kinds are those that have a template; any other `--kind` is
  refused listing them. An object-form `--many` batch reuses `lookups.project`
  and reads the project's Iteration field once. It checks the supplied
  iteration IDs, titles, start dates and durations, including completed
  iterations. A mismatch exits 2 before any entry is checked against GitHub
  or created. A match uses the project's field for every entry.
- Edit, comment, label, link and close: `.claude/scripts/edit-issue.sh body|comment <n>
  <file|->`, `label <n> add|remove <label>`, `sub-issue <parent> <child>`,
  `blocked-by <n> <blocker>`, `milestone <n> <title>|none`,
  `iteration <n> <title>|none`, `status <n> <status>`, `close <n>` and
  `reopen <n>`. Each makes one gh write and reads it back. `milestone` refuses
  a title that isn't an open milestone; `iteration` refuses the current
  iteration and an unknown one, and only moves an issue out of the current
  iteration (#2337); `status` is `set-status.sh`'s rules; `sub-issue` and
  `blocked-by` read both issues before any write. The command guard refuses
  `gh issue create` (use `new-issue.sh`), `gh issue edit|close|reopen`,
  `gh project item-edit`, a `gh api` write to an issue, its labels, sub-issues
  or dependencies, and a `gh api graphql` mutation that creates or edits an
  issue (use `edit-issue.sh`). It also refuses a gh command it can't read,
  naming the reason. Comments and every read stay allowed. If one is
  refused, report the refusal and use the script, never route around it.
- The blocking issue's database ID, which `edit-issue.sh blocked-by` reads for you:
  `gh api repos/DiscipledChurch/multipli/issues/<n> --jq .id`.
- A parent's sub-issues, every page:
  `gh api repos/DiscipledChurch/multipli/issues/<n>/sub_issues`.
- The issue forms, whose sections an API-filed issue writes itself:
  `.github/ISSUE_TEMPLATE/`.

## Status

Claude agents change status only with `.claude/scripts/set-status.sh <issue>
<Todo|Planned|"In Progress"|Complete|"Needs Review"|Asked|Resolved>`, never
with `gh project item-edit` or GraphQL. The script refuses Ready, Not Ready
and Done, and refuses Complete while any sub-issue blocks it, naming each
blocker. It skips Question sub-issues and never names them. It adds a missing
issue to the project: `set-status.sh <n> Todo` (a Question: `set-status.sh <n>
Asked`). Read the status back with:

```sh
gh issue view <n> --repo DiscipledChurch/multipli --json projectItems -q '.projectItems[].status.name'
```

## Labels

- The area for team process tooling with no product behavior (hooks, agent
  and skill files, local scripts) is `tooling`.
- `backlog` marks the 35 issues imported from the design handoff. It is the
  one entry of `labels.reserved`; don't add it to new issues.
- Stale issues are the ones pointing to the retired design handoff.
- The product owner is the project's only developer, so no label names a team
  or a delivery stage.

Source: `.claude/agents/project-manager.md` and
`.claude/skills/backlog-management/SKILL.md` ("Labels", "Status", "New
issues"), on origin/main.
