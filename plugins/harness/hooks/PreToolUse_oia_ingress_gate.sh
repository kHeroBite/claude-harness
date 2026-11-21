#!/bin/bash
# 사용자 입력 단일 입구(oia) 게이트 G1 — 입구 축·최초 진입 스킬 정합 축·블록 선행 축을 판정하는 PreToolUse hook (B5a, settings 미등록)
#
# 사용: PreToolUse_oia_ingress_gate.sh [--mode=warn|block] [--prior-block=off|warn|block]  (stdin = PreToolUse hook JSON)
#   기본값 --mode=warn --prior-block=off(N01). 모르는 값·인자는 기본값으로 두고 로그 arg_error 에 남긴다(차단 쪽으로 넓히지 않음).
#   rc 0 = 통과(warn 모드의 would_block 포함) / rc 2 = 차단(block 강도만, stderr 에 사유). stdout 은 항상 비어 있다.
#   내부 오류·python 부재·시간 초과(5초)는 rc 0(fail-open).
# 계약 정본: 세션 work/odev-5c_b5_contract.md(v1.0), 계획서 conv_179443793643 §3-4·§3-8·§3-9·§3-11·§5-2, 추가01·02·03·07·08·10.
#
# 판정 순서(첫 실패 축이 결과를 정한다)
#   0) 면제: 팀원(PIPELINE_UUID·hook 입력 agent_id·부모 체인 --agent-id), session_id 불량, <SD>/state 없음.
#   1) Skill 결합 oia_bind_<tool_use_id> create-only 기록(Skill_gate 와 같은 내용 형식). 포인터 모드에서 내용이 다르면 bind 축 거절.
#   2) 복구 동작(entry Skill('oia')·별칭, oinit·oresume·ofinish, 조회 도구, shutdown·plan 승인 응답)은 항상 통과.
#   3) 동기 상태: 갱신 표식 oia_updating·포인터보다 새 미게시 .fail 이 있으면 거절(updating·unpub_fail 축).
#      block 모드만 같은 잠금(.oia_lock) 안에서 B3 정리 규칙으로 마무리(complete·discard·publish_fail)한 뒤 다시 판정한다.
#   4) 입구 축(entry): 현재 입력(포인터 세대)의 증표가 없으면 거절. 포인터 부재·요구 표식 세대 불일치면 구 mtime 판정(legacy).
#   5) 정합 축(consistency): 최초 진입 Skill 이 저장 후보(oia_proof_<id>.json)에 없으면 거절. 진입 뒤 Skill 은 체인으로 통과.
#      Agent 는 후보에 spawn: 이 있거나 진입 뒤일 때만. 후보 없음·route 실패는 정합만 fail-open(입구 축 유지, I6).
#   6) 블록 선행 축(prior, --prior-block≠off): 유효 블록 확인(oia_block_ok_<id>) 전에는 복구 동작 밖 모든 시도를 거절(추가03).
#   거절마다 oia_reject_<입력 키> 를 1 올린다. 2회 이상이어도 허용 집합은 넓히지 않는다(N10). 탈출은 Skill('oia')·/ox·새 입력.
# 입구·정합 축은 블록 텍스트를 보지 않는다(같은 메시지 RACE 무관). 증표·결합·포인터만 본다.
# 로그: <SD>/logs/oia_ingress_gate.jsonl(판정마다 1줄, pass 포함), 결합 충돌 logs/oia_bind.log, 정리 logs/oia_publish.log(by=G1).
# 지연(판 3): state 없음 조기 종료·조회 도구 bash 통과(같은 로그 필드)·chain_agent 는 조기 종료 뒤에만·skill_alias 지연 import. 판정 무변경.
# 지연(판 4): python 본문을 lib/oia_ingress_g1.py 로 분리(-I -S, 모듈 import 바이트코드 캐시)·fcntl/hashlib 지연 import·exec 열 통과 확정 경로 bash 판정(같은 로그 필드). 판정 무변경.
# 지연(판 5): exec 통과를 Bash 계열·file_write 까지 넓힘(원문 낱말 판별)·Skill 체인 bash 판정(OIA-G1-FAST5)·kv 읽기 fork 제거. 판정 무변경.
# 시험 환경변수: OIA_G1_PRIOR_RETRY_SLEEP(기본 0.3) · OIA_G1_UPDATING_STALE_S(기본 5) · OIA_G1_LOCK_WAIT(기본 0.5).

