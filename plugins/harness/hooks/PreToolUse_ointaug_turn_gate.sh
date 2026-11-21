#!/bin/bash
# 사용자 입력 이후 Skill('oia') 실제 호출 전에는 메인의 실행 도구를 막고, 호출 증표 위조를 막는 PreToolUse 가드
#
# 등록: PreToolUse matcher "*" (timeout 10). 메인 세션 전용. 팀에이전트·서브에이전트·타 세션은 즉시 exit 0.
#
# 배경 (2026-10-10 사이클174, 세션 eec8b498 실측):
#   11:20~11:50 사용자 입력 13건 중 (당시 이름) ointaug 스킬 실호출은 4건뿐이었다. 나머지는 메인이
#   mcp__oio__session_state(key="ointaug_done") 로 마커만 직접 쓰고 진행했다. 파이프라인 활성(DEV) 중
#   입력 9건 중 (당시) oi 스킬 실호출은 4건, 나머지는 SendMessage/Agent 로 바로 위임했다.
#   어떤 hook 도 막지 못한 이유는 두 가지다.
#     (1) 기존 게이트(F-INTAUG-1, oi_route_guard)는 ★Skill 도구 호출 때만★ 발동한다.
#         SendMessage·Agent·bash_exec 만 쓰면 아무 게이트도 지나지 않는다.
#     (2) 게이트가 보는 마커(ointaug_done·oi_routed)는 ★메인이 직접 쓰는 파일★ 이었다(스킬 문서 절차).
#         "마커가 있다" 는 "Skill 을 호출했다" 의 증거가 아니었다(L-467 자기신고 판정축과 동형).
#
# 설계:
#   - 요구 표식: UserPromptSubmit.sh 가 ★실제 사용자 입력★ 일 때만 ointaug_required(항상)·oi_required(파이프라인 활성 시)
#     를 touch 한다. 팀원 메시지(<teammate-message>)·시스템 알림(<task-notification>)·/ox 는 요구하지 않는다.
#   - 호출 증표: PostToolUse_Skill_ointaug_format.sh 가 Skill('oia') 실행 직후 ointaug_invoked·oia_invoked 와 (파이프라인 활성 시) oi_invoked 를 쓴다.
#     2026-11-13 구 이름 조기 제거로 구 이름 ointaug 스킬·oqa 라우터 별칭·레거시 oi 는 증표를 쓰지 않는다. 표식 파일명은 그대로다.
#     hook 프로세스가 쓰므로 메인 도구 호출 경로 밖이다.
#   - 판정: 증표 mtime(나노초) >= 요구 표식 mtime 이면 이번 입력에 대해 호출이 끝난 것이다.
#   - 위조 차단: 메인이 증표·요구 표식·oi_routed 를 쓰기/삭제하려 하면 항상 차단한다.
#
# 미충족 중에도 허용: 조회 계열, ToolSearch, ListAgents, AskUserQuestion, TodoWrite, TaskStop, date 단독,
#   Skill(oia) (oi 대기 중에는 Skill 전체 — 스킬 경로는 oi_route_guard 가 따로 판정), shutdown 프로토콜 SendMessage,
#   agent_keep 기록(teammate idle guard 요구 조치).
#
# 비상 해제 스위치 없음(2026-10-11 제거 — 사람만 만들 수 있어 자율 진행을 막았다).
#   게이트는 조회 계열과 Skill(oia) 를 항상 허용하므로 정상 탈출 경로가 늘 있다.

trap 'exit 0' ERR
# 팀에이전트 프로세스(PIPELINE_UUID 보유) — 메인 전용
[[ -n "${PIPELINE_UUID:-}" ]] && exit 0

INPUT=$(timeout 5 cat 2>/dev/null) || exit 0
[[ -z "$INPUT" ]] && exit 0

# in-process 서브에이전트는 hook 입력에 agent_id 가 실린다 — 메인 아님
_AID=$(printf '%s' "$INPUT" | jq -r '.agent_id // empty' 2>/dev/null)
[[ -n "$_AID" ]] && exit 0
# tmux 팀원 프로세스(부모 체인 --agent-id) — 메인 아님
if source "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/chain_agent.sh" 2>/dev/null && chain_agent_resolve 2>/dev/null; then
  exit 0
fi

SID=$(printf '%s' "$INPUT" | jq -r '.session_id // empty' 2>/dev/null | tr -d '[:space:]')
[[ "$SID" =~ ^[0-9a-f-]{36}$ ]] || exit 0
SESSION_DIR="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/${SID}"

TOOL=$(printf '%s' "$INPUT" | jq -r '.tool_name // empty' 2>/dev/null)
[[ -z "$TOOL" ]] && exit 0
TI=$(printf '%s' "$INPUT" | jq -c '.tool_input // {}' 2>/dev/null)

