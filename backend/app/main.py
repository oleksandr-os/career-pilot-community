from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .config import database_path
from .jobs import Job, JobInput, JobStore


class Health(BaseModel):
    status: Literal["ok"]


def create_app(db_path: Path) -> FastAPI:
    store = JobStore(db_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store.initialize()
        yield

    api = FastAPI(title="CareerPilot", version="0.2.0", lifespan=lifespan)

    @api.get("/api/health")
    def health() -> Health:
        return Health(status="ok")

    @api.post("/api/jobs", status_code=201, responses={409: {"description": "Source URL already saved"}})
    def save_job(job: JobInput) -> Job:
        saved = store.save(job)
        if saved is None:
            raise HTTPException(status_code=409, detail="A job with this source URL is already saved.")
        return saved

    @api.get("/api/jobs")
    def list_jobs() -> list[Job]:
        return store.list_jobs()

    return api


app = create_app(database_path())
