# Project delivery process

Herdr's **Agent Instructions → Update** installs the shared release under `~/.process`. The project Director uses `~/.process/current` and owns this checkout. Start the Director in Herdr to resume from its recorded state. Workers receive stage instructions and permitted commands in their assigned brief.

The repository owns the [project configuration](project.json), its [schema](project.schema.json), and the commands under `project/`. The configuration selects stage harnesses and models, defines the test matrix, and names the tracker and project fields. Project-specific domain rules remain in the repository instructions.

| Project command | Purpose |
| --- | --- |
| `scripts/sql-lease` | Leases a configured SQL test pool while a task command runs and reports pool availability. See [SQL pool settings](project/sql-pools.md). |

For host operations read `~/.process/current/guide/operations.md`. For Herdr views, layouts, and worker communication read `~/.process/current/guide/herdr.md`. Hosted checks use the checked-in project files and their own workflow credentials. Scheduled Codex jobs read their designated entry file and its linked instructions.

Claude discovers the project's [hook configuration](../.claude/settings.json). Copilot starts from the [project pointer](../.github/copilot-instructions.md). Codex starts from the [repository instructions](../AGENTS.md). Keep project values in the configuration or `project/`. Validate the configuration against the schema and enable optional capabilities only in projects that use them.
