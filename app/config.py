"""애플리케이션 설정.

환경변수 또는 .env 파일로 주입된다. 모든 설정은 `GENUT_` 프리픽스를 사용한다.
api 컨테이너와 worker 컨테이너가 동일한 설정 클래스를 공유한다.
"""

from __future__ import annotations

import shlex
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GENUT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- 동시성 / 슬롯 ---
    # 운영 가능한 LLM API 수 = 슬롯 수 = worker 컨테이너 수.
    # api 컨테이너에서는 헬스 표시 및 lease 스캔 범위 계산에 사용된다.
    slot_count: int = Field(default=5, ge=1)
    # 이 worker 프로세스가 점유하는 슬롯 인덱스(0-based). worker 컨테이너에서만 의미가 있다.
    slot_index: int = Field(default=0, ge=0)

    # --- redis ---
    redis_url: str = "redis://localhost:6379/0"

    # --- 공통 저장소 ---
    # 생성된 테스트가 신규 생성/업데이트되는 공통 영역 루트.
    store_root: str = "./data/store"
    # GENUT가 Job 단위로 산출물을 떨구는 임시 출력 루트(이후 store로 publish).
    job_output_root: str = "./data/jobs"

    # --- GENUT CLI ---
    # 실제 GENUT 실행 명령 템플릿. shell이 아니라 argv로 실행된다.
    # 아래 플레이스홀더가 치환된다:
    #   {env_file}      슬롯+Job 병합 .env 경로
    #   {compile_db}    compile_commands.json 경로
    #   {source}        대상 소스 파일 경로 (단일/함수 모드)
    #   {function}      대상 함수명 (함수 모드, 없으면 빈 문자열)
    #   {source_list}   소스 리스트 파일 경로 (배치 모드)
    #   {output_dir}    Job 전용 출력 디렉토리
    # dev 기본값은 동봉한 fake_genut 를 가리킨다.
    genut_command: str = (
        "python -m app.fake_genut --env {env_file} --output {output_dir} "
        "--compile-db {compile_db} --source-list {source_list} "
        "--source {source} --function {function}"
    )
    # 슬롯별 베이스 .env 파일 경로 템플릿({slot}=슬롯 인덱스).
    slot_env_template: str = "./config/slots/worker_{slot}.env"
    # GENUT 1회 실행 타임아웃(초). 0 이하면 무제한.
    genut_timeout_sec: int = 0

    # --- lease / 재큐 ---
    # 슬롯 lease TTL(초). heartbeat 주기는 이 값의 1/3.
    lease_ttl_sec: int = 60
    # 스케줄러가 만료된 lease를 스캔하는 주기(초).
    reaper_interval_sec: int = 15
    # Job 최대 재시도(크래시 재큐) 횟수.
    max_attempts: int = 3

    def genut_argv(self, **subs: str) -> list[str]:
        """명령 템플릿을 argv 리스트로 반환한다.

        템플릿을 먼저 토큰으로 분할한 뒤 토큰별로 치환하므로, 공백이 든 경로가
        하나의 인자로 안전하게 유지된다.
        """
        tokens = shlex.split(self.genut_command, posix=False)
        out: list[str] = []
        for tok in tokens:
            # posix=False는 따옴표 문자를 토큰에 남긴다. 양끝의 짝 따옴표만 제거한다
            # (공백이 든 실행파일 경로를 "..."로 묶어 전달할 수 있게 함).
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
                tok = tok[1:-1]
            out.append(tok.format(**subs))
        return out

    def slot_env_path(self, slot: int) -> str:
        return self.slot_env_template.format(slot=slot)


@lru_cache
def get_settings() -> Settings:
    return Settings()
