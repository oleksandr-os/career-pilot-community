import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, HttpUrl, StringConstraints, field_validator


JobText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class JobInput(BaseModel):
    title: JobText
    company: JobText
    source_url: HttpUrl

    @field_validator("source_url")
    @classmethod
    def reject_credentials(cls, url: HttpUrl) -> HttpUrl:
        if url.username is not None or url.password is not None:
            raise ValueError("Use a source URL without embedded credentials")
        return url


class Job(JobInput):
    id: int


class JobStore:
    def __init__(self, path: Path):
        self.path = path

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    company TEXT NOT NULL,
                    source_url TEXT NOT NULL UNIQUE
                )
            """)

    def save(self, job: JobInput) -> Job | None:
        saved = self.save_many([job])
        return saved[0] if saved else None

    def save_many(self, jobs: list[JobInput]) -> list[Job]:
        saved = []
        with closing(sqlite3.connect(self.path)) as db, db:
            for job in jobs:
                cursor = db.execute("""
                    INSERT INTO jobs (title, company, source_url) VALUES (?, ?, ?)
                    ON CONFLICT (source_url) DO NOTHING
                """, (job.title, job.company, str(job.source_url)))
                if cursor.rowcount:
                    saved.append(Job(id=cursor.lastrowid, **job.model_dump()))
        return saved

    def list_jobs(self) -> list[Job]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT id, title, company, source_url FROM jobs ORDER BY id DESC")
            return [Job(**row) for row in rows]


class ImportReport(BaseModel):
    total_discovered: int
    duplicates_removed: int
    jobs_saved: int
    saved_jobs: list[Job]


def import_jobs(store: JobStore, postings: list[JobInput]) -> ImportReport:
    saved = store.save_many(postings)
    return ImportReport(
        total_discovered=len(postings),
        duplicates_removed=len(postings) - len(saved),
        jobs_saved=len(saved),
        saved_jobs=saved,
    )
