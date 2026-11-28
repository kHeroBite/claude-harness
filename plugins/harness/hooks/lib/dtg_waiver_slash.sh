#!/bin/bash
# 배포 시험 게이트 사용자 면제 표식을 사용자 슬래시 입력(/odtgwaiver <사유>)에서만 기록하는 hook 공용 함수
#
# 배경(2026-11-18, ADR-074): 배포 시험 게이트(PreToolUse_done_gate.sh 4-7)와 qa_tier.json skip_requires_user_waiver
#   SKIPPED 판정은 "사용자가 직접 결정한 면제" 만 통과시킨다. 에이전트가 쓴 면제는 인정하지 않는다.
# 표식: <session-env>/<UUID>/deploy_test_waiver  내용 "<epoch>\t<대화ID>\t<pipeline_start_time>\t<사유>\n" 한 줄.
#   대화ID·pst 가 현재 사이클과 같을 때만 유효하다(소비자: lib/deploy_test_gate.py, lib/qa_tier_check.sh).
# 기록 주체: UserPromptSubmit 런처(_ups_require — 실제 사용자 입력·메인만)뿐이다. 팀원 메시지·시스템 알림·
#   cross-session 통지·PIPELINE_UUID 보유 프로세스는 그 앞에서 돌아간다.
#   에이전트의 파일 도구·셸 쓰기·언급은 write_guard F-ASKQ-PROT 가, session_state key 쓰기는 done_gate 가 막는다.
# 계약: 항상 rc 0(fail-open — 기록 실패는 면제 없음과 같다). 자기 세션 폴더만 쓴다(세션 격리 (a)).
#   폴더를 새로 만들지 않는다(logs/ 제외). 사유는 제어문자·JSON 이스케이프(\n·\t·\r)를 공백으로 바꾸고
#   앞뒤 공백을 자른 뒤 최소 10자(C.UTF-8 글자 수)·최대 500자다. 대화ID·pst 형식이 틀리면 기록하지 않는다.
# 로그: <세션>/logs/dtg_waiver.log 1줄(record·short·no_cycle·fail).
# 결과: 전역 변수 _DTGW_RESULT 에 사용자에게 보일 한 줄(면제 기록 — … / 기록 안 됨 — 사유)을 남긴다(D-58). UPS 런처가 화면에 낸다.
#   세션 폴더가 링크(실행기 프로필)면 hp_session_dir 이 허용 위치로 검증한 실경로와 같을 때만 받는다(D-58, D-57 과 같은 방식).

_DTGW_FLAG="deploy_test_waiver"
_DTGW_MIN=10
_DTGW_MAX=500

# 자기 세션 logs/ 에 1줄 기록. logs/ 가 없으면 만든다(세션 폴더 자체는 만들지 않는다).
_dtgw_log() {  # $1=세션 폴더 $2=내용
  [[ -d "$1" ]] || return 0
  [[ -d "$1/logs" ]] || mkdir -p "$1/logs" 2>/dev/null || return 0
  local _ts
  printf -v _ts '%(%Y-%m-%dT%H:%M:%S%z)T' -1
  printf '%s %s\n' "$_ts" "$2" >> "$1/logs/dtg_waiver.log" 2>/dev/null
  return 0
}

