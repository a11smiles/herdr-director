// Runs every test: each unit test in tests/unit, then the ROI render test. Exits 1 if any fails.
//   node tests/run.mjs
import { spawnSync } from "node:child_process";
import { readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

const here = (p) => fileURLToPath(new URL(p, import.meta.url));
// roi.test.mjs loads lib/roi.js, which imports the app's store; stubs/register.mjs swaps in stand-ins.
const needsStubs = new Set(["roi.test.mjs"]);
const runs = [
  ...readdirSync(here("./unit")).filter((f) => f.endsWith(".test.mjs")).sort().map((f) => ({
    name: `unit/${f}`, args: [...(needsStubs.has(f) ? ["--import", here("./unit/stubs/register.mjs")] : []), here(`./unit/${f}`)] })),
  { name: "roi-render", args: [here("./roi-render/run.mjs")] },
];
let failed = 0;
for (const r of runs) {
  const p = spawnSync(process.execPath, ["--no-warnings", ...r.args], { encoding: "utf8" });
  const out = `${p.stdout}${p.stderr}`.trim().split("\n");
  const summary = out.reverse().find((l) => /passed|failures/.test(l)) ?? "(no summary)";
  console.log(`${p.status === 0 ? "ok  " : "FAIL"}  ${r.name.padEnd(26)} ${summary.trim()}`);
  if (p.status !== 0) { failed++; console.log(out.reverse().filter((l) => /^FAIL|Error/.test(l)).slice(0, 10).map((l) => `      ${l}`).join("\n")); }
}
console.log(failed ? `\n${failed} of ${runs.length} failed` : `\nall ${runs.length} passed`);
process.exit(failed ? 1 : 0);
