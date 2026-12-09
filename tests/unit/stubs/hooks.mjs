// Node module hooks for Director's tests: "herdr", and lib/roi.js's and lib/models.js's imports of store.js and nav.js, resolve to stubs.
const here = new URL("./", import.meta.url);
export async function resolve(spec, ctx, next) {
  if (spec === "herdr") return { url: new URL("stub-herdr.mjs", here).href, shortCircuit: true };
  if (ctx.parentURL?.endsWith("/lib/automations.js") && spec === "./store.js") return { url: new URL("stub-store.mjs", here).href, shortCircuit: true };
  if ((ctx.parentURL?.endsWith("/lib/roi.js") || ctx.parentURL?.endsWith("/lib/models.js")) && (spec === "./store.js" || spec === "./nav.js")) return { url: new URL(`stub-${spec.slice(2)}`.replace(".js", ".mjs"), here).href, shortCircuit: true };
  return next(spec, ctx);
}
