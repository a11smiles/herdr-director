"""Compute the canonical release manifest used by both testing and packaging."""
import hashlib
import json
from pathlib import Path
import csv
import os
from contextlib import contextmanager
import shutil
import subprocess
import tempfile


def vetting_dir(source):
    """Where qualification reports, scratch builds and packaged releases go. Never inside the harness root.

    PROCESS_VETTING_DIR names it. Otherwise a harness root staged by stage-harness.py uses the git-ignored
    `process-development/vetting` of the checkout it was built from, and any other root uses a `vetting` folder beside it."""
    given = os.environ.get("PROCESS_VETTING_DIR")
    if given:
        return Path(given).resolve()
    origin = Path(source) / ".harness-origin"
    if origin.is_file():
        return Path(origin.read_text().strip()) / "process-development/vetting"
    return Path(source).resolve().parent / "vetting"


def entries(root):
    files = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_symlink():
            raise ValueError("symlink in payload: " + str(path))
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("special file in payload: " + str(path))
        files[path.relative_to(root).as_posix()] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "mode": 0o755 if path.stat().st_mode & 0o111 else 0o644,
        }
    return files


def project_target_blobs(source, repository):
    """Measure retained caller targets in the assembled checkout at their audited revision."""
    with (source/"register/caller-proofs.tsv").open() as stream:
        targets = {row["installed target"].removeprefix("project-checkout/")
                   for row in csv.DictReader(stream,delimiter="\t") if row["installed target"].startswith("project-checkout/")}
    revisions = {}
    with (source/"register/migration.tsv").open() as stream:
        for row in csv.DictReader(stream,delimiter="\t"):
            if row["source"] in targets:
                revisions.setdefault(row["source revision"],[]).append(row["source"])
    blobs = {}
    for revision,names in revisions.items():
        with staged_project(source,repository,revision) as project:
            for name in names:
                path = project/name
                if Path(name).is_absolute() or ".." in Path(name).parts or path.resolve() != path or not path.is_file():
                    continue
                data = path.read_bytes()
                blob = hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()
                if name in blobs and blobs[name]!=blob:
                    raise ValueError("ambiguous retained project target: "+name)
                blobs[name] = blob
    return blobs


def manifest(files):
    return json.dumps({"format": 1, "files": files}, sort_keys=True, separators=(",", ":")).encode()


@contextmanager
def staged_project(source, repository, revision):
    """Assemble project adoption in a new private directory from its specified Git revision."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        project = root / "checkout"
        project.mkdir()
        archive = root / "source.tar"
        subprocess.run(["git","-C",repository,"archive","--output="+str(archive),revision],check=True)
        subprocess.run(["tar","-xf",archive,"-C",project],check=True)
        overlay = source / "integration/multipli"  # the sample adopting project's rehearsal fixtures
        with (source / "register/migration.tsv").open() as stream:
            for row in csv.DictReader(stream,delimiter="\t"):
                if row["action"] != "retire":
                    continue
                path = project / row["source"]
                if (not path.resolve().is_relative_to(project) or path.resolve() != path
                        or not path.is_file() or (overlay / row["source"]).exists()):
                    raise ValueError("retired path cannot be reconciled: "+row["source"])
                value = path.read_bytes()
                blob = hashlib.sha1(b"blob "+str(len(value)).encode()+b"\0"+value).hexdigest()
                if blob != row["blob"]:
                    raise ValueError("retired file differs from audited source: "+row["source"])
                path.unlink()
        for item in overlay.rglob("*"):
            dest = project / item.relative_to(overlay)
            if item.is_symlink() or dest.resolve() != dest:
                raise ValueError("project overlay contains an unresolved link: "+str(item.relative_to(overlay)))
        def preserved(directory, names):
            skip = {"__pycache__"}
            if Path(directory) == overlay/".claude":
                # settings.json records the reviewed matchers. The project owns its actual settings.
                skip.add("settings.json")
            return skip
        shutil.copytree(overlay,project,dirs_exist_ok=True,ignore=preserved)
        yield project
