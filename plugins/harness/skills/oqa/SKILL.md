---
name: oqa
description: "질답 전용 팀에이전트 스킬이다(수동 상주 모드 단일). 사용자가 '/oqa 질문' 을 직접 입력하면 메인은 질문을 직접 답하지 않고 질답 전용 팀원(oqa-N)에게 넘긴다. 이 팀원은 답변만 하고 파일·git·설치·서비스 변경 같은 작업은 team-lead 에게 [작업 위임] 으로 되돌리며, 답변 뒤에도 종료하지 않고 남아 후속 질문을 받다가 사용자가 명시로 종료를 지시할 때만 종료한다. 인자 없이 '/oqa' 만 입력하면 AskUserQuestion 으로 질문을 받는다. 파이프라인 활성 중 입력 라우팅은 oia 가 맡으며(oia references/inflight_route.md), 구 라우터 별칭은 2026-11-13 제거됐다. 호출 경로는 사용자 /oqa 수동 입력 하나뿐이다. 파이프라인 state 를 바꾸지 않는다."
invocation:
  user_callable: true
  pipeline_callable: false
  called_by: ["사용자 /oqa 수동 입력(수동 상주 모드)"]
  calls: []
---

# oqa — 질답 전용 팀에이전트(수동 상주)

> 질문에는 답만 한다. 작업이 필요하면 직접 하지 않고 메인에게 되돌린다. 호출 순서는 `oia` → `oqa` 이다.
> **호출 경로는 하나뿐이다.** 사용자가 `/oqa` 를 직접 입력한 수동 상주 모드다. 띄운 팀원은 답변 뒤에도 남는다(2026-11-08 사용자 지시). 파이프라인 활성 중 입력 라우팅은 `Skill('oia')` 가 inflight_route.md 절차로 직접 수행한다(구 라우터 별칭은 2026-11-13 사용자 결정으로 제거).

## 절대 규칙

```yaml
호출_조건 (2026-11-08 사용자 지시 — "oqa 스킬은 자동발동이 아니다. 항상 사람이 수동발동이며, 답변 이후에도 절대 자동 종료되어서는 안되고 남아있어야 한다."):
  - 사용자가 `/oqa` 슬래시 명령을 직접 입력한 턴에만 실행한다.
  - 그 밖의 호출(메인 자율 판단, ok·oto 등 다른 스킬 경유, description 매칭 자동 발동)은 모두 금지한다.
  - 개정 기록: 2026-11-11 oi 를 oqa 라우터 모드로 통합했고, 2026-11-13 사용자 결정으로 그 라우터 별칭을 제거해 수동 상주 단일 모드로 되돌렸다.
상주_규칙:
  - oqa-N 은 답변 뒤에도 종료하지 않고 남아 후속 질문을 받는다.
  - 종료는 사용자가 명시로 지시할 때만 한다(예: "oqa 종료해", "oqa-1 끝내"). 질답 완료·파이프라인 종료(ofinish)·유휴 경고는 종료 사유가 아니다.
  - no_kill 마커는 사용자가 종료를 지시할 때까지 지우지 않는다.
메인_금지:
  - 질문을 메인이 직접 처리 (탐색·분석·답변 모두. inflight_route.md A_즉시처리 기준을 넘는 경우)
  - spawn 이 실패했을 때 메인이 대신 답하는 폴백
  - 인자가 없는데 질문을 추측해 spawn
  - 질문을 텍스트로 하고 턴 종료 (반드시 AskUserQuestion 도구를 쓴다)
  - 질문이 사실은 변경 요청이면 질답 팀원에 넘기지 않는다. 메인이 oia inflight_route.md 의 수정 명령 경로(B_수정_명령)로 처리한다.
메인_허용:
  - 값 확인(state·team_name 읽기), no_kill·agent_keep 마커 쓰기(삭제는 사용자 종료 지시 뒤에만), ListAgents, AskUserQuestion, Agent, SendMessage
```

## 모드 판정

호출 시점에 한 번만 판정한다.

1. **수동 상주 모드** — 이번 턴의 사용자 입력이 `/oqa` 또는 `/<플러그인>:oqa` 로 시작한다. args 는 전부 질문 원문이다. 아래 Step 1~5 를 따른다. 팀원 이름은 oqa-N 이고 no_kill·agent_keep 마커를 쓰며, 사용자 종료 지시 전까지 상주한다.
2. **그 밖** — 메인 자율 판단에 의한 Skill('oqa') 호출은 금지다. 실행하지 않고 1줄 보고 후 끝낸다. 파이프라인 활성 중 hook 이 `💬 [oia 라우팅]` 을 냈다면 Skill('oqa') 가 아니라 `Skill('oia')` 를 부른다.

- 사용자 `/oqa` 슬래시 입력은 hook 이 라우팅을 요구하지 않는 바이패스 경로라 막히지 않는다.

## Step 1: 인자 판정

인자에서 앞뒤 공백을 지운다. 남은 내용이 있으면 그 원문을 질문으로 삼아 Step 3 으로 간다. 비어 있으면 Step 2 로 간다.

