# Requirement issue template

Copy the body below into a new requirement issue and replace every
`<placeholder>`. A Requirement has the same sections as a Feature
(`.github/ISSUE_TEMPLATE/feature.yml`); its parent is the Feature it belongs to.

Required sections: Outcome; Acceptance criteria

```markdown
### Outcome

As <role>, I want <capability>, so that <benefit>.

### Acceptance criteria

- [ ] 1. <One testable criterion: given <state>, when <action>, then <result>.>

### Area

<one or more of the area labels in project.json's labels.area>

### Context

- Parent: #<parent Feature>
- Source: <who decided this, and when it was received>
```

Area and Context are listed in the order the issue form uses; the script doesn't
require them for a Requirement.
