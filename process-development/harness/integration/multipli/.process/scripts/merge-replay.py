"""merge-replay: replay the merges that landed on the default branch since a base, in the order they landed, in a scratch
repository under $TMPDIR, and report every applied merge and every skipped input with its reason. It changes no branch.
The train uses it instead of merging each recorded PR head again: a PR that an earlier train already put in main is
skipped, never reported as included (#2305). queue-sim is the other replay: it checks OPEN PRs for conflicts, before they
merge; this one never applies an open PR: it refuses one, because an open PR has no merge commit on main.

Usage: merge-replay --base <ref> [--main <ref>] [<input>...]
  --base  the commit the replay starts from (the train's base).
  --main  the branch whose merges are replayed; default repository.defaultBranch in .process/project.json, else `main`.
  input   a PR number (`2126` or `#2126`; all digits means a PR) or a commit SHA, full or abbreviated. With no input,
          every first-parent merge on main after the base is an input.

Rules (an input gets exactly one of them):
  applied      a PR merge (`Merge pull request #N ...`) on main's first-parent line after the base, applied once onto the
               scratch repository, which starts at the base, in the order the merges landed on main (first-parent order),
               whatever the order of the inputs. It is applied as its change from its first parent, so an edit or a
               conflict resolution that only the merge commit holds is applied too. A train merge (a PR merge whose branch
               is `train/...`) is one entry; every PR head it contains is listed beneath it as `contains <sha> #<n>`,
               oldest first, the heads that fast-forwarded onto the train (so have no merge commit) included, one for each
               PR the train took, and `#?` when no PR has that head.
  skipped, with one reason:
  `already in base` the commit is reachable from the base. This is the false positive of #2347 and #2247: a head that an
                    earlier train promoted merges as `Already up to date.`, and is not an included PR.
  `contained in #<n>` the input came into main inside the PR merge #<n>: a commit given by its SHA, a PR merge that is on
                    main only through a train merge's second parent (it is not on main's first-parent line), or, for a PR
                    given by number, the `Merge commit '<sha>' into train/...` merge the code host reports as its merge
                    commit (a train's first PR fast-forwards and the host names the next child merge for it). Merge #<n>
                    is applied in its place, once, whether or not it is also an input.
  `main into train` a merge commit that is not a PR merge and whose second parent is on main's first-parent line, such as
                    `Merge branch 'main' into train/x`: it brings nothing new, its contents landed through PR merges.
  `not a PR merge`  any other merge commit, such as a `Merge commit '<sha>' into train/...` child reached by its SHA: it
                    applies nothing by itself; its content is applied through the train merge that contains it.
  `duplicate`       the same merge named twice, as a number and as a SHA.
  refused (exit 2, one line on stderr naming the input, nothing on stdout): a SHA that git doesn't know or that isn't on
  main; a PR number the code host doesn't know; a PR number with no merge commit on main, whatever its state: a MERGED PR
  with no merge commit or whose merge commit isn't on main, an OPEN PR or a CLOSED PR (even one whose head is on main, and
  even when the host reports a merge commit on main for it); a PR in a state other than OPEN, CLOSED or MERGED; an unknown --base; a merge whose change doesn't apply; a code host or git
  failure. The report is printed only when the whole replay succeeded, so a refusal prints nothing on stdout.

Output: a header `merge-replay: base <sha>, main <sha>`, then `applied <k>. <merge sha> #<pr>` lines in order (each
train's `  contains <sha> #<n>` lines under it), then one `skipped <input> <reason>` line per skipped input in input order
(an input is `#<n>` for a PR and the full SHA for a commit), `landed: #<n> ...` (or `landed: none`), `summary: <a>
applied, <s> skipped` and `tree <sha>`, the tree of the scratch repository's final commit. The `landed:` line, from
`landed_prs`, is what landed on main since the base: the PR of each applied merge and each PR listed under it as
contained, never a skipped input. A train child whose head is already on the train merge's first parent is not listed.
It is never the new train's Included PRs.

Exit codes: 0 the replay ran; 2 bad arguments, a refusal, or a gh or git failure, with one line on stderr.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
_SPEC = importlib.util.spec_from_file_location("queue_sim", os.path.join(HERE, "queue-sim.py"))
qs = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(qs)
Failure = qs.Failure

USAGE = "usage: merge-replay --base <ref> [--main <ref>] [<PR number or SHA>...]"
PR_MERGE = re.compile(r"Merge pull request #(\d+) ")
TRAIN_MERGE = re.compile(r"^Merge (?:commit '([0-9a-f]{40})'|(?:remote-tracking )?branch '[^']*') into train/")


def parse(argv):
    """(base, main or None, inputs); a missing --base, a --main with no or an empty value, or an unknown option exits 2."""
    base = main = None
    inputs = []
    arguments = iter(argv)
    for argument in arguments:
        if argument == "--base":
            base = next(arguments, None)
        elif argument == "--main":
            main = next(arguments, None)
            if not main:
                raise Failure(USAGE)
        elif argument.startswith("-"):
            raise Failure(USAGE)
        else:
            inputs.append(argument)
    if not base:
        raise Failure(USAGE)
    return base, main, inputs


def default_main(root):
    path = os.path.join(root, ".process", "project.json")
    return (qs.load_project(root).get("defaultBranch") if os.path.isfile(path) else None) or "main"


def pr_number(subject):
    match = PR_MERGE.match(subject)
    return int(match.group(1)) if match else None


def commit_of(root, name):
    """The full SHA of a commit, or None when git doesn't know it."""
    result = qs.git(root, "rev-parse", "--verify", "--quiet", name + "^{commit}", codes=(0, 1))
    return result.stdout.strip() if result.returncode == 0 else None


