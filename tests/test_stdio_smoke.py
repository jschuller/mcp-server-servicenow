"""scripts/stdio_smoke.py: what counts as a refused write."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "stdio_smoke.py"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Access denied (403). The user may lack permissions", True),
        ("Authentication failed (401). Check", True),
        ("Not found (404). There is no such record, or an ACL hides it", False),
        ("Request timed out", False),
    ],
)
def test_a_404_is_not_a_refused_write(text: str, expected: bool) -> None:
    spec = importlib.util.spec_from_file_location("stdio_smoke", SCRIPT)
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    assert smoke.refused(Exception(text)) is expected
