"""Deliver this kit's hosted validator to the project's default branch as one pull request the process opens.

The hosted train validation and the hosted metadata check run the copies under .github on the default branch
(hosted_validator). Until now only `process-broker init-project` in a checkout and a pull request made by hand
brought a newer copy there. With the project setting `hostedValidator.processUpdates` set to true, the process opens
that pull request itself: on the branch `process/validator-<digest of the content>`, with exactly the files init-project writes and
nothing else, titled and described as a process validator update. It keeps at most one such pull request open and
never opens a second: its identity is the content it delivers (a digest of the planned paths and bytes, which also
names its branch), not the kit release, so an open one that already delivers the plan is left untouched however many
kit installs follow, and one of other content is updated in place. It never merges it: both hosted workflows run from the
default branch (pull_request_target), so the update is checked by the copy it replaces, and trains go on validating
by that copy until the update is merged.

The setting is off unless the project turns it on; with it off nothing here reads or writes the host. It is on when
the project's own `.process/project.json` has `hostedValidator.processUpdates` true, or when the owner's broker
configuration on this machine (the JSON under ~/.process/brokers/<id>.json) has the same key,
`"hostedValidator": {"processUpdates": true}`, which only the owner of the machine can write. The project's explicit
`false` refuses the update whatever the machine says. A failed attempt is tried again after a wait that doubles from
five minutes to six hours.
"""
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .dispatch import Refused

PREFIX = "process/validator-"
SETTING = ("hostedValidator", "processUpdates")


def setting(section):
    """True, False or None (unset) for the `processUpdates` flag of a `hostedValidator` section."""
    flag = section.get(SETTING[1]) if isinstance(section, dict) else None
    return flag if isinstance(flag, bool) else None


def enabled(binding, cfg=None):
    """Whether the process may open the update pull request: the project says true, or says nothing and the owner's
    broker configuration says true. The project's explicit false wins. Anything but true is off."""
    project = setting(binding["project"].get(SETTING[0]))
    if project is not None:
        return project
    return setting((cfg or {}).get(SETTING[0])) is True


def kit_release():
    from .kit_refresh import manifest
    found = manifest(Path(__file__).resolve().parents[1])
    return found[0] if found else None


def changed(root, *, files=None):
    """{path under the checkout: this kit's bytes} for each init-project file the tree at `root` lacks or holds
    in another version, and how many lines each gains and loses."""
    if files is None:
        from .registration import project_validator_files as files
    root = Path(root).resolve()
    out, stat = {}, {}
    for path, content in files(root, strict=False).items():
        before = path.read_bytes() if path.is_file() else b""
        if before == content and path.is_file():
            continue
        name = path.relative_to(root).as_posix()
        out[name] = content
        lines = list(difflib.unified_diff(before.decode(errors="replace").splitlines(),
                                          content.decode(errors="replace").splitlines(), lineterm="", n=0))[2:]
        stat[name] = (sum(1 for line in lines if line.startswith("+")), sum(1 for line in lines if line.startswith("-")))
    return out, stat


def local(root, names):
    """The changed files that exist in the tree and match no earlier kit release the kit knows: a possible local edit."""
    from .registration import previous_validator
    root = Path(root).resolve()
    return [name for name in names if (root / name).is_file() and not previous_validator(root, root / name)]


def risk(project, names):
    """(risk floor, domains, lane) of the changed paths by the project's own risk rules. A project with no rules, or
    a path no rule covers, is the high lane, as for any other change the process writes."""
    from .coaching_changes import coaching_lane, metadata_rules
    rules = metadata_rules()
    settings = rules["settings_of"](project)
    floor, domains, _ = rules["risk_floor"](names, settings) if settings.get("riskRules") else (None, [], [])
    return floor, domains, coaching_lane(project, names)


