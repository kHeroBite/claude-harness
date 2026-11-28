# 하네스 경로를 한 곳에서 해석하는 모듈(B1 bash 판) — release·dev·legacy 3모드, 핵심 함수 fork 0
# shellcheck shell=bash
#
# source 하면 함수만 정의한다(부수효과 0). 첫 함수 호출 때 문맥을 한 번 정한다(fork 0, cd -P 사용).
# 모드 판정과 경로 공식은 harness_paths.py 와 같다(동치 시험 test_harness_paths.sh).
#   release : 자기 실 hooks 위치 위로 .harness_root 표식이 있고 그 폴더의 부모 이름이 releases
#             → 홈 = 표식 판 트리의 두 단계 위(그 밖 조상의 표식은 무시)
#   dev     : hp_init --home <절대경로> 를 줬을 때만
#   legacy  : 그 밖 전부(self-relative). 자기 hooks 기준으로 지금 경로와 같은 값을 낸다
# 환경변수 oh_home·HARNESS_HOME 은 쓰지 않는다.
#
# 호출 꼴: 모든 hp_ 함수는 첫 인자로 '-v <변수>' 를 받으면 값을 그 변수에 넣고(printf -v, 서브셸 없음),
# 없으면 stdout 에 한 줄로 낸다. 실패하면 rc≠0 이고 값은 비운다.
#   스위치 판독 폴백 꼴: hp_switch_file -v _sw <이름> <기준> 2>/dev/null || _sw=<기존 리터럴 식>
#   기준: self | self:<폴더> | home | config | env:<변수>[:<대체 기준>]
# 주의: 호출자 변수 이름은 __hp_ 로 시작하면 안 된다(내부 지역 변수와 겹친다).

# 내부 캐시 변수는 환경에서 물려받지 않는다(외부 주입 무시). 이 줄이 source 의 유일한 상태 변경이다.
unset _HP_INIT _HP_MODE _HP_HOME _HP_SELF _HP_ROOT _HP_EH _HP_LIVE _HP_HOME_ARG _HP_SELF_ARG _HP_UUID

_hp_emit() {
  if [ -n "$1" ]; then printf -v "$1" '%s' "$2"; else printf '%s\n' "$2"; fi
}

_hp_fail() {
  [ -n "${1:-}" ] && printf -v "$1" '%s' ''
  [ -n "${2:-}" ] && printf 'harness_paths: %s\n' "$2" >&2
  return 1
}

# $1 폴더 → __hp_r 에 실경로. 현재 폴더·OLDPWD 는 되돌린다.
_hp_realdir() {
  local __hp_o=$PWD __hp_oo=${OLDPWD-}
  __hp_r=
  [ -d "$1" ] || return 1
  if [ -d "$__hp_o" ]; then
    CDPATH='' builtin cd -P -- "$1" 2>/dev/null || return 1
    __hp_r=$PWD
    builtin cd -- "$__hp_o" 2>/dev/null
    OLDPWD=$__hp_oo
  else
    __hp_r=$(readlink -f -- "$1") || return 1
  fi
  return 0
}

