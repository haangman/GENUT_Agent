# GENUT Orchestrator — 설계 문서

## 1. 배경

GENUT는 `compile_commands.json` + 소스파일 리스트(또는 단일 파일/함수) + 출력 위치를 받아
C/C++ 함수별 GTest를 생성하는 **외부 CLI 도구**(자체 `.env` 사용)다. GENUT는 LLM API를 소비하는데
동시에 운영 가능한 API가 **약 5개**뿐이고, 요청 제품은 **100개 이상**이다.

이 오케스트레이터는 다수 제품의 생성 요청을 받아, **동시 실행을 LLM API 수(슬롯)로 제한**하면서
**유휴 슬롯만** 골라 처리하고, 결과를 **공통 저장소에 신규 생성/업데이트**한 뒤 호출자에게 반환한다.

> GENUT 실체는 이 저장소에 없다. `GENUT_GENUT_COMMAND` 명령 템플릿으로 추상화하며, dev/CI 에서는
> 동봉한 `app/fake_genut.py` 를 사용한다. 실제 연동 시 명령 템플릿만 교체한다.

## 2. 핵심 동시성 모델 (확정)

- **Job = 프로덕트 1개 = 스케줄 최소 단위.** Job은 더 작은 단위로 분리되지 않는다.
- 한 Job은 한 슬롯(=LLM API=GENUT 1개)을 **작업이 끝날 때까지 단독 점유**한다.
- **병렬은 서로 다른 프로덕트 간에만** 발생한다.
- **동시 실행 Job 수 = 운영 LLM API 수 N(기본 5).**
- 같은 프로덕트가 동시에 여러 Job으로 도는 일은 없다(중복 가드, §7).
- N 초과 요청은 **큐에서 대기**하다가 유휴 슬롯이 생기면 처리된다.

| 용어 | 의미 |
|------|------|
| GENUT | 외부 테스트 생성 CLI. 1회 실행 = LLM API 1개 점유 |
| Slot | 동시 실행 1단위 = worker 컨테이너 1개 = 슬롯 `.env`(고유 API 키) 1개. 기본 N=5, 인덱스 0..N-1 |
| Job | 한 프로덕트의 1회 생성 요청. 슬롯 1개를 끝까지 점유. 분리 불가 |
| Idle GENUT | 현재 Job을 처리하지 않는 워커. pull 기반으로 자연히 결정(§6) |

## 3. 아키텍처

```mermaid
flowchart LR
  subgraph Clients["제품 100+"]
    C1[product A]
    C2[product B]
    Cn[product N]
  end
  C1 & C2 & Cn -->|"POST /generate (1요청=1프로덕트=1Job)"| API

  subgraph Docker["Docker Compose 네트워크"]
    API["api 컨테이너<br/>FastAPI + reaper"]
    R[("redis<br/>Job 큐 + 상태 + 슬롯 lease")]
    subgraph Workers["worker-1..N (=슬롯=LLM API)"]
      W1["worker (slot 0)<br/>GENUT + KEY#0"]
      W2["worker (slot 1)<br/>KEY#1"]
      W5["worker (slot N-1)<br/>KEY#N-1"]
    end
    API <-->|"enqueue Job / status"| R
    W1 & W2 & W5 <-->|"BRPOP job / lease / 보고"| R
  end

  subgraph Storage["공유 볼륨"]
    SRC[("소스 + compile_commands.json (ro)")]
    STORE[("공통 테스트 저장소 (create/update)")]
  end
  W1 & W2 & W5 -->|읽기| SRC
  W1 & W2 & W5 -->|publish| STORE
  API -->|"매니페스트/다운로드"| STORE
```

## 4. 컴포넌트 ↔ 모듈

| 컴포넌트 | 모듈 | 책임 |
|----------|------|------|
| api | `app/main.py`, `app/api/routes.py` | 요청 검증·중복 가드·Job 등록, 상태/매니페스트 조회, 다운로드, 헬스. reaper 기동 |
| 상태/큐 | `app/state.py` | redis 키 모델(Job 큐·Job 해시·매니페스트·슬롯 lease·프로덕트 락) CRUD |
| 스케줄러 | `app/scheduler.py` | lease 만료(크래시) 감시 → 재큐/실패 |
| 워커 | `app/worker.py` | Job pull → lease → 실행 → publish → 보고 (슬롯당 동시 1 Job) |
| 어댑터 | `app/genut_adapter.py` | 슬롯 `.env` + Job 오버라이드 병합 → GENUT CLI 서브프로세스 → 산출물 파싱 |
| 저장소 | `app/store.py` | create/update 판정, 원자적 publish, per-경로 락, 매니페스트 |
| 설정/모델 | `app/config.py`, `app/models.py` | 환경 설정, 요청/응답·도메인 스키마 |
| dev GENUT | `app/fake_genut.py` | 가짜 GENUT CLI(샘플 `_Test.cpp` 생성, 지연/실패 시뮬레이션) |

