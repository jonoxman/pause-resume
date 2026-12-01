import sys
from pathlib import Path
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def pytest_configure(config: pytest.Config) -> None:
    """Keep pytest temporary directories inside the workspace so MiKTeX/sandboxed tools can write."""
    if not config.option.basetemp:
        config.option.basetemp = str(PROJECT_ROOT / ".pytest_cache" / "tmp")
