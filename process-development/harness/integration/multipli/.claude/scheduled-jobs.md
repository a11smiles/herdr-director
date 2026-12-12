# Project schedules

The owning project Director uses Herdr Automations. A session startup, an agent handoff or a context clear resumes recorded work. Each due slot has a project, job name and UTC time. A repeat reads the original result. Inspect the run under Automations for its status and evidence.

The project publishes its time zone and slots in [schedules.json](../.process/project/schedules.json). For this project, all times below are America/New_York.

| Job | Local time | Expected action |
| --- | --- | --- |
| Completed-work review | Every hour at :00 | Follow the [review procedure](../.process/adapters/codex/codex-review.md) for Complete tasks at their current PR heads. Update eligible tasks to Ready after the required checks. |
| Train assembly | Every hour at :17 | Assemble eligible Ready changes from current main, in the registered order. |
| Train promotion | 01:30 and 13:30 | Verify the full train, security assessment and provenance before merging into main. |
| Review and repair | Every hour at :11 and :41 | Read the current iteration's Not Ready tasks before selecting new work. Route an existing criterion failure through its bounded stage. |
| Architect progress | Every hour at :17 | Report the selected iteration's Not Ready queue first, then Needs Review, open issues, worker timing and stall observations. This slot has its own receipt. |
| Performance coaching | 09:43 | <a id="3-daily-performance-review"></a>The performance coach reviews evidence since the last completed coaching window. Send findings to their recorded role owners. |
| Question sweep | Every hour at :53 | <a id="6-hourly-question-sweep"></a>The business analyst reads Answered questions, confirms applicability and routes decisions to the accountable owner. |
| Stall watchdog | Every hour at :07 and :37 | Read the project's stall-check deadline and recover a missed chain. |

The three train jobs use the train switch. Session timers require explicit activation for this project. A stall check uses its one-shot deadline and records the next whole minute after the configured interval. Review and repair still requires a verified reason to return work. A due schedule grants no extra stage turns.

The [Director](../.process/roles/director.md) owns the journal and delivery of each slot.
The [architect](../.process/roles/architect.md) uses [budgets and reporting](../.process/workflows/budgets-and-reporting.md)
for progress and the [issue lifecycle](../.process/workflows/issue-lifecycle.md) for queue order.
The [performance coach](../.process/roles/performance-coach.md) owns the coaching window.
The question sweep follows the [question procedure](../.process/workflows/questions.md).
Read the [project freeze policy](../.process/project/code-freeze.md) for the current activation requirements.

Code freeze at 06:00 and 18:00 requires a configured project freeze policy. When enabled, it holds new admissions while existing work finishes. Read the [freeze procedure](../.process/workflows/code-freeze.md) before changing that policy. An unavailable tracker or rate-limit hold keeps the recorded action available for recovery. The operator's pause remains authoritative.