# 사용자 입력이 "/odtgwaiver <사유>" 일 때만 면제 표식을 기록(덮어쓰기)한다.
#   $1 = 자기 세션 폴더(_UPS_SDIR)
#   $2 = 프롬프트 원문 조각(JSON 이스케이프 형태, 앞 공백 제거·플러그인 접두사 정규화 뒤의 _p)
#   $3 = 원래 플러그인 접두사("" 또는 "harness:" 만 허용, 그 밖은 무동작)
# 이름 뒤에는 공백이 와야 한다("/odtgwaiverx"·"/odtgwaiver\n…" 은 무동작).
dtgw_record_slash() {
  local LC_ALL=C.UTF-8
  local _sd="$1" _p="$2" _pfx="$3" _r _cv="" _ps="" _e _tmp _lsid="" _lh="" _lrs="" _lrh=""
  _DTGW_RESULT=""
  case "$_pfx" in ""|"harness:") ;; *) return 0 ;; esac
  [[ -n "$_sd" && -d "$_sd" ]] || return 0
  [[ "$_p" =~ ^/odtgwaiver([[:space:]]+(.*))?$ ]] || return 0
  _r="${BASH_REMATCH[2]}"
  # [D-58 2026-11-27] 실행기(cc) 프로필 세션은 세션 폴더가 <하네스 홈>/work/<ID>/env/<UUID> 링크다. 종전에는 링크면 로그도 없이 돌아갔다.
  #   D-57(/ocrudwaiver)과 같이 해석 모듈 hp_session_dir 이 허용 위치로 검증한 경로와 실경로가 같을 때만 받는다. 그 밖의 링크는 기록·로그 없이 끝낸다.
  if [[ -L "${_sd%/}" ]]; then
    _lsid="${_sd%/}"; _lsid="${_lsid##*/}"
    declare -F hp_session_dir >/dev/null 2>&1 || { [ -f "${BASH_SOURCE[0]%/*}/harness_paths.sh" ] && . "${BASH_SOURCE[0]%/*}/harness_paths.sh" 2>/dev/null; }
    { declare -F hp_session_dir >/dev/null 2>&1 && hp_session_dir -v _lh "$_lsid" 2>/dev/null; } || _lh=""
    _lrs=$(realpath -e -- "$_sd" 2>/dev/null) || _lrs=""
    [[ -n "$_lh" ]] && { _lrh=$(realpath -e -- "$_lh" 2>/dev/null) || _lrh=""; }
    if [[ "$_lrs" != /?* || "$_lrh" != /?* || "$_lrs" != "$_lrh" || ! -d "$_lrs" ]]; then
      _DTGW_RESULT="기록 안 됨 — 세션 폴더 링크가 허용 위치(session-env·하네스 홈 work) 밖이다"
      return 0
    fi
  fi
  # JSON 이스케이프 \n·\t·\r 와 제어문자를 공백으로, 잘린 따옴표 꼬리(\)는 버린다
  _r="${_r//\\n/ }"; _r="${_r//\\t/ }"; _r="${_r//\\r/ }"
  _r="${_r//[[:cntrl:]]/ }"
  [[ "$_r" == *\\ ]] && _r="${_r%\\}"
  while [[ "$_r" == [[:space:]]* ]]; do _r="${_r:1}"; done
  while [[ "$_r" == *[[:space:]] ]]; do _r="${_r%?}"; done
  if (( ${#_r} < _DTGW_MIN )); then
    _dtgw_log "$_sd" "short len=${#_r} min=${_DTGW_MIN} pfx=${_pfx:-none}"
    _DTGW_RESULT="기록 안 됨 — 사유가 ${_DTGW_MIN}자 미만(${#_r}자)"
    return 0
  fi
  _r="${_r:0:_DTGW_MAX}"
  [[ -f "$_sd/conv_id" ]] && read -r _cv < "$_sd/conv_id" 2>/dev/null
  [[ -f "$_sd/pipeline_start_time" ]] && read -r _ps < "$_sd/pipeline_start_time" 2>/dev/null
  _cv="${_cv//[[:space:]]/}"; _ps="${_ps//[[:space:]]/}"
  if ! [[ "$_cv" =~ ^[A-Za-z0-9_.-]{1,64}$ && "$_ps" =~ ^[0-9]{9,11}$ ]]; then
    _dtgw_log "$_sd" "no_cycle conv_ok=$([[ "$_cv" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] && echo 1 || echo 0) pst_ok=$([[ "$_ps" =~ ^[0-9]{9,11}$ ]] && echo 1 || echo 0) pfx=${_pfx:-none}"
    _DTGW_RESULT="기록 안 됨 — 진행 중인 사이클(대화ID·시작 시각)이 없다"
    return 0
  fi
  if [[ -d "$_sd/$_DTGW_FLAG" ]]; then
    _dtgw_log "$_sd" "fail reason=target_is_dir pfx=${_pfx:-none}"
    _DTGW_RESULT="기록 안 됨 — 표식 자리가 폴더다"
    return 0
  fi
  [[ -L "$_sd/$_DTGW_FLAG" ]] && rm -f "$_sd/$_DTGW_FLAG" 2>/dev/null
  printf -v _e '%(%s)T' -1
  _tmp="$_sd/.${_DTGW_FLAG}.$$"
  if printf '%s\t%s\t%s\t%s\n' "$_e" "$_cv" "$_ps" "$_r" > "$_tmp" 2>/dev/null && mv -f "$_tmp" "$_sd/$_DTGW_FLAG" 2>/dev/null; then
    declare -F _mirror_file >/dev/null 2>&1 && _mirror_file "$_sd/$_DTGW_FLAG"
    _dtgw_log "$_sd" "record conv=${_cv} pst=${_ps} len=${#_r} pfx=${_pfx:-none} reason=${_r:0:80}"
    _DTGW_RESULT="면제 기록 — 이번 사이클(대화 ${_cv}) 배포 시험 게이트·QA SKIPPED"
  else
    rm -f "$_tmp" 2>/dev/null
    _dtgw_log "$_sd" "fail reason=write pfx=${_pfx:-none}"
    _DTGW_RESULT="기록 안 됨 — 표식 쓰기 실패"
  fi
  return 0
}
