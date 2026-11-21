# Render test

Draws Director's ROI view, its Cost inputs dialog and the Machines page's local-inference panel, outside
herdr-app, and fails on anything the app would reject or show wrongly. Run it from the repository before installing a change
to `mods/director/views/roi.js`, `views/roi-settings.js` or the libraries they use:

```sh
node tests/render/run.mjs      # exits 1 if any case fails
```

`herdr-app check mods/director` isn't enough for these views: it draws only Director's first screen, so it
passes while the ROI view can't be drawn.

## What it checks

Each case loads the real view code with stand-ins for the app (`stubs/`), draws it once, fires every
click handler once, and reports:

- methods that `mods/director/gpui-kit.d.ts` doesn't define;
- `NaN`, `Infinity` or `undefined` in text, sizes or chart paths;
- empty children (`child("")`, `null` in `children`);
- tooltips that aren't strings, and click handlers or tooltips on elements without an id;
- duplicate ids;
- errors thrown while drawing or clicking;
- a `cx` kept from drawing and used later (by a click handler, say): the app gives each callback its own, and a
  kept one does nothing, silently. Each click here gets a fresh `cx`; the drawing one is dead by then.

The local-inference panel case also checks that Set up helpers and Check machine reach the machine (a call to
its helper through `exec`), so a button that does nothing fails.

The cases: no repositories; repositories but no model yet; a model with no data; PRs with no cost inputs;
full synthetic data (PRs, trains, Bugs, ledger, local inference, GitHub billing, CI runs) at 30, 90 and
180 days in each local-token mode; GitHub still reading and GitHub failing; local tokens without prices;
the Cost inputs dialog empty and full, a round trip of its values, and a bad line refused; the
local-inference panel for a ready machine.

## Files

```
run.mjs      entry point: installs hooks.mjs, then runs cases.mjs
hooks.mjs    resolves the mod's "gpui-kit", "gpui-base" and "herdr" imports to stubs/
cases.mjs    the cases and their synthetic data
el.mjs       the element stand-in that records calls and notes problems
stubs/       stand-ins for gpui-kit, gpui-base and herdr (no app, no network)
```

None of this is part of the mod: it lives outside `mods/`, so installing Director never copies it into
herdr-app.
