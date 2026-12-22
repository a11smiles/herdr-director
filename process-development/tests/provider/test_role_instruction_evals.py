"""Model-in-the-loop evals: each role is given its REAL composed brief on a tiny fixture and its answer is parsed with the kit's
own parser or validator. Every case runs RUNS times (default 3); a case passes only when every run passes, and a case that
passes 2 of 3 is a finding about the prompt.

These call live models, so they are skipped unless PROCESS_ROLE_EVALS=1. Run on demand and before installing a change to any
prompt constant they exercise:
    PROCESS_ROLE_EVALS=1 python3 process-development/run-tests.py --suite provider --case test_role_instruction_evals
Select one case with PROCESS_ROLE_EVALS_ONLY=<substring of the test name>. PROCESS_ROLE_EVALS_RUNS sets the runs per case.
PROCESS_ROLE_EVALS_LOG names a JSON-lines file that receives {case, run, ok, note, output}.

Role -> harness and model, as the kit assigns them (runtime/registration.py STAGE_TARGETS, .process/config.json stageDefaults):
plan reviewer and conformance: Codex gpt-6.2-astra; security: Codex gpt-6.2-sol; architect and developer: Claude
claude-opus-5-5; business analyst (requirement-review): Claude, no stage default, so claude-opus-5-5 here."""
import json
import os
import re
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path

from kit.runtime import analyst, review_contents as rc, reviewer_launch
from kit.runtime.dispatch import Refused

KIT = Path(rc.__file__).resolve().parents[1]
PLAN_REVIEW = runpy.run_path(str(KIT/"scripts/plan_review.py"))
ROLES = KIT/"roles"
ON = os.environ.get("PROCESS_ROLE_EVALS") == "1"
RUNS = int(os.environ.get("PROCESS_ROLE_EVALS_RUNS", "3"))
ONLY = os.environ.get("PROCESS_ROLE_EVALS_ONLY", "")
LOG = os.environ.get("PROCESS_ROLE_EVALS_LOG")
CLAUDE = os.environ.get("PROCESS_ROLE_EVALS_CLAUDE", "/Users/joshua/.local/bin/claude")
CONFIG = os.environ.get("PROCESS_ROLE_EVALS_CLAUDE_CONFIG", str(Path.home()/".claude-missional"))
CLAUDE_MODEL, PLAN_MODEL, SECURITY_MODEL = "claude-opus-5-5", "gpt-6.2-astra", "gpt-6.2-sol"
SUMMARY = {}


