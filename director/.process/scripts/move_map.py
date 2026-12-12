"""Generate, render and check the shared-kit move inventory of the tracked .process/ paths at a pinned revision.

Usage (python3 -I -B, standard library only):
  move_map.py json [--sha <sha>] [--data <file>] [--repo <dir>]   print the inventory JSON
  move_map.py render <inventory.json> --pr <n>                    print the PR-body move-map section
  move_map.py check <body.md> <inventory.json> [--repo <dir>]     expand the body's section and compare it

The data file defaults to move_map_data.json in the current folder. The generator reads the pinned tree with git (ls-tree, show), never the working tree. Each path gets one
origin: a discovered delegate, else an exception, else its one matching rule. `render` and `check` read the rules
only from the inventory's own `data`, so a saved inventory renders and checks without the data file.
Exit codes: 0 success; 2 a validation failure (each problem named on stderr) or bad arguments.
"""
import argparse
import ast
import collections
import fnmatch
import json
import os
import posixpath
import re
import subprocess
import sys

ROOT = os.getcwd()  # the repository the command is run in; --repo names another
INVENTORY_SCOPE = ".process"
CLASSES = ("kit", "project.json", "project-specific")
STAYING_CLASSES = ("kit", "project.json")
DATA_SECTIONS = ("rules", "exceptions", "delegateRule", "extractions")
DELEGATE_FIELDS = ("scope", "exclude", "files", "runs", "disposition")
BASENAME = "{basename}"
RUN_CALLS = ("runpy.run_path", "exec")
SAFE_CALLS = frozenset(("os.path.join", "os.path.dirname", "os.path.basename", "os.path.realpath", "os.path.abspath",
                        "os.path.normpath", "os.path.isfile", "os.path.isdir", "os.path.exists", "os.access",
                        "sys.exit", "print", "open"))
SAFE_MODULES = frozenset(("os", "os.path", "sys", "runpy"))
GUARDED_MODULES = frozenset(("runpy", "os", "sys"))
GUARDED_NAMES = frozenset(("__name__",))
REPOSITORY_ROOT = "/repository"  # stand-in absolute root under which __file__ is resolved
SYMLINK_MODE = "120000"  # git's tree mode for a symbolic link
TRUSTED_CALLEES = frozenset(name for name in SAFE_CALLS | set(RUN_CALLS) if name.split(".")[0] in GUARDED_MODULES)
SCOPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef, ast.ListComp, ast.SetComp,
          ast.DictComp, ast.GeneratorExp)
KEY = re.compile(r"^[A-Za-z][A-Za-z0-9]*(\.[A-Za-z][A-Za-z0-9]*)*$")
BEGIN = "<!-- move-map:begin -->"
END = "<!-- move-map:end -->"
PIN_LINE = re.compile(r"^pin: `([^`]*)`$")
DELEGATE_LINE = re.compile(r"^`delegate-rule: scope=(.+?) minus (.+?), files=([^,]+), runs=([^,]+), "
                           r"disposition=(.+), count=([^`,]*)`$")
COUNT = re.compile(r"[0-9]+")
SEPARATOR_ROW = re.compile(r"^\|[-| :]+\|$")
TABLES = {
    "Rules": ("id", "glob", "class", "destination"),
    "Exceptions": ("old", "class", "new", "reason"),
    "Delegates": ("old", "runner", "runnerNew", "disposition"),
    "Extractions": ("id", "path", "kit file", "kit section", "key"),
}
CELL_ESCAPES = {"\\": "\\\\", "|": "\\|", "`": "\\`", "\r": "\\r", "\n": "\\n"}
CELL_UNESCAPES = {escaped[1]: character for character, escaped in CELL_ESCAPES.items()}


class MapError(Exception):
    """One or more named validation problems."""

    def __init__(self, problems):
        super().__init__("\n".join(problems))
        self.problems = list(problems)


# Pinned tree

class PinnedTree:
    """The tracked paths under .process/ at one commit, and their blob contents on request.

    The revision given (a SHA, an abbreviation or a symbolic name such as HEAD) is resolved once to the commit's
    full SHA, which every later read and the emitted pin use, so a moving name can't change what is inventoried.
    Every symlink tracked anywhere in that commit (mode 120000) is recorded, so a path through one is never
    resolved lexically."""

    def __init__(self, repo, revision):
        self.repo = repo
        verified = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", revision + "^{commit}"],
                                  capture_output=True, text=True)
        if verified.returncode != 0:
            raise MapError(["pin: %s is not a commit in %s" % (revision, repo)])
        self.sha = verified.stdout.strip()
        listed = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "-z", "--name-only", self.sha, "--",
                                 INVENTORY_SCOPE], capture_output=True, check=True)
        self.paths = sorted(name for name in listed.stdout.decode("utf-8").split("\0") if name)
        self.path_set = set(self.paths)
        everything = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "-z", self.sha], capture_output=True,
                                    check=True)
        self.symlinks = frozenset(item.split("\t", 1)[1] for item in everything.stdout.decode("utf-8").split("\0")
                                  if item.startswith(SYMLINK_MODE + " "))

    def source(self, path):
        """Return the pinned blob of path, read with git show <sha>:<path>."""
        return subprocess.run(["git", "-C", self.repo, "show", "%s:%s" % (self.sha, path)],
                              capture_output=True, check=True).stdout


# Rules

def split_glob(glob):
    """Return (prefix, tail): tail is '**', '*' or '' (an exact path); wildcards only as the last segment."""
    for tail in ("**", "*"):
        if glob.endswith("/" + tail):
            prefix = glob[:-len(tail)]
            break
    else:
        prefix, tail = glob, ""
    if "*" in prefix:
        raise ValueError("wildcards are allowed only as the last segment")
    return prefix, tail


def glob_matches(glob, path):
    prefix, tail = split_glob(glob)
    if not tail:
        return path == glob
    rest = path[len(prefix):] if path.startswith(prefix) else ""
    return bool(rest) and (tail == "**" or "/" not in rest)


def rule_destination(rule, path):
    if rule["dest"] == "stays":
        return path
    prefix, tail = split_glob(rule["glob"])
    if not tail:
        return rule["dest"]
    return split_glob(rule["dest"])[0] + path[len(prefix):]


def validate_rules(rules, problems):
    """Keep the well-formed rules; name each malformed one."""
    valid = []
    seen = set()
    for rule in rules:
        name = rule.get("id") or "(no id)"
        if not isinstance(rule.get("glob"), str) or not isinstance(rule.get("dest"), str):
            problems.append("rule %s: glob %r and destination %r must both be text" % (name, rule.get("glob"),
                                                                                        rule.get("dest")))
            continue
        try:
            tail = split_glob(rule["glob"])[1]
            dest_tail = "" if rule["dest"] == "stays" else split_glob(rule["dest"])[1]
        except ValueError as error:
            problems.append("rule %s: %s" % (name, error))
            continue
        if not rule.get("id") or name in seen:
            problems.append("duplicate: rule id %s is blank or repeated" % name)
        elif rule.get("class") not in CLASSES:
            problems.append("rule %s: class %r is not one of %s" % (name, rule.get("class"), ", ".join(CLASSES)))
        elif rule["class"] in STAYING_CLASSES and rule.get("dest") != "stays":
            problems.append("rule %s: a %s rule must have destination stays" % (name, rule["class"]))
        elif rule.get("dest") != "stays" and dest_tail != tail:
            problems.append("rule %s: destination %s does not mirror glob %s" % (name, rule.get("dest"),
                                                                                  rule.get("glob")))
        else:
            valid.append(rule)
        seen.add(name)
    return valid


