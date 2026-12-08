"""Select the project checkout for installed and repository-local train commands."""
import os
import json
from pathlib import Path
import re
import runpy

HOSTED_TRAIN_PREFIX = None
HOSTED_PR_POLICY = None
HOSTED_REPOSITORY = None


def metadata_policy():
    if HOSTED_PR_POLICY is not None:
        return HOSTED_PR_POLICY
    path = Path(__file__).resolve().parents[1] / "config.json"
    config = json.loads(path.read_bytes())
    return {**config["prMetadataPolicy"], "securityTarget": config["stageDefaults"]["security"]}


def shared_argument(word):
    """Resolve an installed-script marker without using the checkout, PATH or a user home."""
    if not word.startswith("@process/"):
        return word
    match = re.fullmatch(r"@process/scripts/([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)", word)
    directory = Path(__file__).resolve().parent
    if directory.name != "scripts" or not match:
        raise ValueError("shared script unavailable in this environment: " + word)
    program = directory / match[1]
    if program.resolve() != program or not program.is_file():
        raise ValueError("missing or invalid installed script: " + word)
    return str(program)


def effective_project(value):
    """Use the shared release settings for commands running from the installed kit."""
    directory = Path(__file__).resolve().parent
    kit = directory.parent
    if directory.name == "scripts" and (kit / "config.json").is_file() and (kit / "runtime/settings.py").is_file():
        settings = runpy.run_path(str(kit / "runtime/settings.py"))
        return settings["project_settings"](value)
    if directory.name != "scripts" or HOSTED_REPOSITORY is not None:
        if HOSTED_TRAIN_PREFIX is not None:
            value = {**value, "train": {"branchPrefix": HOSTED_TRAIN_PREFIX, **value.get("train", {})}}
        if HOSTED_REPOSITORY is not None and isinstance(value.get("repository"), dict):
            value = {**value, "repository": {**HOSTED_REPOSITORY, **value["repository"]}}
        return value
    return value


def project_file(scripts=None):
    override = os.environ.get("PROCESS_PROJECT_ROOT")
    if override is not None:
        root = Path(override)
        if not root.is_absolute():
            raise ValueError("PROCESS_PROJECT_ROOT must name an absolute checkout")
        return str(root / ".process/project.json")
    scripts = Path(scripts) if scripts is not None else Path(__file__).resolve().parent
    adjacent = scripts.parent / "project.json"
    kit = adjacent.parent
    shared = (kit / "release-manifest.json").is_file() or (
        (kit / "config.json").is_file() and (kit / "runtime/settings.py").is_file())
    if not shared and (adjacent.is_file() or kit.name == ".process"):
        return str(adjacent)
    current = Path.cwd()
    for root in (current, *current.parents):
        if (root / ".git").exists():
            return str(root / ".process/project.json")
    return str(adjacent)


def checkout_for(scripts):
    """Keep the repository-local invocation while allowing an installed release to select the project."""
    directory=Path(scripts).resolve()
    if directory.parent.name==".process" and not (directory.parent/"release-manifest.json").is_file():
        return str(directory.parent.parent)
    return str(Path(project_file(directory)).parent.parent)
