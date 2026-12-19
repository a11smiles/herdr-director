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

  "workerTools": {"terraform": {"versions": ["1.11.0", "1.15.1"]}, "limits": {"pids": 1024, "memoryMb": 4096}}

`limits` raises what a worker of this project may use, for checks that need more than the usual 256 processes and
1 GB. The build refuses limits above the ceiling in runtime/worker.py and writes them on the image, where the
worker launcher reads them.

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
BASE_LABEL = "process.worker-base"
# Kept equal to runtime/worker.py, which applies them again when a worker starts.
PIDS_CEILING, MEMORY_CEILING_MB = 4096, 8192
# A worker's own restrictions (runtime/worker.py), so the preflight proves what a worker will meet.
WORKER = ["--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
          "--security-opt=no-new-privileges", "--user=65534:65534", "--pids-limit=256", "--cpus=1",
          "--env=HOME=/tmp", "--tmpfs=/tmp:rw,nosuid,nodev,size=512m"]


# Installed in the image as `process-scratch`. A check that writes beside the files it reads cannot run in a
# read-only checkout, and `terraform init` rewrites a lock file that records no checksum for this platform.
SCRATCH = r'''#!/usr/bin/env python3
"""process-scratch <path>...  Copy the named checkout paths to a scratch folder a check may write in, and print it.

Run from the checkout. The copy is at /tmp/process-scratch with the same layout, so a script that finds its files
from its own place works there. Each Terraform lock file in the copy gains this platform's checksum for the
providers the image holds, so `terraform init` links them from the image's cache and changes nothing."""
import json, re, shutil, sys
from pathlib import Path

def complete(lock, hashes):
    text = lock.read_text()
    def block(match):
        body = match.group(0)
        version = re.search(r'version\s*=\s*"([^"]+)"', body)
        wanted = hashes.get(match.group(1)+" "+(version.group(1) if version else ""))
        if not wanted or '"'+wanted+'"' in body:
            return body
        return re.sub(r'(hashes\s*=\s*\[\n)', lambda found: found.group(1)+'    "'+wanted+'",\n', body, count=1)
    lock.write_text(re.sub(r'provider\s+"([^"]+)"\s*\{.*?\n\}', block, text, flags=re.S))

def main(paths, target=Path("/tmp/process-scratch"), hashes=Path("/opt/process-tools/terraform-cache/hashes.json")):
    if not paths:
        sys.exit(__doc__)
    known = json.loads(hashes.read_text()) if hashes.is_file() else {}
    for name in paths:
        source = Path(name)
        if source.is_absolute() or ".." in source.parts or not source.exists():
            sys.exit("process-scratch: name a path inside the checkout: "+name)
        copy = target/source
        copy.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, copy, symlinks=True, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(".terraform", "node_modules", ".git"))
        else:
            shutil.copy2(source, copy)
    for lock in target.rglob(".terraform.lock.hcl"):
        complete(lock, known)
    print(target)

if __name__ == "__main__":
    main(sys.argv[1:])
'''


class Failure(Exception):
    pass


def package_hash(folder):
    """Terraform's `h1:` checksum of an unpacked provider package: the names and contents of its files."""
    import base64
    lines = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(folder).as_posix()}\n"
                    for path in sorted(p for p in Path(folder).rglob("*") if p.is_file()))
    return "h1:"+base64.b64encode(hashlib.sha256(lines.encode()).digest()).decode()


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
        limits = declared.get("limits", {}) if isinstance(declared, dict) else None
        if (not isinstance(declared, dict) or set(declared)-{"terraform", "limits"} or versions is None or set(terraform or {})-{"versions"}
                or not isinstance(versions, list) or any(not isinstance(v, str) or not VERSION.fullmatch(v) for v in versions)
                or not isinstance(limits, dict) or set(limits)-{"pids", "memoryMb"}
                or any(type(v) is not int or v < 1 for v in limits.values())):
            raise Failure('workerTools must read {"terraform": {"versions": ["<major.minor.patch>", ...]}, '
                          '"limits": {"pids": <count>, "memoryMb": <megabytes>}}')
        if limits.get("pids", 0) > PIDS_CEILING or limits.get("memoryMb", 0) > MEMORY_CEILING_MB:
            raise Failure(f"workerTools limits exceed what a worker may have: at most {PIDS_CEILING} processes "
                          f"and {MEMORY_CEILING_MB} MB")
        versions, origin = order(versions), "declared in .process/project.json"
    else:
        versions, origin, limits = detected_versions(root), "read from the repository's workflows and modules", {}
    providers = locked_providers(root) if versions else {}
    return dict(origin=origin, terraform=versions, limits=limits,
                providers=[dict(source=source, version=version, zips=zips) for (source, version), zips in providers.items()],
                folders=locked_folders(root) if versions else [])