def match_rules(rules, paths, problems):
    """Return {path: rule} for each path one rule matches; name overlaps and rules matching nothing."""
    matched = {}
    used = set()
    for path in paths:
        hits = [rule for rule in rules if glob_matches(rule["glob"], path)]
        used.update(rule["id"] for rule in hits)
        if len(hits) > 1:
            problems.append("duplicate: %s matches rules %s" % (path, ", ".join(rule["id"] for rule in hits)))
        elif hits:
            matched[path] = hits[0]
    for rule in rules:
        if rule["id"] not in used:
            problems.append("stale: rule %s (%s) matches no pinned path" % (rule["id"], rule["glob"]))
    return matched


# Delegates

def binding_name(node):
    """The name a node binds, or None."""
    if isinstance(node, ast.Name):
        return None if isinstance(node.ctx, ast.Load) else node.id
    if isinstance(node, ast.arg):
        return node.arg
    if isinstance(node, ast.alias):
        return node.asname or node.name.split(".")[0]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler)):
        return node.name
    if type(node).__name__ in ("MatchAs", "MatchStar"):
        return node.name
    if type(node).__name__ == "MatchMapping":
        return node.rest
    return None


def accepts_no_arguments(function):
    """True for a def every parameter of which is satisfied by a call with no arguments (a default, *args or
    **kwargs); False for anything that isn't a def."""
    if not isinstance(function, ast.FunctionDef):
        return False
    arguments = function.args
    positional = list(getattr(arguments, "posonlyargs", [])) + list(arguments.args)
    return len(positional) <= len(arguments.defaults) and all(default is not None for default in arguments.kw_defaults)


def root_name(node):
    """The name an attribute or item chain starts from (os for os.path.join or os.environ['X']), else None."""
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def written_path(node):
    """The dotted object a write replaces or changes: 'os.path.join' for os.path.join = ..., 'sys.modules' for
    sys.modules['runpy'] = ...; None when the chain doesn't start from a plain name."""
    if isinstance(node, ast.Subscript):
        node = node.value
    parts = []
    while isinstance(node, ast.Attribute):
        parts.insert(0, node.attr)
        node = node.value
    return ".".join([node.id] + parts) if isinstance(node, ast.Name) else None


def changes_trusted(path):
    """True when writing path can change a callee the proof trusts (it is one, or contains one) or an import
    (anything in sys.modules)."""
    return path is None or path == "sys.modules" or path.startswith("sys.modules.") or any(
        trusted == path or trusted.startswith(path + ".") for trusted in TRUSTED_CALLEES)


def argument(call, index, keyword):
    """A call's argument by position, else by keyword; None when absent or behind a starred argument."""
    if any(isinstance(item, ast.Starred) for item in call.args[:index + 1]):
        return None
    if len(call.args) > index:
        return call.args[index]
    return next((item.value for item in call.keywords if item.arg == keyword), None)


