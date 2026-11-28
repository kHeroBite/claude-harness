# 배포 일회 면제 표식을 사용자 슬래시 입력(/odeploywaiver <사유>)에서만 기록하는 hook 공용 함수
#
# 배경(2026-11-26, ADR-092 하네스 정본 전환 C3 M5): 배포 도구(harness_update.py deploy)는 바뀐 보호 파일의 고정 시험이 실패하면
#   그 배포를 보류한다. 보류를 한 번 넘길 근거는 사용자가 직접 입력한 면제뿐이다. 에이전트가 쓴 면제는 인정하지 않는다.
# 표식: <하네스 상태 폴더>/deploy/waiver.json. 상태 폴더는 lib/harness_paths.sh 의 hp_state_dir 가 정한다
#   (live 설치·release 는 <하네스 홈>/state, 그 밖의 트리(worktree·사본)는 <자기 hooks>/.state/state).
#   내용은 JSON 한 줄이다.
#   {"version":1,"kind":"deploy_waiver","created_at":<epoch>,"session_id":"<UUID>","conv_id":"<대화ID 또는 빈값>","reason":"<사유>","once":true}
#   소비자(배포 도구)는 한 번 쓰면 표식을 지운다(일회). 이 lib 는 덮어쓰기만 한다.
# 기록 주체: UserPromptSubmit 런처(_ups_require — 실제 사용자 입력·메인만)뿐이다. 팀원 메시지·시스템 알림·
#   cross-session 통지·PIPELINE_UUID 보유 프로세스는 그 앞에서 돌아간다.
#   에이전트의 파일 도구·셸 쓰기·언급은 write_guard F-HH-PROT 가 막는다.
# 계약: 항상 rc 0(fail-open — 기록 실패는 면제 없음과 같다). 해석 모듈을 못 읽거나 상태 폴더가 링크면 기록하지 않는다.
#   사유는 제어문자·JSON 이스케이프(\n·\t·\r)를 공백으로, 역슬래시·큰따옴표도 공백으로 바꾸고 앞뒤 공백을 자른 뒤
#   최소 10자(C.UTF-8 글자 수)·최대 500자다. 폴더는 0700, 표식은 0600 으로 만든다.
# 로그: <세션>/logs/deploy_waiver.log 1줄(record·short·no_session·no_state·fail).
# 결과: 전역 변수 _DWS_RESULT 에 사용자에게 보일 한 줄(면제 기록 — … / 기록 안 됨 — 사유)을 남긴다(D-58). UPS 런처가 화면에 낸다.
#   세션 폴더가 링크(실행기 프로필)면 hp_session_dir 이 허용 위치로 검증한 실경로와 같을 때만 받는다(D-58, D-57 과 같은 방식).

_DWS_MIN=10
_DWS_MAX=500

_dws_log() {  # $1=세션 폴더 $2=내용
  [[ -d "$1" ]] || return 0
  [[ -d "$1/logs" ]] || mkdir -p "$1/logs" 2>/dev/null || return 0
  local _ts
  printf -v _ts '%(%Y-%m-%dT%H:%M:%S%z)T' -1
  printf '%s %s\n' "$_ts" "$2" >> "$1/logs/deploy_waiver.log" 2>/dev/null
  return 0
}

