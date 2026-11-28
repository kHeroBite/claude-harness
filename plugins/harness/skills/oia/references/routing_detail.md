# oia 라우팅·증표·절차 상세

> oia `SKILL.md` 본문에서 옮긴 상세 절이다(2026-11-21 혼합형 전환 때 본문 축소, ADR-079). 내용은 옮기기 전 원문 그대로다.
> 본문 요약과 이 문서가 다르면 이 문서를 따르고, 후보 표는 routes 표(${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/oia_routes.json)가 정본이다.
> 이 문서에서 「출력 형식」 블록은 `SKILL.md` 의 `## 출력 형식` 절을, 「슬래시 직접 호출 3갈래」 는 `slash_lanes.md` 를, 기법 A~D·실행 절차·출력 축소 금지·예시는 `techniques.md` 를 가리킨다.

## Step 0: 호출 증표는 hook 이 쓴다 + 확장 질의 형식 기록

**게이트를 여는 것은 `Skill('oia')` 의 실제 호출이다.** hook 은 oia 이름만 인정한다(구 이름 ointaug 는 2026-11-13 조기 제거, skill_alias.py). Skill 실행 직후 `PostToolUse_Skill_ointaug_format.sh`(파일명은 P4 까지 유지)가 다음 증표를 직접 쓴다. 메인은 이 증표를 쓸 수 없다(`PreToolUse_ointaug_turn_gate.sh` 의 위조 차단이 막는다).

- 신 증표 `session-env/${UUID}/oia_invoked`(input_id·세대 포함)와 구 증표 `ointaug_invoked` 를 같은 시점에 이중으로 쓴다.
- `Skill('oia')` 로 부르고 파이프라인이 활성(PLAN·DEV·TEST·DONE)이면 라우팅 증표 `oi_invoked` 도 같은 input_id 로 쓴다. 그래서 파이프라인 활성 중에도 `Skill('oia')` 1회로 라우팅 게이트까지 열린다.
- 결합 `oia_bind_<tool_use_id>`·후보 증표 `oia_proof_<input_id>.json` 은 hook 이 기록한다. 이 스킬은 그 파일을 읽지도 쓰지도 않는다.
- `PreToolUse_Skill_ointaug_gate.sh`(F-INTAUG-1)는 IDLE 파이프라인 진입 시 증표 mtime 을 이번 입력 기준점과 대조한다.
- `PreToolUse_ointaug_turn_gate.sh`(F-INTAUG-3)는 실제 사용자 입력(턴 중 도착 포함)이 들어오면 증표가 갱신될 때까지 SendMessage·Agent·bash_exec(date 단독 제외)·파일 쓰기 등 실행 도구를 막는다. 팀원 메시지·시스템 알림·`/ox` 는 해당 없다.
- ⚠️ 사이클174 실사고에서 메인이 Skill 호출 없이 `session_state(key="ointaug_done")` 만 써서 진행했다(입력 13건 중 9건). `ointaug_done` 은 Skill 호출 **뒤에만** 쓸 수 있다. 호출 전에 쓰면 F-INTAUG-3 가 막는다.

Skill 호출 후에는 순서를 지킨다. ① 먼저 아래 「출력 형식」 블록 전체를 응답 텍스트로 출력한다. ② 그다음에만 아래 형식 기록을 남긴다(F-INTAUG-2 형식 검사용이며 게이트 해제 수단이 아니다). 블록 텍스트 없이 다른 도구(session_state 포함)를 먼저 부르면 `PreToolUse_ointaug_turn_gate.sh` 의 F-INTAUG-5 가 경고한다(2026-11-11 — Stop F-INTAUG-4 차단의 80% 가 블록 텍스트 전무였다).

```
mcp__oio__session_state(uuid="${UUID}", key="ointaug_done",
  value="<epoch>\n대상: {파일/컴포넌트}\n조건: {제약}\n성공기준: {완료 판정}\n컨텍스트: {프로젝트 상태}")
```

- 기록 키 이름 `ointaug_done` 은 표식 파일명이라 P4(TODO-059)까지 바꾸지 않는다.
- 첫 줄은 epoch 초다(기록용). 게이트 판정은 이 값이 아니라 파일 mtime 과 이번 입력 기준점(`last_prompt_epoch`) 대조로 한다. AskUserQuestion 응답 대기 같은 유휴 시간과 무관하게 이번 기준점 이후 생성된 마커는 통과한다. TTL 600초는 기준점 파일이 없거나 미래인 경우의 폴백이다.
- **2~5번째 줄은 확장 질의 4항목이며 F-INTAUG-2 가 검사한다.** 누락 시 stderr 경고로 같은 턴 안에서 보강을 요구한다.
  ⚠️ **마커에만 적고 화면 출력을 생략하는 것은 규칙 회피다.** 이 기록은 화면 출력을 증명하지 못한다. 화면 출력은 `Stop_ointaug_output_guard.sh`(F-INTAUG-4)가 턴 종료 때 어시스턴트 텍스트에서 직접 대조한다.
- 경로 이중화 대응으로 `session_state` 도구를 쓰면 양쪽 base 에 자동 기록된다.
- 이 기록은 실행 증거가 아니다. 증거는 hook 이 쓰는 증표뿐이다. Skill 호출 없이 이 기록만 쓰는 것은 CLAUDE.md 「스킬 회피 안티패턴」 위반이며 F-INTAUG-3 가 물리 차단한다.

출력 축소 금지 실사고 서술과 실행 절차(Step 1~6)는 `techniques.md` 에 있다.

## 출력 형식 강제 규칙 (전문)

- 위 항목은 고정이다. 이름을 바꾸거나 합치거나 빼지 않는다. 각 라벨은 줄 맨 앞에 `라벨:` 형태로 쓰고 값을 같은 줄에 적는다(`확장 질의:` 만 다음 줄부터 본문). 표로 바꾸지 않는다.
- F-INTAUG-4 가 대조하는 필수 라벨은 9개다(원문·사용자 의도·기술 타당성·확장 키워드·확장 질의·대상·조건·성공기준·컨텍스트). 머리 문자열(`📌 [oia 확장]`)은 판정에 쓰이지 않지만 바꾸지 않는다.
- 짧은 입력, 후속 입력, 턴 중 도착 입력, PLAN·DEV 등 파이프라인 진행 중 입력에도 생략하지 않는다. 맥락이 충분히 공유돼 있어도 같다.
- 파악되지 않은 항목은 빼지 않고 `확인 필요`처럼 그 사실을 값으로 적는다. 값을 꾸며 내지 않는다.
- 항목 수와 핵심 원칙 1은 충돌하지 않는다. 원문 줄이 원문 전체를 담고 나머지 항목이 내용을 더하므로 결과는 항상 원문보다 길다.
- 턴 중 도착 입력으로 oia 를 연달아 호출하면 입력마다 블록을 내는 것이 원칙이다. 출력 의무는 입력별로 따로 남는다.
- F-INTAUG-4 가 누락을 지적하면 빠진 라벨만 덧붙이지 말고 위 형식 전체를 다시 출력한다. 대조 대상은 `/ox`·팀원 메시지·시스템 알림으로 열린 턴과 compact 직후를 제외한다.
- `🧭 [라우팅] 결정:` 의 값은 후보 토큰 하나다. 후보 토큰은 스킬 이름(`harness:` 접두사 제거) 또는 특수 토큰 `direct`(직접 답변)·`queue`(큐잉)·`sendmessage`(담당 팀원 위임)·`spawn:oi-fix`(수정 명령 팀원)·`spawn:oi-qa`(질문 팀원)다.

## 라우팅 디스패치 (oia_routes.json 기준)

### 후보 집합을 얻는 법

1. hook 골격이 있으면 그것을 쓴다. Skill 실행 직후 Post_format 이 additionalContext 로 원문 머리·입력번호·state·정렬 후보 목록을 미리 채워 준다(routes 의 `skeleton` 스위치가 켜져 있을 때).
2. 골격이 없으면 아래 표의 규칙으로 후보를 정한다. 블록을 낸 뒤에는 읽기 전용 엔진으로 확인할 수 있다.
   `python3 -B ${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/oia_route.py classify --text '<원문>' --state <STATE>`
   출력 JSON 의 `lane`·`candidates`·`x1`·`reasons` 를 본다. 이 엔진은 세션 파일을 쓰지 않는다.
3. 결정은 후보 안에서만 한다. 후보에 없는 스킬을 부르지 않는다. 엔진이 실패(`route_ok:false`)하면 아래 표의 상태 기본 후보를 쓴다.

### 상태별 기본 후보 (자유 문장 입력)

| 상태 | 기본 후보 | 메모 |
|---|---|---|
| IDLE | direct, ok, o1, o2, o3, o4, o5 | 자유문장 규칙 일치 스킬이 더해진다 |
| EARLY_TERM | direct, ok, o1~o5, oresume | 중단 파이프라인 재개 후보 포함 |
| PLAN·DEV·TEST·DONE | direct, queue, sendmessage, spawn:oi-fix, spawn:oi-qa | 처리 절차는 references/inflight_route.md |
| FINISH | direct, queue | 큐잉만 |

### 자유 문장 규칙이 더하는 후보 (routes `freetext_rules` 요약)

| 의도 | 후보 |
|---|---|
| 코드·문서 변경 요청 | ok(tier 는 oplan 이 결정) |
| 결함 증상 | odebug, ok |
| 누적 부채 정리·리팩토링 | oimprove, ok |
| 보안 감사 | ocso |
| 새 프로젝트 기본 환경 | ocopy |
| 토론 계획 | okdebate |
| 심층 설계 | okdeep |
| 이종 AI 협업 계획 | okconsult |
| 반복 완수("끝날 때까지" 등) | oroof |
| 자율주행 완주 | oto |
| 모델 지정 위임 | oopus, osonnet, ohaiku |
| 팀에이전트 강제 위임 | oteam |
| 화면 확인·디스크·부하·회고·재개·배포·갱신·롤·오픈소스·메타분석·대화 동기화·가드 수정 | oss, pdisk, pload, oretro, oresume, oUpload, oUpdate, orole, ogithub, oinsights, osync, oguard |
| OS·PC 종료·재부팅 직전 저장 | oshutdown(파이프라인 활성 중에도 후보 — routes `active_rule_candidates` 한정 예외) |
| 질문 | direct |

- 정본은 routes 표다. 이 요약과 표가 다르면 표를 따른다.

### 금지·대체 규칙

- **자동 후보 금지(`never_auto`)**: ogrill, oqa, oplan_debate, oplan_deep, oplan_consult, oia, ox 는 oia 가 자율로 고르지 않는다.
  - ogrill 은 oplan 팀에이전트 전용이다(CLAUDE.md ogrill 호출 정책). 사용자가 `/ogrill` 로 직접 입력했을 때만 그대로 진행한다.
  - oqa 는 사용자 수동 전용이다. 상주 질답이 필요해 보이면 "/oqa 로 호출해 주세요" 1줄만 안내한다.
- **직접 대신 ok 경유(`direct_map`)**: oplan_debate → okdebate, oplan_deep → okdeep, oplan_consult → okconsult 로 바꿔 부른다.
- **반복 요청**: "완성될 때까지", "반복", "계속" 같은 반복 수행 패턴은 Skill('oroof') 가 첫 행동이다(CLAUDE.md 반복 작업 자동화 안내).

### 고르는 순서 (후보가 여럿일 때 — 위가 우선)

1. 단순질문(direct) — 에이전트 없이 메인이 도구 0~3회로 끝나는 1문장 답변이고 코드 변경 없음, 정보 확인만이다. 다파일 조사·검증·분석처럼 에이전트에 맡길 일은 direct 가 아니며 IDLE 이면 ok·o1~o5 레벨을 정해야 한다(F-IDLE-SPAWN 이 direct 뒤 Agent 호출을 막는다). 자유 문장에서 ohaiku·osonnet·oopus·oteam·odebug 후보는 엔진이 ok 로 바꾼다. 예는 "이 변수명 뭐야?", "Git push 됐어?" 다.
2. ohaiku — 단순 탐색·요약·grep·계산이다.
3. osonnet — 일반 질문·분석·설명이고 코드 수정이 없다.
4. odebug — 버그·에러·비정상 동작 보고다. 6단계 진단 절차(재현→최소화→가설→측정→수정→회귀)로 즉시 들어간다.
5. oimprove — 기존 코드베이스 정리·리팩토링·부채 청소다. 분석 후 ok 로 위임한다.
6. oopus — 복잡한 설계·디버깅·트레이드오프 분석이다.
7. ok 파이프라인 — 실제 코드 수정·추가·구현이다. tier 를 확신하면 o1~o5 를 직접 고른다.
   - 1~3 파일, 20~50줄 → o2
   - 4파일 이상 또는 50~500줄 → o3
   - 500줄 이상 또는 아키텍처 변경 → o4
   - 1500줄 이상 또는 전면 변경 → o5
   - tier 가 흐리면 ok(hint_tier 전달)를 고른다. oplan 이 탐색 뒤 확정한다.

### 자율실행 정책 (옵션 C)

```yaml
자율실행_조건 (C1·C2·C3 모두 충족 → AskUserQuestion 없이 즉시 Skill 호출):
  C1. 결정 후보 단일 명확: ok 파이프라인 + tier 명확, 또는 단일 위임 스킬 명확
  C2. 의도 명확: 슬래시명령 오타·해석 충돌 없음. 사용자 문장에서 행위 동사가 명확히 식별됨
      위반_예시: "/oss 재연결 기능 추가해줘" — oss 는 스크린샷 스킬이고 뒤 문장은 기능 추가 의도 → X1
  C3. 비파괴적 + 추가 정보 불필요: DB 마이그레이션·대규모 리팩토링·배포 등 위험 작업 제외

보수적_자율진행 (X1~X4 중 1개라도 해당 → 묻거나 기다리지 않고 가장 보수적인 해석으로 진행, 근거 1줄 출력):
  X1. 의도 모호 / 슬래시명령 오인 가능성 (엔진 출력 x1=true 가 결정적 신호다)
  X2. tier 경계 불명확 (o3 vs o4 — 500줄 경계, 아키텍처 변경 여부 불확실)
  X3. 사용자 명시 종료·중단 의사
  X4. 파괴적 가능성 (DB 마이그레이션, 대규모 리팩토링, 배포 등 되돌리기 어려운 작업)
  처리:
    - X1·X2 → 더 좁은 범위·더 높은 tier 쪽 해석을 후보 안에서 골라 진행하고 근거를 출력한다.
    - X3 → 파이프라인에 진입하지 않고 멈춘다(결정: direct).
    - X4 → 비파괴 대안·스냅샷을 먼저 수행하고, 운영 배포는 실행하지 않고 보류 목록에 남긴다.
    - AskUserQuestion 은 에이전트가 원출할 수 없는 외부 사실(자격증명·미공개 URL·사용자만 아는 값)에만 쓴다.

자율실행_진입_통지 (절대 규칙 — 진입 전 반드시 1줄 출력):
  형식: "🤖 [자율진입] {슬래시 명령} — {1줄 판단 근거} — 중단: Ctrl+C"
  예시: "🤖 [자율진입] /ok (o3) — 명확한 코드수정 요청, 4개 파일 수정 예상 — 중단: Ctrl+C"
  이유: 잘못된 파이프라인이 실행되기 전에 사용자가 즉시 인지·중단할 수 있다
  금지: 통지 없는 묵시적 자율진입
```

### 결정 후 호출 표기

| 결정 | 호출 |
|---|---|
| ok·o1~o5 | Skill('ok') (o1~o5 는 forced_tier 를, ok 는 hint_tier 를 전달) |
| okdebate·okdeep·okconsult | Skill('okdebate')·Skill('okdeep')·Skill('okconsult') |
| oroof | Skill('oroof') — 내부에서 ok → 검증 루프 순서로 실행 |
| oto | Skill('oto') |
| 위임·전문 스킬 | Skill('<이름>') (odebug·oopus·osonnet·ohaiku·oteam·oimprove·ocso·ocopy 등) |
| direct | 메인이 직접 답한다(파일 수정 없음) |
| queue·sendmessage·spawn:oi-fix·spawn:oi-qa | references/inflight_route.md 절차 |

## 파이프라인 활성 중 입력 (inflight)

- PLAN·DEV·TEST·DONE·FINISH 중 사용자 입력도 oia 를 거친다. 처리 절차 전문은 이 스킬 폴더의 `references/inflight_route.md` 다.
- 분류는 A 즉시처리(direct), B 수정 명령(sendmessage·queue·spawn:oi-fix), C 질문(spawn:oi-qa 또는 1문장 direct) 세 가지다.
- 상태별로 다르다. PLAN·DEV 는 팀에이전트 위임이 완전 활성이고, TEST·DONE 은 큐잉과 질문 즉시처리를 함께 하며, FINISH 는 큐잉만 한다.
- oia 는 state 를 바꾸지 않는다. 메인이 직접 파일을 수정하지 않는다(write_guard 가 DEV 에서 막는다).
- 호출 순서는 `Skill('oia')` → 확장 블록 → inflight_route.md 분류대로 진행이다. hook 이 `💬 [oia 라우팅]` 을 냈어도 추가 스킬 호출은 없다(구 oqa 라우터 별칭은 2026-11-13 제거).
- 팀에이전트(PIPELINE_UUID 보유)는 oia·라우팅을 거치지 않는다.

## 주의사항

- oia 는 질의 확장과 라우팅이 주목적이다. 조건이 충족되면 옵션 C 정책에 따라 파이프라인에 자율진입한다.
- 자율진입 전 `🤖 [자율진입]` 통지 1줄은 생략하지 않는다.
- 자율실행 판정에 1%라도 의심이 있으면 X 조건의 보수적 자율진행을 적용한다. 묻고 기다리지 않고 가장 안전한 해석으로 진행한다.
- 이전 대화 참조 시 session_env/plans/user_prompt.md 파일을 읽는다.
- 구 이름 스텁(ointaug)은 2026-11-13 삭제됐다. 모든 문구와 다른 스킬의 호출 표기는 `Skill('oia')` 를 쓴다.
- 정직 표시: IDLE 자유 문장의 후보는 넓어서 정합 판정의 실효가 작다. 자동 발동 차단의 실효는 description 정리(자율 준수)와 입구 게이트(oia 전 실행 도구 거절)의 조합에 있다.

## 본문에 요약으로 남긴 절의 원문 (머리말·역할과 경계·핵심 원칙)

> oia 는 사용자 입력을 **이해 → 확장 → 라우팅 → 스킬 호출** 순서로 처리하는 핵심 오케스트레이터다.
> ok 는 작업·레벨 오케스트레이터(계획→구현→시험→마무리)이고, oia 는 그 앞에서 "이 입력을 어디로 보낼지"를 정한다.
> 확장은 **절대 줄이지 않는다.**

### 역할과 경계

- oia 가 하는 일은 네 가지다. ① 의도분석·기술 타당성 판정 ② 질의 확장·맥락 보강 ③ 라우팅 결정(후보 안에서 하나 고르기) ④ 고른 스킬 호출 또는 직접 답변.
- 후보 집합은 결정적 라우팅 표가 낸다. 표는 ${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/oia_routes.json, 엔진은 ${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/oia_route.py 다(읽기 전용, stdout 만 낸다). 모델은 후보 안에서 의도·tier·A/B/C 만 고른다.
- 모델의 `🧭 [라우팅] 결정:` 줄은 참고 기록이다. 판정 근거는 hook 이 남기는 후보 증표(`oia_proof_<input_id>.json`)다(L-467 — 선언은 검증을 이길 수 없다).
- oia 는 파일 수정·팀원 작업 관리를 직접 하지 않는다. 수정은 고른 스킬이나 위임 팀원이 한다.
- hook 은 Skill 을 호출할 수 없다. 그래서 후보가 정해진 뒤 `🤖 [자율진입]` 통지 1줄을 내고 Skill 을 부르는 주체는 메인 모델이다.

### 핵심 원칙

1. **항상 확장** — 원문 질의보다 짧아지면 절대 안 된다.
2. **프로젝트 특성 반영** — ok 파이프라인·oio MCP·WSL2·스킬 체계 컨텍스트를 넣는다.
3. **이전 대화 참조** — session_env/plans/user_prompt.md 이력을 쓴다.
4. **원문 보존** — 확장 결과에 원문 의도를 반드시 담는다.
5. **기법 조합** — 의도분석·질의확장·맥락보강을 함께 적용한다.
6. **후보 밖 호출 금지** — 라우팅 결정은 이번 입력의 후보 집합 안에서만 고른다. 슬래시로 사용자가 이미 고른 대상은 다시 판정하지 않는다.
