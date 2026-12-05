# QA heavy-run admission

`heavyRuns.slots` is the total machine capacity, including exactly one QA
reservation. The default is three: two development slots and one QA slot.
Configured totals may be any integer of at least two; `reviewerSlots`, if present,
must be one. The pinned machine policy supplies the effective capacity, so a
total of four provides three development slots and one QA reservation. The legacy
`reviewerEnv` object is accepted as configuration data and grants no admission.

Run matrix rows with `qa-matrix.sh <pr number>`. Its native supervisor launches
an isolated matrix process. The lock verifies the broker, interpreter, complete
arguments, bounded parent chain, process lifetimes, and matching matrix source
between the initiating checkout and the checked-out PR. A different issuer
implementation fails explicitly. Environment variables, a copied descriptor,
or an arbitrary descendant cannot claim QA admission.

The first QA row uses `reviewer-1` and bypasses development load ceilings.
Concurrent QA uses the next free development slot before a waiting developer.
Running work is never preempted. A QA-intent flock is held while QA waits; a
short admission mutex makes each allocation atomic. Neither a partial load
allocation nor the admission mutex is retained while waiting.

A developer `--load` run reserves all development slots together. The configured
wrapper verifies and inherits every outer descriptor, without taking a second
pool. Its workload keeps those slots held even if the wrapper is killed. The
QA reservation remains usable while the load run is active. Direct wrapper
calls without authentic outer proof retain their existing admission behavior.
The inherited collection must match the authenticated issuer's parsed load
invocation, QA role, and pinned policy. A workload cannot omit a slot by editing
its writable holder record; an allocation or policy mismatch fails closed.

QA logs an explicit `waited 0.0 s` when it starts immediately. Other measured
waits remain waiting time, separate from working time. Synthetic coverage is in
`tests/run_qa_slots.py`; it uses file barriers and isolated lock directories,
without real CPU saturation or product services.