# [OIA-DUAL B2-T5] 구 게이트 차단 로그 — 판정 무변경. 자기 세션 logs/old_gate_block.log 에 1줄(세션 디렉터리가 있을 때만).
#   필드: 시각 gate kind tool tool_use_id input_id(entry_required) skill. B5 비교 도구의 입력이다.
_OG_KIND="forge"
_og_log() {  # $1=gate $2=kind
  [[ -d "$SESSION_DIR" ]] || return 0
  local _tu="" _ii="" _sk=""
  _tu=$(printf '%s' "$INPUT" | jq -r '.tool_use_id // empty' 2>/dev/null) || _tu=""
  if [[ -r "${SESSION_DIR}/entry_required" ]]; then
    _ii=$(sed -n 's/^input_id=//p' "${SESSION_DIR}/entry_required" 2>/dev/null | head -n1) || _ii=""
  fi
  if [[ "$TOOL" == "Skill" ]]; then
    _sk=$(printf '%s' "$INPUT" | jq -r '(.tool_input.skill // .tool_input.skill_name // empty)' 2>/dev/null) || _sk=""
  fi
  mkdir -p "${SESSION_DIR}/logs" 2>/dev/null || return 0
  printf '%s gate=%s kind=%s tool=%s tool_use_id=%s input_id=%s skill=%s\n' "$(date -Iseconds 2>/dev/null)" "$1" "$2" \
    "${TOOL:--}" "${_tu:--}" "${_ii:--}" "${_sk:--}" >> "${SESSION_DIR}/logs/old_gate_block.log" 2>/dev/null || true
  return 0
}
_block() {
  case "$1" in
    *"[F-OTEAM]"*) _og_log F-OTEAM oteam ;;
    *) _og_log F-INTAUG-3 "$_OG_KIND" ;;
  esac
  printf '%s\n' "$1" >&2
  exit 2
}

# [OIA-DUAL] oia 이름 판정 — lib/skill_alias.py(이름 정규화 정본) 경유. rc 0=oia 계열 1=아님 2=거부(foo:oia 등).
#   lib·python 실패(rc>2) 시 현행 case 문 폴백(oia·harness:oia 만 참). 호출자는 이름이 oia 일 때만 부른다.
_oia_name_ok() {
  local _r=1 _l="" _d
  for _d in "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/lib" "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib"; do
    if [[ -f "$_d/skill_alias.py" ]]; then _l="$_d/skill_alias.py"; break; fi
  done
  if [[ -n "$_l" ]] && command -v python3 >/dev/null 2>&1; then
    python3 -I -B "$_l" is_oia "$1" >/dev/null 2>&1 && _r=0 || _r=$?
    if (( _r <= 2 )); then return "$_r"; fi
  fi
  case "$1" in oia|harness:oia) return 0 ;; esac
  return 1
}

# ─── 1. 위조 차단 (요구 충족 여부와 무관하게 항상) ───
FORGE_RX='ointaug_invoked|oi_invoked|ointaug_required|oi_required|ointaug_exempt|ointaug_midturn|ointaug_grace_used|turn_tool_at|turn_stop_at|oi_routed|oteam_required|oteam_spawned|oteam_stop_count|ointaug_output_ok|ointaug_output_first_count|ointaug_output_first_escaped|ointaug_output_escaped|ointaug_output_block_count|ointaug_block_seen'
# [OIA-DUAL §3-10] oia 계열 신 토큰. 위 FORGE_RX 는 글자 그대로 둔다(토큰 삭제 0).
#   신 토큰은 앞이 시작·/·공백·따옴표·=·: 일 때만 일치시킨다. 그래서 저장소 파일명
#   (test_oia_bind_race.sh·oia_route.py·oia_routes.json·docs/manuals/oia-*.md)을 쓰는 정상 작업은 걸리지 않는다.
FORGE_RX_NEW='(^|[/[:space:]"'"'"'=:])(oia_invoked|oia_required|oia_exempt|oia_env_|oia_proof_|oia_route_|entry_required|oia_bind_|oia_reject_|oia_consumed_|oia_entry_used_|oia_gen_ptr|oia_updating|oia_duty_|oia_block_ok_|oia_full_loaded|oia_lite_invoked|oia_ctx_reset)'
# 세션 ingress 디렉터리 자체와 그 안의 파일(경로 문자열 판정)
FORGE_DIR_RX='session-env/[^/[:space:]"'"'"']+/ingress(/|$|[[:space:]"'"'"'])'
# 세션 디렉터리 자체(부모 디렉터리) 이동·삭제·이름 변경 — dir_delete·dir_move·dir_rename 경로 필드에만 적용
FORGE_SDIR_RX='session-env/[0-9A-Fa-f-]{36}/?$'
case "$TOOL" in
  mcp__oio__file_write|mcp__oio__file_edit|mcp__oio__file_copy|mcp__oio__file_move|mcp__oio__file_rename|mcp__oio__file_symlink|mcp__oio__file_delete|mcp__oio__session_state|mcp__oio__dir_delete|mcp__oio__dir_move|mcp__oio__dir_rename|Write|Edit|MultiEdit|NotebookEdit)
    # 쓰기 대상 경로 필드의 basename 이 증표, 표식일 때만 차단한다 (내용 문자열에 이름이 들어 있다는 이유로는 막지 않는다)
    _TGT=$(printf '%s' "$TI" | jq -r '[.path?, .file_path?, .notebook_path?, .destination?, .dest?, .source?, .target?, .new_path?, .old_path?, .new_name?, .key?] | map(select(type=="string") | split("/") | last) | .[]' 2>/dev/null)
    # [OIA-DUAL] 전체 경로(ingress·세션 디렉터리 판정용). basename 판정(_TGT)은 위 그대로다.
    _TGP=$(printf '%s' "$TI" | jq -r '[.path?, .file_path?, .notebook_path?, .destination?, .dest?, .source?, .target?, .new_path?, .old_path?] | map(select(type=="string")) | .[]' 2>/dev/null) || _TGP=""
    if printf '%s' "$_TGT" | grep -qE "$FORGE_RX" || printf '%s' "$_TGT" | grep -qE "$FORGE_RX_NEW" \
       || printf '%s' "$_TGP" | grep -qE "$FORGE_DIR_RX" \
       || { [[ "$TOOL" =~ ^mcp__oio__dir_(delete|move|rename)$ ]] && printf '%s' "$_TGP" | grep -qE "$FORGE_SDIR_RX"; }; then
      _block "⛔ [F-INTAUG-3] Skill 호출 증표/요구 표식 직접 조작 차단 — ${TOOL}
