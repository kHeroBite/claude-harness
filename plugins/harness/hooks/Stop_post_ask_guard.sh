#!/bin/bash
# 사이클 종료 뒤 사후 질문 큐에 물을 항목이 남은 채 메인이 턴을 끝내면 차단하는 Stop hook
#
# 배경: ofinish Step 8.5 는 사이클 종료 뒤 사용자 질문·사용자 조치를 큐(post_questions.json)에 모아
#   1건씩 묻는다. hook 은 질문을 띄울 수 없으므로(판정·차단만 가능), 무장(post_ask_armed)된 사이클에서
#   물을 항목·보강 필요·마무리 확인 미실행이 남은 채 턴을 끝내려 하면 턴 종료를 막아 묻게 한다.
# 차단 출력: stdout {"decision":"block","reason":"…"} 1줄 + exit 2 (Stop_oto_residual_guard.sh 와 같은 규격).
# fail-open: 기본은 exit 0. set -e 는 쓰지 않는다.
#
# 입구(위에서부터, 하나라도 해당하면 exit 0 무출력. 세션 디렉터리를 찾은 뒤에는 판정 로그 1줄을 남긴다)
#   E0 DISABLE_POST_ASK_GUARD 존재 / E1 jq·python3 부재 / E2 빈 stdin
#   E3 stop_hook_active=true / E4 agent_id 존재 또는 PIPELINE_UUID 가 session_id 와 다름(팀원)
#   E5 세션 디렉터리 없음(CLAUDE_CONFIG_DIR·$HOME/.claude 두 base)
#   E6 무장 표식 post_ask_armed 없음(사이클 밖 IDLE 일반 턴은 판정하지 않는다)
#   E7 state 첫 토큰이 IDLE 아님 / E8 status 에 ABORT·PAUSE·ROOF
#   E9 주간 한도 게이트 '중단' 유지(Stop_oto_residual_guard 의 E8 과 같은 판정)
#   E10 큐 파일 없음 / E11 carryover next_action 또는 잔여 phase batch(잔업 가드에 양보)
#   E12 질문 대기 중 — 마지막 assistant 항목이 header 사후질문 AskUserQuestion tool_use 이고
#       같은 id 의 tool_result 가 아직 없음(Stop 이 응답 대기 중 발화해도 방금 띄운 질문을 막지 않는다)
# 판정: post_ask.py --session <SD> status → rc=10 이면 차단, rc 0 은 통과, 그 밖(깨진 큐 rc=3·CLI 부재)은 fail-open 통과.
# 교착 방지: 같은 서명(ASKABLE·IMPORT_NEEDS·FINALIZE_PENDING 출력)으로 POST_ASK_ESCAPE_MAX(기본 3)회 차단한 뒤
#   다음 호출은 통과하고 evidence/post_ask_escape.log 기록 + 카운터 초기화 + 무장 해제(자기 세션).
# 판정 로그: evidence/post_ask_guard.log 에 'ISO<TAB>결정<TAB>입구 또는 서명' 1줄(Stop 발화 시점 실측용).
# 한계: 메인이 실제로 질문하는지는 판정하지 못한다. 탈출구가 있어 완전 강제는 아니다.

set -u

HOOKS_DIR="${HARNESS_HOME:-$HOME/.harness}/current/hooks"
SELF_DIR="$(dirname "$(readlink -f "$0" 2>/dev/null || printf '%s' "$0")")"
CLI="${SELF_DIR}/../scripts/post_ask.py"

# E0 — 비상 스위치(파일은 사용자만 만든다)
[ -f "${BASH_SOURCE[0]%/*}/lib/harness_paths.sh" ] && . "${BASH_SOURCE[0]%/*}/lib/harness_paths.sh" 2>/dev/null || :
_HP_SW1=; hp_switch_file -v _HP_SW1 DISABLE_POST_ASK_GUARD home 2>/dev/null && [ -n "$_HP_SW1" ] || _HP_SW1="${HOOKS_DIR}/DISABLE_POST_ASK_GUARD"
[[ -f "$_HP_SW1" ]] && exit 0

