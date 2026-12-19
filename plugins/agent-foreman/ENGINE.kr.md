# Agent Foreman Dual-Loop Engine

> **분리·독립 버전 관리되는 오케스트레이션 실행 및 정책 진화 코어** (`scripts/engine/`)

`scripts/engine/`은 `agent-foreman`의 실행 상태기계, 신뢰 경계(증거·승인·발행), 실패 시 안전(Fail-Closed) 컨텍스트 컴파일, 크래시 복구 핸드오프, 하네스 역량 검증, 에피소드 경계 정책 감사를 **순수 Python 3.11+ 표준 라이브러리 전용 패키지**로 분리한 코어 모듈입니다.

포맨 스크립트(`hook.py`, `memory.py`, `session.py`, `gate.py`, `retro.py`, `bundle.py`)가 이 코어를 직접 사용하며, 코어 자체를 독립적으로 테스트·장애 주입 검증·업데이트할 수 있습니다.

---

## 왜 분리했는가

코딩 에이전트 오케스트레이터가 길어지면 네 가지 지점에서 조용히 망가집니다.

1. **신뢰 경계 붕괴**: 워커가 쓸 수 있는 폴더에서 게이트 증거를 읽거나, `Person:` 문자열로 인간 승인을 대신하거나, `never_run` 훅이 예외 시 통과(fail-open)합니다.
2. **상태·복구 불일치**: `stop` 상태가 정상 완료·인간 대기·인프라 장애를 뒤섞고, 크래시 직전 커서가 이벤트보다 먼저 전진하거나, 핸드오프가 소유권(`claim`) 이전 없이 파일만 rename합니다.
3. **필수 규칙 침묵 누락**: `limit=10` 상한이나 사후 문자열 잘림으로 필수 구조화 규칙이 경고 없이 사라집니다.
4. **오판하는 사후 최적화**: 오프라인 리플레이로 미실행 경로의 무결함을 주장하거나, 성공 건만 집계(생존 편향)하거나, 난이도 교란(심슨의 역설)에 속아 검증을 약화시킵니다.

`scripts/engine/`은 이 불변량들을 **단일 권위 코어**로 분리해 강제합니다.

---

## 파일 구조 (독립 테스트·업데이트 단위)

```text
plugins/agent-foreman/scripts/engine/
├── VERSION        # 독립 시맨틱 버전 (예: 0.1.0)
├── __init__.py    # 공개 API 및 ENGINE_VERSION
├── policy.py      # 단일 불변 PolicySnapshot@<digest>, 원자적 검증, 긴급 정지, 즉시 롤백
├── ledger.py      # 추가전용 EpisodeLedger, 전체 오케스트레이션 비용, 이벤트 선기록→커서 후전진
├── state.py       # 12상태 영구 FSM, owner_generation 펜싱, 유한 예산, 경계 분할, 정체 원인 분류
├── evidence.py    # 오케스트레이터 소유 evidence/, 입력 바인딩 승인, 영구 finding_uid, can_publish(), 발행 분리
├── context.py     # Fail-closed 컨텍스트 컴파일, 캐시 안정 프리픽스, 파생 전용 _nav.md 빌더
├── handoff.py     # 세대(generation) 분리 체크포인트 핸드오프, 재조정 후 멱등 ACK
├── harness.py     # Claude/Codex/Antigravity 역량 매트릭스, Fail-closed 가드, 어댑터 계약 검사
├── outer.py       # 권위 원장 우선 Reconciler, 5단계 지연 Escape 귀속, 층화 코호트, 결정론적 호환성 검사
├── verify.py      # 7대 라이브 검증·장애 주입·멀티프로세스 경합·환경 닥터 (`cli.py verify`)
└── cli.py         # 독립 실행 CLI (버전·라이브 검증·정책·하네스·원장 진단)
```

---

## 핵심 아키텍처

### 1. 두 루프의 유일한 인터페이스

Inner Loop(단일 태스크 실행)와 Outer Loop(에피소드 경계 감사·정책 제안)는 오직 두 계약으로만 연결됩니다.

- **`PolicySnapshot@<digest>` (불변)**: `routing`, `context_rules`, `guards`, `budgets`, `independence_by_risk`를 한 문서로 묶어 원자적으로 검증·활성화합니다. 모든 에피소드는 `ADMITTED` 시점의 `policy_digest`에 고정되며, 실행 중 정책은 절대 변하지 않습니다.
- **`EpisodeLedger` (추가전용 JSONL)**: `ADMITTED` 시점에 모든 태스크를 등록하고, 실패·취소·블록·자식 분할·리뷰어 기동·캐시 미스·인간 개입을 포함한 **정산 완료 부모 태스크당 총 오케스트레이션 비용**을 기록합니다.

