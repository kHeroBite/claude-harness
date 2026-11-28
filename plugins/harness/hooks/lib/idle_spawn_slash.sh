#!/bin/bash
# IDLE 메인 Agent spawn 가드(F-IDLE-SPAWN)의 사용자 슬래시 표식을 기록·판독하는 hook 공용 함수
#
# 배경(2026-11-25, conv_179553328059): 메인이 파이프라인 밖(IDLE 등)에서 에이전트를 띄우지 못하게 막되, 사용자가 직접 입력한
#   팀원 위임 슬래시(/oqa·/osonnet·/oteam·/odebate 등)와 반복 작업 입력(/oroof)은 그 턴에 한해 통과시킨다.
# 표식: <session-env>/<UUID>/idle_spawn_slash  내용 "<스킬명>\t<epoch>\n" 한 줄(일반 파일, 심볼릭 링크 불가).
# 기록 주체: UserPromptSubmit 런처(_ups_require — 실제 사용자 입력·메인만)뿐이다. 팀원 메시지·시스템 알림·cross-session 통지·
#   PIPELINE_UUID 보유 프로세스는 그 앞에서 돌아간다. 에이전트의 파일 도구·셸 쓰기·언급은 write_guard F-ASKQ-PROT 가 막는다.
# 허용 목록 단일 출처: 같은 폴더의 idle_spawn_skills.json(스킬별 name_prefixes·keep_while_entry_tier).
# 계약: iss_record 는 항상 rc 0(fail-open — 기록 실패는 표식 없음과 같고 가드는 차단 쪽이다). 자기 세션 폴더만 쓴다(세션 격리 (a)).
#   iss_valid·iss_name_ok·iss_keep_ok 는 판정이 참이면 rc 0, 아니면 rc 1 이다.
# 로그: <세션>/logs/idle_spawn_guard.log 에 record·keep·clear 1줄씩(기록 실패는 조용히 무시).

_ISS_JSON="${BASH_SOURCE[0]%/*}/idle_spawn_skills.json"
_ISS_TTL=21600   # 표식 유효 시간(초) — 다단계 위임 유지 상한과 같다(6시간)

_iss_log() {  # $1=세션 폴더 $2=내용
  [[ -d "$1" ]] || return 0
  [[ -d "$1/logs" ]] || mkdir -p "$1/logs" 2>/dev/null || return 0
  local _ts
  printf -v _ts '%(%Y-%m-%dT%H:%M:%S%z)T' -1
  printf '%s|ISS_%s\n' "$_ts" "$2" >> "$1/logs/idle_spawn_guard.log" 2>/dev/null
  return 0
}

# 스킬명이 허용 목록에 있으면 rc 0
_iss_skill_known() {  # $1=스킬명
  [[ "$1" =~ ^[A-Za-z0-9_-]+$ ]] || return 1
  [[ -f "$_ISS_JSON" ]] || return 1
  jq -e --arg s "$1" '.skills | has($s)' "$_ISS_JSON" >/dev/null 2>&1
}

# 표식을 원자적으로 쓴다(tmp → mv). 대상이 디렉터리면 쓰지 않는다.
_iss_write() {  # $1=세션 폴더 $2=스킬명
  local _f="$1/idle_spawn_slash" _now _tmp="$1/.idle_spawn_slash.tmp.$$"
  [[ -d "$_f" && ! -L "$_f" ]] && return 0
  printf -v _now '%(%s)T' -1
  if printf '%s\t%s\n' "$2" "$_now" > "$_tmp" 2>/dev/null; then
    mv -f -- "$_tmp" "$_f" 2>/dev/null || rm -f -- "$_tmp" 2>/dev/null
  else
    rm -f -- "$_tmp" 2>/dev/null
  fi
  return 0
}

_iss_clear() {  # $1=세션 폴더
  local _f="$1/idle_spawn_slash"
  [[ -e "$_f" || -L "$_f" ]] || return 0
  [[ -d "$_f" && ! -L "$_f" ]] && return 0
  rm -f -- "$_f" 2>/dev/null
  return 0
}