ointaug_invoked·oia_invoked·oi_invoked 는 Skill('oia') 실행 직후 hook 이 직접 쓴다. ointaug_required·oi_required 는
UserPromptSubmit 이 쓴다. oi_routed 는 더 이상 판정에 쓰지 않는다. 메인이 이 파일을 쓰거나 지우면 '호출했다'를 위조하는 것이다.
조치: Skill('oia') 를 실제로 호출하라(파이프라인 활성 중이면 oia 가 입력 라우팅까지 한다)."
    fi
    ;;
  Bash|mcp__oio__bash_exec)
    _CMD=$(printf '%s' "$INPUT" | jq -r '.tool_input.command // .tool_input.cmd // empty' 2>/dev/null)
    if { printf '%s' "$_CMD" | grep -qE "$FORGE_RX" || printf '%s' "$_CMD" | grep -qE "$FORGE_RX_NEW" || printf '%s' "$_CMD" | grep -qE "$FORGE_DIR_RX"; } && \
       printf '%s' "$_CMD" | grep -qE '>|\btouch\b|\btee\b|\bcp\b|\bmv\b|\bln\b|\brm\b|\bunlink\b|sed[[:space:]]+-i|\binstall\b|\btruncate\b|\bdd\b|python|perl|\bnode\b|\bruby\b|-delete|\bshred\b'; then
      _block "⛔ [F-INTAUG-3] 셸로 Skill 호출 증표/요구 표식을 조작하려는 명령 차단.
이 파일들은 hook 만 쓴다. 조회(stat·ls·cat)는 허용된다. 조치: Skill('oia') 를 실제로 호출하라."
    fi
    ;;
esac

# state 없는 UUID 는 메인 세션이 아니다(UserPromptSubmit 이 메인에만 만든다) — 위조 차단(1절)은 state 와 무관하게 먼저 적용한다
[[ -f "${SESSION_DIR}/state" ]] || exit 0
# [INTAUG3-MIDTURN] 메인 실행 도구 활동 시각 — UPS 가 turn_stop_at(F-INTAUG-4 Stop hook 이 씀)과 비교해 턴 중 입력을 가린다
: > "${SESSION_DIR}/turn_tool_at" 2>/dev/null || true

# ─── 2. 요구 충족 판정 ───
_mt() { local v; v=$(stat -c %.9Y "$1" 2>/dev/null) || return 1; v="${v/./}"; [[ "$v" =~ ^[0-9]+$ ]] || return 1; printf '%s' "$v"; }

# [OIA-HYBRID] 전문 적재 표식·경량 증표 유효 판정(ADR-079). 스위치(lib/oia_hybrid.json)는 읽지 않는다 —
#   스위치를 끈 뒤 남은 경량 증표는 다음 입력의 ointaug_required 갱신으로 무효가 된다.
#   full_valid: oia_full_loaded 가 일반 파일·비링크 AND oia 스킬 본문(이 스크립트 위치 기준 ../skills/oia/SKILL.md)보다 새것(본문이 없으면 거짓)
#               AND oia_ctx_reset 이 없거나 그보다 엄격히 새것(같은 mtime·링크·일반 파일 아님은 거짓).
#   lite_valid: oia_lite_invoked 가 일반 파일·비링크 AND ointaug_required 가 그보다 새것이 아님 AND full_valid.
#   거짓이면 현행(전문) 판정 그대로다. 두 함수는 if 조건 안에서만 부른다(ERR trap 회피).
_oh_full_valid() {  # $1=세션 폴더
  local _f="$1/oia_full_loaded" _r="$1/oia_ctx_reset" _sk
  [[ -f "$_f" && ! -L "$_f" ]] || return 1
  _sk=$(realpath -e -- "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/../skills/oia/SKILL.md" 2>/dev/null) || return 1
  [[ -n "$_sk" && -f "$_sk" && "$_f" -nt "$_sk" ]] || return 1
  if [[ -e "$_r" || -L "$_r" ]]; then
    [[ -f "$_r" && ! -L "$_r" && "$_f" -nt "$_r" ]] || return 1
  fi
  return 0
}
_oh_lite_valid() {  # $1=세션 폴더
  local _l="$1/oia_lite_invoked" _q="$1/ointaug_required"
  [[ -f "$_l" && ! -L "$_l" ]] || return 1
  if [[ -e "$_q" && "$_q" -nt "$_l" ]]; then return 1; fi
  _oh_full_valid "$1"
}