class Scopes:
    """Lexical scopes of one parsed source: which binding a name used in a scope refers to.

    Every write decides which scope a name belongs to, as Python does; only reachable writes (outside branches a
    constant test never takes) count as bindings, so a name whose only write is unreachable has no binding."""

    def __init__(self, tree):
        self.parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        self.declared = {}
        written = collections.defaultdict(list)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                for name in node.names:
                    self.declared[(self.scope_of(node), name)] = type(node)
            name = binding_name(node)
            if name:
                written[(self.scope_of(node), name)].append(node)
        self.local = set(key for key in written if key not in self.declared)
        self.bindings = collections.defaultdict(list)
        for (scope, name), nodes in written.items():
            self.bindings[(self.home(name, scope), name)].extend(node for node in nodes if not self.is_dead(node))
        self.callers = collections.defaultdict(list)
        for node in self.parents:
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not self.is_dead(node):
                called = self.binding_node(node.func.id, self.scope_of(node))
                if isinstance(called, ast.FunctionDef):
                    self.callers[called].append(node)

    def scope_of(self, node):
        """The nearest module, function, lambda, class or comprehension enclosing node."""
        parent = self.parents[node]
        while not isinstance(parent, SCOPES):
            parent = self.parents[parent]
        return parent

    def outer(self, scope):
        """The scope a free name in scope looks in next (class scopes are skipped), or None past the module."""
        if isinstance(scope, ast.Module):
            return None
        scope = self.scope_of(scope)
        while isinstance(scope, ast.ClassDef):
            scope = self.scope_of(scope)
        return scope

    def home(self, name, scope):
        """The scope whose binding of name a use or write in scope refers to, as Python resolves it."""
        while scope is not None:
            kind = self.declared.get((scope, name))
            if kind is ast.Global:
                return self.module(scope)
            if kind is None and ((scope, name) in self.local or isinstance(scope, ast.Module)):
                return scope
            scope = self.outer(scope)
        return None

    def module(self, scope):
        while not isinstance(scope, ast.Module):
            scope = self.outer(scope)
        return scope

    def binding_node(self, name, scope):
        """The one node binding name as seen from scope, or None when it is unbound there or bound more than once;
        execution order is not considered (see visible_binding)."""
        binds = self.bindings.get((self.home(name, scope), name), [])
        return binds[0] if len(binds) == 1 else None

    def visible_binding(self, name, use):
        """The one node binding name as seen from the use node, only when it is executed before that use."""
        home = self.home(name, self.scope_of(use))
        binding = self.binding_node(name, self.scope_of(use))
        return binding if binding is not None and self.precedes(binding, home, use) else None

    def statement_of(self, node):
        while not isinstance(node, ast.stmt):
            node = self.parents[node]
        return node

    def precedes(self, binding, home, use):
        """True when the binding's statement, written in home's own code, runs before use on every path that
        reaches it: it dominates every point in home's code at which use can run (the use itself, or each call or
        definition that runs the use's scope)."""
        if self.scope_of(binding) is not home:
            return False
        statement = self.statement_of(binding)
        points = self.entry_points(use, home, frozenset())
        return bool(points) and all(self.dominates(statement, point) for point in points)

    def entry_points(self, node, home, seen):
        """Every node in home's own code through which node can run: itself, or the sites that run its scope."""
        scope = self.scope_of(node)
        if scope is home:
            return [node]
        if scope in seen or isinstance(scope, ast.Module):
            return []
        sites = self.callers[scope] if isinstance(scope, ast.FunctionDef) else [scope]
        return [point for site in sites for point in self.entry_points(site, home, seen | {scope})]

    def always_block(self, statement):
        """(the statement or the constant if around it, the statement list it always runs in), climbing out of the
        branch a constant if always takes; the list is None when the statement isn't directly in one."""
        node, parent = statement, self.parents[statement]
        while isinstance(parent, ast.If) and isinstance(parent.test, ast.Constant) \
                and (node in parent.body if parent.test.value else node in parent.orelse):
            node, parent = parent, self.parents[parent]
        for field in ("body", "orelse", "finalbody"):
            block = getattr(parent, field, None)
            if isinstance(block, list) and node in block:
                return node, block
        return node, None

    def dominates(self, statement, point):
        """True when statement runs on every path to point: point lies inside a later statement of the block the
        statement always runs in (so no nonconstant branch, loop or handler can skip it)."""
        anchor, block = self.always_block(statement)
        if block is None:
            return False
        owner = self.parents[anchor]
        child = point
        while child is not None and not (self.parents.get(child) is owner and child in block):
            child = self.parents.get(child)
        return child is not None and block.index(child) > block.index(anchor)

    def assigned_value(self, name, use):
        """The value of the one plain single-target assignment binding name, executed before the use, else None."""
        target = self.visible_binding(name, use)
        statement = self.parents.get(target)
        if isinstance(statement, ast.Assign) and statement.targets == [target] \
                or isinstance(statement, ast.AnnAssign) and statement.target is target and statement.value:
            return statement.value
        return None

    def is_builtin(self, name, scope):
        """True when name used in scope is the builtin (or module attribute such as __file__): never bound in the
        scope it resolves to."""
        home = self.home(name, scope)
        return isinstance(home, ast.Module) and not self.bindings.get((home, name))

    def imported(self, name, use):
        """The dotted module or attribute name bound to name by its one import, executed before the use, else
        None: 'runpy' for import runpy, 'os' for import os.path, 'runpy.run_path' for from runpy import run_path."""
        node = self.visible_binding(name, use)
        statement = self.parents.get(node)
        if isinstance(statement, ast.Import):
            return node.name if node.asname else node.name.split(".")[0]
        if isinstance(statement, ast.ImportFrom) and not statement.level and statement.module:
            return statement.module + "." + node.name
        return None

    def is_dead(self, node):
        """True when node sits in a branch a constant test never takes: the body of an if, while or conditional
        expression whose test is a falsy literal, or the else of an if or conditional expression whose test is a
        truthy literal."""
        child, parent = node, self.parents.get(node)
        while parent is not None:
            if isinstance(parent, (ast.If, ast.While, ast.IfExp)) and isinstance(parent.test, ast.Constant):
                body = parent.body if isinstance(parent.body, list) else [parent.body]
                orelse = parent.orelse if isinstance(parent.orelse, list) else [parent.orelse]
                if child in body and not parent.test.value:
                    return True
                if child in orelse and parent.test.value and not isinstance(parent, ast.While):
                    return True
            child, parent = parent, self.parents.get(parent)
        return False

    def calling_function(self, node):
        """The nearest function whose body holds node, or None at module level."""
        scope = self.scope_of(node)
        while not isinstance(scope, (ast.FunctionDef, ast.Module)):
            scope = self.scope_of(scope)
        return scope if isinstance(scope, ast.FunctionDef) else None

    def has_call_cycle(self):
        """True when a function defined in the file calls itself, directly or through other local functions."""
        calls = collections.defaultdict(set)
        for called, sites in self.callers.items():
            for site in sites:
                caller = self.calling_function(site)
                if caller is not None:
                    calls[caller].add(called)
        for start in calls:
            seen, pending = set(), list(calls[start])
            while pending:
                function = pending.pop()
                if function is start:
                    return True
                if function not in seen:
                    seen.add(function)
                    pending.extend(calls.get(function, ()))
        return False

    def nodes_by_scope(self):
        found = collections.defaultdict(list)
        for node in self.parents:
            found[self.scope_of(node)].append(node)
        return found

    def live_scopes(self, module):
        """The scopes whose code runs: the module, class bodies defined in running code, and every function a
        running scope calls by its plain name (bound once, by that def) with no arguments when it needs none,
        transitively; a call that would fail for a missing argument never enters the body."""
        nodes = self.nodes_by_scope()
        live = {module}
        pending = [module]
        while pending:
            for node in nodes[pending.pop()]:
                if self.is_dead(node):
                    continue
                called = None
                if isinstance(node, (ast.ClassDef, ast.ListComp, ast.SetComp, ast.DictComp)):
                    called = node
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    called = self.visible_binding(node.func.id, node.func)
                    if isinstance(called, ast.FunctionDef) and (node.args or node.keywords
                                                                 or not accepts_no_arguments(called)):
                        called = None
                if isinstance(called, (ast.FunctionDef, ast.ClassDef, ast.ListComp, ast.SetComp, ast.DictComp)) \
                        and called not in live:
                    live.add(called)
                    pending.append(called)
        return live


