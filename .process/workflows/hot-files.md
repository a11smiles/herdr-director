# Hot files

A hot file is one that many tasks touch, so two sessions editing it at once
would conflict, such as a shared contract, a package manifest or a migration.
Each hot file has one owner at a time and is edited in turn. The project lists its hot files, as repository-relative paths,
in `project.json`'s optional `hotFiles` key. A project without that key has no
hot files: skip this workflow, and `scripts/hot-files` does nothing.

## The claim list

`scripts/hot-files` keeps one claim list for the whole repository, in the main
repository's `.git` folder, so every worktree and every session sees the same
claims. Each claim records the file, the task, the claiming worktree's branch
and the session.

Git paths are decoded without translating CR or CRLF, then only Git's final
LF is removed, so a directory's configuration is read from that exact path.
The recorded branch comes from the full `refs/heads/` reference; a tag with
the same name does not change the branch's identity or release its live claim.

| Command | What it does |
| --- | --- |
| `hot-files claim <file> --task <number> --session <name>` | Claims a hot file for the task; run it in the task's own worktree |
| `hot-files release <file> --task <number>` | Frees the task's claim |
| `hot-files list` | Prints every claim: file, task, branch and session |

Exit codes: 0 done (or no `hotFiles` key); 1 refused, naming the holder; 2 bad
arguments, a claim on a file outside `hotFiles`, not in a git worktree, a claim
from a detached HEAD or from a branch whose name holds a control character, a
`project.json` or claim file that can't be read, isn't a regular file or has
the wrong shape, a lock file that can't be opened or isn't a regular file
(including a link, and a read-only `.git` folder, for `list` too), or a claim
file that can't be written. A task number has one to nine digits; a session
name has no spaces or control characters.

## When to claim

- Claim each hot file in a task's write scope before the task's first edit to
  it, and before the brief that assigns it goes out.
- A refused claim names the task, branch and session that hold the file. Don't
  edit the file: queue the task behind the holder, or ask the holder's owner to
  release it.
- The holding task may claim its file again, for example from a new session;
  the claim then records the new branch and session.

## When to release

- Release each claim when the task no longer edits the file: when its branch
  merges, or when the task is reassigned, abandoned or rescoped without it.
- Only the holding task may release its claim; a release by another task is
  refused, naming the holder. The holder may still release a file that has
  since left `hotFiles`.
- A claim is stale when its task is done: its branch no longer exists in the
  repository, or is merged by a merge commit into origin's default branch
  (`origin/HEAD`, as last fetched). A new branch with no commits of its own
  isn't merged. The next claim on that file takes a stale claim over and
  prints the old holder, so that holder's owner can check the task.
