// Runs every test: each unit test in tests/unit (JavaScript and Python), then the render test. Exits 1 if any fails.
//   node tests/run.mjs
import { spawnSync } from "node:child_process";
import { readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

const here = (p) => fileURLToPath(new URL(p, import.meta.url));
// roi.test.mjs and models.test.mjs load lib modules that import which imports the app's store; stubs/register.mjs swaps in stand-ins.
const needsStubs = new Set(["roi.test.mjs", "models.test.mjs", "process-update.test.mjs", "automations.test.mjs", "nav.test.mjs"]);
const runs = [
  ...readdirSync(here("./unit")).filter((f) => f.endsWith(".test.mjs")).sort().map((f) => ({
    name: `unit/${f}`, args: [...(needsStubs.has(f) ? ["--import", here("./unit/stubs/register.mjs")] : []), here(`./unit/${f}`)] })),
  { name: "unit/inference_server.test.py", cmd: "python3", args: ["-I", here("./unit/inference_server.test.py")] },
  { name: "unit/usage_gate.test.py", cmd: "python3", args: ["-I", here("./unit/usage_gate.test.py")] },
  { name: "unit/director_ask.test.py", cmd: "python3", args: ["-I", here("./unit/director_ask.test.py")] },
  { name: "unit/director_automation.test.py", cmd: "python3", args: ["-I", here("./unit/director_automation.test.py")] },
  { name: "unit/director_start.test.py", cmd: "python3", args: ["-I", here("./unit/director_start.test.py")] },
  { name: "unit/director_process_update.test.py", cmd: "python3", args: ["-I", here("./unit/director_process_update.test.py")] },
  { name: "render", args: [here("./render/run.mjs")] },
];
let failed = 0;
for (const r of runs) {
  const p = r.cmd ? spawnSync(r.cmd, r.args, { encoding: "utf8" }) : spawnSync(process.execPath, ["--no-warnings", ...r.args], { encoding: "utf8" });
  const out = `${p.stdout}${p.stderr}`.trim().split("\n");
  const summary = out.reverse().find((l) => /passed|failures|^OK|^FAILED/.test(l)) ?? "(no summary)";
  console.log(`${p.status === 0 ? "ok  " : "FAIL"}  ${r.name.padEnd(26)} ${summary.trim()}`);
  if (p.status !== 0) { failed++; console.log(out.reverse().filter((l) => /^FAIL|Error/.test(l)).slice(0, 10).map((l) => `      ${l}`).join("\n")); }
}
console.log(failed ? `\n${failed} of ${runs.length} failed` : `\nall ${runs.length} passed`);
process.exit(failed ? 1 : 0);
