"""Install an authenticated payload beneath a private runtime root, then switch the current pointer."""

import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
import re


def verify_payload(root, manifest_bytes):
    manifest = json.loads(manifest_bytes)
    if manifest.get("format") != 1 or type(manifest.get("files")) is not dict:
        raise ValueError("unsupported release format")
    declared = manifest["files"]
    actual = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("release contains symlink")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("release contains special file")
        actual.add(path.relative_to(root).as_posix())
    if actual != {"release-manifest.json", *declared}:
        raise ValueError("unexpected release files")
    for name, info in declared.items():
        parts = PurePosixPath(name)
        if parts.is_absolute() or ".." in parts.parts or parts.as_posix() != name:
            raise ValueError("invalid release path")
        target = root / name
        if (
            info["mode"] not in (0o644, 0o755)
            or stat.S_IMODE(target.stat().st_mode) != info["mode"]
            or hashlib.sha256(target.read_bytes()).hexdigest() != info["sha256"]
        ):
            raise ValueError("release identity mismatch: " + name)
    if (root / "release-manifest.json").read_bytes() != manifest_bytes:
        raise ValueError("manifest changed during verification")


def verify_current(root, authority):
    root = Path(root)
    current = root / "current"
    release = current.resolve(strict=True)
    if (not current.is_symlink() or release.parent != (root/"releases").resolve(strict=True)
            or not re.fullmatch("[0-9a-f]{64}",release.name)):
        raise ValueError("invalid active release pointer")
    raw = (release/"release-manifest.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if release.name != digest:
        raise ValueError("active release identity differs from its manifest")
    receipts = root/"publisher-receipts"
    authority(receipts/(digest+".allowed-signers")).verify({"namespace":"process-release","digest":digest},
        (receipts/(digest+".sig")).read_text(),"publisher")
    verify_payload(release,raw)
    return {"release":digest, "files":len(json.loads(raw)["files"]), "publisher":"publisher"}


def install(payload, user_root, signature, trust, principal, *, publisher_keys=None):
    root = Path(user_root).absolute()
    if root.is_symlink():
        raise ValueError("runtime root must not be a symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    releases = root / "releases"
    if releases.is_symlink():
        raise ValueError("unsafe releases directory")
    releases.mkdir(mode=0o700, exist_ok=True)
    with (root / ".update.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        raw = (Path(payload) / "release-manifest.json").read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        trust.verify(
            {"namespace": "process-release", "digest": digest}, signature, principal
        )
        verify_payload(Path(payload), raw)
        current = root / "current"
        if current.exists() and not current.is_symlink():
            raise ValueError("current path is user-owned")
        dest = releases / digest
        if dest.is_symlink():
            raise ValueError("unsafe release destination")
        with tempfile.TemporaryDirectory(dir=releases) as temp:
            scratch = Path(temp)
            if not dest.exists():
                staging = scratch / "payload"
                shutil.copytree(payload, staging, symlinks=True)
                verify_payload(staging, raw)
                staging.rename(dest)
            else:
                verify_payload(dest, raw)
            if publisher_keys is not None:
                receipts = root/"publisher-receipts"
                if receipts.is_symlink():
                    raise ValueError("unsafe publisher receipt directory")
                receipts.mkdir(mode=0o700,exist_ok=True)
                for suffix, data in ((".allowed-signers",publisher_keys),(".sig",signature.encode())):
                    tmp = scratch/("receipt"+suffix)
                    tmp.write_bytes(data)
                    tmp.chmod(0o600)
                    os.replace(tmp,receipts/(digest+suffix))
            link = scratch / "current"
            link.symlink_to("releases/" + digest)
            os.replace(link, current)
        return digest