class History(object):
    """What the checkout says about the base and main: the merges that landed after the base and main's first-parent
    line."""

    def __init__(self, root, base, main):
        self.root, self.base, self.main = root, base, main
        self.landed = self.lines("rev-list", "--first-parent", "--reverse", "%s..%s" % (base, main))
        self.main_line = set(self.lines("rev-list", "--first-parent", main))

    def lines(self, *args):
        return qs.git(self.root, *args).stdout.split()

    def commit(self, name):
        return commit_of(self.root, name)

    def is_ancestor(self, older, newer):
        return qs.git(self.root, "merge-base", "--is-ancestor", older, newer, codes=(0, 1)).returncode == 0

    def parents(self, commit):
        return self.lines("rev-list", "--parents", "-n", "1", commit)[1:]

    def subject(self, commit):
        return qs.git(self.root, "log", "-1", "--format=%s", commit).stdout.strip()

    def landing(self, commit):
        """The first merge on main's line after the base that holds the commit, or None."""
        return next((merge for merge in self.landed if self.is_ancestor(commit, merge)), None)


def contained_in(history, commit):
    """`contained in #<n>` when a PR merge that landed after the base brought the commit in, else `not a PR merge`."""
    landing = history.landing(commit)
    number = pr_number(history.subject(landing)) if landing else None
    return "contained in #%d" % number if number else "not a PR merge"


def classify(history, commit, by_pr=False):
    """The reason to skip the commit, or None when it is applied. by_pr: the commit is a PR's own (the code host's
    merge commit), so a train's child merge is contained in the train merge, not a stray merge."""
    if history.is_ancestor(commit, history.base):
        return "already in base"
    parents = history.parents(commit)
    if len(parents) < 2:
        return contained_in(history, commit)
    if pr_number(history.subject(commit)):
        return None if commit in history.main_line else contained_in(history, commit)
    if parents[1] in history.main_line:
        return "main into train"
    return contained_in(history, commit) if by_pr else "not a PR merge"


def gh_json(root, argv, what):
    result = subprocess.run(["gh"] + argv, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=True)
    if result.returncode != 0:
        raise Failure("cannot resolve %s: %s" % (what, (result.stderr.strip().splitlines() or ["gh failed"])[-1]))
    try:
        return json.loads(result.stdout)
    except ValueError as error:
        raise Failure("cannot resolve %s: gh output is not JSON: %s" % (what, error))


