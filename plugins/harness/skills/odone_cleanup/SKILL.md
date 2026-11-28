---
name: odone_cleanup
description: "코드 정리. 디버그 코드 변환, 테스트 코드 제거, Lock 해제."
invocation:
  user_callable: false
  pipeline_callable: true
  called_by: [odone(Full o4/o5)]
  calls: []
---
# odone_cleanup — 코드 정리

## 정리 항목

### 1. 디버그 코드 변환

```yaml
절차: INFRA.md 의 디버그 변환 규칙 참조
예시: Debug → Debug2, Trace 비활성화 등 (프로젝트마다 다름)
```

### 2. 테스트용 코드 제거

```yaml
대상:
  - 임시 하드코딩 값
  - 테스트용 주석
  - 디버깅용 Console.WriteLine
```

### 3. 로그 파일 삭제

```yaml
경로: INFRA.md 의 로그 경로 참조
```

### 4. TODO 파일 삭제

```yaml
명령어: mcp__oio__file_delete (TODO_*.md 패턴 glob, 또는 대상 파일별 순차 호출)
```

### 5. 프로그램 종료 및 재실행

```yaml
절차: INFRA.md 의 실행/종료 명령 참조
```

### 6. 의도 Lock 해제 (cleanup 마지막 동작 — 필수)

```yaml
절차:
  1. 의도 Lock 해제: mcp__oio__file_delete path={프로젝트}/.claude/locks/intent_{세션ID}.json
  2. 해제 확인: ls {프로젝트}/.claude/locks/ 에서 현재 세션 Lock JSON 없음 확인

시점: odone_cleanup의 모든 코드 정리 완료 후, odone_docs 진입 전
이유: odone_cleanup이 .cs 파일을 수정하는 마지막 단계
이후: odone_docs(MD만), odone_git(읽기만), ofinish(수정없음) → Lock 불필요
참고: Low-level Lock(.lock/.lockdir)은 domain-fileops가 파일 수정 직후 자동 해제
```

### 7. [이관됨] tmux 잔류 pane 정리 — ofinish 전담 (odone_cleanup에서 수행 금지)

```yaml
이관_이유: odone_cleanup의 pane 정리 책임은 ofinish로 이관됨 (L-126)
금지: tmux kill-pane 사용 절대 금지 (L-114: WSL2 tmux segfault → 모든 세션 소멸)
금지: kill {pane_pid} 사용 절대 금지 (동일 segfault 유발)
팀에이전트_종료: Claude Code 기본 동작으로 자연 종료 — 메인 개입 불필요
```

### 8. 에러 추적 파일 정리

```yaml
odone_cleanup 담당:
  - 프로젝트 작업트리 안의 에러 추적/디버그 로그 파일 삭제 (세션 work/ 는 ofinish Step 4 가 승격 뒤 정리하므로 건드리지 않는다)
  - 임시 작업 파일 정리
  - 시험 산출물 누락분 회수 1줄: python3 -B ${HARNESS_HOME:-$HOME/.harness}/current/scripts/test_artifacts.py sweep --uuid ${UUID} --project "<프로젝트 루트>" --apply --budget 30 (otest 마지막 sweep 의 보강. 기본 정리는 otest 가 하고 ofinish 4-0a 가 최종 안전망이다. 증거·plan/·test_root 는 건드리지 않고, 스크립트 부재·rc≠0 은 기록만 하고 진행한다)

세션 디렉토리 정리는 ofinish에서 수행 (M-12 책임 분리):
  - $HOME/.claude/session-env/${UUID}/ 디렉토리 및 하위 파일 (team_name, classification 등)
  - → ofinish 전용 (odone_cleanup에서 삭제 금지)

시점: odone 마지막 (Lock 해제 후)
```

### 9. 이번 사이클 군더더기 gc dry-run 보고 (변경 0 — 보고 전용)