trap 'exit 0' ERR
# 팀에이전트 프로세스(PIPELINE_UUID 보유) — 메인 전용
[[ -n "${PIPELINE_UUID:-}" ]] && exit 0

_G1_MODE=warn
_G1_PRIOR=off
_G1_ARGERR=""
for _a in "$@"; do
  case "$_a" in
    --mode=warn|--mode=block) _G1_MODE="${_a#--mode=}" ;;
    --prior-block=off|--prior-block=warn|--prior-block=block) _G1_PRIOR="${_a#--prior-block=}" ;;
    *) _G1_ARGERR="${_G1_ARGERR:+${_G1_ARGERR},}${_a//[^A-Za-z0-9=_.-]/}" ;;
  esac
done

INPUT=$(timeout 5 cat 2>/dev/null) || exit 0
[[ -z "$INPUT" ]] && exit 0
command -v python3 >/dev/null 2>&1 || exit 0

# [OIA-G1-FAST] bash 단계 조기 판정(판정 무변경 — python 과 같은 결과·같은 로그 필드, 지연 단축용).
#   최상위 키 패턴이 정확히 1번씩일 때만 쓴다. 하나라도 모호하면(0·2회 이상, 큰 입력, agent_id 문자열 존재) python 경로로 넘긴다.
_g1_cnt() {  # $1=찾을 문자열 → INPUT 안 등장 횟수(_G1_N)
  local _r="${INPUT//"$1"/}"
  _G1_N=$(( (${#INPUT} - ${#_r}) / ${#1} ))
}
_G1_SID="" _G1_TOOL="" _G1_TUID="" _G1_FASTOK=0
if (( ${#INPUT} <= 65536 )); then
  _g1_cnt '"session_id"'; _n1=$_G1_N
  _g1_cnt '"tool_name"'; _n2=$_G1_N
  _g1_cnt '"tool_use_id"'; _n3=$_G1_N
  _g1_cnt '"agent_id"'; _n4=$_G1_N
  [[ "$INPUT" =~ \"session_id\"[[:space:]]*:[[:space:]]*\"([^\"]*)\" ]] && _G1_SID="${BASH_REMATCH[1]}"
  [[ "$INPUT" =~ \"tool_name\"[[:space:]]*:[[:space:]]*\"([A-Za-z0-9_]+)\" ]] && _G1_TOOL="${BASH_REMATCH[1]}"
  _tm=0
  [[ "$INPUT" =~ \"tool_use_id\"[[:space:]]*:[[:space:]]*\"([A-Za-z0-9_-]*)\" ]] && { _G1_TUID="${BASH_REMATCH[1]}"; _tm=1; }
  # tool_use_id 는 없거나(python 도 빈값) 안전 문자 문자열로 1번만 있어야 한다
  if (( _n1 == 1 && _n2 == 1 && _n4 == 0 )) && (( _n3 == 0 || (_n3 == 1 && _tm == 1) )) && [[ -n "$_G1_SID" && -n "$_G1_TOOL" ]]; then
    _G1_FASTOK=1
  fi
fi
_G1_SD=""
if (( _G1_FASTOK )); then
  # session_id 형식 불량·state 없음 → python 도 기록 없이 통과한다(같은 결과)
  [[ "$_G1_SID" =~ ^[0-9a-f-]{36}$ ]] || exit 0
  _G1_SD="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${_G1_SID}"
  [[ -f "${_G1_SD}/state" ]] || exit 0
fi

# tmux 팀원 프로세스(부모 체인 --agent-id) — 메인 아님(§3-11 보조 판별). 위 조기 종료를 지난 경우에만 확인한다.
_G1_CHAIN=0
if source "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/chain_agent.sh" 2>/dev/null && chain_agent_resolve 2>/dev/null; then
  _G1_CHAIN=1
fi

# 조회 도구(이름만으로 판정되는 것)는 python 없이 통과하고 python 과 같은 필드의 로그 1줄을 쓴다.
#   date 단독·agent_keep 기록·Skill·SendMessage 처럼 입력 내용을 봐야 하는 복구 동작은 python 경로 그대로다.
if (( _G1_FASTOK && ! _G1_CHAIN )); then
  case "$_G1_TOOL" in
    Read|Grep|Glob|LS|ToolSearch|ListAgents|AskUserQuestion|TodoWrite|TaskStop|TaskList|TaskGet|WebSearch|WebFetch|\
mcp__oio__file_read|mcp__oio__find|mcp__oio__list_dir|mcp__oio__get_cwd|mcp__oio__file_info|mcp__oio__lock_status|\
mcp__mysql__query|mcp__mysql__list_tables|mcp__mysql__get_schema|mcp__mysql__explain_query|mcp__context7__*)
      read -r _G1_U0 _ < /proc/uptime 2>/dev/null || _G1_U0=""
      _G1_PM="legacy" _G1_II="null" _G1_GN="null" _G1_PF="${_G1_SD}/oia_gen_ptr"
      if [[ -f "$_G1_PF" ]]; then
        _pi="" _pg="" _ci=0 _cg=0
        while IFS= read -r _l || [[ -n "$_l" ]]; do
          case "$_l" in
            input_id=*) _pi="${_l#input_id=}"; _ci=$((_ci + 1)) ;;
            gen=*) _pg="${_l#gen=}"; _cg=$((_cg + 1)) ;;
          esac
        done < "$_G1_PF" 2>/dev/null
        if (( _ci == 1 && _cg == 1 )) && [[ "$_pi" =~ ^[0-9]+-[0-9]+$ && "$_pg" =~ ^[0-9]+$ ]]; then
          _G1_PM="ptr" _G1_II="\"${_pi}\"" _G1_GN="$((10#$_pg))"
        fi
      fi
      _G1_AE="null"; [[ -n "$_G1_ARGERR" ]] && _G1_AE="\"${_G1_ARGERR}\""
      read -r _G1_U1 _ < /proc/uptime 2>/dev/null || _G1_U1=""
      _G1_EL="0.0"
      [[ "$_G1_U0" =~ ^[0-9]+\.[0-9]+$ && "$_G1_U1" =~ ^[0-9]+\.[0-9]+$ ]] && _G1_EL="$(( (${_G1_U1/./} - ${_G1_U0/./}) * 10 )).0"
      printf -v _G1_TS '%(%Y-%m-%dT%H:%M:%S%z)T' -1
      mkdir -p "${_G1_SD}/logs" 2>/dev/null
      printf '{"arg_error": %s, "axis": null, "cat": "query", "decision": "pass", "elapsed_ms": %s, "gate": "G1", "gen": %s, "input_id": %s, "mode": "%s", "prev_msg_id": null, "prior_mode": "%s", "ptr_mode": "%s", "reason": "recovery", "reject_n": 0, "skill": null, "tool": "%s", "tool_use_id": "%s", "ts": "%s"}\n' \
        "$_G1_AE" "$_G1_EL" "$_G1_GN" "$_G1_II" "$_G1_MODE" "$_G1_PRIOR" "$_G1_PM" "$_G1_TOOL" "$_G1_TUID" "$_G1_TS" \
        >> "${_G1_SD}/logs/oia_ingress_gate.jsonl" 2>/dev/null
      exit 0
      ;;
  esac
fi

# [OIA-G1-FAST4] exec 열 통과 확정 경로(판 4) — python 과 같은 판정·같은 로그 필드. 하나라도 모호하면 python 경로로 넘긴다.
#   조건: _G1_FASTOK·팀원 체인 아님·--prior-block=off. Skill·SendMessage·Agent·Task 는 python(Skill 체인은 아래 FAST5).
#     Bash 계열은 원문에 date·\u 가 없을 때만, file_write·session_state 는 원문에 agent_keep·\u 가 없을 때만 이 경로(판 5).
#   통과 확정: oia_updating 없음 + ingress/oia_env_*.fail 없음 + oia_gen_ptr 가 ptr 모드이고
#     (entry_required 없음 → no_requirement | entry_required 의 input_id·gen 이 포인터와 같고 oia_invoked 가 같은 input_id·gen·legacy=0 → proof_oia).
#   key=value 파일은 CR·BOM·VT·FF·FS·GS·RS·NEL·LS·PS 가 있으면 python(splitlines 의미 차이 회피), 중복 키(input_id·gen·legacy)도 python.
_g1_kvload() {  # $1=파일 → 0=파싱 성공(_K_ii _K_gn _K_lg _K_dup) / 1=없음 / 2=모호(python)
  _K_ii="" _K_gn="" _K_lg="" _K_dup=0
  [[ -f "$1" ]] || return 1
  local _c="" _l _k _ni=0 _ng=0 _nl=0 LC_ALL=C _bad=$'*[!\t\n -~]*'
  # read 내장으로 fork 없이 통째로 읽는다. rc 0 = NUL 에서 멈춤 → python. 못 읽으면 _c 가 비어 아래 비교에서 python 으로 간다.
  { IFS= read -r -d '' _c < "$1"; } 2>/dev/null && return 2
  [[ "$_c" == $_bad ]] && return 2   # 출력 가능 ASCII·TAB·LF 밖(CR·BOM·VT·FF·FS·GS·RS·NEL·LS·PS·비ASCII·비UTF-8) → python
  while IFS= read -r _l || [[ -n "$_l" ]]; do
    [[ "$_l" == *=* ]] || continue
    _k="${_l%%=*}"
    case "$_k" in
      input_id) _K_ii="${_l#*=}"; _ni=$((_ni + 1)) ;;
      gen) _K_gn="${_l#*=}"; _ng=$((_ng + 1)) ;;
      legacy) _K_lg="${_l#*=}"; _nl=$((_nl + 1)) ;;
    esac
  done <<< "$_c"
  (( _ni > 1 || _ng > 1 || _nl > 1 )) && _K_dup=1
  return 0
}
_g1_exec_log() {  # $1=ptr_mode $2=input_id JSON $3=gen JSON $4=reason [$5=cat(기본 exec) $6=skill JSON(기본 null)]
  local _u1 _el="0.0" _ae="null" _ts
  [[ -n "$_G1_ARGERR" ]] && _ae="\"${_G1_ARGERR}\""
  read -r _u1 _ < /proc/uptime 2>/dev/null || _u1=""
  [[ "$_G1_X0" =~ ^[0-9]+\.[0-9]+$ && "$_u1" =~ ^[0-9]+\.[0-9]+$ ]] && _el="$(( (${_u1/./} - ${_G1_X0/./}) * 10 )).0"
  printf -v _ts '%(%Y-%m-%dT%H:%M:%S%z)T' -1
  mkdir -p "${_G1_SD}/logs" 2>/dev/null
  printf '{"arg_error": %s, "axis": null, "cat": "%s", "decision": "pass", "elapsed_ms": %s, "gate": "G1", "gen": %s, "input_id": %s, "mode": "%s", "prev_msg_id": null, "prior_mode": "%s", "ptr_mode": "%s", "reason": "%s", "reject_n": 0, "skill": %s, "tool": "%s", "tool_use_id": "%s", "ts": "%s"}\n' \
    "$_ae" "${5:-exec}" "$_el" "$3" "$2" "$_G1_MODE" "$_G1_PRIOR" "$1" "$4" "${6:-null}" "$_G1_TOOL" "$_G1_TUID" "$_ts" \
    2>/dev/null >> "${_G1_SD}/logs/oia_ingress_gate.jsonl"
}
_g1_exec_fast() {  # 0=bash 로 통과 확정(로그까지 씀) / 1=python 경로
  [[ -n "${_G1_NOLOG:-}" ]] || { read -r _G1_X0 _ < /proc/uptime 2>/dev/null || _G1_X0=""; }
  local _sd="$_G1_SD" _ii _gn _f
  _G1_SII="" _G1_SGN=""
  [[ -e "${_sd}/oia_updating" ]] && return 1
  shopt -s nullglob
  _f=("${_sd}"/ingress/oia_env_*.fail)
  shopt -u nullglob
  (( ${#_f[@]} )) && return 1
  _g1_kvload "${_sd}/oia_gen_ptr" || return 1
  (( _K_dup )) && return 1
  _ii="$_K_ii" _gn="$_K_gn"
  [[ "$_ii" =~ ^[0-9]+-[0-9]+$ && "$_gn" =~ ^[0-9]{1,18}$ ]] || return 1
  if [[ ! -e "${_sd}/entry_required" ]]; then
    [[ -n "${_G1_NOLOG:-}" ]] && return 1
    _g1_exec_log none null null no_requirement
    return 0
  fi
  _g1_kvload "${_sd}/entry_required" || return 1
  (( _K_dup )) && return 1
  [[ "$_K_ii" == "$_ii" && "$_K_gn" == "$_gn" ]] || return 1
  _g1_kvload "${_sd}/oia_invoked" || return 1
  (( _K_dup )) && return 1
  [[ "$_K_ii" == "$_ii" && "$_K_gn" == "$_gn" && "$_K_lg" == "0" ]] || return 1
  _G1_SII="$_ii" _G1_SGN="$_gn"
  [[ -n "${_G1_NOLOG:-}" ]] && return 0
  _g1_exec_log ptr "\"${_ii}\"" "$((10#$_gn))" proof_oia
  return 0
}
if (( _G1_FASTOK && ! _G1_CHAIN )) && [[ "$_G1_PRIOR" == off ]]; then
  case "$_G1_TOOL" in
    Skill|SendMessage|Agent|Task) ;;
    # (판5) date 단독·agent_keep 판정은 입력 문자열을 본다. 원문 JSON 에 그 낱말도 \u 이스케이프도 없으면 python 도 exec 로 분류한다.
    Bash|mcp__oio__bash_exec) [[ "$INPUT" == *date* || "$INPUT" == *'\u'* ]] || { _g1_exec_fast && exit 0; } ;;
    mcp__oio__file_write|mcp__oio__session_state) [[ "$INPUT" == *agent_keep* || "$INPUT" == *'\u'* ]] || { _g1_exec_fast && exit 0; } ;;
    *) _g1_exec_fast && exit 0 ;;
  esac
fi

# lib 탐색 순서: hook 옆 lib → CLAUDE_CONFIG_DIR/hooks/lib → HOME/.claude/hooks/lib
_G1_LIBS=""
for _d in "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/lib" "${CLAUDE_CONFIG_DIR:+${CLAUDE_CONFIG_DIR}/hooks/lib}" "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib"; do
  [[ -n "$_d" && -d "$_d" ]] && _G1_LIBS="${_G1_LIBS}${_d}"$'\n'
done

# [OIA-G1-FAST5] Skill 체인 통과 확정 경로(판 5) — 진입 스킬 뒤(oia_entry_used_<id> 있음) 하위 Skill 만. python 과 같은 판정·결합 파일·로그 필드.
#   조건: exec 통과 확정 상태(proof_oia) + tool_input 첫 키 skill 이 ^[a-z0-9_-]+$ 이고 entry·복구 집합 밖 + tool_use_id 안전 문자 1~128 +
#     proof json 이 출력 가능 ASCII 한 줄·중첩 없는 객체이고 bash 정규식으로 input_id·gen(JSON 정수, 15자리 이하)·route_ok=true·entry_candidates 배열·
#     routes_sha(안전 문자 문자열|null|없음)를 확인. 중복 키·그 밖 꼴은 python. routes sha 표류는 sha256sum 으로 대조.
#   결합 oia_bind_<tool_use_id> 는 임시 파일 + ln(create-only). 이미 있으면 python(충돌 판정은 python 만). 1/32 옛 결합 정리는 python 경로만 한다.
_g1_skill_fast() {
  local _sd="$_G1_SD" _nm _ps _c _cur="" _rf="" _d _bf _tmp _r _rsn="" LC_ALL=C _bad=$'*[!\ -~]*'
  _g1_cnt '"skill"'; (( _G1_N == 1 )) || return 1
  _g1_cnt '"tool_input"'; (( _G1_N == 1 )) || return 1
  [[ "$INPUT" =~ \"tool_input\"[[:space:]]*:[[:space:]]*\{[[:space:]]*\"skill\"[[:space:]]*:[[:space:]]*\"([a-z0-9_-]+)\"[[:space:]]*[,}] ]] || return 1
  _nm="${BASH_REMATCH[1]}"
  case "$_nm" in oia|ointaug|oqa|oinit|oresume|ofinish) return 1 ;; esac
  [[ "$_G1_TUID" =~ ^[A-Za-z0-9_-]{1,128}$ ]] || return 1
  _G1_NOLOG=1 _g1_exec_fast || return 1
  [[ "$_G1_SGN" =~ ^[0-9]{1,15}$ ]] || return 1
  [[ -f "${_sd}/oia_entry_used_${_G1_SII}" ]] || return 1
  _ps="${_sd}/oia_proof_${_G1_SII}.json"
  [[ -f "$_ps" ]] || return 1
  _c=""
  { IFS= read -r -d '' _c < "$_ps"; } 2>/dev/null && return 1
  while [[ "$_c" == *$'\n' ]]; do _c="${_c%$'\n'}"; done
  [[ -n "$_c" && "$_c" != $_bad ]] || return 1
  # 한 줄·중첩 없는 객체만 bash 로 읽는다(구분자 앞뒤 공백 허용). 값은 안전 문자 문자열·JSON 정수·true·false·null·안전 문자 문자열 배열. 그 밖·중복 키는 python.
  [[ "$_c" =~ ^\ *\{(.*)\}\ *$ ]] || return 1
  local _b="${BASH_REMATCH[1]}" _seen=" " _k _v _gi=0 _gg=0 _gr=0 _ge=0 _rs="" _sv='"[A-Za-z0-9_:.+/=-]*"'
  local _rx="^ *\"([A-Za-z0-9_]+)\" *: *(${_sv}|-?(0|[1-9][0-9]*)|true|false|null|\[ *(${_sv}( *, *${_sv})*)? *\]) *(, *(.*))?$"
  while [[ -n "$_b" ]]; do
    [[ "$_b" =~ $_rx ]] || return 1
    _k="${BASH_REMATCH[1]}" _v="${BASH_REMATCH[2]}" _b="${BASH_REMATCH[7]}"
    [[ -z "${BASH_REMATCH[6]}" || -n "$_b" ]] || return 1
    [[ "$_seen" == *" $_k "* ]] && return 1
    _seen+="$_k "
    case "$_k" in
      input_id) [[ "$_v" == "\"${_G1_SII}\"" ]] || return 1; _gi=1 ;;
      gen) [[ "$_v" == "$((10#$_G1_SGN))" ]] || return 1; _gg=1 ;;
      route_ok) [[ "$_v" == true ]] || return 1; _gr=1 ;;
      entry_candidates) [[ "$_v" == '['* ]] || return 1; _ge=1 ;;
      routes_sha) if [[ "$_v" == '"'* ]]; then _rs="${_v:1:${#_v}-2}"; elif [[ "$_v" != null ]]; then return 1; fi ;;
    esac
  done
  (( _gi && _gg && _gr && _ge )) || return 1
  while IFS= read -r _d; do
    [[ -n "$_d" && -f "$_d/oia_routes.json" ]] && { _rsn="$_d/oia_routes.json"; break; }
  done <<< "$_G1_LIBS"
  if [[ -n "$_rsn" ]]; then
    _cur=$(sha256sum < "$_rsn" 2>/dev/null) || return 1
    _cur="${_cur%% *}"
  fi
  [[ -n "$_cur" && -n "$_rs" && "$_cur" != "$_rs" ]] && _rf=";routes_sha_drift=1"
  _bf="${_sd}/oia_bind_${_G1_TUID}"
  [[ -e "$_bf" || -L "$_bf" ]] && return 1
  _tmp="${_sd}/.oia_bind_${_G1_TUID}.tmp.$$"
  printf 'input_id=%s\ngen=%s\nlegacy=0\ntool_use_id=%s\n' "$_G1_SII" "$_G1_SGN" "$_G1_TUID" 2>/dev/null > "$_tmp" || { rm -f "$_tmp"; return 1; }
  ln -T "$_tmp" "$_bf" 2>/dev/null; _r=$?
  rm -f "$_tmp"
  (( _r == 0 )) || return 1
  _g1_exec_log ptr "\"${_G1_SII}\"" "$((10#$_G1_SGN))" "proof_oia${_rf};chain" skill "\"${_nm}\""
  return 0
}
if (( _G1_FASTOK && ! _G1_CHAIN )) && [[ "$_G1_PRIOR" == off && "$_G1_TOOL" == Skill ]]; then
  read -r _G1_X0 _ < /proc/uptime 2>/dev/null || _G1_X0=""
  _g1_skill_fast && exit 0
fi


# python 본문은 lib/oia_ingress_g1.py(판정 무변경, 판 3 본문 그대로). 모듈로 import 해 lib/__pycache__ 바이트코드를 쓴다.
# lib 가 없으면 fail-open(rc 0, python 부재와 같은 등급). -S: site 미로딩(본문·지연 lib 는 stdlib 만 쓴다).
_G1_PYD=""
while IFS= read -r _d; do
  [[ -n "$_d" && -f "$_d/oia_ingress_g1.py" ]] && { _G1_PYD="$_d"; break; }
done <<< "$_G1_LIBS"
[[ -n "$_G1_PYD" ]] || exit 0
_G1_RC=0
printf '%s' "$INPUT" | G1_MODE="$_G1_MODE" G1_PRIOR="$_G1_PRIOR" G1_ARGERR="$_G1_ARGERR" G1_CHAIN="$_G1_CHAIN" G1_LIBS="$_G1_LIBS" \
  timeout 5 python3 -I -S -c 'import sys; sys.path.append(sys.argv[1]); import oia_ingress_g1' "$_G1_PYD" || _G1_RC=$?
[[ "$_G1_RC" == 2 ]] && exit 2
exit 0
