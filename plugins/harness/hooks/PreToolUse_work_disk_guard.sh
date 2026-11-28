#!/bin/bash
# 세션 work 용량과 /mnt/c 여유를 감시해 경고하고, 여유 10GB 미만이면 팀원 spawn(Agent+team_name)만 차단하는 PreToolUse hook (F-WORK-DISK-GUARD)
# 대상 도구: Agent, mcp__oio__bash_exec, Bash. 판정 본문은 lib/work_disk_guard.py 가 한다.
# 원칙: 차단은 팀원 spawn 하나뿐이고 여유가 10GB 이상으로 회복되면 자동으로 풀린다. 그 밖에는 경고(additionalContext)만 낸다.
#       오류·시간 초과·측정 실패는 전부 통과(fail-open), 항상 exit 0. 쓰기는 자기 세션 logs/ 아래뿐이다.
# 시험용 환경변수: WDG_SESSION_DIR(세션 폴더), WDG_DISK_PATH(여유 측정 경로), WDG_FREE_GB(여유 주입), WDG_WARN_GB, WDG_BLOCK_GB, WDG_PROC_ROOT
trap 'exit 0' ERR
WDG_HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
INPUT="$(cat 2>/dev/null || true)"
[ -n "$INPUT" ] || exit 0
LIB="$WDG_HOOK_DIR/lib/work_disk_guard.py"
[ -f "$LIB" ] || exit 0
TOOL="$(printf '%s' "$INPUT" | sed -n 's/.*"tool_name" *: *"\([^"]*\)".*/\1/p' | head -1)"
case "$TOOL" in
  Agent|Task) ;;
  Bash|mcp__oio__bash_exec)
    # 선판정: 빌드 명령이 아니고 직전 판정(wdg_last)이 10분 안이면 python 을 띄우지 않고 통과한다
    if ! printf '%s' "$INPUT" | grep -Eq 'cargo +(build|test|run|check|clippy)|dotnet +(build|publish|test)|npm +(ci|install|run +build)|gradle|msbuild'; then
      SID="$(printf '%s' "$INPUT" | sed -n 's/.*"session_id" *: *"\([^"]*\)".*/\1/p' | head -1)"
      SDIR="${WDG_SESSION_DIR:-}"
      SDIRS="$SDIR"
      if [ -z "$SDIRS" ] && printf '%s' "$SID" | grep -Eq '^[0-9a-fA-F-]{36}$'; then
        SDIRS="$HOME/.claude/session-env/$SID"
        [ -n "${CLAUDE_CONFIG_DIR:-}" ] && SDIRS="$SDIRS $CLAUDE_CONFIG_DIR/session-env/$SID"
      fi
      for D in $SDIRS; do
        if [ -n "$(find "$D/logs/wdg_last" -mmin -10 2>/dev/null)" ]; then
          exit 0
        fi
      done
    fi
    ;;
  *) exit 0 ;;
esac
printf '%s' "$INPUT" | timeout 2 python3 -I -B "$LIB" 2>/dev/null || true
exit 0
