import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { chmodSync, copyFileSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

// Build the test distribution from the same file inventory as the public runtime.
export function fixtureUpdater(repository, temporary) {
  const director = join(temporary, "fixture-director");
  const payload = join(director, ".process");
  const files = {};
  const sha256 = bytes => createHash("sha256").update(bytes).digest("hex");
  for (const name of JSON.parse(readFileSync(join(repository, "process-development/packaging/bundle-files.json")))) {
    const source = join(repository, ".process", name);
    const dest = join(payload, name);
    mkdirSync(dirname(dest), { recursive: true });
    copyFileSync(source, dest);
    const mode = statSync(source).mode & 0o777;
    chmodSync(dest, mode);
    files[name] = { mode, sha256: sha256(readFileSync(dest)) };
  }
  const manifest = JSON.stringify({format: 1, files});
  writeFileSync(join(payload, "release-manifest.json"), manifest);
  const key = join(temporary, "fixture-signing-key");
  execFileSync("ssh-keygen", ["-q", "-t", "ed25519", "-N", "", "-f", key]);
  writeFileSync(join(director, "process-release.allowed-signers"), "publisher " + readFileSync(key + ".pub", "utf8"));
  const input = JSON.stringify({ digest: sha256(manifest), namespace: "process-release" });
  const signature = execFileSync("ssh-keygen", ["-Y", "sign", "-n", "herdr-process-event-v1", "-f", key, "-"],
    {input, stdio: ["pipe", "pipe", "pipe"]});
  writeFileSync(join(director, "process-release.sig"), signature);
  const updater = join(director, "bin", "director-process-update");
  mkdirSync(dirname(updater));
  copyFileSync(join(repository, "director/bin/director-process-update"), updater);
  chmodSync(updater, 0o755);
  return updater;
}
