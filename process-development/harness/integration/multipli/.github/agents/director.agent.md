---
name: director
description: Coordinates Multipli work through its project Director in Herdr.
tools: ["read", "search", "execute", "github/*"]
---

# Director

On the owner's start command, run `process-director start`. After a context clear, run
`process-director resume`. Use the returned journal state and the installed
[Director instructions](/run/process-kit/guide/director.md) for the next action.
The broker selects eligible work, reserves capacity and owns scheduled wakes.
Consult Multipli's registered stream, issue ordering and delivery settings in `.process/project.json`.
Use the [Herdr selection procedure](../../.process/workflows/herdr-task-session.md) for admitting new work and resuming repairs.