class TargetResolver:
    """Resolve the path a candidate's pinned source runs into a normalized repository path, without running it.

    Values are (string, anchored): the string exactly as Python would build it, and whether it is an absolute path
    derived from __file__, which is the candidate's own pinned path under a stand-in repository root. dirname,
    basename and join act on the unnormalized strings with posixpath's own semantics; realpath, abspath and
    normpath normalize, as Python does; only the final target is normalized and compared. realpath is lexical only
    when no symlink tracked at the pin lies on the path it resolves, and the candidate and the final target may walk
    through none. A text literal is never anchored, so it can't name a repository path. A name resolves lexically to
    its one plain assignment. A callee counts only through its binding: os and runpy by import, exec, open, compile
    and print as the unrebound builtins. Only run calls in running code count, never those in a branch a constant
    test never takes.
    Anything else, a cycle, or a path leaving the repository is unresolved (None).
    """

    PATH_KEEPERS = ("os.path.realpath", "os.path.abspath", "os.path.normpath")
    BUILTINS = ("exec", "open", "compile", "print")

    def __init__(self, source, candidate, symlinks=frozenset()):
        self.tree = ast.parse(source)
        self.scopes = Scopes(self.tree)
        self.candidate = candidate
        self.symlinks = symlinks
        self.memo = {}

    def callee(self, call):
        """The dotted name a call calls, resolved through the binding of its leading name, else None."""
        func = call.func
        attributes = []
        while isinstance(func, ast.Attribute):
            attributes.insert(0, func.attr)
            func = func.value
        if not isinstance(func, ast.Name):
            return None
        scope = self.scopes.scope_of(call)
        base = self.scopes.imported(func.id, func)
        if base is None and not attributes and func.id in self.BUILTINS and self.scopes.is_builtin(func.id, scope):
            base = func.id
        return ".".join([base] + attributes) if base else None

    def read_path(self, node):
        """P for open(P, ...).read(), else None."""
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "read" \
                and not node.args and not node.keywords and isinstance(node.func.value, ast.Call) \
                and self.callee(node.func.value) == "open":
            return argument(node.func.value, 0, "file")
        return None

    def executed_path(self, node):
        """The path a run call executes, or None: runpy.run_path(P, ...) or runpy.run_path(path_name=P, ...);
        exec(open(P, ...).read()) or exec(compile(open(P, ...).read(), <filename>, 'exec')), where a filename given
        by plain name is __file__ or a name bound before its use."""
        name = self.callee(node)
        if name == "runpy.run_path":
            return argument(node, 0, "path_name")
        if name != "exec":
            return None
        code = argument(node, 0, "source")
        if isinstance(code, ast.Call) and self.callee(code) == "compile":
            mode = argument(code, 2, "mode")
            if not (isinstance(mode, ast.Constant) and mode.value == "exec") \
                    or not self.is_bound(argument(code, 1, "filename")):
                return None
            code = argument(code, 0, "source")
        return self.read_path(code)

    def is_bound(self, node):
        """False only for a plain name that is neither the unrebound __file__ nor bound before its use."""
        if not isinstance(node, ast.Name):
            return True
        if node.id == "__file__" and self.scopes.is_builtin("__file__", self.scopes.scope_of(node)):
            return True
        return self.scopes.visible_binding(node.id, node) is not None

    def dependencies(self, node):
        """The nodes whose values node's value is built from, or None when node can't be resolved."""
        if isinstance(node, ast.Constant):
            return []
        if isinstance(node, ast.Name):
            if node.id == "__file__" and self.scopes.is_builtin("__file__", self.scopes.scope_of(node)):
                return []
            assigned = self.scopes.assigned_value(node.id, node)
            return None if assigned is None else [assigned]
        if isinstance(node, ast.Call) and not node.keywords \
                and not any(isinstance(item, ast.Starred) for item in node.args) and self.callee(node):
            return list(node.args)
        return None

    def combine(self, node, parts):
        if None in parts:
            return None
        if isinstance(node, ast.Constant):
            return (node.value, False) if isinstance(node.value, str) else None
        if isinstance(node, ast.Name):
            return parts[0] if parts else (REPOSITORY_ROOT + "/" + self.candidate, True)
        return self.call(self.callee(node), parts)

    @staticmethod
    def repository_path(value):
        """The normalized repository-relative path an anchored value names, or None (unanchored or outside)."""
        if not value or not value[1]:
            return None
        normalized = posixpath.normpath(value[0])
        return normalized[len(REPOSITORY_ROOT) + 1:] if normalized.startswith(REPOSITORY_ROOT + "/") else None

    def value(self, root):
        """The value of an expression, evaluated without recursion; a node on its own dependency cycle is None."""
        memo = self.memo
        active = set()
        stack = [root]
        while stack:
            node = stack[-1]
            if node in memo:
                stack.pop()
                continue
            depends = self.dependencies(node)
            if depends is None:
                memo[node] = None
            elif node not in active:
                active.add(node)
                if any(item in active for item in depends if item not in memo):
                    memo[node] = None
                else:
                    stack.extend(item for item in depends if item not in memo)
                    continue
            else:
                memo[node] = self.combine(node, [memo[item] for item in depends])
            active.discard(node)
            stack.pop()
        return memo[root]

    def call(self, name, parts):
        """Apply one os.path function to (string, anchored) values with posixpath's own semantics; realpath is
        lexical only when the path it resolves walks through no symlink tracked at the pin, else unresolved."""
        if name in TargetResolver.PATH_KEEPERS and len(parts) == 1:
            text, anchored = parts[0]
            if name == "os.path.realpath" and anchored and self.walks_symlink(text):
                return None
            return (posixpath.normpath(text), anchored) if anchored or name == "os.path.normpath" else None
        if name == "os.path.dirname" and len(parts) == 1:
            return (posixpath.dirname(parts[0][0]), parts[0][1])
        if name == "os.path.basename" and len(parts) == 1:
            return (posixpath.basename(parts[0][0]), False)
        if name == "os.path.join" and parts:
            anchored = parts[0][1]
            for text, part_anchored in parts[1:]:
                if text.startswith("/"):
                    anchored = part_anchored
            return (posixpath.join(*[text for text, _ in parts]), anchored)
        return None

    def walks_symlink(self, text):
        """True when resolving the absolute text, component by component as the system does, reaches a path that is
        a symlink tracked at the pin: the path itself, any ancestor directory, or any directory a '..' backs out of."""
        walked = []
        for component in text.split("/"):
            if component in ("", "."):
                continue
            if component == "..":
                walked = walked[:-1]
                continue
            walked.append(component)
            path = "/" + "/".join(walked)
            if path.startswith(REPOSITORY_ROOT + "/") and path[len(REPOSITORY_ROOT) + 1:] in self.symlinks:
                return True
        return False

    def reachable(self):
        """Every node in running code outside branches a constant test never takes."""
        live = self.scopes.live_scopes(self.tree)
        return [node for node in ast.walk(self.tree) if node in self.scopes.parents
                and self.scopes.scope_of(node) in live and not self.scopes.is_dead(node)]

    def exec_parts(self, node):
        """The calls a supported exec form consumes: its compile(...), open(...).read() and open(...) calls."""
        parts = set()
        code = argument(node, 0, "source")
        if isinstance(code, ast.Call) and self.callee(code) == "compile":
            parts.add(code)
            code = argument(code, 0, "source")
        if isinstance(code, ast.Call) and isinstance(code.func, ast.Attribute):
            parts.update((code, code.func.value))
        return parts

    def is_safe_import(self, node):
        if isinstance(node, ast.Import):
            return all(alias.name in SAFE_MODULES for alias in node.names)
        return not node.level and node.module in SAFE_MODULES

    def is_local_function_call(self, node):
        """True for a call by plain name, with no arguments, of a function defined in the file that needs none."""
        return isinstance(node.func, ast.Name) and not node.args and not node.keywords \
            and accepts_no_arguments(self.scopes.visible_binding(node.func.id, node.func))

    def tampers_with_modules(self):
        """True when the source anywhere binds or deletes __name__ in any form (so a main guard can't be faked),
        rebinds runpy, os or sys other than by import, writes or deletes a callee the proof trusts or an object
        containing one (runpy.run_path, os.path, os.path.join, sys.exit, ...) or anything in sys.modules, or calls
        setattr or delattr on anything reached through them."""
        for node in ast.walk(self.tree):
            name = binding_name(node)
            if name in GUARDED_NAMES or (name in GUARDED_MODULES and not isinstance(node, ast.alias)):
                return True
            if isinstance(node, (ast.Attribute, ast.Subscript)) and not isinstance(node.ctx, ast.Load) \
                    and root_name(node) in GUARDED_MODULES and changes_trusted(written_path(node)):
                return True
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id in ("setattr", "delattr") and node.args and root_name(node.args[0]) in GUARDED_MODULES:
                return True
        return False

    def runs_exactly(self, node, intended):
        """True when a run call has no unpacked arguments and its path, walking through no tracked symlink, resolves
        to exactly intended."""
        if any(isinstance(item, ast.Starred) for item in node.args) or any(item.arg is None for item in node.keywords):
            return False
        path = self.executed_path(node)
        value = None if path is None else self.value(path)
        return value is not None and not self.walks_symlink(value[0]) and self.repository_path(value) == intended

    def forwards_only_to(self, intended):
        """True only with affirmative proof that the source forwards to intended and to nothing else: at least one
        reachable run call, every reachable run call a supported form whose target resolves to exactly intended,
        every other reachable call a known safe function or a function defined in the file, and every reachable
        import a known safe module, runpy, os and sys never rebound or written through, no local function calling
        itself directly or through others, and the candidate walking through no tracked symlink. Anything
        unsupported, unresolved or ambiguous is no proof."""
        if self.tampers_with_modules() or self.scopes.has_call_cycle() \
                or self.walks_symlink(REPOSITORY_ROOT + "/" + self.candidate):
            return False
        reachable = self.reachable()
        calls = [node for node in reachable if isinstance(node, ast.Call)]
        consumed = set()
        for node in calls:
            if self.callee(node) == "exec":
                consumed |= self.exec_parts(node)
        runs = 0
        for node in reachable:
            if isinstance(node, (ast.Import, ast.ImportFrom)) and not self.is_safe_import(node):
                return False
            if not isinstance(node, ast.Call) or node in consumed:
                continue
            name = self.callee(node)
            if name in RUN_CALLS:
                if not self.runs_exactly(node, intended):
                    return False
                runs += 1
            elif name not in SAFE_CALLS and not self.is_local_function_call(node):
                return False
        return runs > 0


