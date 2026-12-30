import os
from pathlib import Path


PRIVATE_DIR = Path(__file__).resolve().parents[2] / "private"


def database_path() -> Path:
    default = PRIVATE_DIR / "career-pilot.sqlite3"
    return Path(os.environ.get("CAREERPILOT_DB_PATH", default))
