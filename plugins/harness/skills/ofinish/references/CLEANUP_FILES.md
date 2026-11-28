# ofinish — 임시파일 삭제 목록 + ntfy 상세

> ofinish SKILL.md에서 분리된 참조 문서.

## Step 4 임시파일 삭제 목록

```yaml
보존_정책: |
  판정은 전부 ${HARNESS_HOME:-$HOME/.harness}/current/scripts/harness_cleanup.py 한 곳에 있다(dry-run 기본, --apply 일 때만 변경).
  - 승격(4-0a): 재사용 산출물(plans/ 계획·user_prompt, work/*_result.json, goal 계열, errors.md·review_actions.json)을
    <프로젝트>/.claude/archive/{plan,dev,test,lesson,request}/YYYY-MM/ 로 복사하고 INDEX.jsonl 에 1줄씩 남긴다.
    보관 영역은 전역 git ignore 로 커밋되지 않으며 자동 삭제하지 않는다.
  - 확장 승격(kind test): 결과 전 고정한 판정 규칙 work/*rules*.md, 검증 스크립트 plans/*.py·*.sh, evidence/<하위>/*.py·*.sh 도 원본 그대로 보관한다. 판 사본(_vN·_rN·_old·_bak·_copy·복사본)·1회성 탐침(probe·탐침) 이름은 제외한다.
  - 경계: archive 는 세션 원본 보관이다. 커밋할 재사용 자산(test_root·tools_root·plan/)으로 옮기는 판단은 Skill('ocanon') 보존 판정을 거쳐 각 단계가 한다.
  - 자기 세션 plans/: mtime 7일 초과 + (승격 완료 또는 승격 대상 아님)인 파일만 지운다.
  - 자기 세션 logs/prev_cycle/: 최신 3개만 남긴다. logs/ 일반 파일은 남긴다.
  - 자기 세션 work/: 승격 뒤 4-0a 가 통째로 지운다(승격 대상인데 INDEX 에 없는 파일이 있으면 남긴다). 4-1 의 work/ 삭제는 놓친 경우의 중복 안전망이다.
  - 자기 세션 루트의 중괄호 리터럴 빈 폴더(예 `{logs,evidence,plans,work}`, dash 중괄호 미확장 잔재)는 진행 중에도 4-0a 가 지운다.
  - 자기 세션 work/ 용량(budget): `harness_cleanup.py --scope budget --uuid ${UUID} --apply --fail-open` 이 work/ 직속 항목별로 재서 2GiB 경고·8GiB 상한을 `logs/work_budget.json` 에 남긴다. 진행 중이면 지우지 않고 경고만 한다(주기·팀원 완료 때 별도 기동, 사이클 끝은 4-0a 가 처리).
  - 저장소 untracked __pycache__·.claude/tmp_*: 4-0c 가 지운다(추적 파일·hooks/lib·backup 은 제외).
  - 자기 세션이 진행 중(state 가 PLAN·DEV·TEST·DONE 이거나 status 에 ROOF)이면 승격만 하고 삭제는 0건이다(중괄호 빈 폴더 제외).
  - 시험 산출물: 4-0a 가 test_artifacts.py sweep 을 자동 호출해 세션 전용 임시 루트·등록 경로·자기 worktree 1회성 패턴을 지운다. 증거·plan/·test_root 는 보존하고 공유 TEMP 의 미등록 항목은 보고만 한다.
  - 죽은 세션(4-0b): 등록부 pid 생존 집합에 없음 + 트리 mtime 30일 이상인 세션의 허용 목록 하위 항목만 지운다.
    사용자가 dry-run 을 확인하고 승인한 뒤 생긴 표식 파일이 있을 때만 수행하며, 표식이 없으면 no-op 이다.
  → 과거 계획·교훈은 세션 디렉터리 대신 <프로젝트>/.claude/archive/INDEX.jsonl 을 Grep 해 참조한다.
명령: |
  # ofinish 는 아래 단계를 `--scope finish` 1회로 묶어 실행한다(하위 프로세스·fail-open, 전체 예산 85초).
  # <프로젝트 루트> 는 메인이 git -C <cwd> rev-parse --show-toplevel 로 얻고, 실패하면 cwd 를 쓴다. ${UUID} 는 실제 값으로 치환한다.
  mcp__oio__bash_exec(command='python3 -B ${HARNESS_HOME:-$HOME/.harness}/current/scripts/harness_cleanup.py --scope finish --uuid ${UUID} --project "<프로젝트 루트>" --apply --fail-open --budget 85', timeout_ms=100000)
  # 재개: logs/finish_report.json 에 skipped:deadline 이거나 timed_out:true 인 단계가 있으면 그 단계만 1회 더 실행한다.
  #   예) ... --scope finish --uuid ${UUID} --project "<프로젝트 루트>" --apply --fail-open --stages gc,ledger
  # 결과: logs/finish_report.json (stages 별 rc·elapsed_sec·timed_out·skipped·note + banner). stdout 마지막 줄 `FINISH stages=8 ok=N fail=N skipped=N elapsed=Xs report=<경로>`.
  # 단계 순서(고정): stage_tmp → budget → self → sessions → repo → gc → flags → ledger. 판정은 아래 각 항목의 기존 단계와 같다.
  #   stage_tmp : stage_tmp.py list --json --out logs/stage_tmp_report.json (work 를 지우기 전 임시 폴더 현황)
  #   budget    : --scope budget --uuid ${UUID} --apply --fail-open → logs/work_budget.json (실행 예산 20초)
  #   self      : 승격 + 자기 세션 정리 + 시험 산출물 sweep (--promote --apply --budget 25). 끝에서 test_artifacts.py sweep 을 자동 호출한다. 자기 세션이 진행 중이면 삭제 0건.
  #   sessions  : 죽은 세션 자동 회수(승인 표식 없으면 auto_disabled no-op, --days 30 --auto --budget 20 --max-dirs 300)
  #   repo      : 저장소 untracked __pycache__·.claude/tmp_* 정리 (--budget 10)
  #   gc        : 이번 사이클 군더더기 gc (--budget 20). 장부·시작 스냅샷 기준으로 이번 사이클이 새로 만든 미추적 파일만 다룬다. 재생성물은 삭제, 판 사본·임시·로그는 세션 gc_quarantine/<ts>/ 로 격리(기본 7일 뒤 self 가 지움), 빌드 산출물·미분류·심볼릭 링크·크기 초과(--max-item-mb 기본 20)는 보류(hold, 변경 0). state 가 FINISH·IDLE 일 때만 적용되고 진행 중이면 blocked.
  #               build_outputs 회수: 빌드 출력 차단 hook 이 세션 build_outputs.jsonl 에 남긴 새 빌드 출력 경로도 읽는다. 저장소 안·git 미추적·ctime 이 사이클 시작 이후·시작 스냅샷에 없고 WSL 사용 중이 아니면 삭제, 하나라도 불명이면 hold.
  #               결과 logs/gc_report.json — gc.deleted·gc.quarantined·gc.held(path·reason·applied)·gc.blocked. 장부 hook 미등록이면 0/0/0 이 정상.
  #   flags     : 기존 4-1 목록을 파이썬으로 지운다(개별 file_delete·dir_delete 호출 불필요). state 첫 토큰이 FINISH 가 아니면 skipped(not_finish). 부재는 정상.
  #               삭제 대상 파일: skill_direct·otest_done·ui_test_done·reroute_count·classification·session_full·agent_stats.json·checkpoint.jsonl·.phase_batches.written(F9 1회 쓰기 표식 — 남으면 다음 사이클 phase_batches.json 쓰기가 막힌다, L-599)
  #               삭제 대상 폴더: agents·evidence·panes·compact·work
  #               조건부: team_name 과 agent_keep/ 은 oroof_active·oroof_active.json 이 모두 없을 때만 지운다(agent_keep/oqa-* 는 보존). conv_id·state·ntfy_payload.json·logs/·plans/ 는 보존·삭제 금지.
  #               ROOF 중에는 evidence/ 를 통째로 보존한다(D-41, ROOF 판정은 status 토큰 또는 oroof_active·oroof_active.json). oroof·oto Phase 2 가 ofinish 뒤에 evidence/ 판정 증거를 읽기 때문이다. ROOF 가 아니면 종전대로 지우되 .harness_keep 표식 폴더는 남긴다.
  #   ledger    : file_ledger_report.py --json --scan --out logs/ledger_report.json
  # finish 의 순서는 승격(self)이 work/ 를 지우기(flags) 전에 끝나도록 고정돼 있다. 어떤 단계가 실패해도 다음 단계는 계속 진행한다(파이프라인 차단 금지).
  # 옵션 단계(--stages 로 명시할 때만): preidle(state=FINISH — Step 8 pre_cleanup 의 파일 정리, TASKSTOP_PENDING 재출력), postidle(state=IDLE — ofinish_recurse_count·docs_gate_tier 삭제).
  # $HOME/.claude/session-env/ 루트 전역 잔여물 (hook_debug.log, agent_hook_input_*.json, L-277): oio file_delete 는 session-env 직속(비-UUID) 경로를 INVALID_UUID 로 거부함(실측) → 삭제 불가. 무해하므로 방치.
```

