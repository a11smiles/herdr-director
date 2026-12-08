"""Tests for the post-commit and pre-push hooks in ../../../.githooks. Each test makes throwaway repositories under a
scratch folder with the hooks and scripts copied in and core.hooksPath set in that repository only, a bare remote,
and synthetic Claude Code transcripts (attribution_fixtures). The TestCase classes cover post-commit's note, its
silence and its never failing, and pre-push's fetch, merge and push of refs/notes/agent and its never blocking.

Usage: python3 -I -B run_githooks_notes.py
"""
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import attribution_fixtures as fx  # noqa: E402

REFUSE_NOTES = """#!/usr/bin/env bash
# Refuse an update of refs/notes/agent only, accept the rest.
while read -r old new ref; do
    [[ $ref == refs/notes/agent ]] && { echo "notes refused" >&2; exit 1; }
done
exit 0
"""


class Hooks(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix="githooks-notes-")
        self.root = self.scratch.name
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.env = fx.environment(self.home)
        self.remote = os.path.join(self.root, "remote.git")
        fx.git(self.root, self.env, "init", "-q", "--bare", "-b", "main", self.remote)
        self.repo = self.clone("one")
        fx.claude_transcript(self.home, "sess-a", fx.claude_session(
            ["2026-11-20T10:00:00Z", "2026-11-20T10:00:10Z", "2026-11-20T10:01:00Z"]))

    def tearDown(self):
        self.scratch.cleanup()

    def clone(self, name):
        """A repository with the hooks enabled and origin at the bare remote (cloned when it has commits)."""
        path = os.path.join(self.root, name)
        if fx.git(self.root, self.env, "--git-dir", self.remote, "rev-parse", "--verify", "--quiet", "main",
                  check=False).returncode == 0:
            fx.git(self.root, self.env, "clone", "-q", self.remote, path)
        else:
            os.makedirs(path)
            fx.git(path, self.env, "init", "-q", "-b", "main")
            fx.git(path, self.env, "remote", "add", "origin", self.remote)
        fx.install_scripts(path, hooks=True)
        fx.git(path, self.env, "config", "core.hooksPath", ".githooks")
        return path

    def commit(self, repo, name, extra=None, text="a\nb\n"):
        with open(os.path.join(repo, name), "w", encoding="utf-8") as f:
            f.write(text)
        env = fx.environment(self.home, extra)
        fx.git(repo, env, "add", name)
        done = subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "add " + name], env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        done.stderr = "".join(line for line in done.stderr.splitlines(True) if not line.startswith("pre-commit:"))
        return done

    def push(self, repo, extra=None, ref="main"):
        env = fx.environment(self.home, extra)
        return subprocess.run(["git", "-C", repo, "push", "-q", "origin", ref], env=env, capture_output=True,
                              text=True, timeout=60)

    def remote_note(self, commit):
        done = fx.git(self.root, self.env, "--git-dir", self.remote, "notes", "--ref=agent", "show", commit, check=False)
        return [json.loads(line) for line in done.stdout.splitlines() if line.strip()] if done.returncode == 0 else None


AGENT = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "sess-a"}


class PostCommit(Hooks):
    """post-commit writes the note in an agent session, stays silent, and never fails the commit."""

    def test_agent_commit_gets_note_silently(self):
        done = self.commit(self.repo, "f.txt", AGENT)
        self.assertEqual((done.stdout, done.stderr), ("", ""))
        notes = fx.read_note(self.repo, self.env)
        self.assertEqual((notes[0]["session"]["id"], notes[0]["lines"]), ("sess-a", {"added": 2, "removed": 0}))

    def test_human_commit_gets_none(self):
        done = self.commit(self.repo, "f.txt")
        self.assertEqual((done.stderr, fx.read_note(self.repo, self.env)), ("", None))

    def test_broken_script_never_fails_commit(self):
        with open(os.path.join(self.repo, ".process", "scripts", "agent_note.py"), "w", encoding="utf-8") as f:
            f.write("raise SystemExit(7)\n")
        done = self.commit(self.repo, "f.txt", AGENT)
        self.assertEqual(done.stderr.strip().splitlines(), ["post-commit: agent-note exited 7; no note written"])


