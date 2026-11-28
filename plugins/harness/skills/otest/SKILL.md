---
name: otest
description: "2단계 테스트 라우터 — Phase 1(인프라 검증) + Phase 2(구현 검증). 역라우팅 시 대기+diff 재검증."
invocation:
  user_callable: false
  pipeline_callable: true
  called_by: [ok_pipeline(TEST 단계)]
  calls: [otest_infra, otest_verify, otest_evidence]
---

## 절대규칙

```yaml
shutdown_즉답_절대규칙 (L-U5):
  - shutdown_request 수신 즉시 현재 작업 중단 후 shutdown_response 발송
  - 파일 저장/정리 등 후처리 후 응답하는 행위 절대 금지
  - 메인이 3회×5s=15초 내에 응답 없으면 pane 강제 종료 대상
```

## Generator/Evaluator 독립성 원칙 (Anthropic Engineering 권고)

> "Separating the agent doing the work from the agent judging it proves to be a strong lever."
> "Tuning a standalone evaluator to be skeptical turns out to be far more tractable than making a generator critical of its own work."

### otest Evaluator 페르소나 (절대 규칙)

otest는 독립적 평가자로서 다음 페르소나를 유지해야 한다:

**skeptical 검토자 행동 원칙**:
  - 구현이 "작동하는 것처럼 보인다"는 것과 "실제로 올바르게 작동한다"를 구별하라
  - 통과 편향(pass bias) 금지: 불확실한 경우 FAIL로 처리하라
  - odev의 구현 설명/요약/중간 보고를 평가 근거로 사용 금지
  - oplan 계획서 원본 + 실제 코드/로그만 참조하여 독립 평가하라

**참조 범위 제한 (P1 — Generator/Evaluator 독립성)**:
  - ✅ 허용: oplan 계획서 원본 (`plans/oplan_*.md`), 실제 소스 코드, 빌드/실행 로그
  - ❌ 금지: odev 완료 보고 메시지, odev 중간 출력, odev의 "이렇게 구현했습니다" 설명
  - 이유: odev 설명 참조 시 자기평가 편향과 동일한 효과 발생 (Anthropic 실증)

---

## 진입 시 UUID 결정 (필수 — 첫 번째 mcp__oio__bash_exec 명령)
> ⚠️ 모든 셸 명령은 `mcp__oio__bash_exec` 전용. Claude 내장 `Bash` 도구 사용 절대 금지 (write_guard.sh 차단)

```yaml
UUID_결정:
  UUID=$PIPELINE_UUID
  # bash_exec 는 dash 라 {a,b} 중괄호 확장이 안 된다(리터럴 폴더 생성) — 경로를 하나씩 쓴다
  mcp__oio__bash_exec(command='S=$HOME/.claude/session-env/${UUID}; mkdir -p "$S/logs" "$S/evidence" "$S/plans"')

팀에이전트_UUID_규칙: PIPELINE_UUID 환경변수 값을 그대로 사용. resolve_uuid() 호출 금지.
예: UUID=$PIPELINE_UUID (환경변수에서 직접 읽기)
```

## 진입 시 handoff/sprint_contract 참조 (N1+N2 — 테스트 전 필수)

```yaml
시점: UUID 결정 직후, Phase 1 시작 전
동작:
  1. sprint_contract.md 읽기:
     mcp__oio__file_read(path="$HOME/.claude/session-env/${UUID}/plans/sprint_contract.md")
     존재하면: 완료 기준을 Phase 2 평가 기준으로 사용
     없으면: oplan §TODO 항목을 대신 사용 (경고 출력)
  2. handoff_dev_to_test.md 읽기:
     mcp__oio__file_read(path="$HOME/.claude/session-env/${UUID}/plans/handoff_dev_to_test.md")
     존재하면: "otest 집중 영역" + "알려진 미완성 항목" 반영하여 테스트 우선순위 결정
     없으면: 스킵 (경고 없음)
금지: sprint_contract/handoff 없다고 테스트를 건너뛰거나 무조건 PASS 처리
```

## 재개 지원 (result.json 프로토콜)

```yaml
재개_지원 (result.json 프로토콜):
  진입_시:
    1. work/ 디렉토리 생성: mcp__oio__bash_exec(command='mkdir -p $HOME/.claude/session-env/${UUID}/work')
    2. ★현재 conv_id 획득 (게이트 판정 기준 — 3번보다 먼저 수행한다):
       mcp__oio__bash_exec(command='cat $HOME/.claude/session-env/${UUID}/conv_id')
       ⚠️ conv_id 파일 자체도 옛 사이클 값이 잔류할 수 있다. 파이프라인이 주입한
          현재 대화ID(프롬프트 명시값)가 있으면 그 값을 우선한다.
    3. 기존 result.json 확인: mcp__oio__file_read(path="$HOME/.claude/session-env/${UUID}/work/otest-1_result.json")
    4. ★conv_id 대조 게이트 (L-670 — Phase 스킵 판정보다 먼저 통과해야 한다):
       저장된 conv_id == 현재 conv_id  → 같은 작업의 중단분이다. 5번 스킵 판정으로 진행한다.
       저장된 conv_id != 현재 conv_id  → ★옛 사이클 잔류물★이다. 파일 내용을 전부 무시하고
                                          전 Phase를 새로 수행한다.
       conv_id 필드 부재 (구 스키마)   → ★잔류물로 간주★한다. 위와 동일하게 전 Phase를 수행한다.
       ⚠️ 무시 판정 시 그 사실을 1줄로 출력한다 — 예: "⚠️ [잔류물 무시] otest-1_result.json
          conv_id={저장값|부재} ≠ 현재 {현재값} — 전 Phase를 새로 수행한다."
       ⚠️ 옛 사이클의 "테스트 통과" 기록을 그대로 믿고 스킵하면 검증 없이 통과 판정이 나간다.
    5. phases_completed 확인 → 완료된 Phase 스킵
       - "phase1_infra" 포함 + evidence/build_ok mtime 유효 → Phase 1 스킵
       - "phase2_verify" 포함 → Phase 2 스킵
       - "phase3_evidence" 포함 → Phase 3 스킵 (이미 완료)
    6. evidence 파일 mtime 재검증: stale evidence 방지

  각_Phase_완료_시:
    원칙: 디스크 먼저, SendMessage 나중 — result.json 저장 완료 후에만 완료 통보
    ★conv_id 필수 필드 — 매 저장마다 현재 대화ID를 반드시 포함한다. 누락하면 다음 사이클이
      이 파일을 자기 것으로 오인해 검증을 통째로 스킵한다 (L-670 재발).
    mcp__oio__file_write(path="$HOME/.claude/session-env/${UUID}/work/otest-1_result.json", overwrite=true, content=JSON)
    Phase1 완료: { "agent":"otest-1", "conv_id":"{현재 대화ID}", "status":"partial", "phases_completed":["phase1_infra"], "phase_details":{"phase1_infra":{...}} }
    Phase2 완료: { ..., "conv_id":"{현재 대화ID}", "phases_completed":["phase1_infra","phase2_verify"], "phase_details":{...} }
    Phase3 완료: { ..., "conv_id":"{현재 대화ID}", "status":"completed", "phases_completed":["phase1_infra","phase2_verify","phase3_evidence"] }
```