_hp_trim_ptr() {
  # $1 파일 → __hp_r 에 첫 줄(앞뒤 공백 제거, 절대경로, 끝 / 제거). 없으면 빈 값.
  local __hp_l=
  __hp_r=
  [ -f "$1" ] || return 1
  IFS= read -r __hp_l < "$1" || [ -n "$__hp_l" ] || return 1
  __hp_l=${__hp_l#"${__hp_l%%[![:space:]]*}"}
  __hp_l=${__hp_l%"${__hp_l##*[![:space:]]}"}
  case $__hp_l in /*) ;; *) return 1 ;; esac
  while [ "${#__hp_l}" -gt 1 ] && [ "${__hp_l%/}" != "$__hp_l" ]; do __hp_l=${__hp_l%/}; done
  __hp_r=$__hp_l
  return 0
}

_hp_name_ok() {
  [[ $1 =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]
}

hp_init() {
  _HP_HOME_ARG=; _HP_SELF_ARG=; _HP_UUID=; _HP_INIT=
  while [ $# -gt 0 ]; do
    case $1 in
      --home|--self|--uuid)
        [ $# -ge 2 ] || return 2
        case $1 in
          --home) _HP_HOME_ARG=$2 ;;
          --self) _HP_SELF_ARG=$2 ;;
          --uuid) _HP_UUID=$2 ;;
        esac
        shift 2 ;;
      *) return 2 ;;
    esac
  done
  _hp_ctx
}

_hp_ctx() {
  [ -n "${_HP_INIT:-}" ] && return 0
  local __hp_s __hp_d __hp_eh __hp_p
  if [ -n "${_HP_SELF_ARG:-}" ]; then
    __hp_s=$_HP_SELF_ARG
    if [ -f "$__hp_s" ]; then
      case $__hp_s in */*) __hp_s=${__hp_s%/*} ;; *) __hp_s=. ;; esac
      [ "${__hp_s##*/}" = lib ] && __hp_s=$__hp_s/..
    fi
  else
    __hp_s=${BASH_SOURCE[0]}
    case $__hp_s in */*) __hp_s=${__hp_s%/*} ;; *) __hp_s=. ;; esac
    __hp_s=$__hp_s/..
  fi
  _hp_realdir "$__hp_s" || { printf 'harness_paths: 자기 위치를 풀 수 없다\n' >&2; return 1; }
  _HP_SELF=$__hp_r
  __hp_eh=${HOME-}
  case $__hp_eh in /*) while [ "${#__hp_eh}" -gt 1 ] && [ "${__hp_eh%/}" != "$__hp_eh" ]; do __hp_eh=${__hp_eh%/}; done ;; *) __hp_eh= ;; esac
  _HP_EH=$__hp_eh
  _HP_LIVE=0
  # 표식 찾기(위로). 표식 폴더의 부모 이름이 releases 일 때만 판 트리로 인정한다.
  __hp_d=$_HP_SELF
  _HP_ROOT=
  while :; do
    if [ -n "$__hp_d" ] && [ -e "$__hp_d/.harness_root" ]; then
      __hp_p=${__hp_d%/*}
      if [ "${__hp_p##*/}" = releases ]; then _HP_ROOT=$__hp_d; break; fi
    fi
    [ -z "$__hp_d" ] && break
    __hp_d=${__hp_d%/*}
  done
  if [ -n "$_HP_ROOT" ]; then
    _HP_MODE=release
    __hp_d=${_HP_ROOT%/*}; __hp_d=${__hp_d%/*}
    _HP_HOME=${__hp_d:-/}
  elif [ -n "${_HP_HOME_ARG:-}" ]; then
    case $_HP_HOME_ARG in /*) ;; *) printf 'harness_paths: --home 은 절대경로여야 한다\n' >&2; return 1 ;; esac
    _HP_MODE=dev
    __hp_d=$_HP_HOME_ARG
    while [ "${#__hp_d}" -gt 1 ] && [ "${__hp_d%/}" != "$__hp_d" ]; do __hp_d=${__hp_d%/}; done
    _HP_HOME=$__hp_d
  else
    _HP_MODE=legacy
    if [ -n "$_HP_EH" ] && [ -d "$_HP_EH/.claude/hooks" ] && _hp_realdir "$_HP_EH/.claude/hooks" && [ "$__hp_r" = "$_HP_SELF" ]; then
      _HP_LIVE=1
      if _hp_trim_ptr "$_HP_EH/.config/claude-harness/harness_home"; then
        _HP_HOME=$__hp_r
      else
        _HP_HOME=$_HP_EH/.harness
      fi
    else
      _HP_HOME=$_HP_SELF/.state
    fi
  fi
  _HP_INIT=1
  return 0
}

# 공통 머리: -v 처리 후 문맥. 사용: local __hp_v=; __hp_v_parse "$@"
hp_mode() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  _hp_emit "$__hp_v" "$_HP_MODE"
}

hp_harness_home() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  _hp_emit "$__hp_v" "$_HP_HOME"
}

# 짧은 별칭(계획서 표기 hp_home)
hp_home() { hp_harness_home "$@"; }

hp_state_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  _hp_emit "$__hp_v" "$_HP_HOME/state"
}

hp_logs_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  local __hp_k=${1-hooks}
  if [ "$_HP_MODE" = legacy ]; then
    _hp_emit "$__hp_v" "$_HP_SELF/logs"
  elif [ -z "$__hp_k" ] || [ "$__hp_k" = hooks ]; then
    _hp_emit "$__hp_v" "$_HP_HOME/logs"
  else
    _hp_name_ok "$__hp_k" || { _hp_fail "$__hp_v" "이름이 올바르지 않다: $__hp_k"; return 1; }
    _hp_emit "$__hp_v" "$_HP_HOME/logs/$__hp_k"
  fi
}

hp_backup_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  local __hp_k=${1-} __hp_b=$_HP_HOME
  [ "$_HP_MODE" = legacy ] && __hp_b=$_HP_SELF
  if [ -z "$__hp_k" ]; then
    _hp_emit "$__hp_v" "$__hp_b/backup"
  else
    _hp_name_ok "$__hp_k" || { _hp_fail "$__hp_v" "이름이 올바르지 않다: $__hp_k"; return 1; }
    _hp_emit "$__hp_v" "$__hp_b/backup/$__hp_k"
  fi
}

hp_cache_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  _hp_emit "$__hp_v" "$_HP_HOME/cache"
}

hp_shared_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  _hp_emit "$__hp_v" "$_HP_HOME/shared"
}

hp_quarantine_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  _hp_emit "$__hp_v" "$_HP_HOME/quarantine"
}

hp_switch_file() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  local __hp_n=${1-} __hp_bs=${2-} __hp_ev= __hp_rest __hp_val __hp_base
  [ -n "$__hp_n" ] || { _hp_fail "$__hp_v" "스위치 이름이 없다"; return 1; }
  case $__hp_n in DISABLE_*) ;; *) __hp_n=DISABLE_$__hp_n ;; esac
  _hp_name_ok "$__hp_n" || { _hp_fail "$__hp_v" "이름이 올바르지 않다: $__hp_n"; return 1; }
  case $__hp_bs in
    env:*)
      __hp_rest=${__hp_bs#env:}
      __hp_ev=${__hp_rest%%:*}
      case $__hp_rest in *:*) __hp_bs=${__hp_rest#*:} ;; *) __hp_bs= ;; esac
      [[ $__hp_ev =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || { _hp_fail "$__hp_v" "env: 기준 변수 이름이 올바르지 않다"; return 1; }
      case $__hp_bs in env:*) _hp_fail "$__hp_v" "env: 기준을 겹칠 수 없다"; return 1 ;; esac
      ;;
  esac
  if [ "$_HP_MODE" != legacy ]; then
    _hp_emit "$__hp_v" "$_HP_HOME/state/switches/$__hp_n"
    return 0
  fi
  if [ -n "$__hp_ev" ]; then
    __hp_val=${!__hp_ev-}
    if [ -n "$__hp_val" ]; then _hp_emit "$__hp_v" "$__hp_val"; return 0; fi
  fi
  case $__hp_bs in
    ''|self) __hp_base=$_HP_SELF ;;
    self:*)
      __hp_base=${__hp_bs#self:}
      [ -n "$__hp_base" ] || { _hp_fail "$__hp_v" "self: 기준 폴더가 비었다"; return 1; } ;;
    home)
      [ -n "$_HP_EH" ] || { _hp_fail "$__hp_v" "HOME 이 없어 home 기준을 낼 수 없다"; return 1; }
      __hp_base=$_HP_EH/.claude/hooks ;;
    config)
      if [ -n "${CLAUDE_CONFIG_DIR-}" ]; then
        __hp_base=$CLAUDE_CONFIG_DIR/hooks
      else
        [ -n "$_HP_EH" ] || { _hp_fail "$__hp_v" "HOME 이 없어 config 기준을 낼 수 없다"; return 1; }
        __hp_base=$_HP_EH/.claude/hooks
      fi ;;
    *) _hp_fail "$__hp_v" "알 수 없는 기준: $__hp_bs"; return 1 ;;
  esac
  _hp_emit "$__hp_v" "$__hp_base/$__hp_n"
}

hp_lkg_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  if [ "$_HP_MODE" != legacy ]; then _hp_emit "$__hp_v" "$_HP_HOME/state/lkg"; return 0; fi
  if [ -n "${TB_LKG_DIR-}" ]; then _hp_emit "$__hp_v" "$TB_LKG_DIR"; return 0; fi
  [ -n "$_HP_EH" ] || { _hp_fail "$__hp_v" "HOME 이 없어 LKG 위치를 낼 수 없다"; return 1; }
  _hp_emit "$__hp_v" "$_HP_EH/.local/state/hook_lkg"
}

_hp_cfg() {
  # → __hp_r 에 CLAUDE_CONFIG_DIR 또는 $HOME/.claude
  __hp_r=
  if [ -n "${CLAUDE_CONFIG_DIR-}" ]; then __hp_r=$CLAUDE_CONFIG_DIR; return 0; fi
  [ -n "$_HP_EH" ] || return 1
  __hp_r=$_HP_EH/.claude
}

_hp_uuid_ok() {
  [[ $1 =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]
}

hp_launcher_id() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  local __hp_u=${1:-${_HP_UUID-}} __hp_p __hp_f __hp_n __hp_line LC_ALL=C
  if [ -n "$__hp_u" ] && _hp_uuid_ok "$__hp_u"; then
    if _hp_cfg; then
      __hp_p=$__hp_r/session-env/$__hp_u
      if [ -L "$__hp_p" ] && _hp_realdir "$__hp_p"; then
        if [[ $__hp_r =~ /work/([^/]+)/env/${__hp_u}$ ]]; then
          __hp_n=${BASH_REMATCH[1]}   # _hp_name_ok 의 =~ 가 BASH_REMATCH 를 덮으므로 먼저 저장
          if _hp_name_ok "$__hp_n"; then _hp_emit "$__hp_v" "$__hp_n"; return 0; fi
        fi
      fi
    fi
    # [B8] 재기동 resume 줄의 원래 실행기 ID(orig_lid)가 파일 이름 순서보다 먼저다(harness_paths.py·lib/ledger.py 와 같은 규칙)
    local __hp_first= __hp_o
    for __hp_f in "$_HP_HOME/ledger"/*.jsonl; do
      [ -f "$__hp_f" ] || continue
      __hp_n=${__hp_f##*/}; __hp_n=${__hp_n%.jsonl}
      _hp_name_ok "$__hp_n" || continue
      while IFS= read -r __hp_line || [ -n "$__hp_line" ]; do
        __hp_line=${__hp_line// /}
        if [[ $__hp_line == *"\"sid\":\"$__hp_u\""* ]]; then
          if [[ $__hp_line =~ \"orig_lid\":\"([^\"]+)\" ]]; then
            __hp_o=${BASH_REMATCH[1]}
            if _hp_name_ok "$__hp_o"; then _hp_emit "$__hp_v" "$__hp_o"; return 0; fi
          fi
          [ -z "$__hp_first" ] && __hp_first=$__hp_n
        fi
      done < "$__hp_f"
    done
    if [ -n "$__hp_first" ]; then _hp_emit "$__hp_v" "$__hp_first"; return 0; fi
  fi
  if [[ ${CLAUDE_CONFIG_DIR-} =~ ^/tmp/cc-([A-Za-z0-9._-]+)/?$ ]]; then
    _hp_emit "$__hp_v" "${BASH_REMATCH[1]}"; return 0
  fi
  if [ -n "$__hp_u" ] && _hp_uuid_ok "$__hp_u"; then
    _hp_emit "$__hp_v" "$__hp_u"; return 0
  fi
  _hp_fail "$__hp_v" "실행기 ID 를 정할 수 없다(세션 UUID 없음)"
}

hp_work_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  local __hp_id=${1-}
  if [ -z "$__hp_id" ]; then hp_launcher_id -v __hp_id || { _hp_fail "$__hp_v"; return 1; }; fi
  _hp_name_ok "$__hp_id" || { _hp_fail "$__hp_v" "이름이 올바르지 않다: $__hp_id"; return 1; }
  _hp_emit "$__hp_v" "$_HP_HOME/work/$__hp_id"
}

hp_work_shared() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  local __hp_w=
  hp_work_dir -v __hp_w || { _hp_fail "$__hp_v"; return 1; }
  _hp_emit "$__hp_v" "$__hp_w/shared"
}

