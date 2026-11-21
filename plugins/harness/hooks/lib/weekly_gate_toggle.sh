#!/bin/bash
# 주간 한도 게이트 세션 단위 on/off 플래그를 사용자 슬래시 입력·세션 시작 때만 기록·삭제하는 hook 공용 함수
#
# 배경(2026-11-16 사용자 요구, ADR-068): 주간 한도 게이트(남은 20%·10% 정지·ntfy·질문)를 세션별로 끄고 켠다.
#   "세션을 새롭게 시작하면 항상 on 이어야 한다" — 시작(startup·resume·clear) 때 플래그를 지우고 compact 만 유지한다.
# 플래그: <session-env>/<UUID>/weekly_gate_off  내용 "<epoch>\tuser_slash". 부재 = on.
#   코어(lib/weekly_limit_gate.py)가 리드 UUID 폴더의 이 파일을 보고 deny·ntfy·질문 없이 통과시킨다.
# 기록 주체: UserPromptSubmit 런처(_ups_require — 실제 사용자 입력·메인만)와 SessionStart 뿐이다.
#   에이전트의 파일 도구·셸 쓰기는 write_guard F-ASKQ-PROT 가 막는다(물리 강제 2층).
# 계약: 두 함수 모두 항상 rc 0(fail-open). 자기 세션 폴더만 쓴다(세션 격리 (a)). 폴더를 새로 만들지 않는다(logs/ 제외).
# 회귀 시험: tests/test_weekly_session_toggle.sh

_WEEKGATE_FLAG="weekly_gate_off"
# 세션 임계값 표식: 내용 "<epoch>\tuser_slash\t<내림차순 쉼표목록>" (예 10,5). 부재 = 기본 20·10. 코어가 읽는다.
_WEEKGATE_LEVELS="weekly_gate_levels"

# 자기 세션 logs/ 에 1줄 기록. logs/ 가 없으면 만든다(세션 폴더 자체는 만들지 않는다).
_weekgate_log() {  # $1=세션 폴더 $2=내용
  [[ -d "$1" ]] || return 0
  [[ -d "$1/logs" ]] || mkdir -p "$1/logs" 2>/dev/null || return 0
  local _ts
  printf -v _ts '%(%Y-%m-%dT%H:%M:%S%z)T' -1
  printf '%s %s\n' "$_ts" "$2" >> "$1/logs/weekly_gate_toggle.log" 2>/dev/null
  return 0
}