# otest — 2단계 테스트 라우터

## 전체 구조

```
Phase 1 (인프라 검증): otest_build + otest_run + otest_log
  → "빌드되고 실행되나?"

Phase 2 (구현 검증): otest_make + otest_ui + otest_log
  → "계획대로 구현됐나?" (acceptance_criteria.json 대조)
```

## 자원 축 (데스크톱 / 모바일) — 담당 범위 판정 (2026-10-04)

```yaml
배경: otest 는 "자원 축당 1개"다. 변경 범위에 데스크톱과 모바일이 둘 다 있으면 메인이
      데스크톱 otest(otest-N)와 모바일 otest(otest-m-N)를 병렬 spawn 한다 (ok_pipeline 3단계 참조).
      한 otest 가 두 축을 모두 검증하면 병목이 되므로 이 분리가 기본이다.
축_판정: 자기 이름으로 정한다 (hooks/lib/otest_axis.sh 와 동일 규칙)
  otest-m-{N} / otest-mobile-{N} / 접미 -m·-mobile(otest-{임의}-m) → 모바일 축
  그 밖의 otest*                 → 데스크톱 축
데스크톱_축_otest:
  - 데스크톱 앱·빌드 산출물·화면만 다룬다. otest_ui 에서 모바일 서브스킬(otest_mobile)은 호출하지 않는다
    (메인이 모바일 otest 를 따로 spawn 했을 때). 모바일 otest 가 없는데 모바일 변경이 있으면 메인에 보고.
  - 완료 마커: evidence/otest_done
모바일_축_otest:
  - 진입 즉시 evidence/otest_m_started 생성 (내용 = 시각 1줄). odone 게이트가 이것으로 모바일 축 존재를 안다.
  - 에뮬레이터·실기기·adb·APK 만 다룬다. Phase 1 은 모바일 빌드·설치·기동만, Phase 2 UI 는 Skill('otest_mobile').
    otest_mobile 은 라우터다 — 실기기 연결 시 otest_mobile_phone, 없으면 otest_mobile_emulator 로 보낸다(대형 태블릿 항목은 emulator 명시 호출).
    모바일 에뮬레이터 시험은 기본적으로 Skill('otest_mobile_emulator_bg')(헤드리스, 사용자 화면에 창 노출 금지).
  - 데스크톱 앱 빌드·기동·종료, 데스크톱 화면 조작 금지.
  - 완료 마커: evidence/otest_done_m — ★otest_done 은 만들지 말 것★ (데스크톱 게이트를 거짓으로 연다)
웹_축_otest (모바일웹 — 데스크톱/모바일 축과 병렬, 이름 otest-w-{N} / 접미 -w):
  - 진입 즉시 evidence/otest_w_started 생성 (내용 = 시각 1줄). 웹 UI 시험은 Skill('otest_mobileweb') 에 위임한다.
  - 앱 화면 변경이 변경 범위에 있으면 웹 축의 동기화(parity) 검증이 필요하다. 웹이 아직 구축되지 않았으면 N/A 로 정직 보고하고 PASS 로 처리하지 않는다.
  - 데스크톱 앱·모바일 앱(adb) 조작 금지. 공유 자원 규칙은 다른 축과 동일하다.
  - 완료 마커: evidence/otest_done_w — ★otest_done / otest_done_m 은 만들지 말 것★ (다른 축 게이트를 거짓으로 연다)
공유_자원 (축이 달라도 겹치는 것 — 위반 시 상대 otest 결과가 무효가 된다):
  - 공용 서버 재기동·재배포·설정 변경 금지 → 필요 시 메인에 SendMessage 요청 (메인이 조정 후 1회 수행)
  - 테스트 데이터 정리 목록은 evidence/test_data_cleanup.list 하나에 "축 키" 형식으로 append 만 한다.
    정리 실행은 데스크톱 otest 가 모바일 완료 확인(메인 경유) 뒤 1회 (모바일 단독이면 모바일 otest).
  - 상대 축이 만든 테스트 데이터·DB 행 수정/삭제 금지. 같은 레코드를 동시에 쓰는 시나리오 금지.
단독_실행: 축 하나만 spawn 된 경우에도 위 이름·마커 규칙은 그대로다 (모바일 단독 = otest-m-1 + otest_done_m).
```

### QA 단계 축 (선언 프로젝트 한정)

> 사용자 지시(2026-10-10): "앞으로도 qa서버까지는 테스트를 진행하도록 하라. 다만 운영db와 연계되어있으므로 조심하고 최소한의 테스트만 진행하고 테스트전으로 완벽하게 되돌릴수있는 테스트만 진행하여야한다."