hp_session_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  local __hp_u=${1:-${_HP_UUID-}} __hp_c __hp_p __hp_real __hp_par __hp_rt
  _hp_uuid_ok "$__hp_u" || { _hp_fail "$__hp_v" "세션 UUID 가 없거나 꼴이 아니다"; return 1; }
  _hp_cfg || { _hp_fail "$__hp_v" "HOME·CLAUDE_CONFIG_DIR 이 없어 세션 폴더를 낼 수 없다"; return 1; }
  __hp_c=$__hp_r
  __hp_p=$__hp_c/session-env/$__hp_u
  if [ ! -e "$__hp_p" ] && [ ! -L "$__hp_p" ]; then _hp_emit "$__hp_v" "$__hp_p"; return 0; fi
  _hp_realdir "$__hp_p" || { _hp_fail "$__hp_v" "세션 폴더 실체가 폴더가 아니다"; return 1; }
  __hp_real=$__hp_r
  [ "${__hp_real##*/}" = "$__hp_u" ] || { _hp_fail "$__hp_v" "세션 폴더 실체 이름이 UUID 와 다르다"; return 1; }
  __hp_par=${__hp_real%/*}; __hp_par=${__hp_par:-/}
  if _hp_realdir "$__hp_c/session-env" && [ "$__hp_r" = "$__hp_par" ]; then _hp_emit "$__hp_v" "$__hp_p"; return 0; fi
  if [ -n "$_HP_EH" ] && _hp_realdir "$_HP_EH/.claude/session-env" && [ "$__hp_r" = "$__hp_par" ]; then _hp_emit "$__hp_v" "$__hp_p"; return 0; fi
  if [ "${__hp_par##*/}" = env ] && _hp_realdir "$_HP_HOME/work"; then
    __hp_rt=${__hp_par%/*}; __hp_rt=${__hp_rt%/*}
    if [ "$__hp_rt" = "$__hp_r" ]; then _hp_emit "$__hp_v" "$__hp_p"; return 0; fi
  fi
  _hp_fail "$__hp_v" "세션 폴더 실체가 허용 루트 밖이다"
}

hp_ledger_file() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  local __hp_id=
  hp_launcher_id -v __hp_id || { _hp_fail "$__hp_v"; return 1; }
  _hp_emit "$__hp_v" "$_HP_HOME/ledger/$__hp_id.jsonl"
}

hp_gp_store() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  local __hp_b=$_HP_HOME
  [ "$_HP_MODE" = legacy ] && __hp_b=$_HP_SELF
  _hp_emit "$__hp_v" "$__hp_b/backup/guard_promote"
}

hp_project_harness_dir() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  local __hp_pj=${1-}
  case $__hp_pj in /*) ;; *) _hp_fail "$__hp_v" "프로젝트 경로는 절대경로여야 한다"; return 1 ;; esac
  while [ "${#__hp_pj}" -gt 1 ] && [ "${__hp_pj%/}" != "$__hp_pj" ]; do __hp_pj=${__hp_pj%/}; done
  [ "$__hp_pj" = / ] && __hp_pj=
  _hp_emit "$__hp_v" "$__hp_pj/.harness"
}

hp_ai_root() {
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  _hp_ctx || { _hp_fail "$__hp_v"; return 1; }
  local __hp_a
  if [ "$_HP_MODE" = legacy ]; then
    case $_HP_SELF in
      */.claude/hooks) __hp_a=${_HP_SELF%/.claude/hooks}; _hp_emit "$__hp_v" "${__hp_a:-/}"; return 0 ;;
    esac
  fi
  if _hp_trim_ptr "$_HP_HOME/state/ai_root"; then _hp_emit "$__hp_v" "$__hp_r"; return 0; fi
  if [ -n "$_HP_EH" ] && _hp_trim_ptr "$_HP_EH/.config/claude-harness/ai_root"; then _hp_emit "$__hp_v" "$__hp_r"; return 0; fi
  _hp_fail "$__hp_v" "AI 루트를 정할 수 없다(포인터 없음)"
}

