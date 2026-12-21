"""Install an authenticated payload directly in the machine process directory."""

import fcntl
from contextlib import contextmanager
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import tempfile

INSTALL_LAYOUT = "flat"

@contextmanager
def stable_release(root):
    guard = root/".update.lock"
    if guard.is_file():
        with guard.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            yield
    else:
        yield


def export_worker_payload(root, destination):
    """Materialize the public release files under the worker's private action directory."""
    root = Path(root).resolve(strict=True)
    with stable_release(root):
        return _export_worker_payload(root, destination)


# The top-level entries of a release that a worker or a snapshot carries.
PUBLIC = frozenset({"adapters", "bin", "definitions", "guide", "policy", "roles", "runtime", "scripts",
                    "skills", "templates", "workflows", "pr-metadata-rubric.md", "security-review.md", "config.json"})


def public_name(name, root=None):
    """Whether a manifest name is a plain relative path under a public entry (and, with `root`, a real file there)."""
    path = PurePosixPath(name)
    if not path.parts or path.parts[0] not in PUBLIC or ".." in path.parts or path.as_posix() != name:
        return False
    if root is None:
        return True
    source = Path(root) / path
    try:
        return source.resolve(strict=True) == source and source.is_file()
    except OSError:
        return False


def _export_worker_payload(root, destination, *, soft=False, say=None):
    """Copy the public release files. With `soft` a name the release lists outside the public set is skipped and said
    once, never raised: a broker's startup snapshot must not fail for a file it never hands out."""
    manifest = root / "release-manifest.json"
    if manifest.exists():
        raw = manifest.read_bytes()
        verify_payload(root, raw, installed=True)
        files = json.loads(raw)["files"]
    else:
        if root == (Path.home() / ".process").resolve():
            raise ValueError("installed runtime lacks its release manifest")
        packaging = root.parent / ("packaging" if root.name == "kit" else "process-development/packaging")
        files = json.loads((packaging / "bundle-files.json").read_bytes())
        raw = None

    destination.mkdir(parents=True, exist_ok=False)
    skipped = []
    for name in files:
        path = PurePosixPath(name)
        source = root / path
        if not public_name(name, root):
            if not soft:
                raise ValueError("unexpected worker payload path: " + name)
            skipped.append(name)
            continue
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(stat.S_IMODE(source.stat().st_mode))
    if skipped:
        import sys
        (say or (lambda text: print(text, file=sys.stderr, flush=True)))(
            f"Release lists {len(skipped)} file(s) outside the public set, {skipped[0]} among them: left out of the "
            "snapshot, and the broker goes on")
    if raw is not None:
        (destination / manifest.name).write_bytes(raw)
        (destination / manifest.name).chmod(0o644)
        if not skipped:
            verify_payload(destination, raw)
    for folder, _, _ in os.walk(destination):
        os.chmod(folder, 0o755)
    return destination

def verify_payload(root, manifest_bytes, *, installed=False):
    root = Path(root).resolve(strict=True)
    manifest = json.loads(manifest_bytes)
    if manifest.get("format") != 1 or type(manifest.get("files")) is not dict:
        raise ValueError("unsupported release format")
    declared = manifest["files"]
    actual = set()
    for path in (() if installed else root.rglob("*")):
        if path.is_symlink():
            raise ValueError("release contains symlink")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("release contains special file")
        actual.add(path.relative_to(root).as_posix())
    if not installed and actual != {"release-manifest.json", *declared}:
        raise ValueError("unexpected release files")
    for name, info in declared.items():
        parts = PurePosixPath(name)
        if parts.is_absolute() or ".." in parts.parts or parts.as_posix() != name:
            raise ValueError("invalid release path")
        target = root / name
        if target.resolve() != target or not target.is_file():
            raise ValueError("invalid installed file: " + name)
        if (
            info["mode"] not in (0o644, 0o755)
            or stat.S_IMODE(target.stat().st_mode) != info["mode"]
            or hashlib.sha256(target.read_bytes()).hexdigest() != info["sha256"]
        ):
            raise ValueError("release identity mismatch: " + name)
    if (root / "release-manifest.json").read_bytes() != manifest_bytes:
        raise ValueError("manifest changed during verification")


def verify_current(root, authority):
    root = Path(root).resolve(strict=True)
    with stable_release(root):
        return _verify_current(root, authority)


def _verify_current(root, authority):
    manifest = root/"release-manifest.json"
    if manifest.is_symlink():
        raise ValueError("invalid active manifest")
    raw = manifest.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    receipts = root/"publisher-receipts"
    authority(receipts/(digest+".allowed-signers")).verify({"namespace":"process-release","digest":digest},
        (receipts/(digest+".sig")).read_text(),"publisher")
    verify_payload(root,raw,installed=True)
    return {"release":digest, "files":len(json.loads(raw)["files"]), "publisher":"publisher"}


