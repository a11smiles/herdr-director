// Entry point: installs the module hooks (so the mod's imports load the stand-ins), then runs the cases.
//   node tests/roi-render/run.mjs
import { register } from "node:module";
// Node warns that the mod's .js files are ES modules without a package.json saying so; one inside
// mods/director would be installed into herdr-app with the mod, so the warning is silenced here instead.
process.removeAllListeners("warning");
register("./hooks.mjs", import.meta.url);
await import("./cases.mjs");