def plan(binding, root, base, release):
    """The update pull request for the default-branch tree at `root`, or None when it already holds the kit's files."""
    if not release or not re.fullmatch(r"[0-9a-f]{12,64}", release):
        raise Refused("the kit release that would be delivered is unknown")
    files, stat = changed(root)
    if not files:
        return None
    names = sorted(files)
    floor, domains, lane = risk(binding["project"], names)
    short = release[:12]
    level = f"{floor} ({', '.join(domains)})" if floor and domains else floor or "not measured: the project has no risk rules"
    rows = "\n".join(f"- `{name}` (+{stat[name][0]} -{stat[name][1]})" for name in names)
    edited = local(root, names)
    review = (("\n\nDiffers from every kit release the kit knows, so review this change as a possible local edit:\n"
               + "\n".join(f"- `{name}`" for name in edited)) if edited else "")
    body = (f"Lane: {lane}\n\n"
            f"Process validator update. The hosted train validation and the hosted pull request metadata check run the "
            f"copies under `.github` on `{binding['branch']}`. Those copies differ from kit release `{short}`, which the "
            f"process runs for this project. This pull request carries exactly the files `process-broker init-project` "
            f"writes for that release, and nothing else:\n\n{rows}{review}\n\n"
            f"Risk floor by the project's risk rules: {level}.\n\n"
            "Both workflows run from the default branch, so this pull request is checked by the copies it replaces, and "
            "trains are validated by them until it is merged. The process opened this pull request and does not merge "
            "it. It keeps one such pull request open and updates it only when the files it delivers change.\n")
    return dict(branch=PREFIX + digest(files)[:12], base=base, local=edited, release=release, lane=lane, risk=floor, domains=domains, files=files,
                stat=stat, title=f"[process] Update the hosted validator to kit release {short}", body=body)


def lines(binding, made):
    """What a dry run prints: the branch, the files and the size of the change."""
    if made is None:
        return [f"Hosted validator on {binding['slug']} {binding['branch']} is the kit's: no update pull request"]
    added = sum(a for a, _ in made["stat"].values())
    removed = sum(r for _, r in made["stat"].values())
    return [f"Update pull request for {binding['slug']}: branch {made['branch']} on {binding['branch']} at {made['base'][:12]}",
            f"Title: {made['title']}", f"Lane {made['lane']}, risk floor {made['risk'] or 'not measured'}"
            + (f" ({', '.join(made['domains'])})" if made["domains"] else ""),
            *(f"  {name} | +{made['stat'][name][0]} -{made['stat'][name][1]}"
              + (" (differs from every kit release)" if name in made["local"] else "") for name in sorted(made["files"])),
            f"{len(made['files'])} files changed, {added} insertions(+), {removed} deletions(-)"]


def dry_run(binding, *, read=None, tip=None, release=None):
    """The plan against the checkout's own copy of the default branch. Nothing is fetched, written or pushed."""
    from . import hosted_validator
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        if not (read or hosted_validator.export)(binding, root):
            return [f"The default branch of {binding['slug']} has no .github folder in this checkout: nothing to compare"]
        base = (tip or hosted_validator.default_head)(binding)
        return lines(binding, plan(binding, root, base, release or kit_release()))


