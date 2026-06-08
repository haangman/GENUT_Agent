"""워커 루프.

각 워커 프로세스(=컨테이너=슬롯)는 고정된 ``slot_index`` 를 가지며, idle 일 때만 Job 큐에서
Job 하나를 꺼내 GENUT를 실행한다. 워커당 동시 Job = 정확히 1이므로 동시 GENUT 실행은
슬롯(=워커=LLM API) 수를 넘지 않는다.
"""

from __future__ import annotations

import asyncio
import contextlib

from app.config import Settings, get_settings
from app.genut_adapter import GenutAdapter
from app.state import GenutState
from app.store import TestStore


class WorkerRunner:
    def __init__(self, settings: Settings, state: GenutState, store: TestStore) -> None:
        self.settings = settings
        self.state = state
        self.store = store
        self.slot = settings.slot_index
        self.adapter = GenutAdapter(settings=settings, slot_index=self.slot)
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def run_forever(self) -> None:
        while not self._stop.is_set():
            job_id = await self.state.pop_job(timeout=5)
            if job_id is None:
                continue
            await self._handle(job_id)

    async def _handle(self, job_id: str) -> None:
        job = await self.state.get_job(job_id)
        if job is None or job.get("status") == "canceled":
            return
        product_id = job["product_id"]
        ttl = self.settings.lease_ttl_sec

        attempts = await self.state.claim(job_id, self.slot, ttl)
        payload = await self.state.get_payload(job_id)
        await self.state.set_progress(job_id, f"running (attempt {attempts}, slot {self.slot})")

        hb = asyncio.create_task(self._heartbeat(job_id, ttl))
        try:
            result = await self.adapter.run(job_id, payload)
        except Exception as e:  # noqa: BLE001 - 어떤 실행 오류든 Job 실패로 기록
            await self._cancel_heartbeat(hb)
            await self.state.fail(job_id, self.slot, product_id, f"어댑터 예외: {e}")
            return
        await self._cancel_heartbeat(hb)

        # 처리 중 취소되었으면 결과를 반영하지 않는다.
        latest = await self.state.get_job(job_id)
        if latest and latest.get("status") == "canceled":
            return

        if not result.ok:
            await self.state.fail(
                job_id, self.slot, product_id, result.error or "GENUT 실패"
            )
            return

        # 산출물을 공통 저장소로 publish 하고 매니페스트 기록.
        await self.state.clear_manifest(job_id)
        published = await self.store.publish_dir(product_id, result.output_dir)
        for p in published:
            await self.state.add_manifest_entry(
                job_id,
                {
                    "relpath": p.relpath,
                    "store_path": p.store_path,
                    "change": p.change.value,
                    "size": p.size,
                    "download_url": f"/jobs/{job_id}/files/{p.relpath}",
                },
            )
        await self.state.set_progress(job_id, f"{len(published)} file(s) published")
        await self.state.finish(job_id, self.slot, product_id)

    async def _heartbeat(self, job_id: str, ttl: int) -> None:
        interval = max(1, ttl // 3)
        try:
            while True:
                await asyncio.sleep(interval)
                await self.state.heartbeat(self.slot, job_id, ttl)
        except asyncio.CancelledError:
            pass

    @staticmethod
    async def _cancel_heartbeat(task: asyncio.Task) -> None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _amain() -> None:
    settings = get_settings()
    state = GenutState.from_url(settings.redis_url)
    store = TestStore(settings.store_root)
    runner = WorkerRunner(settings, state, store)
    print(f"[worker] slot={settings.slot_index} 시작, redis={settings.redis_url}")
    try:
        await runner.run_forever()
    finally:
        await state.close()


if __name__ == "__main__":
    asyncio.run(_amain())