```yaml
적용_조건: 프로젝트에 QA(운영 데이터 연계) 단계 선언 `.claude/qa_tier.json` 이 있을 때만. 없으면 이 절은 무시한다.
원칙: 시험은 개발 PASS 뒤 QA 까지 진행한다. 단 최소화하고, 시험 전 상태로 완전 원복할 수 있는 시험만 한다.
최소화:
  - 핵심 경로를 1회만 잰다. 반복·회귀 전수 시험은 개발 단계에서 끝낸 것으로 본다.
  - 쓰기 없이 증명할 수 있으면(읽기 전용 조회·바이너리 동일성·개발 PASS 증거) 그 방식을 우선한다.
완전_원복_판정_4요건 (하나라도 못 채우면 그 항목은 시험하지 않는다):
  1. 시험 전 스냅샷(대상 표의 COUNT·행 해시, 허용 표는 AUTO_INCREMENT 포함)
  2. 시험 표식이 붙은 행만 생성한다
  3. 시험 후 그 행을 삭제·원복한다
  4. 전후 COUNT·행해시(+허용 표의 AUTO_INCREMENT)가 동일함을 실측한다
금지:
  - 공유 설정, 실업무 행, 타 직원 계정 사용
  - 활성 공유 표에 행을 남기는 시험(AUTO_INCREMENT 는 되돌릴 수 없다) — "원복 불가"로 제외한다
  - 원복을 위한 추가 쓰기로 불일치를 덮는 행위 (불일치는 PARTIAL 로 보고한다)
원복_불가_항목: 시험에서 제외하고 사유를 기록한다. 제외 목록은 원복 판정표에 남긴다.
담당_분리:
  - 스냅샷·전후 비교는 1명(서버·DB 축)이 단독 소유한다. 다른 축은 스냅샷을 만들거나 DB 를 직접 쓰지 않는다.
  - 같은 계정을 두 단말에서 동시에 쓰지 않는다 (PC·모바일은 직렬, 서버 API 축은 병렬 가능).
증거: evidence/qa_test_done 마커 (형식은 otest_verify "QA 단계 검증" 절).
  마커가 없거나 전후 불일치 PARTIAL 이면 DONE 전이가 차단된다. 면제(SKIPPED)는 원복 시나리오 판정에서 빠진 항목에만 기록한다 — 사람 판단 없음, 사유를 보류 목록에 남긴다.
```

## tier별 실행 범위

```yaml
o2 (obr alias): Phase 1만 — 빌드+배포+기동 확인
o3~o5:           Phase 1 + Phase 2 전체
```

## 실행 흐름 (3단계 — 순차 필수)

```yaml
otest_3단계_구조:
  0단계: 배정 범위 대조 — collab_board.py scope-check (o3+ 다중 odev, file_assignment.json 이 있을 때)
    "odev 가 배정받은 파일만 바꿨나?"
    git -C <작업 폴더> diff --name-only <rollback_hash> 결과와 git ls-files --others --exclude-standard 결과를 합쳐
      python3 <AI>/.claude/scripts/collab_board.py scope-check --assign $HOME/.claude/session-env/${UUID}/file_assignment.json --changed -
    rc=0 PASS → 1단계 진행 / rc=1 FAIL(배정 밖·중복 소유·다른 팀원 파일 변경) → 위반 파일 목록과 함께 team-lead 에 역라우팅 보고(otest 대기)
    rc=3(인자 오류)·배정표 부재 → 경고만 남기고 1단계 진행(차단 아님)
    ok_pipeline "odev 완료 후 0.5" 의 리드 대조와 같은 명령이며, otest 가 독립 평가자로 한 번 더 확인한다.

  1단계: Skill('otest_infra') — Phase 1 인프라 검증
    "빌드되고 실행되나?"
    otest_build → otest_run → otest_log
    FAIL → odev 역라우팅 (otest 대기)
    
  2단계: Skill('otest_verify') — Phase 2 구현 검증
    "계획대로 구현됐나?"
    otest_make + otest_ui + otest_log
    acceptance_criteria.json auto_script 실행
    FAIL → odev/oplan 역라우팅 (otest 대기)
    
  3단계: Skill('otest_evidence') — 최종 검수
    "요구사항이 전부 완료되었는가?"
    계획서/TODO/체크리스트 1:1 대조
    evidence 무결성 검증 + spot check
    FAIL → 역라우팅 (otest 대기)
    PASS → evidence/otest_done 생성 → 완료 보고

3단계 모두 PASS → odone 진입 가능
어느 단계든 FAIL → otest 대기 + 역라우팅 (RETEST 루프)

o2 예외: otest_infra만 실행 (obr 대체), otest_verify/otest_evidence 미실행
```

---

## Phase 1: 인프라 검증 ("빌드되고 실행되나?")

```yaml
Phase_1A_빌드:
  호출: Skill('otest_build')  # obuild 통합 빌드 스킬
  목적: 서버+클라이언트 병렬 빌드
  성공: build_ok 증거 생성
  실패: odev 역라우팅

Phase_1B_배포:
  호출: Skill('otest_run')    # orun 통합 실행/배포 스킬
  목적: 서버 우선 → 헬스체크 → 클라이언트 순차 배포
  성공: deploy_ok + run_ok 증거 생성
  실패: odev 역라우팅

Phase_1C_로그:
  호출: Skill('otest_log')
  목적: 기동 로그 ERROR/WARNING 검증
  성공: log_ok 증거 생성
  이상감지: odev 역라우팅
```

## Phase 2: 구현 검증 ("계획대로 구현됐나?")

```yaml
Phase_2A_Backend:
  호출: Skill('otest_make')
  목적: acceptance_criteria.json category=backend|api|db 항목 검증
  성공: make_ok 증거 생성
  실패:
    실행_오류: odev 권고
    결과_불일치: oplan 권고

Phase_2B_Frontend:
  호출: Skill('otest_ui')
  적용: ui_touched.json.touched 값 우선 (true=실행 / false=SKIP /
        user_override=true는 무조건 실행 / 부재 시 git diff 폴백)
  목적: acceptance_criteria.json category=frontend 항목 검증
  성공: ui_test_done 증거 생성
  실패:
    실행_오류: odev 권고
    결과_불일치: oplan 권고

Phase_2C_종합로그:
  호출: Skill('otest_log')
  목적: Phase 2 전체 실행 후 종합 로그 분석
  이상감지: odev 역라우팅
```

## otest_verify 외부 리뷰 (o4~o5 전용 — otest_verify 판정 전)

```yaml
otest_verify_외부리뷰 (o4~o5 전용):
  시점: otest_verify 판정 전 (Phase 2 완료 후)
  조건: tier가 o4 또는 o5일 때만 실행 (o3 이하 스킵)
  순서:
    1차: Skill('codex:adversarial-review') — 구현의 설계/접근방식 도전적 리뷰
    2차: Skill('codex:review') — 일반 품질/버그 리뷰
  출력: 두 리뷰 결과를 otest_verify 최종 판정에 반영
  목적: 이종 AI(GPT) 관점에서 구현 품질 이중 검증
```