# 사용자 입력이 정확히 "/oweeksession on|off" 일 때만 플래그를 기록(off)·삭제(on)한다.
#   $1 = 자기 세션 폴더(_UPS_SDIR)
#   $2 = 프롬프트 원문 조각(JSON 이스케이프 형태, 앞 공백 제거·플러그인 접두사 정규화 뒤의 _p)
#   $3 = 원래 플러그인 접두사("" 또는 "harness:" 만 허용, 그 밖은 무동작)
# 완전 일치: 인자 뒤에는 공백·\n·\t·\r 이스케이프만 허용한다. "/oweeksession off 해줘" 등은 무동작.
weekgate_toggle_slash() {
  local _sd="$1" _p="$2" _pfx="$3" _act _rest _e _lv
  case "$_pfx" in ""|"harness:") ;; *) return 0 ;; esac
  [[ -n "$_sd" && -d "$_sd" ]] || return 0
  [[ "$_p" =~ ^/oweeksession[[:space:]]+(.*)$ ]] || return 0
  _rest="${BASH_REMATCH[1]}"
  # 꼬리의 공백·\n·\t·\r 이스케이프만 벗긴다(그 밖의 꼬리는 남아 아래 판정에서 무동작)
  while [[ -n "$_rest" ]]; do
    if [[ "$_rest" == *[[:space:]] ]]; then _rest="${_rest%?}"
    elif [[ "$_rest" == *\\n || "$_rest" == *\\t || "$_rest" == *\\r ]]; then _rest="${_rest%??}"
    else break
    fi
  done
  _lv=""
  case "$_rest" in
    on|off|default) _act="$_rest" ;;
    *)
      # 숫자 임계값: 1~99 정수(앞자리 0 금지) 1~5개, 중복 제거·내림차순
      local -a _tok=(); local _t
      read -ra _tok <<< "$_rest"
      [[ ${#_tok[@]} -ge 1 && ${#_tok[@]} -le 5 ]] || return 0
      for _t in "${_tok[@]}"; do [[ "$_t" =~ ^[1-9][0-9]?$ ]] || return 0; done
      _lv="$(printf '%s\n' "${_tok[@]}" | sort -rnu | paste -sd, 2>/dev/null)"
      [[ "$_lv" =~ ^[1-9][0-9]?(,[1-9][0-9]?){0,4}$ ]] || return 0
      _act="levels"
      ;;
  esac
  if [[ "$_act" == "levels" ]]; then
    printf -v _e '%(%s)T' -1
    if printf '%s\tuser_slash\t%s\n' "$_e" "$_lv" > "$_sd/$_WEEKGATE_LEVELS" 2>/dev/null; then
      declare -F _mirror_file >/dev/null 2>&1 && _mirror_file "$_sd/$_WEEKGATE_LEVELS"
      rm -f "$_sd/$_WEEKGATE_FLAG" 2>/dev/null
      declare -F _mirror_delete >/dev/null 2>&1 && _mirror_delete "$_sd/$_WEEKGATE_FLAG"
      _weekgate_log "$_sd" "levels=$_lv on source=user_slash pfx=${_pfx:-none}"
    else
      _weekgate_log "$_sd" "levels_fail source=user_slash pfx=${_pfx:-none}"
    fi
  elif [[ "$_act" == "default" ]]; then
    rm -f "$_sd/$_WEEKGATE_FLAG" "$_sd/$_WEEKGATE_LEVELS" 2>/dev/null
    if declare -F _mirror_delete >/dev/null 2>&1; then
      _mirror_delete "$_sd/$_WEEKGATE_FLAG"; _mirror_delete "$_sd/$_WEEKGATE_LEVELS"
    fi
    _weekgate_log "$_sd" "default source=user_slash pfx=${_pfx:-none}"
  elif [[ "$_act" == "off" ]]; then
    printf -v _e '%(%s)T' -1
    if printf '%s\tuser_slash\n' "$_e" > "$_sd/$_WEEKGATE_FLAG" 2>/dev/null; then
      declare -F _mirror_file >/dev/null 2>&1 && _mirror_file "$_sd/$_WEEKGATE_FLAG"
      _weekgate_log "$_sd" "off source=user_slash pfx=${_pfx:-none}"
    else
      _weekgate_log "$_sd" "off_fail source=user_slash pfx=${_pfx:-none}"
    fi
  else
    rm -f "$_sd/$_WEEKGATE_FLAG" 2>/dev/null
    declare -F _mirror_delete >/dev/null 2>&1 && _mirror_delete "$_sd/$_WEEKGATE_FLAG"
    _weekgate_log "$_sd" "on source=user_slash pfx=${_pfx:-none}"
  fi
  return 0
}

# 세션 시작 때 플래그를 지워 항상 on 으로 돌린다. source=compact 는 같은 대화 진행 중이라 유지한다.
#   $1 = 세션 UUID   $2 = SessionStart 입력의 source(startup|resume|clear|compact|빈값)
#   두 base(${CLAUDE_CONFIG_DIR}·$HOME/.claude)를 모두 본다. 폴더가 없으면 아무것도 만들지 않는다.
weekgate_reset_on_start() {
  local _u="$1" _src="$2" _b _d _f _seen=" "
  [[ "$_u" =~ ^[0-9A-Za-z-]+$ ]] || return 0
  [[ "$_src" == "compact" ]] && return 0
  for _b in "${CLAUDE_CONFIG_DIR:-}" "${HOME}/.claude"; do
    [[ -n "$_b" ]] || continue
    _d="${_b%/}/session-env/${_u}"
    [[ "$_seen" == *" $_d "* ]] && continue
    _seen+="$_d "
    for _f in "$_WEEKGATE_FLAG" "$_WEEKGATE_LEVELS"; do
      [[ -e "$_d/$_f" || -L "$_d/$_f" ]] || continue
      rm -f "$_d/$_f" 2>/dev/null
      _weekgate_log "$_d" "reset ${_f#weekly_gate_} source=session_start:${_src:-unknown}"
      [[ "$_f" == "$_WEEKGATE_FLAG" ]] && _weekgate_log "$_d" "on source=session_start:${_src:-unknown}"
    done
  done
  return 0
}
