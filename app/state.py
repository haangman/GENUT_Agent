"""redis 기반 상태/큐 계층.

키 모델
-------
- ``genut:queue:jobs``            FIFO Job 큐 (LPUSH 적재 / BRPOP 소비)
- ``genut:job:{job_id}``          Job 해시 (status, product_id, attempts, slot, payload ...)
- ``genut:job:{job_id}:manifest`` 생성 파일 매니페스트 (JSON 항목 리스트)
- ``genut:lease:slot:{i}``        슬롯 lease. 값=job_id, TTL=lease_ttl. busy 표시 + 크래시 감지
- ``genut:lock:product:{pid}``    프로덕트 중복 Job 가드. 값=job_id
- ``genut:running``               현재 실행 중인 job_id 집합 (reaper 스캔 대상)

동시성 한도는 "워커 수 = 슬롯 수"라는 물리적 사실로 보장되며, 워커는 idle 일 때만
``BRPOP`` 으로 다음 Job을 가져간다(pull 기반 경쟁 소비).
"""

from __future__ import annotations

import json
from typing import Any

import redis.asyncio as aioredis

_PREFIX = "genut"
QUEUE_KEY = f"{_PREFIX}:queue:jobs"
RUNNING_KEY = f"{_PREFIX}:running"


def _job_key(job_id: str) -> str:
    return f"{_PREFIX}:job:{job_id}"


def _manifest_key(job_id: str) -> str:
    return f"{_PREFIX}:job:{job_id}:manifest"


def _lease_key(slot: int) -> str:
    return f"{_PREFIX}:lease:slot:{slot}"


def _product_lock_key(product_id: str) -> str:
    return f"{_PREFIX}:lock:product:{product_id}"


