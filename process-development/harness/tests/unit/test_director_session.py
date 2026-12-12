import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class DirectorSessionTests(unittest.TestCase):
    def test_background_receipt_keeps_top_level_labels_and_literal_program_arguments(self):
        helper = Path(__file__).resolve().parents[2]/"integration/herdr-director/director/bin/director-session"
        with tempfile.TemporaryDirectory() as temp:
            hc = Path(temp)/"hc"
            hc.write_text("#!/usr/bin/env python3\nimport sys,json\n"
                          "print('--outlive-parent --name' if '--help' in sys.argv else json.dumps(sys.argv[1:]))\n")
            hc.chmod(0o755)
            args = json.loads(subprocess.check_output([helper,"--cwd","/some project","--name","alpha",
                "--","codex","an argument"], env=dict(os.environ,PATH=temp+":"+os.environ["PATH"]),text=True))
            self.assertEqual(args[:3],["run","--bg","--json"])
            self.assertIn("--outlive-parent",args)
            self.assertEqual(args[args.index("--cwd")+1],"/some project")
            self.assertEqual(args[-3:],["--","codex","an argument"])
            labels = [args[i+1] for i,x in enumerate(args) if x=="--label"]
            self.assertEqual([label.split("=")[0] for label in labels],["herdr.space","herdr.tab"])
            self.assertEqual(labels[0].split("=")[1],labels[1].split("=")[1])
