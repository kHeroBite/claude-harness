#!/bin/bash
# o3~o5 의 state=DEV 전이 시 이번 사이클 acceptance_criteria.json 존재(F-AC-DEV)를 강제하는 hook
# PreToolUse:mcp__oio__session_state — key=state, value 첫 단어=DEV 전이만 대상
#
# 차단 조건 (모두 충족 시 block):
#   - classification ∈ {O3,O4,O5}
#   - plans/acceptance_criteria.json 이 없음, 또는 파이프라인 시작 시각(pipeline_start_time)보다 오래됨(이전 사이클 잔존본)
# 통과 조건 (exit 0):
#   - key≠state, value≠DEV, tool_input.uuid 형식 오류, force=true, uuid 가 자기 세션이 아님(세션 격리)
#   - 팀에이전트(조상 argv --parent-session-id) — 메인의 DEV 전이만 검사
#   - classification 부재/OK/O0/O1/O2 (경고 1줄만)
#   - pipeline_start_time 부재(구 세션) → AC 는 존재만 검사
#   - jq 부재·입력 파싱 실패·세션 디렉토리 부재 등 판정 불가(fail-open)
# fail-open 결정: 등록은 `time_budget 2.5 open`(timeout 5)을 유지한다. open 으로 두는 이유는 matcher 가
#   session_state 전체라서 closed 면 hook 정체 때 모든 상태 쓰기가 보류되기 때문이다.
#   백스톱은 otest AC 검수와 done_gate 다. 하네스에는 fail-open 등록부가 없고,
#   파생 프로젝트 등록은 hook_registry_sync 가 SessionStart 때 자동 반영한다.
# 한계: settings.json 등록은 새 세션부터 반영된다.
#
# [F12 2026-11-12] design 게이트(F-DESIGN-DEV, PLAN→DEV)·unit 게이트(F-UNIT-TEST, DEV→TEST) 추가.
#   기본은 경고(additionalContext)다. 차단은 모드가 block 이고 classification 이 O4·O5 일 때만이다(O3 는 항상 경고).
#   모드: 인자 --mode=block 또는 세션 파일 design_gate_mode 첫 단어 block(둘 중 하나라도 block 이면 block).
#   F-AC-DEV 판정은 그대로다. AC 차단이 나면 design 검사는 하지 않는다. TEST 전이에는 F-AC-DEV 를 적용하지 않는다.
#   계약 위치: 세션 design/design_contract.json → cycles/<conv_id>/design/design_contract.json 순.
#   unit 결과: 계약 폴더의 형제 dev/<팀원>/unit_result.json, 계약 시험 sha 기록: 계약 폴더의 contract_red.json.

set -u

command -v jq >/dev/null 2>&1 || exit 0
INPUT=$(timeout 5 cat 2>/dev/null) || exit 0
[ -z "$INPUT" ] && exit 0
_get() { printf '%s' "$INPUT" | jq -r "$1" 2>/dev/null; }

[ "$(_get '.tool_input.key // empty')" = "state" ] || exit 0
_VALUE=$(_get '.tool_input.value // empty')
_TO="${_VALUE%% *}"
case "$_TO" in DEV|TEST) ;; *) exit 0 ;; esac

_UUID=$(_get '.tool_input.uuid // empty')
printf '%s' "$_UUID" | grep -qE '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' || exit 0

case "$(_get '.tool_input.force // false | tostring | ascii_downcase')" in
  true|1|yes) exit 0 ;;
esac

# 자기 세션 확인
_SELF="${PIPELINE_UUID:-}"
[ -n "$_SELF" ] || _SELF=$(_get '.session_id // empty' | tr -d '[:space:]')
{ [ -n "$_SELF" ] && [ "$_SELF" = "$_UUID" ]; } || exit 0

# 팀에이전트 제외 (done_gate 와 같은 기준)
_TEAM=""
_real_home=""
if [ "${WG_TEST_SANDBOX:-}" = "1" ] && [ -n "${WG_LINEAGE_OVERRIDE:-}" ]; then
  _real_home=$(getent passwd "$(id -un 2>/dev/null)" 2>/dev/null | cut -d: -f6)
fi
if [ -n "$_real_home" ] && [ "$HOME" != "$_real_home" ]; then
  case "$WG_LINEAGE_OVERRIDE" in team:*) _TEAM="${WG_LINEAGE_OVERRIDE#team:}" ;; esac
