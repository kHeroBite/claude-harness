# oia — 파이프라인 활성 중 입력 처리 (inflight)

> 이 문서는 oia 스킬 `SKILL.md` 「파이프라인 활성 중 입력」 절의 상세다.
> 종전 oqa 라우터 모드 본문을 2026-11-12 batch 5(B4)에 여기로 옮겼다. 그 전에는 2026-11-11 oi 스킬을 oqa 가 흡수했었다.
> 2026-11-13 사용자 결정으로 oqa 라우터 별칭을 제거했다. 파이프라인 활성 중 입력은 `Skill('oia')` 1회 호출로 이 절차를 수행한다.

## 핵심 원칙

1. **상태별 호출 방식 차이** — IDLE·면제 lane 슬래시는 이 절차를 쓰지 않는다. 상태별 동작은 다음과 같다.
   - `PLAN/DEV`: hook 이 `💬 [oia 라우팅] 활성` 을 낸다. 라우팅 **완전 활성**(팀에이전트 위임)이다.
   - `TEST/DONE`: 큐잉 **AND** 라우팅 호출(하이브리드 — 질문만 즉시처리)이다.
   - `FINISH`: 큐잉만 한다(`📋 [큐잉]`). 라우팅을 호출하지 않는다.
   - stage 에서 OK 는 제거됐다. 기존 OK 진입 시점은 state=PLAN + classification=OK 로 통합됐다.
2. **질문이면 모든 단계에서 즉시 답변** — 파이프라인 상태와 무관하다.
3. **작업은 상태에 따라** — PLAN/DEV 는 팀에이전트 즉시 위임, TEST/DONE/FINISH 는 큐잉이다.
4. **state 를 변경하지 않는다.**
5. **항상 팀에이전트로 spawn** — 메인은 1문장 이내 즉시 답변만 직접 처리한다. 그 이상은 모두 팀에이전트(oi-qa-N/oi-fix-N)로 spawn 한다. 이 절차는 수동 상주 팀원(oqa-N)을 띄우지 않는다. 팀이 없어도 Agent 호출이 팀을 자동으로 만든다(TeamCreate 호출 불필요). 그대로 spawn 한다(직접 처리 폴백 금지).
6. **ok 흐름 정식 스킬은 라우팅 경유 면제**
   - 면제 대상은 `ok_pipeline`, `ofinish`, `oinit` 이다(그 외 ok 가 직접 호출하는 정식 흐름 스킬 포함).
   - 사유는 이들이 ok 흐름의 정식 단계라서, 메인이 PLAN/DEV/TEST/DONE 상태에서 직접 호출해도 입력 라우팅이 부적절하기 때문이다. `ok_pipeline` 은 oplan 완료 후 odev/otest/odone 오케스트레이션, `ofinish` 는 파이프라인 마무리, `oinit` 은 정리(ofinish 내부 호출)다.
   - 물리 차단 측면에서는 `oi_route_guard.sh` 의 화이트리스트에 위 스킬들이 등록돼 라우팅 미경유 호출도 통과한다.
   - 이 절차는 이들 스킬을 사용자 입력으로 받지 않는다. 사용자 입력은 A/B/C 로 분류하고, ok 흐름 자동 호출은 별도다.
7. **후보 안에서만 고른다** — 활성 상태의 routes 기본 후보는 `direct`·`queue`·`sendmessage`·`spawn:oi-fix`·`spawn:oi-qa` 다(FINISH 는 `direct`·`queue`). 파이프라인 활성 중 새 파이프라인 슬래시(DEV 중 `/o3 y`)는 대상을 바꾸지 않고 `queue`(현 사이클 뒤 진입)로 시점만 정한다.

## 트리거 조건

