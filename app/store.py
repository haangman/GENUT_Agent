"""공통 테스트 저장소.

GENUT가 Job 전용 출력 디렉토리에 떨군 ``*_Test.*`` 파일을 공통 저장소로 publish 한다.

레이아웃:  ``store_root/<product_id>/<relpath>``
  - relpath 는 Job 출력 디렉토리 기준 상대경로 (보통 ``<SOURCE_NAME>/<func>_Test.cpp``)

원자성: 같은 디렉토리에 임시 파일을 쓰고 ``os.replace`` 로 교체한다(같은 파일시스템 내 원자적 rename).
동시성: 서로 다른 프로덕트는 디렉토리가 분리되어 충돌이 없고, 같은 프로덕트는 동시에 둘 이상
Job이 돌지 않으므로 안전하다. 그래도 안전망으로 (product, relpath) 단위 asyncio 락을 둔다.
"""

from __future__ import annotations

import asyncio
import os
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from app.models import ChangeKind

_TEST_SUFFIXES = ("_test.cpp", "_test.cc", "_test.c", "_test.cxx")


@dataclass
class PublishResult:
    relpath: str  # store_root 기준 상대경로 (<product>/<...>)
    store_path: str
    change: ChangeKind
    size: int


class TestStore:
    __test__ = False  # pytest가 테스트 클래스로 수집하지 않도록(이름이 Test*).

    def __init__(self, store_root: str) -> None:
        self.root = Path(store_root)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks[key]

    @staticmethod
    def is_test_file(path: Path) -> bool:
        return path.is_file() and path.name.lower().endswith(_TEST_SUFFIXES)

    def discover(self, output_dir: str) -> list[Path]:
        """Job 출력 디렉토리에서 생성된 테스트 파일들을 찾는다."""
        base = Path(output_dir)
        if not base.exists():
            return []
        return sorted(p for p in base.rglob("*") if self.is_test_file(p))

    async def publish_dir(self, product_id: str, output_dir: str) -> list[PublishResult]:
        """출력 디렉토리의 모든 테스트 파일을 공통 저장소로 create/update 한다."""
        base = Path(output_dir)
        results: list[PublishResult] = []
        for src in self.discover(output_dir):
            rel = src.relative_to(base).as_posix()
            results.append(await self.publish_file(product_id, rel, src.read_bytes()))
        return results

    async def publish_file(self, product_id: str, rel: str, content: bytes) -> PublishResult:
        """단일 파일을 원자적으로 publish 한다. 존재 여부로 created/updated 판정."""
        store_rel = f"{product_id}/{rel}"
        target = self.root / store_rel
        key = store_rel

        async with self._lock(key):
            target.parent.mkdir(parents=True, exist_ok=True)
            change = ChangeKind.UPDATED if target.exists() else ChangeKind.CREATED
            # 같은 디렉토리에 임시 파일 작성 후 원자적 교체.
            tmp = target.with_name(f".{target.name}.tmp")
            tmp.write_bytes(content)
            os.replace(tmp, target)
            size = target.stat().st_size

        return PublishResult(
            relpath=store_rel,
            store_path=str(target),
            change=change,
            size=size,
        )

    # ------------------------------------------------------------------ 읽기
    def resolve(self, relpath: str) -> Path | None:
        """store_root 기준 상대경로를 안전하게 절대경로로 해석(경로 탈출 방지)."""
        target = (self.root / relpath).resolve()
        root = self.root.resolve()
        if root != target and root not in target.parents:
            return None
        return target if target.is_file() else None

    def iter_product_files(self, product_id: str) -> list[Path]:
        base = self.root / product_id
        if not base.exists():
            return []
        return sorted(p for p in base.rglob("*") if p.is_file())
