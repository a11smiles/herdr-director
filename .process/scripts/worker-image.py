#!/usr/bin/env python3
"""Add the tools a project's own checks need to its worker image, and prove them before the image is used.

  worker-image.py tools  --project <checkout>
  worker-image.py build  --project <checkout> --base <worker image> [--tag <name>]
  worker-image.py check  --project <checkout> --image <worker image>

A worker runs without network, as nobody, on a read-only root. A check that needs `terraform` therefore needs the
binary and every provider package its lock files name already inside the image. `tools` prints what the project
needs. `build` downloads those, verifies each download against its published checksum (and a provider also
against the project's lock file), adds them to the base image, and then runs the preflight inside the new image
under a worker's own restrictions: every Terraform version answers, and every locked folder initialises and
validates with no network. A failed preflight fails the build and names no image. `check` exits 1 when the image
was built for a different set of tools than the project needs now, so it is rebuilt when the list changes.

The project declares its tools in .process/project.json:

  "workerTools": {"terraform": {"versions": ["1.11.0", "1.15.1"]}}

Without a declaration they are read from the repository: the Terraform versions its workflows set up, the oldest
version its modules allow, and the providers its lock files pin. The highest version is the one on PATH; each
version is also at /opt/process-tools/terraform/<version>/terraform.
"""
import argparse
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
RELEASES = "https://releases.hashicorp.com/terraform"
REGISTRY = "https://registry.terraform.io/v1/providers"
LABEL = "process.worker-tools"
# A worker's own restrictions (runtime/worker.py), so the preflight proves what a worker will meet.
WORKER = ["--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
          "--security-opt=no-new-privileges", "--user=65534:65534", "--pids-limit=256", "--cpus=1",
          "--env=HOME=/tmp", "--tmpfs=/tmp:rw,nosuid,nodev,size=512m"]


class Failure(Exception):
    pass


def tracked(root, *patterns):
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", *patterns],
                            capture_output=True, text=True)
    if listed.returncode:
        raise Failure("cannot list the project's tracked files: " + listed.stderr.strip())
    return [Path(root)/name for name in listed.stdout.split("\0") if name]


def order(versions):
    return sorted(set(versions), key=lambda text: tuple(map(int, text.split("."))))


def detected_versions(root):
    """The Terraform versions the repository itself runs its checks on: each its workflows set up by number, and
    the oldest its modules allow when a workflow sets one up at all."""
    named = []
    for workflow in tracked(root, ".github/workflows/*.yml", ".github/workflows/*.yaml"):
        named += re.findall(r"terraform_version:\s*['\"]?(" + VERSION.pattern + r")\b", workflow.read_text())
    floors = []
    for source in tracked(root, "*.tf"):
        for bound in re.findall(r"required_version\s*=\s*\"([^\"]*)\"", source.read_text()):
            floors += re.findall(r">=\s*(" + VERSION.pattern + ")", bound)
    if not named and not floors:
        return []
    return order(named + (order(floors)[:1] if floors else []))


def locked_providers(root):
    """Every provider version a tracked lock file pins: {(source, version): [zip sha256, ...]}."""
    found = {}
    block = re.compile(r'provider\s+"([^"]+)"\s*\{(.*?)\n\}', re.S)
    for lock in tracked(root, "*.terraform.lock.hcl", ".terraform.lock.hcl"):
        for source, body in block.findall(lock.read_text()):
            version = re.search(r'version\s*=\s*"(' + VERSION.pattern + r'[^"]*)"', body)
            if version:
                found.setdefault((source, version.group(1)), set()).update(re.findall(r'"zh:([0-9a-f]{64})"', body))
    return {key: sorted(value) for key, value in sorted(found.items())}


def locked_folders(root):
    return sorted({str(lock.parent.relative_to(root)) for lock in tracked(root, "*.terraform.lock.hcl", ".terraform.lock.hcl")})


def needed(root):
    """What the project's checks need in a worker: its declaration, or what the repository shows."""
    root = Path(root)
    project = root/".process"/"project.json"
    declared = (json.loads(project.read_text()) if project.is_file() else {}).get("workerTools")
    if declared is not None:
        terraform = declared.get("terraform") if isinstance(declared, dict) else None
        versions = (terraform or {}).get("versions", []) if isinstance(terraform, dict) or terraform is None else None
        if (not isinstance(declared, dict) or set(declared)-{"terraform"} or versions is None or set(terraform or {})-{"versions"}
                or not isinstance(versions, list) or any(not isinstance(v, str) or not VERSION.fullmatch(v) for v in versions)):
            raise Failure('workerTools must read {"terraform": {"versions": ["<major.minor.patch>", ...]}}')
        versions, origin = order(versions), "declared in .process/project.json"
    else:
        versions, origin = detected_versions(root), "read from the repository's workflows and modules"
    providers = locked_providers(root) if versions else {}
    return dict(origin=origin, terraform=versions,
                providers=[dict(source=source, version=version, zips=zips) for (source, version), zips in providers.items()],
                folders=locked_folders(root) if versions else [])


