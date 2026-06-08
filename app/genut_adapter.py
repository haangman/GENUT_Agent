"""GENUT CLI 어댑터.

슬롯 베이스 ``.env`` + Job 오버라이드를 병합한 effective env 파일을 만들고,
설정의 명령 템플릿으로 GENUT CLI를 서브프로세스로 실행한다. GENUT는 외부 도구이며
이 환경에는 실체가 없으므로, 인터페이스를 추상화하고 dev/CI 에서는 ``fake_genut`` 를 쓴다.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import Settings


@dataclass
class GenutRunResult:
    ok: bool
    exit_code: int
    output_dir: str
    stdout: str = ""
    stderr: str = ""
    error: str | None = None


@dataclass
class GenutAdapter:
    settings: Settings
    slot_index: int
    job_output_root: Path = field(init=False)

    def __post_init__(self) -> None:
        self.job_output_root = Path(self.settings.job_output_root)

    # ------------------------------------------------------------------ env
    def _read_slot_env(self) -> dict[str, str]:
        path = Path(self.settings.slot_env_path(self.slot_index))
        env: dict[str, str] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
        return env

    def _write_effective_env(self, job_dir: Path, overrides: dict[str, str]) -> Path:
        merged = self._read_slot_env()
        merged.update(overrides)
        env_path = job_dir / "effective.env"
        env_path.write_text(
            "\n".join(f"{k}={v}" for k, v in merged.items()) + "\n",
            encoding="utf-8",
        )
        return env_path

    def _write_source_list(self, job_dir: Path, sources: list[str]) -> Path:
        list_path = job_dir / "sources.txt"
        list_path.write_text("\n".join(sources) + "\n", encoding="utf-8")
        return list_path

    # ------------------------------------------------------------------ run
    async def run(self, job_id: str, payload: dict[str, Any]) -> GenutRunResult:
        job_dir = self.job_output_root / job_id
        output_dir = job_dir / "output"
        output_dir.mkdir(parents=True, exist_ok=True)

        compile_db = payload.get("compile_commands_path", "")
        source = payload.get("source") or ""
        function = payload.get("function") or ""

        # 소스 리스트 결정: source_list_path 우선, 없으면 inline sources를 파일로 기록.
        source_list = payload.get("source_list_path") or ""
        if not source_list and payload.get("sources"):
            source_list = str(self._write_source_list(job_dir, payload["sources"]))

        overrides = {
            "COMPILE_COMMANDS_PATH": compile_db,
            "TEST_OUTPUT_DIR": str(output_dir),
            "TEMP_DIR": str(job_dir / "temp"),
            "FAIL_DIR": str(job_dir / "fail"),
            "DEBUG_DIR": str(job_dir / "debug"),
        }
        if source_list:
            overrides["SOURCE_LIST_FILE"] = source_list
        env_path = self._write_effective_env(job_dir, overrides)

        argv = self.settings.genut_argv(
            env_file=str(env_path),
            compile_db=compile_db,
            source=source,
            function=function,
            source_list=source_list,
            output_dir=str(output_dir),
        )

        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            timeout = self.settings.genut_timeout_sec
            try:
                out, err = await asyncio.wait_for(
                    proc.communicate(), timeout=timeout if timeout > 0 else None
                )
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return GenutRunResult(
                    ok=False, exit_code=-1, output_dir=str(output_dir),
                    error=f"GENUT 실행 타임아웃({timeout}s)",
                )
        except FileNotFoundError as e:
            return GenutRunResult(
                ok=False, exit_code=-1, output_dir=str(output_dir),
                error=f"GENUT 명령을 찾을 수 없습니다: {e}",
            )

        stdout = (out or b"").decode("utf-8", "replace")
        stderr = (err or b"").decode("utf-8", "replace")
        code = proc.returncode or 0
        return GenutRunResult(
            ok=code == 0,
            exit_code=code,
            output_dir=str(output_dir),
            stdout=stdout[-4000:],
            stderr=stderr[-4000:],
            error=None if code == 0 else f"GENUT 종료코드 {code}",
        )
