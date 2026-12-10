import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    SW = runpy.run_path(str(SCRIPTS / "check_test_switches.py"))
Failure = SW["Failure"]
PROJECT_XML = """<Project><!-- $(Commented) -->
  <PropertyGroup><EnableUiTests>true</EnableUiTests><Other>$(EnableApiTests)</Other></PropertyGroup>
  <Target Name="t"><PropertyGroup><enableuitests>x</enableuitests></PropertyGroup>
    <Message Condition="'$(EnableDbTests.Length)' != ''" Text="a$(EnableDbTests.Trim())" /></Target>
</Project>"""


class CheckTestSwitchesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        (self.root / ".process").mkdir()

    def write_project(self, **values):
        (self.root / ".process/project.json").write_text(json.dumps(values))

    def test_wanted_pattern_and_accepted_compare_names_in_any_case_without_backtracking(self):
        wanted, accepted = SW["wanted_pattern"], SW["accepted"]
        fits = wanted("Enable*Tests")
        for name, expected in (("enableuitests", True), ("enabletests", True), ("enabletest", False),
                               ("xenabletests", False), ("enable", False)):
            self.assertEqual(fits(name), expected, name)
        middle = wanted("a*b*c")
        self.assertTrue(middle("axxbyyc"))
        self.assertFalse(middle("acb"))
        self.assertFalse(middle("abc".replace("b", "")))
        self.assertTrue(wanted("Exact")("exact"))
        self.assertFalse(wanted("Exact")("exacts"))
        self.assertTrue(accepted("EnableUi", "-p:{name}=true", {"-p:enableui=true"}))
        self.assertFalse(accepted("EnableUi", "-p:{name}=true", {"-p:EnableUi=false"}))
        self.assertFalse(accepted("EnableUi", "-p:{name}=true", {"-p:"}))
        self.assertFalse(accepted("EnableUi", "-p:{name}=true", ()))

    def test_settings_and_table_refuse_every_malformed_key_by_name(self):
        read_settings, read_table = SW["read_settings"], SW["read_table"]
        good = {"projects": ["a/*.csproj"], "pattern": "Enable*Tests", "argument": "-p:{name}=true"}
        self.assertIsNone(read_settings({}))
        self.assertEqual(read_settings({"testSwitches": good}), (["a/*.csproj"], "Enable*Tests", "-p:{name}=true"))
        with self.assertRaises(Failure) as caught:
            read_settings({"testSwitches": []})
        self.assertIn("testSwitches must be an object", str(caught.exception))
        for key, bad in (("projects", []), ("projects", ["/abs"]), ("projects", ["a\\b"]), ("projects", ["../x"]),
                         ("projects", ["a\udcff\x00"]), ("projects", ["\ud800"]), ("projects", "x"),
                         ("pattern", "bad pattern!"), ("pattern", 3), ("argument", "no name"),
                         ("argument", "{name}{name}")):
            with self.subTest(key=key, bad=bad), self.assertRaises(Failure) as caught:
                read_settings({"testSwitches": dict(good, **{key: bad})})
            self.assertIn("testSwitches.%s must be" % key, str(caught.exception))
        self.assertEqual(read_table({}), {})
        self.assertEqual(read_table({"heavyRuns": {"optInProperties": {"a": "x", "b": ["y", "z"]}}}),
                         {"a": {"x"}, "b": {"y", "z"}})
        for bad in ({"heavyRuns": 3}, {"heavyRuns": {"optInProperties": []}},
                    {"heavyRuns": {"optInProperties": {"a": ""}}}, {"heavyRuns": {"optInProperties": {"a": [1]}}}):
            with self.subTest(bad=bad), self.assertRaises(Failure):
                read_table(bad)

    def test_file_reading_is_bounded_and_refuses_unreadable_or_non_regular_files(self):
        read_file, read_json = SW["read_file"], SW["read_json"]
        path = self.root / "f.json"
        path.write_text('{"a": 1}')
        self.assertEqual(read_json(str(path), "f"), {"a": 1})
        self.assertEqual(read_file(str(path), "f", 8), b'{"a": 1}')
        with self.assertRaises(Failure) as caught:
            read_file(str(path), "f", 3)
        self.assertEqual(str(caught.exception), "f is over 3 bytes")
        os.mkfifo(self.root / "pipe")
        with self.assertRaises(Failure) as caught:
            read_file(str(self.root / "pipe"), "dir", 10)
        self.assertEqual(str(caught.exception), "dir isn't an ordinary file")
        with self.assertRaises(Failure) as caught:
            read_file(str(self.root), "dir", 10)
        self.assertIn("dir can't be read", str(caught.exception))
        with self.assertRaises(Failure) as caught:
            read_file(str(self.root / "none"), "missing", 10)
        self.assertIn("missing can't be read", str(caught.exception))
        for content, text in (("{", "isn't JSON"), ("[]", "isn't a JSON object"), ("\xff", "isn't JSON")):
            with self.subTest(content=content):
                path.write_bytes(content.encode("latin-1"))
                with self.assertRaises(Failure) as caught:
                    read_json(str(path), "f")
                self.assertIn(text, str(caught.exception))

    def test_properties_find_switches_in_groups_attributes_and_text_but_not_comments_or_doctypes(self):
        props, wanted = SW["properties"], SW["wanted_pattern"]("Enable*Tests")
        self.assertEqual(props(PROJECT_XML.encode(), "p", wanted), ["EnableUiTests", "EnableApiTests", "EnableDbTests"])
        self.assertEqual(props(b"<P><PropertyGroup><Name>a$(Enable</Name>Tests)</PropertyGroup></P>", "p", wanted), [])
        for data, text in ((b"<!DOCTYPE x><P/>", "holds a DOCTYPE"), (b"<P>", "isn't well-formed XML"),
                           (b"<?xml version='1.0' encoding='nope'?><P/>", "unknown encoding"),
                           (b"<?xml version='1.0' encoding='euc-jp'?><P/>", "well-formed XML")):
            with self.subTest(text=text), self.assertRaises(Failure) as caught:
                props(data, "p", wanted)
            self.assertIn(text, str(caught.exception))

    def test_check_lists_unaccepted_switches_sorted_and_main_maps_outcomes_to_exit_codes(self):
        (self.root / "tests").mkdir()
        (self.root / "tests/a.csproj").write_text(PROJECT_XML)
        (self.root / "tests/b.csproj").write_text("<Project/>")
        self.write_project()
        self.assertEqual(SW["check"](str(self.root)), [])
        settings_block = {"projects": ["tests/*.csproj"], "pattern": "Enable*Tests", "argument": "-p:{name}=true"}
        self.write_project(testSwitches=settings_block, heavyRuns={"optInProperties": {
            "tests/a.csproj": ["-p:EnableUiTests=true", "-p:enabledbtests=true"]}})
        self.assertEqual(SW["check"](str(self.root)), [
            'tests/a.csproj: EnableApiTests isn\'t accepted by heavyRuns.optInProperties (needs "-p:EnableApiTests=true")'])
        self.write_project(testSwitches=dict(settings_block, projects=["nothing/*.csproj"]))
        with self.assertRaises(Failure) as caught:
            SW["check"](str(self.root))
        self.assertIn("matches no file", str(caught.exception))
        away = tempfile.TemporaryDirectory()
        self.addCleanup(away.cleanup)
        outside = Path(away.name)
        (outside / "x.csproj").write_text("<Project/>")
        (self.root / "tests/link.csproj").symlink_to(outside / "x.csproj")
        self.write_project(testSwitches=dict(settings_block, projects=["tests/link.csproj"]))
        with self.assertRaises(Failure) as caught:
            SW["check"](str(self.root))
        self.assertIn("resolves outside the checkout", str(caught.exception))
        main = SW["main"]
        errors = io.StringIO()
        with patch.dict(main.__globals__, {"check": lambda root: ["a: bad"]}), contextlib.redirect_stderr(errors):
            self.assertEqual(main([]), 1)
            self.assertEqual(main(["x"]), 2)
        with patch.dict(main.__globals__, {"check": lambda root: (_ for _ in ()).throw(Failure("boom"))}), \
                contextlib.redirect_stderr(errors):
            self.assertEqual(main([]), 2)
        self.assertEqual(errors.getvalue().splitlines(), ["check-test-switches: a: bad",
                                                          "usage: check-test-switches.sh", "check-test-switches: boom"])