## 중단 시 ntfy 즉시 발송 (예외)

```yaml
조건: Bypass 모드 중단 / 동일 오류 10회 / 외부 의존성 문제
설명: 중단 알림은 파이프라인이 정상 완료되지 않으므로 ofinish 정상 절차를 거치지 않음. 즉시 발송.
형식:
  echo '{"topic":"{ntfy_topic}","title":"⚠️ 작업 중단","message":"중단 사유","priority":5,"tags":["warning"]}' > $HOME/.claude/session-env/${UUID}/ntfy_payload.json
  PAYLOAD_CONTENT=$(cat $HOME/.claude/session-env/${UUID}/ntfy_payload.json 2>/dev/null)
  /mnt/c/Windows/System32/curl.exe -s -X POST https://ntfy.sh \
    -d "$PAYLOAD_CONTENT" -H "Content-Type: application/json"
금지: -H "Title:" 헤더 방식 (한글 깨짐)
```

## ntfy 페이로드 생성

```yaml
역할: odone_git 완료 후, ofinish step8 발송 전에 페이로드 JSON 파일 준비
방법:
  토픽: 프로젝트 루트 INFRA.md 헤더 ntfy_topic 참조 (none 이면 토픽 없음 — 지어내지 않는다)
  echo '{"topic":"{ntfy_topic}","title":"✅ 작업 완료","message":"작업 내용 요약","tags":["white_check_mark"]}' > $HOME/.claude/session-env/${UUID}/ntfy_payload.json
금지:
  - -H "Title:" 헤더 방식 (한글 깨짐)
```

