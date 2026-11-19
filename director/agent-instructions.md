<!-- director:sessions -->
## Starting agent sessions in herdr

When I ask you to start, launch or open a new session or agent (Claude, Codex, Copilot or any
other) "in herdr", I mean the Herdr app, as its own session in the app's sessions sidebar. Run:

    ~/.config/herdr-app/director/bin/director-session --cwd <folder> [--name <name>] -- <command>

for example `director-session --cwd ~/projects/herdr-director -- codex`. The command defaults
to `claude` and the folder to the current one. It prints the new terminal's address, so you can
still `hc send` / `hc read` it.

- Don't use `herdr`, `herdr server` or the herdr TUI for this unless I name the TUI.
- Use plain `hc run` only for sub-agents you start to help with your own task; those belong
  to your session (I see them as tabs in it and open them in a peek).
<!-- /director:sessions -->