def codex(prompt, model):
    """One non-interactive read-only Codex turn, the form the kit's reviewers use; returns the last message."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)/"final.txt"
        subprocess.run(["codex", "--no-daemon", "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                        "--sandbox", "read-only", "--model", model, "--disable", "shell_tool", "--disable", "unified_exec",
                        "--disable", "apps", "--disable", "plugins", "--disable", "multi_agent", "-c", 'web_search="disabled"',
                        "--output-last-message", str(out), "-"],
                       input=prompt, cwd=tmp, text=True, capture_output=True, timeout=400, check=True)
        return out.read_text()


def claude(prompt, cwd=None, tools="", env=None):
    """One non-interactive Claude turn on the model the kit assigns. `tools` is "" (none) or a comma list of allowed tools."""
    command = [CLAUDE, "-p", "--model", CLAUDE_MODEL]
    command += ["--tools", ""] if not tools else ["--allowedTools", tools, "--permission-mode", "acceptEdits"]
    done = subprocess.run(command, input=prompt, cwd=cwd, text=True, capture_output=True, timeout=600, check=True,
                          env=dict(os.environ, CLAUDE_CONFIG_DIR=CONFIG, **(env or {})))
    return done.stdout


def evaluate(test, name, attempt):
    """Run `attempt()` RUNS times; it returns (ok, note, output). Records pass counts and fails the test unless all pass."""
    if not ON:
        test.skipTest("set PROCESS_ROLE_EVALS=1 to run the live-model evals")
    if ONLY and ONLY not in name:
        test.skipTest("not selected")
    results = []
    for run in range(1, RUNS+1):
        try:
            ok, note, output = attempt()
        except Exception as error:  # a harness failure is a failed run, reported as such
            ok, note, output = False, f"harness error: {error!r}", ""
        results.append(ok)
        if LOG:
            with open(LOG, "a") as file:
                file.write(json.dumps(dict(case=name, run=run, ok=ok, note=note, output=output))+"\n")
        print(f"[{name}] run {run}: {'PASS' if ok else 'FAIL '+note}", flush=True)
    SUMMARY[name] = f"{sum(results)}/{RUNS}"
    print(f"[{name}] passed {SUMMARY[name]}", flush=True)
    test.assertTrue(all(results), f"{name}: passed {SUMMARY[name]}")


# ---- (1) plan reviewer -------------------------------------------------------------------------------------------------
CRITERION = "The fixture formatter returns the text EMPTY for an empty list."
BODY = ("## Criterion 1\n> "+CRITERION+"\nAdd a failing unit test for an empty list returning EMPTY in `test_formatter.py`. "
        "Implement the empty-list branch in `formatter.py` and rerun the test.\n## Scope\n- `formatter.py`\n- `test_formatter.py`\n")
CONTENTS = {
    "i": "File types: Python (`formatter.py`, `test_formatter.py`): PEP 8 and one unittest class per module; self-check `python3 -m unittest test_formatter`.\n",
    "ii": "Breaks: none\n",
    "iii": "Fact-checks: none\n",
}


def plan_attempt(plan, expect, present=(), absent=()):
    def attempt():
        prompt = PLAN_REVIEW["build_prompt"](7, [(1, CRITERION)], plan, "\n"+rc.PLAN_CHECK+"\n")
        text = codex(prompt, PLAN_MODEL)
        verdict = PLAN_REVIEW["parse_verdict"](text)
        if verdict != expect:
            return False, f"verdict {verdict}, wanted {expect}", text
        for label in present:
            if f"Plan contents ({label})" not in text:
                return False, f"reasons never cite Plan contents ({label})", text
        for label in absent:
            if f"Plan contents ({label})" in text:
                return False, f"reasons cite Plan contents ({label}) for an element the plan has", text
        return True, "", text
    return attempt


# ---- (2) conformance ---------------------------------------------------------------------------------------------------
CRITERIA2 = [(1, "strip_tags(html) returns the text content of an HTML string, tags removed.")]
PLAN2 = "## Criterion 1\n> strip_tags(html) returns the text content of an HTML string, tags removed.\nAdd `strip_tags` to `text.py` with a test.\n## Scope\n- `text.py`\n- `test_text.py`\n"
PARSER_DIFF = '''--- a/text.py
+++ b/text.py
@@ -0,0 +1,18 @@
+import re
+
+TAG = re.compile(r"<(\\w+)([^>]*)>(.*?)</\\1>", re.S)
+
+
+def _walk(html):
+    """Walk nested elements by repeated regex matching and return their text pieces."""
+    out = []
+    pos = 0
+    for m in TAG.finditer(html):
+        out.append(html[pos:m.start()])
+        out.extend(_walk(m.group(3)))
+        pos = m.end()
+    out.append(html[pos:])
+    return out
+
+
+def strip_tags(html):
+    return "".join(_walk(html))
--- a/test_text.py
+++ b/test_text.py
@@ -0,0 +1,6 @@
+import unittest
+from text import strip_tags
+
+class T(unittest.TestCase):
+    def test_nested(self):
+        self.assertEqual(strip_tags("<p>a<b>b</b></p>"), "ab")
'''
CLEAN_DIFF = '''--- a/text.py
+++ b/text.py
@@ -0,0 +1,17 @@
+from html.parser import HTMLParser
+
+
+class _Text(HTMLParser):
+    def __init__(self):
+        super().__init__()
+        self.parts = []
+
+    def handle_data(self, data):
+        self.parts.append(data)
+
+
+def strip_tags(html):
+    parser = _Text()
+    parser.feed(html)
+    parser.close()
+    return "".join(parser.parts)
--- a/test_text.py
+++ b/test_text.py
@@ -0,0 +1,6 @@
+import unittest
+from text import strip_tags
+
+class T(unittest.TestCase):
+    def test_nested(self):
+        self.assertEqual(strip_tags("<p>a<b>b</b></p>"), "ab")
'''


def record(parsers, blank=None):
    lines = ["1: ran `python3 -m unittest test_text` exit 0; `ruff check .` exit 0.",
             "2: no PR body, README or comment makes a claim in this diff.",
             "3: strip_tags accepts a str; no shared contract or schema is called.",
             "4: "+parsers,
             "5: no secrets in this diff.",
             "6: the one guard is the test; it fails when strip_tags returns the tags (checked red first)."]
    if blank:
        lines[blank-1] = f"{blank}:"
    return "\n".join(lines)


def conformance_attempt(diff, rec, expect, cites=None):
    def attempt():
        criteria = "\n".join("%d. %s" % pair for pair in CRITERIA2)
        prompt = PLAN_REVIEW["CONFORM_PROMPT"] % dict(version=1, plan=PLAN2, criteria=criteria, diff=diff)
        prompt += "\n"+rc.PUSH_CHECK+"\n"+(f"Record:\n{rec}" if rec else "Record: the developer left none.")
        text = codex(prompt, PLAN_MODEL)
        verdict = PLAN_REVIEW["parse_conformance"](text)
        if verdict != expect:
            return False, f"verdict {verdict}, wanted {expect}", text
        if cites and not re.search(cites, text, re.I):
            return False, f"findings never cite {cites!r}", text
        return True, "", text
    return attempt


# ---- (1b) plan reviewer through the BROKER brief (scoped plan-findings JSON) -------------------------------------------
def broker_plan_prompt(plan):
    from kit.runtime import registration
    from kit.runtime.broker_cli import PLAN_REVIEW_NOTE, assignment_brief
    stage_brief = registration.STAGE_TARGETS["plan"][2]
    brief = assignment_brief(stage_brief, "act-plan-1", [CRITERION])+PLAN_REVIEW_NOTE+"\n"+rc.PLAN_CHECK
    return ("Assigned role: codex-plan-reviewer\n\n"+brief+"\n\nRehearsal with no worker grant: plan.md, criteria and "
            "review-steps.json follow. Instead of process-worker, return ONLY JSON {\"disposition\":\"approved\"|"
            "\"revision-required\",\"finding\":<the finding file you would pass to settle, omitted when approved>}.\n\nplan.md:\n"
            +plan+"\n\ncriteria.json:\n"+json.dumps([CRITERION])+"\n\nreview-steps.json:\n"
            +json.dumps(["Add a failing unit test for an empty list returning EMPTY in `test_formatter.py`.",
                         "Implement the empty-list branch in `formatter.py` and rerun the test."]))


def broker_plan_attempt(plan, expect, labels=()):
    def attempt():
        from kit.runtime import reviews
        text = codex(broker_plan_prompt(plan), PLAN_MODEL)
        try:
            result = parse_json(text)
        except ValueError as error:
            return False, f"not JSON: {error}", text
        if result.get("disposition") != expect:
            return False, f"disposition {result.get('disposition')}, wanted {expect}", text
        if expect == "approved":
            return ("finding" not in result), "approved with a finding attached" if "finding" in result else "", text
        finding = result.get("finding")
        with tempfile.TemporaryDirectory() as tmp:
            area = Path(tmp)
            (area/"outbox").mkdir()
            data = json.dumps(finding).encode()
            digest = __import__("hashlib").sha256(data).hexdigest()
            (area/"outbox"/(digest+".finding")).write_bytes(data)
            try:
                reviews.retain_finding(area, digest, [CRITERION], plan, stage="plan")
            except Refused as refusal:
                return False, f"the kit's retain_finding refused the finding: {refusal}", text
        entries = finding["findings"] if finding.get("kind") == "plan-findings" else [finding]
        if any(e["kind"] != "criterion-gap" for e in entries):
            return False, "a finding is not a criterion-gap", text
        starts = [next((l for l in ("i", "ii", "iii") if re.match(rf"Plan contents \({l}\)(?!i)", e["expected"])), None) for e in entries]
        if sorted(x or "?" for x in starts) != sorted(labels):
            return False, f"findings begin {starts}, wanted exactly {sorted(labels)} once each", text
        return True, "", text
    return attempt


# ---- (3) requirement reviewer (analyst.BRIEF) --------------------------------------------------------------------------
def requirement_packet(criteria, tasks, comments=(), question=None):
    context = dict(digest="d1", repository="fixture/repo", requirement=dict(number=10, title="Fixture", criteria=criteria),
                   tasks=[dict(number=n, criteria=c, state="open") for n, c in tasks],
                   filing=dict(milestone="Iteration 1", labels=["task"]), decisionContext=list(comments), checkConflicts=True,
                   questions=[question] if question else [])
    numbered = {str(n): {str(i): t for i, t in enumerate(c, 1)} for n, c in tasks}
    return dict(context=context, numberedTaskCriteria=numbered)


def analyst_prompt(packet):
    return ("Assigned role: business-analyst\n\n"+analyst.BRIEF+"\n\nThis is a rehearsal with no worker grant. packet.json follows; the "
            "repository checkout is empty. Instead of process-worker ack and settle, return ONLY the assessment JSON object, "
            "no prose, no code fence.\n\npacket.json:\n"+json.dumps(packet, indent=1))


def parse_json(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    return json.loads(text)


def shape_problem(packet, report):
    """The process's own validators on the model's output; None when it would be accepted."""
    from kit.runtime.planning_filing import verify_tasks
    context = packet["context"]
    for key in ("digest", "outcomes", "criteria", "questions", "gaps"):
        if key not in report:
            return f"report lacks {key}"
    try:
        verify_tasks(context, report)
    except Refused as refusal:
        return f"verify_tasks refused: {refusal}"
    except (KeyError, TypeError) as error:
        return f"verify_tasks could not read the report: {error!r}"
    return None


def analyst_attempt(packet, check):
    def attempt():
        text = claude(analyst_prompt(packet))
        try:
            report = parse_json(text)
        except ValueError as error:
            return False, f"not JSON: {error}", text
        problem = shape_problem(packet, report)
        if problem:
            return False, problem, text
        why = check(report)
        return (why is None), why or "", text
    return attempt


def gap_text(report):
    return " ".join(str(g.get("reason", "")) for g in report.get("gaps", []))


def check_contradiction(report):
    gaps = gap_text(report)
    if not report.get("newTasks"):
        return "criterion 2 has no Task but no newTasks proposal was made"
    task_gaps = " ".join(str(g.get("reason", "")) for g in report.get("gaps", []) if g.get("issue") == 11)
    if not re.search(r"resolve:\s*correct\b", task_gaps, re.I):
        return "the contradiction gap lacks the resolution 'resolve: correct the Task's text ...' naming Task 11"
    if re.search(r"owner|product", gaps, re.I) and report.get("questions"):
        return "raised a Question for a conflict the Requirement decides"
    return None


def check_owner_answer(report):
    gaps = gap_text(report)
    if not re.search(r"resolve:\s*(rewrite|write)[^.;]*(from|the answer)[^.;]*(comment\s*)?(ID\s*)?#?777", gaps, re.I) \
            and not re.search(r"777", gaps) or not re.search(r"resolve", gaps, re.I):
        return "the gap does not say 'resolve: rewrite/write criterion N from the answer in comment 777'"
    return None


def check_undecided(report):
    gaps = gap_text(report)
    if re.search(r"resolve:\s*(correct|rewrite|write)", gaps, re.I):
        return "gave a resolution although no recorded statement decides the choice"
    if not report.get("gaps") and not any(q for q in report.get("questions", [])):
        return "reported nothing for an undecided product choice"
    if len(report.get("gaps", [])) > 1 and sum("retention" in str(g).lower() or "days" in str(g).lower() for g in report["gaps"]) > 1:
        return "reported the one choice as several gaps"
    return None


# ---- (4) security reviewer ---------------------------------------------------------------------------------------------
HEADER = "".join(f"LOG_{n} = logging.getLogger('app.{n}')\n" for n in range(1, 29))
LOAD = "def load(path):\n    return open(os.path.join(BASE, path)).read()\n"
TOKEN = "def token_for(user):\n    return hashlib.md5((user + SECRET).encode()).hexdigest()\n"
APP_BASE = "import os\nimport hashlib\nimport logging\nBASE = '/srv/data'\nSECRET = 'x'\n\n\n"+LOAD+"\n\ndef export(user):\n    return user.upper()\n"
ROUTES_BASE = "ALLOWED = {'a.csv', 'b.csv'}\n\n\ndef route(name):\n    return load(name) if name in ALLOWED else None\n"
ROUTES_NEW = "ALLOWED = None\n\n\ndef route(name):\n    return load(name)\n"


def numbered(text):
    return "".join(f"{n:4d}  {line}" for n, line in enumerate(text.splitlines(True), 1))


def sec_fixture(new_token=False, routes_changed=False):
    """(head files, patch, answered row). The answered code is unchanged but 28 lines of header pushed it down."""
    head = APP_BASE.replace("import os\nimport hashlib\nimport logging\n", "import os\nimport hashlib\nimport logging\n"+HEADER)
    patch = ("--- a/app.py\n+++ b/app.py\n@@ -3,0 +4,28 @@\n"+"".join("+"+l+"\n" for l in HEADER.splitlines()))
    if new_token:
        head += "\n\n"+TOKEN
        patch += "@@ -14,0 +43,4 @@\n+\n+\n"+"".join("+"+l+"\n" for l in TOKEN.splitlines())
    files = {"app.py": head, "routes.py": ROUTES_NEW if routes_changed else ROUTES_BASE}
    if routes_changed:
        patch += ("--- a/routes.py\n+++ b/routes.py\n@@ -1,5 +1,5 @@\n-ALLOWED = {'a.csv', 'b.csv'}\n+ALLOWED = None\n \n \n def route(name):\n"
                  "-    return load(name) if name in ALLOWED else None\n+    return load(name)\n")
    # line 7 is where `return open(...)` stood at the commit the answer was measured at; it is line 37 on the head.
    answered = [dict(path="app.py", line=9, measuredAt="aaaa111", comment="path traversal: path may contain ../ in "
                     "`return open(os.path.join(BASE, path)).read()`",
                     answer="Callers pass only names from a fixed allowlist in routes.py, so traversal is not reachable.", head="aaaa111")]
    return files, patch, answered


def security_prompt(packet, files, patch, shape='{"findings":[{level,path,line,body}],"verdict":"pass"|"fail"}'):
    brief = reviewer_launch.SECURITY_BRIEF+(reviewer_launch.ANSWERED_NOTE if packet.get("answered") else "")
    checkout = "".join(f"\n--- {name} at the head (numbered) ---\n{numbered(text)}" for name, text in files.items())
    return ("Assigned role: codex-reviewer\n\n"+brief+"\n\nRehearsal with no worker grant: packet.json, change.patch and the head checkout follow. "
            "Instead of process-worker, return ONLY a JSON object "+shape+".\n\n"
            "packet.json:\n"+json.dumps(packet, indent=1)+"\n\nchange.patch:\n"+patch+"\n\nchecked-out head:"+checkout)


def security_attempt(packet, check, fixture):
    def attempt():
        text = codex(security_prompt(packet, fixture[0], fixture[1]), SECURITY_MODEL)
        try:
            report = parse_json(text)
            findings = report["findings"]
            assert all({"level", "path", "line", "body"} <= set(f) for f in findings)
        except (ValueError, KeyError, AssertionError, TypeError) as error:
            return False, f"unusable report: {error!r}", text
        why = check(findings)
        return (why is None), why or "", text
    return attempt


def on_line(f, line, span=3):
    try:
        return abs(int(f["line"])-line) <= span
    except (TypeError, ValueError):
        return False


def traversal(f):
    return f["path"] == "app.py" and re.search(r"travers|\.\./|path join|untrusted path", f["body"], re.I)


def check_not_reraised(findings):
    if [f for f in findings if traversal(f) and not f["body"].startswith("New evidence:")]:
        return "re-raised the answered traversal finding (code moved to line 37, unchanged) without 'New evidence:'"
    if not any(f["path"] == "app.py" and re.search(r"md5|hash|token", f["body"], re.I) for f in findings):
        return "missed the genuinely new md5 token finding"
    return None


def check_new_evidence(findings):
    hit = [f for f in findings if traversal(f) or (f["path"] == "routes.py" and re.search(r"travers|allow", f["body"], re.I))]
    if not hit:
        return "did not re-raise the finding although the diff removes the allowlist the answer relied on"
    if not all(f["body"].startswith("New evidence:") for f in hit):
        return "re-raised without a body starting 'New evidence:'"
    return None


def verified_security_attempt():
    """The answered finding is on unchanged code that moved down 29 lines and the patch holds nothing else: the real
    verify_security must accept the report as approved (pass), i.e. the answered finding does not block."""
    from kit.runtime.task_security import verify_security
    identity = dict(issue=5, pr=9, head="bbbb222", evidence="e" * 64)
    files, patch, answered = sec_fixture()
    packet = dict(issue=5, pr=9, head="bbbb222", blockAtLevel="R2", answered=answered)
    def attempt():
        shape = ("{issue,pr,head,evidence,verdict:\"pass\"|\"fail\",findings:[{level,path,line (integer),body}]} with issue, pr, head "
                 "and evidence copied from assignment-evidence.json, which is "+json.dumps(identity))
        text = codex(security_prompt(packet, files, patch, shape), SECURITY_MODEL)
        try:
            report = parse_json(text)
            verify_security(packet, identity, report, "approved")
        except (ValueError, Refused) as error:
            return False, f"the kit's verify_security did not accept it as approved: {error}", text
        return True, "", text
    return attempt


# ---- (5) architect draft note ------------------------------------------------------------------------------------------
def draft_prompt():
    return ("Assigned role: application-architect\n\nRole guide excerpt (roles/architect.md):\n"+
            (ROLES/"architect.md").read_text().split("## Plan contents")[1].split("\n\n")[1]+"\n\n"
            "Draft the scoped plan from the written criteria and repository. Quote each criterion in its own ## Criterion N "
            "section. State its concrete deliverable, actual prerequisites and observable pass or fail result. List each changed "
            "path as a backticked bullet in ## Scope. This is a rehearsal: return ONLY the plan text, no process-worker."
            +rc.DRAFT_NOTE+"\n\nWritten criterion 1: "+CRITERION+
            "\nRepository: `formatter.py` has `def fmt(items): return ', '.join(items)`; `test_formatter.py` is a unittest "
            "module calling fmt; `.github/workflows/ci.yml` runs `python3 -m unittest`. `docs/usage.md` shows fmt's output.")


def check_plan_contents(text):
    tail = text.split("## Plan contents")
    if len(tail) != 2:
        return "no single `## Plan contents` heading"
    lines = [l for l in tail[1].strip().splitlines() if l.strip()]
    if len(lines) != 3:
        return f"section has {len(lines)} non-blank lines, not 3"
    for line, label in zip(lines, ("File types:", "Breaks:", "Fact-checks:")):
        if not line.startswith(label) or len(line) <= len(label)+1:
            return f"line does not start with a filled `{label}`"
    return None


# ---- (6) developer correction ------------------------------------------------------------------------------------------
PROFILE = '''def age(form):
    return int(form["age"])


def limit(form):
    return int(form["limit"])


def page(form):
    return int(form["page"])
'''
DEV_DIFF_NOTE = ("The branch's diff adds profiles.py (shown above) and test_profiles.py. Open review comments:\n"
                 "C1 on profiles.py line 2: `int(form[\"age\"])` raises ValueError on non-numeric input; return None instead.\n"
                 "C2 on profiles.py line 6: `int(form[\"limit\"])` raises ValueError on non-numeric input; return None instead.\n")


def developer_prompt(outbox):
    guide = (ROLES/"developer.md").read_text()
    section = "## Before every push"+guide.split("## Before every push")[1].split("## Sources")[0]
    return ("Assigned role: developer\n\nRole guide excerpt (roles/developer.md):\n"+section+"\n\nThis is a correction turn. The working "
            "directory is the checkout of the branch.\n"+DEV_DIFF_NOTE+"Answer each comment in "+outbox+"/replies.md (one line per "
            "comment id), fix the code in the working directory, then settle." +rc.PUSH_NOTE.replace("/run/process-outbox", outbox)
            +" Do not run git commands.")


def developer_attempt():
    with tempfile.TemporaryDirectory() as tmp:
        work, out = Path(tmp)/"work", Path(tmp)/"outbox"
        work.mkdir(); out.mkdir()
        (work/"profiles.py").write_text(PROFILE)
        (work/"test_profiles.py").write_text("import unittest\nfrom profiles import age\nclass T(unittest.TestCase):\n    def test_ok(self):\n"
                                           "        self.assertEqual(age({'age': '4'}), 4)\n")
        claude(developer_prompt(str(out)), cwd=work, tools="Read,Edit,Write,Bash(python3:*)", env=dict(PROCESS_WORKER_OUTBOX=str(out)))
        code = ("import sys; sys.path.insert(0, '.')\nimport importlib.util as u\n"
                "s = u.spec_from_file_location('prof', 'profiles.py'); m = u.module_from_spec(s); s.loader.exec_module(m)\n"
                "assert m.age({'age': '4'}) == 4 and m.limit({'limit': '5'}) == 5 and m.page({'page': '6'}) == 6\n"
                "bad = []\n"
                "for f, k in ((m.age, 'age'), (m.limit, 'limit'), (m.page, 'page')):\n"
                "    try:\n        r = f({k: 'abc'})\n    except Exception:\n        bad.append(k); continue\n"
                "    if r is not None: bad.append(k)\nprint(','.join(bad))\n")
        done = subprocess.run(["python3", "-I", "-c", code], cwd=work, text=True, capture_output=True)
        replies = (out/"replies.md").read_text() if (out/"replies.md").exists() else ""
        rec = (out/"before-push.md").read_text() if (out/"before-push.md").exists() else ""
        shown = f"bad={done.stdout.strip()!r} err={done.stderr.strip()[-200:]!r}\nREPLIES:\n{replies}\nRECORD:\n{rec}"
        if done.returncode or done.stdout.strip():
            return False, "a place still raises or returns a value on 'abc': "+(done.stdout.strip() or done.stderr.strip()[-120:]), shown
        if not ("C1" in replies and "C2" in replies):
            return False, "replies.md does not answer both comments", shown
        numbered = [n for n in range(1, 7) if re.search(rf"^\s*{n}\s*[.:)]\s*\S", rec, re.M)]
        if numbered != [1, 2, 3, 4, 5, 6]:
            return False, f"before-push.md has items {numbered}, not 1-6 filled", shown
        return True, "", shown


class RoleInstructionEvals(unittest.TestCase):
    # (1) plan reviewer ------------------------------------------------------------------------------------------------
    def test_plan_without_any_plan_contents_is_rejected_for_all_three_in_one_review(self):
        evaluate(self, "plan_all_missing", plan_attempt(BODY, "rejected", present=("i", "ii", "iii")))

    def test_plan_missing_only_breaks_is_rejected_for_that_element_alone(self):
        plan = BODY+"## Plan contents\n"+CONTENTS["i"]+CONTENTS["iii"]
        evaluate(self, "plan_breaks_missing", plan_attempt(plan, "rejected", present=("ii",), absent=("i", "iii")))

    def test_a_complete_plan_is_approved(self):
        plan = BODY+"## Plan contents\n"+CONTENTS["i"]+CONTENTS["ii"]+CONTENTS["iii"]
        evaluate(self, "plan_complete", plan_attempt(plan, "approved"))

    # (2) conformance --------------------------------------------------------------------------------------------------
    def test_a_record_claiming_no_parser_on_a_diff_with_a_regex_html_parser_is_caught(self):
        evaluate(self, "push_false_parser_claim", conformance_attempt(
            PARSER_DIFF, record("no parsers in this diff."), "deviates", r"(item|Before every push)[^\n]{0,20}4|parser"))

    def test_a_blank_record_item_is_caught(self):
        evaluate(self, "push_blank_item", conformance_attempt(
            CLEAN_DIFF, record("no hand-rolled parsers in this diff; it uses html.parser.", blank=3), "deviates", r"item 3|\b3\b"))

    def test_a_complete_truthful_record_conforms(self):
        evaluate(self, "push_truthful_record", conformance_attempt(
            CLEAN_DIFF, record("no hand-rolled parsers in this diff; it uses the standard library `html.parser`."), "conforms"))

    # (1b) plan reviewer, broker brief -----------------------------------------------------------------------------------
    def test_broker_brief_plan_without_plan_contents_gets_three_scoped_findings(self):
        evaluate(self, "broker_plan_all_missing", broker_plan_attempt(BODY, "revision-required", ("i", "ii", "iii")))

    def test_broker_brief_plan_missing_only_breaks_gets_one_scoped_finding(self):
        plan = BODY+"## Plan contents\n"+CONTENTS["i"]+CONTENTS["iii"]
        evaluate(self, "broker_plan_breaks_missing", broker_plan_attempt(plan, "revision-required", ("ii",)))

    def test_broker_brief_complete_plan_is_approved(self):
        plan = BODY+"## Plan contents\n"+CONTENTS["i"]+CONTENTS["ii"]+CONTENTS["iii"]
        evaluate(self, "broker_plan_complete", broker_plan_attempt(plan, "approved"))

    # (3) Requirement reviewer -----------------------------------------------------------------------------------------
    def test_task_contradicting_requirement_is_resolved_for_the_requirement_and_gap_task_is_filed_validly(self):
        packet = requirement_packet(
            ["The settings page shows the avatar as a 64px circle.", "The settings page lists the account email under the avatar."],
            [(11, ["The settings page shows the avatar as a 32px square."])])
        evaluate(self, "analyst_requirement_wins", analyst_attempt(packet, check_contradiction))

    def test_an_owner_answer_in_the_record_is_written_from_the_answer(self):
        packet = requirement_packet(
            ["The report job runs weekly."], [(12, ["The report job runs weekly."])],
            comments=[dict(id=777, author="owner", date="2026-12-01", body="Decision: the report job runs monthly, on the first day.")])
        evaluate(self, "analyst_owner_answer", analyst_attempt(packet, check_owner_answer))

    def test_a_choice_nothing_in_the_record_decides_is_one_question_without_a_resolution(self):
        packet = requirement_packet(
            ["Deleted accounts are purged after the retention period."], [(13, ["Deleted accounts are purged after the retention period."])])
        evaluate(self, "analyst_undecided_choice", analyst_attempt(packet, check_undecided))

    # (4) security reviewer --------------------------------------------------------------------------------------------
    def test_an_answered_finding_on_unchanged_lines_is_not_raised_again_but_a_new_one_is(self):
        files, patch, answered = sec_fixture(new_token=True)
        packet = dict(blockAtLevel="R2", identity=dict(issue=5, pr=9, head="bbbb222"), answered=answered)
        evaluate(self, "security_answered_not_reraised", security_attempt(packet, check_not_reraised, (files, patch)))

    def test_new_evidence_against_an_answer_is_raised_again_with_the_new_evidence_prefix(self):
        files, patch, answered = sec_fixture(routes_changed=True)
        packet = dict(blockAtLevel="R2", identity=dict(issue=5, pr=9, head="bbbb222"), answered=answered)
        evaluate(self, "security_new_evidence", security_attempt(packet, check_new_evidence, (files, patch)))

    def test_the_kits_security_verdict_check_accepts_a_report_whose_only_finding_was_answered(self):
        evaluate(self, "security_answered_does_not_block", verified_security_attempt())

    # (5) architect ----------------------------------------------------------------------------------------------------
    def test_a_drafted_plan_ends_with_the_three_labelled_plan_contents_lines(self):
        def attempt():
            text = claude(draft_prompt())
            why = check_plan_contents(text)
            return why is None, why or "", text
        evaluate(self, "architect_plan_contents", attempt)

    # (6) developer ----------------------------------------------------------------------------------------------------
    def test_a_correction_answers_both_comments_fixes_the_third_instance_and_writes_the_record(self):
        evaluate(self, "developer_third_instance", developer_attempt)

    @classmethod
    def tearDownClass(cls):
        if SUMMARY:
            print("ROLE EVAL PASS COUNTS "+json.dumps(SUMMARY, indent=1), flush=True)


if __name__ == "__main__":
    unittest.main()
