"""A project's check tools are found, verified, added to its worker image and proven before the image is offered."""
import hashlib
import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

from kit.runtime import journal

SCRIPT = Path(journal.__file__).resolve().parents[1]/"scripts"/"worker-image.py"
spec = importlib.util.spec_from_file_location("worker_image", SCRIPT)
worker_image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker_image)

LOCK = '''provider "registry.terraform.io/hashicorp/azurerm" {
  version     = "4.81.0"
  constraints = ">= 4.0.0"
  hashes = [
    "h1:abc=",
    "zh:%s",
  ]
}
'''


def zipped(name, content):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(name, content)
    return out.getvalue()


class ProjectFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.provider = zipped("terraform-provider-azurerm_v4.81.0", b"provider")
        self.write(".github/workflows/ci.yml", "with:\n  terraform_version: ${{ steps.oldest.outputs.version }}\n"
                                               "  terraform_version: 1.15.1\n")
        self.write("infra/providers.tf", 'terraform {\n  required_version = ">= 1.11.0, < 2.0.0"\n}\n')
        self.write("infra/modules/data/versions.tf", 'terraform {\n  required_version = ">= 1.12.3"\n}\n')
        self.write("infra/.terraform.lock.hcl", LOCK % hashlib.sha256(self.provider).hexdigest())
        self.write("infra/modules/data/.terraform.lock.hcl", LOCK % ("0"*64))
        self.write("node_modules/x/untracked.tf", 'terraform {\n  required_version = ">= 0.1.0"\n}\n')
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "add", ".github", "infra"], check=True)

    def write(self, name, text):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def host(self, **broken):
        """A stand-in for the release host and the registry."""
        binaries = {v: zipped("terraform", ("terraform "+v).encode()) for v in ("1.11.0", "1.15.1")}
        def get(url):
            for version, package in binaries.items():
                name = f"terraform_{version}_linux_arm64.zip"
                if url.endswith("SHA256SUMS") and f"/{version}/" in url:
                    return f"{broken.get('sum') or hashlib.sha256(package).hexdigest()}  {name}\n".encode()
                if url.endswith(name):
                    return package
            if url.endswith("/download/linux/arm64"):
                return json.dumps(dict(download_url="https://releases.example/azurerm.zip", filename="azurerm_4.81.0_linux_arm64.zip",
                                       shasum=broken.get("shasum") or hashlib.sha256(self.provider).hexdigest())).encode()
            if url == "https://releases.example/azurerm.zip":
                return self.provider
            raise AssertionError(url)
        return get


class NeededToolsTests(ProjectFixture):
    def test_tools_are_read_from_the_repository_until_the_project_declares_them(self):
        tools = worker_image.needed(self.root)
        self.assertEqual(tools["terraform"], ["1.11.0", "1.15.1"])  # the oldest a tracked module allows, and the one CI names
        self.assertIn("read from the repository", tools["origin"])
        self.assertEqual([(p["source"], p["version"], len(p["zips"])) for p in tools["providers"]],
                         [("registry.terraform.io/hashicorp/azurerm", "4.81.0", 2)])
        self.assertEqual(tools["folders"], ["infra", "infra/modules/data"])
        self.write(".process/project.json", json.dumps(dict(workerTools=dict(terraform=dict(versions=["1.15.1", "1.9.8"])))))
        declared = worker_image.needed(self.root)
        self.assertEqual((declared["terraform"], declared["origin"]), (["1.9.8", "1.15.1"], "declared in .process/project.json"))
        self.assertNotEqual(worker_image.digest(tools, "arm64"), worker_image.digest(declared, "arm64"))
        self.assertNotEqual(worker_image.digest(tools, "arm64"), worker_image.digest(tools, "amd64"))
        for wrong in (dict(tflint={}), dict(terraform=dict(versions=["latest"])), dict(terraform=["1.15.1"]), []):
            with self.subTest(wrong=wrong):
                self.write(".process/project.json", json.dumps(dict(workerTools=wrong)))
                with self.assertRaisesRegex(worker_image.Failure, "workerTools must read"):
                    worker_image.needed(self.root)
        # a project with no Terraform needs nothing added
        self.write(".process/project.json", json.dumps(dict(workerTools={})))
        self.assertEqual(worker_image.needed(self.root)["terraform"], [])


