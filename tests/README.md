# Tests

Director's tests. None of this is part of the mod: it lives outside `mods/`, so installing Director never
copies it into herdr-app. Run everything from the repository:

```sh
node tests/run.mjs        # every unit test, then the render test; exits 1 if any fails
```

```
tests/run.mjs                runs them all and prints one line each
tests/unit/*.test.mjs        unit tests for mods/director/lib (one file per library; each runs on its own:
                             node tests/unit/roi-math.test.mjs)
tests/unit/stubs/            stand-ins for the app, for tests that load modules importing "herdr" or the
                             store (roi.test.mjs runs with --import ./tests/unit/stubs/register.mjs)
tests/render/                draws the ROI view, its Cost inputs dialog, the Machines page's local-inference panel, the dashboard's machine cards and the automation form; see its README
```

| Test | Covers |
|---|---|
| `unit/roi-math.test.mjs` | the ROI arithmetic: the paper's worked examples, acceptance, stabilization, trains, costs (overages, your time, GitHub, CI), flow, speed |
| `unit/roi.test.mjs` | ROI's loading: built when data changes (not when the view opens), slices for the engine's task limit, retry of a cancelled read |
| `unit/ghsync.test.mjs` | the shared GitHub snapshot: backfill, incremental syncs, gaps after days closed, restarts, compaction |
| `unit/ghbilling.test.mjs` | GitHub billing per organization: months read, refresh, personal accounts skipped, errors, restarts |
| `unit/usage_gate.test.py` | `director/bin/usage-gate`: whether new work may start under the 5-hour window (ok, hold at 85%, wrap up at 95%, unknown when stale or reset), the 7-day hold, and its exit codes |
| `unit/agent-models.test.mjs` | what an automation's form accepts for the model and reasoning level, and what it says |
| `unit/director_automation.test.py` | the flags the automation runner builds for each agent's model and reasoning level, and that a bad name is refused |
| `unit/loop-reload.test.mjs` | a reload that stops the copy owning the loops mid-sync: the loops restart within 40 s and no in-flight flag blocks the sync, across mixed versions (legacy store with the new modules, `fixtures/store-4f3b0335.js`) and rollbacks |
| `unit/ghruns.test.mjs` | runner minutes per workflow run: listing by day, measuring once, paging, call budget |
| `render/` | the ROI views and the local-inference panel drawn without errors the app would reject; every click handler fired with its own `cx`, and the inference buttons checked to reach the machine |