def dotted_name(node):
    """'os.path.join' for an attribute chain on a plain name, the name for a plain name, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.insert(0, node.attr)
        node = node.value
    return ".".join([node.id] + parts) if isinstance(node, ast.Name) else None


class DelegateShapes:
    """Deny by default: a candidate's source can be a delegate only when every statement and expression in it is one
    of the exact shapes the supported forwarders use. Anything else (another import or an alias, a wildcard, a
    lambda, comprehension or generator, a decorator, default or annotation, a statement after a return, a loop,
    try or with, a starred or extra argument, an attribute or item write other than sys.dont_write_bytecode) fails.
    """

    IMPORTS = ("os", "os.path", "sys", "runpy")
    READ_MODES = ("r", "rb", "rt")
    PATH_CALLS = ("os.path.realpath", "os.path.abspath", "os.path.normpath", "os.path.dirname", "os.path.basename",
                  "os.path.join")

    def module(self, tree):
        self.defined = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        body = tree.body[1:] if tree.body and self.is_text(getattr(tree.body[0], "value", None)) \
            and isinstance(tree.body[0], ast.Expr) else tree.body
        return self.block(body, False)

    def block(self, statements, in_function, function_body=False):
        """A nonempty statement list of accepted statements; a return (bare or of a name) only as the last
        statement of a function's own body, never inside a nested block."""
        for index, statement in enumerate(statements):
            if isinstance(statement, ast.Return):
                if not function_body or index != len(statements) - 1 \
                        or not (statement.value is None or isinstance(statement.value, ast.Name)):
                    return False
            elif not self.statement(statement, in_function):
                return False
        return bool(statements)

    def statement(self, node, in_function):
        if isinstance(node, ast.Import):
            return len(node.names) == 1 and node.names[0].asname is None and node.names[0].name in self.IMPORTS
        if isinstance(node, ast.ImportFrom):
            return node.module == "runpy" and not node.level and len(node.names) == 1 \
                and node.names[0].name == "run_path" and node.names[0].asname is None
        if isinstance(node, ast.Assign):
            return self.assignment(node)
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            return in_function
        if isinstance(node, ast.FunctionDef):
            return self.function(node)
        if isinstance(node, ast.If):
            return self.conditional(node, in_function)
        if isinstance(node, ast.Expr):
            return self.is_run_call(node.value) or self.is_local_call(node.value)
        return False

    def assignment(self, node):
        """NAME = <path expression>, or the flag write sys.dont_write_bytecode = True."""
        if len(node.targets) != 1:
            return False
        target = node.targets[0]
        if isinstance(target, ast.Name):
            return self.is_path(node.value)
        return dotted_name(target) == "sys.dont_write_bytecode" and isinstance(node.value, ast.Constant) \
            and node.value.value is True

    def function(self, node):
        """def name(<plain parameters>): with no decorator, type parameter, default, annotation or unpacking."""
        arguments = node.args
        return not node.decorator_list and node.returns is None and not getattr(arguments, "posonlyargs", []) \
            and not arguments.vararg and not arguments.kwarg and not arguments.kwonlyargs \
            and not arguments.defaults and not arguments.kw_defaults \
            and not getattr(node, "type_params", ()) \
            and all(item.annotation is None for item in arguments.args) and self.block(node.body, True, True)

    def conditional(self, node, in_function):
        """if __name__ == '__main__': / if <constant>: around accepted statements, or a missing-runner guard."""
        test = node.test
        if isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__" \
                and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq) \
                and len(test.comparators) == 1 and self.is_text(test.comparators[0], "__main__"):
            return not node.orelse and self.block(node.body, in_function)
        if isinstance(test, ast.Constant):
            return self.block(node.body, in_function) and (not node.orelse or self.block(node.orelse, in_function))
        return self.is_guard_test(test) and not node.orelse and bool(node.body) \
            and all(self.is_guard_statement(item) for item in node.body)

    def is_guard_test(self, test):
        """not os.path.isfile(<path>) or not os.access(<path>, os.R_OK)."""
        if not (isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not) and self.is_plain_call(test.operand)):
            return False
        call = test.operand
        name = dotted_name(call.func)
        if name == "os.path.isfile":
            return len(call.args) == 1 and self.is_path(call.args[0])
        return name == "os.access" and len(call.args) == 2 and self.is_path(call.args[0]) \
            and dotted_name(call.args[1]) == "os.R_OK"

    def is_guard_statement(self, node):
        """print(<text> % <path or tuple of paths>, file=sys.stderr) or sys.exit(<int>)."""
        if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
            return False
        call = node.value
        if dotted_name(call.func) == "sys.exit" and self.is_plain_call(call):
            return len(call.args) == 1 and isinstance(call.args[0], ast.Constant) \
                and type(call.args[0].value) is int
        if dotted_name(call.func) != "print" or len(call.args) != 1 or len(call.keywords) != 1 \
                or call.keywords[0].arg != "file" or dotted_name(call.keywords[0].value) != "sys.stderr":
            return False
        message = call.args[0]
        if not (isinstance(message, ast.BinOp) and isinstance(message.op, ast.Mod) and self.is_text(message.left)):
            return False
        values = message.right.elts if isinstance(message.right, ast.Tuple) else [message.right]
        return all(self.is_path(value) for value in values)

    def is_run_call(self, node):
        """runpy.run_path or run_path with P positionally or as path_name= and an optional run_name=<text>;
        exec(open(P[, <read mode>]).read()); exec(compile(open(P[, <read mode>]).read(), <text or name>, 'exec'))
        (see is_read for the read modes)."""
        if not isinstance(node, ast.Call) or any(isinstance(item, ast.Starred) for item in node.args):
            return False
        name = dotted_name(node.func)
        if name in ("runpy.run_path", "run_path"):
            keywords = {item.arg: item.value for item in node.keywords}
            if None in keywords or len(keywords) != len(node.keywords) or set(keywords) - {"path_name", "run_name"}:
                return False
            if "run_name" in keywords and not self.is_text(keywords["run_name"]):
                return False
            paths = list(node.args) + ([keywords["path_name"]] if "path_name" in keywords else [])
            return len(paths) == 1 and self.is_path(paths[0])
        if name != "exec" or node.keywords or len(node.args) != 1:
            return False
        code = node.args[0]
        if self.is_plain_call(code) and dotted_name(code.func) == "compile":
            return len(code.args) == 3 and self.is_read(code.args[0]) \
                and (self.is_text(code.args[1]) or isinstance(code.args[1], ast.Name)) \
                and self.is_text(code.args[2], "exec")
        return self.is_read(code)

    def is_read(self, node):
        """open(<path>[, 'r' | 'rb' | 'rt']).read(): only a read-only mode, so the runner is read, never changed."""
        if not (self.is_plain_call(node) and not node.args and isinstance(node.func, ast.Attribute)
                and node.func.attr == "read"):
            return False
        opened = node.func.value
        return self.is_plain_call(opened) and dotted_name(opened.func) == "open" and 1 <= len(opened.args) <= 2 \
            and self.is_path(opened.args[0]) \
            and all(self.is_text(item) and item.value in self.READ_MODES for item in opened.args[1:])

    def is_local_call(self, node):
        """name() with no arguments, where name is a function defined in the file (never a builtin such as print
        or open; the guard's print is accepted only by is_guard_statement)."""
        return self.is_plain_call(node) and isinstance(node.func, ast.Name) and not node.args \
            and node.func.id in self.defined

    def is_path(self, node):
        """A text literal, a name, or a path call of path expressions with the arity Python accepts: one positional
        argument to os.path.realpath/abspath/normpath/dirname/basename, one or more to os.path.join."""
        if self.is_text(node) or isinstance(node, ast.Name):
            return True
        if not (self.is_plain_call(node) and dotted_name(node.func) in self.PATH_CALLS):
            return False
        arity = len(node.args) >= 1 if dotted_name(node.func) == "os.path.join" else len(node.args) == 1
        return arity and all(self.is_path(item) for item in node.args)

    @staticmethod
    def is_plain_call(node):
        return isinstance(node, ast.Call) and not node.keywords \
            and not any(isinstance(item, ast.Starred) for item in node.args)

    @staticmethod
    def is_text(node, value=None):
        return isinstance(node, ast.Constant) and isinstance(node.value, str) and (value is None or node.value == value)