# E1 — 의존 도구 부재 시 통과
command -v jq >/dev/null 2>&1 || exit 0
command -v python3 >/dev/null 2>&1 || exit 0

# E2 — 빈 입력 통과
INPUT="$(cat 2>/dev/null)" || exit 0
[[ -z "$INPUT" ]] && exit 0

UUID="$(printf '%s' "$INPUT" | jq -r '.session_id // empty' 2>/dev/null)" || exit 0
[[ -z "$UUID" ]] && exit 0

# 세션 디렉터리 후보(두 base) — 존재하는 것만
DIRS=()
if [[ -n "${CLAUDE_CONFIG_DIR:-}" && -d "${CLAUDE_CONFIG_DIR}/session-env/${UUID}" ]]; then
    DIRS+=("${CLAUDE_CONFIG_DIR}/session-env/${UUID}")
fi
if [[ -d "${HOME}/.claude/session-env/${UUID}" ]]; then
    _h="$(readlink -f "${HOME}/.claude/session-env/${UUID}" 2>/dev/null)"
    _dup=0
    for _d in "${DIRS[@]}"; do
        [[ "$(readlink -f "$_d" 2>/dev/null)" == "$_h" ]] && _dup=1
    done
    [[ "$_dup" -eq 0 ]] && DIRS+=("${HOME}/.claude/session-env/${UUID}")
fi

# 판독 대상 SD — 무장 표식이 있는 첫 디렉터리, 없으면 첫 디렉터리(로그용)
SD=""
for _d in "${DIRS[@]}"; do
    if [[ -f "${_d}/post_ask_armed" ]]; then SD="$_d"; break; fi