else
  _p=$$; _i=0
  while [ -n "$_p" ] && [ "$_p" != "1" ] && [ $_i -lt 12 ]; do
    _TEAM=$(tr '\0' ' ' 2>/dev/null < "/proc/${_p}/cmdline" \
      | grep -oP -- '--parent-session-id[ =]\K[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}' | head -1)
    [ -n "$_TEAM" ] && break
    _p=$(awk '/^PPid:/{print $2}' "/proc/${_p}/status" 2>/dev/null)
    _i=$((_i + 1))
  done
fi
[ -n "$_TEAM" ] && exit 0

# 세션 디렉토리 (CLAUDE_CONFIG_DIR 우선, 없으면 HOME)
_SD=""
for _b in "${CLAUDE_CONFIG_DIR:-}" "$HOME/.claude"; do
  [ -n "$_b" ] && [ -d "${_b}/session-env/${_UUID}" ] && { _SD="${_b}/session-env/${_UUID}"; break; }
done
[ -n "$_SD" ] || exit 0

_CLS=$(head -n1 "${_SD}/classification" 2>/dev/null | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')
case "$_CLS" in
  O3|O4|O5) ;;
  *)
    [ "$_TO" = "TEST" ] && exit 0
    printf '%s\n' '{"hookSpecificOutput":{"hookEventName":"PreToolUse","additionalContext":"[dev_ac_gate] classification='"${_CLS:-없음}"' — o3~o5 가 아니라 AC 검사를 건너뜁니다."}}'
    exit 0 ;;
esac

