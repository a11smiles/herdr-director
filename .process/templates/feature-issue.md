# Feature issue template

Copy the body below into a new feature issue and replace every `<placeholder>`.
Use the installed kit’s `scripts/new-issue.sh` to file the Feature. It validates
the required sections below before contacting the tracker.

Required sections: Outcome; Acceptance criteria

```markdown
### Outcome

As <role>, I want <capability>, so that <benefit>.

### Acceptance criteria

- [ ] 1. <One testable criterion: given <state>, when <action>, then <result>.>

### Area

<one or more of the area labels in project.json's labels.area>

### Context

- Source: <who decided this, and when it was received>
```

Area and Context are listed in the order the issue form uses; the script doesn't
require them for a Feature.
