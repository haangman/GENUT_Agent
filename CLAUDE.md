# CLAUDE.md — GENUT Orchestrator

이 파일은 이 저장소에서 작업하는 Claude/개발자를 위한 가이드다.

## 프로젝트 목적

다수 제품(100+)의 GTest 생성 요청을, 운영 가능한 **LLM API 수(슬롯, 기본 5)** 한도 내에서
병렬 처리하는 오케스트레이터. GENUT(외부 CLI)는 LLM API를 소비하므로, 동시에 슬롯 수만큼만
생성을 진행하고 **유휴 슬롯**에 요청을 배정하며 초과분은 대기시킨다. 생성된 테스트는 **공통
저장소에 신규 생성/업데이트**되고, FastAPI로 상태/매니페스트/파일 다운로드를 제공한다.

상세 설계는 [DESIGN.md](./DESIGN.md) 참고.

## 핵심 모델 (반드시 지킬 불변식)

- **1 요청 = 1 프로덕트 = 1 Job.** Job은 더 작은 단위로 분리되지 않는다.
- 한 Job은 한 슬롯을 끝까지 단독 점유한다. **병렬은 서로 다른 프로덕트 간에만.**
- **동시 실행 Job 수 = 슬롯 수 = worker 컨테이너 수 = 운영 LLM API 수.**
- 같은 프로덕트가 동시에 여러 Job으로 도는 일은 없다(프로덕트 락으로 차단).
- 유휴 GENUT 판단은 **pull 기반**(워커가 idle 일 때만 `BRPOP`) — 별도 판단 로직 없음.

## 모듈 맵

```
app/
  main.py          FastAPI 앱 + lifespan(reaper 기동)
  config.py        설정(GENUT_ 프리픽스 env). genut_argv()=명령 템플릿→argv
  models.py        요청/응답·도메인 스키마(JobStatus, ChangeKind ...)
  api/routes.py    엔드포인트
  state.py         redis 큐/상태 계층 (모든 키 모델은 여기 정의)
  scheduler.py     reaper: lease 만료 감시 → 재큐/실패
  worker.py        워커 루프(슬롯당 동시 1 Job)
  genut_adapter.py 슬롯.env+Job 병합 → GENUT 서브프로세스 → 산출물 파싱
  store.py         공통 저장소 create/update(원자적)
  fake_genut.py    dev/CI 가짜 GENUT
```

데이터 흐름: `POST /generate` → 중복가드 → `state.create_job`+`enqueue`
→ worker `BRPOP` → `claim`(lease) → `GenutAdapter.run` → `store.publish_dir`
→ 매니페스트 기록 → `finish`. 크래시 시 reaper가 lease 만료를 감지해 재큐.

## 로컬 개발

```bash
# 1) 의존성
pip install -r requirements.txt

# 2) 테스트(전부 fakeredis + fake_genut, 외부 의존성 없음)
pytest -q

# 3) 전체 스택 기동(api + redis + worker×5, GENUT 자리엔 fake_genut)
docker-compose up --build
#   API: http://localhost:8000/docs

# 4) 단일 컴포넌트 로컬 실행(redis 필요)
uvicorn app.main:app --reload      # api
python -m app.worker               # worker (GENUT_SLOT_INDEX 로 슬롯 지정)
```

요청 예시:
```bash
curl -X POST localhost:8000/generate -H 'content-type: application/json' \
  -d '{"product_id":"prodA","compile_commands_path":"/srcs/compile_commands.json","sources":["/srcs/AAA.cpp"]}'
curl localhost:8000/jobs/<job_id>
curl -OJ localhost:8000/jobs/<job_id>/files     # zip
```

## 설정 (GENUT_ 프리픽스)

`.env.example` 참고. 핵심:
- `GENUT_SLOT_COUNT` / 워커별 `GENUT_SLOT_INDEX` — 동시성 한도(= LLM API 수).
- `GENUT_GENUT_COMMAND` — GENUT 실행 명령 템플릿. **실제 연동 시 이 값만 교체**한다.
  플레이스홀더: `{env_file} {compile_db} {source} {function} {source_list} {output_dir}`.
- `GENUT_STORE_ROOT` / `GENUT_JOB_OUTPUT_ROOT` — 공통 저장소 / Job 임시 출력.
- `GENUT_LEASE_TTL_SEC`, `GENUT_REAPER_INTERVAL_SEC`, `GENUT_MAX_ATTEMPTS` — lease/재시도.

## 슬롯 .env 와 비밀정보

- 슬롯별 LLM API 키 등 GENUT 베이스 설정은 `config/slots/worker_{index}.env` 에 둔다.
- `*.env.example` 만 커밋한다. **실제 `*.env`(키 포함)는 절대 커밋 금지**(`.gitignore` 처리됨).
  운영에서는 Docker secret/외부 비밀관리로 주입 권장.
- `COMPILE_COMMANDS_PATH`/`TEST_OUTPUT_DIR`/`TEMP_DIR`/`FAIL_DIR`/`DEBUG_DIR`/`SOURCE_LIST_FILE`
  은 오케스트레이터가 Job 단위로 자동 주입하므로 슬롯 .env 에 넣지 않는다.

## 동시성(=LLM API 수) 조정

`docker-compose.yml` 의 `worker-*` 서비스를 추가/삭제하고, 각 `GENUT_SLOT_INDEX`(0-based)와
api/worker 의 `GENUT_SLOT_COUNT` 를 맞춘다. 슬롯 수만 바꾸면 되고 코드 변경은 불필요.

## 실제 GENUT 연동 체크리스트

1. `docker/Dockerfile.worker` 의 주석 블록을 풀어 C/C++ 툴체인 + GENUT 바이너리/템플릿 포함.
2. `config/slots/worker_{i}.env` 에 슬롯별 키와 GENUT 도구 경로/빌드 명령 채우기.
3. `GENUT_GENUT_COMMAND` 를 실제 GENUT CLI 호출로 교체(필요한 플레이스홀더만 사용).
4. `app.store.TestStore.is_test_file` 의 산출물 확장자 규칙이 GENUT 출력과 맞는지 확인.

## 개발 규칙 (GENUT 규칙 계승)

- 코드 수정 후 반드시 테스트를 작성/업데이트하고 `pytest` 전체 통과를 확인한다.
- 불변식(동시성 모델, 중복 가드, create/update 멱등)을 깨는 변경은 테스트로 보호한다.