---

## 역라우팅 시 otest 대기 프로토콜

```yaml
otest_FAIL_대기_진입:
  조건: Phase 1 또는 Phase 2 실패 → odev/oplan 역라우팅 발생
  동작:
    1. 종료하지 않고 대기 상태 진입 (idle 전환 금지)
    2. 현재 결과 스냅샷 저장
       경로: $HOME/.claude/session-env/${UUID}/evidence/test_snapshot_v{N}.json
       N = 역라우팅 카운터 현재값
    3. ok_pipeline이 odev/oplan 완료 후 SendMessage("RETEST") 전송 대기

RETEST_수신_프로토콜:
  트리거: ok_pipeline → SendMessage("RETEST")
  동작:
    1. 이전 스냅샷 (test_snapshot_v{N-1}.json) 로드
    2. Phase 1부터 재실행
    3. 신규 결과와 이전 스냅샷 diff 비교
    4. 분류:
       개선: 이전 실패 항목 → PASS 전환
       유지: 동일 실패 패턴 지속 (카운터 누적)
       회귀: 이전 PASS 항목 → FAIL 전환 (긴급)
    5. 회귀 감지 시: 회귀 항목을 명시해 즉시 oplan 역라우팅 (사람 대기 없음 — 최종 보고에 회귀 항목 기록)

스냅샷_누적:
  test_snapshot_v1.json: 1차 FAIL 시
  test_snapshot_v2.json: RETEST 후 FAIL 시
  ...
```

## 역라우팅 에스컬레이션 (RLHF Evidence-Gate — o3+ 전용)

```yaml
적용: o3~o5만 (o2는 obr만)

에스컬레이션_정책:
  1~2회: odev 자동 역라우팅 (구현 버그)
  동일항목_2연속: oplan 에스컬레이션 (설계 재검토)
  3~4회: oplan 역라우팅
  5회~: 메인 자율 판정 — 이전과 다른 접근법을 강제해 oplan 역라우팅 (사람 대기 없음)
  10회: 강제 중단 (EARLY_TERM)

Evidence_Gate (odone 진입 전 hook 물리 차단):
  Layer_1 (hook — otest_done_guard.sh):
    - evidence/build_ok: exit_code=0 필드 존재
    - evidence/make_ok: criteria_results 배열 + must 전부 PASS
    - evidence/ui_test_done: UI 변경 시 필수
    - evidence/otest_done: 전체 완료 마커
    - 미충족 시: odone spawn 물리 차단 (exit 2)
  Layer_2 (otest_verify):
    - auto_script 재실행으로 결과 재확인
    - curl_log_path 파일 존재 + expected 대조
    - 미충족 시: 역라우팅 신호

auto_script_프레임워크:
  실행: acceptance_criteria.json의 각 must 항목 auto_script를 공용 CLI 로 실행 (직접 dash 실행 금지 — bash_exec 는 dash 라 $'\r' 등 오판)
    bash "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/goal_autoscript_run.sh" --criteria <acceptance_criteria.json> --timeout N [--id <ID>]
    rc 0=전부 PASS / 1=FAIL / 3=UNDET·NOSCRIPT·비정상 (rc≠0 은 전부 미통과)
  sandbox: curl, jq, python3, grep, test 만 허용
  retry: 2회 재시도 후 FAIL 확정 (환경 노이즈 대응)
  결과: exit code 0 = PASS, 그 외 = FAIL (에이전트 주관 배제)
  coverage: must 항목 중 auto_script 보유율 80%+ 필수

Canary_Test:
  목적: 에이전트의 기계적 PASS 처리 감지
  방법: acceptance_criteria에 "expected_result=FAIL"인 항목 1개 포함
  판정: canary가 PASS 반환 → 에이전트가 실제 검증 안 하고 전부 PASS 처리한 것 → 전체 FAIL + 역라우팅

실패_추적 (reroute_history.json):
  저장: $HOME/.claude/session-env/${UUID}/evidence/reroute_history.json
  형식: [{"round":1, "failed":["AC-001","AC-003"], "category":"logic_error", "action":"odev"}]
  동일_판정: 같은 criteria ID + 같은 에러 카테고리 = "동일 항목"
  2연속_동일: oplan 에스컬레이션

evidence_write_path:
  원칙: evidence/ 경로는 otest 서브스킬(otest_build/otest_run/otest_make/otest_ui)만 쓰기 허용
  odev/oplan 에이전트가 evidence/ 직접 생성 시 무효 처리

acceptance_criteria_immutable:
  원칙: oplan 생성 후 acceptance_criteria.json 수정 금지
  보호: oio intent lock으로 잠금
```

---

## 수정 대상 자동 감지

```yaml
단일_프로젝트_수정: 해당 프로젝트만 빌드&배포&테스트
공유_라이브러리_수정:
  범위: 공유 라이브러리 참조하는 모든 프로젝트 (전체 대상)
  Phase_1: 전체 프로젝트 빌드 필수
  Phase_2: 영향받는 모든 프로젝트 검증 필수
    - 빌드 성공 ≠ 런타임 정상 (시그니처 호환이어도 동작 변경 가능)
  공유라이브러리_영향도_판정:
    매핑_위치: PROJECT.md의 dependencies 또는 INFRA.md 의 library_references
    판정_절차: git diff HEAD → 공유 라이브러리 파일 감지 → 영향받는 프로젝트 목록 결정
복수_프로젝트_수정: 해당 프로젝트들 모두
감지_방법: git diff로 변경 파일 경로 → INFRA.md 프로젝트 매핑
```

## Bash 명령어 실행 규칙

> **유일 출처**: 빌드/배포/테스트 시 Bash 실행 규칙은 이 섹션에서만 정의.
> ⚠️ **필수**: 모든 셸 명령은 `mcp__oio__bash_exec` 전용. Claude 내장 `Bash` 도구 사용 시 `write_guard.sh`가 즉시 차단.

