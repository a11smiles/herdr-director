# Feature issue template

Copy the body below into a new feature issue and replace every `<placeholder>`.
Use the installed kit’s `scripts/new-issue.sh` to file the Feature. It validates
the required sections below before contacting the tracker.

Required sections: Outcome

```markdown
### Outcome

As <role>, I want <capability>, so that <benefit>.

### Scope

- In: <what the Feature covers>
- Out: <what it leaves out>

### Area

<one or more of the area labels in project.json's labels.area>

### Context

- Source: <who decided this, and when it was received>
```

A Feature carries no acceptance criteria: its criteria live on its Requirements, and
it is finished when all its Requirements and Bugs are Done. Scope, Area and Context are
optional; the script doesn't require them for a Feature. An older Feature that still has
an Acceptance criteria section is tolerated, never required.