def recover_update(root, scratch):
    journal = root/".update-transaction"
    if not journal.exists() and not journal.is_symlink():
        return
    if journal.is_symlink() or not journal.is_dir() or stat.S_IMODE(journal.stat().st_mode) != 0o700:
        raise ValueError("unsafe update transaction")
    record = json.loads((journal/"transaction.json").read_bytes())
    manifest = root/"release-manifest.json"
    committed = manifest.is_file() and hashlib.sha256(manifest.read_bytes()).hexdigest() == record["digest"]
    previous = journal/"previous-manifest"
    if committed and previous.exists() and previous.samefile(manifest):
        committed = False
    if not committed:
        for name in record["changed"]:
            path = PurePosixPath(name)
            target = root/path
            if (not path.parts or path.is_absolute() or ".." in path.parts or
                    path.as_posix() != name or target.parent.resolve() != target.parent):
                raise ValueError("invalid transaction path")
            backup = journal/"backup"/path
            if backup.is_symlink():
                if name != "bin/process" or os.readlink(backup) != "../current/bin/process":
                    raise ValueError("invalid legacy entry backup")
                restored = scratch/"restore-entry"
                restored.symlink_to(os.readlink(backup))
                os.replace(restored,target)
            elif backup.is_file():
                restored = scratch/"restore-file"
                os.link(backup,restored)
                os.replace(restored,target)
                restored.unlink(missing_ok=True)  # rename of two links to one inode is a no-op
            else:
                target.unlink(missing_ok=True)
        for name in ("current","releases"):
            previous = journal/("legacy-"+name)
            if os.path.lexists(previous):
                os.replace(previous,root/name)
    os.replace(journal,scratch/"finished-transaction")


def require_legacy_drain(releases):
    # A process can use scripts relative to its cwd without naming the old
    # tree anywhere in argv. Check the kernel's resolved working directories.
    procfs = Path("/proc")
    if (procfs/"self/cwd").is_symlink():
        directories = []
        for process in procfs.iterdir():
            if process.name.isdecimal():
                try:
                    if process.stat().st_uid == os.getuid():
                        directories.append(os.readlink(process/"cwd"))
                except (FileNotFoundError, ProcessLookupError):
                    continue
    else:
        listing = subprocess.run(["lsof", "-nP", "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fn0"],
                                 capture_output=True, check=True, timeout=30)
        directories = [os.fsdecode(field[1:]) for field in listing.stdout.split(b"\0") if field.startswith(b"n/")]
        if not directories:
            raise ValueError("cannot verify legacy working directories")
    release_root = releases.resolve()
    if any(Path(directory).is_relative_to(release_root) for directory in directories):
        raise ValueError("drain the host process using the legacy runtime before updating")
    processes = subprocess.run(["ps","-Aww","-o","command="],capture_output=True,
                               text=True,errors="replace",check=True,timeout=30)
    reader = re.compile(r"^(?:(?:[^\s]+/)?(?:python[\d.]*|bash|sh|node)(?:\s+-[a-z]+)*\s+)?"
                        r"(/[^\n]*?/bin/process(?:-[\w-]+)?)(?:\s|$)",re.IGNORECASE)
    for command in processes.stdout.splitlines():
        # An interpreter's flags can precede the script. Check all arguments for
        # the old tree, including the current symlink and its resolved target.
        roots = (releases, releases.parent/"current")
        if any(str(root)+"/" in command for root in roots):
            raise ValueError("drain the host process using the legacy runtime before updating")
        for argument in command.split():
            if argument.startswith("/") and any(part in argument for part in ("/current/", "/releases/")):
                if Path(argument).resolve().is_relative_to(releases.resolve()):
                    raise ValueError("drain the host process using the legacy runtime before updating")
        match = reader.match(command.lstrip())
        if match:
            program = Path(match[1]).resolve()
            if program.is_relative_to(releases) or program.parent == releases.parent/"bin":
                raise ValueError("drain the host process using the legacy runtime before updating")
    identifiers = subprocess.check_output(
        ["docker","ps","--all","--quiet","--no-trunc","--filter","status=running",
         "--filter","status=created","--filter","status=restarting","--filter","status=paused"],
        text=True,timeout=30).split()
    if identifiers:
        containers = json.loads(subprocess.check_output(
            ["docker","inspect","--type","container",*identifiers],text=True,timeout=30))
        if len(containers) != len(identifiers):
            raise ValueError("cannot verify legacy container drain")
        for container in containers:
            for mount in container["Mounts"]:
                if mount["Type"] == "bind":
                    path = mount["Source"]
                    for prefix in ("/host_mnt","/run/desktop/mnt/host"):
                        if path.startswith(prefix+"/"):
                            path = path[len(prefix):]
                    source = Path(path).resolve()
                    if source.is_relative_to(releases) or releases.is_relative_to(source):
                        raise ValueError("drain the container using the legacy runtime before updating")