def runs_target(source, candidate, intended, symlinks=frozenset()):
    """True only when every statement of the candidate's pinned source is an accepted delegate shape and there is
    affirmative proof that it forwards to exactly the intended repository path and to nothing else, through none of
    the symlinks tracked at the pin; a source that doesn't parse runs nothing."""
    try:
        resolver = TargetResolver(source, candidate, symlinks)
    except (SyntaxError, ValueError):
        return False
    return DelegateShapes().module(resolver.tree) and resolver.forwards_only_to(intended)


def intended_runner(rule, path):
    """The rule's runner for a candidate: its runs pattern with the candidate's basename."""
    if not rule["runs"].endswith("/" + BASENAME):
        raise MapError(["delegate-rule: field runs %s must end with /%s" % (rule["runs"], BASENAME)])
    return rule["runs"][:-len(BASENAME)] + posixpath.basename(path)


def discover_delegates(rule, tree, problems):
    """Return {path: runner} for each candidate whose pinned source runs exactly its rule-derived runner; name a
    candidate whose proven intended runner is absent at the pin as a dangling target.

    Only eligible blobs are read: a candidate whose basename is a file in the pinned runner directory, or a
    Python (.py) candidate, for dangling targets. Archives, records and other blobs are never read."""
    runner_folder = rule["runs"][:-len(BASENAME)]
    runner_names = {path[len(runner_folder):] for path in tree.paths
                    if path.startswith(runner_folder) and "/" not in path[len(runner_folder):]}
    candidates = [path for path in tree.paths
                  if path.startswith(rule["scope"]) and not path.startswith(rule["exclude"])
                  and any(fnmatch.fnmatchcase(posixpath.basename(path), pattern) for pattern in rule["files"])
                  and (posixpath.basename(path) in runner_names or path.endswith(".py"))]
    delegates = {}
    for path in candidates:
        runner = intended_runner(rule, path)
        if not runs_target(tree.source(path), path, runner, tree.symlinks):
            continue
        if runner in tree.path_set:
            delegates[path] = runner
        else:
            problems.append("dangling delegate: %s runs %s, absent at the pin" % (path, runner))
    return delegates


# Exceptions, entries and extractions

def exception_problem(item, tree, delegates, rules):
    """Name what is wrong with one exception, or return None."""
    path = item.get("path")
    rule = rules.get(path)
    if path not in tree.path_set:
        return "stale: exception %s names a path absent at the pin" % path
    if path in delegates:
        return "duplicate: %s is both an exception and a discovered delegate" % path
    if item.get("class") not in CLASSES:
        return "exception %s: class %r is not one of %s" % (path, item.get("class"), ", ".join(CLASSES))
    if "disposition" in item:
        return "exception %s gives a disposition; only a discovered delegate has one" % path
    if item.get("new") is None:
        return "exception %s has new: null; only a discovered delegate has no destination" % path
    if item["class"] in STAYING_CLASSES and item["new"] != path:
        return "exception %s: a %s path must keep its path" % (path, item["class"])
    if not str(item.get("reason", "")).strip():
        return "exception %s has no reason" % path
    if rule and (rule["class"], rule_destination(rule, path)) == (item["class"], item["new"]):
        return "stale: exception %s repeats what rule %s gives" % (path, rule["id"])
    return None


def exception_entries(exceptions, tree, delegates, rules, problems):
    entries = {}
    for item in exceptions:
        path = item.get("path")
        problem = exception_problem(item, tree, delegates, rules)
        if path in entries:
            problem = "duplicate: exception %s is listed twice" % path
        if problem:
            problems.append(problem)
            continue
        entries[path] = {"old": path, "class": item["class"], "new": item["new"], "origin": "exception",
                         "reason": item["reason"]}
    return entries


def delegate_entry(path, runner, disposition, entries):
    return {"old": path, "class": "project-specific", "new": None, "origin": "delegate",
            "disposition": disposition, "runner": runner, "runnerNew": entries.get(runner, {}).get("new")}


def check_destinations(entries, problems):
    """Name each non-null destination given to two entries."""
    olds = collections.defaultdict(list)
    for entry in entries.values():
        if entry["new"] is not None:
            olds[entry["new"]].append(entry["old"])
    for new, paths in sorted(olds.items()):
        if len(paths) > 1:
            problems.append("duplicate: destination %s is given to %s" % (new, ", ".join(sorted(paths))))


def extraction_problem(item, entries):
    """Name what is wrong with one extraction, or return None."""
    name = item.get("id")
    kit_rule = item.get("kitRule") if isinstance(item.get("kitRule"), dict) else {}
    entry = entries.get(item.get("path"))
    kit_entry = entries.get(kit_rule.get("file"))
    if entry is None:
        return "stale: extraction %s names %s, absent from the inventory" % (name, item.get("path"))
    if entry["class"] != "project-specific":
        return "extraction %s: path %s is %s, not project-specific" % (name, item["path"], entry["class"])
    if kit_entry is None or kit_entry["class"] != "kit":
        return "extraction %s: kit file %s is not a kit path at the pin" % (name, kit_rule.get("file"))
    if not isinstance(kit_rule.get("section"), str) or not kit_rule["section"].strip():
        return "extraction %s has no kitRule.section heading" % name
    if not isinstance(item.get("key"), str) or not KEY.fullmatch(item["key"]):
        return "extraction %s: key %r is not a non-empty dotted name" % (name, item.get("key"))
    return None