- UserPromptSubmit hook 이 IDLE·슬래시 명령을 뺀 활성 상태에서 `💬 [oia 라우팅] 활성({STATE}) — Skill('oia') 호출 필수` 를 출력한다.
- IDLE 상태는 라우팅 바이패스다(oia 디스패치가 처리).
- 슬래시 명령(/ok, /o1~o5, /ox, /oqa 등)은 hook 이 `⚡ [슬래시 명령] 라우팅 바이패스` 로 처리한다.
- PIPELINE_UUID 가 있는 팀에이전트는 이 절차를 거치지 않는다.

## Step R0: UUID + 팀명 확인 (필수 선행 단계)

UUID 는 hook 메시지(`💬 [oia 라우팅] 활성(PLAN|DEV)` 및 `🆔 [UUID]`)에서 확인한다.
`${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${UUID}/team_name` 파일로 팀명을 확인한다. 없으면 PLAN 진행 중이다.

## Step R0.5: 호출 증표는 hook 이 쓴다 — 마커를 직접 만들지 마라 (2026-10-10 사이클174 개정)

종전에는 메인이 `oi_routed` 파일을 직접 써서 oi_route_guard 를 통과시켰다. 그 결과 **라우터 스킬을 호출하지 않고 `oi_routed` 만 써서 SendMessage·Agent 로 바로 위임하는 우회**가 가능했다(사이클174 실측 — DEV 중 입력 9건 중 5건).

```yaml
증표: session-env/${UUID}/oi_invoked   # 파일명은 oi 흡수·oia 이관 뒤에도 그대로다
쓰는_주체: PostToolUse_Skill_ointaug_format.sh — hook 이 직접 기록한다(메인 쓰기 불가)
  - Skill('oia') 를 파이프라인 활성(PLAN|DEV|TEST|DONE) 중 부르면 같은 input_id 로 ointaug_invoked·oia_invoked 와 함께 기록한다
  - Skill('oqa') 와 그 밖의 스킬 이름은 oi_invoked 를 기록하지 않는다(구 라우터 별칭·구 이름은 2026-11-13 제거)
판정:
  - oi_route_guard.sh: oi_invoked mtime >= 이번 사용자 입력 기준점(last_prompt_epoch) 이면 스킬 통과
  - PreToolUse_ointaug_turn_gate.sh(F-INTAUG-3): UserPromptSubmit 이 oi_required 를 남긴 입력에 대해
    oi_invoked 가 그보다 새로워질 때까지 SendMessage·Agent·bash_exec·파일 쓰기 등 실행 도구를 차단
메인이_할_일: Skill('oia') 를 실제로 호출하는 것뿐이다. oi_routed·oi_invoked 를 file_write/session_state/셸로 쓰거나 지우면 차단된다.
순서: Skill('oia') → 확장 블록 → 아래 분류대로 진행 (턴 진행 중 도착한 사용자 입력도 같다)
```

## Step R1: 입력 분류 및 처리