class StageTests(ProjectFixture):
    def test_every_download_is_checked_against_its_published_checksum_and_the_lock_file(self):
        tools = worker_image.needed(self.root)
        with tempfile.TemporaryDirectory() as context:
            worker_image.stage(context, tools, "arm64", self.host())
            binary = Path(context)/"tools/terraform/1.11.0/terraform"
            self.assertEqual((binary.read_bytes(), binary.stat().st_mode & 0o111), (b"terraform 1.11.0", 0o111))
            mirror = Path(context)/"plugins/registry.terraform.io/hashicorp/azurerm/azurerm_4.81.0_linux_arm64.zip"
            self.assertEqual(mirror.read_bytes(), self.provider)
            self.assertIn('filesystem_mirror', (Path(context)/"terraformrc").read_text())
            self.assertNotIn("direct", (Path(context)/"terraformrc").read_text())
        with tempfile.TemporaryDirectory() as context, self.assertRaisesRegex(worker_image.Failure, "Terraform 1.11.0.*published checksum"):
            worker_image.stage(context, tools, "arm64", self.host(sum="1"*64))
        row = tools["providers"][0]
        with self.assertRaisesRegex(worker_image.Failure, "does not match the checksum"):
            worker_image.provider_package(row, "arm64", self.host(shasum="2"*64))
        # the registry's own checksum is not enough when the project's lock file records others
        with self.assertRaisesRegex(worker_image.Failure, "lock file"):
            worker_image.provider_package(dict(row, zips=["3"*64]), "arm64", self.host())
        with self.assertRaisesRegex(worker_image.Failure, "not on the public registry"):
            worker_image.provider_package(dict(row, source="example.com/a/b"), "arm64", self.host())


class BuildTests(ProjectFixture):
    def docker(self, *, preflight=0, label="", base=""):
        calls = []
        def run(argv, **options):
            calls.append(argv)
            if argv[:3] == ["docker", "image", "inspect"]:
                reply = ("arm64" if "Architecture" in argv[4] else base if "process.worker-base" in argv[4] else label)
                return SimpleNamespace(returncode=0, stdout=reply+"\n", stderr="")
            if argv[:2] == ["docker", "build"]:
                Path(argv[argv.index("--iidfile")+1]).write_text("sha256:"+"a"*64)
                self.context = sorted(str(p.relative_to(argv[-1])) for p in Path(argv[-1]).rglob("*") if p.is_file())
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if argv[:2] == ["docker", "run"]:
                return SimpleNamespace(returncode=preflight, stdout="Terraform v1.15.1\n", stderr="init failed" if preflight else "")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return run, calls

    def test_the_image_is_offered_only_after_its_preflight_passes_under_a_workers_restrictions(self):
        run, calls = self.docker()
        said = []
        image = worker_image.build(self.root, "sha256:"+"b"*64, "glory:tools", get=self.host(), run=run, out=said.append)
        self.assertEqual((image, said[-1]), ("sha256:"+"a"*64, "Worker image: sha256:"+"a"*64))
        self.assertIn("Dockerfile", self.context)
        self.assertIn("tools/terraform/1.15.1/terraform", self.context)
        build = next(c for c in calls if c[:2] == ["docker", "build"])
        self.assertIn("BASE_IMAGE=process-worker-base:"+"b"*12, build)  # a bare image ID is named before the build
        self.assertIn("DEFAULT_TERRAFORM=1.15.1", build)
        self.assertIn("WORKER_TOOLS="+worker_image.digest(worker_image.needed(self.root), "arm64"), build)
        self.assertIn("process.worker-base=sha256:"+"b"*64, build)
        self.assertNotIn("process.worker-pids", " ".join(build))
        self.assertIn("process-scratch", self.context)
        self.assertIn("cache/hashes.json", self.context)
        probe = next(c for c in calls if c[:2] == ["docker", "run"])
        for flag in ("--network=none", "--read-only", "--user=65534:65534", "--pids-limit=256", "--memory=1g"):
            self.assertIn(flag, probe)
        self.assertTrue(any(part.endswith("target=/workspace,readonly") for part in probe))  # as QA has it
        script = probe[-1]
        self.assertIn('/opt/process-tools/terraform/1.11.0/terraform version | grep -F "Terraform v1.11.0"', script)
        self.assertIn('scratch=$(process-scratch "infra")', script)
        self.assertIn('terraform -chdir="$scratch/infra/modules/data" init -backend=false -input=false -lockfile=readonly', script)
        self.assertIn('terraform -chdir="$scratch/infra/modules/data" validate', script)
        # an image this script built is rebuilt from the image below it, with the limits the project declares
        self.write(".process/project.json", json.dumps(dict(workerTools=dict(
            terraform=dict(versions=["1.15.1"]), limits=dict(pids=2560, memoryMb=8192)))))
        run, calls = self.docker(base="sha256:"+"c"*64)
        worker_image.build(self.root, "sha256:"+"b"*64, get=self.host(), run=run, out=said.append)
        build = next(c for c in calls if c[:2] == ["docker", "build"])
        self.assertIn("BASE_IMAGE=process-worker-base:"+"c"*12, build)
        self.assertIn("process.worker-pids=2560", build)
        self.assertIn("process.worker-memory-mb=8192", build)
        self.write(".process/project.json", json.dumps(dict(workerTools=dict(limits=dict(pids=5000)))))
        with self.assertRaisesRegex(worker_image.Failure, "exceed what a worker may have"):
            worker_image.needed(self.root)
        (self.root/".process"/"project.json").unlink()
        # a failed preflight names no image and takes the tag away
        run, calls = self.docker(preflight=1)
        with self.assertRaisesRegex(worker_image.Failure, "failed its preflight and is not offered"):
            worker_image.build(self.root, "base:1", "glory:tools", get=self.host(), run=run, out=said.append)
        self.assertIn(["docker", "image", "rm", "glory:tools"], calls)

    def test_an_image_built_for_another_list_of_tools_is_reported_for_rebuilding(self):
        current = worker_image.digest(worker_image.needed(self.root), "arm64")
        self.assertEqual(worker_image.check(self.root, "i", self.docker(label=current)[0])[0], True)
        stale, reason = worker_image.check(self.root, "i", self.docker(label="")[0])
        self.assertEqual((stale, "build it again" in reason), (False, True))
        self.write("infra/.terraform.lock.hcl", (LOCK % ("4"*64)).replace("4.81.0", "4.82.0"))
        self.assertFalse(worker_image.check(self.root, "i", self.docker(label=current)[0])[0])  # a provider moved
        self.write(".process/project.json", json.dumps(dict(workerTools={})))
        self.assertTrue(worker_image.check(self.root, "i", self.docker(label="")[0])[0])


