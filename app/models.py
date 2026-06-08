"""도메인 모델 및 API 요청/응답 스키마."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field, model_validator


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELED = "canceled"


class ChangeKind(str, Enum):
    CREATED = "created"
    UPDATED = "updated"


# --------------------------------------------------------------------------
# 요청
# --------------------------------------------------------------------------
class GenerateRequest(BaseModel):
    """테스트 생성 요청. 1 요청 = 1 프로덕트 = 1 Job."""

    product_id: str = Field(..., min_length=1, description="프로덕트 식별자")
    compile_commands_path: str = Field(..., description="compile_commands.json 경로(공유 볼륨 기준)")

    # 아래 세 가지 중 하나로 대상이 결정된다 (GENUT의 세 모드와 대응).
    source: str | None = Field(default=None, description="단일 소스 파일 경로")
    function: str | None = Field(default=None, description="단일 함수명(source와 함께 사용)")
    sources: list[str] | None = Field(default=None, description="여러 소스 파일 경로(배치)")
    source_list_path: str | None = Field(
        default=None, description="소스 리스트 파일 경로(대량 입력 시 본문 대신 경로로 전달)"
    )

    priority: int = Field(default=0, description="높을수록 먼저 처리(향후 우선순위 큐용)")

    @model_validator(mode="after")
    def _check_target(self) -> "GenerateRequest":
        if self.function and not self.source:
            raise ValueError("function을 지정하려면 source도 함께 지정해야 합니다.")
        if not (self.source or self.sources or self.source_list_path):
            raise ValueError("source, sources, source_list_path 중 하나는 반드시 필요합니다.")
        return self

    def mode(self) -> str:
        if self.source and self.function:
            return "single_function"
        if self.source:
            return "single_file"
        return "batch"


# --------------------------------------------------------------------------
# 응답
# --------------------------------------------------------------------------
class GenerateResponse(BaseModel):
    job_id: str
    product_id: str
    status: JobStatus
    # 동일 프로덕트의 in-flight Job이 이미 있어 기존 것을 반환한 경우 True.
    deduplicated: bool = False


class ManifestEntry(BaseModel):
    relpath: str  # store_root 기준 상대경로 (<product>/<source>/<func>_Test.ext)
    store_path: str  # 절대/루트기준 저장 경로
    change: ChangeKind
    size: int
    download_url: str


class JobView(BaseModel):
    job_id: str
    product_id: str
    status: JobStatus
    attempts: int
    progress: str | None = None
    error: str | None = None
    manifest_count: int = 0
    manifest_url: str | None = None


class ManifestPage(BaseModel):
    job_id: str
    page: int
    size: int
    total: int
    items: list[ManifestEntry]


class SlotView(BaseModel):
    slot: int
    busy: bool
    job_id: str | None = None


class HealthView(BaseModel):
    slot_count: int
    queued: int
    slots: list[SlotView]
