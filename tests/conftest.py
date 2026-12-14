import shutil
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def pytest_configure(config: pytest.Config) -> None:
    """Keep pytest temporary directories inside the workspace so MiKTeX/sandboxed tools can write."""
    if not config.option.basetemp:
        config.option.basetemp = str(PROJECT_ROOT / ".pytest_cache" / "tmp")


@pytest.fixture
def tmp_db(tmp_path: Path) -> Path:
    """Create and initialize an isolated SQLite jobs database inside tmp_path."""
    from resume_agent.core import db

    db_path = tmp_path / "jobs.db"
    db.init_db(db_path)
    return db_path


@pytest.fixture
def tmp_workspace(tmp_path: Path) -> dict[str, Any]:
    """Create an isolated workspace with config templates, resume bank, and initialized DB."""
    from resume_agent.core import db

    db_path = tmp_path / "data" / "jobs.db"
    csv_path = tmp_path / "tailored_resumes" / "batch_summary.csv"
    tailored_dir = tmp_path / "tailored_resumes"
    queue_dir = tmp_path / "queue"
    digest_dir = tmp_path / "data" / "digests"
    backup_dir = tmp_path / "data" / "backups"
    user_dir = tmp_path / "user_data"
    cfg_dir = user_dir / "config"
    bank_dir = user_dir / "resume_bank"
    tailored_dir.mkdir(parents=True, exist_ok=True)
    cfg_dir.mkdir(parents=True, exist_ok=True)

    shutil.copytree(PROJECT_ROOT / "templates" / "resume_bank", bank_dir)
    for name in ("profile", "filters", "sources", "settings"):
        shutil.copy2(
            PROJECT_ROOT / "templates" / "config" / f"{name}.example.yaml",
            cfg_dir / f"{name}.yaml",
        )
    (user_dir / "jobs.txt").write_text("", encoding="utf-8")

    # Configure lockfile/digests/backups inside tmp_path so tests never touch repo data/.
    settings_data = yaml.safe_load((cfg_dir / "settings.yaml").read_text(encoding="utf-8"))
    settings_data["pipeline"]["lockfile_path"] = str(tmp_path / "data" / "pipeline.lock")
    settings_data["pipeline"]["digest_dir"] = str(digest_dir)
    settings_data["maintenance"]["backup_dir"] = str(backup_dir)
    (cfg_dir / "settings.yaml").write_text(
        yaml.safe_dump(settings_data, sort_keys=False),
        encoding="utf-8",
    )

    db.init_db(db_path)
    return {
        "root": tmp_path,
        "db_path": db_path,
        "csv_path": csv_path,
        "tailored_dir": tailored_dir,
        "queue_dir": queue_dir,
        "digest_dir": digest_dir,
        "backup_dir": backup_dir,
        "user_dir": user_dir,
        "settings_path": cfg_dir / "settings.yaml",
        "profile_path": cfg_dir / "profile.yaml",
        "filters_path": cfg_dir / "filters.yaml",
        "sources_path": cfg_dir / "sources.yaml",
        "bank_dir": bank_dir,
    }


@pytest.fixture
def dashboard_client(tmp_path: Path, tmp_db: Path) -> TestClient:
    """Create a FastAPI TestClient wired to an isolated tmp_db and tmp_path project root."""
    from resume_agent.ops import dashboard

    app = dashboard.create_app(db_path=tmp_db, project_root=tmp_path)
    return TestClient(app)