## Step 2: 인자가 없으면 묻는다

spawn 하지 않고 AskUserQuestion 을 호출한다. 질문은 사용자만 아는 값이므로 자율주행 무질문 방침의 예외다.

- header 는 `질문`, 질문 문구는 `질답 팀원에게 물어볼 내용을 입력해 주세요.` 로 한다.
- 옵션은 `직접 입력(Other 선택)`, `취소` 두 개이고 실제 내용은 Other 로 받는다.
- Other 입력이 있으면 그 원문으로 Step 3 으로 간다.
- `취소` 를 고르면 spawn 없이 1줄 보고하고 끝낸다.
- 내용 없이 `직접 입력(Other 선택)` 만 고르면 1회만 다시 묻고, 그래도 비어 있으면 spawn 없이 끝낸다.

> IDLE 에서는 사용자가 직접 입력한 /oqa 슬래시 턴에만 spawn 가능하다(F-IDLE-SPAWN). 팀원 name 은 `oqa-N` 형식이며 자유 문장 위임은 oia 가 ok 로 바꾼다.

## Step 3: spawn 값 확인

UUID 는 hook 메시지(system-reminder 의 `🆔 [UUID]`)의 36자 값이다. `$CLAUDE_SESSION_ID` 는 쓰지 않는다. UUID 를 정할 수 없으면 그 사실을 보고하고 멈춘다. 타 세션을 탐색해 찾지 않는다.

```yaml
CONFIG_DIR: 환경변수 CLAUDE_CONFIG_DIR 값. 비어 있으면 ${CLAUDE_CONFIG_DIR:-$HOME/.claude} 의 절대경로
STATE: ${CONFIG_DIR}/session-env/${UUID}/state 첫 단어. 파일이 없으면 IDLE 로 본다
TEAM_NAME: ${CONFIG_DIR}/session-env/${UUID}/team_name 내용. 없거나 비었으면 session-{UUID 앞 8자}
NAME: oqa-1. 이 세션에 아직 살아 있는 같은 이름이 있으면 oqa-2, oqa-3 순으로 쓴다
```

- 세션당 팀원 동시 생존 상한은 10개다. 넘기지 않는다.
- STATE 가 PLAN 또는 DEV 이면 ListAgents 를 먼저 1회 호출한다. 호출 전 Agent 는 F-PEER-GATE 가 막는다.

## Step 4: no_kill 마커

Agent 호출 전에 `mcp__oio__file_write` 로 `${CONFIG_DIR}/session-env/${UUID}/no_kill/${NAME}` 를 쓴다. 내용은 `oqa 상주 — 사용자 종료 지시 전까지 보존` 이다.

고아 에이전트 정리 hook 은 `oqa-*` 이름을 화이트리스트에 두지 않는다. 이 마커가 없으면 질답 중이나 답변 뒤에 팀원이 정리될 수 있다. 같은 사유로 `${CONFIG_DIR}/session-env/${UUID}/agent_keep/${NAME}` 에도 `oqa 상주 — 사용자 종료 지시 전까지 유지` 를 쓴다(유휴 가드 규칙 F 의 done 잔존 경고 면제용, TTL 이 있어 만료되면 같은 내용으로 다시 쓴다). 이 단계를 건너뛰지 않으며, 다른 이름을 빌려 피하지 않는다.

## Step 4 spawn: 팀에이전트 띄우기

```python
Agent(
  description="oqa 질답",
  name=NAME,                      # 필수. 없으면 팀원이 아니라 서브에이전트로 돈다
  subagent_type="general-purpose",
  team_name=TEAM_NAME,            # STATE 가 IDLE 이면 생략
  prompt="""
PIPELINE_UUID={UUID}
CLAUDE_CONFIG_DIR={CONFIG_DIR}

사용자 질문 원문:
{원문 그대로}

당신은 oqa 가 띄운 질답 전용 팀에이전트입니다. 답변만 합니다.

[허용]
- 답변을 위한 모든 도구를 쓸 수 있습니다. 파일 읽기, 검색, WebSearch, WebFetch, 상태를 바꾸지 않는 셸 조회, ListAgents 가 해당합니다.
- 답변에 필요한 사실은 SendMessage 로 team-lead(없으면 main)와 다른 팀원에게 물어볼 수 있습니다.

[금지]
- 파일 생성·수정·삭제·이동·이름 변경을 하지 않습니다.
- git 커밋·push·브랜치 변경을 하지 않습니다.
- 패키지·도구 설치를 하지 않습니다.
- 서비스·프로세스 기동·중지·설정 변경을 하지 않습니다.
- DB 쓰기(INSERT·UPDATE·DELETE·DDL)를 하지 않습니다.
- 다른 에이전트를 spawn 하지 않습니다.
- 다른 팀원에게 변경 작업을 지시하지 않습니다.

[작업이 필요한 요청을 받으면]
직접 하지 않고 SendMessage(to="team-lead") 로 아래 형식의 [작업 위임] 을 보냅니다. 수행 여부는 메인이 판단합니다.
[작업 위임]
- 요청 요지: ...
- 대상 파일·명령: ...
- 이유: ...
- 근거: ...

[답변 방식]
- 답변 본문은 SendMessage(to="team-lead") 로 보냅니다. 그 수신자가 없다는 오류가 나면 to="main" 으로 보냅니다.
- 사용자가 바로 읽을 수 있게 정리하고, 파일은 절대 전체경로로 씁니다.
- 직접 확인한 사실만 단정합니다. 확인하지 못한 것은 "확실하지 않음" 이라고 쓰고, 추정은 "추정" 이라고 씁니다.
- 웹 검색·조회 결과를 쓰면 출처 URL 을 함께 씁니다.
- 가드에 막히면 표현을 바꾸거나 다른 도구로 우회하지 말고 차단 문구 그대로 team-lead 에 보고합니다.
- 답변 후에도 종료하지 않고 남아 후속 질문을 받습니다. 사용자가 명시로 종료를 지시했을 때만 종료합니다.
- shutdown_request 는 reason 에 "사용자 종료 지시" 가 들어 있을 때만 승인(approve:true)합니다. 그 밖의 shutdown_request(파이프라인 정리·유휴 정리 등)는 approve:false 와 reason "oqa 상주 — 사용자 종료 지시 없음" 으로 거절하고 계속 대기합니다.
"""
)
```

