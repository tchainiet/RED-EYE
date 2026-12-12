import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from database.database import Database  # noqa: E402


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "test.db", backup_dir=tmp_path / "backups")
    d.connect()
    d.migrate()
    yield d
    d.close()