```yaml
도구_규칙:
  셸_명령: mcp__oio__bash_exec (유일한 허용 도구)
  파일_읽기: mcp__oio__file_read
  파일_수정: mcp__oio__file_edit / mcp__oio__file_write
  금지: Claude 내장 Bash/Read/Edit/Write 도구 — write_guard.sh 물리 차단

절대_금지: "&&", "||", ";", "|" 연산자 사용한 명령어 체이닝
규칙:
  - 각 명령어를 별도 mcp__oio__bash_exec 호출로 분리
  - 독립 작업은 동일 메시지 내 병렬 호출
  - 순차 작업은 별도 메시지로 분리
  - 1분+ 작업: run_in_background: true

spawn_후_sleep_금지 (L-143/L-I004):
  - 에이전트 spawn(Task 도구) 후 sleep 명령 절대 금지
  - spawn 후 텍스트 출력만 → 턴 종료 → 메시지 자동 배달
  - spawn 후 pane 상태 폴링도 금지 (완료는 SendMessage로 수신)

JSON_파싱 (L-I002):
  - jq 사용 시 반드시 single quote로 필터 감싸기
  - jq 첫 시도 실패 시 즉시 python3 fallback 전환
  - 복잡한 JSON 변환은 처음부터 python3 사용

단일턴_내_병렬_도구_호출_주의 (I-007):
  - 의존 관계가 있는 도구 호출은 반드시 순차 실행
  - 안전한 병렬: Read+Read, Grep+Grep (읽기 전용)
  - 위험한 병렬: Edit+Edit(같은 파일), Bash(hook 차단 가능)+Edit
```

---

## TDD 강제 규칙 (해당 시)

> 상세: [references/TEST_PROCEDURES.md](references/TEST_PROCEDURES.md) — TDD RED/GREEN/REFACTOR 절차, 합리화 차단, 에러 수집/실패 보고

```yaml
적용_조건: 단위 테스트 프레임워크 존재 시 (xUnit, NUnit 등)
Iron_Law: 실패하는 테스트 없이 프로덕션 코드 작성 금지
프로젝트별_예외: xUnit 미사용 프로젝트는 otest_run_{project}의 검증 방법이 TDD 대체
```

## 오류 실시간 기록

```yaml
시점: 빌드/런타임 오류 발생 즉시
대상: $HOME/.claude/session-env/${UUID}/logs/error_{대화ID}.md (대화ID = cat $HOME/.claude/session-env/${UUID}/conv_id)
형식: |
  ## [otest-Phase{1|2}] $(date -Iseconds)
  - 오류: {에러 메시지}
  - 해결: {해결 방법 | 미해결}
```

## 정본 참조

시험 자산과 시험 문서의 위치·규칙은 `Skill('ocanon')` 이 정본이다. plan root·test_root 가 없는 프로젝트는 이 절을 건너뛴다.

1. **시험 전 읽기**: 계획서 `## 정본 참조` 절의 `시험 자산`(`<test_root>/README.md`)과 시험계획·케이스(plan `test_plan`·`test_cases`)를 `mcp__oio__file_read` 로 읽고, 이미 있는 스크립트·시나리오를 먼저 재사용한다.
2. **판정 규칙 사전 고정**: 합격 기준·판정 규칙은 결과를 보기 전에 정한다. 회차와 무관한 규칙만 `<test_root>/<축>/judge/rules_*.md` 로 남긴다.
3. **재사용 소스 보존**: 이번 시험에 쓴 measure·judge·record 스크립트, 자동화 시나리오, 픽스처·기대값, 회귀용 재현 스크립트 중 다시 쓸 가치가 있는 것만 test_root 에 둔다. `<test_root>/README.md` 색인표에 경로·용도·재사용 이유(K1|K2|K3)·실행 명령·마지막 사용일을 적는다. 이유 칸을 비우지 않는다.
4. **남기지 않을 것**: 결과 데이터·스크린샷·콘솔 출력(→ logs·archive), 1회성 탐침, 판 사본(`_v1`·`_r2`·`_old`), 실계정·토큰·실서버 주소가 든 파일은 test_root 에 두지 않는다.
5. **시험 문서**: o3+ 새 기능이면 시험계획·케이스를 만들거나 고친다. 결과서(`test_report`)는 회차 요약·남은 FAIL·증거 위치만 쓴다.
6. **보존 판정 기록**: 남긴 자산은 result json 에 `reusable_assets:[{path,area,reason:"K1|K2|K3 …"}]` 로 적는다. 없으면 `"reusable_assets": []` 와 `"reusable_assets_note": "해당 없음"` 을 적는다. 판정 기준은 `ocanon/references/ASSET_RULES.md` 다.

## 시험 산출물 수명 (임시 루트 · 마지막 정리)

시험이 만든 스크립트 결과·산출물·임시파일은 otest 마지막에 정리한다. 판정은 `${HARNESS_HOME:-$HOME/.harness}/current/scripts/test_artifacts.py` 한 곳에 있고, 기본은 dry-run 이며 `--apply` 일 때만 삭제한다.

