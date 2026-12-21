import { exec } from "herdr";

const runtime = `set -eu
case "$1" in
  install) apphome=\${HERDR_APP_HOME:-$HOME/.config/herdr-app}; python3 -B "$apphome/director/bin/director-process-update" ;;
  check) if [ -f "$HOME/.process/release-manifest.json" ]; then
    python3 -B "$HOME/.process/bin/process" verify | python3 -c 'import json, sys; print(json.load(sys.stdin)["release"])'
  fi ;;
  *) exit 2 ;;
esac`;

export async function processInstructions(machine, action, updateHarnessInstructions) {
  if (action === "remove") return updateHarnessInstructions(machine, action);
  const result = await exec("sh", ["-c", runtime, "director-process", action], { on: machine, timeout: 60000 });
  if (result.code !== 0) throw new Error((result.stderr || "Process update failed").trim());
  const version = result.stdout.trim();
  const state = await updateHarnessInstructions(machine, action);
  return version ? { ...state, runtime: version } : state;
}
