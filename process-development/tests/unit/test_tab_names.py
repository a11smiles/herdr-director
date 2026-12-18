import json
import unittest
from unittest.mock import Mock

from kit.runtime import tab_names
from kit.runtime.herdr import helper
from kit.runtime.tab_names import TabNames,learn_title,live_names,reconcile,space_name,tab_name,worker_name


PROJECT="org/glory"


def listing(*spaces):
    reply=Mock()
    reply.stdout=json.dumps(dict(spaces=list(spaces)))
    return reply


def labels(argv):
    return dict(value.split("=",1) for value in argv if value.startswith("herdr."))


class TabNameTests(unittest.TestCase):
    def setUp(self):
        tab_names.TITLES.clear()

    def test_names_come_from_the_launch_ids_and_a_filing_session_differs_from_its_lead(self):
        lead=labels(helper("t1","n","/repo","a"*64,["w"],project=PROJECT,issue=159,role="claude-application-architect"))
        filing=labels(helper("t1","n","/repo","b"*64,["w"],project=PROJECT,issue=159,role="application-architect",kind="filing"))
        self.assertEqual(tab_name(lead["herdr.tab"]),"application-architect-159")
        self.assertEqual(tab_name("mini/"+filing["herdr.tab"]),"application-architect-filing-159")
        self.assertEqual(lead["herdr.space"],filing["herdr.space"])
        self.assertIsNone(tab_name("tbd3b6274bd9c6f4d23342b8b99f73a696"))

    def test_a_session_is_named_for_its_issue_and_title_on_one_line(self):
        self.assertEqual(space_name(PROJECT,157),"[#157]")
        tab_names.TITLES[(PROJECT,157)]="  Scrub PII\nfrom  Sentry events "
        self.assertEqual(space_name("Org/Glory","157"),"[#157] Scrub PII from Sentry events")
        tab_names.TITLES[(PROJECT,157)]="x"*200
        self.assertEqual(space_name(PROJECT,157),"[#157] "+"x"*59+"…")

    def test_a_title_is_read_once_and_a_failed_read_stays_unknown(self):
        run=Mock(side_effect=OSError("gh"))
        learn_title(PROJECT,157,run=run)
        self.assertEqual(tab_names.TITLES,{})
        run=Mock()
        run.return_value.stdout="Scrub PII\n"
        learn_title(PROJECT,157,run=run)
        learn_title(PROJECT,157,run=run)
        self.assertEqual(run.call_count,1)
        self.assertEqual(run.call_args.args[0][:3],["gh","api","repos/org/glory/issues/157"])
        self.assertEqual(space_name(PROJECT,157),"[#157] Scrub PII")


