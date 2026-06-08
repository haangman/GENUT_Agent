from __future__ import annotations

import pytest

from app.store import TestStore
from app.worker import WorkerRunner


@pytest.mark.asyncio
async def test_worker_generates_and_publishes(fake_state, settings, tmp_path):
    store = TestStore(settings.store_root)
    runner = WorkerRunner(settings, fake_state, store)

    src = tmp_path / "AAA.cpp"
    src.write_text("int foo(){return 0;}")
    payload = {"product_id": "prodA", "sources": [str(src)],
               "compile_commands_path": str(tmp_path / "compile_commands.json")}

    await fake_state.create_job("j1", "prodA", payload)
    await fake_state.try_acquire_product_lock("prodA", "j1")
    await runner._handle("j1")

    job = await fake_state.get_job("j1")
    assert job["status"] == "done"

    # fake_genut 기본 함수 foo,bar → 2개 파일 생성/publish.
    count = await fake_state.manifest_count("j1")
    assert count == 2
    rels = {e["relpath"] for e in await fake_state.manifest_page("j1", 1, 100)}
    assert rels == {"prodA/AAA/foo_Test.cpp", "prodA/AAA/bar_Test.cpp"}
    assert all(e["change"] == "created" for e in await fake_state.manifest_page("j1", 1, 100))


@pytest.mark.asyncio
async def test_worker_rerun_marks_updated(fake_state, settings, tmp_path):
    store = TestStore(settings.store_root)
    runner = WorkerRunner(settings, fake_state, store)
    src = tmp_path / "AAA.cpp"
    src.write_text("int foo(){return 0;}")
    payload = {"product_id": "prodA", "sources": [str(src)], "compile_commands_path": "x"}

    await fake_state.create_job("j1", "prodA", payload)
    await runner._handle("j1")
    # 같은 프로덕트 재실행 → updated.
    await fake_state.create_job("j2", "prodA", payload)
    await runner._handle("j2")
    entries = await fake_state.manifest_page("j2", 1, 100)
    assert entries and all(e["change"] == "updated" for e in entries)


@pytest.mark.asyncio
async def test_worker_marks_failed_on_genut_error(fake_state, settings, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_GENUT_FAIL", "1")
    store = TestStore(settings.store_root)
    runner = WorkerRunner(settings, fake_state, store)
    src = tmp_path / "AAA.cpp"
    src.write_text("x")
    payload = {"product_id": "prodA", "sources": [str(src)], "compile_commands_path": "x"}

    await fake_state.create_job("j1", "prodA", payload)
    await runner._handle("j1")
    job = await fake_state.get_job("j1")
    assert job["status"] == "failed"
    assert "종료코드" in (job["error"] or "")
