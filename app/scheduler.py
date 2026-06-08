"""스케줄러 보조 로직 — lease 만료(크래시) 감시 및 재큐.

워커가 죽으면 heartbeat가 끊겨 슬롯 lease가 TTL 만료된다. reaper 루프가 이를 감지해
재시도 횟수가 남았으면 Job을 다시 큐에 넣고, 소진되었으면 실패 처리한다.
GENUT의 생성은 create/update 멱등이므로 재실행이 안전하다.
"""

from __future__ import annotations

import asyncio

from app.config import Settings
from app.state import GenutState


async def reaper_loop(state: GenutState, settings: Settings, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await reap_once(state, settings)
        except Exception as e:  # noqa: BLE001 - reaper는 죽지 않고 계속 돈다
            print(f"[reaper] 오류: {e}")
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.reaper_interval_sec)
        except asyncio.TimeoutError:
            pass


async def reap_once(state: GenutState, settings: Settings) -> int:
    """만료된 Job을 처리하고 처리한 개수를 반환."""
    expired = await state.find_expired_jobs()
    for job in expired:
        job_id = job["job_id"]
        product_id = job["product_id"]
        attempts = int(job.get("attempts") or "0")
        slot = int(job["slot"]) if job.get("slot") not in (None, "") else 0
        if attempts < settings.max_attempts:
            await state.requeue(job_id)
            print(f"[reaper] job={job_id} lease 만료 → 재큐 (attempt {attempts})")
        else:
            await state.fail(
                job_id, slot, product_id,
                f"lease 만료 + 재시도 소진(attempts={attempts})",
            )
            print(f"[reaper] job={job_id} 재시도 소진 → 실패")
    return len(expired)
