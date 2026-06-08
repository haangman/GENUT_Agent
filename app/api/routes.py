"""HTTP 엔드포인트."""

from __future__ import annotations

import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Iterator

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

from app.config import Settings
from app.models import (
    GenerateRequest,
    GenerateResponse,
    HealthView,
    JobStatus,
    JobView,
    ManifestEntry,
    ManifestPage,
    SlotView,
)
from app.state import GenutState
from app.store import TestStore

router = APIRouter()


def _state(req: Request) -> GenutState:
    return req.app.state.genut_state


def _store(req: Request) -> TestStore:
    return req.app.state.store


def _settings(req: Request) -> Settings:
    return req.app.state.settings


# --------------------------------------------------------------------------
@router.post("/generate", response_model=GenerateResponse)
async def generate(req: Request, body: GenerateRequest, response: Response) -> GenerateResponse:
    state = _state(req)
    job_id = uuid.uuid4().hex

    # 동일 프로덕트의 in-flight Job 중복 가드.
    existing = await state.try_acquire_product_lock(body.product_id, job_id)
    if existing:
        job = await state.get_job(existing)
        status = JobStatus(job["status"]) if job else JobStatus.QUEUED
        response.status_code = 200
        return GenerateResponse(
            job_id=existing,
            product_id=body.product_id,
            status=status,
            deduplicated=True,
        )

    await state.create_job(job_id, body.product_id, body.model_dump())
    await state.enqueue(job_id)
    response.status_code = 202
    return GenerateResponse(
        job_id=job_id,
        product_id=body.product_id,
        status=JobStatus.QUEUED,
    )


@router.get("/jobs/{job_id}", response_model=JobView)
async def get_job(req: Request, job_id: str) -> JobView:
    state = _state(req)
    job = await state.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job을 찾을 수 없습니다.")
    count = await state.manifest_count(job_id)
    return JobView(
        job_id=job_id,
        product_id=job["product_id"],
        status=JobStatus(job["status"]),
        attempts=int(job.get("attempts") or "0"),
        progress=job.get("progress") or None,
        error=job.get("error") or None,
        manifest_count=count,
        manifest_url=f"/jobs/{job_id}/manifest" if count else None,
    )


@router.get("/jobs/{job_id}/manifest", response_model=ManifestPage)
async def get_manifest(
    req: Request,
    job_id: str,
    page: int = Query(default=1, ge=1),
    size: int = Query(default=100, ge=1, le=1000),
) -> ManifestPage:
    state = _state(req)
    if await state.get_job(job_id) is None:
        raise HTTPException(status_code=404, detail="job을 찾을 수 없습니다.")
    total = await state.manifest_count(job_id)
    rows = await state.manifest_page(job_id, page, size)
    return ManifestPage(
        job_id=job_id,
        page=page,
        size=size,
        total=total,
        items=[ManifestEntry(**r) for r in rows],
    )


@router.get("/jobs/{job_id}/files")
async def download_zip(req: Request, job_id: str) -> StreamingResponse:
    state = _state(req)
    store = _store(req)
    job = await state.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job을 찾을 수 없습니다.")
    product_id = job["product_id"]
    files = store.iter_product_files(product_id)
    if not files:
        raise HTTPException(status_code=404, detail="생성된 파일이 없습니다.")

    base = (store.root / product_id).resolve()

    # 메모리 비적재: SpooledTemporaryFile(임계 초과 시 디스크로 spill)에 zip 작성 후 스트리밍.
    spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
    with zipfile.ZipFile(spool, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f, arcname=f.resolve().relative_to(base).as_posix())
    spool.seek(0)

    def _iter() -> Iterator[bytes]:
        try:
            while chunk := spool.read(64 * 1024):
                yield chunk
        finally:
            spool.close()

    headers = {"Content-Disposition": f'attachment; filename="{product_id}_tests.zip"'}
    return StreamingResponse(_iter(), media_type="application/zip", headers=headers)


@router.get("/jobs/{job_id}/files/{relpath:path}")
async def download_file(req: Request, job_id: str, relpath: str) -> Response:
    state = _state(req)
    store = _store(req)
    if await state.get_job(job_id) is None:
        raise HTTPException(status_code=404, detail="job을 찾을 수 없습니다.")
    target = store.resolve(relpath)
    if target is None:
        raise HTTPException(status_code=404, detail="파일을 찾을 수 없습니다.")
    headers = {"Content-Disposition": f'attachment; filename="{Path(relpath).name}"'}
    return Response(
        content=target.read_bytes(),
        media_type="text/x-c++src",
        headers=headers,
    )


@router.delete("/jobs/{job_id}")
async def cancel_job(req: Request, job_id: str) -> dict[str, str]:
    state = _state(req)
    if await state.get_job(job_id) is None:
        raise HTTPException(status_code=404, detail="job을 찾을 수 없습니다.")
    canceled = await state.cancel(job_id)
    if not canceled:
        raise HTTPException(status_code=409, detail="이미 종료되어 취소할 수 없습니다.")
    return {"job_id": job_id, "status": "canceled"}


@router.get("/health", response_model=HealthView)
async def health(req: Request) -> HealthView:
    state = _state(req)
    settings = _settings(req)
    slots = await state.slot_states(settings.slot_count)
    return HealthView(
        slot_count=settings.slot_count,
        queued=await state.queued_count(),
        slots=[SlotView(slot=i, busy=jid is not None, job_id=jid) for i, jid in slots],
    )
