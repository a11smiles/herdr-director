"""SessionStart context adapter: strict UTF-8 JSON stdin reads hook_event_name
and cwd. CLAUDE_PROJECT_DIR selects scripts, otherwise cwd's git root does.
done-guard takes no argv; both streams are strict UTF-8. Script 0/1 output is
JSON systemMessage context. Any input/script failure gives one named note.
The hook always exits 0. Its five-second total deadline can only be shortened
by KIT_HOOK_DEADLINE_SECONDS. Full shared implementation contract: lib/kit.py.
"""
import os
import runpy


def main():
    return runpy.run_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib", "kit.py"))["main"]("done-guard")


if __name__ == "__main__":
    raise SystemExit(main())
