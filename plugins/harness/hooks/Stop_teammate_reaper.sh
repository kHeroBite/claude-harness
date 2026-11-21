#!/bin/bash
# 리더 Stop 시 자기 세션 done 지속 팀원을 정리하는 hook(asyncRewake)
#
# 동작 순서
#   1. 팀원 컨텍스트면 즉시 exit 0 — hook 입력 agent_id 존재 / stop_hook_active=true / 조상 cmdline 에 --agent-id
#      (전역 Stop hook 은 팀원 claude 프로세스 안에서도 실행된다. 정리는 리더 Stop 에서만 한다)
#   2. session_id(UUID) 불명 → exit 0 (소유권 증명 불가 시 fail-closed, §(b))
#   3. state 가 IDLE·부재 이거나 자기 세션 팀원 프로세스 0개 → exit 0
#   4. teammate_reaper.py --self-done --apply (done 10분 지속 + 면제 없음인 자기 세션 팀원만 종료)
# 쓰기: reaper 가 자기 session-env/<UUID>/logs/ 에만 쓴다. 타 세션 파일은 읽지도 쓰지도 않는다.

HOOK_INPUT=$(cat 2>/dev/null || true)

# ── 1. 팀원 컨텍스트 즉시 종료 ──
if printf '%s' "$HOOK_INPUT" | grep -Eq '"agent_id"[[:space:]]*:[[:space:]]*"[^"]+'; then
  exit 0
fi
if printf '%s' "$HOOK_INPUT" | grep -Eq '"stop_hook_active"[[:space:]]*:[[:space:]]*true'; then
  exit 0
fi
_p="$PPID"
_i=0
while [ -n "$_p" ] && [ "$_p" -gt 1 ] 2>/dev/null && [ "$_i" -lt 30 ]; do
  if [ -r "/proc/$_p/cmdline" ] && tr '\0' '\n' < "/proc/$_p/cmdline" 2>/dev/null | grep -Eq '^--agent-id(=|$)'; then
    exit 0
  fi
  _p=$(awk '{ s=$0; sub(/^.*\) /, "", s); split(s, f, " "); print f[2] }' "/proc/$_p/stat" 2>/dev/null)
  _i=$((_i + 1))
done

# ── 2. UUID ──
MY_UUID=$(printf '%s' "$HOOK_INPUT" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1)
[ -z "$MY_UUID" ] && MY_UUID="${PIPELINE_UUID:-}"
if ! printf '%s' "$MY_UUID" | grep -Eq '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'; then
  exit 0
fi

# ── 3. IDLE·팀원 0 즉시 종료 ──
CFG_DIR="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
SESSION_DIR="${CFG_DIR}/session-env/${MY_UUID}"
[ -d "$SESSION_DIR" ] || SESSION_DIR="$HOME/.claude/session-env/${MY_UUID}"
[ -d "$SESSION_DIR" ] || exit 0
STATE=$(awk 'NR==1{print $1}' "$SESSION_DIR/state" 2>/dev/null)
case "$STATE" in
  ""|IDLE) exit 0 ;;
esac
if ! pgrep -u "$(id -u)" -f -- "--parent-session-id ${MY_UUID}" >/dev/null 2>&1; then
  exit 0
fi

# ── 4. reaper ──
REAPER="${HARNESS_HOME:-$HOME/.harness}/current/scripts/teammate_reaper.py"
[ -f "$REAPER" ] || exit 0
timeout 35 python3 -B "$REAPER" --self-done --apply --uuid "$MY_UUID" --session-dir "$SESSION_DIR" >/dev/null 2>&1
exit 0
