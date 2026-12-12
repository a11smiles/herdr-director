# Releasing and adopting the shared process

This is the checklist and runbook for publishing a Director release that carries the signed shared process bundle, and for installing, rolling back and adopting it. It names no project: every example uses a throwaway directory and a throwaway key. The commands below were run in temporary directories against a copy of this repository.

## Where development happens

All development of the shared process, the maintainer harness and Director happens in this repository, and nowhere else. `~/.process` is the machine's installed deployment: it is written only by `director/bin/director-process-update` (or `scripts/install.sh`) from a verified, signed release, never edited by hand and never copied into. Nothing in this repository reads sources from `~/.process`, and no tool defaults its reports there.

The flow is always: develop and test in this repository, release through the publisher flow below, then install the released bundle into `~/.process` with `director-process-update`. If an installed file needs a change, change the repository, release, and update.

## What is signed

A release has three pieces that must stay together:

| Piece | Role |
|---|---|
| `director/.process/` | The shared process payload: a mirror of the repository's `.process/` plus `release-manifest.json`. |
| `director/process-release.sig` | An SSH signature, by the publisher, over the manifest's digest. |
| `director/process-release.allowed-signers` | The public key(s) trusted for the principal `publisher`. |

`.process/` at the repository root is the source. `director/.process/` is its byte-for-byte mirror (without `__pycache__` and `.DS_Store`) plus `release-manifest.json`. The manifest is compact, key-sorted JSON, `{"format":1,"files":{<path>:{"sha256":...,"mode":420|493}}}`; the mode is 0o755 when any execute bit is set and 0o644 otherwise.

The signature covers this event, serialised as compact JSON with sorted keys, under the SSH namespace `herdr-process-event-v1`:

    {"digest":"<sha256 of release-manifest.json>","namespace":"process-release"}

`scripts/verify-process-bundle.py`, `scripts/install.sh` and `director/bin/director-process-update` all verify that same event with `ssh-keygen -Y verify -I publisher -n herdr-process-event-v1`, then require the bundle to hold exactly the manifest's files with the declared digests and modes.

## Release checklist

Do these in order, from a clean checkout of the up-to-date default branch. Never skip a step because an earlier change "only touched docs"; if `.process/` did not change, nothing below the first item applies.

1. Change `.process/` (and its tests) on a branch. A release PR that touches `.process/` is the only kind that needs the rest of this list.
2. Run the local lanes (see `docs/testing.md`): `python3 process-development/run-tests.py --suite unit`, the retained and integration suites when the change reaches them, and `node tests/run.mjs`.
3. Mirror `.process/` into `director/.process/` (below).
4. Regenerate the manifest (below).
5. Sign the manifest digest with the installed publisher identity (below).
6. Verify: `python3 -I scripts/verify-process-bundle.py director` must print nothing and exit 0.
7. Commit the source change, the mirror, the manifest and the signature together, with explicit paths. Do not commit `__pycache__`, `*.pyc` or `.DS_Store`.
8. Open the pull request and wait for every hosted check to pass: `gh pr checks <number> --watch`. The lanes are `director`, `unit`, `retained-1` to `retained-4` and `integration` (`.github/workflows/director-tests.yml`). A failing lane is fixed with a follow-up commit, not by merging around it. If a follow-up changes `.process/`, repeat steps 3 to 6, because any byte change invalidates the manifest and signature.
9. Merge only after all lanes are green.
10. Smoke-install the merged revision in a temporary home (below) before telling anyone to update.

### Mirror

Copy the tree, keeping modes, and remove stale files by starting from an empty folder:

    rm -rf director/.process && mkdir director/.process
    (cd .process && find . -type f ! -path '*/__pycache__/*' ! -name .DS_Store) | while IFS= read -r f; do
      mkdir -p "director/.process/$(dirname "$f")"; cp -p ".process/$f" "director/.process/$f"
    done

After the manifest is added in the next step, `diff -rq -x __pycache__ .process director/.process` must report only `Only in director/.process: release-manifest.json`.

### Regenerate the manifest

The manifest is produced by the `release_snapshot` helper, `process-development/release_snapshot.py` in this repository (`entries(root)` hashes every file and rejects symlinks and special files; `manifest(files)` serialises it). Load it by path, hash the mirror (before the manifest exists), and write the result:

    python3 -I - process-development/release_snapshot.py <<'EOF'
    import sys, importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("release_snapshot", sys.argv[1])
    helper = importlib.util.module_from_spec(spec); spec.loader.exec_module(helper)
    manifest = Path("director/.process/release-manifest.json")
    manifest.unlink(missing_ok=True)          # never hash a previous manifest
    manifest.write_bytes(helper.manifest(helper.entries("director/.process")))
    EOF

The result is deterministic: regenerating from an unchanged mirror gives identical bytes, so an unexpected manifest diff means the mirror changed.