hp_ensure() {
  # 폴더를 0700 으로 만든다. 링크·파일이면 거부. (fork 있음 — 핵심 함수 아님)
  local __hp_v=
  if [ "${1-}" = -v ]; then __hp_v=$2; shift 2; fi
  local __hp_p=${1-}
  case $__hp_p in /*) ;; *) _hp_fail "$__hp_v" "ensure 는 절대경로만 받는다"; return 1 ;; esac
  [ -L "$__hp_p" ] && { _hp_fail "$__hp_v" "링크는 거부한다: $__hp_p"; return 1; }
  if [ -e "$__hp_p" ]; then
    [ -d "$__hp_p" ] || { _hp_fail "$__hp_v" "폴더가 아니다: $__hp_p"; return 1; }
    _hp_emit "$__hp_v" "$__hp_p"; return 0
  fi
  ( umask 077 && mkdir -p -- "$__hp_p" ) || { _hp_fail "$__hp_v" "만들 수 없다: $__hp_p"; return 1; }
  [ -L "$__hp_p" ] && { _hp_fail "$__hp_v" "링크는 거부한다: $__hp_p"; return 1; }
  chmod 700 -- "$__hp_p" || { _hp_fail "$__hp_v" "권한을 바꿀 수 없다: $__hp_p"; return 1; }
  _hp_emit "$__hp_v" "$__hp_p"
}

# harness_paths.py --dump --lines 와 같은 형식(키<TAB>값, 실패는 빈 값)
hp_dump() {
  local __hp_sw=SAMPLE __hp_pj= __hp_x __hp_k
  while [ $# -gt 0 ]; do
    case $1 in
      --switch) [ $# -ge 2 ] || return 2; __hp_sw=$2; shift 2 ;;
      --project) [ $# -ge 2 ] || return 2; __hp_pj=$2; shift 2 ;;
      *) return 2 ;;
    esac
  done
  _hp_ctx || return 1
  for __hp_k in mode harness_home state_dir logs_dir logs_dir:guard_promote backup_dir \
      backup_dir:settings_hooks_sync cache_dir shared_dir quarantine_dir switch_file:self \
      switch_file:home switch_file:config lkg_dir work_dir work_shared session_dir launcher_id \
      ledger_file gp_store project_harness_dir ai_root; do
    __hp_x=
    case $__hp_k in
      logs_dir:guard_promote) hp_logs_dir -v __hp_x guard_promote 2>/dev/null ;;
      backup_dir:settings_hooks_sync) hp_backup_dir -v __hp_x settings_hooks_sync 2>/dev/null ;;
      switch_file:self) hp_switch_file -v __hp_x "$__hp_sw" 2>/dev/null ;;
      switch_file:home) hp_switch_file -v __hp_x "$__hp_sw" home 2>/dev/null ;;
      switch_file:config) hp_switch_file -v __hp_x "$__hp_sw" config 2>/dev/null ;;
      project_harness_dir) hp_project_harness_dir -v __hp_x "$__hp_pj" 2>/dev/null ;;
      *) "hp_$__hp_k" -v __hp_x 2>/dev/null ;;
    esac
    printf '%s\t%s\n' "$__hp_k" "$__hp_x"
  done
}
