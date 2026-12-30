import asyncio
from contextlib import asynccontextmanager

import httpx
import pytest

from backend.app.main import create_app


POSTING = {
    "title": "Senior QA Engineer",
    "company": "Example Labs",
    "source_url": "https://jobs.example.test/postings?id=24",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@asynccontextmanager
async def running_client(path):
    app = create_app(path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client


@pytest.mark.anyio
async def test_saved_jobs_survive_restart_and_duplicate_attempt(tmp_path):
    path = tmp_path / "store.sqlite3"
    async with running_client(path) as client:
        assert (await client.get("/api/jobs")).json() == []
        first = await client.post("/api/jobs", json=POSTING)
        second = await client.post("/api/jobs", json={**POSTING, "source_url": POSTING["source_url"] + "0"})
        assert first.status_code == second.status_code == 201
        assert first.json() == {**POSTING, "id": first.json()["id"]}
        assert second.json()["id"] != first.json()["id"]

    async with running_client(path) as restarted:
        duplicate = {**POSTING, "title": "Changed title", "source_url": "https://JOBS.EXAMPLE.TEST:443/postings?id=24"}
        assert (await restarted.post("/api/jobs", json=duplicate)).status_code == 409
        listing = await restarted.get("/api/jobs")
        assert listing.status_code == 200
        assert listing.json() == [second.json(), first.json()]


@pytest.mark.anyio
async def test_concurrent_duplicate_requests(tmp_path):
    async with running_client(tmp_path / "jobs.sqlite3") as client:
        responses = await asyncio.gather(*(client.post("/api/jobs", json=POSTING) for _ in range(4)))
        assert sorted(response.status_code for response in responses) == [201, 409, 409, 409]
        assert len((await client.get("/api/jobs")).json()) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("change", [
    {"title": "   "}, {"company": ""}, {"source_url": "relative/path"},
    {"source_url": "ftp://example.test/posting"}, {"source_url": "https://user:pass@example.test/"},
])
async def test_invalid_job_is_rejected(tmp_path, change):
    async with running_client(tmp_path / "jobs.sqlite3") as client:
        response = await client.post("/api/jobs", json={**POSTING, **change})
        assert response.status_code == 422
        assert (await client.get("/api/jobs")).json() == []