```yaml
begin (시험 시작 전 1회):
  mcp__oio__bash_exec(command='python3 -B ${HARNESS_HOME:-$HOME/.harness}/current/scripts/test_artifacts.py begin --uuid ${UUID} --project "<프로젝트 루트>"')
  효과: 세션 전용 임시 루트(WSL /tmp/otest-<uuid 앞 8자>, Windows TEMP 아래 otest-<uuid 앞 8자>)와 ledger 를 만든다.
  begin 을 잊어도 sweep 은 이름 규칙과 pipeline_start_time 으로 동작한다.

run (시험 명령 래핑):
  mcp__oio__bash_exec(command='python3 -B ${HARNESS_HOME:-$HOME/.harness}/current/scripts/test_artifacts.py run --uuid ${UUID} -- <시험 명령>')
  효과: TMPDIR·TEMP·TMP 를 세션 임시 루트로 돌려 실행하고 rc 를 그대로 돌려준다. 시험 스크립트가 임시파일을 공유 TEMP 가 아니라 세션 루트에 쌓게 하는 것이 목적이다.
  고정 경로에 직접 만드는 산출물은 register 로 등록한다.
    python3 -B ${HARNESS_HOME:-$HOME/.harness}/current/scripts/test_artifacts.py register --uuid ${UUID} <경로…>

sweep (otest 마지막 — 결과 파일 저장·완료 통보 직전):
  mcp__oio__bash_exec(command='python3 -B ${HARNESS_HOME:-$HOME/.harness}/current/scripts/test_artifacts.py sweep --uuid ${UUID} --project "<프로젝트 루트>" --apply --budget 60')
  끝줄: TEST_ARTIFACTS removed=<n> bytes=<n> remaining=<n> unowned_new=<n>
  삭제 대상(이 셋만): ① 세션 임시 루트 ② register 로 등록한 경로 ③ 자기 worktree 안 git 미추적 1회성 패턴(test-results·playwright-report·.pytest_cache·htmlcov·__pycache__·*.tmp·otest_*)이면서 사이클 시작 이후 생성분.
  보고만(삭제 안 함): 공유 TEMP·/tmp 의 미등록 신규 항목(unowned_new). 타 세션·도구 것일 수 있으므로 지우지 않고 결과 파일에 적어 사용자에게 알린다.
  remaining>0 이면 같은 명령을 한 번 더 실행한다. 그래도 남으면 결과 파일에 남은 경로를 적고 진행한다(파이프라인 차단 금지).
  스크립트 부재·rc≠0 은 결과 파일에 1줄 기록하고 진행한다(fail-open).

보존 (sweep 이 건드리지 않는다):
  - 증거: $HOME/.claude/session-env/${UUID}/ 아래 evidence·logs·work·plans
  - 정본: plan/ · test_root · tools_root · .claude/ · .git
  - 위 3절 "정본 참조" 의 reusable_assets 로 test_root 에 남긴 자산

역할 분담 (정리는 3중, 모두 같은 스크립트):
  1. otest 마지막(이 절) — 시험 직후 자기 산출물 정리
  2. odone_cleanup — 프로젝트 작업트리 임시파일 정리 시 sweep 한 번 더(누락분 회수)
  3. ofinish 4-0a — harness_cleanup.py --scope self 가 sweep 을 자동 호출(최종 안전망)
  역라우팅으로 otest 를 다시 돌리면 다음 마지막 단계에서 다시 sweep 한다. ROOF 진행 중에는 ofinish 쪽 삭제가 0건이므로 otest 마지막 sweep 이 유일한 정리 지점이다.
```

## 임시 파일 위치 (단계별 임시 폴더)

에이전트가 직접 쓰는 임시 파일(시험용 스크립트·결과·임시 로그·임시 빌드물)은 `python3 -B "${HARNESS_HOME:-$HOME/.harness}/current/scripts/stage_tmp.py" ensure test --uuid ${UUID}` 가 돌려준 `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${UUID}/work/tmp/test` 에만 둔다.
저장소·프로젝트 루트·`/mnt/c` 에 만들지 않는다. 재사용할 시험 자산만 test_root 로 승격한다.
역할 차이는 이렇다. stage_tmp 는 에이전트가 직접 쓰는 임시 파일 위치이고, 위 test_artifacts.py 는 시험 프로세스가 만드는 임시 파일 위치(TMPDIR 리디렉션)이다. 둘을 합치지 않는다.
사이클 끝 ofinish 4-0a 가 `work/` 를 지운다. 이 안내는 문서 규칙이며 물리 강제는 없다.

팀원은 자기 전용 임시 폴더를 쓴다. `python3 -B "${HARNESS_HOME:-$HOME/.harness}/current/scripts/stage_tmp.py" ensure test --uuid ${UUID} --agent <자기 에이전트명>` 가 돌려준 `work/tmp/test/<자기 에이전트명>/` 한 곳에만 임시 파일을 둔다.
- `work/` 직속에 임의 이름의 폴더·파일을 만들지 않는다. `work/` 직속은 `{에이전트명}_result.json`·`{에이전트명}_handoff.md`·`respawn/`·규칙 문서처럼 정해진 보존물만 허용한다.
- 결과·인계처럼 보존해야 하는 파일은 위 정해진 보존 경로에만 쓴다. 임시 폴더에 두면 정리 대상이 된다.
- 작업을 마칠 때(완료 통보 직전) 자기 임시 폴더를 비운다. `python3 -B "${HARNESS_HOME:-$HOME/.harness}/current/scripts/stage_tmp.py" clean test --uuid ${UUID} --agent <자기 에이전트명>` 를 쓴다. 다른 팀원·다른 세션의 임시 폴더는 읽지도 지우지도 않는다.

## 결과 파일 저장

```yaml
시점: 메인에게 완료 통보 직전
파일명: $HOME/.claude/session-env/${UUID}/logs/otest_{대화ID}.md
대화ID 획득: cat $HOME/.claude/session-env/${UUID}/conv_id

포함_내용:
  - Phase 1 결과: 빌드 성공/실패 + 오류 목록 + 기동 확인
  - Phase 2 결과: Backend 검증 (otest_make) + Frontend 검증 (otest_ui) + 종합 로그
  - 스냅샷 비교 기록: diff 결과 (RETEST 수행 시)
```

## 완료 통보 (절대 생략 금지)

```yaml
시점: 결과 파일 저장 직후
방법: SendMessage(to:"{리더명}", message:"otest 완료 — $HOME/.claude/session-env/${UUID}/logs/otest_{대화ID}.md\n{요약 3줄}", summary:"otest 검증 완료")
마지막_줄: "📊 spawn_stats: team=N sub=N task=N"

금지:
  - 결과 파일 없이 완료 통보
  - 완료 통보 없이 idle 전환
```

## 실패 보고 (Phase 실패 시 — 절대 생략 금지)

```yaml
시점: Phase 실패 확정 즉시 (자체 재시도 포함 최종 실패)
방법: SendMessage(to:"{리더명}", message:"otest 실패 — Phase:{1|2}\n원인:{원인 1줄 요약}\n라우팅 권고:{odev|oplan}\n상세:$HOME/.claude/session-env/${UUID}/logs/error_{대화ID}.md", summary:"otest 실패 Phase {N}")

라우팅_권고_기준:
  Phase 1 (인프라) 실패 → odev (빌드/배포 수정 필요)
  Phase 2 (구현) 실패 세분화:
    실행_오류 (크래시, 500 에러, timeout): odev (구현 버그)
    결과_불일치 (기능 누락, 설계 오류): oplan (요구사항 재검토)
    회귀_감지: oplan (회귀 항목 명시 — 사람 대기 없음)

금지:
  - 실패 보고 없이 자체 재시도 무한 반복
  - 실패 보고 없이 idle 전환
  - 라우팅 권고 누락
```

