# Train provenance check

The procedure the two train loops follow: the loop that builds the draft train
pull request, and the loop that merges the train. Each loop's prompt points to
this file. The loop that reviews single pull requests follows the reviewer
role's Provenance entry in [reviewer.md](../roles/reviewer.md) instead.

Set `kit=/run/process-kit` in the managed worker or `kit="$HOME/.process"` on the host.
The check is the provenance skill, run on the train pull request. It runs
`"$kit/scripts/provenance-check" --pr <n>` and, only when
`PROVENANCE_LLM_URL` is set and the script exists,
`"$kit/scripts/provenance-locate" --pr <n>`; otherwise it writes `NOT-RUN`.
The checks don't change what a train needs in order to merge beyond the wait
in rule 3.

## Rules

1. **When the build loop runs it.** After each edit of the draft train pull
   request's description, on that description.
2. **Correct a FAILED claim in the description.** The broker records the
   assessment against the assigned train build or promotion stage. After a
   correction it checks the updated description and grants another reviewer
   delivery only if that stage has budget remaining. Each stage allows at
   most five deliveries. At exhaustion, keep the evidence and route the
   recorded limit to reconciliation. The train waits for verified provenance.
3. **When the merge loop runs it.** After the description is set and before
   the train merges. The merge waits until no claim fails.
4. **Each UNVERIFIABLE claim is hand-checked** as the reviewer role's
   Provenance entry says, and its outcome is recorded.
5. **The description gains a `### Provenance check` section** holding:
   - the final summary line (`<v> verified, <f> failed, <u> unverifiable`);
   - each UNVERIFIABLE claim's line, with its hand-check outcome;
   - the run's UTC start and end.

## Sources

- #2351 criterion 3; the product owner, received by 16:45:53 EST on 2026-11-20:
  "checking provenance, validation of implementation, QA, etc. require agents
  (not scripts)". The train procedure is the product owner's #2107 process;
  this file adds only the provenance step.