긴급 상황(프로덕션 escape 등)이 발생하면 실행 중 태스크의 정책을 바꾸지 않고 **(a) 신규 admission 즉시 정지** 및 **(b) 영향 태스크를 `WAITING_HUMAN`으로 홀드**합니다.

### 2. 12개 영구 상태와 신뢰 경계

- **영구 상태**: `ADMITTED`, `PLANNING`, `WAITING_HUMAN`, `RUNNING`, `VERIFYING`, `READY_TO_MERGE`, `WAITING_HUMAN_MERGE`, `MERGED`, `BLOCKED_INFRA`, `BLOCKED_GUARD`, `FAILED`, `CANCELLED`.
- **단일 소유권**: 모든 상태 전이는 단조 증가하는 `(owner_generation, attempt_id)`를 검증해 구 소유자·구 시도를 즉시 거부합니다.
- **오케스트레이터 전용 증거**: 워커가 생성한 제출물은 증거 저장소(`evidence/`)에 직접 기록할 수 없으며, 모든 기록은 SHA-256 무결성 다이제스트로 봉인됩니다.
- **입력 바인딩 승인**: 인간 승인은 `(action, task_id, head_sha, policy_digest, expires_at)`에 바인딩됩니다. 바인딩된 입력이 하나라도 바뀌면 승인은 즉시 무효화됩니다.
- **단일 발행 술어 `can_publish()`**: `phase == FINAL`, 무단 `skip` 0건, 게이트 해시·현재 `head_sha`·트리 다이제스트 일치, 필수 체크 ID 전수 통과, 리스크별 검증자 독립성을 모두 충족해야만 발행을 허용합니다.

### 3. Foreman 스크립트 연동 지점

| Foreman 스크립트 | `engine` 연동 내용 |
| --- | --- |
| `hook.py` | `engine.harness.evaluate_guard_call`로 `never_run` 사전 검증 및 Fail-Closed 차단(exit 2); `AF_EVIDENCE_DIR` 설정 시 `EvidenceStore.record_guard_block`으로 독립 기록 |
| `memory.py` | `limit=10` 이전에 필수(pinned + 매칭 `rule`) 전체를 먼저 확정하고 직렬화 후 100% 포함 검증(`strict=True` 시 `ContextCompileError`) |
| `session.py` | `record_turn_usage`가 이벤트 영구 기록·`fsync`·`event_id` 중복 제거 후 커서 전진; `telemetry_capability()`로 하네스 역량 명시; `build_handoff`에서 필수 규칙을 변동 타임스탬프 앞(안정 프리픽스)에 배치 |
| `gate.py` | 실행 결과에 `phase`(`FINAL` vs `DIAGNOSTIC`/`BEFORE_READY`/`BEFORE_QA`), `publication_authorized`, `failure_classifications`(`classify_gate_failure`) 부착 |
| `retro.py` | `replay()` 결과에 `candidate_escape_outcome: "UNKNOWN"`과 `requires_prospective_evaluation` 명시 |
| `bundle.py` | 원격 머신 번들에 `scripts/engine/` 전체를 `scripts/adapters/`와 함께 자동 포함 |

---

## 빠른 시작 (복사해서 바로 실행)

### 0. 한 줄 라이브 검증 (설치·업데이트 직후 권장)

격리된 임시 샌드박스에서 **실제 OS 4-프로세스 락 경합, 크래시 복구, `hook.py` 공격, `memory.py`/`session.py` 실동작, `can_publish()` 5종 공격, 심슨의 역설/굿하트 함정, 로컬 환경·하네스 진단**을 1~2초 만에 검증합니다(실제 사용자 파일은 건드리지 않습니다).

```sh
python3 plugins/agent-foreman/scripts/engine/cli.py verify
# CI용 JSON 출력 또는 실제 프로젝트 스토어/하네스 동시 점검:
python3 plugins/agent-foreman/scripts/engine/cli.py verify --harness codex --json
```

### 1. 엔진 버전 및 하네스 역량 매트릭스 확인

```sh
python3 plugins/agent-foreman/scripts/engine/cli.py version
python3 plugins/agent-foreman/scripts/engine/cli.py harness matrix
```

특정 워크플로가 요구하는 역량을 하네스가 지원하는지 실행 전 검사할 수 있습니다.