REQ_I=$(_mt "${SESSION_DIR}/ointaug_required") || REQ_I=""
PRF_I=$(_mt "${SESSION_DIR}/ointaug_invoked") || PRF_I=0
# [OIA-DUAL] 증표 이중 인정 — 구 ointaug_invoked 와 신 oia_invoked 중 늦은 쪽(PostToolUse 가 같은 호출에서 둘 다 쓴다).
#   요구 표식은 구 ointaug_required 그대로다(UPS 가 entry_required 와 함께 쓴다). 포인터(oia_gen_ptr) 대조는 하지 않는다
#   (§3-9: 구 체계는 포인터를 읽지 않는다. input_id 기준 차단은 B5a G1 몫).
_PRF_N=$(_mt "${SESSION_DIR}/oia_invoked") || _PRF_N=0
if (( _PRF_N > PRF_I )); then PRF_I=$_PRF_N; fi
# [OIA-HYBRID] 경량 증표(입력 hook 이 엔진 성공 때 쓴다) — lite_valid 일 때만 후보에 넣는다. 거짓이면 위 두 증표만 본다(현행).
if _oh_lite_valid "$SESSION_DIR"; then
  _PRF_L=$(_mt "${SESSION_DIR}/oia_lite_invoked") || _PRF_L=0
  if (( _PRF_L > PRF_I )); then PRF_I=$_PRF_L; fi
fi
REQ_O=$(_mt "${SESSION_DIR}/oi_required") || REQ_O=""
PRF_O=$(_mt "${SESSION_DIR}/oi_invoked") || PRF_O=0

PEND=""
if [[ -n "$REQ_I" ]] && (( PRF_I < REQ_I )); then
  PEND="ointaug"
elif [[ -n "$REQ_O" ]] && (( PRF_O < REQ_O )); then
  PEND="oi"  # OI-MARKER 내부 PEND 값(스킬명 아님, 유지)
fi

# ─── 2.5 F-INTAUG-5 출력 선행 경고 (2026-11-11, 같은 날 차단→경고 강등) ───
#   ointaug 는 호출했는데(PEND≠ointaug) 그 뒤 확장 블록 텍스트가 아직 안 보이면 경고만 낸다. 도구 호출은 막지 않는다.
#   강등 근거(가설 A 실측, ADR-050 예정): PreToolUse 시점에는 같은 메시지의 text 줄이 transcript 에 아직 없을 수 있어
#   블록을 낸 뒤 부른 도구도 막히는 오탐이 났다. 진짜 누락 차단은 턴 끝 Stop F-INTAUG-4 가 맡는다.
#   잃는 것: 도구보다 블록을 먼저 내라는 순서 강제(경고는 권고일 뿐 강제력 없음).
#   출력: hookSpecificOutput.additionalContext JSON 1건(permissionDecision 없음). 같은 서명 경고 1회.
#   판정: lib/ointaug_output_first.py → 공유 lib ointaug_judge.py. lib 는 이 스크립트 자기 위치 → CLAUDE_CONFIG_DIR → HOME 순으로 찾는다.
#   면제: ToolSearch·Skill(체인 교착 방지)·date 단독·shutdown 프로토콜. ointaug_output_ok 가 이번 증표 이후면 다시 읽지 않는다.
#   lib·python 부재, 내부 오류는 통과(fail-open).
if [[ "$PEND" != "ointaug" && -n "$REQ_I" ]]; then
  _OF_RUN=1
  case "$TOOL" in
    ToolSearch|Skill) _OF_RUN=0 ;;
    Bash|mcp__oio__bash_exec)
      _OF_C=$(printf '%s' "$INPUT" | jq -r '.tool_input.command // .tool_input.cmd // empty' 2>/dev/null)
      printf '%s' "$_OF_C" | grep -qE '^[[:space:]]*date([[:space:]]+[^;&|`$()<>]*)?[[:space:]]*$' && _OF_RUN=0
      ;;
    SendMessage)
      _OF_M=$(printf '%s' "$INPUT" | jq -r '.tool_input.message | if type=="object" then (.type // "") else "" end' 2>/dev/null)
      [[ "$_OF_M" =~ ^(shutdown_request|shutdown_response|plan_approval_response)$ ]] && _OF_RUN=0
      ;;
  esac
  if [[ "$_OF_RUN" == 1 ]]; then
    _OF_OK=$(_mt "${SESSION_DIR}/ointaug_output_ok") || _OF_OK=0
    _OF_LIB=""
    for _OF_D in "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/lib" "${CLAUDE_CONFIG_DIR:+${CLAUDE_CONFIG_DIR}/hooks/lib}" "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib"; do
      if [[ -n "$_OF_D" && -f "$_OF_D/ointaug_output_first.py" ]]; then _OF_LIB="$_OF_D/ointaug_output_first.py"; break; fi
    done
    if (( _OF_OK < PRF_I )) && [[ -n "$_OF_LIB" ]] && command -v python3 >/dev/null 2>&1; then
      _OF_OUT=$(python3 -B "$_OF_LIB" "$SESSION_DIR" <<<"$INPUT" 2>/dev/null) || _OF_OUT=""
      if [[ -n "$_OF_OUT" ]]; then
        # 경고만 — 이 hook 의 stdout 은 이 JSON 1건뿐이다. 뒤에서 다른 판정이 _block(rc 2)하면 그쪽이 우선한다.
        jq -cn --arg c "$_OF_OUT" '{hookSpecificOutput:{hookEventName:"PreToolUse",additionalContext:$c}}' 2>/dev/null || true
      fi
    fi
  fi