def resolve_pr(history, number):
    """The merge commit on main of PR <number>. A PR with no merge commit on main is refused, whatever its state: an OPEN
    or CLOSED PR has none, and a CLOSED PR's head being on main doesn't give it one."""
    label = "#%d" % number
    data = gh_json(history.root, ["pr", "view", str(number), "--json", "number,state,mergeCommit"], label)
    state = data.get("state")
    if state not in ("OPEN", "CLOSED", "MERGED"):
        raise Failure("cannot resolve %s: its state is %r" % (label, state))
    oid = (data.get("mergeCommit") or {}).get("oid")
    if not oid:
        raise Failure("cannot resolve %s: it is %s and has no merge commit on main" % (label, state.lower()))
    if state != "MERGED":
        raise Failure("cannot resolve %s: it is %s, not merged" % (label, state.lower()))
    commit = history.commit(oid)
    if not commit or not history.is_ancestor(commit, history.main):
        raise Failure("cannot resolve %s: its merge commit %s is not on main" % (label, oid))
    return commit


def resolve_commit(history, name):
    commit = history.commit(name)
    if not commit:
        raise Failure("cannot resolve %s: git doesn't know this commit" % name)
    if not history.is_ancestor(commit, history.main):
        raise Failure("cannot resolve %s: it is not on main" % name)
    return commit


def resolve(history, name):
    """(label, commit on main) of one input."""
    match = re.fullmatch(r"#?([0-9]+)", name)
    if match:
        return "#%d" % int(match.group(1)), resolve_pr(history, int(match.group(1)))
    commit = resolve_commit(history, name)
    return commit, commit


def decide(history, names):
    """[(label, commit, skip reason or None)] for the inputs, in input order: each commit that classify leaves to apply
    is applied once, and a repeat is a duplicate."""
    entries, seen = [], set()
    for label, commit in (resolve(history, name) for name in names):
        reason = classify(history, commit, label.startswith("#"))
        if not reason and label.startswith("#") and pr_number(history.subject(commit)) != int(label[1:]):
            # a source PR of a train whose host-reported merge commit is the landing merge: contained in the train PR
            reason = "contained in #%d" % pr_number(history.subject(commit))
        if not reason:
            reason = "duplicate" if commit in seen else None
            seen.add(commit)
        entries.append((label, commit, reason))
    return entries


def to_apply(history, entries):
    """[(label, commit)] to apply, in the order the merges landed on main: each input classify left to apply, and the PR
    merge that brought in each contained input (once, however many inputs it holds, and when it is also an input)."""
    found = {commit: label for label, commit, reason in entries if not reason}
    for label, commit, reason in entries:
        if reason and reason.startswith("contained in #"):
            found.setdefault(history.landing(commit), "#" + reason.rsplit("#", 1)[1])
    return sorted(((label, commit) for commit, label in found.items()), key=lambda entry: position(history, entry[1]))


def position(history, commit):
    landing = history.landing(commit)
    return history.landed.index(landing) if landing else -1


def contained(history, commit):
    """[(head sha, PR number text)] of the PR heads a train merge holds, oldest first. The train's first-parent history
    after main's head is its heads that fast-forwarded (a run of plain commits, with no merge commit of their own), each
    `Merge commit '<sha>' into train/...` merge, which names the head it brought in, and the syncs with main, which name
    none and end a run. A run's last commit is a PR's head, and so is any earlier commit of the run that a PR has as
    its head, which finds every PR of a stack that fast-forwarded in turn."""
    subject, parents = history.subject(commit), history.parents(commit)
    if not re.match(r"Merge pull request #[0-9]+ from \S*train/", subject) or len(parents) < 2:
        return []
    rows = qs.git(history.root, "log", "--first-parent", "--reverse", "--format=%H|%P|%s",
                  "%s..%s" % (parents[0], parents[1])).stdout.splitlines()
    train = str(pr_number(subject))  # a source PR sharing a head with the train PR is not the train PR
    heads, run = [], []
    for row in rows:
        sha, parent_text, text = row.split("|", 2)
        marker = TRAIN_MERGE.search(text) if len(parent_text.split()) > 1 else None
        if not marker:
            run.append((sha, text))
            continue
        heads += run_heads(history.root, run, train)
        run = []
        if marker.group(1) and not history.is_ancestor(marker.group(1), parents[0]):  # not already on main
            heads.append((marker.group(1), None))
    heads += run_heads(history.root, run, train)
    return [(head, number or head_pr(history.root, head, train) or "?") for head, number in heads]