### Sign

The signed bytes are the event above. Compute it from the manifest, then sign it with the publisher's private key. The key is only ever passed to `ssh-keygen` by path; it is never read, printed, copied, logged, pasted into a PR or a chat, or committed.

    python3 -I - > "$TMPDIR/event.json" <<'EOF'
    import hashlib, json, sys
    raw = open("director/.process/release-manifest.json", "rb").read()
    sys.stdout.write(json.dumps({"namespace": "process-release", "digest": hashlib.sha256(raw).hexdigest()},
                                separators=(",", ":"), sort_keys=True))
    EOF
    ssh-keygen -Y sign -f "$PUBLISHER_KEY" -n herdr-process-event-v1 - < "$TMPDIR/event.json" > director/process-release.sig

`PUBLISHER_KEY` is the path of the installed publisher identity on the releasing machine. Its public half is the entry in `director/process-release.allowed-signers`, one line in the form `publisher <key type> <public key>`. Delete `event.json` afterwards (it is public and harmless, but it is not part of the release).

Key-handling rules:

- The private key stays on the releasing machine with owner-only permissions. It is never in a repository, a CI secret, a chat, a ticket or a log.
- Signing is a manual act by the key holder after the lanes in step 2 pass. Hosted CI only verifies; it never signs.
- Only the principal `publisher` and the namespace `herdr-process-event-v1` are used, so the key cannot be reused for any other purpose.
- Anyone reviewing a release PR can verify it without trusting the author, using the repository's own allowed-signers and `scripts/verify-process-bundle.py`.
- Use a different key for a rehearsal (below). A rehearsal key must never be added to a committed allowed-signers file.

### Verify

    python3 -I scripts/verify-process-bundle.py director

It exits 0 silently on success. On failure it exits non-zero with one of: `untrusted process release: the signature does not match release-manifest.json`, `process bundle does not match its manifest: extra [...], missing [...]`, `process bundle file differs from its manifest: <path>`, or `process bundle file has the wrong mode: <path>`. To verify a staged copy, pass the signature, allowed-signers and bundle folder as the optional arguments (`install.sh` does this internally).

### Rehearse the whole flow

Do this in a throwaway directory whenever you change the steps themselves. It uses a fresh key, so nothing here touches the publisher identity:

    work=$(mktemp -d); git archive HEAD | tar -x -C "$work"; cd "$work"
    ssh-keygen -q -t ed25519 -N '' -f "$work/rehearsal-key"
    echo "publisher $(cut -d' ' -f1,2 "$work/rehearsal-key.pub")" > director/process-release.allowed-signers
    # then: mirror, regenerate, sign with PUBLISHER_KEY="$work/rehearsal-key", verify

A single appended byte in any file under `director/.process/` makes the verify step fail with `process bundle file differs from its manifest`, which is the intended behaviour.

## Smoke install in a temporary home

`scripts/install.sh` honours `HERDR_APP_HOME`, so a full install can be exercised without touching the real profile:

    home=$(mktemp -d)
    HERDR_APP_HOME="$home/app" sh scripts/install.sh --no-check
    python3 -I scripts/verify-process-bundle.py "$home/app/director"      # the installed copy verifies on its own
    HERDR_APP_HOME="$home/app" sh scripts/install.sh --no-check | head -1 # "director/.process is already this release (verified)"

`--no-check` skips the `herdr-app check` of the mod. Omit it on a machine that has `herdr-app`, and run it for real before a release: a failed check installs nothing.

To exercise the machine-level runtime installer, point `HOME` at a temporary directory. `director-process-update` installs the verified bundle into `$HOME/.process/`, takes an exclusive lock, and prints the release digest:

    HOME=$(mktemp -d) python3 -I director/bin/director-process-update

It refuses an untrusted signature, a missing executable `bin/process` entry, and a bundle that is not the signed flat layout.

## How an install behaves, and rollback

`scripts/install.sh` installs the bundle as one unit and never file by file:

1. Verify the repository's bundle. If it fails, install nothing.
2. If the installed bundle already equals the repository's (verified, byte-identical), leave it alone.
3. Otherwise copy the bundle to `director/.process.install-new` beside the installed one and verify it there against its own signature and signers.
4. Move the installed bundle to `director/.process.install-old`, and the installed signature and allowed-signers to `*.install-old`. Swap the staged files in.
5. Verify the installed result. On success the `.install-old` copies are removed. On failure the `.install-old` copies are moved back, the previous bundle is restored, the script exits non-zero and installs nothing else.

So the `.install-old` files exist only while an install is in flight. If you find them after a crash or a power loss, the installed bundle may be half swapped: run `python3 -I scripts/verify-process-bundle.py <home>/director`. If it fails, restore by hand with `rm -rf .process && mv .process.install-old .process` and the same for the two `process-release.*.install-old` files, then verify again.

