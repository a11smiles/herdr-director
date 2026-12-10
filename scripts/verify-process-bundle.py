#!/usr/bin/env python3
"""Verify a Director folder's signed process bundle: the publisher's signature over release-manifest.json,
and that .process holds exactly the manifest's files with the declared digests and modes.
Usage: verify-process-bundle.py <director folder> [<signature file> <allowed-signers file> [<bundle folder>]]"""
import hashlib, json, os, subprocess, sys

sys.dont_write_bytecode = True


def verify(director, sig=None, signers=None, bundle=None):
    bundle = bundle or os.path.join(director, ".process")
    sig = sig or os.path.join(director, "process-release.sig")
    signers = signers or os.path.join(director, "process-release.allowed-signers")
    with open(os.path.join(bundle, "release-manifest.json"), "rb") as f:
        raw = f.read()
    event = json.dumps({"namespace": "process-release", "digest": hashlib.sha256(raw).hexdigest()},
                       separators=(",", ":"), sort_keys=True).encode()
    check = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", signers, "-I", "publisher",
                            "-n", "herdr-process-event-v1", "-s", sig], input=event, capture_output=True, timeout=30)
    if check.returncode:
        raise ValueError("untrusted process release: the signature does not match release-manifest.json")
    files = json.loads(raw)["files"]
    present = set()
    for root, dirs, names in os.walk(bundle):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        present.update(os.path.relpath(os.path.join(root, n), bundle) for n in names)
    present.discard("release-manifest.json")
    if present != set(files):
        extra, missing = sorted(present - set(files)), sorted(set(files) - present)
        raise ValueError(f"process bundle does not match its manifest: extra {extra[:3]}, missing {missing[:3]}")
    for rel, entry in files.items():
        path = os.path.join(bundle, rel)
        with open(path, "rb") as f:
            if hashlib.sha256(f.read()).hexdigest() != entry["sha256"]:
                raise ValueError("process bundle file differs from its manifest: " + rel)
        if (os.stat(path).st_mode & 0o777) != entry["mode"]:
            raise ValueError("process bundle file has the wrong mode: " + rel)


if __name__ == "__main__":
    try:
        verify(*sys.argv[1:5])
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