class PrePush(Hooks):
    """pre-push shares the notes, merging the remote's with cat_sort_uniq, and never blocks the push."""

    def test_pushes_and_merges_notes(self):
        self.commit(self.repo, "a.txt", AGENT)
        first = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        done = self.push(self.repo)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(self.remote_note(first)[0]["session"]["id"], "sess-a")
        other = self.clone("two")
        fx.claude_transcript(self.home, "sess-b", fx.claude_session(
            ["2026-11-20T11:00:00Z", "2026-11-20T11:00:10Z", "2026-11-20T11:01:00Z"], role="qa-analyst"))
        self.commit(other, "b.txt", {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "sess-b"})
        second = fx.git(other, self.env, "rev-parse", "HEAD").stdout.strip()
        fx.git(other, self.env, "notes", "--ref=agent", "add", "-f", "-m", '{"agent":{"role":"other"},"recordedAt":"x"}',
               first)
        done = self.push(other)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(self.remote_note(second)[0]["agent"]["role"], "qa-analyst")
        merged = self.remote_note(first)
        self.assertEqual(sorted(n["agent"]["role"] for n in merged), ["architect", "other"])

    def test_refusing_remote_never_blocks(self):
        hook = os.path.join(self.remote, "hooks", "pre-receive")
        with open(hook, "w", encoding="utf-8") as f:
            f.write(REFUSE_NOTES)
        os.chmod(hook, 0o755)
        self.commit(self.repo, "a.txt", AGENT)
        done = self.push(self.repo)
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stderr.splitlines()
        self.assertEqual(len(lines), 1, "the whole stderr is one warning line: %r" % done.stderr)
        self.assertTrue(lines[0].startswith("agent-note: agent notes not shared with origin"), done.stderr)
        head = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(fx.git(self.root, self.env, "--git-dir", self.remote, "rev-parse", "main").stdout.strip(), head)
        self.assertIsNone(self.remote_note(head))

    def test_the_refusing_fixture_refuses_only_the_agent_notes_ref(self):
        hook = os.path.join(self.root, "pre-receive")
        with open(hook, "w", encoding="utf-8") as f:
            f.write(REFUSE_NOTES)
        for ref, code in (("refs/notes/agent", 1), ("refs/heads/main", 0), ("refs/notes/other", 0), ("refs/tags/v1", 0)):
            with self.subTest(ref):
                done = subprocess.run(["bash", hook], input="%s %s %s\n" % ("0" * 40, "1" * 40, ref), text=True,
                                      capture_output=True, timeout=30)
                self.assertEqual(done.returncode, code)

    def test_notes_are_pushed_with_no_verify(self):
        counter = os.path.join(self.root, "pre-push-runs")
        real = os.path.join(self.repo, ".githooks", "pre-push")
        os.rename(real, real + "-real")
        with open(real, "w", encoding="utf-8") as f:
            f.write('#!/usr/bin/env bash\nprintf "run\\n" >> "%s"\n'
                    '[[ $(wc -l < "%s") -le 3 ]] || exit 0\nexec bash "%s-real" "$@"\n' % (counter, counter, real))
        os.chmod(real, 0o755)
        self.commit(self.repo, "a.txt", AGENT)
        done = self.push(self.repo)
        with open(counter, encoding="utf-8") as f:
            self.assertEqual(f.read().splitlines(), ["run"], "one git push runs pre-push once; the notes push skips it")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        head = fx.git(self.repo, self.env, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(self.remote_note(head)[0]["session"]["id"], "sess-a")

    def test_unreachable_notes_fetch_never_blocks(self):
        self.commit(self.repo, "a.txt", AGENT)
        fx.git(self.repo, self.env, "remote", "add", "broken", os.path.join(self.root, "missing.git"))
        env = fx.environment(self.home)
        done = subprocess.run(["bash", os.path.join(self.repo, ".githooks", "pre-push"), "broken", "x"],
                              cwd=self.repo, env=env, capture_output=True, text=True, timeout=60, input="")
        self.assertEqual(done.returncode, 0)
        self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)

    def test_no_notes_nothing_pushed(self):
        self.commit(self.repo, "a.txt")
        done = self.push(self.repo)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertNotEqual(fx.git(self.root, self.env, "--git-dir", self.remote, "rev-parse", "--verify", "--quiet",
                                   "refs/notes/agent", check=False).returncode, 0)


FAKE_STALLED_HC = """#!/usr/bin/env bash
exec sleep 30
"""


