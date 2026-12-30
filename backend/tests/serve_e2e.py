"""Run the browser-test API with its own disposable job database."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn


if __name__ == "__main__":
    with TemporaryDirectory(prefix="careerpilot-e2e-") as directory:
        os.environ["CAREERPILOT_DB_PATH"] = str(Path(directory) / "jobs.sqlite3")
        uvicorn.run("backend.app.main:app", host="127.0.0.1", port=18000)
