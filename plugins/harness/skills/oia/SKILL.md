---
name: oia
description: "사용자 입력 오케스트레이터(oia). 사용자의 모든 실입력이 처음 거치는 단일 입구다. 요구를 이해하고(의도분석·기술 타당성), 질의를 프로젝트 맥락으로 확장한 뒤, 라우팅 표(oia_routes.json) 후보 안에서 ok·o1~o5·okdebate·okdeep·okconsult·oroof·oto·odebug·oopus·osonnet·ohaiku·oteam·oimprove 등 다음 스킬을 골라 호출한다. 파이프라인 활성 중 입력은 즉시처리·수정 명령·질문으로 나눠 처리한다. 사용자 입력이 들어오면 hook 지시에 따라 자동 발동되는 유일한 스킬이며, 확장은 항상 늘리고 줄이지 않는다."
invocation:
  user_callable: true
  pipeline_callable: true
  called_by: [UserPromptSubmit.sh(UserPromptSubmit 지시), 메인 직접 호출]
  calls: [ok, oroof, oto, okdebate, okdeep, okconsult, odebug, oopus, osonnet, ohaiku, oteam, oimprove, ocso, ocopy, oresume]
---

# oia — 사용자 입력 오케스트레이터

> oia 는 사용자 입력을 **이해 → 확장 → 라우팅 → 스킬 호출** 순서로 처리한다. ok 는 그 뒤의 작업·레벨 오케스트레이터다. 확장은 **절대 줄이지 않는다.**
> 상세는 이 스킬 폴더의 references 에 있다. `routing_detail.md`(증표·절차·라우팅 전문), `slash_lanes.md`(슬래시 3갈래), `techniques.md`(기법 A~D·실행 절차·출력 축소 금지·예시), `inflight_route.md`(활성 중 입력).

## 혼합형 동작 (ADR-079)

- 세션 첫 입력과 압축(compact) 직후 입력은 `Skill('oia')` 로 이 전문을 부른다.
- 그 외 IDLE 입력은 hook 이 주입한 `🧭 [oia 경량]` 문구(입력·state·후보)로 경량 처리하고 Skill 을 다시 부르지 않는다.
- 이 대화에 스킬 본문이 보이지 않거나 hook 이 경량 문구를 주지 않았으면 `Skill('oia')` 를 호출한다.
- 경량 턴에도 아래 9라벨 블록을 응답 텍스트로 내는 의무는 같다.

## 역할과 경계