def attach_extractions(extractions, entries, problems):
    seen = set()
    for item in extractions:
        name = item.get("id")
        problem = extraction_problem(item, entries)
        if not name or name in seen:
            problem = "duplicate: extraction id %s is blank or repeated" % name
        seen.add(name)
        if problem:
            problems.append(problem)
            continue
        entries[item["path"]].setdefault("extractions", []).append(
            {"id": name, "kitRule": {"file": item["kitRule"]["file"], "section": item["kitRule"]["section"]},
             "key": item["key"]})


def build(data, tree):
    """Return {old: entry} for every pinned path, or raise MapError naming each problem."""
    problems = []
    rules = match_rules(validate_rules(data["rules"], problems), tree.paths, problems)
    delegates = discover_delegates(data["delegateRule"], tree, problems)
    entries = exception_entries(data["exceptions"], tree, delegates, rules, problems)
    for path in tree.paths:
        if path in delegates or path in entries:
            continue
        if path in rules:
            rule = rules[path]
            entries[path] = {"old": path, "class": rule["class"], "new": rule_destination(rule, path),
                             "origin": "rule:" + rule["id"]}
        else:
            problems.append("missing: %s has no rule, exception or delegate" % path)
    for path, runner in delegates.items():
        entries[path] = delegate_entry(path, runner, data["delegateRule"]["disposition"], entries)
    check_destinations(entries, problems)
    attach_extractions(data["extractions"], entries, problems)
    if set(entries) != tree.path_set and not problems:
        problems.append("coverage: entries differ from the pinned paths")
    if problems:
        raise MapError(problems)
    return entries


def inventory(data, tree):
    entries = build(data, tree)
    ordered = [entries[path] for path in sorted(entries)]
    return {
        "pin": tree.sha,
        "data": {section: data[section] for section in DATA_SECTIONS},
        "counts": {
            "class": {name: sum(entry["class"] == name for entry in ordered) for name in CLASSES},
            "origin": dict(sorted(collections.Counter(entry["origin"] for entry in ordered).items())),
        },
        "entries": ordered,
    }


# Render

def cell(value, code=False):
    """Any text as one table cell: backslash, pipe, backtick, CR and LF escaped so parse_row reverses it exactly."""
    text = "".join(CELL_ESCAPES.get(character, character) for character in str(value))
    return "`%s`" % text if code else text


def table(name, rows):
    header = TABLES[name]
    lines = ["#### " + name, "", "| %s |" % " | ".join(header), "|" + "---|" * len(header)]
    lines.extend("| %s |" % " | ".join(row) for row in rows)
    return lines + [""]


def commands(pr, pin):
    """The regeneration and comparison commands, with the PR number and the inventory's emitted pin literal."""
    return [
        "mkdir -p .plans",
        "python3 -I -B move_map.py json --sha %s > .plans/move-map.json" % pin,
        "python3 -I -B move_map.py render .plans/move-map.json --pr %d > .plans/move-map-section.md" % pr,
        "gh pr view %d --json body --jq .body > .plans/pr-body.md" % pr,
        "python3 -I -B move_map.py check .plans/pr-body.md .plans/move-map.json",
    ]


def render(saved, pr):
    data = saved["data"]
    rule = data["delegateRule"]
    delegates = [entry for entry in saved["entries"] if entry["origin"] == "delegate"]
    lines = [BEGIN, "### Shared-kit move map", "", "pin: %s" % cell(saved["pin"], True), ""]
    lines += table("Rules", [[cell(item["id"]), cell(item["glob"], True), cell(item["class"]),
                              cell(item["dest"], True)] for item in data["rules"]])
    lines += table("Exceptions", [[cell(item["path"], True), cell(item["class"]), cell(item["new"], True),
                                   cell(item["reason"])] for item in data["exceptions"]])
    lines += ["`delegate-rule: scope=%s minus %s, files=%s, runs=%s, disposition=%s, count=%d`"
              % (rule["scope"], rule["exclude"], "|".join(rule["files"]), rule["runs"], rule["disposition"],
                 len(delegates)), ""]
    lines += table("Delegates", [[cell(entry["old"], True), cell(entry["runner"], True),
                                  cell(entry["runnerNew"], True), cell(entry["disposition"])]
                                 for entry in delegates])
    lines += table("Extractions", [[cell(item["id"]), cell(item["path"], True), cell(item["kitRule"]["file"], True),
                                    cell(item["kitRule"]["section"]), cell(item["key"])]
                                   for item in data["extractions"]])
    lines += ["#### Regenerate and compare", "", "Run from the repository root:", "", "```bash"]
    lines += commands(pr, saved["pin"]) + ["```", END]
    return "\n".join(lines) + "\n"


# Check

def section_lines(body):
    """The lines between the body's one begin marker and its one end marker; a body without exactly one of each, in
    that order, fails, naming the problem (so an appended regeneration can't hide behind the first section)."""
    begins, ends = body.count(BEGIN), body.count(END)
    problems = []
    if not begins or not ends:
        problems.append("section: the body has no %s ... %s move-map section" % (BEGIN, END))
    if begins > 1:
        problems.append("section: the body has more than one begin marker %s (%d)" % (BEGIN, begins))
    if ends > 1:
        problems.append("section: the body has more than one end marker %s (%d)" % (END, ends))
    if problems:
        raise MapError(problems)
    start, end = body.find(BEGIN), body.find(END)
    if end < start:
        raise MapError(["section: the markers are out of order: %s comes before %s" % (END, BEGIN)])
    return body[start + len(BEGIN):end].splitlines()


def trim_padding(text):
    """Remove the one space table() puts on each side of a cell, keeping any other whitespace."""
    text = text[1:] if text.startswith(" ") else text
    return text[:-1] if text.endswith(" ") else text


def parse_row(line):
    """Return a table line's cells with escapes reversed and code backticks removed, or None if it isn't a row."""
    cells = [""]
    characters = iter(line.rstrip())
    for character in characters:
        if character == "\\":
            escaped = next(characters, "")
            cells[-1] += CELL_UNESCAPES.get(escaped, "\\" + escaped)
        elif character == "|":
            cells.append("")
        elif character != "`":
            cells[-1] += character
    if len(cells) < 3 or cells[0] or cells[-1]:
        return None
    return [trim_padding(text) for text in cells[1:-1]]


def parse_tables(lines, problems):
    """Return {table name: [row cells]}: each table's rows after its header and separator rows."""
    raw = {name: [] for name in TABLES}
    current = None
    for line in lines:
        if line.startswith("#### "):
            current = line[len("#### "):].strip()
        elif current in raw and line.startswith("|"):
            raw[current].append(line)
    tables = {}
    for name, rows in raw.items():
        if rows and (len(rows) < 2 or parse_row(rows[0]) != list(TABLES[name]) or not SEPARATOR_ROW.match(rows[1])):
            problems.append("section: the %s table lacks its header and separator rows" % name)
        tables[name] = [parse_row(row) for row in rows[2:]]
    return tables