def run_heads(root, run, train):
    """[(head sha, PR number or None)] of a run of commits that fast-forwarded onto a train, oldest first."""
    heads = []
    for sha, text in run[:-1]:
        number = pr_number(text) or head_pr(root, sha, train)
        if number:
            heads.append((sha, str(number)))
    return heads + [(sha, str(pr_number(text)) if pr_number(text) else None) for sha, text in run[-1:]]


def head_pr(root, head, train):
    """The number text of the merged PR, other than the train's own PR #<train>, whose head is the commit, or None."""
    found = gh_json(root, ["pr", "list", "--state", "merged", "--search", head, "--json", "number,headRefOid"],
                    "the PR with head " + head)
    return next((str(pr["number"]) for pr in found if pr.get("headRefOid") == head and str(pr["number"]) != train), None)


def apply_all(history, scratch, applied):
    """The scratch repository's final commit after applying each merge, in order, onto the base: a merge's change from
    its first parent, so what only the merge commit holds is applied too."""
    tip = history.base
    for label, commit in applied:
        tree, files = qs.merge(scratch, tip, commit, "--merge-base=" + history.parents(commit)[0])
        if files:
            raise Failure("cannot apply %s: its change doesn't apply, it conflicts in %s" % (label, ", ".join(files)))
        tip = qs.commit_merge(scratch, tree, tip, commit, "merge-replay " + label)
    return tip


def make_scratch(objects):
    scratch = tempfile.mkdtemp(prefix="merge-replay-", dir=qs.scratch_parent())
    qs.scratch_git(scratch, "init", "-q", "--bare")
    with open(os.path.join(scratch, "objects", "info", "alternates"), "w") as f:
        f.write(objects + "\n")
    return scratch


def landed_prs(rows):
    """The `#<n>` of each PR recorded as landed on main since the base: the PR of each applied merge and each PR listed
    under it as contained, in report order, once each. An input that was skipped, such as a head that an earlier train
    already put in main (git merges it as `Already up to date.`), is never on it. It is not the new train's Included
    PRs, which are the Ready PRs whose head merge changed the train."""
    found = []
    for number, held in rows:
        for text in [number] + [held_number for head, held_number in held]:
            if text != "?" and "#" + text not in found:
                found.append("#" + text)
    return found


def replay(root, base_name, main_name, names):
    objects = os.path.join(qs.git_path(root, "rev-parse", "--path-format=absolute", "--git-common-dir"), "objects")
    base, main = commit_of(root, base_name), commit_of(root, main_name)
    if not base:
        raise Failure("cannot resolve --base %s: git doesn't know this commit" % base_name)
    if not main:
        raise Failure("cannot resolve --main %s: git doesn't know this commit" % main_name)
    history = History(root, base, main)
    entries = decide(history, names or history.landed)
    applied = to_apply(history, entries)
    scratch = make_scratch(objects)
    try:
        tree = qs.scratch_git(scratch, "rev-parse", apply_all(history, scratch, applied) + "^{tree}").stdout.strip()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    skipped = [(label, reason) for label, commit, reason in entries if reason]
    report = ["merge-replay: base %s, main %s" % (base, main)]
    rows = []
    for number, (label, commit) in enumerate(applied, 1):
        rows.append((str(pr_number(history.subject(commit)) or "?"), contained(history, commit)))
        report.append("applied %d. %s #%s" % (number, commit, rows[-1][0]))
        report += ["  contains %s #%s" % held for held in rows[-1][1]]
    report += ["skipped %s %s" % skip for skip in skipped]
    report.append("landed: " + (" ".join(landed_prs(rows)) or "none"))
    report += ["summary: %d applied, %d skipped" % (len(applied), len(skipped)), "tree " + tree]
    print("\n".join(report))  # printed only now, so a failure above leaves stdout empty
    return 0


def main(argv):
    try:
        root = qs.git_path(os.getcwd(), "rev-parse", "--show-toplevel")
        base, main_name, names = parse(argv)
        return replay(root, base, main_name or default_main(root), names)
    except Failure as error:
        sys.stderr.write("merge-replay: %s\n" % error)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