def commit(root, made, account):
    """The commit that puts the plan's files on its base. The same plan gives the same commit: its time is the
    base's, so a pass repeated after an interruption pushes nothing new."""
    from .train_source import git
    login = account.get("login", "")
    if not re.fullmatch(r"[a-zA-Z0-9-]+(?:\[bot\])?", login) or type(account.get("id")) is not int or account["id"] < 1:
        raise Refused("the validator update requires the authenticated GitHub account the process writes with")
    when = git(root, "show", "-s", "--format=%ct", made["base"])
    mail = f'{account["id"]}+{login}@users.noreply.github.com'
    env = dict(os.environ, GIT_AUTHOR_NAME=login, GIT_AUTHOR_EMAIL=mail, GIT_COMMITTER_NAME=login, GIT_COMMITTER_EMAIL=mail,
               GIT_AUTHOR_DATE=f"@{when} +0000", GIT_COMMITTER_DATE=f"@{when} +0000")
    with tempfile.TemporaryDirectory() as tmp:
        env["GIT_INDEX_FILE"] = str(Path(tmp) / "index")

        def local(*args, data=None):
            done = subprocess.run(["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-C", str(root), *args],
                                  input=data, env=env, capture_output=True, timeout=90)
            if done.returncode:
                raise Refused("unable to build the validator update commit: git " + args[0])
            return done.stdout.decode().strip()

        local("read-tree", made["base"])
        for name, content in sorted(made["files"].items()):
            blob = local("hash-object", "-w", "--stdin", data=content)
            local("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
        tree = local("write-tree")
        return local("commit-tree", tree, "-p", made["base"], "-m", made["title"], "-m", "Lane: " + made["lane"])


def digest(files):
    """The identity of an update: a digest of the sorted paths and bytes it delivers, whatever kit release makes it."""
    mark = hashlib.sha256()
    for name, content in sorted(files.items()):
        mark.update(f"{name}\0{len(content)}\0".encode() + content)
    return mark.hexdigest()


def delivers(root, made, row, git):
    """Whether the head of the open pull request `row` already delivers the plan: it changes exactly the planned files
    from where it left the default branch, and each holds the planned bytes."""
    from .dispatch import Refused as Unreadable
    sha, ref = row["head"]["sha"], row["head"]["ref"]
    try:
        git(root, "fetch", "--no-tags", "origin", "refs/heads/" + ref)
        if git(root, "rev-parse", "FETCH_HEAD") != sha:
            return False
        before = git(root, "merge-base", made["base"], sha)
        if set(git(root, "diff", "--name-only", before, sha).splitlines()) != set(made["files"]):
            return False
        for name, content in made["files"].items():
            blob = subprocess.run(["git", "-C", str(root), "hash-object", "--stdin"], input=content, capture_output=True,
                                  timeout=60).stdout.decode().strip()
            if git(root, "rev-parse", f"{sha}:{name}") != blob:
                return False
    except Unreadable:
        return False
    return True


def open_updates(binding, read, account):
    """The open update pull requests of the process's own account on the default branch, oldest first."""
    rows = read(["api", "--method", "GET", f"repos/{binding['slug']}/pulls", "-f", "state=open", "-f", "base=" + binding["branch"],
                 "-f", "per_page=100"])
    if not isinstance(rows, list):
        raise Refused("invalid validator update readback")
    return sorted((row for row in rows if str(row["head"]["ref"]).startswith(PREFIX)
                   and ((row["head"].get("repo") or {}).get("full_name") or "").casefold() == binding["slug"].casefold()
                   and (row.get("user") or {}).get("login") == account.get("login")), key=lambda row: row["number"])


def stamp(body, head):
    """The description with the `Head:` line every process pull request carries, set to the commit it is delivered at."""
    first, _, rest = body.partition("\n")
    rest = re.sub(r"\AHead: [0-9a-f]{40,64}\n", "", rest)
    return f"{first}\nHead: {head}\n{rest}" if first.startswith("Lane: ") else f"Head: {head}\n\n{body}"


def publish(binding, root, made, *, read, fence, build=commit, git=None):
    """Make the host hold one open update pull request that delivers the plan. An open one of the process's own that
    already delivers it is left exactly as it is, whatever kit release opened it. Otherwise the open one of other
    content is updated in place (its branch, title and body), so its number stays; with none open, the plan's branch is
    pushed and a pull request opened. Any further open update pull request is closed. Returns what the host holds."""
    if git is None:
        from .train_source import git
    slug = binding["slug"]
    account = read(["api", "user"])
    endpoint = f"repos/{slug}/pulls"

    def ours():
        return open_updates(binding, read, account)

    found = ours()
    keep = next((row for row in found if row["head"]["ref"] == made["branch"]), None) or next(
        (row for row in found if delivers(root, made, row, git)), None)
    opened = updated = False
    if not keep:
        head = build(root, made, account)
        target = found[0] if found else None
        branch = target["head"]["ref"] if target else made["branch"]
        ref = "refs/heads/" + branch
        remote = git(root, "ls-remote", "--refs", "origin", ref)
        if remote != head + "\t" + ref:
            fence()
            git(root, "push", "--force-with-lease=" + ref + ":" + (remote.split("\t")[0] if remote else ""), "origin", head + ":" + ref)
            if git(root, "ls-remote", "--refs", "origin", ref) != head + "\t" + ref:
                raise Refused("the validator update branch differs from the commit the process made")
        if target:
            fence()
            read(["api", "--method", "PATCH", f"{endpoint}/{target['number']}", "-f", "title=" + made["title"], "-f", "body=" + stamp(made["body"], head)])
            updated = True
        else:
            fence()
            read(["api", "--method", "POST", endpoint, "-f", "head=" + branch, "-f", "base=" + binding["branch"],
                  "-f", "title=" + made["title"], "-f", "body=" + stamp(made["body"], head)])
            opened = True
        found = ours()
        keep = next((row for row in found if row["head"]["ref"] == branch), None)
        if not keep or keep["head"]["sha"] != head or type(keep.get("number")) is not int:
            raise Refused("the validator update pull request differs from the commit the process made")
    # A pull request an earlier release opened without the Head line (or at another head) is brought to this form.
    if not (opened or updated) and f"\nHead: {keep['head']['sha']}\n" not in "\n" + (keep.get("body") or ""):
        fence()
        read(["api", "--method", "PATCH", f"{endpoint}/{keep['number']}", "-f", "body=" + stamp(made["body"], keep["head"]["sha"])])
        updated = True
    closed = []
    for row in found:
        if row["number"] == keep["number"]:
            continue
        fence()
        read(["api", "--method", "POST", f"repos/{slug}/issues/{row['number']}/comments", "-f",
              f"body=Superseded by #{keep['number']}: the process keeps one validator update pull request open."])
        read(["api", "--method", "PATCH", f"{endpoint}/{row['number']}", "-f", "state=closed"])
        closed.append(row["number"])
    return dict(pr=keep["number"], head=keep["head"]["sha"], branch=keep["head"]["ref"], opened=opened, updated=updated, closed=closed)


def advance(cfg, binding, seen, *, release=None, read=None, checkout=None, fence=lambda: None, tip=None, out=None,
            send=publish, clock=time.time):
    """Open the update pull request when the setting is on and the hosted copy is on record as older than the kit.
    Tried once for each kit release and default-branch head; a failure is tried again on the next pass. Returns what
    was published, or None."""
    if not enabled(binding, cfg):
        return None
    from . import hosted_validator
    from .defects import folder
    if not (folder(cfg) / (hosted_validator.KEY + ".json")).exists():
        return None
    release = release or kit_release()
    mark = (release, (tip or hosted_validator.default_head)(binding))
    if seen.get("update") == mark:
        return None
    wait = seen.get("updateWait")
    if wait and wait["mark"] == mark and clock() < wait["until"]:
        return None
    if read is None:
        from .tracker import query as read
    if checkout is None:
        from .pull_review import review_checkout as checkout
    from .train_source import git
    try:
        with checkout(binding) as source:
            root = Path(source["root"])
            made = plan(source, root, git(root, "rev-parse", "HEAD"), release)
            result = made and send(source, root, made, read=read, fence=fence)
    except Exception:
        tries = (wait["tries"] if wait and wait["mark"] == mark else 0) + 1
        seen["updateWait"] = dict(mark=mark, tries=tries, until=clock() + min(300 * 2 ** (tries - 1), 21600))
        raise
    seen.pop("updateWait", None)
    seen["update"] = mark
    if result:
        seen.setdefault("pr", {})[release] = result["pr"]
        name = folder(cfg) / (hosted_validator.KEY + ".json")
        try:
            record = json.loads(name.read_text())
            if record.get("names"):
                record["text"] = hosted_validator.text(binding["slug"], binding["branch"], record["names"], result["pr"],
                                                       seen.get("answering") or 0, seen.get("phase"))
                name.write_text(json.dumps(record))
        except (OSError, ValueError):
            pass
        say = out or (lambda text: print(text, file=sys.stderr, flush=True))
        say(f"Hosted validator update: PR #{result['pr']} on {result['branch']} "
            + ("opened" if result["opened"] else "updated" if result.get("updated") else "is open")
            + "".join(f"; PR #{number} of an earlier release closed" for number in result["closed"])
            + "; it is merged by the project's own review, not by the process")
    return result
