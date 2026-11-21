#!/bin/bash
# 오래된 cargo target 폴더 정리(cargo_cleanup.py)를 머신 전체 6시간 1회 throttle·flock 으로 백그라운드 기동하는 트리거(항상 exit 0)
# 동기 경로는 DISABLE·스탬프 확인과 분리 기동뿐이다. 환경변수 CARGO_CLEANUP_STATE_DIR·INTERVAL_SEC·TIMEOUT·SCRIPT 로 시험용 덮어쓰기가 가능하다.

_cargo_cleanup_kick() {
  local sd itv tmo script here now last
  sd="${CARGO_CLEANUP_STATE_DIR:-$HOME/.claude/logs}"
  itv="${CARGO_CLEANUP_INTERVAL_SEC:-21600}"
  tmo="${CARGO_CLEANUP_TIMEOUT:-300}"
  case "$itv" in ''|*[!0-9]*) itv=21600 ;; esac
  case "$tmo" in ''|*[!0-9]*) tmo=300 ;; esac
  here=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd) || return 0
  script="${CARGO_CLEANUP_SCRIPT:-$here/../../scripts/cargo_cleanup.py}"
  [ -f "$script" ] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  [ -e "$sd/cargo_cleanup.DISABLE" ] && return 0
  mkdir -p "$sd" 2>/dev/null || return 0
  now=$(date +%s)
  last=$(stat -c %Y "$sd/cargo_cleanup.stamp" 2>/dev/null) || last=0
  [ $((now - last)) -ge "$itv" ] || return 0
  touch "$sd/cargo_cleanup.stamp" 2>/dev/null
  ( setsid nohup timeout "$tmo" flock -n "$sd/cargo_cleanup.lock" \
      python3 -B "$script" --apply --fail-open --budget 240 \
      --report "$sd/cargo_cleanup_last.json" --log-file "$sd/cargo_cleanup.log" \
      >/dev/null 2>&1 </dev/null & ) 2>/dev/null
  return 0
}

_cargo_cleanup_kick >/dev/null 2>&1
exit 0