def digest(tools, arch):
    return hashlib.sha256(json.dumps([tools["terraform"], tools["providers"], arch], sort_keys=True).encode()).hexdigest()


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "process-worker-image"})
    with urllib.request.urlopen(request, timeout=300) as reply:
        return reply.read()


def terraform_binary(version, arch, get=fetch):
    name = f"terraform_{version}_linux_{arch}.zip"
    sums = get(f"{RELEASES}/{version}/terraform_{version}_SHA256SUMS").decode()
    wanted = next((line.split()[0] for line in sums.splitlines() if line.split()[1:] == [name]), None)
    package = get(f"{RELEASES}/{version}/{name}")
    if not wanted or hashlib.sha256(package).hexdigest() != wanted:
        raise Failure(f"Terraform {version} for linux_{arch} does not match its published checksum")
    return zipfile.ZipFile(io.BytesIO(package)).read("terraform")


def provider_package(row, arch, get=fetch):
    """One provider's package for this platform, as (file name, bytes). It must match the registry's checksum and,
    when the project's lock file records package checksums, be one of them."""
    host, namespace, kind = row["source"].split("/")
    if host != "registry.terraform.io":
        raise Failure(f"provider {row['source']} is not on the public registry and cannot be cached")
    meta = json.loads(get(f"{REGISTRY}/{namespace}/{kind}/{row['version']}/download/linux/{arch}"))
    package = get(meta["download_url"])
    found = hashlib.sha256(package).hexdigest()
    if found != meta["shasum"] or (row["zips"] and found not in row["zips"]):
        raise Failure(f"provider {row['source']} {row['version']} for linux_{arch} does not match the checksum "
                      "the registry and the project's lock file record")
    return meta["filename"], package


def stage(context, tools, arch, get=fetch):
    """Lay out the build context: one folder per Terraform version, the provider mirror, and its configuration."""
    context = Path(context)
    for version in tools["terraform"]:
        target = context/"tools"/"terraform"/version
        target.mkdir(parents=True)
        (target/"terraform").write_bytes(terraform_binary(version, arch, get))
        (target/"terraform").chmod(0o755)
    (context/"plugins").mkdir(exist_ok=True)
    for row in tools["providers"]:
        name, package = provider_package(row, arch, get)
        target = context/"plugins"/row["source"]
        target.mkdir(parents=True, exist_ok=True)
        (target/name).write_bytes(package)
    # Only the mirror: a provider it lacks fails at once with its name, instead of waiting on a network that is not there.
    (context/"terraformrc").write_text(
        'provider_installation {\n  filesystem_mirror {\n    path = "/opt/process-tools/terraform-plugins"\n  }\n}\n')


def preflight_script(tools):
    """The shell a worker-restricted container runs: every version answers, and every locked folder initialises
    and validates with no network. It works on a copy, as `terraform init` records this platform's package
    checksum in a lock file that lacks it."""
    lines = ["set -eu", "command -v terraform", "terraform version"]
    for version in tools["terraform"]:
        lines.append(f'/opt/process-tools/terraform/{version}/terraform version | grep -F "Terraform v{version}"')
    tops = sorted({folder.split("/")[0] for folder in tools["folders"]})
    lines.append("mkdir -p /work/src")
    for top in tops:
        lines.append('cp /workspace/*.tf /workspace/.terraform.lock.hcl /work/src/' if top == "." else
                     f'cp -R "/workspace/{top}" /work/src/')
    lines.append("find /work/src -name .terraform -type d -prune -exec rm -rf {} +")
    for folder in tools["folders"]:
        lines += [f'echo "== {folder}: init and validate offline"',
                  f'terraform -chdir="/work/src/{folder}" init -backend=false -input=false',
                  f'terraform -chdir="/work/src/{folder}" validate',
                  # One folder's unpacked providers at a time: seven copies do not fit a worker's scratch space.
                  f'rm -rf "/work/src/{folder}/.terraform"']
    return "\n".join(lines)+"\n"


