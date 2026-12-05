# Task issue template

Copy the body below into a new task issue and replace every `<placeholder>`.
Leave out a line whose capability the project doesn't have, as the line says.
What a task needs before it starts is in
[the definition of ready](../definitions/definition-of-ready.md); lanes are in
[risk lanes](../definitions/risk-lanes.md); budgets are in this
repository's team-orchestration skill, "Planning", item (b); branch names
and bases are in branching and queue (`.process/workflows/branching-and-queue.md`).
PRs are opened only against Tasks, as rule 10 there says: this template is for
a Task, and a Feature, Requirement, Bug or Question never gets a PR.

Required sections: Outcome; Acceptance criteria; Area; Context

```markdown
### Outcome

As <role>, I want <capability>, so that <benefit>.

### Acceptance criteria

- [ ] 1. <One testable criterion: given <state>, when <action>, then <result>.>
- [ ] 2. <What is denied, and how an error recovers.>

The developer implements these criteria and does not tick them. QA ticks a box only after independently validating that criterion; an unticked box means not validated.

### Area

<one or more of the area labels in project.json's labels.area>

### Context

- Parent: #<parent issue>
- Lane: <Trivial | Standard | High>
- Budget: <total> minutes (writing <minutes>, QA <minutes>, delivery <minutes>)
- Iteration: <iteration; leave this line out when the tracker has no iterations>
- Branch: `issue-<n>-<slug>`, from <base branch>
- Blocked by: #<issue>, #<issue> <or "none">
- Source: <who decided this, and when it was received>
```

Criteria are written as `- [ ] <n>.` checkboxes under `### Acceptance criteria`,
followed by the ticking paragraph above, word for word. Who may edit a box is
in [the definition of complete](../definitions/definition-of-complete.md),
"Who edits the criteria boxes".

The `Lane:` line stays on its own line, with the lane's name first, so the
project's delivery check can read it.
