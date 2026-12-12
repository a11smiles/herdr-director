"""Tests for ../check_test_switches.py and its wrapper ../check-test-switches.sh. Each test copies both into
.process/scripts/ of a fresh temporary folder beside a synthetic .process/project.json and synthetic test projects, and runs
the script there, so no test reads the real checkout's files, except the one that reads the real script, its wrapper and the
kit's project.json (portability.terms) to check that the script names nothing of one project. The script is run with this
interpreter, -I -B, except in the wrapper test, which runs the wrapper itself.

Usage: python3 -I -B run_check_test_switches.py
"""
import glob
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
SCRIPT = os.path.join(here, "..", "check_test_switches.py")
WRAPPER = os.path.join(here, "..", "check-test-switches.sh")
MINIMAL = {"name": "synthetic", "owners": {}, "labels": {}, "matrix": []}
SWITCHES = {"projects": ["tests/*/*.csproj"], "pattern": "Enable*Tests", "argument": "-p:{name}=true"}
FOO = "tests/Foo/Foo.csproj"
BAR = "tests/Bar/Bar.csproj"
LIMIT = 20  # seconds a run may take


def csproj(body, namespace=""):
    return '<Project Sdk="Microsoft.NET.Sdk"%s>\n%s\n</Project>\n' % (namespace, body)


def group(*names):
    return "<PropertyGroup>" + "".join("<%s>true</%s>" % (name, name) for name in names) + "</PropertyGroup>"


def project(table=None, switches=SWITCHES, **extra):
    found = dict(MINIMAL, **extra)
    if switches is not None:
        found["testSwitches"] = switches
    if table is not None:
        found["heavyRuns"] = {"optInProperties": table}
    return found


def digest(folder):
    """One hash of every path, mode, mtime and byte under `folder`."""
    found = hashlib.sha256()
    for top, dirs, files in sorted(os.walk(folder)):
        dirs.sort()
        for name in sorted(files + dirs):
            path = os.path.join(top, name)
            info = os.lstat(path)
            found.update(("%s %o %d\n" % (os.path.relpath(path, folder), info.st_mode, info.st_mtime_ns)).encode())
            if stat.S_ISREG(info.st_mode):
                with open(path, "rb") as f:
                    found.update(f.read())
    return found.hexdigest()


