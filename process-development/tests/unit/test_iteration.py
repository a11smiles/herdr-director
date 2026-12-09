import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.iteration import check_iteration,LaunchHeld


class IterationAdmissionTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root=Path(directory.name)
        (root/".process").mkdir()
        (root/".process/project.json").write_text(json.dumps(dict(director=dict(settings=dict(iteration="MVP3")))))
        (root/"director.json").write_text(json.dumps(dict(iteration="MVP1")))
        settings=patch.dict(os.environ,DIRECTOR_SETTINGS_DIR=str(root))
        settings.start()
        self.addCleanup(settings.stop)
        self.binding=dict(slug="team/repo",root=str(root),project=dict(tracker=dict(kind="github-project",owner="team",number=4)))

    def row(self,title,*,archived=False):
        return dict(isArchived=archived,project=dict(number=4,owner=dict(login="team"),field=dict(__typename="ProjectV2IterationField")),
                    iteration=dict(title=title) if title else None)

    def page(self,rows,cursor=None):
        return dict(data=dict(repository=dict(nameWithOwner="team/repo",issue=dict(number=10,projectItems=dict(nodes=rows,
                    pageInfo=dict(hasNextPage=cursor is not None,endCursor=cursor))))))

    def test_resolves_the_configured_project_on_the_last_page_and_rejects_ambiguous_or_incomplete_reads(self):
        active=self.row("MVP1")
        first=self.page([self.row("MVP3",archived=True)],"next")
        read=Mock(side_effect=[first,self.page([active])])
        check_iteration(self.binding,10,read=read)
        self.assertIn("after=next",read.call_args.args[0])
        for pages in ([self.page([active],"next"),self.page([active])],[first,first],[self.page([])],
                      [self.page([self.row(None)])],[self.page([self.row("MVP3")])]):
            with self.subTest(pages=pages),self.assertRaises(LaunchHeld):
                check_iteration(self.binding,10,read=Mock(side_effect=pages))

    def test_board_without_iterations_proceeds_unless_the_project_requires_an_iteration_field(self):
        row=self.row(None)
        row["project"]["field"]=None
        check_iteration(self.binding,10,read=Mock(return_value=self.page([row])))
        self.binding["project"]["tracker"]["iterationField"]="Sprint"
        with self.assertRaisesRegex(LaunchHeld,"field is unavailable"):
            check_iteration(self.binding,10,read=Mock(return_value=self.page([row])))

    def test_missing_project_membership_data_defers_the_task_until_the_tracker_can_confirm_it(self):
        response = self.page([self.row("MVP1")])
        response["data"]["repository"]["issue"]["projectItems"] = None
        with self.assertRaisesRegex(LaunchHeld, "incomplete task iteration read"):
            check_iteration(self.binding, 10, read=Mock(return_value=response))
