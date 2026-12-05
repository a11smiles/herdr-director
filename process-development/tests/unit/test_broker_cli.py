import json
from pathlib import Path
import subprocess
import tempfile
import unittest

BIN=Path(__file__).resolve().parents[2]/"kit/bin/process-broker"


class BrokerCliTests(unittest.TestCase):
    def test_real_cli_empty_store_and_config_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);remote=root/"journal.git";subprocess.run(["git","init","--bare","-q",remote],check=True)
            cfg=root/"config";trust=root/"trust";trust.touch()
            cfg.write_text(json.dumps({"allowedSigners":str(trust),"cache":str(root/"cache"),"remote":str(remote),
                                       "project":"example","witness":str(root/"witness"),"targets":{}}))
            cfg.chmod(0o600)
            result=subprocess.run([BIN,"state","--config",cfg],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads(result.stdout),{"revision":None,"state":None})
            cfg.chmod(0o644)
            self.assertEqual(subprocess.run([BIN,"state","--config",cfg],capture_output=True).returncode,3)
    def test_unknown_cli_operation_is_refused(self):
        self.assertEqual(subprocess.run([BIN,"run-anything"],capture_output=True).returncode,2)
