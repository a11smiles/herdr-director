"""Assemble an immutable allowlisted payload only after checking executable evidence."""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile

spec = importlib.util.spec_from_file_location(
    "executable_audit", Path(__file__).with_name("audit-executables.py")
)
auditor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auditor)


snapshot_spec = importlib.util.spec_from_file_location(
    "release_snapshot", Path(__file__).with_name("release_snapshot.py")
)
release_snapshot = importlib.util.module_from_spec(snapshot_spec)
snapshot_spec.loader.exec_module(release_snapshot)
entries = release_snapshot.entries


def verify_distribution(source, results):
    integration = source.parent/"integration"
    bootstrap = source.parent/"packaging/process-bootstrap"
    if not (source == Path(__file__).resolve().parent/"kit" or integration.exists()
            or bootstrap.exists() or {"integrationSha256","bootstrapSha256"} & results.keys()):
        return
    if not integration.is_dir() or integration.is_symlink():
        raise ValueError("missing tested integration tree")
    actual = hashlib.sha256(release_snapshot.manifest(entries(integration))).hexdigest()
    if results.get("integrationSha256") != actual:
        raise ValueError("integration tree differs from tested distribution")
    if (bootstrap.is_symlink() or not bootstrap.is_file() or not bootstrap.stat().st_mode & 0o100
            or results.get("bootstrapSha256") != hashlib.sha256(bootstrap.read_bytes()).hexdigest()):
        raise ValueError("bootstrap differs from tested distribution")


def build(source, list_file, evidence, output):
    source = source.resolve(strict=True)
    output = output.resolve()
    if source == output or output.is_relative_to(source):
        raise ValueError("output must be outside source")
    permitted = json.loads(list_file.read_text())
    if (
        not isinstance(permitted, list)
        or not permitted
        or len(set(permitted)) != len(permitted)
    ):
        raise ValueError("invalid release allowlist")
    snapshot = entries(source)
    if set(snapshot) != set(permitted) or "release-manifest.json" in snapshot:
        raise ValueError("release files differ from allowlist")
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        staged = Path(scratch) / "stage"
        for name, info in snapshot.items():
            target = staged / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, target)
            target.chmod(info["mode"])
        if entries(staged) != snapshot:
            raise ValueError("source changed during build")
        results = json.loads(evidence.read_text())
        verify_distribution(source,results)
        manifest = release_snapshot.manifest(snapshot)
        digest = hashlib.sha256(manifest).hexdigest()
        if results.get("payloadSha256") != digest:
            raise ValueError("release differs from tested payload")
        errors = auditor.audit(
            staged,
            json.loads((staged / "policy/executables.json").read_text()),
            results,
        )
        if errors:
            raise ValueError("\n".join(errors))
        (staged / "release-manifest.json").write_bytes(manifest)
        target = output / digest
        try:
            os.rename(staged, target)
        except OSError:
            if not target.is_dir() or entries(target) != entries(staged):
                raise ValueError("existing release does not match verified payload")
        return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ["source", "allowlist", "evidence", "output"]:
        parser.add_argument(key, type=Path)
    a = parser.parse_args()
    try:
        print(build(a.source, a.allowlist, a.evidence, a.output))
    except (ValueError, OSError) as error:
        parser.exit(1, str(error) + "\n")