# ── [F12 2026-11-12] design 게이트(F-DESIGN-DEV)·unit 게이트(F-UNIT-TEST) ─────────────
_DU_MODE=warn
for _a in "$@"; do [ "$_a" = "--mode=block" ] && _DU_MODE=block; done
_DU_M=$(head -n1 "${_SD}/design_gate_mode" 2>/dev/null | awk '{print $1}')
[ "$_DU_M" = "block" ] && _DU_MODE=block
_DU_CONV=$(head -n1 "${_SD}/conv_id" 2>/dev/null | tr -d '[:space:]')
# [D13-CURCONV 2026-11-26] conv_id 파일은 사용자 입력에서만 새로 발급돼 autoloop·carryover 사이클에서는 옛 값이다.
#   conv_id 파일 값과 plans/oplan_conv_<숫자>.md(정확 일치) 이름 중 가장 큰 conv 를 이번 사이클 conv 로 쓴다.
#   conv_id 파일이 conv_<숫자> 꼴이 아니거나 없으면 종전과 같다(plan_ref_gate.현재_conv 와 같은 규칙).
_du_cn() {
  local _d
  case "$1" in conv_*) _d="${1#conv_}" ;; *) return 1 ;; esac
  case "$_d" in ''|*[!0-9]*) return 1 ;; esac
  [ "${#_d}" -ge 8 ] && [ "${#_d}" -le 16 ] || return 1
  _d="${_d:0:12}"
  while [ "${#_d}" -lt 12 ]; do _d="${_d}0"; done
  printf '%s' "$_d"
}
if _du_bn=$(_du_cn "$_DU_CONV"); then
  _du_rs=$(realpath -e -- "$_SD" 2>/dev/null) || _du_rs=""
  for _du_f in "${_SD}"/plans/oplan_conv_*.md; do
    [ -f "$_du_f" ] || continue
    # [D13-NOLINK] 심볼릭 링크와 실제 위치가 세션 폴더 밖인 파일은 후보가 아니다
    [ -L "$_du_f" ] && continue
    [ -n "$_du_rs" ] || continue
    case "$(realpath -e -- "$_du_f" 2>/dev/null)" in "$_du_rs"/*) ;; *) continue ;; esac
    _du_b="${_du_f##*/}"; _du_b="${_du_b#oplan_}"; _du_b="${_du_b%.md}"
    _du_n=$(_du_cn "$_du_b") || continue
    if [[ "$_du_n" > "$_du_bn" ]]; then _du_bn="$_du_n"; _DU_CONV="$_du_b"; fi
  done
fi
_DU_DC=""
_DU_ROOT=""

_du_find_contract() {
  local _c
  _DU_DC=""
  for _c in "${_SD}/design/design_contract.json" ${_DU_CONV:+"${_SD}/cycles/${_DU_CONV}/design/design_contract.json"}; do
    [ -f "$_c" ] && { _DU_DC="$_c"; return 0; }
  done
  return 1
}

_du_abs() {
  local _cwd
  case "$1" in
    /*) printf '%s' "$1" ;;
    *)
      if [ -z "$_DU_ROOT" ]; then
        _cwd=$(_get '.cwd // empty')
        [ -n "$_cwd" ] || _cwd="${CLAUDE_PROJECT_DIR:-$PWD}"
        _DU_ROOT=$(git -C "$_cwd" rev-parse --show-toplevel 2>/dev/null) || _DU_ROOT="$_cwd"
      fi
      printf '%s/%s' "$_DU_ROOT" "$1" ;;
  esac
}

# $1=태그 $2=문제 목록(줄 단위) $3=안내. stdout 에는 JSON 을 1개만 낸다.
_du_emit() {
  local _tag="$1" _probs="$2" _hint="$3" _res=warn _one
  if [ "$_DU_MODE" = "block" ] && { [ "$_CLS" = "O4" ] || [ "$_CLS" = "O5" ]; }; then _res=block; fi
  _one=$(printf '%s' "$_probs" | tr '\n' ';' | head -c 400)
  mkdir -p "${_SD}/logs" 2>/dev/null
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') $(printf '%s' "$_res" | tr 'a-z' 'A-Z') ${_tag} cls=${_CLS} mode=${_DU_MODE} ${_one}" >> "${_SD}/logs/dev_ac_gate.log" 2>/dev/null || true
  if [ "$_res" = "block" ]; then
    jq -n --arg r "⛔ [${_tag}] ${_CLS} 의 ${_TO} 전이 차단(mode=block) —
${_probs}
${_hint}" '{decision:"block", reason:$r}' 2>/dev/null \
      || echo '{"decision":"block","reason":"⛔ ['"${_tag}"'] 전이 차단(mode=block)"}'
  else
    jq -n --arg c "⚠️ [${_tag}] ${_CLS} 의 ${_TO} 전이 경고(mode=${_DU_MODE}, 차단하지 않음) —
${_probs}
${_hint}" '{hookSpecificOutput:{hookEventName:"PreToolUse", additionalContext:$c}}' 2>/dev/null || true
  fi
}

_DU_JQ_DESIGN='def s: type=="string" and length>0;
if type!="object" then "- 최상위가 객체가 아닙니다." else
 (if .schema!="design-contract/1" then "- schema 가 design-contract/1 이 아닙니다." else empty end),
 (if (.conv_id|s)|not then "- conv_id 가 비었습니다." else empty end),
 (if (.tier|type)=="string" and ((.tier|ascii_downcase)|IN("o3","o4","o5")) then empty else "- tier 가 o3·o4·o5 가 아닙니다." end),
 (if (.interfaces|type)=="array" then (.interfaces|to_entries[]|select((.value|type)!="object" or ((.value.name|s)|not) or ((.value.owner|s)|not) or ((.value.consumers|type)!="array"))|"- interfaces[\(.key)] 필수 필드(name·owner·consumers) 누락") else "- interfaces 가 배열이 아닙니다." end),
 (if (.ownership|type)=="array" then
   (.ownership|to_entries[]|select((.value|type)!="object" or ((.value.path_glob|s)|not) or ((.value.owner|s)|not) or ((.value.write_window|IN("design","build","test"))|not) or ((.value.via|IN("self","codex"))|not))|"- ownership[\(.key)] 필수 필드 누락 또는 write_window·via 값 오류"),
   ([.ownership[]|select(type=="object" and (.path_glob|s))|{p:.path_glob, o:(.owner // "")}]|group_by(.p)[]|select((map(.o)|unique|length)>1)|"- ownership 겹침: \(.[0].p) 소유자 \(map(.o)|unique|join(","))")
  else "- ownership 이 배열이 아닙니다." end),
 (if (.tests|type)=="array" then (.tests|to_entries[]|select((.value|type)!="object" or ((.value.id|s)|not) or ((.value.path|s)|not) or ((.value.kind|IN("contract","unit","integration"))|not) or ((.value.ac_ids|type)!="array"))|"- tests[\(.key)] 필수 필드(id·path·kind·ac_ids) 누락 또는 kind 값 오류") else "- tests 가 배열이 아닙니다." end),
 (if (.test_axes.ui? // null) == null then empty elif (.test_axes.ui|type)=="object" and ((.test_axes.ui.required|type)=="boolean") then empty else "- test_axes.ui.required 가 boolean 이 아닙니다." end)
end'

_DU_JQ_COVER='($a[0] | (if type=="array" then . else (.criteria // .acceptance // .items // []) end) | [.[]? | objects | .id? | strings]) as $ids
| ([$d[0].tests[]? | objects | .ac_ids[]? | strings]) as $cov
| [$ids[] | select((. as $i | any($cov[]; . == $i)) | not)] | .[:10] | join(",")'

_du_design_check() {
  local _p _cc _unc _save
  if ! _du_find_contract; then
    _du_emit F-DESIGN-DEV "- design_contract.json 이 없습니다(${_SD}/design/ 또는 cycles/<conv_id>/design/)." \
      "→ oplan design 단계에서 design_contract.json(스키마 .claude/config/design_contract.schema.json)을 쓴 뒤 다시 전이하세요."
    return 0
  fi
  _p=$(jq -r "$_DU_JQ_DESIGN" "$_DU_DC" 2>/dev/null) || _p="- design_contract.json 파싱 실패(${_DU_DC})"
  if [ -n "$_DU_CONV" ]; then
    _cc=$(jq -r '.conv_id? // empty' "$_DU_DC" 2>/dev/null) || _cc=""
    if [ -n "$_cc" ] && [ "$_cc" != "$_DU_CONV" ]; then
      _p="${_p:+${_p}
}- conv_id(${_cc}) 가 현재 대화(${_DU_CONV})와 다릅니다 — 이전 사이클 계약입니다."
    fi
  fi
  if [ -n "$_p" ]; then
    _du_emit F-DESIGN-DEV "$_p" "→ 계약을 스키마(design-contract/1)대로 고친 뒤 다시 전이하세요. 겹침 정밀 검사는 collab_board.py assign-lint 입니다."
    return 0
  fi
  # AC 덮음 — 모드와 무관하게 경고 전용
  _unc=$(jq -rn --slurpfile d "$_DU_DC" --slurpfile a "${_SD}/plans/acceptance_criteria.json" "$_DU_JQ_COVER" 2>/dev/null) || _unc=""
  if [ -n "$_unc" ]; then
    _save="$_DU_MODE"; _DU_MODE=warn
    _du_emit F-DESIGN-DEV "- tests[].ac_ids 가 덮지 않은 AC: ${_unc}" "→ 경고 전용입니다(차단하지 않음). 덮는 시험을 tests[] 에 적으세요."
    _DU_MODE="$_save"
    return 0
  fi
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') PASS F-DESIGN-DEV cls=${_CLS} mode=${_DU_MODE} ${_DU_DC}" >> "${_SD}/logs/dev_ac_gate.log" 2>/dev/null || true
  return 0
}

_du_unit_check() {
  local _dd _devd _f _n=0 _p="" _r _pst _m _cr _tp _ts _ta _cur
  if ! _du_find_contract; then
    _DU_MODE=warn
    _du_emit F-UNIT-TEST "- design_contract.json 이 없어 unit 게이트를 판정하지 않습니다(경고 전용)." \
      "→ design_contract 를 쓰는 사이클부터 unit_result.json 으로 판정합니다."
    return 0
  fi
  _dd=$(dirname "$_DU_DC")
  _devd="$(dirname "$_dd")/dev"
  _pst=$(head -n1 "${_SD}/pipeline_start_time" 2>/dev/null | tr -d '[:space:]')
  case "$_pst" in ''|*[!0-9]*) _pst="" ;; esac
  for _f in "$_devd"/*/unit_result.json; do
    [ -f "$_f" ] || continue
    if [ -n "$_pst" ]; then
      _m=$(stat -c %Y "$_f" 2>/dev/null) || _m=0
      [ "$_m" -lt "$_pst" ] && continue
    fi
    _n=$((_n + 1))
    _r=$(jq -r 'if type=="object" and .rc==0 and ((.total|type)=="number") and .total>0 and .passed==.total then "" else "red(rc=\(.rc? // "?") passed=\(.passed? // "?")/\(.total? // "?"))" end' "$_f" 2>/dev/null) || _r="JSON 파싱 실패"
    [ -n "$_r" ] && _p="${_p:+${_p}
}- $(basename "$(dirname "$_f")")/unit_result.json ${_r}"
  done
  [ "$_n" -eq 0 ] && _p="${_p:+${_p}
}- 이번 사이클 unit_result.json 이 없습니다(${_devd}/<팀원>/unit_result.json)."
  if jq -e '[.tests[]? | objects | select(.kind=="contract")] | length > 0' "$_DU_DC" >/dev/null 2>&1; then
    _cr="${_dd}/contract_red.json"
    if [ ! -f "$_cr" ]; then
      _p="${_p:+${_p}
}- contract_red.json 이 없습니다(${_cr}) — 계약 시험 sha 를 대조할 수 없습니다."
    elif ! jq -e '(.tests|type)=="array"' "$_cr" >/dev/null 2>&1; then
      _p="${_p:+${_p}
}- contract_red.json 파싱 실패 또는 tests 배열 없음(${_cr})."
    else
      while IFS=$'\t' read -r _tp _ts; do
        [ -n "$_tp" ] || continue
        _ta=$(_du_abs "$_tp")
        _cur=$(sha256sum "$_ta" 2>/dev/null | awk '{print $1}')
        if [ -z "$_cur" ]; then
          _p="${_p:+${_p}
}- 계약 시험 파일이 없습니다: ${_tp}"
        elif [ "$_cur" != "$_ts" ]; then
          _p="${_p:+${_p}
}- 계약 시험 sha 변경: ${_tp} (red ${_ts:0:12} → 현재 ${_cur:0:12})"
        fi
      done < <(jq -r '.tests[]? | objects | select((.path|type)=="string") | [.path, (.sha256 // "")] | @tsv' "$_cr" 2>/dev/null)
    fi
  fi
  if [ -n "$_p" ]; then
    _du_emit F-UNIT-TEST "$_p" "→ 각 odev 의 단위·계약 시험을 green 으로 만들고(계약 시험 파일은 고치지 않는다) unit_result.json 을 다시 쓴 뒤 전이하세요."
    return 0
  fi
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') PASS F-UNIT-TEST cls=${_CLS} mode=${_DU_MODE} n=${_n}" >> "${_SD}/logs/dev_ac_gate.log" 2>/dev/null || true
  return 0
}

