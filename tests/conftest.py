"""공용 테스트 픽스처."""

from __future__ import annotations

import sys

import fakeredis.aioredis
import pytest

from app.config import Settings
from app.state import GenutState
from app.store import TestStore


@pytest.fixture
def fake_state() -> GenutState:
    r = fakeredis.aioredis.FakeRedis(decode_responses=True)
    return GenutState(r)


@pytest.fixture
def store(tmp_path) -> TestStore:
    return TestStore(str(tmp_path / "store"))


@pytest.fixture
def settings(tmp_path) -> Settings:
    """fake_genut 를 GENUT 로 사용하는 테스트용 설정."""
    cmd = (
        f'"{sys.executable}" -m app.fake_genut --env {{env_file}} '
        f"--output {{output_dir}} --compile-db {{compile_db}} "
        f"--source-list {{source_list}} --source {{source}} --function {{function}}"
    )
    return Settings(
        slot_count=2,
        slot_index=0,
        redis_url="redis://localhost:6379/0",
        store_root=str(tmp_path / "store"),
        job_output_root=str(tmp_path / "jobs"),
        genut_command=cmd,
        slot_env_template=str(tmp_path / "slots" / "worker_{slot}.env"),
        lease_ttl_sec=5,
        reaper_interval_sec=1,
        max_attempts=2,
    )
