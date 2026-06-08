"""FastAPI 앱 — 요청 접수, 상태/매니페스트 조회, 결과 다운로드, 헬스.

api 컨테이너는 요청을 받아 Job을 큐에 넣고(워커는 별도 컨테이너), 크래시 복구용 reaper
루프를 함께 돌린다. 실제 GENUT 실행은 워커 컨테이너가 담당한다.
"""

from __future__ import annotations

import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import router
from app.config import get_settings
from app.scheduler import reaper_loop
from app.state import GenutState
from app.store import TestStore


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    state = GenutState.from_url(settings.redis_url)
    store = TestStore(settings.store_root)

    app.state.settings = settings
    app.state.genut_state = state
    app.state.store = store

    stop = asyncio.Event()
    reaper = asyncio.create_task(reaper_loop(state, settings, stop))
    try:
        yield
    finally:
        stop.set()
        reaper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reaper
        await state.close()


def create_app() -> FastAPI:
    app = FastAPI(title="GENUT Orchestrator", version="0.1.0", lifespan=lifespan)
    app.include_router(router)
    return app


app = create_app()