if [ "$_TO" = "TEST" ]; then
  mkdir -p "${_SD}/logs" 2>/dev/null
  _du_unit_check
  exit 0
fi

_AC="${_SD}/plans/acceptance_criteria.json"
_REASON=""
_PST=""
_TAG="F-AC-DEV"
if [ ! -s "$_AC" ]; then
  _REASON="plans/acceptance_criteria.json 이 없습니다."
else
  # 파이프라인 시작 시각: 세션 루트 또는 evidence/ 의 pipeline_start_time (숫자면 epoch, 아니면 mtime)
  for _f in "${_SD}/pipeline_start_time" "${_SD}/evidence/pipeline_start_time"; do
    [ -f "$_f" ] || continue
    _c=$(head -n1 "$_f" 2>/dev/null | tr -d '[:space:]')
    case "$_c" in
      ''|*[!0-9]*) _PST=$(stat -c %Y "$_f" 2>/dev/null) ;;
      *) _PST="$_c" ;;
    esac
    break
  done
  case "$_PST" in
    ''|*[!0-9]*) ;;
    *)
      _ACM=$(stat -c %Y "$_AC" 2>/dev/null) || _ACM=""
      case "$_ACM" in
        ''|*[!0-9]*) ;;
        *) [ "$_ACM" -lt "$_PST" ] && _REASON="acceptance_criteria.json 이 이번 사이클 시작(${_PST})보다 오래됐습니다(mtime=${_ACM}) — 이전 사이클 잔존본입니다." ;;
      esac ;;
  esac
fi

[ -n "$_REASON" ] || { _du_design_check; exit 0; }

mkdir -p "${_SD}/logs" 2>/dev/null
echo "$(date '+%Y-%m-%dT%H:%M:%S%z') BLOCK ${_TAG} cls=${_CLS} ${_REASON}" >> "${_SD}/logs/dev_ac_gate.log" 2>/dev/null || true
_MSG="⛔ [F-AC-DEV] ${_CLS} 의 DEV 전이 차단 — ${_REASON} oplan 단계에서 이번 사이클 acceptance_criteria.json 을 plans/ 에 작성한 뒤 다시 전이하세요. (역라우팅은 이번 사이클 AC 가 있으면 통과합니다.)"
jq -n --arg r "$_MSG" '{decision:"block", reason:$r}' 2>/dev/null \
  || echo '{"decision":"block","reason":"⛔ [F-AC-DEV] DEV 전이 차단 — acceptance_criteria.json 없음/이전 사이클 것"}'
exit 0