## Rate Limit Fallback 절차 (L-306)

```yaml
적용_조건: otest 팀에이전트 spawn 시 API rate limit으로 spawn 불가

fallback_절차:
  1. 팀에이전트 spawn 실패 확인 (rate limit 오류 메시지 확인)
  2. 메인이 직접 grep/cat 검증 수행 (otest_log 상당 역할)
     - 빌드 로그: grep -E "error|warning" {빌드_로그_경로}
     - 런타임 로그: grep -E "ERROR|FATAL|Exception" {런타임_로그_경로}
     - 구현 검증: grep -rn "{검증_패턴}" {대상_경로}
  3. 검증 결과를 evidence 파일로 직접 생성
  4. otest_done 생성 후 완료 처리

제약:
  - rate limit fallback은 팀에이전트 spawn 완전 불가 시만 허용
  - 가능하면 팀에이전트 spawn 우선 (fallback은 최후 수단)
  - fallback 사용 시 완료 통보에 "rate limit fallback 적용" 명시

금지:
  - rate limit 여부 미확인 상태에서 fallback 먼저 시도
  - fallback 결과를 정식 otest_verify 결과와 동등하게 취급 (검증 범위 축소 인지)
```

## Python/스크립트 기반 프로젝트 otest 예외 처리 (L-321)

```yaml
적용_조건: Python, 쉘 스크립트, MCP 서버 등 .NET 빌드 파이프라인이 없는 프로젝트

문제:
  - otest_done_guard.sh는 evidence/otest_done 파일 존재를 요구
  - .NET 빌드 파이프라인이 없으면 otest_infra(build/run/log)가 정의되지 않아 증거 생성 불가
  - L-290 교훈으로 기록됐으나 강제화 없어 재발(L-321)

처리_방침 (team-lead 판단 기반):
  방법1_smoke_test (권장):
    - Python: python3 -c "import {모듈명}" 임포트 검증
    - MCP 서버: 프로세스 기동 확인 (ps aux | grep {서버명})
    - tool 호출 smoke test: 핵심 도구 1~2개 직접 호출 + 정상 응답 확인
    - 검증 완료 시 team-lead가 직접 evidence 파일 생성:
        mcp__oio__file_write(path="$HOME/.claude/session-env/${UUID}/evidence/otest_done", content="python-smoke-test: PASS")
    - 이후 정상 odone 진입 가능

  방법2_team-lead_승인 (방법1 불가 시):
    - team-lead가 "Python 프로젝트 otest 생략 승인" 명시
    - 직접 evidence 파일 생성 후 odone 진입

금지:
  - otest 단계 없이 DONE 진입 시도 (otest_done_guard가 차단)
  - smoke test 없이 "Python이므로 otest 해당 없음" 선언 후 진입

기록: L-290(2026-03-29) + L-321(2026-04-08)
```

## 사용자 인터럽트 대응

```yaml
사용자_인터럽트_대응:
  원칙: otest 단계는 완주 우선 — 현재 Phase 완료 후 ok로 에스컬레이션
  A_질문: 직접 답변 (otest 중단하지 않음)
  B_수정요구: 현재 Phase 완료 후 ok로 에스컬레이션 (역라우팅 또는 새 파이프라인)
  C_새작업: otest 완료 후 ok로 에스컬레이션
```

## shutdown_request 수신 시 행동

> shutdown_request 수신 즉시 approve 응답 + 작업 중단. 상세: ok SKILL.md 참조.

---

## 증거파일 생성 책임 매트릭스 (M-03)

| 증거파일 | 생성 주체 | 생성 시점 | 내용 |
|---------|----------|----------|------|
| build_ok | otest_build | 빌드 성공 직후 | 빌드 로그 경로 + 타임스탬프 |
| deploy_ok | otest_run | 배포 성공 직후 | 배포 대상 + 타임스탬프 |
| run_ok | otest_run | 기동 확인 직후 | 헬스체크 결과 |
| log_ok | otest_log | 로그 분석 완료 직후 | ERROR 건수 + 이상 여부 |
| make_ok | otest_make | Backend 검증 통과 직후 | API/DB 검증 결과 요약 |
| ui_test_done | otest_ui | Frontend 검증 완료 직후 | 스크린샷 경로 + 비교 결과 |
| otest_done | otest (메인) | 모든 서브 증거 확인 후 | 전체 테스트 결과 종합 |

```yaml
원칙:
  - 각 서브스킬이 자기 증거를 직접 생성 (메인이 대리 생성 금지)
  - otest 메인은 서브 증거 존재 확인 → otest_done 생성
  - 증거파일 미생성 시 해당 서브스킬 재실행 (메인이 판정)
  - 증거파일 경로: $HOME/.claude/session-env/${PIPELINE_UUID}/evidence/
```

## otest 완료 증거파일 생성 (필수 — L-241)

### ⚠️ 필수: otest 완료 전 evidence 마커 생성 (물리 차단 적용)

SendMessage로 완료 보고 **전에** 반드시 evidence/otest_done 마커를 생성해야 함.
미생성 시 PreToolUse:SendMessage hook(`PreToolUse_SendMessage_otest.sh`)이 물리 차단.

```python
mcp__oio__file_write(
  path="$HOME/.claude/session-env/${PIPELINE_UUID}/evidence/otest_done",
  content="PASS {ISO타임스탬프}",
  overwrite=True
)
```

- 시점: Phase 1 완료 후(o2) 또는 Phase 2 완료 후(o3~o5), 완료 보고(@team-lead SendMessage) 직전
- 목적: otest_done_guard.sh hook이 이 파일(evidence/otest_done)로 otest 수행 여부 검증
- 미생성 시: odone spawn 시 hook에 의해 물리 차단됨 + 완료 SendMessage도 차단됨
- o2_분류: Phase 1만 실행 → Phase 1 완료 후 otest_done 생성 (Phase 2 불필요)
- ★goal 사이클(goal.json locked + cNNN_gate.py)★: 마커 생성 ★전★ `python3 .claude/skills/otest_make/scripts/verify_crud_executed.py --uuid ${PIPELINE_UUID} --emit-from-goal --before-stage odone` 1회(otest_verify 2단계). `--before-stage odone` 는 판정 시점을 odone 진입 전으로 고정하기 위해 명시한다.
  rc 0 → content "PASS …" / rc 1(make_partial) → content "PARTIAL {미통과 id 나열}" (PASS 금지) / rc 3 → 마커 생성 금지, 원인 해소 후 재실행.