class GenutState:
    """redis 연결을 감싼 상태/큐 연산 모음. 모든 메서드는 async."""

    def __init__(self, redis: aioredis.Redis) -> None:
        self.r = redis

    @classmethod
    def from_url(cls, url: str) -> "GenutState":
        return cls(aioredis.from_url(url, decode_responses=True))

    async def close(self) -> None:
        await self.r.aclose()

    # ------------------------------------------------------------------ 접수
    async def try_acquire_product_lock(self, product_id: str, job_id: str) -> str | None:
        """프로덕트 in-flight 가드. 새로 획득하면 None, 이미 점유 중이면 기존 job_id 반환."""
        ok = await self.r.set(_product_lock_key(product_id), job_id, nx=True)
        if ok:
            return None
        return await self.r.get(_product_lock_key(product_id))

    async def release_product_lock(self, product_id: str) -> None:
        await self.r.delete(_product_lock_key(product_id))

    async def create_job(self, job_id: str, product_id: str, payload: dict[str, Any]) -> None:
        await self.r.hset(
            _job_key(job_id),
            mapping={
                "job_id": job_id,
                "product_id": product_id,
                "status": "queued",
                "attempts": "0",
                "progress": "",
                "error": "",
                "slot": "",
                "payload": json.dumps(payload, ensure_ascii=False),
            },
        )

    async def enqueue(self, job_id: str) -> None:
        await self.r.lpush(QUEUE_KEY, job_id)

    async def queued_count(self) -> int:
        return await self.r.llen(QUEUE_KEY)

    # ------------------------------------------------------------------ 소비
    async def pop_job(self, timeout: int = 5) -> str | None:
        """idle 워커가 다음 Job을 블로킹 pop. 타임아웃 시 None."""
        res = await self.r.brpop([QUEUE_KEY], timeout=timeout)
        if res is None:
            return None
        _, job_id = res
        return job_id

    async def claim(self, job_id: str, slot: int, lease_ttl: int) -> int:
        """Job을 슬롯에 점유시킨다. 증가된 attempts 값을 반환."""
        attempts = await self.r.hincrby(_job_key(job_id), "attempts", 1)
        await self.r.hset(
            _job_key(job_id),
            mapping={"status": "running", "slot": str(slot), "error": ""},
        )
        await self.r.sadd(RUNNING_KEY, job_id)
        await self.r.set(_lease_key(slot), job_id, ex=lease_ttl)
        return attempts

    async def heartbeat(self, slot: int, job_id: str, lease_ttl: int) -> None:
        """처리 중 lease TTL 갱신(busy 유지)."""
        await self.r.set(_lease_key(slot), job_id, ex=lease_ttl)

    async def set_progress(self, job_id: str, progress: str) -> None:
        await self.r.hset(_job_key(job_id), "progress", progress)

    async def finish(self, job_id: str, slot: int, product_id: str) -> None:
        await self.r.hset(_job_key(job_id), mapping={"status": "done", "progress": "completed"})
        await self._clear_running(job_id, slot)
        await self.release_product_lock(product_id)

    async def fail(self, job_id: str, slot: int, product_id: str, error: str) -> None:
        await self.r.hset(_job_key(job_id), mapping={"status": "failed", "error": error})
        await self._clear_running(job_id, slot)
        await self.release_product_lock(product_id)

    async def cancel(self, job_id: str) -> bool:
        """대기/실행 중 Job 취소. 취소 가능하면 True."""
        job = await self.get_job(job_id)
        if job is None:
            return False
        status = job.get("status")
        if status in ("done", "failed", "canceled"):
            return False
        await self.r.hset(_job_key(job_id), "status", "canceled")
        slot = job.get("slot")
        if slot not in (None, ""):
            await self._clear_running(job_id, int(slot))
        await self.r.lrem(QUEUE_KEY, 0, job_id)
        await self.release_product_lock(job["product_id"])
        return True

    async def _clear_running(self, job_id: str, slot: int) -> None:
        await self.r.srem(RUNNING_KEY, job_id)
        # 이 슬롯의 lease가 여전히 이 job을 가리킬 때만 해제(다른 job이 점유했을 수 있음).
        if await self.r.get(_lease_key(slot)) == job_id:
            await self.r.delete(_lease_key(slot))

    # ------------------------------------------------------------------ 조회
    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        data = await self.r.hgetall(_job_key(job_id))
        return data or None

    async def get_payload(self, job_id: str) -> dict[str, Any]:
        job = await self.get_job(job_id)
        if not job:
            return {}
        return json.loads(job.get("payload") or "{}")

    # ------------------------------------------------------------------ 매니페스트
    async def add_manifest_entry(self, job_id: str, entry: dict[str, Any]) -> None:
        await self.r.rpush(_manifest_key(job_id), json.dumps(entry, ensure_ascii=False))

    async def clear_manifest(self, job_id: str) -> None:
        await self.r.delete(_manifest_key(job_id))

    async def manifest_count(self, job_id: str) -> int:
        return await self.r.llen(_manifest_key(job_id))

    async def manifest_page(self, job_id: str, page: int, size: int) -> list[dict[str, Any]]:
        start = (page - 1) * size
        end = start + size - 1
        rows = await self.r.lrange(_manifest_key(job_id), start, end)
        return [json.loads(r) for r in rows]

    # ------------------------------------------------------------------ 헬스 / reaper
    async def slot_states(self, slot_count: int) -> list[tuple[int, str | None]]:
        """슬롯별 (slot, job_id|None). job_id가 있으면 busy."""
        out: list[tuple[int, str | None]] = []
        for i in range(slot_count):
            out.append((i, await self.r.get(_lease_key(i))))
        return out

    async def find_expired_jobs(self) -> list[dict[str, Any]]:
        """running 집합 중 lease가 사라진(크래시) Job 목록을 반환."""
        expired: list[dict[str, Any]] = []
        for job_id in await self.r.smembers(RUNNING_KEY):
            job = await self.get_job(job_id)
            if not job or job.get("status") != "running":
                await self.r.srem(RUNNING_KEY, job_id)
                continue
            slot = job.get("slot")
            if slot in (None, ""):
                continue
            lease = await self.r.get(_lease_key(int(slot)))
            if lease != job_id:  # lease 만료 또는 타 job이 슬롯 점유
                expired.append(job)
        return expired

    async def requeue(self, job_id: str) -> None:
        await self.r.srem(RUNNING_KEY, job_id)
        await self.r.hset(_job_key(job_id), mapping={"status": "queued", "slot": ""})
        await self.r.rpush(QUEUE_KEY, job_id)  # 머리쪽(다음 차례)으로 재투입
