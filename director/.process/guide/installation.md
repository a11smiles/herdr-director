# Release installation

From a project checkout or any directory inside it, run `process inspect --project .`
to print the selected Git root, repository slug and default branch. The process
reads `.process/project.json` at that Git root. The same command works when the
kit is embedded in a checkout or installed once for several projects.

The owning host can persist an authorized instruction using `process record-direction --project <checkout>`. Supply JSON on standard input with `instruction` (exact wording), `source` (the original decision reference), `scope` (either `"project"` or an object with `issue` and the exact `action`), and `supersedes` (null or the current instruction ID being replaced). The command returns the verified record and its ID. Retries with the same input return that record. The worker and Director mailboxes provide no authoring capability for this host operation.

Set project-specific assignments in `.process/project.json` under `stageTargets`. Each entry can set `harness`, `model`, or both. Harness names are `claude`, `codex`, and `copilot`. Model names must be supported by the selected adapter and its registered provider. For example:

```json
{
  "stageTargets": {
    "director": {"harness": "claude"},
    "development": {"harness": "copilot"},
    "security": {"harness": "codex", "model": "gpt-6.2-sol"},
    "train-provenance": {"harness": "claude"},
    "promotion-provenance": {"harness": "codex", "model": "gpt-6.2-astra"}
  }
}
```

The other assignment names are `refinement`, `plan`, `conformance`, `qa`, `completion`, `backlog-filing`, `question-sweep`, `coaching`, `iteration-conflict-review`, `requirement-review`, `prior-work-review`, `delivery-review`, `principal-review`, and `governor`. The two provenance stages inherit the delivery reviewer unless overridden. Project selections take precedence over machine defaults. Re-register after changing project assignments, then restart the project broker to load the refreshed registration for new work. Security reviews still require an independent model.

For a hosted model, the registered harness uses its existing login on the controller. Its project commands run in the assigned network-disconnected container. The broker mounts the scoped checkout, grant, and outbox there. The hosted worker submits the same signed receipts as a local worker. A registered local inference target uses its action-scoped model server. Verify the selected model through the project's registered launch before activating delivery.

The optional Herdr `question-sweep` schedule collects Questions marked Answered while the project's Director runs. Its Business Analyst uses the registered dispatch settings. For a newly registered project, the first authenticated Director start activates its pending dispatch, train, and session-timer settings. An explicit false switch stays disabled. A project-wide dispatch hold suspends automations. An existing all-paused legacy registration can adopt first-start activation with `process register --project <checkout> --enable-on-start`.

The optional `progress` job uses the same session-timer switch. Open the run under Herdr Automations to read the current iteration's Not Ready tasks, Needs Review items, ten recent open issues and recorded worker timing. Waiting time runs from reservation to acknowledgment. Acknowledged time runs from acknowledgment to settlement or the observation. Both durations are clipped to the report hour. A missing timestamp appears as null. An unavailable tracker read leaves the slot available for retry.

When the project's optional stall watchdog is enabled, the broker maintains one signed deadline. Each check observes the owning Herdr terminal and records a digest of its visible screen. An unchanged observation lasting `stallMinutes` appears in the Director's recovery brief. Failed observations are recorded as unverified. The watchdog restores an overdue chain at the next whole minute after two missed check intervals. Replaying a watchdog slot returns the existing result.

Register a checkout once with `process register --project <checkout>`. Its broker profile lives at `~/.process/broker-profile.json`. Herdr writes its inference endpoint catalog to `~/.process/machine.json` when you select **Share endpoints with agents**. On the first registration after an upgrade, a broker profile at the previous default is copied to the new path with owner-only permissions. A second clone on that machine reuses the same project broker. Registration starts with dispatch and the train paused. The signed journal lives on the project's `process-state` ref. Moving an existing journal to another machine uses its signed owner handoff.

The owner-private machine profile supplies the machine name, installed Herdr directory, immutable worker image, existing allowed-signers file, journal signing key, Director signing key, Governor signing key, Director launch settings and registered harnesses. Their JSON keys are `machine`, `installedHerdr`, `workerImage`, `allowedSigners`, `signingKey`, `directorSigningKey`, `governorSigningKey`, `director` and `harnesses`. Each harness entry contains its registered worker settings. An optional `stageTargets.development.harness` selects Claude, Codex or Copilot on that machine. Project-specific security and reviewer settings come from the project's configuration.

A worker has no network, so a tool a project's own checks call must be inside the worker image. `scripts/worker-image.py build --project <checkout> --base <worker image>` adds them and prints the new image ID to register. The project declares them in `.process/project.json` as `"workerTools": {"terraform": {"versions": ["1.11.0", "1.15.1"]}}`. Without that declaration they are read from the repository: the Terraform versions its workflows set up, the oldest its modules allow, and the providers its lock files pin. The build verifies each download against its published checksum and runs a preflight inside the new image under a worker's restrictions: every version answers, and every locked folder initialises and validates with no network. A failed preflight fails the build. `scripts/worker-image.py check --project <checkout> --image <worker image>` exits 1 when the image was built for a different list, which is when it is built again.

