#!/usr/bin/env bash
# PreToolUse hook — Edit/Write 도구 호출 전에 audit_fs_lock.py + audit_lock_order.py 실행.
#
# 목적: session_manager.py 등 oio-mcp-server 코드가 수정되기 직전에
#       L-362 위반 및 역순 lock 획득을 정적 감사하여 위반이 이미
#       존재하는 상태라면 추가 수정 자체를 차단한다.
#
# 설치: .claude/settings.json PreToolUse matcher "Edit|Write|mcp__oio__file_write|mcp__oio__file_edit"
#       (등록은 odone 단계에서 처리)
#
# 종료 코드:
#   0 = 통과(감사 없음 또는 PASS)
#   2 = audit 실패 → 도구 호출 차단(PreToolUse 는 exit 2 만 차단한다 — exit 1 은 비차단 오류라 통과됐다, C7 D-88)

set -u

PROJECT_ROOT="${HARNESS_HOME:-$HOME/.harness}/current"
# [C7 D-80] BR 뒤 개발 원본은 src/plugins/harness/mcp-servers/oio — 있으면 새 위치, 없으면(BR 전) 옛 위치
OIO_DIR="${PROJECT_ROOT}/src/plugins/harness/mcp-servers/oio"
[ -d "${OIO_DIR}" ] || OIO_DIR="${PROJECT_ROOT}/MCP-Servers/oio-mcp-server"
AUDIT_FS_LOCK="${OIO_DIR}/tools/audit_fs_lock.py"
AUDIT_LOCK_ORDER="${OIO_DIR}/tools/audit_lock_order.py"

# oio-mcp-server 파일이 아닌 도구 호출은 빠르게 통과
# Claude Code hook 입력은 stdin JSON으로만 전달됨 (CLAUDE_TOOL_INPUT 환경변수 없음)
INPUT=$(timeout 2 cat 2>/dev/null) || INPUT=""
TARGET_PATH=$(echo "$INPUT" | jq -r '.tool_input.file_path // .tool_input.path // .tool_input.filepath // empty' 2>/dev/null) || TARGET_PATH=""
case "${TARGET_PATH}" in
  *"oio-mcp-server"*|*"/mcp-servers/oio/"*) ;;   # [C7 D-80] 새 위치(판 트리·worktree 포함)·옛 위치
  *) exit 0 ;;
esac

if [[ ! -x "$(command -v python3)" ]]; then
  echo "[lock_order_audit] python3 없음 — 감사 건너뜀" >&2
  exit 0
fi

FAIL=0

if [[ -f "${AUDIT_FS_LOCK}" ]]; then
  if ! python3 "${AUDIT_FS_LOCK}" "${OIO_DIR}/session_manager.py"; then
    FAIL=1
  fi
else
  echo "[lock_order_audit] audit_fs_lock.py 없음 — 감사 건너뜀" >&2
fi

if [[ -f "${AUDIT_LOCK_ORDER}" ]]; then
  if ! python3 "${AUDIT_LOCK_ORDER}"; then
    FAIL=1
  fi
else
  echo "[lock_order_audit] audit_lock_order.py 없음 — 감사 건너뜀" >&2
fi

if [[ ${FAIL} -ne 0 ]]; then
  echo "[lock_order_audit] 🚨 L-362/lock ordering 위반 감지 — 도구 호출 차단" >&2
  exit 2
fi

exit 0
