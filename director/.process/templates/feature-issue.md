# Feature issue template

Copy the body below into a new feature issue and replace every `<placeholder>`.
The sections follow `.github/ISSUE_TEMPLATE/feature.yml`; the issue tracker's
Commands section (`.process/project/issue-tracker.md`) says how
`.claude/scripts/new-issue.sh` files it and which sections it requires.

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
