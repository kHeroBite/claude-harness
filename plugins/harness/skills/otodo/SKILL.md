---
name: otodo
description: 이 세션의 작업 현황판 스킬. '/otodo' 를 실행하면 자기 세션 기록(checkpoint·goal·batch·판정 기록·next_action·큐잉 입력·사후 질문·자율 발견)만 읽기 전용으로 읽어, 맨 위에 기록 기반 전체 진척도 %와 막대를 보이고 ① 지금 어느 사이클이 진행 중인지(대화 ID·tier·state·phase_step·batch 위치) ② 어디까지 끝났는지 ③ 무엇이 남았는지 ④ 작업 중 나온 새 작업과 후보 사이클을 보여 준다. '/otodo', '진행 상황', '어디까지 했어', '남은 작업', '진척도', '몇 % 진행', '할 일 목록', '후보 사이클' 요청 시 사용. 파이프라인 state 를 바꾸지 않고 아무것도 쓰지 않는 단독 스킬.
---

# otodo — 이 세션 작업 현황판 (읽기 전용)

## 하는 일과 하지 않는 일

```yaml
하는_일: 자기 세션 폴더(session-env/<자기 UUID>/)의 기록을 읽어 진척도와 사이클 현황을 한 화면으로 보고한다.
하지_않는_일:
  - 파일을 쓰거나 지우지 않는다. state·classification·status 를 바꾸지 않는다.
  - 다른 세션 폴더를 훑거나 읽지 않는다(자기 UUID 하나만).
  - goal acceptance 의 auto_script 를 실행하지 않는다. 통과 여부는 기존 판정 기록(goal_verdict.json)이 지금 goal.json 과 같은 goal 일 때만 쓴다.
한계: 진척도는 기록 기반 추정치다. 새 작업이 생기거나 기록이 늦게 쓰이면 값이 달라진다.
```

## 절차

1. 세션 UUID 를 정한다. 메인은 hook 이 매 턴 출력하는 `🆔 [UUID]` 36자를, 팀원은 `PIPELINE_UUID` 를 쓴다. 없으면 "세션 UUID 를 알 수 없어 현황을 볼 수 없습니다"라고 보고하고 끝낸다.
2. 출력기를 실행한다(하네스 홈 판 트리 또는 AI 원본의 같은 상대경로).
   ```
   python3 -B <스킬 폴더 절대경로>/scripts/otodo.py --uuid <UUID>
   ```
   `mcp__oio__bash_exec` 로 한 번 실행한다. 경로를 따옴표로 감싸지 않고 이 5토큰 꼴 그대로 쓴다(앞붙이·리다이렉트·파이프·추가 인자 없음). 파이프라인 활성 중 메인은 이 정확한 꼴만 가드를 통과한다. 출력기는 `CLAUDE_CONFIG_DIR` 기준과 `$HOME/.claude` 기준 세션 폴더(같은 UUID)를 함께 보고, 실경로가 같으면 하나로 친다.
3. 출력 전문을 사용자에게 그대로 보인다. 요약하거나 순서를 바꾸지 않는다. 출력에 나온 경로는 절대경로이므로 그대로 둔다.
4. 출력 뒤에 한두 줄로 덧붙일 수 있는 것은 "제외된 축이 있으면 그 이유(예 판정 기록 없음)"뿐이다. 남은 작업을 대신 판정하거나 새 작업을 시작하지 않는다.

## 출력 구성

| 부분 | 근거 기록 | 기록이 없을 때 |
|---|---|---|
| 전체 진척도 %·막대 | 기록이 있는 축만 평균 — 단계(PLAN→DEV→TEST→DONE→FINISH 중 앞선 단계 수/5), batch(완료 수/전체, `current_phase_batch` N 이면 N-1 완료, DONE 이면 전부), goal(판정 기록상 PASS 수/acceptance 수) | 그 축은 '제외'와 이유 |
| ① 현재 사이클 | `conv_id`·`classification`·`state`·`phase_step`·`status`·batch 위치 | 항목별 '없음' |
| ② 끝난 단계 | `checkpoint.jsonl` 의 이번 사이클(마지막 `to=PLAN` 전이 이후) 이벤트 | '없음' |
| ③ 남은 작업 | 남은 batch(`plans/phase_batches.json` → `phase_batches.json` → `file_assignment.json`, conv_id 가 다르면 버림), goal 미통과·미판정 acceptance | '없음' |
| ④ 새 작업·후보 사이클 | `next_action.json`, `oi_queue` 큐잉 입력, `oi_pending_next.txt`, `post_questions.json` 미답(pending), goal `blocked`·`blocked_by`, `auto_decisions.jsonl` 의 이번 사이클 `발견` | '없음' |

## 참고

- 시험: `tests/harness_canon/test_otodo.sh`(가짜 세션 폴더로 진척도 계산·읽기 전용·타 세션 미접촉 확인, 끝 줄 `PASS=n FAIL=0`).
- 경로 규약(`CLAUDE_CONFIG_DIR`·`$HOME/.claude` 이중 기준)은 하네스 정본 전환 중 세션 폴더가 두 곳에 있을 수 있어서다.