done
ARMED=1
if [[ -z "$SD" ]]; then
    ARMED=0
    [[ ${#DIRS[@]} -gt 0 ]] && SD="${DIRS[0]}"
fi

# 판정 로그 1줄(세션 디렉터리를 알 때만)
_log() {
    [[ -n "$SD" ]] || return 0
    mkdir -p "${SD}/evidence" 2>/dev/null
    printf '%s\t%s\t%s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$1" "$2" >> "${SD}/evidence/post_ask_guard.log" 2>/dev/null
    return 0
}
_pass() { _log PASS "$1"; exit 0; }

# E3 — stop_hook_active 이면 통과
SHA="$(printf '%s' "$INPUT" | jq -r '.stop_hook_active // false' 2>/dev/null)" || exit 0
[[ "$SHA" == "true" ]] && _pass "E3 stop_hook_active"

# E4 — 팀원 통과
AID="$(printf '%s' "$INPUT" | jq -r '.agent_id // empty' 2>/dev/null)" || exit 0
[[ -n "$AID" ]] && _pass "E4 agent_id"
if [[ -n "${PIPELINE_UUID:-}" && "${PIPELINE_UUID}" != "$UUID" ]]; then
    _pass "E4 PIPELINE_UUID 불일치"
fi

# E5 — 세션 디렉터리 없음
[[ -z "$SD" ]] && exit 0

# E6 — 무장 표식 없음
[[ "$ARMED" -eq 1 ]] || _pass "E6 무장 없음"

# E7 — IDLE 일 때만 판정(SD 에 state 가 없으면 다른 후보에서 읽는다)
STATE_TOK=""
_sf="${SD}/state"
if [[ ! -f "$_sf" ]]; then
    for _d in "${DIRS[@]}"; do
        if [[ -f "${_d}/state" ]]; then _sf="${_d}/state"; break; fi
    done
fi
if [[ -f "$_sf" ]]; then
    read -r STATE_TOK _ < "$_sf" 2>/dev/null
fi
[[ "$STATE_TOK" == "IDLE" ]] || _pass "E7 state=${STATE_TOK:-없음}"

# E8 — ABORT·PAUSE·ROOF 통과
if [[ -f "${SD}/status" ]]; then
    _st="$(tr -d '[:space:]' < "${SD}/status" 2>/dev/null)"
    case "$_st" in
        *ABORT*|*PAUSE*|*ROOF*) _pass "E8 status=${_st}" ;;
    esac
fi

# E9 — 주간 한도 게이트 '중단' 유지 중(이번 주 stop 기록이 마지막 사용자 입력 이후)
_LP="${SD}/last_prompt_epoch"
_CL="${SD}/logs/askq_approval_consumed.log"
if [[ -f "$_LP" && -f "$_CL" ]]; then
    _lpm="$(stat -c %Y "$_LP" 2>/dev/null)"
    if [[ "$_lpm" =~ ^[0-9]+$ ]]; then
        while IFS=$'\t' read -r _id _tg _ts; do
            case "$_tg" in
                WEEKLY_*_stop@*@*)
                    _ep="${_tg##*@}"
                    if [[ "$_ep" =~ ^[0-9]+$ && "$_ep" -ge "$_lpm" ]]; then
                        _pass "E9 주간 한도 중단"
                    fi
                    ;;
            esac
        done < "$_CL"
    fi
fi

# E10 — 큐 파일 없음
[[ -f "${SD}/post_questions.json" ]] || _pass "E10 큐 없음"

# E11 — 잔업(carryover·잔여 phase batch)은 Stop_oto_residual_guard 에 양보
NA="${SD}/next_action.json"
if [[ -f "$NA" ]]; then
    _kind="$(jq -r '.handoff_kind // empty' "$NA" 2>/dev/null)"
    [[ "$_kind" == "carryover" ]] && _pass "E11 carryover"
fi
if [[ -f "${SD}/plans/phase_batches.json" ]]; then
    _cur=""
    if [[ -f "${SD}/current_phase_batch" ]]; then
        _cur="$(tr -d '[:space:]' < "${SD}/current_phase_batch" 2>/dev/null)"
    fi
    if ! [[ "$_cur" =~ ^[0-9]+$ ]]; then
        _cur="$(jq -r '.current_phase_batch // empty' "${SD}/plans/phase_batches.json" 2>/dev/null)"
    fi
    _tot="$(jq -r '.total_batches // empty' "${SD}/plans/phase_batches.json" 2>/dev/null)"
    if [[ "$_cur" =~ ^[0-9]+$ && "$_tot" =~ ^[0-9]+$ && "$_cur" -lt "$_tot" ]]; then
        _pass "E11 phase batch ${_cur}/${_tot}"
    fi
fi

# E12 — 사후질문 AskUserQuestion 응답 대기 중
TP="$(printf '%s' "$INPUT" | jq -r '.transcript_path // empty' 2>/dev/null)"
if [[ -n "$TP" && -f "$TP" ]]; then
    _wait="$(tail -n 200 "$TP" 2>/dev/null | python3 -B -c '
import json, sys
rows = []
for ln in sys.stdin:
    ln = ln.strip()
    if not ln:
        continue
    try:
        rows.append(json.loads(ln))
    except ValueError:
        continue
def content(r):
    m = r.get("message") if isinstance(r, dict) else None
    c = m.get("content") if isinstance(m, dict) else None
    return c if isinstance(c, list) else []
last = None
for i, r in enumerate(rows):
    if isinstance(r, dict) and r.get("type") == "assistant":
        last = i
if last is None:
    sys.exit(0)
ids = []
for b in content(rows[last]):
    if not isinstance(b, dict) or b.get("type") != "tool_use" or b.get("name") != "AskUserQuestion":
        continue
    qs = (b.get("input") or {}).get("questions") or []
    if any(isinstance(q, dict) and q.get("header") == "사후질문" for q in qs):
        ids.append(b.get("id"))
if not ids:
    sys.exit(0)
for r in rows[last + 1:]:
    for b in content(r):
        if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in ids:
            sys.exit(0)
print("WAIT")
' 2>/dev/null)"
    [[ "$_wait" == "WAIT" ]] && _pass "E12 질문 대기 중"
fi

# 판정 — CLI 부재·오류는 fail-open
[[ -f "$CLI" ]] || _pass "판정불가 CLI 없음"
ST_OUT="$(python3 -B "$CLI" --session "$SD" status 2>/dev/null)"
ST_RC=$?
COUNT_FILE="${SD}/post_ask_block_count"
if [[ "$ST_RC" -eq 0 ]]; then
    rm -f "$COUNT_FILE" 2>/dev/null
    _pass "status rc=0"
fi
[[ "$ST_RC" -eq 10 ]] || _pass "판정불가 status rc=${ST_RC}"

SIG="$(printf '%s\n' "$ST_OUT" | grep -E '^(ASKABLE|IMPORT_NEEDS|FINALIZE_PENDING)' | sort | tr '\n' ';')"
[[ -n "$SIG" ]] || SIG="rc10"

# 같은 서명 연속 차단 횟수 — POST_ASK_ESCAPE_MAX(기본 3)회 차단 후 다음 호출 통과
_ESC_MAX="${POST_ASK_ESCAPE_MAX:-3}"
[[ "$_ESC_MAX" =~ ^[1-9][0-9]*$ ]] || _ESC_MAX=3
PRIOR=0
if [[ -f "$COUNT_FILE" ]]; then
    IFS=$'\t' read -r _csig _cn < "$COUNT_FILE" 2>/dev/null
    if [[ "${_csig:-}" == "$SIG" && "${_cn:-}" =~ ^[0-9]+$ ]]; then
        PRIOR="$_cn"
    fi
fi

if [[ "$PRIOR" -ge "$_ESC_MAX" ]]; then
    mkdir -p "${SD}/evidence" 2>/dev/null
    printf '%s\tESCAPE\tsig=%s\t연속 %s회 차단 후 통과·무장 해제\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$SIG" "$_ESC_MAX" >> "${SD}/evidence/post_ask_escape.log" 2>/dev/null
    rm -f "$COUNT_FILE" 2>/dev/null
    python3 -B "$CLI" --session "$SD" disarm --reason "Stop 가드 같은 서명 ${_ESC_MAX}회 차단 뒤 탈출" >/dev/null 2>&1
    rm -f "${SD}/post_ask_armed" 2>/dev/null
    _pass "ESCAPE ${SIG}"
fi

printf '%s\t%s\n' "$SIG" "$((PRIOR + 1))" > "$COUNT_FILE" 2>/dev/null
_items="$(printf '%s\n' "$ST_OUT" | grep -E '^(ASKABLE|IMPORT_NEEDS|FINALIZE_PENDING)' | tr '\n' ' ' | sed 's/ *$//')"
REASON="⛔ [사후질문 큐] 사이클 종료 뒤 사용자에게 물을 항목(${_items})이 남은 채 턴을 끝내려 합니다. python3 -B ${CLI} --session ${SD} next 로 1건을 받아 배경·경과·관련 파일을 대화 텍스트로 먼저 출력하고, AskUserQuestion(header 사후질문, 질문 1건)으로 묻고, record --id Qn --answer <고른 라벨> 로 기록한 뒤 다음 건으로 넘어가세요. IMPORT_NEEDS(보강 필요)는 add --source oto_blocked --source-ref <id> 로 채우세요. FINALIZE_PENDING 이면 finalize 로 마무리 확인을 만들어 물으세요. (같은 상태로 ${_ESC_MAX}회 차단되면 다음 종료는 통과하고 무장이 해제됩니다. 현재 $((PRIOR + 1))회)"
_log BLOCK "$SIG"
jq -cn --arg r "$REASON" '{decision:"block",reason:$r}'
exit 2
