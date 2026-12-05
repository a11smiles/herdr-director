<!-- director:sessions -->
## Starting agent sessions in herdr

When asked to open a project Director, use the broker's open-director operation. It reuses the owning sidebar session. The installed session helper is `~/.config/herdr-app/director/bin/director-session --cwd <folder> [--name <name>] -- <command>`. A helper for an assigned task belongs to that Director's session. Use the assigned harness and action receipt.

Read ~/.process/current/guide/herdr.md and your assigned role guide on startup or context recovery. Use hc --skill and herdr-app --skill for installed capabilities.

## Herdr: asking the person

Direct human questions through Herdr Alerts. A worker reports its blocker to its Director. For an authorized human decision the owning agent opens one Alert from its terminal:

    hc run --bg --outlive-parent --name ask-<short-id> -- \
      ~/.config/herdr-app/director/bin/director-ask <short-id> "<title>" "<question>" "<option 1>" "<option 2>"

Read the answer with `hc read ask-<short-id>`. The last line is `ANSWER <short-id>: <answer> (received by HH:MM:SS)`. Act on it and run `hc rm ask-<short-id>`.
If the person answers you in your own terminal instead, end the question yourself:
  `hc kill ask-<short-id>; hc rm ask-<short-id>`. Director leaves that decision to the asking terminal.
<!-- /director:sessions -->