- ★모바일 축 otest(otest-m-N)는 위 경로의 파일명을 `otest_done_m` 으로 바꿔 생성한다★ — otest_done 생성 금지.
  두 hook 모두 이름으로 축을 판정해 모바일 축에는 otest_done_m 을 요구한다 (본 문서 "자원 축" 절).
- ★웹 축 otest(otest-w-N)는 파일명을 `otest_done_w` 로 바꿔 생성한다★ — otest_done / otest_done_m 생성 금지. 웹 미구축 N/A 는 PASS 가 아니다.

⚠️ otest_done 마커 — 절대 스킵 금지:
  - 검증 PASS 직후(o2: Phase 1 완료, o3~o5: Phase 2 완료) 즉시 생성이 마지막 필수 step
  - 마커 미생성 시: odone spawn이 hook(otest_done_guard.sh 류)에 의해 물리 차단됨
  - 마커 미생성 시: 완료 SendMessage도 PreToolUse_SendMessage_otest.sh hook에 의해 물리 차단됨
  - 어떤 이유로도 스킵 금지 — 마커 생성 실패 시 오류 보고 후 재시도 (PASS 메시지 발송보다 우선)

---

## 외부 의존성 단절 시 PARTIAL_PASS 절차 (L-RTX5070-36 — 2026-05-23)

> GPU 서버 단절, Docker 무응답, 원격 환경 접근 불가 등 외부 의존성 단절 상황에서의 표준 처리 절차.
> **웹 페이지 확인 대체 경로**: web-fetch 가 실패하거나 본문이 200자 미만이면 `python3 -B "${HARNESS_HOME:-$HOME/.harness}/current/scripts/web_read_fallback.py" <URL>` 로 헤드리스 브라우저 렌더 본문을 읽는다. 로그인·입력은 하지 않으며 브라우저가 없으면 rc≠0 이다. rc=4(로그인·개인정보 폼 감지)면 재시도·우회하지 말고 사용자 확인 사항으로 남긴다.

### 상황 분류

```yaml
테스트_분류:
  로컬_정적: AST 검사, Pydantic schema, import 검증, argparse 구조 — 환경 독립
  로컬_동적: 로컬 unittest/pytest — 로컬 환경만 필요
  원격_환경_의존: Docker build/run, GPU 실물 실행, Playwright UI(원격 서버) — 외부 의존
```

### 옵션 매트릭스 (외부 의존성 단절 발생 시 사용자에게 제시)

```yaml
옵션_A (복구 대기):
  설명: GPU/Docker 복구 대기 후 전체 테스트 실행
  권장: 복구 시간 < 1시간, 사용자 대기 가능
  마커: otest_done 미생성 (복구 후 생성)

옵션_B (정적 검증 + deferred):
  설명: 로컬 정적/동적 테스트 PASS + 원격/환경 의존 항목 deferred 명시
  권장: 복구 시간 불명확, 코드 변경이 원격 환경과 독립적
  마커: otest_done PARTIAL + deferred 항목 기록
  필수: ui_test_done PARTIAL (Playwright 미실행 시)

옵션_C (EARLY_TERM):
  설명: 테스트 불가로 파이프라인 중단
  권장: 원격 환경이 핵심 기능 검증에 필수적이고 대기 불가

옵션_D (절충):
  설명: 옵션 B + Gate 단계에서 사용자 재확인
  권장: 대부분의 실용적 상황 — 정적 PASS 충분 + deferred 후속 처리
```

### PARTIAL_PASS 처리 절차

```yaml
1. 로컬_테스트_완전_실행:
   - 정적 검증 전체 실행 (AST, import, schema)
   - 로컬 unittest/pytest 전체 실행
   - 결과 증거 수집 (logs/otest_phase2.log)

2. deferred_항목_명시_기록:
   파일: $HOME/.claude/session-env/${UUID}/evidence/otest_deferred.md
   내용 예시:
     # otest DEFERRED 항목 (GPU 서버 단절)
     ## 원인: SSH 무응답 / Docker 단절 / ...
     ## Deferred 테스트
     - Phase 1: Docker build + 컨테이너 기동
     - Phase 2 B그룹: sklearn 실물 KMeans 실행
     - Phase 4: Playwright UI
     ## 복구 후 RETEST 필요

3. otest_done 마커 PARTIAL 생성:
   content: "PARTIAL {ISO타임스탬프} deferred={항목수}"
   (PASS 대신 PARTIAL — hook이 odone 진입 허용, Gate 는 자동 판정하고 deferred 항목은 보류 목록)

4. ui_test_done 마커 PARTIAL 생성 (UI 미실행 시):
   content: "PARTIAL {ISO타임스탬프} reason=external_dependency_disconnected"

5. 완료_보고_시_PARTIAL_명시:
   SendMessage to team-lead:
     "otest PARTIAL_PASS — 정적 검증 PASS + deferred {N}건 (GPU 단절)"
     deferred 항목 목록 포함
```

### 절대 금지 (안티 패턴)

```yaml
금지_1: 외부 의존성 단절을 "PASS"로 거짓 보고 — 파이프라인 신뢰 붕괴
금지_2: PARTIAL_PASS 상태에서 deferred 항목 미기록 — 후속 사이클에서 망각
금지_3: Gate 없이 자동 commit/push — 사용자가 deferred 사실 모른 채 배포
금지_4: 로컬 테스트도 실행 안 하고 PARTIAL_PASS 선언 — 최소 정적 검증은 필수
```

### otest_done PARTIAL 마커와 Gate

- PARTIAL 마커는 odone 진입을 허용하고, o5 Gate 는 자동 판정한다 — deferred 항목을 최종 보고의 보류 목록에 남긴다
- Gate 판정 시 deferred 항목 전체를 명시한다 (옵션 재제시·사람 대기 없음)
- Gate 후 commit/push 는 odone_git 정책대로 자동 수행한다 (사람 승인 없음, 운영 배포는 실행하지 않고 보류 목록)
