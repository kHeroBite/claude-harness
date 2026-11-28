# CRUD 판정 저장소 DB 의존 실측의 사용자 면제 표식을 사용자 슬래시 입력(/ocrudwaiver <사유>)에서만 기록하는 hook 공용 함수
#
# 배경(2026-11-27, D-52 — xkxk.frameworks.ui 인계): CRUD 판정기(verify_crud_executed.py)의 저장소 DB 의존 실측(D-43)은
#   메서드 이름 기준 HTTP 변경 요청 호출(.DeleteAsync( 등)을 원격 API 쓰기로 본다. 서버 DB 가 없는 하위 프로젝트에서는
#   그 호출이 로컬 저장소 위임이어도 FOUND 로 남는다. 그 판단을 넘길 근거는 사용자가 직접 입력한 면제뿐이다.
# 표식: <하네스 상태 폴더>/crud_waiver/<키>.json. 상태 폴더는 lib/harness_paths.sh 의 hp_state_dir 가 정한다
#   (live 설치·release 는 <하네스 홈>/state, 그 밖의 트리(worktree·사본)는 <자기 hooks>/.state/state).
#   키 = sha256("<git 공통 폴더 실경로>\n<하위 프로젝트 상대 경로>") 앞 32자(같은 저장소의 worktree 들이 한 표식을 쓴다).
#   하위 프로젝트 = 세션 작업 폴더에서 git 최상위 직전까지 올라가며 자체 .claude 디렉터리를 가진 가장 가까운 폴더(ADR-086).
#   없으면 상대 경로는 빈 값(저장소 전체)이다. 내용은 JSON 한 줄이다.
#   {"version":1,"kind":"crud_waiver","created_at":<epoch>,"expires_at":<epoch>,"session_id":"<UUID>","conv_id":"<대화ID 또는 빈값>",
#    "name":"<저장소.하위>","repo":"<git 공통 폴더>","sub":"<하위 상대 경로>","root":"<하위 프로젝트 실경로>","reason":"<사유>",
#    "prompt_sha256":"<입력 원문 sha256>"}
#   판정기는 30일(2592000초) 안의 표식만 인정한다(expires_at 은 안내용이고 판정기는 자기 상수로 다시 잰다). 다시 입력하면 덮어쓴다.
# 기록 주체: UserPromptSubmit 런처(_ups_require — 실제 사용자 입력·메인만)뿐이다. 팀원 메시지·시스템 알림·
#   cross-session 통지·PIPELINE_UUID 보유 프로세스는 그 앞에서 돌아간다.
#   에이전트의 파일 도구·셸 쓰기·언급은 write_guard F-HH-PROT 가 막는다.
# 계약: 항상 rc 0(fail-open — 기록 실패는 면제 없음과 같다). 해석 모듈을 못 읽거나 상태 폴더가 링크면 기록하지 않는다.
#   사유는 제어문자·JSON 이스케이프(\n·\t·\r)·역슬래시·큰따옴표를 공백으로 바꾸고 앞뒤 공백을 자른 뒤
#   최소 10자(C.UTF-8 글자 수)·최대 500자다. 경로·이름에 큰따옴표·역슬래시·제어문자가 있으면 기록하지 않는다.
#   폴더는 0700, 표식은 0600 으로 만든다.
# 로그: <세션>/logs/crud_waiver.log 1줄(record·short·no_session·no_project·no_repo·no_state·fail).
# 결과: 전역 변수 _CWS_RESULT 에 사용자에게 보일 한 줄(면제 기록 — … / 기록 안 됨 — 사유)을 남긴다(D-57). UPS 런처가 화면에 낸다.
#   세션 폴더가 링크(실행기 프로필)면 hp_session_dir 이 허용 위치로 검증한 실경로와 같을 때만 받는다(D-57).

_CWS_MIN=10
_CWS_MAX=500
_CWS_AGE=2592000

_cws_log() {  # $1=세션 폴더 $2=내용
  [[ -d "$1" ]] || return 0
  [[ -d "$1/logs" ]] || mkdir -p "$1/logs" 2>/dev/null || return 0
  local _ts
  printf -v _ts '%(%Y-%m-%dT%H:%M:%S%z)T' -1
  printf '%s %s\n' "$_ts" "$2" >> "$1/logs/crud_waiver.log" 2>/dev/null
  return 0
}

