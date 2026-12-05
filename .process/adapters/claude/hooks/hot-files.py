"""PreToolUse/Write|Edit|MultiEdit adapter: strict UTF-8 JSON stdin reads
hook_event_name, tool_name, tool_input.file_path and cwd. CLAUDE_PROJECT_DIR
selects scripts, otherwise cwd's git root does. hot-files receives only list.
Both streams are strict UTF-8; only exit 0 with valid TSV claims is accepted.
Paths use the actual git root. A matching claim uses that root's project.json
commitCheck.branch and checked-out branch for task identity; another task or
unknown identity blocks as hook 2. Errors also block. Its five-second total
deadline can only be shortened by KIT_HOOK_DEADLINE_SECONDS. See lib/kit.py.
"""
import os
import runpy


def main():
    return runpy.run_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib", "kit.py"))["main"]("hot-files")


if __name__ == "__main__":
    raise SystemExit(main())
