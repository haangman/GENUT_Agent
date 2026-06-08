# GENUT Orchestrator

GENUT(C/C++ GTest 자동 생성 외부 CLI) 요청을 **운영 가능한 LLM API 수만큼만 병렬**로 처리하는
오케스트레이터. 100개 이상의 제품이 동시에 테스트 생성을 요청해도, 슬롯(기본 5) 한도 내에서
**유휴 GENUT 슬롯**에만 작업을 배정하고 초과분은 대기시킨다. 생성 결과는 공통 저장소에
신규 생성/업데이트되며 FastAPI로 조회·다운로드한다.

```mermaid
flowchart LR
  C["제품 100+"] -->|POST /generate| API[api / FastAPI]
  API <--> R[(redis: 큐·상태·lease)]
  R <--> W["worker×N (=슬롯=LLM API)"]
  W -->|publish create/update| S[(공통 저장소)]
  API -->|매니페스트/다운로드| S
```

## 동작 요약

- **1 요청 = 1 프로덕트 = 1 Job**(분리 불가). 한 Job이 한 슬롯을 끝까지 점유.
- 병렬은 서로 다른 프로덕트 간에만, 동시 실행 수 = 슬롯 수 = worker 수 = LLM API 수.
- 워커는 idle 일 때만 큐에서 Job을 `BRPOP` → **유휴 GENUT만 사용**이 구조적으로 보장.
- lease+heartbeat 로 busy/idle 가시화 및 크래시 시 자동 재큐.
- 동일 프로덕트 중복 Job은 프로덕트 락으로 차단.
- 결과는 매니페스트(위치) + zip 스트리밍 다운로드(대량 대응).

## 빠른 시작

```bash
pip install -r requirements.txt
pytest -q                 # 외부 의존성 없이 전부 통과 (fakeredis + fake_genut)

docker-compose up --build # api + redis + worker×5 (GENUT 자리엔 fake_genut)
# http://localhost:8000/docs
```

```bash
# 생성 요청
curl -X POST localhost:8000/generate -H 'content-type: application/json' \
  -d '{"product_id":"prodA","compile_commands_path":"/srcs/compile_commands.json","sources":["/srcs/AAA.cpp"]}'
# 상태 / 매니페스트 / 다운로드
curl localhost:8000/jobs/<job_id>
curl localhost:8000/jobs/<job_id>/manifest
curl -OJ localhost:8000/jobs/<job_id>/files
curl localhost:8000/health
```

## 문서

- [DESIGN.md](./DESIGN.md) — 상세 설계(아키텍처·동시성·데이터 모델·다이어그램)
- [CLAUDE.md](./CLAUDE.md) — 개발 가이드·설정·실제 GENUT 연동 체크리스트
- `.env.example`, `config/slots/worker_*.env.example` — 설정 템플릿

## 실제 GENUT 연동

dev 기본값은 동봉한 `app/fake_genut.py`(가짜 CLI)다. 실제 연동은 `GENUT_GENUT_COMMAND`
명령 템플릿 교체 + worker 이미지에 GENUT/툴체인 포함 + 슬롯 `.env` 작성으로 끝난다.
자세한 절차는 CLAUDE.md의 "실제 GENUT 연동 체크리스트" 참고.