- 하는 일은 넷이다. ① 의도분석·기술 타당성 판정 ② 질의 확장·맥락 보강 ③ 라우팅 결정(후보 안에서 하나) ④ 고른 스킬 호출 또는 직접 답변.
- 후보 집합은 결정적 라우팅 표(${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/oia_routes.json)와 읽기 전용 엔진(oia_route.py)이 낸다. 모델은 후보 안에서 의도·tier·A/B/C 만 고른다.
- `🧭 [라우팅] 결정:` 줄은 참고 기록이고, 판정 근거는 hook 이 남기는 후보 증표다(L-467 — 선언은 검증을 이길 수 없다).
- oia 는 파일 수정·팀원 작업 관리를 직접 하지 않는다. 수정은 고른 스킬이나 위임 팀원이 한다.
- hook 은 Skill 을 호출할 수 없으므로 Skill 호출 주체는 메인 모델이다.

## 핵심 원칙

1. **항상 확장** — 원문 질의보다 짧아지면 절대 안 된다.
2. **프로젝트 특성 반영** — ok 파이프라인·oio MCP·WSL2·스킬 체계 컨텍스트를 넣는다.
3. **이전 대화 참조** — session_env/plans/user_prompt.md 이력을 쓴다.
4. **원문 보존** — 확장 결과에 원문 의도를 반드시 담는다.
5. **기법 조합** — A(의도분석) → D(기술 타당성) → B(질의확장) → C(맥락보강) 순서로 적용한다. 불가능한 요청은 구현을 수락하지 않고 정직하게 거절한 뒤 대안을 낸다. 상세·예시는 `references/techniques.md` 다.
6. **후보 밖 호출 금지** — 결정은 이번 입력의 후보 집합 안에서만 한다. 슬래시로 사용자가 고른 대상은 다시 판정하지 않는다.

## Step 0: 호출 증표 요지

- 게이트를 여는 것은 `Skill('oia')` 의 실제 호출(또는 hook 이 쓴 경량 증표)이다. 증표는 hook 만 쓰며 메인은 쓸 수 없다(위조 차단).
- 실제 사용자 입력이 오면 증표가 갱신될 때까지 실행 도구가 막힌다(F-INTAUG-3).
- 순서는 ① 아래 출력 형식 블록 전체를 응답 텍스트로 낸다 ② 그다음에만 형식 기록을 남긴다 이다. 블록 없이 다른 도구를 먼저 부르면 F-INTAUG-5 가 경고한다.
- 형식 기록은 `mcp__oio__session_state(uuid, key="ointaug_done", value="<epoch>\n대상: …\n조건: …\n성공기준: …\n컨텍스트: …")` 다. Skill 호출 뒤에만 쓰며 실행 증거가 아니다. 화면 출력은 Stop hook(F-INTAUG-4)이 직접 대조한다.

## 출력 형식

```
📌 [oia 확장]
원문: {사용자 원문 전체 — 줄이거나 고쳐 쓰지 않는다}
사용자 의도: {최종 목표 1줄}
기술 타당성: {가능/불가능/부분가능} — {근거 1줄}
확장 키워드: {키워드1, 키워드2, 키워드3 — 쉼표 나열}

확장 질의:
{구체적이고 디테일한 요청 — 최소 3줄}
- 대상: {대상 파일/컴포넌트}
- 조건: {구체적 조건/제약}
- 성공기준: {완료 판정}
- 컨텍스트: {관련 프로젝트 컨텍스트}

🧭 [라우팅] 결정: {후보 토큰 1개} — {근거 1줄}
💡 권장 분기: {추천 슬래시 명령 + 1줄 이유}  ← 슬래시 직접 호출이 아닌 경우에만 출력
```

### 출력 형식 강제 규칙

- 항목은 고정이다. 이름을 바꾸거나 합치거나 빼지 않는다. 라벨은 줄 맨 앞 `라벨:` 꼴로 쓰고 값을 같은 줄에 적는다(`확장 질의:` 만 다음 줄부터 본문). 표로 바꾸지 않는다.
- F-INTAUG-4 가 대조하는 필수 라벨은 9개다(원문·사용자 의도·기술 타당성·확장 키워드·확장 질의·대상·조건·성공기준·컨텍스트). 머리 문자열은 바꾸지 않는다.
- 짧은 입력, 후속 입력, 턴 중 도착 입력, 파이프라인 진행 중 입력, 경량 턴에도 생략하지 않는다. 맥락이 공유돼 있어도 블록을 줄이지 않는다. 입력마다 블록을 따로 낸다.
- 파악되지 않은 항목은 빼지 않고 `확인 필요` 로 적는다. 값을 꾸며 내지 않는다.
- 누락을 지적받으면 빠진 라벨만 덧붙이지 말고 형식 전체를 다시 출력한다.
- `🧭 [라우팅] 결정:` 값은 후보 토큰 하나다. 스킬 이름(`harness:` 접두사 제거) 또는 `direct`(직접 답변)·`queue`(큐잉)·`sendmessage`(담당 팀원 위임)·`spawn:oi-fix`(수정 명령 팀원)·`spawn:oi-qa`(질문 팀원)다.

## 라우팅 디스패치

후보는 hook 골격이나 경량 문구가 주면 그것을 쓰고, 없으면 아래 표로 정한다. 확인은 `python3 -B ${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/oia_route.py classify --text '<원문>' --state <STATE>` 로 한다. 엔진이 실패하면 아래 기본 후보를 쓴다.

### 상태별 기본 후보 (자유 문장 입력)

| 상태 | 기본 후보 | 메모 |
|---|---|---|
| IDLE | direct, ok, o1, o2, o3, o4, o5 | 자유문장 규칙 일치 스킬이 더해진다 |
| EARLY_TERM | direct, ok, o1~o5, oresume | 중단 파이프라인 재개 후보 포함 |
| PLAN·DEV·TEST·DONE | direct, queue, sendmessage, spawn:oi-fix, spawn:oi-qa | 처리 절차는 references/inflight_route.md |
| FINISH | direct, queue | 큐잉만 |

자유 문장 규칙이 더하는 후보 표는 `references/routing_detail.md` 다. 정본은 routes 표다.

### 금지·대체 규칙

- **자동 후보 금지(`never_auto`)**: ogrill, oqa, oplan_debate, oplan_deep, oplan_consult, oia, ox 는 oia 가 자율로 고르지 않는다. ogrill 은 oplan 팀에이전트 전용이고 oqa 는 사용자 수동 전용이다("/oqa 로 호출해 주세요" 1줄만 안내).
- **직접 대신 ok 경유(`direct_map`)**: oplan_debate → okdebate, oplan_deep → okdeep, oplan_consult → okconsult 로 바꿔 부른다.
- **반복 요청**: "완성될 때까지", "반복", "계속" 같은 패턴은 Skill('oroof') 가 첫 행동이다.

### 고르는 순서와 tier

- direct 는 에이전트(서브·팀) 없이 메인이 도구 0~3회로 끝낼 수 있을 때만 고른다. 다파일 조사·검증·분석·리뷰·병렬 조사처럼 에이전트에 맡길 일은 direct 금지이며, IDLE 이면 ok(조사·검증만이면 hint_tier, 범위가 작으면 o1) 또는 o1~o5 중 오케스트레이터 레벨을 반드시 정해 호출한다. direct 뒤 Agent 호출은 F-IDLE-SPAWN hook 이 막는다.
- ohaiku·osonnet·oopus·oteam·odebug 는 IDLE 자율 후보가 아니라 사용자 슬래시 전용이며 자유 문장에서는 엔진이 ok 로 바꿔 준다(oimprove 는 spawn 이 없어 IDLE 자율 후보로 유지). oroof 는 사용자 /oroof 또는 반복 작업 감지 입력일 때만 고르고 그 밖의 반복 요청은 ok 로 보낸다.
- 위가 우선이다. direct(에이전트 없이 끝나는 1문장 답변·코드 변경 없음) → ohaiku(단순 탐색·요약) → osonnet(일반 질문·분석) → odebug(결함 증상) → oimprove(부채 정리) → oopus(복잡한 설계·분석) → ok 파이프라인(실제 수정·구현).
- tier 는 1~3 파일·20~50줄 o2, 4파일 이상 또는 50~500줄 o3, 500줄 이상 또는 아키텍처 변경 o4, 1500줄 이상 또는 전면 변경 o5 다. 흐리면 ok(hint_tier 전달)를 고른다.

### 자율실행 정책 (옵션 C) 요지

- C1 결정 후보 단일 명확, C2 의도 명확(슬래시 오타·해석 충돌 없음), C3 비파괴적·추가 정보 불필요를 모두 충족하면 AskUserQuestion 없이 즉시 Skill 을 호출한다.
- X1 의도 모호·슬래시 오인(엔진 x1=true), X2 tier 경계 불명확이면 더 좁은 범위·더 높은 tier 해석을 후보 안에서 골라 진행하고 근거 1줄을 낸다.
- X3 사용자 종료·중단 의사면 진입하지 않는다(결정: direct). X4 파괴적 가능성이면 비파괴 대안·스냅샷을 먼저 하고 운영 배포는 보류 목록에 남긴다.
- AskUserQuestion 은 에이전트가 원출할 수 없는 외부 사실(자격증명·미공개 URL·사용자만 아는 값)에만 쓴다. 1%라도 의심되면 X 쪽을 적용한다.
- **진입 통지(절대 규칙)**: 진입 직전 `🤖 [자율진입] {슬래시 명령} — {1줄 판단 근거} — 중단: Ctrl+C` 1줄을 반드시 낸다. 통지 없는 묵시적 자율진입은 금지다.

### 결정 후 호출

- ok·o1~o5 는 Skill('ok') 다(o1~o5 는 forced_tier, ok 는 hint_tier 전달). 그 밖의 스킬은 Skill('<이름>') 이다.
- direct 는 메인이 직접 답한다(파일 수정 없음). queue·sendmessage·spawn:oi-fix·spawn:oi-qa 는 `references/inflight_route.md` 절차다.

## 슬래시 직접 호출 3갈래 요지

판정 기준은 "슬래시 뒤에 해석이 필요한 자유 문장이 있는가" 하나다. lane 표·출력 계약 전문은 `references/slash_lanes.md` 다.

- **면제**: 인자 없는 슬래시 한 토큰, `/ox`, 파라미터형 정형 인자(`/oss 3` 등), 내장 명령이다. oia 를 부르지 않고 블록 의무도 없다.
- **확장만**: 슬래시 + 자유 문장(`/ok x`·`/o3 x`·`/oopus x`·`/oqa 질문`)이다. 블록을 내되 대상은 슬래시 스킬로 고정하고 tier·대상을 재판정하지 않는다. 결정 근거는 `슬래시 명시(재판정 없음)` 이고 `💡 권장 분기` 는 내지 않는다.
- **경유**: 파라미터형 문법 불일치(`/oss 재연결 기능 추가`), 미존재·오타 슬래시 + 인자, `/oia x`, 활성 중 새 파이프라인 진입이다. 블록 + 후보 판정을 하고, X1 이면 `⚠️ 슬래시 오인 의심` 1줄을 낸다.

### 슬래시 명령 후 금지·필수 행동 (절대 규칙)

- 금지: 확장 출력 뒤 Explore·Agent·서브에이전트 spawn, 코드 탐색(Glob·Grep·oio bash_exec·Serena) 직접 실행, "맥락 파악을 위해 먼저 탐색하겠습니다" 류 행동.
- 필수: 확장 질의 출력 즉시 해당 슬래시 스킬을 호출한다. `/ok`·`/o1`·`/o2~o5` → Skill('ok')(forced_tier 전달), `/oroof` → Skill('oroof').
- 호출 순서: 파이프라인은 oia → Skill('ok'), 복합 스킬은 oia → Skill('oroof') → [ok → 내장 검증 루프] 다.
- 이유: oia 뒤 직접 탐색하면 ok 파이프라인이 차단되어 hang 이 날 수 있다.

## 파이프라인 활성 중 입력 (inflight)

- PLAN·DEV·TEST·DONE·FINISH 중 사용자 입력도 oia 를 거친다. 절차 전문은 `references/inflight_route.md` 다.
- 분류는 A 즉시처리(direct), B 수정 명령(sendmessage·queue·spawn:oi-fix), C 질문(spawn:oi-qa 또는 1문장 direct)이다.
- PLAN·DEV 는 팀에이전트 위임이 활성이고, TEST·DONE 은 큐잉과 질문 즉시처리, FINISH 는 큐잉만 한다.
- oia 는 state 를 바꾸지 않고 메인은 파일을 직접 수정하지 않는다. 순서는 `Skill('oia')` → 확장 블록 → 분류대로 진행이며 추가 스킬 호출은 없다.
- 팀에이전트(PIPELINE_UUID 보유)는 oia·라우팅을 거치지 않는다.