# 사용자 입력이 "/odeploywaiver <사유>" 일 때만 배포 일회 면제 표식을 기록(덮어쓰기)한다.
#   $1 = 자기 세션 폴더(_UPS_SDIR)  $2 = 프롬프트 조각(_p, JSON 이스케이프 형태)  $3 = 원래 플러그인 접두사("" 또는 "harness:" 만 허용)
# 이름 뒤에는 공백이 와야 한다("/odeploywaiverx" 는 무동작).
dws_record_slash() {
  local LC_ALL=C.UTF-8
  local _sd="$1" _p="$2" _pfx="$3" _r _cv="" _sid _st="" _dir _f _tmp _e _lsid="" _lh="" _lrs="" _lrh=""
  _DWS_RESULT=""
  case "$_pfx" in ""|"harness:") ;; *) return 0 ;; esac
  [[ -n "$_sd" && -d "$_sd" ]] || return 0
  [[ "$_p" =~ ^/odeploywaiver([[:space:]]+(.*))?$ ]] || return 0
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
      _DWS_RESULT="기록 안 됨 — 세션 폴더 링크가 허용 위치(session-env·하네스 홈 work) 밖이다"
      return 0
    fi
  fi
  _r="${_r//\\n/ }"; _r="${_r//\\t/ }"; _r="${_r//\\r/ }"
  _r="${_r//[[:cntrl:]]/ }"
  _r="${_r//[\\\"]/ }"
  while [[ "$_r" == [[:space:]]* ]]; do _r="${_r:1}"; done
  while [[ "$_r" == *[[:space:]] ]]; do _r="${_r%?}"; done
  if (( ${#_r} < _DWS_MIN )); then
    _dws_log "$_sd" "short len=${#_r} min=${_DWS_MIN} pfx=${_pfx:-none}"
    _DWS_RESULT="기록 안 됨 — 사유가 ${_DWS_MIN}자 미만(${#_r}자)"
    return 0
  fi
  _r="${_r:0:_DWS_MAX}"
  _sid="${_sd%/}"; _sid="${_sid##*/}"
  if ! [[ "$_sid" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then
    _dws_log "$_sd" "no_session pfx=${_pfx:-none}"
    _DWS_RESULT="기록 안 됨 — 세션 폴더 이름이 UUID 가 아니다"
    return 0
  fi
  [[ -f "$_sd/conv_id" ]] && read -r _cv < "$_sd/conv_id" 2>/dev/null
  _cv="${_cv//[[:space:]]/}"
  [[ "$_cv" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || _cv=""
  declare -F hp_state_dir >/dev/null 2>&1 || { [ -f "${BASH_SOURCE[0]%/*}/harness_paths.sh" ] && . "${BASH_SOURCE[0]%/*}/harness_paths.sh" 2>/dev/null; }
  { declare -F hp_state_dir >/dev/null 2>&1 && hp_state_dir -v _st 2>/dev/null; } || _st=""
  if [[ "$_st" != /?* ]]; then
    _dws_log "$_sd" "no_state pfx=${_pfx:-none}"
    _DWS_RESULT="기록 안 됨 — 하네스 상태 폴더를 알 수 없다"
    return 0
  fi
  _dir="$_st/deploy"
  if [[ -L "$_st" || -L "$_dir" ]] || ! { declare -F hp_ensure >/dev/null 2>&1 && hp_ensure "$_dir" >/dev/null 2>&1; }; then
    _dws_log "$_sd" "fail reason=state_dir pfx=${_pfx:-none}"
    _DWS_RESULT="기록 안 됨 — 하네스 상태 폴더를 만들 수 없다"
    return 0
  fi
  _f="$_dir/waiver.json"
  if [[ -d "$_f" ]]; then
    _dws_log "$_sd" "fail reason=target_is_dir pfx=${_pfx:-none}"
    _DWS_RESULT="기록 안 됨 — 표식 자리가 폴더다"
    return 0
  fi
  [[ -L "$_f" ]] && rm -f "$_f" 2>/dev/null
  printf -v _e '%(%s)T' -1
  _tmp="$_dir/.waiver.json.$$"
  if ( umask 077 && printf '{"version":1,"kind":"deploy_waiver","created_at":%s,"session_id":"%s","conv_id":"%s","reason":"%s","once":true}\n' \
         "$_e" "$_sid" "$_cv" "$_r" > "$_tmp" ) 2>/dev/null && mv -f "$_tmp" "$_f" 2>/dev/null; then
    _dws_log "$_sd" "record sid=${_sid} conv=${_cv:-none} len=${#_r} pfx=${_pfx:-none} reason=${_r:0:80}"
    _DWS_RESULT="면제 기록 — 다음 하네스 배포 1회 고정 시험 게이트"
  else
    rm -f "$_tmp" 2>/dev/null
    _dws_log "$_sd" "fail reason=write pfx=${_pfx:-none}"
    _DWS_RESULT="기록 안 됨 — 표식 쓰기 실패"
  fi
  return 0
}