class TreeCase(unittest.TestCase):
    """A temporary checkout holding .process/scripts/check_test_switches.py and its wrapper, and a project.json."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.scripts = os.path.join(self.tmp, ".process", "scripts")
        os.makedirs(self.scripts)
        self.script = os.path.join(self.scripts, "check_test_switches.py")
        shutil.copy(SCRIPT, self.script)
        self.wrapper = os.path.join(self.scripts, "check-test-switches.sh")
        shutil.copy2(WRAPPER, self.wrapper)

    def write(self, relative, content, mode="w"):
        path = os.path.join(self.tmp, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode) as f:
            f.write(content)
        return path

    def project(self, found):
        self.write(os.path.join(".process", "project.json"), found if isinstance(found, str) else json.dumps(found))

    def run_check(self, *args, wrapper=False, env=None):
        command = ["bash", self.wrapper] if wrapper else [sys.executable, "-I", "-B", self.script]
        done = subprocess.run(command + list(args), cwd=self.tmp, capture_output=True, timeout=LIMIT, env=env)
        return done.returncode, done.stdout.decode(), done.stderr.decode()

    def refused(self, project_path, name, entry=None):
        return ("check-test-switches: %s: %s isn't accepted by heavyRuns.optInProperties (needs \"-p:%s=true\")\n"
                % (project_path, name, name))

    def check(self, body, table, switches=SWITCHES, path=FOO):
        self.project(project(table, switches))
        self.write(path, csproj(body))
        return self.run_check()


class RefusesAnUnlistedSwitch(TreeCase):
    def test_a_switch_the_table_lacks_fails_naming_the_project_and_the_switch(self):
        code, out, err = self.check(group("EnableFooTests"), {BAR: ["-p:EnableBarTests=true"]})
        self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")), (code, out, err))

    def test_a_switch_the_table_lists_for_the_project_passes_as_a_string_or_a_list(self):
        for entry in ("-p:EnableFooTests=true", ["-p:EnableFooTests=true"],
                      ["-m:1", "-p:EnableFooTests=true", "--disable-build-servers"]):
            with self.subTest(entry=entry):
                self.assertEqual((0, "", ""), self.check(group("EnableFooTests"), {FOO: entry}))

    def test_a_switch_the_table_lists_for_another_project_fails(self):
        self.project(project({BAR: ["-p:EnableFooTests=true"]}))
        self.write(FOO, csproj(group("EnableFooTests")))
        self.write(BAR, csproj(group("EnableBarTests")))
        code, out, err = self.run_check()
        self.assertEqual((1, "", self.refused(BAR, "EnableBarTests") + self.refused(FOO, "EnableFooTests")),
                         (code, out, err))

    def test_each_refused_switch_of_each_project_is_named_in_order_and_once(self):
        self.project(project({}, dict(SWITCHES, projects=["tests/*/*.csproj", "tests/Foo/*.csproj"])))
        self.write(FOO, csproj(group("EnableZTests", "EnableATests") + '<Target Name="t" Condition="\'$(EnableATests)\'==\'\'"/>'))
        self.write(BAR, csproj(group("EnableBarTests")))
        code, out, err = self.run_check()
        self.assertEqual((1, "", self.refused(BAR, "EnableBarTests") + self.refused(FOO, "EnableATests")
                          + self.refused(FOO, "EnableZTests")), (code, out, err))

    def test_a_switch_that_is_only_listed_with_another_value_or_name_fails(self):
        for entry in ("-p:EnableFooTests=false", "-p:EnableFooTests", "-p:EnableFooTestsX=true", "EnableFooTests=true",
                      "-p:EnableFooTests=TRUE", " -p:EnableFooTests=true"):
            with self.subTest(entry=entry):
                self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")),
                                 self.check(group("EnableFooTests"), {FOO: [entry]}))


class ReadsEveryPropertyForm(TreeCase):
    def refuse(self, body, name="EnableFooTests", **kwargs):
        return self.check(body, {}, **kwargs) == (1, "", self.refused(FOO, name))

    def test_a_property_referenced_only_in_a_condition_counts(self):
        self.assertTrue(self.refuse('<ItemGroup Condition="\'$(EnableFooTests)\' != \'true\'"><Compile Remove="x.cs"/></ItemGroup>'))

    def test_a_property_defined_and_never_referenced_counts(self):
        self.assertTrue(self.refuse(group("EnableFooTests")))

    def test_a_property_in_a_conditional_or_nested_group_counts(self):
        for body in ('<PropertyGroup Condition="\'$(Configuration)\'==\'Debug\'"><EnableFooTests>true</EnableFooTests></PropertyGroup>',
                     '<Choose><When Condition="true"><PropertyGroup><EnableFooTests>1</EnableFooTests></PropertyGroup>'
                     '</When></Choose>',
                     '<Target Name="t"><PropertyGroup><EnableFooTests>1</EnableFooTests></PropertyGroup></Target>',
                     '<PropertyGroup><X>$(EnableFooTests)</X></PropertyGroup>'):
            with self.subTest(body=body):
                self.assertTrue(self.refuse(body))

    def test_what_is_not_a_property_of_the_pattern_is_ignored(self):
        body = ('<!-- $(EnableCommentTests) <EnableCommentTests/> -->'
                '<ItemGroup><EnableItemTests Include="x"/></ItemGroup>'
                + group("DisableFooTests", "EnableFooTestsX", "XEnableFooTests", "Enable", "Tests")
                + '<PropertyGroup><Outer><EnableNestedTests>1</EnableNestedTests></Outer></PropertyGroup>'
                + '<PropertyGroup Condition="\'$(Enable Spaced Tests)\'==\'\'"/>')
        self.assertEqual((0, "", ""), self.check(body, {}))

    def test_a_name_differing_only_in_case_matches_the_pattern_and_the_table(self):
        self.assertTrue(self.refuse(group("ENABLEFOOTESTS"), name="ENABLEFOOTESTS"))
        self.assertEqual((0, "", ""), self.check(group("enablefootests"), {FOO: ["-p:EnableFooTests=true"]}))
        self.assertEqual((0, "", ""), self.check(group("EnableFooTests"), {FOO: ["-p:ENABLEFOOTESTS=true"]}))

    def test_a_namespaced_project_file_is_read(self):
        self.project(project({}))
        self.write(FOO, csproj(group("EnableFooTests"), ' xmlns="http://schemas.microsoft.com/developer/msbuild/2003"'))
        self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")), self.run_check())

    def test_the_encoding_of_the_file_does_not_hide_a_switch(self):
        text = '<?xml version="1.0" encoding="%s"?>' + csproj(group("EnableFooTests") + "<!-- é -->")
        for label, data in (("utf-8-bom", b"\xef\xbb\xbf" + (text % "utf-8").encode("utf-8")),
                            ("utf-8", (text % "utf-8").encode("utf-8")),
                            ("utf-16", (text % "utf-16").encode("utf-16")),
                            ("latin-1", (text % "iso-8859-1").encode("latin-1")),
                            ("crlf", (text % "utf-8").replace("\n", "\r\n").encode("utf-8"))):
            with self.subTest(encoding=label):
                self.project(project({}))
                self.write(FOO, data, "wb")
                self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")), self.run_check())

    def test_each_star_of_a_pattern_stands_for_any_characters_and_no_part_overlaps_another(self):
        names = ("EnableTests", "EnableXTests", "EnableTestsTests", "Enable", "Tests", "XEnableTests", "EnableTestsX",
                 "EnableaaaTests", "EnableaaaaTests")
        rows = (("Enable*Tests", ("EnableTests", "EnableXTests", "EnableTestsTests", "EnableaaaTests",
                                  "EnableaaaaTests")),
                ("Enable*aa*aa*Tests", ("EnableaaaaTests",)),
                ("EnableTests", ("EnableTests",)),
                ("*", names),
                ("Enable*Enable", ()),
                ("Enable*e*Tests", ("EnableTestsTests",)),
                ("Enable*Tests*Tests", ("EnableTestsTests",)),
                ("*Tests*", ("EnableTests", "EnableXTests", "EnableTestsTests", "Tests", "XEnableTests", "EnableTestsX",
                             "EnableaaaTests", "EnableaaaaTests")),
                ("**Tests", ("EnableTests", "EnableXTests", "EnableTestsTests", "Tests", "XEnableTests",
                             "EnableaaaTests", "EnableaaaaTests")))
        for pattern, matching in rows:
            with self.subTest(pattern=pattern):
                self.project(project({}, dict(SWITCHES, pattern=pattern)))
                self.write(FOO, csproj(group(*names)))
                code, out, err = self.run_check()
                found = [line.split(": ")[2].split(" ")[0] for line in err.splitlines()]
                self.assertEqual(sorted(matching), sorted(found))

    def test_a_property_function_or_member_on_a_switch_is_a_reference_to_it(self):
        # MSBuild: $(Prop.Method()) and $(Prop.Length) read the property Prop, whose name has no dot.
        rows = ("<A>$(EnableFooTests.ToLower())</A>", "<A>$(EnableFooTests.Length)</A>",
                "<A>$(EnableFooTests.Trim().ToLower())</A>",
                '<ItemGroup Condition="\'$(EnableFooTests.ToLower())\' == \'true\'"><Compile Remove="x.cs"/></ItemGroup>',
                '<ItemGroup><Compile Include="$(EnableFooTests.Length).cs"/></ItemGroup>',
                "<A>$(EnableFooTests.Replace('a', 'b').Length)</A>")
        for body in rows:
            with self.subTest(body=body):
                self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")), self.check(body, {}))

    def test_a_member_reference_is_found_in_any_name_and_any_position_of_its_value(self):
        rows = (("<A>$(Enable-Foo-Tests.Length)</A>", ("Enable-Foo-Tests",)),
                ("<A>$(Enable9Foo9Tests.Length)</A>", ("Enable9Foo9Tests",)),
                ("<A>$(Enable_Foo_Tests.Trim().ToLower())</A>", ("Enable_Foo_Tests",)),
                ("<A>$(Other.Length) $(EnableFooTests.Length)</A>", ("EnableFooTests",)),
                ("<A>$(EnableFooTests.Length) $(Other.Length)</A>", ("EnableFooTests",)),
                ("<A>$(Other.Length) $(Another.Length) $(EnableFooTests.Length)</A>", ("EnableFooTests",)),
                ("<A>$(EnableBarTests.Length) $(EnableFooTests.Length)</A>", ("EnableBarTests", "EnableFooTests")),
                ('<A X="$(Other.Length) $(EnableFooTests.Length)"/>', ("EnableFooTests",)))
        for body, names in rows:
            with self.subTest(body=body):
                self.assertEqual((1, "", "".join(self.refused(FOO, name) for name in names)), self.check(body, {}))

    def test_a_dot_in_what_is_not_a_switch_reference_is_not_reported(self):
        rows = ("<A>$(Foo.Bar)</A>", "<A>$(Foo.EnableBarTests)</A>", "<A>$(Foo.Replace('a', 'b'))</A>",
                "<A>$(EnableFooTests</A>", "<A>$(EnableFooTests (x))</A>", "<A>$(EnableFooTests[0])</A>",
                "<A>$(EnableFooTests+1)</A>", "<A>EnableFooTests.Length</A>", "<A>$EnableFooTests.Length</A>",
                "<A>$(Enable.Foo.Tests.Length)</A>", "<A>(EnableFooTests.Length)</A>")
        for body in rows:
            with self.subTest(body=body):
                self.assertEqual((0, "", ""), self.check(body, {}))

    def test_a_dotted_name_between_the_parentheses_is_reported_as_it_was(self):
        # Before the function fix the whole dotted text was read as one name; it still is (it also names Enable here,
        # which isn't a switch of the pattern).
        self.assertEqual((1, "", self.refused(FOO, "Enable.Foo.Tests")), self.check("<A>$(Enable.Foo.Tests)</A>", {}))

    def test_a_reference_is_never_made_across_two_values(self):
        # MSBuild expands each attribute value and each element's text on its own; a property's text that holds more than
        # one lone text node is its InnerXml, so a comment, a CDATA marker or a processing instruction stays between.
        rows = ('<ItemGroup><Thing Include="a" Prefix="$(EnableFoo" Suffix="Tests)"/></ItemGroup>',
                '<Thing A="$(EnableFoo" B="Tests)"/>', '<A X="$(EnableFoo"/><B X="Tests)"/>',
                '<A X="Tests)"/><B X="$(EnableFoo"/>', '<A X="$(EnableFoo">Tests)</A>', '<A X="Tests)">$(EnableFoo</A>',
                '<A>$(EnableFoo<!-- c -->Tests)</A>', '<A>$(EnableFoo<![CDATA[Tests)]]></A>',
                '<A><![CDATA[$(EnableFoo]]>Tests)</A>', '<A>$(EnableFoo<![CDATA[]]>Tests)</A>',
                '<A>$(EnableFoo<?pi x?>Tests)</A>', '<A X="$(EnableFoo" Y="">Tests)</A>')
        for body in rows:
            with self.subTest(body=body):
                self.assertEqual((0, "", ""), self.check(body, {}))

    def test_a_reference_inside_one_value_is_found_whatever_surrounds_it(self):
        rows = ('<A X="a $(EnableFooTests) b"/>', '<A>&amp;$(EnableFooTests)&amp;</A>',
                '<A><![CDATA[$(EnableFooTests)]]></A>', '<A>x<!-- c -->$(EnableFooTests)<?pi x?>y</A>',
                '<A X="y" Y="$(EnableFooTests)" Z="y"/>', '<A>$(EnableFoo&#84;ests)</A>', '<A>$(EnableFoo&amp;x</A><B>$(EnableFooTests)</B>')
        for body in rows:
            with self.subTest(body=body):
                self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")), self.check(body, {}))

    def test_a_reference_cut_by_an_element_is_not_a_reference(self):
        for body in ("<A>$(EnableFoo</A>Tests)", "<A>$(EnableFoo</A><B>x</B>Tests)", "<A><B>$(EnableFoo</B>Tests)</A>",
                     "<A>$(EnableFoo<B>Tests)</B></A>", "<A>$(EnableFoo<B/>Tests)</A>"):
            with self.subTest(body=body):
                self.assertEqual((0, "", ""), self.check(body, {}))

    def test_a_pattern_with_several_stars_matches_a_long_name_in_linear_time(self):
        switches = dict(SWITCHES, pattern="*Enable*Enable*Tests*")
        self.project(project({}, switches))
        self.write(FOO, csproj(group("Enable" * 5000 + "x", "XEnableEnableTestsY")))
        try:
            result = self.run_check()
        except subprocess.TimeoutExpired:
            self.fail("the check didn't end in 20 seconds")
        self.assertEqual((1, "", self.refused(FOO, "XEnableEnableTestsY")), result)

    def test_a_reference_split_across_text_and_attributes_is_found_whole(self):
        self.assertTrue(self.refuse('<Target Name="t"><Message Text="a $(EnableFooTests) b"/></Target>'))
        self.assertTrue(self.refuse('<Target Name="t"><Message Importance="x">' + "z" * 20000
                                    + "$(EnableFooTests)</Message></Target>"))

    def test_the_pattern_and_the_argument_come_from_project_json(self):
        switches = {"projects": ["tests/*/*.csproj"], "pattern": "Run*Suite", "argument": "/p:{name}=1"}
        body = group("EnableFooTests", "RunFooSuite")
        self.assertEqual((1, "", "check-test-switches: %s: RunFooSuite isn't accepted by heavyRuns.optInProperties "
                          "(needs \"/p:RunFooSuite=1\")\n" % FOO), self.check(body, {FOO: ["-p:EnableFooTests=true"]}, switches))
        self.assertEqual((0, "", ""), self.check(body, {FOO: ["/p:RunFooSuite=1"]}, switches))


class ChoosesTheProjects(TreeCase):
    def test_every_file_each_pattern_matches_is_read_once(self):
        self.project(project({}, dict(SWITCHES, projects=["tests/**/*.csproj", "tests/Foo/Foo.csproj"])))
        self.write(FOO, csproj(group("EnableFooTests")))
        self.write("tests/Deep/er/Deep.csproj", csproj(group("EnableDeepTests")))
        self.write("other/Other.csproj", csproj(group("EnableOtherTests")))
        self.assertEqual((1, "", self.refused("tests/Deep/er/Deep.csproj", "EnableDeepTests")
                          + self.refused(FOO, "EnableFooTests")), self.run_check())

    def test_a_pattern_that_matches_no_file_is_refused_naming_it(self):
        self.project(project({}, dict(SWITCHES, projects=["nowhere/*.csproj"])))
        self.assertEqual((2, "", "check-test-switches: project.json testSwitches.projects[0] nowhere/*.csproj matches "
                          "no file\n"), self.run_check())

    def test_what_is_not_an_ordinary_file_is_not_a_project(self):
        self.project(project({}))
        self.write(FOO, csproj(group("EnableFooTests")))
        os.makedirs(os.path.join(self.tmp, "tests", "Dir", "Dir.csproj"))
        os.makedirs(os.path.join(self.tmp, "tests", "Pipe"))
        os.mkfifo(os.path.join(self.tmp, "tests", "Pipe", "Pipe.csproj"))
        self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")), self.run_check())

    def test_a_link_to_a_file_outside_the_checkout_is_refused_and_one_inside_is_read(self):
        self.project(project({}))
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        target = os.path.join(outside, "Out.csproj")
        with open(target, "w") as f:
            f.write(csproj(group("EnableOutTests")))
        os.makedirs(os.path.join(self.tmp, "tests", "Out"))
        os.symlink(target, os.path.join(self.tmp, "tests", "Out", "Out.csproj"))
        code, out, err = self.run_check()
        self.assertEqual((2, "", "check-test-switches: %s resolves outside the checkout\n" % "tests/Out/Out.csproj"),
                         (code, out, err))
        os.remove(os.path.join(self.tmp, "tests", "Out", "Out.csproj"))
        self.write("real/Real.csproj", csproj(group("EnableRealTests")))
        os.symlink(os.path.join(self.tmp, "real", "Real.csproj"), os.path.join(self.tmp, "tests", "Out", "Out.csproj"))
        self.assertEqual((1, "", self.refused("tests/Out/Out.csproj", "EnableRealTests")), self.run_check())


class RefusesAFileItCannotRead(TreeCase):
    def run_with(self, data):
        self.project(project({}))
        self.write(FOO, data, "wb")
        return self.run_check()

    def test_a_file_that_is_not_xml_names_the_file_and_exits_2(self):
        for label, data in (("empty", b""), ("text", b"not xml"), ("cut", b"<Project><PropertyGroup>"),
                            ("bytes", b"\xff\xfe\x00\xd8<"), ("two roots", b"<a/><b/>")):
            with self.subTest(file=label):
                code, out, err = self.run_with(data)
                self.assertEqual((2, ""), (code, out))
                self.assertRegex(err, r"\Acheck-test-switches: tests/Foo/Foo\.csproj isn't well-formed XML: [^\n]+\n\Z")

    def test_an_encoding_python_does_not_know_is_refused_naming_the_file(self):
        for label in ("nope", "utf-8x", "x-user-defined", "x-sjis"):
            with self.subTest(encoding=label):
                code, out, err = self.run_with(('<?xml version="1.0" encoding="%s"?><Project/>' % label).encode())
                self.assertEqual((2, ""), (code, out))
                self.assertRegex(err, r"\Acheck-test-switches: tests/Foo/Foo\.csproj isn't well-formed XML: [^\n]+\n\Z")

    def test_encoding_declarations_either_parse_or_receive_a_named_xml_refusal(self):
        encodings = ("UTF-8", "uTf-8", "utf-16", "UTF-16LE", "utf-32", "UTF-32LE", "utf-7", "shift_jis",
                     "ascii", "iso-8859-1", "windows-1252", "nope", "utf-8x", "x-user-defined", "x-sjis")
        for encoding in encodings:
            with self.subTest(encoding=encoding):
                code, out, err = self.run_with(('<?xml version="1.0" encoding="%s"?><Project/>' % encoding).encode())
                expected = 0 if encoding in ("UTF-8", "uTf-8", "ascii", "iso-8859-1", "windows-1252") else 2
                self.assertEqual((expected, ""), (code, out))
                if expected:
                    self.assertRegex(err, r"\Acheck-test-switches: tests/Foo/Foo\.csproj isn't well-formed XML: [^\n]+\n\Z")
                else:
                    self.assertEqual("", err)

    def test_a_project_json_that_is_a_pipe_is_refused_without_waiting_for_a_writer(self):
        os.makedirs(os.path.join(self.tmp, ".process"), exist_ok=True)
        os.mkfifo(os.path.join(self.tmp, ".process", "project.json"))
        try:
            result = self.run_check()
        except subprocess.TimeoutExpired:
            self.fail("the check didn't end in 20 seconds")
        self.assertEqual((2, "", "check-test-switches: .process/project.json isn't an ordinary file\n"), result)

    def test_a_doctype_is_refused_so_no_entity_is_ever_expanded(self):
        data = b'<!DOCTYPE p [<!ENTITY a "EnableFooTests">]><Project><PropertyGroup><X>&a;</X></PropertyGroup></Project>'
        self.assertEqual((2, "", "check-test-switches: tests/Foo/Foo.csproj holds a DOCTYPE\n"), self.run_with(data))

    def test_a_file_over_the_size_limit_is_refused(self):
        data = csproj("<!--" + "a" * (4 * 1024 * 1024) + "-->")
        self.assertEqual((2, "", "check-test-switches: tests/Foo/Foo.csproj is over 4194304 bytes\n"),
                         self.run_with(data.encode()))

    def test_a_file_of_exactly_the_size_limit_is_read(self):
        head, tail = b"<Project><!--", ("-->" + group("EnableFooTests") + "</Project>").encode()
        data = head + b"a" * (4 * 1024 * 1024 - len(head) - len(tail) - 1) + b"\n" + tail
        self.assertEqual(4 * 1024 * 1024, len(data))
        self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")), self.run_with(data))

    @unittest.skipIf(os.geteuid() == 0, "root reads a mode-000 file")
    def test_a_file_it_may_not_read_names_the_file(self):
        self.project(project({}))
        path = self.write(FOO, csproj(group("EnableFooTests")))
        os.chmod(path, 0)
        self.assertEqual((2, "", "check-test-switches: tests/Foo/Foo.csproj can't be read: Permission denied\n"),
                         self.run_check())


class SkipsAProjectThatNeedsNothing(TreeCase):
    def test_a_minimal_project_json_skips_cleanly_whatever_the_checkout_holds(self):
        self.write(FOO, csproj(group("EnableFooTests")))
        self.write(BAR, "not xml")
        for found in (MINIMAL, dict(MINIMAL, heavyRuns="not read"), {"name": "x", "owners": {}, "labels": {}, "matrix": [],
                                                                      "sqlPools": None}):
            with self.subTest(found=found):
                self.project(found)
                self.assertEqual((0, "", ""), self.run_check())

    def test_the_wrapper_skips_cleanly_too(self):
        self.project(MINIMAL)
        self.assertEqual((0, "", ""), self.run_check(wrapper=True))

    def test_without_the_heavy_run_table_every_switch_is_refused(self):
        self.project(project(None))
        self.write(FOO, csproj(group("EnableFooTests")))
        self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")), self.run_check())

    def test_the_script_and_the_wrapper_name_nothing_of_one_project(self):
        with open(os.path.join(here, "..", "..", "project.json"), encoding="utf-8") as f:
            portability = [term.casefold() for term in json.load(f)["portability"]["terms"]]
        for path in (SCRIPT, WRAPPER):
            with open(path, encoding="utf-8") as f:
                text = f.read().casefold()
            for term in portability + ["enablecontrolledworker", "enablelocal", "api/test", "payments", "identity"]:
                with self.subTest(file=os.path.basename(path), term=term):
                    self.assertNotIn(term, text)


class RefusesAnUnusableProjectJson(TreeCase):
    def refusal(self, line):
        return (2, "", "check-test-switches: " + line + "\n")

    def test_filesystem_unusable_globs_receive_the_configuration_refusal(self):
        for path in ("tests/\0/*.csproj", "tests/\ud800/*.csproj", "tests/\udfff/*.csproj",
                     "tests/\udc00/*.csproj", "\0", "tests/Foo/Foo.csproj\0"):
            with self.subTest(path=path):
                self.project(project({}, dict(SWITCHES, projects=[path])))
                self.assertEqual(self.refusal("project.json testSwitches.projects must be a non-empty list of relative "
                                              "file patterns, each without .. or a backslash"), self.run_check())

    def test_glob_siblings_keep_their_existing_matching_and_refusal_behavior(self):
        self.write(FOO, csproj(""))
        for path in ("tests/Foo/Foo.csproj", "tests/*/*.csproj", "tests/**/Foo.csproj", "tests/[F]oo/*.csproj",
                     "tests/?oo/*.csproj", "tests/Foo/Foo.csproj ", "tests/Foo/Foo.csproj\t", "TESTS/Foo/Foo.csproj",
                     "https://x/test.csproj", "tests/../Foo.csproj", "/tmp/no.csproj", "tests/\ud800/*.csproj",
                     "tests/\0/*.csproj", "", "tests/Ｆoo/*.csproj"):
            with self.subTest(path=path):
                self.project(project({}, dict(SWITCHES, projects=[path])))
                code, out, err = self.run_check()
                self.assertIn(code, (0, 2))
                self.assertEqual("", out)
                self.assertNotIn("Traceback", err)

    def test_usable_unicode_and_surrogateescape_globs_are_not_rejected_as_configuration(self):
        for folder in ("é", "教会", "😀", "\udcc3\udca9"):
            with self.subTest(folder=folder):
                self.write("tests/%s/Foo.csproj" % folder, csproj(""))
                self.project(project({}, dict(SWITCHES, projects=["tests/%s/*.csproj" % folder])))
                self.assertEqual((0, "", ""), self.run_check())
        for folder in ("\udc80", "\udcff"):
            with self.subTest(missing_folder=folder):
                self.project(project({}, dict(SWITCHES, projects=["tests/%s/*.csproj" % folder])))
                code, out, err = self.run_check()
                self.assertEqual((2, ""), (code, out))
                self.assertIn("testSwitches.projects[0]", err)
                self.assertIn("matches no file", err)
                self.assertNotIn("Traceback", err)

    def test_a_project_json_that_cannot_be_used_is_named(self):
        cases = (("missing", None, "%s can't be read: No such file or directory"),
                 ("not json", "{", "%s isn't JSON"), ("array", "[]", "%s isn't a JSON object"),
                 ("empty", "", "%s isn't JSON"), ("bom", "﻿{}", "%s isn't JSON"))
        for label, text, line in cases:
            with self.subTest(case=label):
                if text is not None:
                    self.project(text)
                self.assertEqual(self.refusal(line % ".process/project.json"), self.run_check())

    def test_a_folder_in_place_of_project_json_is_named(self):
        os.makedirs(os.path.join(self.tmp, ".process", "project.json"))
        code, out, err = self.run_check()
        self.assertEqual((2, ""), (code, out))
        self.assertRegex(err, r"\Acheck-test-switches: \.process/project\.json can't be read: [^\n]+\n\Z")

    def test_a_wrong_testSwitches_value_names_the_key(self):
        for value in (None, [], "", 0, "x", True, {}):
            with self.subTest(value=value):
                self.project(dict(MINIMAL, testSwitches=value))
                code, out, err = self.run_check()
                self.assertEqual((2, ""), (code, out))
                self.assertRegex(err, r"\Acheck-test-switches: project\.json testSwitches[. ][^\n]+\n\Z")

    def test_a_wrong_projects_pattern_or_argument_names_the_key(self):
        bad = {"projects": (None, [], "tests/*.csproj", [""], [0], [None], ["/abs/*.csproj"], ["../x/*.csproj"],
                            ["a/../b/*.csproj"], ["a\\b.csproj"], 0, {}),
               "pattern": (None, "", 0, [], "En able", "Enable/*", "Enable$(x)", "{name}"),
               "argument": (None, "", 0, [], "-p:name=true", "{name}{name}", "-p:{Name}=true")}
        for key, values in bad.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.project(project({}, dict(SWITCHES, **{key: value})))
                    self.assertEqual(self.refusal("project.json testSwitches.%s must be %s" % (key, {
                        "projects": "a non-empty list of relative file patterns, each without .. or a backslash",
                        "pattern": "a name with * for any characters (letters, digits, _ . -)",
                        "argument": "a string holding {name} once"}[key])), self.run_check())

    def test_a_missing_key_of_testSwitches_names_it(self):
        for key in SWITCHES:
            with self.subTest(key=key):
                self.project(project({}, {k: v for k, v in SWITCHES.items() if k != key}))
                self.assertEqual(self.refusal("project.json testSwitches.%s must be %s" % (key, {
                    "projects": "a non-empty list of relative file patterns, each without .. or a backslash",
                    "pattern": "a name with * for any characters (letters, digits, _ . -)",
                    "argument": "a string holding {name} once"}[key])), self.run_check())

    def test_a_wrong_heavy_run_table_names_the_key(self):
        runs = {"heavyRuns": (None, [], "x", 0), }
        cases = [dict(MINIMAL, testSwitches=SWITCHES, heavyRuns=value, ) for value in runs["heavyRuns"]]
        for found in cases:
            with self.subTest(heavyRuns=found["heavyRuns"]):
                self.project(found)
                self.assertEqual(self.refusal("project.json heavyRuns must be an object"), self.run_check())
        for value in (None, [], "x", 0):
            with self.subTest(optInProperties=value):
                self.project(dict(MINIMAL, testSwitches=SWITCHES, heavyRuns={"optInProperties": value}))
                self.assertEqual(self.refusal("project.json heavyRuns.optInProperties must be an object of project "
                                              "paths"), self.run_check())
        for value in (0, None, {}, [], [""], [0], [None], True):
            with self.subTest(entry=value):
                self.project(dict(MINIMAL, testSwitches=SWITCHES, heavyRuns={"optInProperties": {FOO: value}}))
                self.assertEqual(self.refusal("project.json heavyRuns.optInProperties must be an object of project "
                                              "paths, each with a switch or a list of them"), self.run_check())

    def test_an_argument_is_refused_with_the_usage(self):
        self.project(project({}))
        for args in (["x"], ["--help"], [""]):
            with self.subTest(args=args):
                self.assertEqual((2, "", "usage: check-test-switches.sh\n"), self.run_check(*args))

    def test_the_wrapper_passes_the_result_through(self):
        self.project(project({}))
        self.write(FOO, csproj(group("EnableFooTests")))
        self.assertEqual((1, "", self.refused(FOO, "EnableFooTests")), self.run_check(wrapper=True))
        self.assertEqual((2, "", "usage: check-test-switches.sh\n"), self.run_check("x", wrapper=True))


class OnlyReads(TreeCase):
    def test_no_exit_path_changes_the_checkout_or_runs_a_build_tool(self):
        fake = os.path.join(self.tmp, "fakebin")
        os.makedirs(fake)
        marker = os.path.join(self.tmp, "ran")
        for tool in ("dotnet", "msbuild", "git", "bash", "sh", "pnpm"):
            self.write(os.path.join("fakebin", tool), "#!/bin/sh\necho %s >> '%s'\n" % (tool, marker))
            os.chmod(os.path.join(fake, tool), 0o755)
        env = dict(os.environ, PATH=fake)
        self.write(FOO, csproj(group("EnableFooTests")))
        for label, found, args in (("refused", project({}), ()), ("accepted", project({FOO: "-p:EnableFooTests=true"}), ()),
                                   ("skipped", MINIMAL, ()), ("bad config", "{", ()), ("usage", MINIMAL, ("x",))):
            with self.subTest(path=label):
                self.project(found)
                before = digest(self.tmp)
                self.run_check(*args, env=env)
                self.assertEqual((before, False), (digest(self.tmp), os.path.exists(marker)))
                self.assertEqual([], [p for p in os.listdir(self.scripts) if p == "__pycache__"])


class WiredIntoTheProject(unittest.TestCase):
    """The checkout holding this runner: its project.json carries the testSwitches key and the matrix row, its schema
    defines the key, and the check run against its own test projects passes."""
    root = os.path.realpath(os.path.join(here, "..", "..", ".."))

    def json(self, *parts):
        with open(os.path.join(self.root, *parts), encoding="utf-8") as f:
            return json.load(f)

    def test_project_json_holds_the_testSwitches_key(self):
        self.assertEqual({"projects": ["api/test/*/*.csproj", "shared/test/*/*.csproj", "ddl/tests/*.csproj"],
                          "pattern": "Enable*Tests", "argument": "-p:{name}=true"},
                         self.json(".process", "project.json").get("testSwitches"))

    def test_the_matrix_has_the_test_switches_row(self):
        self.assertIn({"id": "test-switches", "command": ["bash", ".process/scripts/check-test-switches.sh"]},
                      self.json(".process", "project.json")["matrix"])

    def test_the_schema_defines_the_key_with_its_three_required_parts(self):
        found = self.json(".process", "project.schema.json")["properties"].get("testSwitches", {})
        self.assertEqual((False, ["projects", "pattern", "argument"], ["argument", "pattern", "projects"]),
                         (found.get("additionalProperties"), found.get("required"),
                          sorted(found.get("properties", {}))))

    def test_the_real_test_projects_pass_the_real_table(self):
        project = self.json(".process", "project.json")
        done = subprocess.run([sys.executable, "-I", "-B", SCRIPT], cwd=self.root, capture_output=True, timeout=LIMIT)
        self.assertEqual((True, 0, ""), ("testSwitches" in project, done.returncode,
                                         done.stdout.decode() + done.stderr.decode()))


class ConfiguredProjectCoverage(TreeCase):
    def test_an_unlisted_switch_in_each_actual_test_project_is_refused(self):
        root = WiredIntoTheProject.root
        with open(os.path.join(root, ".process", "project.json"), encoding="utf-8") as stream:
            self.project(json.load(stream))
        projects = {}
        for pattern in ("api/test/*/*.csproj", "shared/test/*/*.csproj", "ddl/tests/*.csproj"):
            for path in glob.glob(os.path.join(root, pattern)):
                with open(path, "rb") as stream:
                    data = stream.read()
                if ElementTree.fromstring(data).findtext(".//IsTestProject") == "true":
                    projects[os.path.relpath(path, root)] = data
        self.assertEqual(9, len(projects))
        for relative, data in projects.items():
            self.write(relative, data, "wb")
        for relative, data in sorted(projects.items()):
            with self.subTest(project=relative):
                xml = ElementTree.fromstring(data)
                properties = ElementTree.SubElement(xml, "PropertyGroup")
                ElementTree.SubElement(properties, "EnableUnlistedCoverageTests").text = "true"
                self.write(relative, ElementTree.tostring(xml, encoding="utf-8"), "wb")
                try:
                    self.assertEqual((1, "", self.refused(relative, "EnableUnlistedCoverageTests")), self.run_check())
                finally:
                    self.write(relative, data, "wb")


if __name__ == "__main__":
    unittest.main()