## 5. 요청 처리 & 대량 테스트

하나의 Job은 GENUT가 그대로 소화한다(세 모드):
- **단일 함수**: `source` + `function`
- **단일 파일**: `source`
- **배치**: `sources[]`(인라인) 또는 `source_list_path`(대량 시 본문 대신 경로로 전달)

대량 입력이어도 api는 즉시 `job_id`만 반환한다. 큰 Job은 **한 슬롯을 더 오래 점유**할 뿐,
동시성 한도 N은 유지된다(나머지 N-1 슬롯은 다른 프로덕트를 계속 처리).

대량 결과는 인라인 반환하지 않는다 → **매니페스트(페이지네이션) + 다운로드 엔드포인트(zip 스트리밍)**.

## 6. 동시성 한도 & 유휴 GENUT 판단

### pull 기반 경쟁 소비 (Job 단위)
워커는 처리할 Job이 없을 때 redis Job 큐에서 **블로킹 pop(`BRPOP`)** 으로 대기한다. 즉 **자기가
비어 있을 때만(=idle)** 다음 Job을 가져간다. "누가 노는지" 판단 로직이 따로 필요 없고, 동시 실행
Job 수는 항상 ≤ 워커(슬롯) 수 N이다. N 초과 요청은 큐에서 자연히 대기한다.

```mermaid
sequenceDiagram
  participant Q as redis Job 큐
  participant W as worker(슬롯)
  loop 워커 생애
    W->>Q: BRPOP jobs (idle 상태로 블로킹)
    Q-->>W: job (다른 워커는 못 가져감)
    W->>Q: SET lease:slot{i}=job_id EX=TTL (busy)
    W->>W: GENUT 실행 (프로덕트 전체)
    loop 진행 중
      W->>Q: lease 갱신(heartbeat)
    end
    W->>Q: 결과 기록 + lease 삭제 (다시 idle)
  end
```

### lease + heartbeat → busy/idle 가시화 & 크래시 복구
- Job 시작 시 `lease:slot:{i}` 를 TTL과 함께 설정(busy 표시), 처리 중 주기적 갱신(heartbeat).
- `GET /health` 가 lease 키를 스캔해 슬롯별 busy/idle·현재 Job·큐 길이를 보고.
- 워커 크래시 → heartbeat 중단 → lease TTL 만료 → reaper가 Job을 `queued`로 **재큐**
  (재시도 소진 시 `failed`). GENUT의 create/update 는 멱등이라 재실행이 안전하다.

## 7. 큐 정책 & 중복 가드

단위가 Job(프로덕트)이고 같은 프로덕트가 동시에 둘로 돌지 않으므로 **단순 FIFO 큐**면 충분하다.
접수 시 `lock:product:{id}`(redis `SET NX`)로 in-flight 여부를 확인하여, 이미 대기/실행 중이면
**기존 `job_id`를 200으로 반환**(중복 차단). Job 종료(완료/실패/취소) 시 락을 해제한다.

```mermaid
flowchart TD
  REQ["POST /generate (product X)"] --> GUARD{"lock:product:X 존재?"}
  GUARD -->|예| REJ["200 + 기존 job_id (deduplicated)"]
  GUARD -->|아니오| LOCK["SET NX lock + Job 생성"]
  LOCK --> ENQ[("redis Job 큐(FIFO)")]
  ENQ --> POOL["유휴 워커 N개가 경쟁 소비, 초과분은 대기"]
```

## 8. 공통 저장소 & create/update