def preflight(image, root, tools, run=subprocess.run):
    """Run the preflight under a worker's restrictions with the checkout read-only. The provider packages are
    unpacked into a scratch folder that allows execution, as a worker's writable checkout does."""
    argv = ["docker", "run", *WORKER, "--memory=1g", "--tmpfs=/work:rw,exec,nosuid,nodev,size=3g,uid=65534,gid=65534",
            "--mount", f"type=bind,source={Path(root).resolve()},target=/workspace,readonly",
            "--workdir=/workspace", image, "sh", "-c", preflight_script(tools)]
    result = run(argv, capture_output=True, text=True, timeout=1800)
    if result.returncode:
        raise Failure("the worker image failed its preflight and is not offered:\n"+(result.stdout+result.stderr)[-4000:])
    return result.stdout


def image_arch(image, run=subprocess.run):
    seen = run(["docker", "image", "inspect", "--format", "{{.Architecture}}", image], capture_output=True, text=True)
    if seen.returncode:
        raise Failure("the base image is not present on this machine: "+image)
    return {"aarch64": "arm64", "x86_64": "amd64"}.get(seen.stdout.strip(), seen.stdout.strip())


def build(root, base, tag=None, *, get=fetch, run=subprocess.run, out=print):
    tools = needed(root)
    if not tools["terraform"]:
        raise Failure("the project needs no worker tools: its base image is its worker image")
    arch = image_arch(base, run)
    mark = digest(tools, arch)
    template = Path(__file__).resolve().parent.parent/"templates"/"worker-tools.Dockerfile"
    if re.fullmatch(r"sha256:[0-9a-f]{64}", base):
        # A build cannot start from a bare image ID: give the registered image a local name to start from.
        named = "process-worker-base:"+base[7:19]
        if run(["docker", "tag", base, named], capture_output=True, text=True).returncode:
            raise Failure("the base image could not be named for the build: "+base)
        base = named
    with tempfile.TemporaryDirectory(prefix="worker-image-") as context:
        stage(context, tools, arch, get)
        shutil.copy(template, Path(context)/"Dockerfile")
        ids = Path(context)/"image-id"
        built = run(["docker", "build", "--pull=false", "--quiet", "--iidfile", str(ids),
                     "--build-arg", "BASE_IMAGE="+base, "--build-arg", "DEFAULT_TERRAFORM="+tools["terraform"][-1],
                     "--build-arg", "WORKER_TOOLS="+mark, *(["--tag", tag] if tag else []), context],
                    capture_output=True, text=True, timeout=3600)
        if built.returncode:
            raise Failure("the worker image did not build:\n"+built.stderr[-3000:])
        image = ids.read_text().strip()
    try:
        report = preflight(image, root, tools, run)
    except Failure:
        if tag:
            run(["docker", "image", "rm", tag], capture_output=True, text=True)
        raise
    out(report.rstrip())
    out(f"Worker tools ({tools['origin']}): Terraform {', '.join(tools['terraform'])}; "
        f"{len(tools['providers'])} provider packages for linux_{arch}")
    out("Worker image: "+image)
    return image


def check(root, image, run=subprocess.run):
    """Whether the image was built for the tools the project needs now: (current, reason)."""
    tools = needed(root)
    seen = run(["docker", "image", "inspect", "--format", "{{index .Config.Labels \""+LABEL+"\"}}", image],
               capture_output=True, text=True)
    if seen.returncode:
        raise Failure("the worker image is not present on this machine: "+image)
    built_for = seen.stdout.strip()
    if not tools["terraform"]:
        return True, "the project's checks need no added tools"
    if built_for == digest(tools, image_arch(image, run)):
        return True, "the worker image holds the tools the project needs: Terraform "+", ".join(tools["terraform"])
    return False, ("the worker image was built for other tools than the project needs now (Terraform "
                   + ", ".join(tools["terraform"])+f", {len(tools['providers'])} provider packages): build it again")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("tools", "build", "check"):
        command = commands.add_parser(name)
        command.add_argument("--project", required=True)
        if name == "build":
            command.add_argument("--base", required=True)
            command.add_argument("--tag")
        if name == "check":
            command.add_argument("--image", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "tools":
            print(json.dumps(needed(args.project), indent=1))
        elif args.command == "build":
            build(args.project, args.base, args.tag)
        else:
            current, reason = check(args.project, args.image)
            print(reason)
            return 0 if current else 1
    except (Failure, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print("worker-image: "+str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