class ScratchCopyTests(unittest.TestCase):
    def test_a_scratch_copy_keeps_the_layout_and_its_lock_files_gain_the_images_checksum(self):
        module = {"__name__": "scratch"}
        exec(compile(worker_image.SCRATCH, "process-scratch", "exec"), module)
        with tempfile.TemporaryDirectory() as tmp:
            checkout, target = Path(tmp)/"checkout", Path(tmp)/"scratch"
            (checkout/"infra"/"modules"/"data"/".terraform").mkdir(parents=True)
            (checkout/"infra"/"modules"/"data"/".terraform"/"big").write_text("unpacked")
            (checkout/"infra"/".terraform.lock.hcl").write_text(LOCK % ("0"*64))
            (checkout/"tools").mkdir()
            (checkout/"tools"/"check.sh").write_text("#!/bin/sh\n")
            hashes = Path(tmp)/"hashes.json"
            hashes.write_text(json.dumps({"registry.terraform.io/hashicorp/azurerm 4.81.0": "h1:linux="}))
            import contextlib, os
            before = os.getcwd()
            os.chdir(checkout)
            try:
                with contextlib.redirect_stdout(io.StringIO()) as said:
                    module["main"](["infra", "tools/check.sh"], target=target, hashes=hashes)
                    module["main"](["infra"], target=target, hashes=hashes)  # again changes nothing
                with self.assertRaises(SystemExit):
                    module["main"](["../outside"], target=target, hashes=hashes)
            finally:
                os.chdir(before)
            self.assertEqual(said.getvalue().split()[0], str(target))
            lock = (target/"infra"/".terraform.lock.hcl").read_text()
            self.assertEqual(lock.count('"h1:linux=",'), 1)
            self.assertIn('"h1:abc=",', lock)
            self.assertTrue((target/"tools"/"check.sh").is_file())
            self.assertFalse((target/"infra"/"modules"/"data"/".terraform").exists())
            self.assertNotIn("h1:linux=", (checkout/"infra"/".terraform.lock.hcl").read_text())  # the checkout is untouched
            # the checksum is Terraform's own: names and contents of the package's files
            package = Path(tmp)/"package"
            package.mkdir()
            (package/"terraform-provider-x").write_bytes(b"binary")
            import base64
            line = hashlib.sha256(b"binary").hexdigest()+"  terraform-provider-x\n"
            self.assertEqual(worker_image.package_hash(package),
                             "h1:"+base64.b64encode(hashlib.sha256(line.encode()).digest()).decode())


if __name__ == "__main__":
    unittest.main()