# 표식이 유효하면 스킬명을 stdout 으로 내고 rc 0. 일반 파일·링크 아님·허용 목록 안·epoch 형식·6시간 이내여야 한다.
iss_valid() {  # $1=세션 폴더
  local _f="$1/idle_spawn_slash" _s="" _t="" _x="" _now
  [[ -f "$_f" && ! -L "$_f" ]] || return 1
  IFS=$'\t' read -r _s _t _x < "$_f" 2>/dev/null || [[ -n "$_s" ]] || return 1
  [[ "$_t" =~ ^[0-9]{9,11}$ ]] || return 1
  _iss_skill_known "$_s" || return 1
  printf -v _now '%(%s)T' -1
  _t=$((10#$_t))
  (( _now - _t <= _ISS_TTL && _t - _now <= 60 )) || return 1
  printf '%s' "$_s"
  return 0
}

# name 이 그 스킬의 허용 이름 접두사로 시작하면 rc 0(빈 접두사 "" 는 모든 이름 허용 — oteam)
iss_name_ok() {  # $1=스킬명 $2=팀원 이름
  local _p _n="$2"
  [[ -n "$_n" && -f "$_ISS_JSON" ]] || return 1
  while IFS= read -r _p; do
    [[ "$_n" == "$_p"* ]] && return 0
  done < <(jq -r --arg s "$1" '.skills[$s].name_prefixes[]?' "$_ISS_JSON" 2>/dev/null)
  return 1
}

# 차단 문구에 보여 줄 허용 접두사 목록(쉼표 구분). 빈 접두사는 "(모든 이름)" 으로 표시한다.
iss_prefix_hint() {  # $1=스킬명
  jq -r --arg s "$1" '.skills[$s].name_prefixes // [] | map(if . == "" then "(모든 이름)" else . end) | join(", ")' "$_ISS_JSON" 2>/dev/null
}

# 허용 목록의 모든 스킬명(쉼표 구분) — 차단 문구용
iss_skill_list() {
  jq -r '.skills | keys | map("/" + .) | join(" ")' "$_ISS_JSON" 2>/dev/null
}

# N2 유지 조건: 표식이 유효하고 keep_while_entry_tier=true 이며, 자기 세션 entry_tier 가 링크 아닌 일반 파일이고 내용이 OK 이면 rc 0.
#   표식 나이 6시간 이내는 iss_valid 가 이미 본다. 하나라도 거짓이거나 판독 실패면 rc 1(지움 쪽 — fail-safe).
iss_keep_ok() {  # $1=세션 폴더
  local _sd="$1" _s _e="$1/entry_tier" _v=""
  _s=$(iss_valid "$_sd") || return 1
  jq -e --arg s "$_s" '.skills[$s].keep_while_entry_tier == true' "$_ISS_JSON" >/dev/null 2>&1 || return 1
  [[ -f "$_e" && ! -L "$_e" ]] || return 1
  IFS= read -r _v < "$_e" 2>/dev/null || [[ -n "$_v" ]] || return 1
  _v="${_v//[[:space:]]/}"
  [[ "$_v" == "OK" ]]
}

# UPS 런처가 실제 사용자 입력마다 1회 부른다.
#   $1=자기 세션 폴더(_UPS_SDIR)  $2=정규화된 프롬프트(앞 공백 제거·플러그인 접두사 제거 뒤의 _p, JSON 이스케이프 형태)
#   $3=반복 작업 감지 0|1(슬래시가 아닌 자유 문장에만 의미)  $4=턴 중 입력 0|1(turn_tool_at 이 turn_stop_at 보다 새로움)
# 표식 상태 표
#   허용 목록 슬래시          → 새로 씀(턴 시작·턴 중 모두 덮어씀)
#   /oroof 또는 반복 감지 자유 문장 → oroof 로 씀
#   그 밖 슬래시              → 턴 시작이면 지움, 턴 중이면 유지
#   일반 문장                 → 턴 중이면 유지, 턴 시작이면 iss_keep_ok(N2)일 때만 유지하고 아니면 지움
iss_record() {
  local _sd="$1" _p="$2" _rep="${3:-0}" _mid="${4:-0}" _first=""
  [[ -n "$_sd" && -d "$_sd" && ! -L "$_sd" ]] || return 0
  if [[ "$_p" == /* ]]; then
    [[ "$_p" =~ ^/([A-Za-z0-9_-]+)([[:space:]]|\\|$) ]] && _first="${BASH_REMATCH[1]}"
    if [[ -n "$_first" ]] && _iss_skill_known "$_first"; then
      _iss_write "$_sd" "$_first"
      _iss_log "$_sd" "record skill=$_first mid=$_mid"
    elif [[ "$_mid" == "1" ]]; then
      _iss_log "$_sd" "keep reason=slash_midturn first=${_first:-none}"
    else
      _iss_clear "$_sd"
      _iss_log "$_sd" "clear reason=other_slash first=${_first:-none}"
    fi
    return 0
  fi
  if [[ "$_rep" == "1" ]]; then
    _iss_write "$_sd" oroof
    _iss_log "$_sd" "record skill=oroof reason=repeat mid=$_mid"
  elif [[ "$_mid" == "1" ]]; then
    _iss_log "$_sd" "keep reason=freetext_midturn"
  elif iss_keep_ok "$_sd"; then
    _iss_log "$_sd" "keep reason=entry_tier_ok"
  else
    _iss_clear "$_sd"
    _iss_log "$_sd" "clear reason=freetext"
  fi
  return 0
}
