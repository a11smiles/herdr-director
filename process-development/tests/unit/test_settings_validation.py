"""Shared-settings merging: refusals for malformed project overrides and the schedule migration helpers."""
import unittest

from kit.runtime.settings import (cleanup_settings, expand_qa, migrate_schedules, overrides, project_settings,
                                  schedule_settings, shared_settings)


class ProjectSettingsTests(unittest.TestCase):
    def test_malformed_overrides_are_refused_by_setting_name_and_valid_ones_extend_the_shared_policy(self):
        pools = dict(pools=["p1"], kinds=["k"], reviewerPool="rp", containerPattern="c-<pool>-<kind>")
        table = [
            (dict(train=dict(buildRows=["a"], buildCommands=[["x"]])), "train.buildRows requires a nonempty list"),
            (dict(train=dict(buildRows=[])), "train.buildRows requires a nonempty list"),
            (dict(train=dict(buildRows=["a"]), gate=[dict(id="a", command=["x"], cwd="sub")]), "unambiguous root command"),
            (dict(sandbox=dict(additionalWriteProtected="x")), "additionalWriteProtected requires a list"),
            (dict(sandbox=dict(additionalWriteProtected=[""])), "additionalWriteProtected requires a list"),
            (dict(sandbox=dict(additionalWriteProtected=["a"], writeProtected=["b"])), "additionalWriteProtected requires a list"),
            (dict(tracker=dict(statuses=dict(other=1))), "unknown tracker.statuses override"),
            (dict(tracker=dict(statuses=dict(names=dict(Ghost="Ghost")))), "invalid tracker.statuses.names"),
            (dict(tracker=dict(statuses={}), owners=["x"]), "owners must map roles"),
            (dict(tracker=dict(statuses={}), owners=dict(qa="duty")), "owners entries must contain duty descriptions"),
            (dict(streamTests=dict(command=[])), "streamTests.command must be a nonempty argv"),
            (dict(offlinePnpmStore="relative"), "offlinePnpmStore must be an absolute path"),
            (dict(streamTests=dict(command=["t"]), matrix="x"), "matrix must be a list"),
            (dict(streamTests=dict(command=["t"]), matrix=["row"]), "each matrix row must be an object"),
            (dict(matrix=[dict(offlineScript="")]), "offlineScript must name a package script"),
            (dict(streamTests=dict(command=["t"]), heavyRuns=dict(additionalStreamCommands="x", commands=[])),
             "additionalStreamCommands must list"),
            (dict(streamTests=dict(command=["t"]), heavyRuns=dict(additionalStreamCommands=["s"], commands="x")),
             "heavyRuns.commands must be an argv list"),
            (dict(cleanup=dict(protectConfiguredPools="yes")), "protectConfiguredPools must be boolean"),
            (dict(cleanup=dict(protectConfiguredPools=True)), "configured SQL pools and server kinds"),
            (dict(cleanup=dict(protectConfiguredPools=True), sqlPools=dict(pools=["p"], kinds=[], reviewerPool="r")),
             "named SQL pools and server kinds"),
            (dict(cleanup=dict(protectConfiguredPools=True), sqlPools=dict(pools, containerPattern="x")),
             "both placeholders"),
        ]
        for project, message in table:
            with self.subTest(message, project=list(project)):
                with self.assertRaisesRegex(ValueError, message):
                    project_settings(project)
        self.assertEqual(pools["reviewerPool"], "rp")

        # valid overrides extend the shared policy rather than replacing it
        shared = shared_settings()
        effective = project_settings(dict(
            sandbox=dict(additionalWriteProtected=["./extra"]),
            tracker=dict(statuses=dict(names=dict(Done="DONE")), owner="o"),
            owners=dict(qa=["Extra duty"], newrole=["Own duty"]),
            heavyRuns=dict(commands=[["x"]], loadCeiling=4),
            streamTests=dict(command=["run"]),
            matrix=[dict(id="m", stream="unit"), dict(id="o", offlineScript="build")],
            offlinePnpmStore="/store",
            cleanup=dict(protectConfiguredPools=True, protected=["keep"], kinds={"x": {"builtin": "x"}},
                         ),
            sqlPools=dict(pools=["p1"], kinds=["k"], reviewerPool="rp", containerPattern="c-<pool>-<kind>"),
        ))
        self.assertEqual(effective["sandbox"]["writeProtected"], [*shared["sandbox"]["writeProtected"], "./extra"])
        self.assertIn("DONE", [row["name"] for row in effective["tracker"]["statuses"]])
        self.assertIn("Extra duty", effective["owners"]["qa"])
        self.assertEqual(effective["owners"]["newrole"], ["Own duty"])
        self.assertEqual(effective["heavyRuns"]["timeZone"], shared["train"]["timeZone"])
        self.assertEqual(effective["matrix"][0]["command"], ["run", "unit"])
        self.assertEqual(effective["matrix"][1]["command"], ["@process/scripts/pnpm-offline-check", "build", "/store"])
        self.assertEqual(effective["cleanup"]["protected"], ["keep", "c-rp-k", "c-p1-k"])

        # an offline script row resolves to the offline check command
        self.assertEqual(project_settings({"matrix": [{"id": "offline", "offlineScript": "typecheck"}]})["matrix"][0]["command"],
                         ["@process/scripts/pnpm-offline-check", "typecheck"])

        # compact rows preserve ordered argv and explicit admission
        project = {"streamTests": {"command": ["bash", "tools/stream"]}, "offlinePnpmStore": "/offline",
                   "matrix": [{"id": "one", "stream": "unit"}, {"id": "pkg", "offlineScript": "check"},
                              {"id": "inspect", "command": ["inspect"]}],
                   "heavyRuns": {"additionalStreamCommands": ["task"], "commands": [["native"]]}}
        effective = project_settings(project)
        self.assertEqual([r["command"] for r in effective["matrix"]], [
            ["bash", "tools/stream", "unit"], ["@process/scripts/pnpm-offline-check", "check", "/offline"], ["inspect"]])
        self.assertEqual(effective["heavyRuns"]["commands"], [
            ["bash", "tools/stream", "unit"], ["bash", "tools/stream", "task"], ["native"]])
        self.assertEqual(project_settings(effective)["matrix"], effective["matrix"])
        with self.assertRaisesRegex(ValueError, "argv list"):
            project_settings({**project, "heavyRuns": {"additionalStreamCommands": [], "commands": None}})


