"""Process coordination and atomic file replacement on the local POSIX host."""

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile


class WorkflowBusy(Exception):
    pass


@contextmanager
def exclusive_run(database: Path):
    path = database.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the inode after release so every contender locks the same file.
    with path.with_name(path.name + "-workflow.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorkflowBusy("Another CareerPilot workflow is active for this database.") from exc
        yield


def write_reports(directory: Path, day: str, json_body: str, markdown_body: str) -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    files = []
    for extension, body in (("json", json_body), ("md", markdown_body)):
        target = directory / f"daily-{day}.{extension}"
        temp = NamedTemporaryFile(dir=directory, delete=False)
        try:
            with temp:
                temp.write(body.encode("utf-8"))
            os.replace(temp.name, target)
        finally:
            Path(temp.name).unlink(missing_ok=True)
        files.append(str(target))
    return files
