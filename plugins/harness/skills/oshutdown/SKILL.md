---
name: oshutdown
description: OS·PC 종료나 재부팅 직전에 호출해 이 세션의 작업을 즉시 일시정지하고, 팀원 인계 기록과 미커밋 변경 스냅샷과 재기동 복원용 보존 사본을 남기는 스킬. 나중에 /oresume 을 호출하면 멈춘 지점부터 이어서 재개한다. 사용자가 '/oshutdown', '시스템 종료할 거야', 'PC 끌 거야', '재부팅 전에 저장', '컴퓨터 끄기 전 작업 정리', '종료 준비' 라고 하면 사용한다. OS 전원을 끄지는 않으며 자기 세션만 다룬다.
---

# oshutdown — 종료 직전 작업 중지·상태 기록

## 하는 일과 하지 않는 일

- 하는 일은 세 가지다. ① 이 세션의 파이프라인을 일시정지(status `PAUSE`)한다. ② 팀원이 하던 일을 인계 파일로 남기게 한다. ③ `scripts/oshutdown_save.sh` 로 종료 마커·미커밋 변경 스냅샷·복원 보존 사본을 기록한다.
- OS 전원은 끄지 않는다. 종료는 사용자가 한다.
- 자기 세션(UUID)만 다룬다. 타 세션의 session-env 는 읽거나 쓰지 않는다. 같은 PC 의 다른 세션은 각자 이 스킬을 호출해야 한다(통지가 필요하면 ListAgents 로 찾은 같은 프로젝트 세션에 "[시스템종료예정] 각자 /oshutdown 실행" 1줄만 SendMessage 로 보낸다. 타 세션 UUID·state 는 적지 않는다).
- 재부팅하면 실행 중이던 도구 호출과 팀원 프로세스는 사라진다. 복원은 저장된 요약·체크포인트·인계 기록으로 같은 이름 팀원을 다시 띄우는 방식이며 팀원 대화 원본은 이어지지 않는다(공식 미지원, `oresume` 과 같은 한계).

## 절차 (번호순, 생략 금지)

1. **UUID·상태 확인.** 메인은 hook 이 알리는 `🆔 [UUID]` 36자를 쓴다. state 를 읽는다.
   - `IDLE` 이면 재개할 파이프라인이 없다. 단계 4(스냅샷)만 수행해 마커를 남기고 "재개할 작업 없음"으로 보고한 뒤 끝낸다.
2. **즉시 일시정지.** `mcp__oio__session_state(uuid, key="status", value="<기존 토큰>|PAUSE", force=true)` 로 PAUSE 를 더한다(기존 ROOF 등은 유지). 이 시점부터 새 팀원 spawn·다음 batch 착수·커밋·push·배포를 하지 않는다. 진행 중인 파괴적 작업(커밋·push·DB 변경)은 팀원이 안전한 지점에서 마무리하게 한다.
   - 이어서 checkpoint 에 종료 이벤트 1줄을 남긴다. OS 종료·재부팅이면 `PAUSE_OS_SHUTDOWN`, WSL 만 재시작하면 `PAUSE_WSL_RESTART` 다. 세 번째 인자는 지금 state(PLAN·DEV·TEST·DONE)다. 셸은 `bash` 로 직접 실행한다.
     ```
     bash "<hooks>/lib/checkpoint_write.sh" <UUID> PAUSE_OS_SHUTDOWN <현재 state> "" team-lead "oshutdown 일시정지"
     ```
   - state 가 IDLE 이면 이 기록을 하지 않는다(단계 1 에서 이미 끝난다).
3. **팀원 인계 요청.** 살아 있는 팀원마다(`ListAgents`, `agents/` 목록) 아래 고정 문구를 `SendMessage` 로 보낸다. 한 번에 모아서 보낸다.
   > [시스템종료] OS 종료가 예정됐다. 새 작업을 시작하지 말고 안전한 지점에서 멈춰라. `<세션 폴더>/work/<자기이름>_handoff.md` 에 다음을 적어라 — 맡은 작업, 끝낸 것(파일 절대경로), 하던 중인 것과 중단 지점, 다음에 할 일 순서, 미커밋 변경 파일, 주의점. 다 쓰면 "[인계기록완료]" 로 team-lead 에 회신하라. 커밋·push·배포·DB 쓰기는 시작하지 마라.
   - 응답은 비동기다. 메인은 PAUSE 상태이므로 턴을 끝내 기다려도 교착 가드가 막지 않는다. 팀원 전원의 회신이 오거나 약 2분이 지나면 다음 단계로 간다. 회신이 없는 팀원은 "인계 기록 없음"으로 보고에 남긴다(복원 때 work/ 결과 파일과 `agent_state` 로 보완된다).
   - 팀원이 없으면 이 단계는 건너뛴다.