class Latency(Hooks):
    """post-commit adds little time: a median of at most 250 ms normally, at most 1 s when the herdr lookup stalls."""

    def hooks_dir(self, name, post_commit):
        folder = os.path.join(self.root, name)
        os.makedirs(folder)
        if post_commit:
            with open(os.path.join(self.repo, ".githooks", "post-commit"), encoding="utf-8") as src:
                with open(os.path.join(folder, "post-commit"), "w", encoding="utf-8") as dst:
                    dst.write(src.read())
            os.chmod(os.path.join(folder, "post-commit"), 0o755)
        return folder

    def median_commit_seconds(self, hooks, extra, count, path_first=()):
        env = fx.environment(self.home, extra, path_first=path_first)
        taken = []
        for index in range(count):
            with open(os.path.join(self.repo, "f%s%d.txt" % (os.path.basename(hooks), index)), "w", encoding="utf-8") as f:
                f.write("a\nb\n")
            fx.git(self.repo, env, "add", "-A")
            start = time.monotonic()
            done = subprocess.run(["git", "-C", self.repo, "-c", "core.hooksPath=" + hooks, "commit", "-q", "-m", "c"],
                                  env=env, capture_output=True, text=True, timeout=120)
            taken.append(time.monotonic() - start)
            self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        return statistics.median(taken)

    def added(self, extra, count, path_first=()):
        bare = self.median_commit_seconds(self.hooks_dir("without", False), extra, count, path_first)
        hooked = self.median_commit_seconds(self.hooks_dir("with", True), extra, count, path_first)
        return hooked - bare

    def test_normal_commit_adds_at_most_250_ms(self):
        fx.git(self.repo, self.env, "commit", "-q", "--allow-empty", "-m", "base")
        added = self.added(AGENT, 10)
        self.assertLessEqual(added, 0.25, "median added time %.3f s" % added)
        self.assertEqual(fx.read_note(self.repo, self.env)[0]["session"]["id"], "sess-a", "the note is still written")

    def test_stalled_session_lookup_adds_at_most_1_s_and_leaves_no_partial_note(self):
        fx.git(self.repo, self.env, "commit", "-q", "--allow-empty", "-m", "base")
        stalled = os.path.join(self.root, "stalled-bin")
        os.makedirs(stalled)
        with open(os.path.join(stalled, "hc"), "w", encoding="utf-8") as f:
            f.write(FAKE_STALLED_HC)
        os.chmod(os.path.join(stalled, "hc"), 0o755)
        added = self.added(dict(AGENT, HC_TERMINAL_ID="t1"), 3, path_first=[stalled])
        self.assertLessEqual(added, 1.0, "median added time %.3f s" % added)
        count = fx.git(self.repo, self.env, "rev-list", "--count", "HEAD").stdout.strip()
        self.assertEqual(count, "7", "every commit was made")
        notes = fx.read_note(self.repo, self.env)
        self.assertTrue(notes is None or (len(notes) == 1 and notes[0]["session"]["id"] == "sess-a"), notes)

    def test_git_stall_respects_the_post_commit_budget(self):
        folder = os.path.join(self.root, "stalled-git")
        os.mkdir(folder)
        wrapper = os.path.join(folder, "git")
        with open(wrapper, "w", encoding="utf-8") as script:
            script.write('#!/bin/sh\nif [ "$*" = "show --numstat --format= HEAD" ]; then\n'
                         '  echo called >> "$PROBE_CALLS"\n  exec sleep 5\nfi\nexec "$REAL_GIT" "$@"\n')
        os.chmod(wrapper, 0o755)
        calls = os.path.join(self.root, "stalls")
        env = dict(AGENT, GIT_EXEC_PATH=folder, PROBE_CALLS=calls, REAL_GIT=shutil.which("git", path=self.env["PATH"]))
        added = self.added(env, 10, path_first=[folder])
        with open(calls, encoding="utf-8") as log:
            self.assertEqual(len(log.readlines()), 10)
        self.assertLessEqual(added, 1.0, "median added time %.3f s" % added)
        self.assertEqual(fx.git(self.repo, self.env, "notes", "--ref=agent", "list").stdout, "")

    def test_an_overridden_stalled_lookup_leaves_the_log_parse_its_time(self):
        fx.git(self.repo, self.env, "commit", "-q", "--allow-empty", "-m", "base")
        fx.copilot_events(self.home, "cp-late", [fx.copilot_start("2026-11-20T10:00:00Z", "cp-late", cwd=self.repo),
                                                 fx.copilot_usage("2026-11-20T10:00:05Z")])
        stalled = os.path.join(self.root, "stalled-bin")
        os.makedirs(stalled)
        with open(os.path.join(stalled, "hc"), "w", encoding="utf-8") as f:
            f.write(FAKE_STALLED_HC)
        os.chmod(os.path.join(stalled, "hc"), 0o755)
        added = self.added({"HC_TERMINAL_ID": "t1", "AGENT_NOTE_HC_SECONDS": "20"}, 3, path_first=[stalled])
        self.assertLessEqual(added, 1.0, "added time %.3f s" % added)
        notes = fx.read_note(self.repo, self.env)
        self.assertIsNotNone(notes, "the commit has a note")
        self.assertEqual((notes[0]["agent"]["harness"], notes[0]["session"]["id"]), ("copilot-cli", "cp-late"))


if __name__ == "__main__":
    unittest.main()