```yaml
분류_기준:
  A_즉시처리 (후보 토큰 direct):
    - 간단한 상황 확인, 진행상황 문의 (1문장 답변 가능)
    행동: 메인이 직접 답변. 파이프라인 계속 진행.

  B_수정_명령 (후보 토큰 sendmessage·queue·spawn:oi-fix — 팀에이전트 위임 절대 규칙):
    - 현재 진행 중인 작업 방향 변경
    - 요구사항 추가/수정
    - 현재 파이프라인과 무관한 수정 (스킬/hook/도구/다른 기능 파일 등)
    행동: |
      # [절대 규칙] 수정 요청은 종류/관련성 불문 무조건 팀에이전트에 위임
      # 메인이 직접 수정하는 행위 절대 금지 (write_guard가 DEV 상태에서 차단)

      # Step B-1: 담당 에이전트 및 파일 관련성 판별
      1. file_assignment.json 확인:
         mcp__oio__file_read("${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${UUID}/file_assignment.json")
         → 요청 파일이 현재 에이전트 할당 매트릭스에 존재하는지 확인

      2. agents/ 디렉토리에서 활성 에이전트 목록 확인:
         ls "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${UUID}/agents/" 2>/dev/null

      # Step B-2: 케이스별 처리

      케이스_A (파이프라인 관련 + 같은 파일 담당 에이전트 실행 중 → sendmessage):
        판단: 요청 파일이 file_assignment.json에 있고, 해당 파일 담당 에이전트가 agents/에 존재
        행동: SendMessage(to="{담당에이전트명}", message="사용자 수정 요청: {내용}", summary="수정 요청")
        안내: "{담당에이전트명}에게 수정 요청을 전달했습니다."

      케이스_B (파이프라인 관련 + 담당 에이전트 없음 — PLAN 단계 등 → queue):
        판단: 요청 파일이 file_assignment.json에 있으나 해당 에이전트 미실행
        행동: |
          echo "[수정요청] {내용}" >> "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${UUID}/oi_queue"
          → DEV 단계 시작 시 odev에 자동 전달
        안내: "수정 요청을 큐잉했습니다. DEV 단계 시작 시 반영됩니다."

      케이스_C (현재 파이프라인과 무관한 수정 → spawn:oi-fix):
        판단: 요청 파일이 file_assignment.json에 없거나, 파이프라인 도구/스킬/hook 수정 등
        행동: |
          # 무조건 새 팀에이전트 spawn — oi_queue 기록 절대 금지
          Agent(
            name: "oi-fix-1",
            team_name: "{TEAM_NAME}",
            subagent_type: "general-purpose",
            mode: "bypassPermissions",
            run_in_background: true,
            prompt: """
            PIPELINE_UUID={UUID}
            당신은 oi-fix-1 에이전트입니다. 파이프라인과 무관한 독립 수정 요청을 처리합니다.
            수정 요청: {사용자_요청_내용}
            oio MCP 도구(file_read/file_edit/file_write)로 직접 수정 후
            SendMessage(to="team-lead@{TEAM_NAME}", message="[oi-fix-1] 수정 완료: {요약}", summary="수정 완료")
            """
          )
          mcp__oio__file_write(
            path="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${UUID}/agents/oi-fix-1",
            content="oi-fix-1"
          )
        안내: "독립 수정 요청을 oi-fix-1 에이전트가 처리합니다."
        정리: oi-fix-1은 ofinish 단계에서 다른 팀에이전트와 함께 shutdown됨

      케이스_D (파이프라인 활성 중 새 파이프라인 슬래시, 예: DEV 중 /o3 y → queue):
        판단: 슬래시가 대상을 고정했고, 지금 사이클과 동시에 진입하면 충돌한다
        행동: 대상은 바꾸지 않고 케이스_B 와 같은 큐에 "[진입예약] /o3 y" 로 남기거나, 현 사이클 종료 뒤 진입하도록 next_action 후보로 보고한다
        안내: "현 사이클이 끝난 뒤 /o3 로 진입합니다."

  C_질문 (후보 토큰 spawn:oi-qa, 1문장 직답이면 direct):
    - 기술적 질문, 설명 요청, 분석 의뢰
    - 단순 즉시처리로 부족한 깊이 있는 질문
    상주_질답_금지 (이 절차는 oqa-N·no_kill 을 쓰지 않는다): |
      상주 질답은 사용자가 `/oqa` 로 직접 입력할 때만 쓰는 oqa 수동 상주 모드다.
      이 절차는 oqa-N 이름을 쓰지 않고 no_kill 마커도 쓰지 않는다.
      사용자가 질문 문장 안에서 상주 질답을 명시로 요구해도 대신 띄우지 않고 "/oqa 로 호출해 주세요" 1줄로 안내한다.
    메인_직답_기준: |
      답이 1문장 이내이고 이미 대화·hook 출력에 있는 사실만으로 확정되면(파일 읽기·검색 불필요) 메인이 직접 답한다.
      파일 읽기·검색·실측이 1건이라도 필요하면 아래처럼 oi-qa-N 에 넘긴다(메인 직접 조사 금지).
    행동: |
      # Step R0에서 확인한 TEAM_NAME 사용
      1. 팀명 없으면:
           팀_없음_처리:
             별도 팀 생성 없이 그대로 spawn 한다. 팀은 Agent 호출이 자동 생성한다.
             (직접 처리 폴백 금지)

      2. 일회성 Q&A 팀원 spawn (NAME = oi-qa-1, 살아 있는 같은 이름이 있으면 oi-qa-2, oi-qa-3 순):
          Agent(
            description="라우터 질답",
            name=NAME,
            subagent_type="general-purpose",
            team_name=TEAM_NAME,          # 없으면 생략
            run_in_background=true,
            prompt="""
            PIPELINE_UUID={UUID}
            CLAUDE_CONFIG_DIR={CONFIG_DIR}
            당신은 {NAME} 질답 팀원입니다. 아래 질문에 답만 합니다.
            사용자 질문 원문: {원문 그대로}
            [금지] 파일 생성·수정·삭제, git 커밋·push, 설치, 서비스·프로세스 변경, DB 쓰기, 다른 에이전트 spawn.
            [작업이 필요하면] 직접 하지 말고 SendMessage(to="team-lead") 로 [작업 위임](요지·대상·이유·근거) 을 보냅니다.
            [답변] SendMessage(to="team-lead", summary 필수) 로 보냅니다. 파일은 절대 전체경로, 확인한 사실만 단정, 추정은 "추정" 표기, 웹 출처 URL 병기.
            shutdown_request 를 받으면 즉시 승인 응답을 보냅니다.
            """
          )
          mcp__oio__file_write(
            path="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${UUID}/agents/${NAME}",
            content="${NAME}"
          )
         - no_kill 마커를 쓰지 않는다(일회성 팀원이므로 정리 대상이다).
         - 세션당 팀원 동시 생존 상한 10개를 넘기지 않는다. STATE 가 PLAN/DEV 이면 ListAgents 를 먼저 1회 호출한다(F-PEER-GATE).

      3. 사용자에게: "질문을 oi-qa 팀원이 처리합니다. 답변을 기다려주세요."
      4. 답변이 오면 가공하지 않고 사용자에게 전달한 뒤, 후속 질문이 없으면 메인이
         SendMessage(to=NAME, message={"type":"shutdown_request","reason":"라우터 질답 완료"}) 로 정리해도 된다.
         정리하지 않은 oi-qa-N 은 ofinish 단계에서 다른 팀에이전트와 함께 shutdown 된다.
         (팀 디렉토리는 세션 종료 시 Claude Code 가 자동 정리하므로 별도 정리 도구를 호출하지 않는다.)
```