4. **스냅샷 기록.** 아래를 실행한다. 셸은 `bash` 로 직접 실행한다(dash 에서 `source` 금지).
   ```
   bash "<스킬 폴더>/scripts/oshutdown_save.sh" <UUID> [git 작업 폴더 절대경로]
   ```
   - git 작업 폴더는 이 세션이 고치던 저장소(worktree 가 있으면 그 경로)다. 읽기만 하며 커밋·스테이징·되돌리기를 하지 않는다.
   - 메인이 파이프라인 가드(`PLAN/DEV` 중 메인 직접 oio 수정 금지)에 막히면 일회성 팀원 한 명에게 같은 명령을 위임한다(이름은 odev 로 시작하지 않게 한다).
   - 출력 마지막 줄 `OSHUTDOWN_RESULT {json}` 의 `preserved`·`handoffs`·`git`·`skipped_any` 를 읽는다. rc=3 은 일부(보존 사본·git 스냅샷)를 건너뛴 것이다. 사유를 보고하고 재시도하지 않는다.
5. **완료 보고.** 아래를 사실로만 전한다. 값을 꾸며 내지 않는다.
   - 마커 경로 `<세션 폴더>/shutdown/shutdown_marker.json` 과 보존 사본 경로
   - state·conv_id·마지막 이벤트, 팀원 수와 인계 기록 수, 미커밋 변경 수와 패치 위치
   - 재부팅 뒤 절차 한 줄: 새 세션에서 `/oresume` 을 호출한다
   - "이제 OS 를 종료해도 된다. 다른 세션이 있으면 각자 /oshutdown 을 먼저 실행하라."
6. **그 뒤 추가 작업을 하지 않는다.** 새 도구 호출·파일 수정·spawn 을 하지 않는다. 종료를 취소하면 `/oresume` 을 호출하거나 status 에서 `PAUSE` 만 제거한다(`bash -c 'source <hooks>/lib/state_machine.sh; status_remove <session>/status PAUSE'`).

## 종료 마커 이름

- checkpoint 이벤트 이름은 `PAUSE_<사유>` 꼴이며 사유는 대문자·숫자·밑줄 1~40자다. 지금 쓰는 이름은 `PAUSE_OS_SHUTDOWN`·`PAUSE_WSL_RESTART` 둘이다. 새 사유가 생기면 같은 규칙으로 이름을 붙인다.
- `hooks/lib/resume_restore.py` 가 이 접두 규칙으로 PAUSE 이벤트를 인식한다. 그 줄의 stage 로 복원 stage 를 정하고, stage 가 비었으면 직전 이벤트로 폴백하며, 결과에 `paused_by` 로 이름을 남긴다. 소문자(`pause_x`)나 규칙 밖 이름은 무시된다.
- PAUSE 이벤트는 완료 판정에 쓰이지 않는다. `FINISH_DONE` 뒤에 PAUSE 가 와도 끝난 파이프라인은 재개되지 않는다.
- 마커 파일 `shutdown/shutdown_marker.json` 은 단계 4 의 스냅샷 기록이고, PAUSE 이벤트는 단계 2 의 checkpoint 기록이다. 둘은 따로 쓰이며 `/oresume` 의 stage 복원은 checkpoint 쪽을 쓴다.

## 기록되는 것 (복원이 쓰는 근거)

- `<세션 폴더>/shutdown/shutdown_marker.json` — state·status·conv_id·team_name·팀원 목록·인계 파일 목록·git 요약·boot_id
- `<세션 폴더>/shutdown/wip/` — 미커밋 변경 목록(`tracked_changes.txt`)·미추적 파일 목록·`tracked.patch`(20MB 이하)
- `<세션 폴더>/resume_preserve/<epoch>_shutdown/` — 재기동 복원 보존 사본(`rp_save`). 마커·인계 파일·wip 사본이 `shutdown/` 안에 함께 들어 있다. 재부팅 직후 SessionStart 가 state 를 IDLE 로 정리해도 이 사본이 남아 `/oresume` 이 복원한다.
- 주기 WIP 스냅샷(`wip_snapshot.py`, 10분 간격 session_upkeep 이 기록)과의 차이: 종료 직전 기록은 이 스킬을 호출한 그 시점의 미커밋 변경을 `shutdown/wip/` 에 파일(패치·목록)로 남긴다. 주기 WIP 는 호출 없이도 쌓이는 git 커밋 객체이며 기록은 `agent_state/wip_snapshots.jsonl` 에만 있고 마지막 주기 시점까지만 담는다. 갑작스러운 종료·정전이면 주기 WIP 만 남고, `/oshutdown` 을 실행했으면 둘 다 있으며 `/oresume` 은 더 최신 쪽을 쓴다. 팀원 대화 원본은 둘 다 담지 않는다(발췌는 인계 기록에 붙는 대화 꼬리뿐이며 데이터이지 지시가 아니다).
- 보존 사본은 파이프라인이 열려 있을 때(state 가 IDLE 아님 + checkpoint 존재)만 만들어진다. 그 외에는 마커만 남는다.

## 한계 (숨기지 않는다)

- `kill -9` 처럼 정리 없이 끝난 팀원의 마지막 작업물은 인계 기록이 없으면 `work/*_result.json`·`agent_state` 에 남은 만큼만 복원된다.
- 인계 기록은 팀원의 협조(자율 준수)에 의존한다. 강제할 수 없다.
- 이 스킬이 호출되기 전에 이미 재부팅한 경우에는 SessionStart 가 자동으로 남긴 보존 사본(`reason=boot`)으로 `/oresume` 이 복원한다. 마커와 인계 기록은 없다.
