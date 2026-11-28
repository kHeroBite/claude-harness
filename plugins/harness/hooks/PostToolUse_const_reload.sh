#!/bin/bash
# PostToolUse_const_reload.sh — const.py 수정 시 현재 Claude 자식 oio만 재시작
# 트리거: settings.json PostToolUse matcher "mcp__oio__file_edit|mcp__oio__file_write"
# 조건: tool_input.path가 .claude/hooks/lib/const.py
# 효과: 현재 Claude Code의 직계 자식 oio 프로세스에만 SIGTERM (다른 세션 영향 없음)
# 원인 6 대응

set +e
INPUT=$(timeout 2 cat 2>/dev/null) || INPUT=""
TOOL_NAME=$(echo "$INPUT" | jq -r '.tool_name // empty' 2>/dev/null) || TOOL_NAME=""
TARGET_PATH=$(echo "$INPUT" | jq -r '.tool_input.path // .tool_input.file_path // empty' 2>/dev/null) || TARGET_PATH=""

# const.py 수정만 대상
[[ "$TARGET_PATH" =~ \.claude/hooks/lib/const\.py$ ]] || exit 0

# 현재 hook을 호출한 Claude Code의 PID 탐색 (부모 체인 따라 올라감)
CUR=$$
CLAUDE_PID=""
while true; do
    PARENT=$(ps -o ppid= -p "$CUR" 2>/dev/null | tr -d ' ')
    [[ -z "$PARENT" || "$PARENT" -le 1 ]] && break
    CMDLINE=$(cat /proc/"$PARENT"/cmdline 2>/dev/null | tr '\0' ' ')
    if [[ "$CMDLINE" =~ claude ]] && [[ ! "$CMDLINE" =~ "--agent-id" ]]; then
        CLAUDE_PID="$PARENT"
        break
    fi
    CUR="$PARENT"
done

if [[ -z "$CLAUDE_PID" ]]; then
    echo "[const_reload] Claude Code PID 탐색 실패 — 재시작 스킵" >&2
    exit 0
fi

# [C5 D-27] oio 서버 판정 — 옛 경로(oio-mcp-server/server.py)·판 트리(mcp-servers/oio/server.py)·oio-rs 래퍼(run.sh)·
#  oio-rs 바이너리. 앞쪽 인자 원소의 경로 끝으로만 본다. 같은 함수가 SessionStart.sh 에 있다.
_is_oio_server_pid() {  # $1=pid → 0 이면 oio 서버
    local _i=0 _a
    [ -r "/proc/$1/cmdline" ] || return 1
    while IFS= read -r -d '' _a; do
      case "$_a" in
        *oio-mcp-server/server.py|*/mcp-servers/oio/server.py|*/mcp-servers/oio-rs/run.sh) return 0 ;;
      esac
      if [ "$_i" -eq 0 ]; then
        case "$_a" in oio-rs|*/oio-rs) return 0 ;; esac
      fi
      _i=$((_i + 1))
      [ "$_i" -ge 4 ] && break
    done 2>/dev/null < "/proc/$1/cmdline"
    return 1
}

# CLAUDE_PID의 직계 자식 중 oio만 찾아 SIGTERM
KILLED=0
for CHILD in $(pgrep -P "$CLAUDE_PID" 2>/dev/null); do
    if _is_oio_server_pid "$CHILD"; then
        kill -TERM "$CHILD" 2>/dev/null
        echo "[const_reload] oio pid=$CHILD SIGTERM 발송 — /mcp 재연결 필요" >&2
        KILLED=$((KILLED + 1))
    fi
done

if [[ "$KILLED" -gt 0 ]]; then
    echo "⚠ const.py 변경 감지 — oio 서버 재시작됨 ($KILLED개). 다음 도구 호출 시 /mcp로 재연결하세요." >&2
fi

exit 0
