---
name: otest_infra
description: "Phase 1 인프라 검증 라우터 — 빌드+배포+로그. otest에서 1차로 호출. 빌드되고 실행되는지 확인."
invocation:
  user_callable: false
  pipeline_callable: true
  called_by: ["otest"]
  calls: ["otest_build", "otest_run", "otest_log"]
---

# otest_infra — Phase 1 인프라 검증

## 역할

"빌드되고 실행되나?" — 인프라 레벨 검증

## 실행 순서

1. **Skill('otest_build')** — 빌드 (프로젝트별 INFRA.md 빌드 절)
   - 증거: evidence/build_ok (exit_code=0, build_log_hash)
   - 실패 → odev 역라우팅 권고 반환

2. **Skill('otest_run')** — 배포+헬스체크 (프로젝트별 INFRA.md 배포 절)
   - 증거: evidence/deploy_ok, evidence/run_ok
   - 실패 → odev 역라우팅 권고 반환

3. **Skill('otest_log')** — 빌드/구동 로그 분석 (ERROR/WARN)
   - 증거: evidence/log_analysis_ok
   - 실패 → 경고 + 계속 진행

## 배포 시험 게이트 선언 프로젝트 (deploy_test_gate.json)

프로젝트 루트의 `.claude/deploy_test_gate.json` 이 있으면(작업 트리 또는 HEAD) 이 절이 적용된다. 없으면 이 절은 건너뛴다.

- 이번 사이클 변경이 설정의 `rules[].paths` 에 걸리면 TEST 단계 안에서 개발·QA 서버 배포와 접속 시험을 실제로 수행해 끝낸다. 설정의 `doc` 이 가리키는 프로젝트 문서의 배포 절차를 따른다.
- DONE·FINISH 전이 때 hook 이 설정에 적힌 probe 를 직접 실행해 재계산한다. probe 가 통과해야 전이된다. 에이전트가 쓴 증거 파일은 판정에 쓰이지 않는다.
- 따라서 probe 가 통과할 상태(배포한 바이너리와 실행 중 바이너리 일치, 이번 사이클의 기동·접속 로그)를 TEST 가 끝나기 전에 만들어 둔다. 배포를 마친 뒤 같은 전이를 다시 시도하면 된다.
- QA 시험은 에이전트 판단의 SKIPPED·NOT_RUN 으로 생략할 수 없다. 생략은 사용자가 직접 입력한 `/odtgwaiver <사유>` 뿐이다. 에이전트가 이 표식을 만들거나 대신 입력하지 않는다.
- 배포가 정말 불가하면 불가 사유를 team-lead 에 보고해 사용자가 면제 여부를 결정하게 한다. 임의로 증거를 꾸미거나 SKIPPED 로 처리하지 않는다.
- 운영 배포는 이 절의 대상이 아니다.

## 결과

- 전부 PASS → "otest_infra PASS" 반환
- FAIL → 실패 상세 + 역라우팅 권고 반환

## tier별 적용

```yaml
o2: obr(otest_build+otest_run 동시)으로 대체
o3+: 전체 실행
```
