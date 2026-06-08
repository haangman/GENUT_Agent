from __future__ import annotations

import pytest

from app.config import Settings
from app.scheduler import reap_once


@pytest.mark.asyncio
async def test_product_lock_dedup(fake_state):
    s = fake_state
    assert await s.try_acquire_product_lock("prodA", "job1") is None
    # 같은 프로덕트의 두 번째 시도는 기존 job_id 반환(중복 차단).
    assert await s.try_acquire_product_lock("prodA", "job2") == "job1"
    await s.release_product_lock("prodA")
    assert await s.try_acquire_product_lock("prodA", "job3") is None


@pytest.mark.asyncio
async def test_fifo_queue_single_consumer(fake_state):
    s = fake_state
    await s.create_job("j1", "p1", {})
    await s.create_job("j2", "p2", {})
    await s.enqueue("j1")
    await s.enqueue("j2")
    assert await s.queued_count() == 2
    # FIFO: 먼저 넣은 j1 먼저.
    assert await s.pop_job(timeout=1) == "j1"
    assert await s.pop_job(timeout=1) == "j2"
    # 비면 한 소비자만 가져가고 나머지는 None.
    assert await s.pop_job(timeout=1) is None


@pytest.mark.asyncio
async def test_claim_finish_lease_lifecycle(fake_state):
    s = fake_state
    await s.create_job("j1", "p1", {})
    await s.try_acquire_product_lock("p1", "j1")
    attempts = await s.claim("j1", slot=0, lease_ttl=30)
    assert attempts == 1
    slots = await s.slot_states(2)
    assert slots[0] == (0, "j1") and slots[1] == (1, None)

    await s.finish("j1", slot=0, product_id="p1")
    job = await s.get_job("j1")
    assert job["status"] == "done"
    # lease/락 해제 → 같은 프로덕트 재요청 가능.
    assert await s.try_acquire_product_lock("p1", "jX") is None


@pytest.mark.asyncio
async def test_reaper_requeues_expired_then_fails(fake_state):
    s = fake_state
    settings = Settings(max_attempts=2)
    await s.create_job("j1", "p1", {})
    await s.try_acquire_product_lock("p1", "j1")

    # attempt 1: claim 후 lease를 강제로 만료시킨다.
    await s.claim("j1", slot=0, lease_ttl=30)
    await s.r.delete("genut:lease:slot:0")
    reaped = await reap_once(s, settings)
    assert reaped == 1
    assert (await s.get_job("j1"))["status"] == "queued"
    assert await s.pop_job(timeout=1) == "j1"  # 재큐됨

    # attempt 2: 다시 만료 → 재시도 소진 → 실패.
    await s.claim("j1", slot=0, lease_ttl=30)
    await s.r.delete("genut:lease:slot:0")
    await reap_once(s, settings)
    job = await s.get_job("j1")
    assert job["status"] == "failed"
    # 실패 시 프로덕트 락 해제.
    assert await s.try_acquire_product_lock("p1", "jY") is None


@pytest.mark.asyncio
async def test_cancel_queued_job(fake_state):
    s = fake_state
    await s.create_job("j1", "p1", {})
    await s.try_acquire_product_lock("p1", "j1")
    await s.enqueue("j1")
    assert await s.cancel("j1") is True
    assert (await s.get_job("j1"))["status"] == "canceled"
    assert await s.queued_count() == 0
