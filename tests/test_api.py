from __future__ import annotations

import httpx
import pytest

from app.main import create_app
from app.store import TestStore
from app.worker import WorkerRunner


@pytest.fixture
def app(fake_state, settings):
    application = create_app()
    application.state.genut_state = fake_state
    application.state.store = TestStore(settings.store_root)
    application.state.settings = settings
    return application


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_generate_then_dedup(client):
    body = {"product_id": "prodA", "compile_commands_path": "cc.json", "source": "AAA.cpp"}
    r1 = await client.post("/generate", json=body)
    assert r1.status_code == 202
    job_id = r1.json()["job_id"]
    assert r1.json()["status"] == "queued"

    # in-flight 중 같은 프로덕트 재요청 → 200 + 기존 job_id + deduplicated.
    r2 = await client.post("/generate", json=body)
    assert r2.status_code == 200
    assert r2.json()["deduplicated"] is True
    assert r2.json()["job_id"] == job_id


@pytest.mark.asyncio
async def test_generate_validation_error(client):
    # source/sources/source_list_path 모두 없음 → 422.
    r = await client.post("/generate", json={"product_id": "p", "compile_commands_path": "x"})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_job_not_found(client):
    assert (await client.get("/jobs/nope")).status_code == 404


@pytest.mark.asyncio
async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200
    data = r.json()
    assert data["slot_count"] == 2
    assert len(data["slots"]) == 2
    assert all(not s["busy"] for s in data["slots"])


@pytest.mark.asyncio
async def test_full_lifecycle_with_worker(client, app, tmp_path):
    state = app.state.genut_state
    settings = app.state.settings
    store = app.state.store

    src = tmp_path / "AAA.cpp"
    src.write_text("int foo(){return 0;}")
    body = {"product_id": "prodA", "compile_commands_path": "cc.json", "sources": [str(src)]}
    job_id = (await client.post("/generate", json=body)).json()["job_id"]

    # 워커가 Job 처리(실제로는 별도 컨테이너).
    runner = WorkerRunner(settings, state, store)
    popped = await state.pop_job(timeout=1)
    assert popped == job_id
    await runner._handle(job_id)

    job = (await client.get(f"/jobs/{job_id}")).json()
    assert job["status"] == "done"
    assert job["manifest_count"] == 2

    manifest = (await client.get(f"/jobs/{job_id}/manifest")).json()
    assert manifest["total"] == 2
    rel = manifest["items"][0]["relpath"]

    # 단일 파일 다운로드.
    fr = await client.get(f"/jobs/{job_id}/files/{rel}")
    assert fr.status_code == 200
    assert b"GENERATED" in fr.content

    # zip 다운로드.
    zr = await client.get(f"/jobs/{job_id}/files")
    assert zr.status_code == 200
    assert zr.headers["content-type"] == "application/zip"
    assert len(zr.content) > 0
