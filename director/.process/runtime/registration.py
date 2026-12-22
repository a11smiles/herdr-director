"""Bind a checkout to the machine's existing broker authorities and registered harness profiles."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile

from .authority import Authority
from .config import broker_config,private_configuration,project_binding
from .contracts import project_targets as configured_targets
from .dispatch import Refused,new_state
from .harness import launch_argv
from .journal import Journal,SignedJournal
from .promotion_matrix import matrix_image
from .receipts import ObservedHead
from .settings import shared_settings
from .train_source import git


STAGE_TARGETS = {
    "refinement":("claude","application-architect","Refine the assigned written criteria into a scoped plan."),
    "plan":("codex","codex-plan-reviewer","Decide whether the plan satisfies exactly the written criteria."),
    "development":("claude","developer","Implement the approved scope, starting with the failing test."),
    "conformance":("codex","codex-plan-reviewer","Check conformance to the approved scope and written criteria."),
    "qa":("codex","codex-qa-analyst","Independently verify each written criterion and project delivery gate."),
    "completion":("claude","application-architect","Prepare the Task's PR from the approved head and independent QA evidence."),
    "backlog-filing":("claude","application-architect","Scope a separate backlog Requirement for one incidental finding."),
    "question-sweep":("claude","business-analyst","Assess the owner's answer to a backlog Question."),
    "coaching":("claude","performance-coach","Review the assigned project window and return evidence-based coaching."),
    "requirement-review":("claude","business-analyst","Verify Requirement scope, child coverage and owner decisions."),
    "requirement-acceptance":("claude","business-analyst","Verify a Requirement's own criteria after its Tasks landed, and mark it done."),
    "prior-work-review":("claude","business-analyst","Compare each Task criterion to pinned delivered and in-flight work."),
    "iteration-conflict-review":("claude","business-analyst","Check the selected iteration for conflicting Task ownership or scope."),
    "governor":("codex","governor","Decide the implementation dispute from the supplied evidence."),
    "security":("codex","codex-reviewer","Perform the project's intermediate security assessment."),
    "delivery-review":("codex","codex-reviewer","Assess the completed Task at its verified PR head."),
    "principal-review":("claude","principal-security-architect","Assess the assembled train at the configured risk threshold."),
}


def overlay_target(base, selection):
    target = dict(base)
    if selection.get("harness", target.get("harness")) != target.get("harness"):
        target.pop("model", None)
    target.update(selection)
    return target


def worker_targets(profile,project):
    registered = profile["harnesses"]
    stage_defaults = shared_settings().get("stageDefaults", {})
    overrides = profile.get("stageTargets",{})
    project_targets=configured_targets(project)
    provenance={"train-provenance","promotion-provenance"}
    if set(overrides)-STAGE_TARGETS.keys()-provenance:
        raise Refused("unknown stage in the registered worker profile")
    result = {}
    stages=dict(STAGE_TARGETS)
    for stage in sorted(provenance):
        stages[stage]=STAGE_TARGETS["delivery-review"]
    for stage,(default,role,brief) in stages.items():
        parent="delivery-review" if stage in provenance else stage
        chosen=project_targets.get(stage,{})
        selected={"harness":default}
        for settings in (overrides,project_targets):
            selected=overlay_target(selected,settings.get(parent,{}))
            if stage!=parent:
                selected=overlay_target(selected,settings.get(stage,{}))
        harness = selected.get("harness",default)
        if harness not in registered or harness not in {"claude","codex","copilot"}:
            raise Refused("missing registered harness for "+stage)
        if (stage in {"plan","conformance","governor","security","delivery-review","principal-review"}
                and harness!=default and "harness" not in chosen):
            raise Refused("worker does not match the required harness for "+stage)
        spec = dict(registered[harness],harness=harness,role=selected.get("role",role),brief=brief)
        if "localInference" not in spec:
            spec["hostedWorker"] = True
        model = selected.get("model",spec.get("model"))
        fallback = stage_defaults.get(stage, {})
        if model is None and fallback.get("harness") == harness and (not fallback.get("hostedOnly") or spec.get("hostedWorker")):
            model = fallback.get("model")
        if stage=="governor":
            model=chosen.get("model","gpt-6.2-astra" if harness=="codex" else model)
            if not model:
                raise Refused("the Governor needs a registered model identity")
            spec["role"]="governor"
        if stage=="security" and "model" not in chosen:
            model = project.get("prMetadata",{}).get("security",{}).get("intermediateModel",model)
        if stage=="principal-review" and "alternateModels" in selected:
            spec["alternateModels"] = selected["alternateModels"]
        if parent=="delivery-review" and harness=="codex":
            spec["role"] = project.get("codex",{}).get("reviewer",role)
        if harness!=default and spec["role"]==role and role.startswith(default+"-"):
            spec["role"]=harness+role[len(default):]
        if model:
            spec["model"] = model
        if stage!="governor":
            launch_argv(harness,spec["role"],brief,model)
        result[stage] = spec
    return result


def registered_remote(binding,profile):
    origin = git(binding["root"],"remote","get-url","origin")
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?",origin)
    if match and match[1].casefold()==binding["slug"].casefold():
        return origin
    # Private Git deployments can register their transport and project identity once on the host.
    approved = profile.get("projectRemotes",{}).get(binding["slug"])
    if approved and approved==origin:
        return approved
    raise Refused("checkout origin differs from the registered repository identity")


# The one list of the hosted validator's scripts, written under `.github/process-validator/`. The hosted runner has
# these files alone, so every script the validator imports belongs here; the workflow templates copy the folder's
# files, the measurement key (train_measure.KIT_FILES) and the installation guide name this list.
VALIDATOR_SCRIPTS = ("agent_logs.py", "narrow_check.py", "pr-metadata.py", "train_project.py")
# The ways a hand-edited workflow copies the whole validator folder (every script, whatever the set is): a glob of its
# .py files, a copy of the folder itself, or a shell copy of its files. A workflow this does not recognise is refused,
# not guessed at: the update pull request is checked by the workflow on the default branch (pull_request_target), so
# a wrong acceptance would be found only after the merge, by every later pull request's check.
COPIES_FOLDER = re.compile(
    rb"""\.glob\(\s*["']\*\.py["']\s*\)"""
    rb"""|copytree\(\s*(?:trusted|Path\(\s*["']\.github/process-validator/?["']\s*\)|["']\.github/process-validator/?["'])\s*,"""
    rb"""|\bcp\b[^\n]*\.github/process-validator/(?:\*\.py|\*|\.)(?=["'\s,\]])""")


def previous_validator(root, path):
    previous = {
        ".github/process-validator/config.json": {"c2f6b390559a407754caedf75f0864bd4b7f801c6c5563199d14ee3ead15d66e"},
        ".github/workflows/trusted-train.yml": {"17cc2f63eb90eafac6b88392a8a1c736b574c0138a4a78b8928ae91981e19583",
                                                "72ce8bf3e89d7706c167fac1cf5bbfd230347a902dbff71e5ec7f6e0aa719916",
                                                "f3d1d8d6ba2329451a29a88e1ac4ac35e361264a22791120963d67d3f5bc4d67",
                                                "7184ddba35e23a5f7fbef9bed0aaa4dda1580006acb5cc2f9448ae781cefb2d4"},
        ".github/workflows/pr-metadata.yml": {"3191d579892f472be37335efe1a33dad573a1f0dd518289a660c39972027248f",
                                             "a82da9252f9309f2d2e5ba12c80e3cc9e9caac0c54a9bd96b13e6898e943a7a9",
                                             "9e34ff883eec9c8a1ca68f7d7849cd36d557847aa1f8c32d297392f045962792",
                                             "10e72ff7af09ec850b0e33f6b33b5a972c01cb5e0dc3ce6ed23d3b15e72d450e",
                                             "84846cd14b5be9320972659f70a83129a022627738a5f3cb9911fed30c86a54b",
                                             "aaf303d70bce46f4e7b2a40ca93b18c9c940a3a1b579f36c4fdbd3f6b9213130",
                                             "9b0f2d8e8dbe0d71f9767bcafba69ba85c8d55018db550a894c7e217ff71b7db",
                                             "84705faeb2fdc07acdf1cf6ef2b6f0e4ef439ea1b5ff5e70dc2b816d6d14a418"},
        ".github/process-validator/agent_logs.py": {"41e1a7ff009b97eae0da151d028a952c7d3e393e5b86128bbf499e60b00901dd",
                                                   "4bde3ccc5d2898d42020b830da2f967ec459a97f0cdb3f2ea76e094e83aa4ab7",
                                                   "03bd15577afb27b13a340b977335c907b765deff252d6ea84f303ef2ecfd7948"},
        ".github/process-validator/train_project.py": {"445b21b1b0570f415cf8f806fc16602b983e2d60dc2738136c6bfb0ae4af8959",
                                                    "40b8c21c5cbf2b8c8eab746b452ecf87fe90c48e539baefe71a222108408e855",
                                                    "cdb290f884d8db7f52bd446936fbc284d30650b1ba2a76a268c60579bcf41c86",
                                                    "7f8310af63999a8f5d3eac03ff2b567d534b3491fe14301ddff7cf1039a5cf6d",
                                                    "5a25229c5a0596021d0f47868d3fb1cfce48974e77103de3233119f71fd99959"},
        ".github/process-validator/pr-metadata.py": {"66e59cf563bed5fd28995c66995749c67e2d3f29163b6537182aba41751e903d",
                                                   "0b44a5785d82c067d3a2d2c579ad7c17465f6f631a7cd1bcb7cc0d1e87f37a95",
                                                   "52422fcdc874fbbb87a55705582447265bd2b410c34892a0955213c526100161",
                                                   "c1f4df0a7285c912189c7ce9582030bde0cbe00e4f045276344f12899c619832",
                                                   "0107c2e5f2860a0e747a3cff11d3b68c88e51d965b1e722e771008939c298b88",
                                                   "9d9be11d8af8868f3033108e853c52dd86546afccb54071dd9882764c892451e",
                                                   "1b5a9f023dc22b10adba018dd1831579e7c28e3bb11b62f85233b5b8e1bcee68",
                                                   "c0a7006ce8557c08813573a2b55c1ed19efcda695a0597694808490beb30cc2f",
                                                   "2c0810f56e0b5655a37394e095a172b0a18d760c52b9425a9ce4fbff86563f96",
                                                   "4f306d97bf8186d26868cf70ff3a11c08dda0b7a3794eba414a2f42f5d0fe831"},
    }
    name=path.relative_to(root).as_posix()
    digests=previous.get(name,set())
    if not digests or path.is_symlink() or not path.is_file():
        return False
    data=path.read_bytes()
    if hashlib.sha256(data).hexdigest() in digests:
        return True
    if name==".github/workflows/pr-metadata.yml":
        normalized=re.sub(rb'(?m)^(          KIT_TAG: ")process-kit-[a-f0-9]{8,64}("$)',rb'\1\2',data)
        normalized=re.sub(rb'(?m)^(          KIT_SHA256: ")[a-f0-9]{64}("$)',rb'\1\2',normalized)
        return hashlib.sha256(normalized).hexdigest() in {
            "e00c9a1b922dfe03425f2a0176ea422cbc403c40f7345a88be264112c4e4979e",
            "3614e911591ec0cad8193e86294a89c942db1061867e4316527d62adb67355de",
            "280b6ed9751f783f94151664362b36830453318bc165e834a8c17c09e6917cb3",
            "3461e447ff0b10a11f1b03e9e4f85b832caa1d71c30464c1eb9138761e6e023e",
        }
    return False


def committed_unchanged(root, path):
    """True when `path` is a regular file whose bytes equal the blob committed at HEAD: nothing in it can be lost,
    because the copy stays recoverable from history."""
    if path.is_symlink() or not path.is_file():
        return False
    try:
        committed = subprocess.run(
            ["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-C", str(root), "cat-file", "blob",
             "HEAD:" + path.relative_to(root).as_posix()],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        return committed.returncode == 0 and committed.stdout == path.read_bytes()
    except (OSError, subprocess.SubprocessError):
        return False


def replaceable_validator(root, path):
    """An existing validator file that differs from the bundled one may be replaced when it is a known earlier kit
    version or an unedited committed copy; a symlink, a non-file or a locally edited file never is."""
    return previous_validator(root, path) or committed_unchanged(root, path)


def differs_message(root, path):
    name = path.relative_to(root).as_posix()
    if path.is_symlink() or (path.exists() and not path.is_file()):
        advice = "it is a link or folder; replace it with a regular file or remove it"
    else:
        advice = ("it has changes that are not committed (or is not tracked); commit it, or discard them with "
                  "`git checkout -- " + name + "`, or move it aside")
    return "project validator differs from the bundled file: " + name + " (" + advice + ", then install again)"


def project_validator_files(root, *, strict=True):
    """The files init-project writes. With `strict` (init-project, which writes in place) a file that differs from the
    kit's and from every earlier kit version is refused; the update pull request passes strict=False and delivers it
    as a reviewable change instead. Path safety is checked either way."""
    kit = Path(__file__).resolve().parents[1]
    assets = {root/".github/process-validator"/name: (kit/"scripts"/name).read_bytes()
              for name in VALIDATOR_SCRIPTS}
    # Hosted runners have no machine install. Pin their shared settings from this release.
    helper = root / ".github/process-validator/train_project.py"
    config = json.loads((kit / "config.json").read_bytes())
    for name, value in (("HOSTED_TRAIN_PREFIX", config["train"]["branchPrefix"]),
                        ("HOSTED_REPOSITORY", config["repository"]),
                        ("HOSTED_PR_POLICY", {**config["prMetadataPolicy"], "securityTarget": config["stageDefaults"]["security"]})):
        marker = f"\n{name} = None\n".encode()
        if assets[helper].count(marker) != 1:
            raise Refused("unexpected hosted configuration adapter")
        assets[helper] = assets[helper].replace(marker, f"\n{name} = {value!r}\n".encode())
    assets[root/".github/workflows/trusted-train.yml"] = (kit/"templates/trusted-train.yml").read_bytes()
    # Upgrade the ordinary metadata check only in projects that already use its known managed workflow.
    workflow=root/".github/workflows/pr-metadata.yml"
    ordinary=(kit/"templates/ordinary-pr-metadata.yml").read_bytes()
    if workflow.is_file() and not workflow.is_symlink():
        prior=workflow.read_bytes()
        tag=re.search(rb'(?:gh release download |KIT_TAG: ")(process-kit-[a-f0-9]{8,64})',prior)
        digest=re.search(rb'(?:echo "|KIT_SHA256: ")([a-f0-9]{64})',prior)
        if tag and digest:
            ordinary=ordinary.replace(b'KIT_TAG: ""',b'KIT_TAG: "'+tag[1]+b'"').replace(
                b'KIT_SHA256: ""',b'KIT_SHA256: "'+digest[1]+b'"')
        if not (previous_validator(root,workflow) or prior==ordinary) and b"process-validator" in prior and not (
                COPIES_FOLDER.search(prior) or all(name.encode() in prior for name in VALIDATOR_SCRIPTS)):
            missing = ", ".join(name for name in VALIDATOR_SCRIPTS if name.encode() not in prior)
            raise Refused(f"update refused: workflow pr-metadata.yml was hand-edited and does not copy {missing}, so the new "
                          "pr-metadata.py would fail with ModuleNotFoundError; restore it from templates/ordinary-pr-metadata.yml "
                          "or copy every .py of .github/process-validator")
        if previous_validator(root,workflow) or prior==ordinary:
            if not (tag and digest):
                for path in ("config.json", "runtime/settings.py"):
                    assets[root/".github/process-validator"/path]=(kit/path).read_bytes()
                for name in ("board.py","criteria.py","delivery-check.sh","delivery_check.py","set_status.py"):
                    assets[root/".github/process-validator/commands"/name]=(kit/"scripts"/name).read_bytes()
            assets[workflow]=ordinary
    for path, content in assets.items():
        if path.resolve() != path or any(p.exists() and not p.is_dir() for p in (path.parent, root/".github")):
            raise Refused("invalid project validator path: "+str(path.relative_to(root))+
                          " (it or a folder above it is a link, or a file stands where a folder belongs; replace it with a regular file or folder, then install again)")
        if path.exists() and (not path.is_file() or (strict and path.read_bytes() != content and not replaceable_validator(root, path))):
            raise Refused(differs_message(root, path))
    return assets


def install_tool_protections(root, project):
    """Add project-selected external heavy-run files to Claude's local file protections."""
    runs = project.get("heavyRuns", {})
    protected = project.get("sandbox", {}).get("writeProtected", [])
    candidates = list(protected)
    candidates.append(runs.get("projectScript", ""))
    for words in runs.get("commands", []):
        candidates.extend(words)
    names = set()
    for word in candidates:
        if not isinstance(word, str):
            continue
        name = word.removeprefix("./")
        file = root / name
        declared = word in protected and word.startswith("./") and file.is_file()
        if not name.startswith("tools/") and not declared:
            continue
        if not re.fullmatch(r"(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+", name) or ".." in name.split("/") or file.resolve() != file or not file.is_file():
            raise Refused("invalid heavy-run project file: " + name)
        names.add(name)
    if not names:
        return False
    path = root / ".claude/settings.local.json"
    if path.resolve() != path or (path.exists() and not path.is_file()):
        raise Refused("unsafe local Claude settings path")
    path.parent.mkdir(exist_ok=True)
    # Serialize repeated installs without creating a second settings file.
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        original = path.read_bytes() if path.exists() else None
        settings = json.loads(original) if original is not None else {}
        deny_write = settings.setdefault("sandbox", {}).setdefault("filesystem", {}).setdefault("denyWrite", [])
        deny_edit = settings.setdefault("permissions", {}).setdefault("deny", [])
        if not isinstance(deny_write, list) or not isinstance(deny_edit, list):
            raise Refused("invalid local Claude file protections")
        changed = False
        for name in sorted(names):
            for entries, rule in ((deny_write, "./" + name), (deny_edit, "Edit(/" + name + ")")):
                if rule not in entries:
                    entries.append(rule)
                    changed = True
        # In the host's Claude sandbox, protect the code used by outside-sandbox test entry points.
        installed = str(Path.home().resolve() / ".process")
        for entries, rule in ((deny_write, installed), (deny_edit, "Edit(/" + installed + "/**)")):
            if rule not in entries:
                entries.append(rule)
                changed = True
        if not changed:
            return False
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write((json.dumps(settings, indent=2) + "\n").encode())
            tmp.flush()
            os.fsync(tmp.fileno())
        try:
            if (path.read_bytes() if path.exists() else None) != original:
                raise Refused("local Claude settings changed during installation")
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        return True
    finally:
        os.close(directory)


def initialize_project(checkout, slug):
    """Install project configuration and the hosted validator, publishing the workflow last."""
    root = Path(git(checkout, "rev-parse", "--show-toplevel")).resolve(strict=True)
    if root != Path(checkout).resolve(strict=True):
        raise Refused("select the root of the repository checkout")
    registered_remote({"root": root, "slug": slug}, {})
    folder = root / ".process"
    target = folder / "project.json"
    if folder.is_symlink() or target.is_symlink():
        raise Refused("project configuration must be inside the selected checkout")
    assets = project_validator_files(root)
    result = {"path": str(target), "created": False, "installed": []}
    if not target.exists():
        refs = git(root, "ls-remote", "--symref", "origin", "HEAD").splitlines()
        branches = [line[len("ref: refs/heads/"):-len("\tHEAD")] for line in refs
                    if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD")]
        if len(branches) != 1 or not branches[0]:
            raise Refused("origin has no default branch yet")
        defaults = {"repository": {"slug": slug}}
        if branches[0] != shared_settings()["repository"]["defaultBranch"]:
            defaults["repository"]["defaultBranch"] = branches[0]
        folder.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, mode="w") as draft:
            json.dump(defaults, draft, indent=2)
            draft.write("\n")
            draft.flush()
            os.fsync(draft.fileno())
            try:
                os.link(draft.name, target)
                result["created"] = True
            except FileExistsError:
                pass
    binding = project_binding(root)
    if binding["slug"].casefold() != slug.casefold():
        raise Refused("existing project configuration belongs to another repository")
    anchor = folder / "journal.allowed-signers"
    if anchor.is_symlink() or (anchor.exists() and not anchor.is_file()):
        raise Refused("invalid project journal signer path")
    if not anchor.is_file():
        registered = broker_config(binding["slug"])
        profile = (private_configuration(registered) if registered.exists() or registered.is_symlink()
                   else broker_profile(Path.home()/".process", None))
        install_journal_anchor(root, profile["allowedSigners"])
        result["installed"].append(".process/journal.allowed-signers")
    if install_tool_protections(root, binding["project"]):
        result["installed"].append(".claude/settings.local.json")
    for path, content in assets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.is_file() and not path.is_symlink() and path.read_bytes() == content:
            continue
        with tempfile.NamedTemporaryFile(dir=path.parent) as draft:
            draft.write(content)
            draft.flush()
            os.fchmod(draft.fileno(), 0o644)
            os.fsync(draft.fileno())
            try:
                os.link(draft.name, path)
                result["installed"].append(path.relative_to(root).as_posix())
            except FileExistsError:
                if path.is_file() and not path.is_symlink() and path.read_bytes() != content and replaceable_validator(root, path):
                    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as update:
                        update.write(content)
                        update.flush()
                        os.fchmod(update.fileno(),0o644)
                        os.fsync(update.fileno())
                    os.replace(update.name,path)
                    result["installed"].append(path.relative_to(root).as_posix())
                    continue
                if path.is_symlink() or not path.is_file() or path.read_bytes() != content:
                    raise Refused(differs_message(root, path))
    return result


BROKER_FIELDS = ("machine","allowedSigners","signingKey","directorSigningKey","governorSigningKey","installedHerdr","workerImage","director")


def broker_profile(home,profile_path):
    if profile_path is not None:
        return private_configuration(profile_path)
    target=home/"broker-profile.json"
    if not target.exists() and not target.is_symlink():
        legacy=home/"machine.json"
        if not legacy.exists():
            raise Refused("missing owner-private broker profile: "+str(target))
        old=private_configuration(legacy)
        if not isinstance(old,dict) or not {*BROKER_FIELDS,"harnesses"}<=old.keys():
            raise Refused("missing owner-private broker profile: "+str(target))
        # Preserve the previous default before Herdr next replaces its endpoint catalog.
        # A simultaneous registration may already have published the canonical copy.
        with tempfile.NamedTemporaryFile(dir=home,mode="w") as candidate:
            json.dump(old,candidate)
            candidate.flush()
            os.fsync(candidate.fileno())
            try:
                os.link(candidate.name,target)
            except FileExistsError:
                pass
    return private_configuration(target)


def journal_rules_api(path, body=None):
    command = ["gh", "api", path]
    if body is not None:
        command += ["--method", "POST", "--input", "-"]
    elif path.endswith(("/rulesets", "/rules/branches/process-state", "/keys")):
        command += ["--paginate", "--slurp"]
    result = subprocess.run(command, input=json.dumps(body) if body is not None else None,
                            text=True, capture_output=True, timeout=60)
    if result.returncode:
        raise Refused("unable to verify GitHub journal protection: " + result.stderr.strip())
    value = json.loads(result.stdout)
    return [row for page in value for row in page] if "--slurp" in command else value


def protect_journal(slug, api=journal_rules_api, *, previous=None):
    """Provision one repository-owned rule scoped to the journal. Do not edit existing rules."""
    path = f"repos/{slug}/rulesets"
    if previous is not None:
        check = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/pr-metadata.py"))["verify_journal_protection"]
        try:
            # This registration step verifies branch integrity. Commissioning
            # separately enrolls the writer before publishing the signed proof.
            check(slug, previous, api, require_writer=False)
            return previous
        except ValueError:
            # Registration can recertify changed settings only after verifying the
            # independently witnessed journal head and the administrator-visible policy.
            pass
    policy = dict(name="Herdr process journal", target="branch", enforcement="active", bypass_actors=[],
                  conditions={"ref_name": {"include": ["refs/heads/process-state"], "exclude": []}},
                  rules=[{"type": "non_fast_forward"}, {"type": "deletion"}])
    expected = {r["type"] for r in policy["rules"]}
    effective_path = f"repos/{slug}/rules/branches/process-state"
    groups = {}
    for row in api(effective_path):
        groups.setdefault(row["ruleset_id"], set()).add(row["type"])
    for rule_id, types in groups.items():
        if not expected <= types:
            continue
        rule = api(f"{path}/{rule_id}")
        if (rule.get("source", "").casefold() == slug.casefold() and rule.get("target") == "branch"
                and rule.get("enforcement") == "active" and rule.get("bypass_actors") == []
                and type(rule_id) is int and isinstance(rule.get("updated_at"), str) and rule["updated_at"]):
            return {"ruleset": rule_id, "updatedAt": rule["updated_at"]}
    def matching():
        return [r for r in api(path) if r.get("name") == policy["name"] and
                r.get("source_type") == "Repository" and r.get("source", "").casefold() == slug.casefold()]
    candidates = matching()
    if not candidates:
        try:
            api(path, policy)
        except Refused:
            # Another registration may have created the rule while this request was in flight.
            if not matching():
                raise
        candidates = matching()
    if len(candidates) != 1:
        raise Refused("the project requires one identifiable Herdr process journal ruleset")
    rule_id = candidates[0]["id"]
    rule = api(f"{path}/{rule_id}")
    if any(rule.get(key) != policy[key] for key in ("target", "conditions", "enforcement", "bypass_actors")):
        raise Refused("the journal ruleset must be active, branch-specific, and verifiable with no bypass actors")
    effective = api(effective_path)
    if not expected <= {r["type"] for r in effective if r.get("ruleset_id") == rule_id}:
        raise Refused("GitHub has not applied journal protection against deletion and non-fast-forward updates")
    if type(rule_id) is not int or not isinstance(rule.get("updated_at"), str) or not rule["updated_at"]:
        raise Refused("GitHub did not identify the verified journal protection revision")
    return {"ruleset": rule_id, "updatedAt": rule["updated_at"]}


def protect_writer(slug, api=journal_rules_api):
    """Restrict updates separately so the writer cannot bypass append-only protection."""
    endpoint = f"repos/{slug}/rulesets"
    name = "Herdr process journal writer"
    scope = {"ref_name": {"include": ["refs/heads/process-state"], "exclude": []}}
    bypass = [{"actor_type": "DeployKey", "actor_id": None, "bypass_mode": "always"}]
    desired = dict(name=name, target="branch", enforcement="active", conditions=scope,
                   rules=[{"type": "update"}], bypass_actors=bypass)
    def matching():
        return [r for r in api(endpoint) if r.get("name") == name and r.get("source_type") == "Repository"
                and r.get("source","").casefold() == slug.casefold()]
    candidates = matching()
    if not candidates:
        try:
            api(endpoint, desired)
        except Refused:
            if not matching():
                raise
        candidates = matching()
    if len(candidates) != 1:
        raise Refused("expected one repository journal writer policy")
    rule_id = candidates[0]["id"]
    rule = api(f"{endpoint}/{rule_id}")
    if (any(rule.get(key) != desired[key] for key in ("target","enforcement","conditions"))
            or rule.get("bypass_actors") != bypass or type(rule_id) is not int or not rule.get("updated_at")
            or not any(row.get("ruleset_id") == rule_id and row.get("type") == "update"
                       for row in api(f"repos/{slug}/rules/branches/process-state"))):
        raise Refused("repository journal updates must be restricted to its broker deploy credentials")
    return {"ruleset": rule_id, "updatedAt": rule["updated_at"]}


def install_journal_writer(journal, slug, authorized, api=journal_rules_api):
    """Enroll this machine and record the active writers authorized by repository administrators."""
    folder = journal.cache / "process-writer"
    folder.mkdir(mode=0o700, exist_ok=True)
    key = folder / "identity"
    if not key.exists():
        subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-C","Herdr journal","-f",str(key)],check=True)
    identity = subprocess.check_output(["ssh-keygen","-y","-f",str(key)], text=True).strip()
    identity = " ".join(identity.split()[:2])
    def fingerprint(pub):
        return hashlib.sha256(" ".join(pub.split()[:2]).encode()).hexdigest()
    digest = fingerprint(identity)
    endpoint = f"repos/{slug}/keys"
    def writable():
        return {fingerprint(row["key"]) for row in api(endpoint) if not row["read_only"]}
    if digest not in writable():
        api(endpoint, dict(title="Herdr journal " + digest[:16], key=identity, read_only=False))
    keys = writable()
    if digest not in keys:
        raise Refused("broker write credential was not registered by GitHub")
    host_keys = api("meta")["ssh_keys"]
    (folder / "known_hosts").write_text("".join("github.com " + value + "\n" for value in host_keys))
    remote, env = journal.writer_transport(commissioning=True)
    journal._run("ls-remote", remote, "HEAD", env=env)
    (folder / "enabled").touch(mode=0o600)
    return sorted(keys)


DELIVERY_SWITCHES = ("dispatchEnabled", "trainEnabled", "sessionTimersEnabled")


def write_registration(path, cfg):
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as out:
        json.dump(cfg,out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name,path)


def activate_start_defaults(path, cfg, state):
    """Consume unset registration defaults only after an authenticated live start."""
    from .director import automation_window
    with (Path(cfg["cache"]).parent/"registration-lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        current = private_configuration(path)
        if not any(key in current and current[key] is None for key in DELIVERY_SWITCHES):
            return
        if (current["project"] != cfg["project"] or current["machine"] != cfg["machine"]
                or current["worktree"] != cfg["worktree"] or not automation_window(current,state)):
            return
        for key in DELIVERY_SWITCHES:
            if key in current and current[key] is None:
                current[key] = True
        write_registration(path,current)


def register(binding,home,profile_path,*,enable_on_start=False,worker_image=None):
    if worker_image is not None and not re.fullmatch(r"sha256:[0-9a-f]{64}", worker_image):
        raise Refused("worker image must be an immutable sha256 image ID")
    profile = broker_profile(home,profile_path)
    remote = registered_remote(binding,profile)
    slug = binding["slug"]
    project_id = hashlib.sha256(slug.encode()).hexdigest()
    workspace = home/"state"/"projects"/project_id
    workspace.mkdir(parents=True,exist_ok=True,mode=0o700)
    brokers = home/"brokers"
    brokers.mkdir(parents=True,exist_ok=True,mode=0o700)
    name = brokers/(project_id+".json")
    with (workspace/"registration-lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if name.exists():
            existing = private_configuration(name)
            if (existing["project"],existing["machine"],existing["remote"])!=(slug,profile["machine"],remote):
                raise Refused("existing broker registration belongs to another project or machine")
            cfg = dict(existing)
            if enable_on_start and all(cfg.get(key) is False for key in DELIVERY_SWITCHES):
                cfg.update(dict.fromkeys(DELIVERY_SWITCHES))
            binding = project_binding(cfg["worktree"])
            if binding["slug"]!=slug:
                raise Refused("registered checkout identity changed")
        else:
            cfg = {key:profile[key] for key in BROKER_FIELDS}
            if "handoffPeers" in profile:
                cfg["handoffPeers"]=profile["handoffPeers"]
            if not re.fullmatch(r"sha256:[0-9a-f]{64}",cfg["workerImage"]):
                raise Refused("machine profile needs an immutable worker image")
            for key in ("allowedSigners","signingKey","directorSigningKey","governorSigningKey","installedHerdr"):
                if not Path(cfg[key]).is_absolute() or not Path(cfg[key]).exists():
                    raise Refused("registered machine capability unavailable: "+key)
            for folder in (home/"channels",workspace/"governor",workspace/"workers"):
                folder.mkdir(mode=0o700,exist_ok=True)
            cfg.update(project=slug,worktree=binding["root"],remote=remote,cache=str(workspace/"cache"),witness=str(workspace/"head"),
                       checkoutRoot=str(workspace/"workers"),governorScratch=str(workspace/"governor"),
                       governorEvidence=str(workspace/"governor-evidence"),agentSocket=str(home/"channels"/project_id[:24]),
                       taskSources={},automaticSources=True,
                       dispatchEnabled=None,trainEnabled=None,sessionTimersEnabled=None)
        targets=worker_targets(profile,binding["project"])
        director=overlay_target(profile["director"],binding["project"].get("stageTargets",{}).get("director",{}))
        if director["harness"] not in profile["harnesses"]:
            raise Refused("Director harness must be registered on this machine")
        provider=profile["harnesses"][director["harness"]]
        if "localInference" in provider:
            director["localInference"]=provider["localInference"]
        else:
            director["hostedWorker"]=True
        if "model" not in director and profile["harnesses"][director["harness"]].get("model"):
            director["model"]=profile["harnesses"][director["harness"]]["model"]
        launch_argv(director["harness"],"director",director["brief"],director.get("model"))
        settings=binding["project"].get("director",{}).get("settings",{})
        session_cap=settings.get("sessionCap",3)
        if type(session_cap)!=int or session_cap<1:
            raise Refused("project session cap must be a positive integer")
        deadline=settings.get("acknowledgmentDeadlineSeconds")
        from .instruction_sources import registered_rules
        instructions=registered_rules(binding)
        if deadline is not None and (type(deadline)!=int or deadline<1):
            raise Refused("worker acknowledgment deadline must be positive seconds")
        executors = profile.get("projectMatrixExecutors", {})
        if not isinstance(executors, dict):
            raise Refused("project matrix executors must be keyed by repository")
        native = executors.get(slug, profile.get("matrixExecutor"))
        native_changed = cfg.get("matrixExecutor") != native
        if native is not None:
            matrix_image({"matrixExecutor": native})
        image_changed = worker_image is not None and cfg["workerImage"] != worker_image
        if (image_changed or enable_on_start or native_changed or cfg.get("targets")!=targets or cfg.get("director")!=director or cfg.get("acknowledgmentDeadlineSeconds")!=deadline
                or cfg.get("sessionCap")!=session_cap or cfg.get("instructionSources")!=instructions):
            cfg=dict(cfg,targets=targets,director=director,sessionCap=session_cap,instructionSources=instructions)
            if image_changed:
                cfg["workerImage"] = worker_image
            if native_changed:
                if native is None:
                    cfg.pop("matrixExecutor", None)
                else:
                    cfg["matrixExecutor"] = native
            if deadline is None:
                cfg.pop("acknowledgmentDeadlineSeconds",None)
            else:
                cfg["acknowledgmentDeadlineSeconds"]=deadline
            write_registration(name,cfg)
        journal = Journal(cfg["cache"],cfg["remote"])
        store = SignedJournal(journal,slug,Authority(cfg["allowedSigners"]),
                              cfg["signingKey"],ObservedHead(cfg["witness"]))
        head,state = store.read()
        initial = head is None
        if initial:
            state = new_state(slug)
        if re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)[\w.-]+/[\w.-]+/?", remote):
            proof = protect_journal(slug, previous=state.get("journalProtection"))
            keys = install_journal_writer(journal, slug, (state.get("journalProtection") or {}).get("writerKeys", []))
            proof = dict(proof, writer=protect_writer(slug), writerKeys=keys)
            if state.get("journalProtection") != proof:
                state = dict(state, journalProtection=proof)
                head = store.append(head, state)
        elif initial:
            head = store.append(None, state)
        install_journal_anchor(Path(binding["root"]), cfg["allowedSigners"])
        return dict(project=slug,config=str(name),revision=head,machine=cfg["machine"])


def install_journal_anchor(root, allowed_signers):
    folder = root / ".process"
    anchor = folder / "journal.allowed-signers"
    if folder.is_symlink() or anchor.is_symlink():
        raise Refused("invalid project journal signer path")
    if anchor.is_file():
        return
    entries = []
    for line in Path(allowed_signers).read_text().splitlines():
        fields = line.strip().split(maxsplit=1)
        if len(fields) == 2 and "process-journal" in fields[0].split(","):
            entries.append("process-journal " + fields[1])
    if not entries:
        raise Refused("registered signer file has no explicit process-journal entry")
    with tempfile.NamedTemporaryFile(dir=folder, mode="w") as temporary:
        temporary.write("\n".join(entries) + "\n")
        temporary.flush()
        os.fchmod(temporary.fileno(), 0o644)
        os.fsync(temporary.fileno())
        os.link(temporary.name, anchor)