```sh
python3 plugins/agent-foreman/scripts/engine/cli.py harness check codex --require guard_enforcement=true --require usage_telemetry=MEASURED
python3 plugins/agent-foreman/scripts/engine/cli.py harness check antigravity --require usage_telemetry=MEASURED
```

### 2. 정책 스냅샷 초기화·검증·호환성 검사

```sh
# 스토어에 기본 정책 스냅샷 초기화
python3 plugins/agent-foreman/scripts/engine/cli.py policy init --store /tmp/foreman-engine

# 정책 파일 원자적 검증 (정규식 컴파일, 필수 규칙 예산, 필수 체크 ID 검사)
python3 plugins/agent-foreman/scripts/engine/cli.py policy validate /tmp/foreman-engine/policies/policy@*.json

# 에피소드 원장 요약 (실패·취소 포함 전체 정산 및 마찰 지표)
python3 plugins/agent-foreman/scripts/engine/cli.py ledger summary --store /tmp/foreman-engine
```

### 3. 긴급 정지 및 즉시 롤백

```sh
python3 plugins/agent-foreman/scripts/engine/cli.py policy suspend \
  --store /tmp/foreman-engine \
  --digest policy@<digest> \
  --reason "production escape #123" \
  --actor hkmoon

python3 plugins/agent-foreman/scripts/engine/cli.py policy rollback \
  --store /tmp/foreman-engine \
  --approval-id apr-<id> \
  --actor hkmoon \
  --reason "restore previous approved snapshot"
```

---

## 하네스 역량 매트릭스

어댑터 계약 테스트로 검증된 역량만 선언합니다. 미지원 역량을 요구하는 워크플로는 조용히 저하 실행하지 않고 admission 단계에서 즉시 거부합니다.

| Harness | `guard_enforcement` | `usage_telemetry` | `handoff_delivery` | `transcript_enrichment` | `watcher_survival` |
| --- | --- | --- | --- | --- | --- |
| `claude` | `true` | `MEASURED` | `HOOK_INJECT` | `true` | `true` |
| `codex` | `true` | `MEASURED` | `HOOK_INJECT` | `true` | `true` |
| `antigravity` | `false` | `UNAVAILABLE` | `MANUAL_RESTART` | `true` | `false` |

---

## 테스트 및 결정론적 장애 주입 검증

엔진 변경 시 아래 세 스위트를 독립적으로 실행해 6대 불변량을 검증합니다.

```sh
# 1. 엔진 단위·계약 테스트 + 결정론적 장애 주입 스위트 + Foreman 연동 테스트
(cd tests && python3 -m unittest test_engine_core test_engine_fault_injection test_engine_foreman_integration -v)

# 2. 저장소 전체 회귀 테스트
(cd tests && python3 -m unittest discover -q)
```

### 결정론적 장애 주입 6대 합격선 (`test_engine_fault_injection.py`)
1. `claim` 소유권 이전 직전/직후 크래시 + 동시 2중 기동 → 단일 `owner_generation` 보장
2. `claim` 이후·핸드오프 ACK 이전 크래시 + 중복 소비 → 핸드오프 유실 없음, 멱등 재인수
3. 원격 머지 직후 응답 유실 크래시 → 원격 권위 상태 재조회로 중복 머지 차단, 확정 전 아카이브 금지
4. 원장 이벤트 기록 직후·커서 전진 이전 크래시 → `event_id` 멱등 중복 제거 및 커서 정상 복구
5. 필수 구조화 규칙 12건 동시 매칭 및 예산 초과 → 침묵 누락 0건, Fail-Closed 오류 및 캐시 프리픽스 고정
6. `never_run` 정규식 오류·증거 변조·하네스 계약 검사 → Fail-Closed 차단 및 변조 즉시 탐지

---

## 업데이트 및 버전 관리 규칙

1. `scripts/engine/` 내부 API나 불변량을 수정할 때 `scripts/engine/VERSION`을 시맨틱 버전에 따라 올립니다.
2. `PolicySnapshot`의 `schema_version`을 변경하는 하위 비호환 수정 전에는 기존 스냅샷과의 롤백 호환성 검증(`PolicyStore.activate`)과 마이그레이션 경로를 먼저 추가합니다.
3. 모든 변경은 `test_engine_fault_injection.py`와 전체 `tests/` 스위트 통과를 머지 전 필수 조건으로 삼습니다.

## 관련 문서

- [English guide (ENGINE.md)](ENGINE.md)
- [Agent Foreman README](README.md)
- [Agent Foreman Architecture](ARCHITECTURE.md)