class WorkerNameTests(unittest.TestCase):
    def test_a_worker_terminal_is_named_for_its_role_and_issue(self):
        free=lambda:set()
        self.assertEqual(worker_name("codex-developer",157,"8"*64,"task-x",names=free),"developer-157")
        self.assertEqual(worker_name("application-architect",159,"2"*64,"review-x","filing",names=free),
                         "application-architect-filing-159")
        self.assertEqual(worker_name("developer",None,"8"*64,"review-x",names=free),"review-x")

    def test_a_name_still_live_or_too_long_stays_unique_within_the_limit(self):
        self.assertEqual(worker_name("developer",157,"81c6"+"0"*60,"task-x",names=lambda:{"developer-157"}),
                         "developer-157-81c6")
        long=worker_name("application-architect",123456,"2ddd"+"0"*60,"review-x","filing",
                         names=lambda:{"application-archit-filing-123456"})
        self.assertLessEqual(len(long),32)
        self.assertTrue(long.endswith("-filing-123456-2ddd"),long)

    def test_live_names_are_read_from_herdr_and_empty_when_it_cannot_be_read(self):
        run=Mock()
        run.return_value.stdout=json.dumps(dict(terminals=[dict(name="developer-157",state="live"),
                                                           dict(name="qa-1",state="finished"),dict(state="live")]))
        self.assertEqual(live_names(run=run),{"developer-157"})
        self.assertEqual(live_names(run=Mock(side_effect=OSError("hc"))),set())


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        tab_names.TITLES.clear()
        tab_names.TITLES[(PROJECT,157)]="Scrub PII"
        argv=labels(helper("t1","n","/repo","a"*64,["w"],project=PROJECT,issue=157,role="developer"))
        self.space,self.tab=argv["herdr.space"],argv["herdr.tab"]

    def test_only_this_projects_wrongly_named_sessions_and_tabs_are_renamed(self):
        other=labels(helper("t1","n","/repo","c"*64,["w"],project="org/other",issue=9,role="developer"))
        spaces=[dict(id="mini/"+self.space,name="glory #157",tabs=[dict(id="mini/"+self.tab,name="task-aaaa"),
                                                                    dict(id="tb1",name="shell")]),
                dict(id=other["herdr.space"],name="other #9",tabs=[dict(id=other["herdr.tab"],name="task-cccc")]),
                dict(id="sp1",name="glory",tabs=[dict(id="tb2",name="1")])]
        run=Mock(return_value=listing(*spaces))
        made=reconcile(PROJECT,run=run,learn=Mock(),owns=lambda:True)
        self.assertEqual(made,[("mini/"+self.space,"[#157] Scrub PII"),("mini/"+self.tab,"developer-157")])
        self.assertEqual([call.args[0][2] for call in run.call_args_list[1:]],["space.rename","tab.rename"])

    def test_correct_names_are_left_alone_and_a_closed_window_changes_nothing(self):
        space=dict(id=self.space,name="[#157] Scrub PII",tabs=[dict(id=self.tab,name="developer-157")])
        run=Mock(return_value=listing(space))
        self.assertEqual(reconcile(PROJECT,run=run,learn=Mock(),owns=lambda:True),[])
        self.assertEqual(run.call_count,1)
        # While the installed helper still writes the title, the session is left to it and only the tab is named.
        learn=Mock()
        held=dict(id=self.space,name="glory #157",tabs=[dict(id=self.tab,name="task-aaaa")])
        self.assertEqual(reconcile(PROJECT,run=Mock(return_value=listing(held)),learn=learn,owns=lambda:False),
                         [(self.tab,"developer-157")])
        learn.assert_not_called()
        self.assertEqual(reconcile(PROJECT,run=Mock(side_effect=FileNotFoundError("herdr-app")),learn=Mock(),owns=lambda:True),[])

    def test_a_failed_rename_does_not_stop_the_other_sessions(self):
        second=labels(helper("t1","n","/repo","d"*64,["w"],project=PROJECT,issue=160,role="qa-analyst"))
        spaces=[dict(id=self.space,name="x",tabs=[]),
                dict(id=second["herdr.space"],name="[#160]",tabs=[dict(id=second["herdr.tab"],name="task-dddd")])]
        def run(argv,**options):
            if argv[1]=="ls":
                return listing(*spaces)
            if argv[2]=="space.rename":
                raise OSError("window")
            return Mock()
        self.assertEqual(reconcile(PROJECT,run=run,learn=Mock(),owns=lambda:True),[(second["herdr.tab"],"qa-analyst-160")])


class TitleOwnerTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home=Path(scratch.name)
        self.helper=self.home/"director/bin/director-automation"
        self.helper.parent.mkdir(parents=True)
        self.switch=self.home/"session-title-interim"
        self.env=dict(HERDR_APP_HOME=str(self.home))

    def owns(self):
        return tab_names.owns_session_title(env=self.env,switch=self.switch)

    def test_an_old_helper_leaves_the_choice_to_the_machine_switch_and_naming_is_the_default(self):
        self.helper.write_text("def name_issue_tabs(windows): pass\n")
        self.assertTrue(self.owns())
        self.switch.write_text("on\n")
        self.assertTrue(self.owns())
        self.switch.write_text(" OFF\n")
        self.assertFalse(self.owns())

    def test_a_helper_that_leaves_the_title_alone_ends_the_switch(self):
        self.switch.write_text("off")
        self.helper.write_text("x = 1\n"+tab_names.MARKER+"\n")
        self.assertTrue(self.owns())

    def test_a_machine_without_the_helper_has_no_second_writer(self):
        self.switch.write_text("off")
        self.assertTrue(self.owns())
        self.helper.mkdir()
        self.assertFalse(self.owns())


class TabNamesServiceTests(unittest.TestCase):
    def test_a_pass_runs_off_the_serving_loop_at_most_once_an_interval_and_never_raises(self):
        now=[100.0]
        seen=[]
        def work(project):
            seen.append(project)
            raise RuntimeError("window")
        service=TabNames(dict(project=PROJECT),clock=lambda:now[0],work=work)
        service.poll()
        service.thread.join(5)
        service.poll()
        self.assertEqual(seen,[PROJECT])
        now[0]+=tab_names.INTERVAL
        service.poll()
        service.thread.join(5)
        self.assertEqual(seen,[PROJECT,PROJECT])


if __name__=="__main__":
    unittest.main()