def digest(tools, arch):
    return hashlib.sha256(json.dumps([tools["terraform"], tools["providers"], arch, tools.get("limits") or {}],
                                     sort_keys=True).encode()).hexdigest()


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
    (context/"cache").mkdir(exist_ok=True)
    hashes = {}
    for row in tools["providers"]:
        name, package = provider_package(row, arch, get)
        target = context/"plugins"/row["source"]
        target.mkdir(parents=True, exist_ok=True)
        (target/name).write_bytes(package)
        # The same package unpacked, as Terraform's plugin cache: `init` links to it instead of unpacking a copy
        # of each provider into every folder, so a check runs from a small scratch copy that need not allow
        # execution.
        cached = context/"cache"/row["source"]/row["version"]/f"linux_{arch}"
        cached.mkdir(parents=True)
        with zipfile.ZipFile(io.BytesIO(package)) as archive:
            for member in archive.namelist():
                if member.endswith("/") or member.startswith("/") or ".." in Path(member).parts:
                    continue
                (cached/member).parent.mkdir(parents=True, exist_ok=True)
                (cached/member).write_bytes(archive.read(member))
                (cached/member).chmod(0o755)
        hashes[row["source"]+" "+row["version"]] = package_hash(cached)
    (context/"cache"/"hashes.json").write_text(json.dumps(hashes, sort_keys=True))
    (context/"process-scratch").write_text(SCRATCH)
    (context/"process-scratch").chmod(0o755)
    # Only the mirror: a provider it lacks fails at once with its name, instead of waiting on a network that is not there.
    (context/"terraformrc").write_text(
        'provider_installation {\n  filesystem_mirror {\n    path = "/opt/process-tools/terraform-plugins"\n  }\n}\n')


def preflight_script(tools):
    """The shell a worker-restricted container runs with the checkout read-only, as QA and reviewers have it:
    every version answers, and every locked folder initialises and validates from the scratch copy with no network
    and nothing unpacked."""
    lines = ["set -eu", "command -v terraform", "terraform version"]
    for version in tools["terraform"]:
        lines.append(f'/opt/process-tools/terraform/{version}/terraform version | grep -F "Terraform v{version}"')
    tops = sorted({folder.split("/")[0] for folder in tools["folders"]})
    lines.append("scratch=$(process-scratch "+" ".join(f'"{top}"' for top in tops)+")")
    for folder in tools["folders"]:
        lines += [f'echo "== {folder}: init and validate offline"',
                  f'terraform -chdir="$scratch/{folder}" init -backend=false -input=false -lockfile=readonly',
                  f'terraform -chdir="$scratch/{folder}" validate']
    return "\n".join(lines)+"\n"


def preflight(image, root, tools, run=subprocess.run):
    """Run the preflight under a worker's restrictions: no network, read-only root and checkout, and only the
    worker's own small /tmp to write in."""
    argv = ["docker", "run", *WORKER, "--memory=1g",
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


def label(image, name, run=subprocess.run):
    seen = run(["docker", "image", "inspect", "--format", "{{index .Config.Labels \""+name+"\"}}", image],
               capture_output=True, text=True)
    if seen.returncode:
        raise Failure("the worker image is not present on this machine: "+image)
    return seen.stdout.strip()


def build(root, base, tag=None, *, get=fetch, run=subprocess.run, out=print):
    tools = needed(root)
    if not tools["terraform"]:
        raise Failure("the project needs no worker tools: its base image is its worker image")
    # An image this script built is rebuilt from the image it was built on, never stacked on itself.
    below = label(base, BASE_LABEL, run)
    if re.fullmatch(r"sha256:[0-9a-f]{64}", below):
        base = below
    origin = base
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
                     "--build-arg", "WORKER_TOOLS="+mark, "--label", BASE_LABEL+"="+origin,
                     *(["--label", f"process.worker-pids={tools['limits']['pids']}"] if tools["limits"].get("pids") else []),
                     *(["--label", f"process.worker-memory-mb={tools['limits']['memoryMb']}"] if tools["limits"].get("memoryMb") else []),
                     *(["--tag", tag] if tag else []), context],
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
    built_for = label(image, LABEL, run)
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