- 레이아웃: `STORE_ROOT/<product_id>/<SOURCE_NAME>/<func>_Test.<ext>`
- publish 시 target 존재 여부로 `created`/`updated` 판정 → 매니페스트에 기록.
- **원자성**: 같은 디렉토리에 임시 파일 작성 후 `os.replace`(원자적 rename).
- **동시 쓰기 보호**: 프로덕트별 디렉토리 분리 + 동일 프로덕트 동시 실행 없음 → 본질적으로 안전.
  안전망으로 per-`(product, relpath)` asyncio 락. 경로 탈출은 `resolve()` 에서 차단.

```mermaid
flowchart LR
  GEN["GENUT 산출물(job 출력)"] --> PUB{"target 존재?"}
  PUB -->|아니오| CRE["write tmp → os.replace · created"]
  PUB -->|예| UPD["write tmp → os.replace · updated"]
  CRE & UPD --> MAN["매니페스트 기록"]
```

## 9. API

| 메서드 | 경로 | 설명 |
|--------|------|------|
| POST | `/generate` | 생성 요청 접수 → `202 {job_id}` (중복 프로덕트면 `200` + 기존 job_id) |
| GET | `/jobs/{job_id}` | 상태·진행·attempts·매니페스트 수 |
| GET | `/jobs/{job_id}/manifest?page=&size=` | 생성 파일 목록(페이지네이션) |
| GET | `/jobs/{job_id}/files` | 전체 zip 스트리밍 다운로드 |
| GET | `/jobs/{job_id}/files/{relpath}` | 단일 파일 다운로드 |
| DELETE | `/jobs/{job_id}` | 대기/실행 취소 |
| GET | `/health` | 슬롯별 busy/idle, 큐 길이 |

### 결과 전달 방식 (설계 결정)
**비동기 잡 + 위치/매니페스트 + 다운로드 엔드포인트(하이브리드)** 를 채택했다. 생성은 장시간·다중
파일이고 산출물은 공통 저장소에 상주하므로 POST 인라인 반환은 부적합하다. 대량 결과는 매니페스트
페이지네이션 + zip을 `SpooledTemporaryFile` 기반 `StreamingResponse` 로 청크 전송(메모리 비적재).
추후 객체 스토리지(S3/MinIO) 채택 시 presigned URL 직접 다운로드로 확장 가능.

## 10. 데이터 모델 (redis) & 상태 머신

```
genut:queue:jobs              FIFO Job 큐 (LPUSH 적재 / BRPOP 소비)
genut:job:{job_id}            Job 해시 (status, product_id, attempts, slot, progress, error, payload)
genut:job:{job_id}:manifest   생성 파일 매니페스트 (JSON 리스트)
genut:lease:slot:{i}          슬롯 lease (값=job_id, TTL). busy 표시 + 크래시 감지
genut:lock:product:{pid}      프로덕트 중복 Job 가드 (값=job_id)
genut:running                 실행 중 job_id 집합 (reaper 스캔)
```

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running: 워커 pull + lease
  running --> done: GENUT 성공 + publish
  running --> failed: 재시도 소진/치명적 오류
  running --> queued: lease 만료(크래시) → 재큐
  queued --> canceled: DELETE
  running --> canceled: DELETE
```

## 11. Docker

- `api` (`docker/Dockerfile.api`): FastAPI + reaper. `:8000` 노출.
- `redis`: AOF 영속화.
- `worker-1..5` (`docker/Dockerfile.worker`): 각 = 슬롯 1개 = LLM API 1개. `GENUT_SLOT_INDEX` 0..4.
  실제 GENUT 연동 시 이미지에 C/C++ 툴체인 + GENUT 바이너리를 포함(Dockerfile 주석 참고).
- 볼륨: `store-data`(공통 저장소, api+worker 공유), `jobs-data`(Job 임시 출력, worker),
  `redis-data`, 소스 바인드 마운트 `${GENUT_SOURCE_DIR}:/srcs:ro`.

동시성 한도를 바꾸려면 `worker-*` 서비스를 추가/삭제하고 각 `GENUT_SLOT_INDEX` 와
api 의 `GENUT_SLOT_COUNT` 를 맞춘다.

## 12. 확장 포인트

- **객체 스토리지**: `TestStore` 를 S3/MinIO 백엔드로 교체 + presigned URL 다운로드.
- **다중 호스트**: redis 를 공유 인스턴스로 두면 워커를 여러 호스트로 수평 확장 가능.
- **우선순위 큐**: `GenerateRequest.priority` 를 활용한 우선순위 큐(ZSET).
- **장기 이력**: redis 외 SQLite/Postgres 로 Job 이력 미러링.