def install(payload, user_root, signature, trust, principal, *, publisher_keys=None):
    root = Path(user_root).absolute()
    if root.is_symlink():
        raise ValueError("runtime root must not be a symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = root.resolve(strict=True)
    with (root / ".update.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        raw = (Path(payload) / "release-manifest.json").read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        trust.verify(
            {"namespace": "process-release", "digest": digest}, signature, principal
        )
        verify_payload(Path(payload), raw)
        with tempfile.TemporaryDirectory(dir=root.parent) as temp:
            recover_update(root,Path(temp))
        manifest = root/"release-manifest.json"
        if manifest.is_symlink():
            raise ValueError("unsafe installed manifest")
        old = {}
        if manifest.exists():
            previous = manifest.read_bytes()
            if previous != raw:
                old_digest = hashlib.sha256(previous).hexdigest()
                previous_signature = root/"publisher-receipts"/(old_digest+".sig")
                trust.verify({"namespace":"process-release","digest":old_digest},
                             previous_signature.read_text(),principal)
            old = json.loads(previous)["files"]
        new = json.loads(raw)["files"]
        with tempfile.TemporaryDirectory(dir=root.parent) as temp:
            scratch = Path(temp)
            staging = scratch/"payload"
            shutil.copytree(payload,staging,symlinks=True)
            verify_payload(staging,raw)
            entry = root/"bin/process"
            legacy_entry = (not old and entry.is_symlink() and
                            os.readlink(entry)=="../current/bin/process" and
                            (root/"current").is_symlink() and
                            (root/"current").resolve().parent==root/"releases")
            if legacy_entry:
                releases = root/"releases"
                if releases.is_symlink() or not (root/"current").resolve().is_dir():
                    raise ValueError("invalid legacy installation")
                require_legacy_drain(releases)
                for release in releases.iterdir():
                    if release.is_symlink() or not release.is_dir():
                        raise ValueError("unmanaged legacy path: "+release.name)
                    previous = (release/"release-manifest.json").read_bytes()
                    if hashlib.sha256(previous).hexdigest()!=release.name:
                        raise ValueError("invalid legacy manifest: "+release.name)
                    verify_payload(release,previous)
            for name in new.keys() | old.keys():
                target = root/name
                if legacy_entry and target==entry and entry.parent.resolve()==entry.parent:
                    continue
                if (target.resolve() != target or (target.exists() and
                        (name not in old or not target.is_file()))):
                    raise ValueError("unmanaged runtime path: "+name)
            receipts = root/"publisher-receipts"
            if receipts.is_symlink():
                raise ValueError("unsafe publisher receipt directory")
            receipts.mkdir(mode=0o700,exist_ok=True)
            for suffix, data in ((".allowed-signers",publisher_keys),(".sig",signature.encode())):
                if data is not None:
                    tmp = scratch/("receipt"+suffix)
                    tmp.write_bytes(data)
                    tmp.chmod(0o600)
                    os.replace(tmp,receipts/(digest+suffix))
            changed = []
            for name in sorted(old.keys() | new.keys()):
                target = root/name
                if (old.get(name) != new.get(name) or not target.is_file()
                        or stat.S_IMODE(target.stat().st_mode) != new[name]["mode"]
                        or hashlib.sha256(target.read_bytes()).hexdigest() != new[name]["sha256"]):
                    changed.append(name)
            prepared = scratch/"transaction"
            prepared.mkdir(mode=0o700)
            if manifest.exists():
                os.link(manifest,prepared/"previous-manifest")
            for name in changed:
                target = root/name
                backup = prepared/"backup"/name
                if legacy_entry and target == entry:
                    backup.parent.mkdir(parents=True,exist_ok=True)
                    backup.symlink_to(os.readlink(entry))
                elif name in old and target.exists():
                    backup.parent.mkdir(parents=True,exist_ok=True)
                    os.link(target,backup)
            (prepared/"transaction.json").write_text(json.dumps({"digest":digest,"changed":changed}))
            journal = root/".update-transaction"
            os.replace(prepared,journal)
            try:
                for name in changed:
                    target = root/name
                    if name in new:
                        target.parent.mkdir(parents=True,exist_ok=True)
                        os.replace(staging/name,target)
                    else:
                        target.unlink(missing_ok=True)
                if legacy_entry:
                    for name in ("current","releases"):
                        os.replace(root/name,journal/("legacy-"+name))
                os.replace(staging/"release-manifest.json",manifest)
            finally:
                recover_update(root,scratch)
        return digest