fi

if [[ -z "$PEND" ]]; then
  # [F-OTEAM] /oteam 입력 뒤 팀원 spawn 전까지 메인은 위임에 필요한 도구만 쓴다. 팀원·서브에이전트는 이 hook 앞머리에서 이미 나갔다.
  #   허용: Skill(oia·oteam)·ToolSearch·ListAgents·AskUserQuestion·Agent·자기 세션 파일 읽기·no_kill 마커 쓰기·date 단독·shutdown 프로토콜.
  #   Agent 가 막혀도 AskUserQuestion 과 턴 종료는 열려 있고, Stop 은 2회만 막으며, 새 사용자 입력은 표식을 지운다. 그래서 영구 정지가 없다.
  if [[ -f "${SESSION_DIR}/oteam_required" && ! -f "${SESSION_DIR}/oteam_spawned" ]]; then
    _ot_in_self() {  # $1=경로 $2=세션 안 하위 경로(비면 세션 전체) → 자기 세션 두 base 중 한 곳 아래이면 0
      local _r _b
      _r=$(realpath -m -- "$1" 2>/dev/null) || return 1
      for _b in "${CLAUDE_CONFIG_DIR:-$HOME/.claude}" "$HOME/.claude"; do
        _b=$(realpath -m -- "$_b/session-env/${SID}/$2" 2>/dev/null) || continue
        [[ "$_r" == "$_b"/* ]] && return 0
      done
      return 1
    }
    _OT_P=$(printf '%s' "$TI" | jq -r '[.path, .file_path, .filepath] | map(select(type=="string" and . != ""))[0] // empty' 2>/dev/null)
    case "$TOOL" in
      ToolSearch|ListAgents|AskUserQuestion|Agent) exit 0 ;;
      Skill)
        _OT_SK=$(printf '%s' "$INPUT" | jq -r '(.tool_input.skill // .tool_input.skill_name // empty)' 2>/dev/null)
        _OT_RAW="$_OT_SK"
        _OT_SK="${_OT_SK##*:}"
        # oqa 라우터 별칭·레거시 oi 수용은 제거했다(2026-11-13, TODO-057) — oqa·oi 는 아래 차단으로 내려간다
        case "$_OT_SK" in oteam) exit 0 ;; esac
        # oia 는 접두사 없음·harness: 일 때만(skill_alias.py 판정, foo:oia 거부)
        if [[ "$_OT_SK" == "oia" ]] && _oia_name_ok "$_OT_RAW"; then exit 0; fi
        ;;
      Read|mcp__oio__file_read)
        [[ -n "$_OT_P" ]] && _ot_in_self "$_OT_P" "" && exit 0
        ;;
      mcp__oio__file_write)
        [[ -n "$_OT_P" ]] && _ot_in_self "$_OT_P" "no_kill" && exit 0
        ;;
      Bash|mcp__oio__bash_exec)
        _OT_C=$(printf '%s' "$INPUT" | jq -r '.tool_input.command // .tool_input.cmd // empty' 2>/dev/null)
        printf '%s' "$_OT_C" | grep -qE '^[[:space:]]*date([[:space:]]+[^;&|`$()<>]*)?[[:space:]]*$' && exit 0
        ;;
      SendMessage)
        _OT_M=$(printf '%s' "$INPUT" | jq -r '.tool_input.message | if type=="object" then (.type // "") else "" end' 2>/dev/null)
        [[ "$_OT_M" =~ ^(shutdown_request|shutdown_response|plan_approval_response)$ ]] && exit 0
        ;;
    esac
    _block "⛔ [F-OTEAM] /oteam 은 메인이 직접 처리하지 않고 팀에이전트에 맡긴다 — ${TOOL} 차단.
조치: Skill('oteam') 절차대로 Agent 로 팀원을 띄운다(인자가 없으면 AskUserQuestion 으로 요구사항을 먼저 묻는다).
허용 중: Skill(oia·oteam)·ToolSearch·ListAgents·AskUserQuestion·Agent·자기 세션 파일 읽기·no_kill 마커 쓰기·date·shutdown 응답.
spawn 이 막히면 차단 문구를 그대로 사용자에게 보고하고 턴을 끝낸다. 메인이 대신 처리하지 않는다."
  fi
  exit 0
fi

# ─── 3. 미충족 중 허용 목록 ───
case "$TOOL" in
  Read|Grep|Glob|LS|ToolSearch|ListAgents|AskUserQuestion|TodoWrite|TaskStop|TaskList|TaskGet|WebSearch|WebFetch) exit 0 ;;
  mcp__oio__file_read|mcp__oio__find|mcp__oio__list_dir|mcp__oio__get_cwd|mcp__oio__file_info|mcp__oio__lock_status) exit 0 ;;
  mcp__mysql__query|mcp__mysql__list_tables|mcp__mysql__get_schema|mcp__mysql__explain_query) exit 0 ;;
  mcp__context7__*) exit 0 ;;
  Skill)
    _SK=$(printf '%s' "$INPUT" | jq -r '(.tool_input.skill // .tool_input.skill_name // empty)' 2>/dev/null)
    _SK_RAW="$_SK"
    _SK="${_SK##*:}"
    # oia 입구 스킬 허용 — 접두사 없음·harness: 만(skill_alias.py 판정, foo:oia 거부). 구 이름 ointaug 는 제거(2026-11-13)
    if [[ "$_SK" == "oia" ]] && _oia_name_ok "$_SK_RAW"; then exit 0; fi
    # oi 대기 단계에서는 Skill 경로를 막지 않는다 — 스킬 경유는 oi_route_guard 가 증표로 판정한다
    [[ "$PEND" == "oi" ]] && exit 0  # OI-MARKER 내부 PEND 값(스킬명 아님, 유지)
    ;;
  SendMessage)
    # shutdown/plan 승인 프로토콜 응답은 teammate idle guard 가 요구하는 조치일 수 있다 — 허용
    _MT=$(printf '%s' "$INPUT" | jq -r '.tool_input.message | if type=="object" then (.type // "") else "" end' 2>/dev/null)
    [[ "$_MT" =~ ^(shutdown_request|shutdown_response|plan_approval_response)$ ]] && exit 0
    ;;
  Bash|mcp__oio__bash_exec)
    _CMD=$(printf '%s' "$INPUT" | jq -r '.tool_input.command // .tool_input.cmd // empty' 2>/dev/null)
    # date 단독만 허용 (시각 확인용 읽기 명령이라 턴 게이트 대기 중에도 통과)
    if printf '%s' "$_CMD" | grep -qE '^[[:space:]]*date([[:space:]]+[^;&|`$()<>]*)?[[:space:]]*$'; then exit 0; fi
    ;;
  mcp__oio__file_write|mcp__oio__session_state)
    # teammate idle guard 가 요구하는 agent_keep 기록
    if printf '%s' "$TI" | grep -qE '/agent_keep/|"key":"agent_keep'; then exit 0; fi
    ;;
esac

# ─── 4. 판정 근거 시각 (2026-10-11 — "호출했는데 왜 막히나" 혼란 해소. 판정 로직은 위 2절 그대로) ───
#   여러 줄 붙여넣기는 줄마다 별개 입력으로 들어와 요구 표식이 호출 이후로 다시 갱신될 수 있다.
#   차단 메시지에 두 mtime 을 시각으로 보여 주어 원인을 바로 알 수 있게 한다.
_hms() { local s; s=$(stat -c %.3Y "$1" 2>/dev/null) || { printf '없음'; return 0; }; date -d "@${s}" '+%H:%M:%S.%3N' 2>/dev/null || printf '없음'; }
# _why <마커접두> [표시명] — 마커 파일명은 $1, 문장 속 Skill('%s') 는 ${2:-$1}.
#   표시명은 따옴표 안 자리에만 찍는다(예: 표시명 oia → Skill('oia')). 따옴표 없는 자리도 Skill('%s') 꼴로 맞춘다.
_why() {
  local _d="${2:-$1}"
  printf '판정 근거: 마지막 사용자 입력 도착 %s (%s mtime) / 마지막 Skill('"'"'%s'"'"') 호출 증표 %s (%s mtime)\n→ 새 입력이 Skill('"'"'%s'"'"') 호출 이후 도착했다(또는 이번 입력 뒤 호출 증표가 없다). 다시 Skill('"'"'%s'"'"') 를 호출하라.' \
    "$(_hms "${SESSION_DIR}/${1}_required")" "${1}_required" "$_d" "$(_hms "${SESSION_DIR}/${1}_invoked")" "${1}_invoked" "$_d" "$_d"
}

# D8 — 요구 표식을 어떤 입력이 갱신했는지 보여 준다(판정 무관). UserPromptSubmit 이 logs/intaug_required.log 에 남긴 class=user 마지막 줄을 읽는다.
#   ERR trap 이 있으므로 실패를 흘리지 않는다. 표기 실패가 차단을 통과로 바꾸면 안 된다.
_marker_input() {
  local _f="${SESSION_DIR}/logs/intaug_required.log" _h="$HOME/.claude/session-env/${SID}/logs/intaug_required.log" _l=""
  if [[ ! -f "$_f" ]] || [[ "$_h" -nt "$_f" ]]; then _f="$_h"; fi
  if [[ -f "$_f" ]]; then
    _l=$(tail -n 200 "$_f" 2>/dev/null | grep -a 'class=user ' | tail -n 1) || _l=""
  fi
  printf '표식을 쓴 입력: %s' "${_l:-기록 없음(logs/intaug_required.log)}"
  return 0
}

# 전체 호출 순서 안내 (lib 부재 또는 빈 출력이면 기존 조치 문구로 폴백)
_HINT=""
if source "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/skill_order.sh" 2>/dev/null; then
  _HINT=$(skill_order_hint "$SESSION_DIR" "$TOOL" 2>/dev/null) || _HINT=""
fi

# ─── 3.5 턴 중 입력 1회 유예 [INTAUG3-MIDTURN] (2026-11-14) ───
#   턴 진행 중 도착한 입력은 UPS 가 도착 즉시 요구 표식을 쓰지만 모델은 다음 도구 결과와 함께 처음 본다.
#   UPS 가 그 입력에 ointaug_midturn(내용=요구 표식 값)을 남겼고, 이 입력에 유예를 아직 안 썼으면 첫 실행 도구 1회만 통과시키고 경고한다.
#   유예 사용은 ointaug_grace_used(내용=요구 표식 값)에 남긴다. 두 번째 실행 도구는 아래 차단 그대로다.
#   표식 읽기·쓰기 실패는 유예 없음(차단)으로 간다. 두 표식은 1절 위조 차단 대상이다.
if [[ "$PEND" == "ointaug" && -f "${SESSION_DIR}/ointaug_midturn" ]]; then
  _MT_REQ=$(cat "${SESSION_DIR}/ointaug_required" 2>/dev/null) || _MT_REQ=""
  _MT_V=$(cat "${SESSION_DIR}/ointaug_midturn" 2>/dev/null) || _MT_V=""
  _MT_G=$(cat "${SESSION_DIR}/ointaug_grace_used" 2>/dev/null) || _MT_G=""
  if [[ -n "$_MT_REQ" && "$_MT_V" == "$_MT_REQ" && "$_MT_G" != "$_MT_REQ" ]]; then
    if printf '%s' "$_MT_REQ" > "${SESSION_DIR}/ointaug_grace_used" 2>/dev/null; then
      _MT_H=""
      if [[ -f "${SESSION_DIR}/logs/intaug_required.log" ]]; then
        _MT_H=$(tail -n 200 "${SESSION_DIR}/logs/intaug_required.log" 2>/dev/null | grep -a 'class=user ' | tail -n 1) || _MT_H=""
        [[ "$_MT_H" == *"head="* ]] && _MT_H="${_MT_H#*head=}" || _MT_H=""
      fi
      jq -cn --arg c "턴 중 새 사용자 입력 도착: head=${_MT_H:-기록 없음} 이 도구 결과 다음 행동은 Skill('oia') 호출이다. 다음 실행 도구는 차단된다." \
        '{hookSpecificOutput:{hookEventName:"PreToolUse",additionalContext:$c}}' 2>/dev/null || true
      exit 0
    fi
  fi
fi

# [INTAUG3-STALE] 큐 안내 줄은 증표가 입력보다 120초 이내일 때만 낸다(판정 무관, 문구만).
#   그보다 오래됐거나 증표가 없으면, 이번 입력에는 아직 호출하지 않았음을 경과 시간과 함께 밝힌다.
#   (( )) 는 if 조건 안에서만 쓴다 — 단독 문장이 거짓이면 ERR trap 이 exit 0(통과)로 바꾼다.
_stale_line() {
  local _gs _n
  if [[ -n "$REQ_I" ]] && (( PRF_I > 0 )); then
    if (( REQ_I - PRF_I <= 120000000000 )); then
      printf '%s' "Skill('oia') 를 이미 호출했는데도 이 차단이 나오면, 호출 뒤에 새 입력이 큐로 도착한 것이다. 그 입력이 아직 화면에 보이지 않아도 같다. 같은 도구를 재시도하지 말고 Skill('oia') 를 한 번 더 호출한 뒤 확장 질의를 출력하고 도구를 다시 호출하라."
      return 0
    fi
    _gs=$(( (REQ_I - PRF_I) / 1000000000 ))
    if (( _gs < 60 )); then _n="${_gs}초"; else _n="$(( (_gs + 30) / 60 ))분"; fi
    printf '%s' "마지막 Skill('oia') 호출은 약 ${_n} 전이다. 이번 입력(위 head)에 대해서는 아직 호출하지 않았다. 같은 도구를 재시도해도 계속 막힌다. 지금 Skill('oia') 를 호출하라."
  else
    printf '%s' "Skill('oia') 호출 기록이 없다. 이번 입력(위 head)에 대해서는 아직 호출하지 않았다. 같은 도구를 재시도해도 계속 막힌다. 지금 Skill('oia') 를 호출하라."
  fi
  return 0
}

if [[ "$PEND" == "ointaug" ]]; then
  _OG_KIND="pend_ointaug"  # [OIA-DUAL B2-T5] 차단 로그 kind
  # [OIA-HYBRID R8] 같은 요구 표식·같은 증표 상태에 대한 2회째 차단부터는 2줄 문구만 낸다. 판정·rc 2·차단 로그는 그대로다.
  #   같음의 기준: ointaug_required 파일 자체가 그대로(mtime·ctime·inode 같음)이고 증표 mtime(PRF_I)도 같을 때.
  #   새 입력은 UPS 가 요구 표식을 다시 쓰므로 키가 바뀌어 긴 문구가 다시 나온다(증표가 바뀐 경우도 같다).
  #   근거 표식 ointaug_block_seen(내용=위 키 1줄)은 이 hook 만 쓰며 1절 위조 차단 대상이다.
  #   표식 읽기·쓰기·stat 실패는 긴 문구로 간다(억제 없음).
  _BS_KEY=$(stat -c '%.9Y:%.9Z:%i' "${SESSION_DIR}/ointaug_required" 2>/dev/null) || _BS_KEY=""
  if [[ -n "$_BS_KEY" ]]; then _BS_KEY="${_BS_KEY}:${PRF_I}"; fi
  _BS_SEEN=$(cat "${SESSION_DIR}/ointaug_block_seen" 2>/dev/null) || _BS_SEEN=""
  if [[ -n "$_BS_KEY" && "$_BS_SEEN" == "$_BS_KEY" ]]; then
    _block "⛔ [F-INTAUG-3] 반복 차단(같은 입력) — ${TOOL}: Skill('oia') 를 아직 호출하지 않았다.
지금 할 일: Skill('oia') 호출 1회 — 다른 도구 재시도 금지. $(_marker_input)"
  fi
  if [[ -n "$_BS_KEY" ]]; then printf '%s' "$_BS_KEY" > "${SESSION_DIR}/ointaug_block_seen" 2>/dev/null || true; fi
  _ACT_I="조치: Skill('oia') 호출 → 확장 질의 출력 → 그다음 이 도구를 다시 호출하라(파이프라인 활성 중이면 oia 가 입력 라우팅까지 한다)."
  [[ -n "$_HINT" ]] && _ACT_I="조치: ${_HINT}"
  _block "⛔ [F-INTAUG-3] 사용자 입력이 도착했는데 Skill('oia') 를 아직 호출하지 않았다 — ${TOOL} 차단.
지금 할 일: Skill('oia') 호출 1회 — 다른 도구 재시도 금지
$(_why ointaug oia)
$(_marker_input)
(턴 진행 중 도착한 입력도 포함한다. 팀원 메시지·시스템 알림은 해당 없음.)
$(_stale_line)
CLAUDE.md 「oia 필수 호출 규칙」: 모든 사용자 입력의 첫 행동은 Skill('oia') 다.
마커(ointaug_done)를 직접 쓰는 것으로는 풀리지 않는다 — 증표는 Skill 실행 직후 hook 이 쓴다.
${_ACT_I}
허용 중: 조회 계열·date·ToolSearch·ListAgents·AskUserQuestion·Skill(oia)·shutdown 응답·agent_keep 기록."
else
  _OG_KIND="pend_oi"  # [OIA-DUAL B2-T5] 차단 로그 kind
  _ACT_O="조치: Skill('oia') 호출 → 분류 결과대로 진행."
  [[ -n "$_HINT" ]] && _ACT_O="조치: ${_HINT}"
  _block "⛔ [F-INTAUG-3] 파이프라인 활성 중 사용자 입력에 Skill('oia') 를 아직 호출하지 않았다 — ${TOOL} 차단.
$(_why oi oia)
$(_marker_input)
UserPromptSubmit 이 활성 라우팅 안내로 Skill('oia') 호출을 요구했다. SendMessage·Agent 로 바로 위임하는 것은 라우팅 우회다.
oi_routed 를 직접 쓰는 것으로는 풀리지 않는다 — 증표는 Skill('oia') 실행 직후 hook 이 쓴다.
${_ACT_O}"
fi