## 교훈 참조 (LESSONS)

- **L-136**: shutdown_request가 기본 종료 프로토콜 (미발송 시 에이전트 영원히 idle)
- **L-138**: rm -rf → pane bash fallback 사고. TeamDelete 필수 + team_dir_guard.sh 물리 차단
- **L-139**: 즉시 shutdown + 잔류 pane kill PID 정리
- **L-140**: TeamDelete "active member" 오판 버그. rm -rf 우회 필수
- **L-145**: Step 1 생략 사고 — 구체 단계+코드 인라인 원칙 수립
- **L-152**: TeamDelete 전 멤버 생존 확인 — 4중 소스(L-196) + 전원 확인이 TeamDelete 전제조건
- **L-155**: 소멸 확인 → kill PID → orphan 기록 (판별 없이 정리 절대 금지)
- **L-191**: send-keys exit 전면 폐기 → kill PID 방식 대체. flock 30초+jitter 강화
- **L-193**: ok는 스킬(실행 지침)이므로 shutdown/pane 정리 안 함. 1차: 메인이 단계별 개별 shutdown. 2차: ofinish Step 1이 잔류 멤버 보충 shutdown + pane 정리
- **L-194**: kill(SIGTERM) → kill -9(SIGKILL) 2단계 escalation. 소속 확인된 pane만 대상 (L-213)
- **L-197**: Step 2~8 순차 실행 필수 (병렬 호출 → 연쇄 실패). 이전 세션 잔류 팀 rm -rf 금지 → /ofinish 독립 실행
- **L-204**: shutdown_request fire-and-forget — 발송만 하고 응답 대기 없이 즉시 물리적 pane 정리 진행. 메인 무한 대기 방지
- **L-213**: BEFORE diff pane 소속 불명 시 프로세스 종류 무관 절대 kill 금지 — 다른 세션 에이전트 종료 사고 재발 방지