class ExpansionTests(unittest.TestCase):
    def test_stream_rows_and_extra_stream_commands_become_heavy_run_commands(self):
        project = dict(streamTests=dict(command=["t"]), matrix=[dict(id="a", stream="s1"), dict(id="b", command=["own"], stream="s2")],
                       heavyRuns=dict(additionalStreamCommands=["s3"], commands=[["c"]]))
        expanded = expand_qa(project)
        self.assertEqual(expanded["heavyRuns"]["commands"], [["t", "s1"], ["t", "s2"], ["t", "s3"], ["c"]])
        self.assertTrue(expanded["matrix"][0]["heavy"])
        self.assertEqual(expanded["matrix"][1]["command"], ["own"])
        self.assertEqual(expand_qa({}), {})
        kinds = cleanup_settings(dict(cleanup=dict(kinds={"a": {"builtin": "a"}, "b": {"builtin": "zz"}})), {"a": "shared"})
        self.assertEqual(kinds["kinds"], {"a": "shared", "b": {"builtin": "zz"}})


class ScheduleMigrationTests(unittest.TestCase):
    def test_overrides_keep_only_values_that_differ_from_the_defaults(self):
        self.assertEqual(overrides({"a": {"b": 1, "c": 2}, "d": 3, "e": {"x": 1}},
                                   {"a": {"b": 1, "c": 5}, "d": 3, "e": {"x": 1}, "f": 9, "g": {"h": 1}}),
                         {"a": {"c": 5}, "f": 9, "g": {"h": 1}})

    def test_legacy_scheduler_timing_moves_into_the_train_settings_or_is_refused_when_it_conflicts(self):
        defaults = shared_settings()
        config = {}
        migrate_schedules(config, dict(timezone="Europe/Paris", jobs={"train-promotion": dict(minutes=[5], hours=[2, 3]),
                                                                       "other": dict(minutes=[1])}))
        self.assertEqual(config["train"], dict(timeZone="Europe/Paris", promotions=["02:05", "03:05"]))
        self.assertEqual(config["schedules"]["jobs"]["other"], dict(minutes=[1]))
        config = dict(train=dict(timeZone=defaults["train"]["timeZone"], promotions=defaults["train"]["promotions"]))
        migrate_schedules(config, dict(timezone=defaults["train"]["timeZone"], jobs=dict(defaults["schedules"]["jobs"])))
        self.assertNotIn("train", config)
        self.assertNotIn("schedules", config)
        with self.assertRaisesRegex(ValueError, "time zones differ"):
            migrate_schedules(dict(train=dict(timeZone="A/B")), dict(timezone="C/D"))
        with self.assertRaisesRegex(ValueError, "promotion times differ"):
            migrate_schedules(dict(train=dict(promotions=["01:00"])), dict(jobs={"train-promotion": dict(minutes=[5])}))
        schedule = schedule_settings(dict(train=dict(timeZone="Asia/Tokyo")))
        self.assertEqual(schedule["timezone"], "Asia/Tokyo")
        self.assertEqual(schedule["jobs"]["train-promotion"]["times"], defaults["train"]["promotions"])