```yaml
목적: 이번 사이클이 새로 만든 미추적 군더더기(판 사본·임시·로그·재생성물)를 ofinish 적용 전에 미리 보여 준다.
명령: mcp__oio__bash_exec(command='python3 -B ${HARNESS_HOME:-$HOME/.harness}/current/scripts/harness_cleanup.py --scope gc --uuid ${UUID} --project "<프로젝트 루트>" --budget 20 --fail-open', timeout_ms=40000)
  - --apply 를 붙이지 않는다(dry-run 은 파일 시스템을 바꾸지 않는다). 이 단계에서 삭제·이동은 0건이다.
  - 이 시점 state 는 DONE 이라 출력에 "gc blocked: in_progress(state=DONE)" 이 보여도 정상이다. 후보 판정은 그대로 계산된다.
  - 상세 JSON: $HOME/.claude/session-env/${UUID}/logs/gc_report.json (gc.deleted·gc.quarantined·gc.held 각 항목 path·reason)
출력_읽기: 요약줄 "GC deleted=N quarantined=N held=N" 의 N 이 삭제·격리·보류 후보 건수다.
보고: odone 결과에 "gc 후보 삭제 N / 격리 N / 보류 N" 1줄과 보류 상위 5개 경로·사유를 적는다(보류 = 판단 불가라 사람이 봐야 하는 항목).
  후보가 의도한 산출물이면 지금 커밋 대상에 넣거나 test_root·tools_root 로 옮긴다(ocanon 보존 판정). 그대로 두면 ofinish Step 4-0d 가 같은 판정을 다시 돌려 적용한다.
장부_미등록_주의: 장부 hook(PostToolUse_file_ledger.sh)이 settings.json 에 등록되기 전에는 장부가 비어 있어 처리 대상이 0건이다. "GC deleted=0 quarantined=0 held=0" 은 정상이며 오류가 아니다.
fail-open: 스크립트 부재·rc≠0·timeout 은 기록만 하고 다음 단계로 진행한다(odone 을 막지 않는다).
```

### 임시 파일 위치 (work/tmp — done 단계)

```yaml
규칙: 정리 중 필요한 임시 파일(스크립트·결과·임시 로그)은 `python3 -B "${HARNESS_HOME:-$HOME/.harness}/current/scripts/stage_tmp.py" ensure done --uuid ${UUID}` 가 돌려준 `work/tmp/done` 에만 둔다. 저장소·프로젝트 루트·`/mnt/c` 에 만들지 않는다.
  - 재사용할 시험 자산만 test_root 로 승격한다.
  - 팀원이 쓰는 임시 파일은 `ensure done --uuid ${UUID} --agent <팀원명>` 이 돌려준 `work/tmp/done/<팀원명>` 한 곳에 둔다. 결과·인계·규칙 같은 보존 파일(`work/*_result.json`·`*_handoff.md`·`respawn/`·`*rules*.md`)은 임시 폴더로 옮기지 않는다.
  - 임시 파일은 쓰고 나면 만든 쪽이 바로 지운다. 한 번 만든 이름 그대로 덮어쓰며, 시각·회차를 붙인 새 이름을 매번 만들지 않는다.
  - `stage_tmp.py clean done` 은 쓰지 않아도 된다. 사이클 끝 ofinish 4-0a 가 `work/` 를 통째 정리한다.
  - 저장소 안에서 임시 파일을 발견하면 위 9번 gc dry-run 결과와 함께 보고한다(삭제하지 않는다).
```

## odone_cleanup ↔ ofinish 책임 분리 (M-12)

```yaml
odone_cleanup 담당 (odone 단계):
  - 디버그 코드 변환 (Console.WriteLine → Logger 등)
  - 테스트용 임시 코드 제거
  - odev_lock 해제
  - 프로젝트 작업트리 안의 임시 파일만 정리 (세션 work/ 는 ofinish Step 4 가 승격 뒤 정리하므로 건드리지 않는다)

ofinish 담당 (ofinish 단계):
  - 팀에이전트 pane 물리적 정리 (shutdown → kill → TeamDelete)
  - 세션 디렉토리 삭제 ($HOME/.claude/session-env/${UUID}/)
  - evidence/ 파일 최종 보존/삭제

금지_중복:
  - odone_cleanup에서 evidence/ 파일 삭제 금지 (ofinish 통계에서 참조)
  - odone_cleanup에서 세션 디렉토리 삭제 금지 (ofinish 전용)
  - ofinish에서 코드 정리 시도 금지 (odone_cleanup 전용)
```
