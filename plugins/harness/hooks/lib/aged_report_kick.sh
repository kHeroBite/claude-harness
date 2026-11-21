#!/bin/bash
# 노화 빌드 산출물 보고(harness_cleanup --scope aged, dry-run)를 하루 1회 throttle·flock 으로 백그라운드 기동하는 트리거(항상 exit 0)
# 동기 경로는 DISABLE·스탬프 확인과 분리 기동뿐이다. 삭제 옵션을 쓰지 않는 보고 전용이다.
# 시험용 덮어쓰기 환경변수 AGED_KICK_STATE_DIR·INTERVAL_SEC·TIMEOUT·BUDGET·SCRIPT.

_aged_report_kick() {
  local sd itv tmo bud grc script here now last
  sd="${AGED_KICK_STATE_DIR:-$HOME/.claude/logs}"
  itv="${AGED_KICK_INTERVAL_SEC:-86400}"
  tmo="${AGED_KICK_TIMEOUT:-420}"
  bud="${AGED_KICK_BUDGET:-150}"
  grc="${AGED_KICK_GRACE:-120}"
  case "$itv" in ''|*[!0-9]*) itv=86400 ;; esac
  case "$tmo" in ''|*[!0-9]*) tmo=420 ;; esac
  case "$bud" in ''|*[!0-9]*) bud=150 ;; esac
  case "$grc" in ''|*[!0-9]*) grc=120 ;; esac
  here=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd) || return 0
  script="${AGED_KICK_SCRIPT:-$here/../../scripts/harness_cleanup.py}"
  [ -f "$script" ] || return 0
  command -v python3 >/dev/null 2>&1 || return 0
  [ -e "$sd/aged_report.DISABLE" ] && return 0
  mkdir -p "$sd" 2>/dev/null || return 0
  now=$(date +%s)
  last=$(stat -c %Y "$sd/aged_report.stamp" 2>/dev/null) || last=0
  [ $((now - last)) -ge "$itv" ] || return 0
  touch "$sd/aged_report.stamp" 2>/dev/null
  ( setsid nohup nice -n 19 ionice -c3 timeout "$tmo" flock -n "$sd/aged_report.lock" \
      python3 -B "$script" --scope aged --aged-budget "$bud" --aged-grace "$grc" --fail-open \
      --report "$sd/aged_report.json" --log-file "$sd/aged_report.log" \
      >/dev/null 2>&1 </dev/null & ) 2>/dev/null
  return 0
}

_aged_report_kick >/dev/null 2>&1
exit 0
