# Reading project history

## Coaching records

The retained entries in `.coaching/CHANGELOG.md` refer to file names in use at the time. From the project checkout, read a cited file as it stood at the migration baseline with the following command. Substitute its project-relative path for `<path>`.

```sh
git show '3080e9df5a8a884809bccf546a71262215c46203:<path>'
```

## SQL-pair archive

Run this command from the project repository root to read the original #2198 CLI-volume probe source without writing to the checkout.

```sh
tar -xzOf .process-records/sql-pair/evidence/2198/2198-cli-volume-red-source.tar.gz .process/project/sql_pair.py
```

The source on stdout has SHA-256 `954d2d64b1a9dcb4a474e6f66ea683b0da528e6dce227b54596838d65b6e6ce8`. The archive path follows the repository move. Its final argument names the member recorded when the archive was created.

## Architecture decisions

The [repository structure](../../wiki/decisions/ADR-0001-Repository-Structure.md) and [reusable process kit](../../wiki/decisions/ADR-0015-Reusable-Process-Kit.md) records each identify their current decision. Follow its project paths in the adopted checkout. For a path cited in their implementation history, the `git show` command above retrieves its migration-baseline contents.

## PR #2126 exemption replay

The paths cited in the [archived PR](../../.claude/scripts/tests/fixtures/pr-2126-archived.json) refer to its recorded head. From the repository root, substitute the cited path to read the file that the reviewer saw.

```sh
git show '63f453082d51474708e23f2e8bf0c0d2b589872d:<path>'
```

The later recorded comment uses the recorder and skill present at `bb0b67a3a79fe7f5240def8b4b42433fd86bca9f`.
Its “Earlier text” link points to the comment at `2ee5580c8981ab6b5cdee26bb2844da7e5656eff`.

## SQL pair recovery evidence for #2201

The source-fix and publication receipts record the files at `e0e583796e816ff956b134eaa85233bebd8723ec`. The quality receipt records `01c1ffbf6104b681d1e1eae4d216a50debf8d569`. To reproduce a file digest, run `git show '<revision>:<path>' | shasum -a 256` in the project checkout. The portability receipt describes an earlier working tree and retains its original digests.
