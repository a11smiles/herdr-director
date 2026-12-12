"""Use the same disposable broker fixture as the project's normal plan-review tests."""
from pathlib import Path
import runpy


_source = Path(__file__).resolve().parents[2] / "integration/multipli/.process/scripts/tests/review_account.py"
_fixture = runpy.run_path(str(_source))
account_command = _fixture["account_command"]
account_interpreter = _fixture["account_interpreter"]
connect_fixture = _fixture["connect_fixture"]