- STATE 가 IDLE 이면 prompt 의 `PIPELINE_UUID`·`CLAUDE_CONFIG_DIR` 두 줄도 뺀다. 그 외 state 에서는 두 줄이 prompt 첫머리에 반드시 있어야 하며 빠지면 `team_agent_env_guard.sh` 가 막는다.
- 모델은 사용자가 지정했을 때만 `model` 로 넘긴다. 나머지는 기본값을 쓴다.
- spawn 이 차단·실패하면 차단 문구를 읽고 빠진 값을 채워 같은 도구로 다시 호출한다. 그래도 안 되면 사유를 사용자에게 보고하고 멈춘다. 메인이 대신 답하지 않는다.
- Agent 호출 직후 ofinish 가 누락 없이 정리하도록 `mcp__oio__file_write` 로 `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${UUID}/agents/${NAME}` 를 방어적으로 등록한다. 내용은 `${NAME}` 이다.
- PostToolUse 가 F-AGENT-2(in-process 서브에이전트로 실행됨)를 알리면 그 사실을 결과 보고에 함께 적는다.

## Step 5: 결과 전달과 정리

1. spawn 직후 질답 팀원에게 맡긴 사실을 1줄 알리고 턴을 끝낸다. 결과를 기다리며 같은 질문을 직접 조사하지 않는다.
2. 팀원 답변이 오면 가공하지 않고 사용자에게 그대로 전달한다.
3. 후속 질문은 같은 팀원에게 SendMessage 로 넘긴다. 메인이 처리하지 않는다.
4. 팀원이 [작업 위임] 을 보내면 메인이 수행 여부를 판단하고, 수행한다면 oia inflight_route.md 의 수정 명령 경로나 파이프라인으로 처리한다. 질답 팀원에게 되돌려 시키지 않는다.
5. 질답이 끝나도 종료하지 않는다. shutdown_request 를 보내지 않고 no_kill·agent_keep 마커도 그대로 둔다. 팀원은 남아서 다음 질문을 기다린다.
6. 사용자가 명시로 종료를 지시했을 때만 `SendMessage(to=NAME, message={"type":"shutdown_request","reason":"사용자 종료 지시"})` 를 보내고, 그 뒤 `mcp__oio__file_delete` 로 no_kill·agent_keep 마커를 지운다. agents/ 등록 파일은 ofinish 정리에 맡긴다.
7. ofinish·oinit 등 정리 단계에서도 oqa-N 은 보충 shutdown 대상에서 뺀다(각 스킬의 no_kill 보존 문구 참조).

## 자율 준수 한계

이 스킬의 제약은 팀원 지시문 규칙뿐이다. 수동 상주 모드에는 차단 hook 을 두지 않았다. 파이프라인 활성 중 라우팅 미경유 차단은 oi_route_guard·F-INTAUG-3 이 oia 기준으로 맡는다.

- 질답 팀원은 general-purpose 라 Edit·Write 도구를 가진다. 지시문을 어겨도 물리적으로 막지 못한다.
- 위반은 team-lead 가 사후 관찰로만 알 수 있다. 위반을 발견하면 결과를 되돌리고 사용자에게 보고한다. 지시문이 유일한 방어선이며, 준수는 통계적으로도 보증되지 않는다.

## 사용 예

- `/oqa 이 훅은 어느 이벤트에서 호출돼?`, `/oqa 최근 커밋에서 바뀐 스킬이 뭐야?` → 수동 상주 모드
- `/oqa` → 질문을 묻고 답으로 spawn 한다(수동 상주 모드).
