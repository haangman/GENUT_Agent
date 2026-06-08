from __future__ import annotations

from pathlib import Path

import pytest

from app.models import ChangeKind


@pytest.mark.asyncio
async def test_publish_create_then_update(store):
    r1 = await store.publish_file("prodA", "AAA/foo_Test.cpp", b"v1")
    assert r1.change is ChangeKind.CREATED
    assert r1.relpath == "prodA/AAA/foo_Test.cpp"
    assert Path(r1.store_path).read_bytes() == b"v1"

    r2 = await store.publish_file("prodA", "AAA/foo_Test.cpp", b"v2-updated")
    assert r2.change is ChangeKind.UPDATED
    assert Path(r2.store_path).read_bytes() == b"v2-updated"


@pytest.mark.asyncio
async def test_publish_dir_discovers_test_files(store, tmp_path):
    out = tmp_path / "out"
    (out / "AAA").mkdir(parents=True)
    (out / "AAA" / "foo_Test.cpp").write_text("x")
    (out / "AAA" / "bar_Test.cpp").write_text("y")
    (out / "AAA" / "notes.txt").write_text("ignore")  # 테스트 파일 아님

    results = await store.publish_dir("prodB", str(out))
    rels = sorted(r.relpath for r in results)
    assert rels == ["prodB/AAA/bar_Test.cpp", "prodB/AAA/foo_Test.cpp"]


def test_resolve_blocks_path_escape(store):
    # 저장소 밖으로의 경로 탈출은 None.
    assert store.resolve("../../etc/passwd") is None