The machine profile's optional `projectMatrixExecutors` object selects the executor by repository slug. A macOS entry uses `{"kind":"macos","image":"sha256:<digest>"}`. Other projects use the configured machine default. Without a native selection, the project uses its regular container worker.

For a project registered with a macOS matrix executor, the existing Mac runs the captured checks under its normal test-suite slot limit. On first use, the broker reads the offline dependencies from the registered image into private project storage. Subsequent runs reuse the installation for that image digest. Each job receives its own writable workspace and home. The project checkout, personal home and Docker socket stay outside the native job.

For a GitHub Project owned by a personal account, set `tracker.ownerType` to `User`. Set `tracker.statuses` to `{}` to select the shared board rules, role duties, requirement sizing and coverage checks. The board owner defaults to the repository owner. For a board with different capitalization, supply the exact spelling in `tracker.statuses.names`, for example `{"In Progress":"In progress"}`. Add local duties or optional roles in `owners`. Projects with custom status rules can provide their complete ordered list of statuses and their role assignments.

Store the project's public journal signer in `.process/journal.allowed-signers` on its default branch. Each OpenSSH allowed-signers entry contains the principal `process-journal`, key type and public key. Hosted train validation reads the signer at the pinned default-branch commit. The private signing key stays in the machine profile.

The machine installation supplies shared settings in `~/.process/config.json`. A project's `.process/project.json` contains its repository identity, project-specific configuration and overrides. The broker merges objects by key. A project list replaces the shared list. Projects inherit the standard status writer, task starter and plan reader. Configure a promotion time override in `train.promotions` and its time zone in `train.timeZone`. The scheduler reads those values directly. Set other job timing overrides under `schedules.jobs`.

On GitHub, registration establishes two rulesets for `refs/heads/process-state`. **Herdr process journal** prevents deletion and force pushes by every actor. **Herdr process journal writer** restricts fast-forward updates to deploy keys. In every Director project, a repository administrator can authorize a second journal writer by granting a writable deploy key. Registration enrolls the broker's own key and records the current writable key fingerprints and both ruleset revisions in the signed journal. The registering account needs permission to manage deploy keys and rulesets. The broker keeps its private key in its private journal cache. Hosted validation checks the effective rules against the signed record using the workflow's read-only token. A writer still needs a trusted journal signature for its entries to pass validation.

The project's hosted installation uses the bundle's `templates/trusted-train.yml` at `.github/workflows/trusted-train.yml`. Place the matching bundled `scripts/pr-metadata.py`, `scripts/train_project.py` and `scripts/agent_logs.py` together under `.github/process-validator/` on the project's default branch. These copies let a hosted runner validate the train independently of the machine running Herdr. Update all four files from the same signed bundle. The workflow checks out the event's exact base commit, reads the train as data and emits a receipt bound to its PR, base, head and description digest. Promotion waits for that successful receipt.

Develop shared sources in the Director repository under `.process/`. Publish the signed process bundle together with the Director mod. Agent Instructions → Update on the target machine installs the bundled runtime directly under `~/.process/`. Every project uses `~/.process/bin/process` with its own configuration and credentials. The public release excludes project journals, personal settings, vetting homes and audit records.

An update verifies the publisher, declared files, file modes, digests and compatible format. Stage on the same filesystem, activate the verified immutable release, and read back each managed harness instruction block. Preserve the previous release and user state on interruption. A rollback never grants new review turns.

Before publishing Director changes, assemble them on the current Director source revision and run its complete `node tests/run.mjs` suite. For an existing installation, stage a private copy of the installed mod. Compare each affected file against its upstream base. Apply the process change with a three-way merge wherever the installed file has local edits. A conflict requires reconciliation in staging before installation. Preserve the installed views, themes, layouts and unrelated scripts. Run `herdr-app check`, the Director render suite and the changed Agent Instructions interaction against the staged result.
For a standing instruction that stops worker dispatch, include `"effect":"hold-dispatch"` when recording the owner's direction. Use project scope to hold all new worker launches or use an issue number and the exact stage name to hold that stage. The reservation and the final send both enforce the hold. Record its release with the same scope, the original instruction ID in `supersedes`, the source of the release, and no hold effect. A context clear keeps the original and the release in order.

## Request an independent pull request assessment

For an existing Task PR, run `process review-task-pr --project <checkout> --issue <task> --pr <pr> --head <full-head-sha> --base <full-base-sha>`. Reference the open Task in the PR description. Both commits must carry the registered project signer. The broker gives its independent security worker the Task, full patch, and read-only checkout. It publishes the signed assessment for those revisions. An identical request returns the prior receipt. The Director can stay stopped throughout the review.

Use `~/.process/bin/process review-onboarding --project <checkout> --pr <number> --head <full-commit>` on the operator's host. The PR must introduce the registered journal signer and contain the two project configuration files. The broker gives its registered hosted security harness a read-only copy of the exact commit. This runs independently of Director startup and task intake. A repeated request publishes or returns the existing signed result. A different head requires its own review.