## 주의사항

- 화면 요소를 지칭하는 입력(예: "우하단 에이전트명", "그 라벨 색")은 위임 전에 대상을 실측으로 확정한다(캡처 또는 해당 옵션·포맷 값 대조). 실측한 대상 이름을 위임 프롬프트에 명시한다. 추정만으로 위임하면 다른 요소를 고치는 사고가 난다(L-580, 타이틀 배경 제거 → 원복).
- 이 절차는 **state 를 변경하지 않는다.**
- 이 절차는 ok 를 호출하지 않는다. 새 파이프라인 진입은 케이스_D 처럼 시점을 미룬다.
- IDLE 상태에서는 이 절차를 쓰지 않는다.
- 슬래시 명령(/ox·/oqa 포함)은 hook 이 라우팅 바이패스로 처리한다. 이 절차가 개입하지 않는다.
- C_질문의 Q&A 팀원(oi-qa-N)은 일회성이며 agents/ 등록으로 ofinish 가 누락 없이 정리한다. oqa 수동 상주 모드의 oqa-N 은 답변 뒤에도 남는 상주 팀원이라 수명이 다르다.
- 팀원 접두사 oi-qa-N·oi-fix-N 과 마커 파일명 oi_required·oi_invoked·oi_routed·oi_queue·oi_pending 은 바꾸지 않는다(고아 정리 hook 의 `oi-*` 예외·위조 차단 판정과 맞추기 위해서다). P4(TODO-059)에서 검토한다.
