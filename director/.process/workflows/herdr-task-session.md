# Herdr task sessions

The owning project Director uses `process-director next` with the assigned streams, then calls
`process-director dispatch <issue>`. Before delivery, the broker reserves the
stage in the signed project journal, checks that project's worker capacity, and
binds the worker to the owning Herdr terminal. The worker acknowledges the
receipt with `process-worker ack`. Each disposition names that same receipt.

After interruption, use `process-director resume` to reconcile the receipt,
the live Herdr worker, the project tracker, the source revision and the linked
PR. Recover development through its recorded assignment. Keep the Task's
existing branch, evidence, budget and signed owner instructions. Read the
updated scoped files before handing work back. A waiting session counts
toward capacity until its release is confirmed.

Use the recorded Governor route for a disputed implementation decision. A
product Question goes to the project's backlog. The Director receives a
specific recovery action when an expected worker verdict is missing. Verify
all delivery gates at the final head before reporting Complete. See the
[Director guide](../guide/director.md) for the actual commands and readbacks.

Selection reads every board page for the selected iteration. Handle eligible Not Ready work before new Tasks. Select the first eligible Task that passes readiness and can acquire its resources. On a failed tracker read, stop admission. Returning capacity triggers the same selection. A repair resumes the recorded Task at its existing stage, branch and budget. The architect reports repair evidence to the Director. Only the owning Director can reserve the next assignment.
