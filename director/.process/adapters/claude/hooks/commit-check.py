"""PreToolUse/Bash adapter: strict UTF-8 JSON stdin reads hook_event_name,
tool_name, tool_input.command and cwd. CLAUDE_PROJECT_DIR selects scripts,
otherwise cwd's git root does; matched command cwd honors git -C.
commit-check takes no argv; both streams are strict UTF-8. Exit 0 is silent;
script 1/2 block as hook 2; missing/execution/decoding failures also block.
The five-second total deadline can only be shortened by
KIT_HOOK_DEADLINE_SECONDS. Full shared implementation contract: lib/kit.py.
"""
import os
import runpy


def main():
    return runpy.run_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib", "kit.py"))["main"]("commit-check")


if __name__ == "__main__":
    raise SystemExit(main())