# 사용자 입력이 "/ocrudwaiver <사유>" 일 때만 그 세션 프로젝트(하위 프로젝트)의 CRUD 판정 사용자 면제 표식을 기록(덮어쓰기)한다.
#   $1 = 자기 세션 폴더(_UPS_SDIR)  $2 = 프롬프트 조각(_p, JSON 이스케이프 형태)  $3 = 원래 플러그인 접두사("" 또는 "harness:" 만 허용)
#   $4 = hook 입력 JSON 원문(cwd·prompt 를 읽는다)
# 이름 뒤에는 공백이 와야 한다("/ocrudwaiverx" 는 무동작).
cws_record_slash() {
  local LC_ALL=C.UTF-8
  local _sd="$1" _p="$2" _pfx="$3" _in="$4" _r _cv="" _sid _st="" _dir _f _tmp _e _cwd="" _top="" _cm="" _d _sub="" _rel=""
  local _repo _name _ph="" _key="" _x _hsd="" _rs="" _rh=""
  _CWS_RESULT=""
  case "$_pfx" in ""|"harness:") ;; *) return 0 ;; esac
  [[ -n "$_sd" && -d "$_sd" ]] || return 0
  [[ "$_p" =~ ^/ocrudwaiver([[:space:]]+(.*))?$ ]] || return 0
  # [D-57 2026-11-27] 실행기(cc) 프로필 세션은 <CLAUDE_CONFIG_DIR>/session-env/<UUID> 가 <하네스 홈>/work/<실행기 ID>/env/<UUID> 로 가는 링크다.
  #   종전에는 링크면 로그도 없이 돌아가 표식이 조용히 빠졌다. 해석 모듈 hp_session_dir 이 허용 위치(session-env 실폴더·
  #   <하네스 홈>/work/<ID>/env)로 검증한 경로와 실경로가 같을 때만 받는다. 그 밖의 링크는 기록·로그 없이 끝낸다(안내 1줄만).
  _sid="${_sd%/}"; _sid="${_sid##*/}"
  if ! [[ "$_sid" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then
    [[ -L "${_sd%/}" ]] || _cws_log "$_sd" "no_session pfx=${_pfx:-none}"
    _CWS_RESULT="기록 안 됨 — 세션 폴더 이름이 UUID 가 아니다"
    return 0
  fi
  if [[ -L "${_sd%/}" ]]; then
    declare -F hp_session_dir >/dev/null 2>&1 || { [ -f "${BASH_SOURCE[0]%/*}/harness_paths.sh" ] && . "${BASH_SOURCE[0]%/*}/harness_paths.sh" 2>/dev/null; }
    { declare -F hp_session_dir >/dev/null 2>&1 && hp_session_dir -v _hsd "$_sid" 2>/dev/null; } || _hsd=""
    _rs=$(realpath -e -- "$_sd" 2>/dev/null) || _rs=""
    [[ -n "$_hsd" ]] && { _rh=$(realpath -e -- "$_hsd" 2>/dev/null) || _rh=""; }
    if [[ "$_rs" != /?* || "$_rh" != /?* || "$_rs" != "$_rh" || ! -d "$_rs" ]]; then
      _CWS_RESULT="기록 안 됨 — 세션 폴더 링크가 허용 위치(session-env·하네스 홈 work) 밖이다"
      return 0
    fi
  fi
  _r=""   # 위 UUID·링크 판정이 BASH_REMATCH 를 덮으므로 사유는 다시 잘라 낸다
  [[ "$_p" =~ ^/ocrudwaiver([[:space:]]+(.*))?$ ]] && _r="${BASH_REMATCH[2]}"
  _r="${_r//\\n/ }"; _r="${_r//\\t/ }"; _r="${_r//\\r/ }"
  _r="${_r//[[:cntrl:]]/ }"
  _r="${_r//[\\\"]/ }"
  while [[ "$_r" == [[:space:]]* ]]; do _r="${_r:1}"; done
  while [[ "$_r" == *[[:space:]] ]]; do _r="${_r%?}"; done
  if (( ${#_r} < _CWS_MIN )); then
    _cws_log "$_sd" "short len=${#_r} min=${_CWS_MIN} pfx=${_pfx:-none}"
    _CWS_RESULT="기록 안 됨 — 사유가 ${_CWS_MIN}자 미만(${#_r}자)"
    return 0
  fi
  _r="${_r:0:_CWS_MAX}"
  [[ -f "$_sd/conv_id" ]] && read -r _cv < "$_sd/conv_id" 2>/dev/null
  _cv="${_cv//[[:space:]]/}"
  [[ "$_cv" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || _cv=""
  # 세션 작업 폴더: hook 입력 cwd → CLAUDE_PROJECT_DIR → PWD
  _cwd=$(printf '%s' "$_in" | timeout 3 jq -r '.cwd // empty' 2>/dev/null)
  [[ "$_cwd" == /* ]] || _cwd="${CLAUDE_PROJECT_DIR:-}"
  [[ "$_cwd" == /* ]] || _cwd="$PWD"
  _cwd=$(realpath -e -- "$_cwd" 2>/dev/null) || _cwd=""
  if [[ "$_cwd" != /?* || ! -d "$_cwd" ]]; then
    _cws_log "$_sd" "no_project pfx=${_pfx:-none}"
    _CWS_RESULT="기록 안 됨 — 작업 폴더를 알 수 없다"
    return 0
  fi
  _top=$(timeout 5 git --no-optional-locks -C "$_cwd" rev-parse --show-toplevel 2>/dev/null) && _top=$(realpath -e -- "$_top" 2>/dev/null) || _top=""
  _cm=$(timeout 5 git --no-optional-locks -C "$_cwd" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) && _cm=$(realpath -e -- "$_cm" 2>/dev/null) || _cm=""
  if [[ "$_top" != /?* || "$_cm" != /?* ]] || [[ "$_cwd" != "$_top" && "$_cwd" != "$_top"/* ]]; then
    _cws_log "$_sd" "no_repo cwd=${_cwd} pfx=${_pfx:-none}"
    _CWS_RESULT="기록 안 됨 — 작업 폴더가 git 저장소가 아니다(${_cwd})"
    return 0
  fi
  _d="$_cwd"
  while [[ "$_d" != "$_top" && "$_d" == "$_top"/* ]]; do
    if [[ -d "$_d/.claude" ]]; then _sub="$_d"; break; fi
    _d="${_d%/*}"
  done
  [[ -n "$_sub" ]] && _rel="${_sub#"$_top"/}"
  _repo="$_cm"; [[ "${_repo##*/}" == ".git" ]] && _repo="${_repo%/*}"; _repo="${_repo##*/}"
  _name="$_repo"; [[ -n "$_sub" ]] && _name="${_repo}.${_sub##*/}"
  for _x in "$_cm" "$_rel" "${_sub:-$_top}" "$_name"; do
    if [[ "$_x" == *[\"\\]* || "$_x" == *[[:cntrl:]]* ]]; then
      _cws_log "$_sd" "fail reason=path_chars pfx=${_pfx:-none}"
      _CWS_RESULT="기록 안 됨 — 경로에 쓸 수 없는 글자가 있다"
      return 0
    fi
  done
  _ph=$(printf '%s' "$_in" | timeout 3 jq -j '.prompt // empty' 2>/dev/null | sha256sum 2>/dev/null) || _ph=""
  _ph="${_ph%% *}"
  _key=$(printf '%s\n%s' "$_cm" "$_rel" | sha256sum 2>/dev/null) || _key=""
  _key="${_key:0:32}"
  if ! [[ "$_ph" =~ ^[0-9a-f]{64}$ && "$_key" =~ ^[0-9a-f]{32}$ ]]; then
    _cws_log "$_sd" "fail reason=hash pfx=${_pfx:-none}"
    _CWS_RESULT="기록 안 됨 — 해시 계산 실패"
    return 0
  fi
  declare -F hp_state_dir >/dev/null 2>&1 || { [ -f "${BASH_SOURCE[0]%/*}/harness_paths.sh" ] && . "${BASH_SOURCE[0]%/*}/harness_paths.sh" 2>/dev/null; }
  { declare -F hp_state_dir >/dev/null 2>&1 && hp_state_dir -v _st 2>/dev/null; } || _st=""
  if [[ "$_st" != /?* ]]; then
    _cws_log "$_sd" "no_state pfx=${_pfx:-none}"
    _CWS_RESULT="기록 안 됨 — 하네스 상태 폴더를 알 수 없다"
    return 0
  fi
  _dir="$_st/crud_waiver"
  if [[ -L "$_st" || -L "$_dir" ]] || ! { declare -F hp_ensure >/dev/null 2>&1 && hp_ensure "$_dir" >/dev/null 2>&1; }; then
    _cws_log "$_sd" "fail reason=state_dir pfx=${_pfx:-none}"
    _CWS_RESULT="기록 안 됨 — 하네스 상태 폴더를 만들 수 없다"
    return 0
  fi
  _f="$_dir/${_key}.json"
  if [[ -d "$_f" ]]; then
    _cws_log "$_sd" "fail reason=target_is_dir pfx=${_pfx:-none}"
    _CWS_RESULT="기록 안 됨 — 표식 자리가 폴더다"
    return 0
  fi
  [[ -L "$_f" ]] && rm -f "$_f" 2>/dev/null
  printf -v _e '%(%s)T' -1
  _tmp="$_dir/.${_key}.json.$$"
  if ( umask 077 && printf '{"version":1,"kind":"crud_waiver","created_at":%s,"expires_at":%s,"session_id":"%s","conv_id":"%s","name":"%s","repo":"%s","sub":"%s","root":"%s","reason":"%s","prompt_sha256":"%s"}\n' \
         "$_e" "$((_e + _CWS_AGE))" "$_sid" "$_cv" "$_name" "$_cm" "$_rel" "${_sub:-$_top}" "$_r" "$_ph" > "$_tmp" ) 2>/dev/null && mv -f "$_tmp" "$_f" 2>/dev/null; then
    _cws_log "$_sd" "record sid=${_sid} conv=${_cv:-none} name=${_name} sub=${_rel:-(repo)} len=${#_r} pfx=${_pfx:-none} reason=${_r:0:80}"
    _CWS_RESULT="면제 기록 — ${_name}(${_rel:-저장소 전체}) 30일 유효"
  else
    rm -f "$_tmp" 2>/dev/null
    _cws_log "$_sd" "fail reason=write pfx=${_pfx:-none}"
    _CWS_RESULT="기록 안 됨 — 표식 쓰기 실패"
  fi
  return 0
}