An install that succeeded is not undone by the script. To roll back to a previous release:

1. Check out the previous release's revision in a separate worktree (`git worktree add <dir> <revision>`), not by rewinding your working copy.
2. Run its `scripts/install.sh`. It verifies that revision's bundle against that revision's own signature and signers, and swaps it in with the same stage, verify and restore steps.
3. For the machine runtime, run that revision's `director/bin/director-process-update`. It restores the older managed files transactionally; an interruption is recovered on the next run (`.update-transaction` journal). A rollback never grants new review turns.

Rolling back across a key rotation needs care. `director-process-update` verifies the installed release's stored receipt using the incoming bundle's allowed-signers. An older revision whose signers file lacks the newer key cannot replace a release signed by that key (this was observed: the update is refused). Instead of installing the old revision, publish a new release that carries the old payload, signed with the current key.

## Publisher key rotation and recovery

Write this plan down, with real names and contacts, in the releasing team's private runbook before the first release. A release process whose only signing key is held by one person who may be unavailable has no recovery.

Document and keep current:

- Who holds the publisher private key, on which machine and with which access controls, and who is the named backup holder.
- Where the allowed-signers file is changed (always `director/process-release.allowed-signers`, through a reviewed pull request) and who may approve that change. Treat it as the most security-sensitive file in the repository.
- How a user is told a rotation is happening, through a channel other than the repository, so a hostile pull request that swaps the key can be recognised.
- How the new public key's fingerprint is confirmed out of band (`ssh-keygen -lf <public key file>` on both ends).

Planned rotation:

1. Generate the new key on the new holder's machine. It never leaves that machine.
2. In a reviewed PR, add the new public key as a second `publisher` line in `director/process-release.allowed-signers`, keeping the old line. Publish a release signed by the old key. Everyone updates.
3. Publish a release signed by the new key. With both lines present, `verify-process-bundle.py`, `install.sh` and `director-process-update` all accept it, and the machine runtime can still read the previous release's receipt.
4. After every installation you care about is past that release, remove the old line in another reviewed PR and publish a release signed by the new key alone.

Do not shortcut step 2. Rehearsing it showed that a release signed by a new key whose allowed-signers file lists only that new key verifies fine on its own but is refused by `director-process-update` on a machine that has the previous release installed (`untrusted event signature`), because the installed release's receipt cannot be checked.

Compromise or loss of the key:

1. Stop publishing. Tell users through the out-of-band channel to stop updating.
2. Generate a new key. Land a PR that replaces the allowed-signers line, reviewed by someone other than the key holder, and confirm the fingerprint out of band.
3. Machines that already hold a release signed by the lost key need that key in their incoming signers to update (see above). If the old key is compromised, do not trust it again. Decide per machine, with the project owners, how to move it to a release signed by the new key: back up `~/.process/` first, because it holds journals and receipts that a reinstall must not lose.
4. Audit the releases signed since the suspected compromise by comparing each one's manifest to its reviewed source.

## Adopting or updating the shared process in a project

The process is installed once per machine and used by any number of projects; nothing in the bundle names a project.

1. Install or update the machine runtime from the Director release: Agent Instructions, Update in Director, or `director/bin/director-process-update`. It verifies the publisher signature, file digests, modes and layout, installs transactionally under `~/.process/`, and preserves user state. It does not edit any project.
2. Each project keeps its own configuration in its `.process/project.json` (repository identity, tracker settings, overrides) and its own public journal signer in `.process/journal.allowed-signers`. The shared bundle supplies defaults only; project values replace shared lists.
3. Register a checkout once with `process register --project <checkout>`. Registration starts with dispatch and the train paused. After an update every project on the machine uses the updated `~/.process/bin/process`; check the release notes for any project setting that changed before re-registering.
4. For hosted validation, a project copies the bundled `templates/trusted-train.yml` and the matching `scripts/` helpers named in `.process/guide/installation.md` from the same signed bundle, all four from the same release.
5. Project-specific rules belong in the project, never in the shared bundle. A shared file that has to mention a project is a bug in the shared process.

To update an adopted project, update the machine runtime (step 1), then run the project's own checks. To go back, use the rollback steps above.

## Will `start` work on this machine?

`process doctor --project <checkout>` (exit status 0 when it will) checks, for the project and machine, that the project file is valid, `hc`, `herdr-app`, `gh`, `git`, `ssh-keygen` and `docker` are on `PATH`, `gh` is signed in, the `director-start` helper is installed, the project has a private broker registration with an immutable worker image, registered signing and installed-Herdr capabilities that exist, a private signing key, a journal remote, and no delivery switch deliberately switched off. Each problem is printed with the command that fixes it. It is read-only and can be run repeatedly.
