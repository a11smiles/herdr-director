"""PreToolUse hook core (Agent): refuse a brief whose prompt has no line beginning `Checked:` (#454, P1-81). Run
through brief-checked.sh.

The input on stdin must be a JSON object with an object tool_input and a string tool_name; anything else exits 2 with
UNREADABLE on stderr. A tool other than exactly Agent exits 0. For Agent, only prompt is checked, and a prompt that is
missing or isn't a string exits 2 with UNREADABLE. The prompt is split on "\\n" only; when no line starts with exactly
`Checked:` (case-sensitive, at column 0, fenced or not), it prints MESSAGE to stderr and exits 2. Otherwise the hook
exits 0 silently.

It reads only stdin; it writes only stderr.
"""
import importlib.util
import os
import sys

# The hook library, loaded by path beside this file's real path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    "library", os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib", "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
hookio = library.load("hookio")

MESSAGE = ("team-orchestration step 6: end every brief with a Checked: line (\"Checked: no file claims\" when it makes "
           "none).")
UNREADABLE = ("brief-checked hook: the input isn't a JSON object with an object tool_input, a string tool_name and, "
              "for Agent, a string prompt; blocking")


def read_input():
    """(tool_name, tool_input) from stdin, or None when stdin isn't a JSON object with an object tool_input and a
    string tool_name."""
    root = hookio.read_payload(sys)
    if root is None or not isinstance(root.get("tool_input"), dict):
        return None
    if not isinstance(root.get("tool_name"), str):
        return None
    return root["tool_name"], root["tool_input"]


def main():
    found = read_input()
    if found is not None and found[0] != "Agent":
        return
    prompt = None if found is None else found[1].get("prompt")
    if isinstance(prompt, str) and hookio.has_checked_line(prompt):
        return
    print(MESSAGE if isinstance(prompt, str) else UNREADABLE, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