def rows_of(tables, name, problems):
    """The well-formed rows of one table; name each malformed row and each key (first cell) given twice."""
    width = len(TABLES[name])
    rows = []
    for cells in tables[name]:
        if cells is None or len(cells) != width:
            problems.append("section: a %s row is not %d cells: %s" % (name, width, cells))
        elif any(cells[0] == row[0] for row in rows):
            problems.append("duplicate: the %s table lists %s twice" % (name, cells[0]))
        else:
            rows.append(cells)
    return rows


def parse_section(body):
    """Return the body's data (pin, rules, exceptions, delegate rule, extractions), its count and delegate rows."""
    lines = section_lines(body)
    pins = [PIN_LINE.match(line).group(1) for line in lines if PIN_LINE.match(line)]
    rules = [DELEGATE_LINE.match(line) for line in lines if DELEGATE_LINE.match(line)]
    if len(pins) != 1 or len(rules) != 1:
        raise MapError(["section: the body needs one pin line and one delegate-rule line"])
    problems = []
    tables = parse_tables(lines, problems)
    scope, exclude, files, runs, disposition, count = rules[0].groups()
    if not COUNT.fullmatch(count):
        raise MapError(["delegate-rule: field count %r is not a whole number" % count])
    data = {
        "pin": pins[0],
        "rules": [{"id": row[0], "glob": row[1], "class": row[2], "dest": row[3]}
                  for row in rows_of(tables, "Rules", problems)],
        "exceptions": [{"path": row[0], "class": row[1], "new": row[2], "reason": row[3]}
                       for row in rows_of(tables, "Exceptions", problems)],
        "delegateRule": {"scope": scope, "exclude": exclude, "files": files.split("|"), "runs": runs,
                         "disposition": disposition},
        "extractions": [{"id": row[0], "path": row[1], "kitRule": {"file": row[2], "section": row[3]},
                         "key": row[4]} for row in rows_of(tables, "Extractions", problems)],
    }
    delegates = {row[0]: {"runner": row[1], "runnerNew": row[2], "disposition": row[3]}
                 for row in rows_of(tables, "Delegates", problems)}
    if problems:
        raise MapError(problems)
    return data, int(count), delegates


def compare_records(label, body, saved, problems):
    """Name each key present on one side only and each field that differs, as '<label> <key>: field <f>'."""
    for key in sorted(set(body) | set(saved)):
        if key not in saved:
            problems.append("%s %s: in the body but not in the inventory" % (label, key))
        elif key not in body:
            problems.append("%s %s: in the inventory but not in the body" % (label, key))
        else:
            for field in sorted(set(body[key]) | set(saved[key])):
                if field not in saved[key]:
                    problems.append("%s %s: field %s is absent from the inventory" % (label, key, field))
                elif field not in body[key]:
                    problems.append("%s %s: field %s is absent from the body" % (label, key, field))
                elif body[key][field] != saved[key][field]:
                    problems.append("%s %s: field %s is %r in the body but %r in the inventory"
                                    % (label, key, field, body[key][field], saved[key][field]))


def flat_extraction(item):
    return {"path": item["path"], "kitRule.file": item["kitRule"]["file"],
            "kitRule.section": item["kitRule"]["section"], "key": item["key"]}


def check(body, saved, repo):
    """Expand the body's section over its pin and compare it with the saved inventory; raise MapError on any gap."""
    data, count, rows = parse_section(body)
    problems = []
    if data["pin"] != saved["pin"]:
        problems.append("pin: the body's pin %s differs from the inventory's %s" % (data["pin"], saved["pin"]))
    compare_records("delegate-rule", {"rule": data["delegateRule"]},
                    {"rule": {field: saved["data"]["delegateRule"][field] for field in DELEGATE_FIELDS}}, problems)
    compare_records("extraction", {item["id"]: flat_extraction(item) for item in data["extractions"]},
                    {item["id"]: flat_extraction(item) for item in saved["data"]["extractions"]}, problems)
    try:
        expanded = build(data, PinnedTree(repo, data["pin"]))
    except MapError as error:
        raise MapError(problems + error.problems)
    discovered = {old: {field: entry[field] for field in ("runner", "runnerNew", "disposition")}
                  for old, entry in expanded.items() if entry["origin"] == "delegate"}
    if count != len(discovered):
        problems.append("delegate-rule: field count is %d in the body but %d delegates are discovered at %s"
                        % (count, len(discovered), data["pin"]))
    compare_records("delegate", rows, discovered, problems)
    olds = collections.Counter(entry["old"] for entry in saved["entries"])
    problems.extend("duplicate: the inventory lists %s %d times" % (old, times)
                    for old, times in sorted(olds.items()) if times > 1)
    compare_records("path", expanded, {entry["old"]: entry for entry in saved["entries"]}, problems)
    if problems:
        raise MapError(problems)


# Command line

def read_json(path):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError) as error:
        raise MapError(["%s can't be read as JSON: %s" % (path, error)])


def load_data(path):
    data = read_json(path)
    absent = [section for section in ("pin",) + DATA_SECTIONS if section not in data]
    if absent:
        raise MapError(["data %s lacks %s" % (path, ", ".join(absent))])
    return data


def parse_arguments(argv):
    parser = argparse.ArgumentParser(prog="move_map.py", description=__doc__.splitlines()[0])
    commands_parser = parser.add_subparsers(dest="command", required=True)
    json_parser = commands_parser.add_parser("json", help="print the inventory JSON")
    json_parser.add_argument("--sha")
    json_parser.add_argument("--data", default="move_map_data.json")
    json_parser.add_argument("--repo", default=ROOT)
    render_parser = commands_parser.add_parser("render", help="print the PR-body section")
    render_parser.add_argument("inventory")
    render_parser.add_argument("--pr", type=int, required=True)
    check_parser = commands_parser.add_parser("check", help="compare a PR body with an inventory")
    check_parser.add_argument("body")
    check_parser.add_argument("inventory")
    check_parser.add_argument("--repo", default=ROOT)
    return parser.parse_args(argv)


def run(arguments):
    if arguments.command == "json":
        data = load_data(arguments.data)
        print(json.dumps(inventory(data, PinnedTree(arguments.repo, arguments.sha or data["pin"])), indent=2))
    elif arguments.command == "render":
        sys.stdout.write(render(read_json(arguments.inventory), arguments.pr))
    else:
        try:
            with open(arguments.body) as handle:
                body = handle.read()
        except OSError as error:
            raise MapError(["%s can't be read: %s" % (arguments.body, error)])
        check(body, read_json(arguments.inventory), arguments.repo)
        print("move-map: the body's section expands to the inventory at %s" % read_json(arguments.inventory)["pin"])


def main(argv):
    arguments = parse_arguments(argv)
    try:
        run(arguments)
    except MapError as error:
        for problem in error.problems:
            print("move_map: %s" % problem, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
