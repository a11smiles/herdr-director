// Module hooks: the mod's bare imports ("gpui-kit", "gpui-base", "herdr") resolve to the stand-ins in stubs/.
const map = { "gpui-kit": "./stubs/gpui-kit.mjs", "gpui-base": "./stubs/gpui-base.mjs", "herdr": "./stubs/herdr.mjs" };
export async function resolve(spec, ctx, next) {
  if (map[spec]) return { url: new URL(map[spec], import.meta.url).href, shortCircuit: true };
  return next(spec, ctx);
}
