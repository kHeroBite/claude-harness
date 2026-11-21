#!/bin/bash
# 상태 전이 판정 hook 이 시간 초과로 생략·탈출된 사이클에서 재판정(gate_skip_audit.py --recheck) 전 git commit 을 막는 PreToolUse hook (F-GATE-SKIP-COMMIT)
#
# 등록(메인 몫): PreToolUse matcher "Bash|mcp__oio__bash_exec" — ${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/time_budget.sh 5 open <이 파일>
# 판정 순서:
#   1. 명령의 셸 구간(; && || | 개행) 가운데 첫 단어가 git 이고, 전역 옵션(-C <dir>·-c k=v·--xxx·-P)을 건너뛴 하위 명령이
#      정확히 commit 인 구간이 있을 때만 판정한다. git commit-tree·git log --grep commit·echo git commit 은 대상이 아니다.
#   2. 세션: 입력 session_id 의 session-env/<sid>/state 가 있으면 그 세션, 없으면 lib/chain_agent.sh chain_agent_resolve 의 리드 세션(CA_SDIR).
#   3. state 첫 단어가 PLAN|DEV|TEST|DONE|FINISH 일 때만 gate_skip_audit.py --check-commit 을 부른다.
#      rc=1 → block JSON + stderr 사유 + exit 2. rc=0 → 통과.
# fail-open: 입력 파싱 실패·세션 판별 실패·감사 스크립트 부재·판정 오류(rc 2·127 등)·시간 초과(4초)는 통과(exit 0)하고
#   세션이 정해졌으면 logs/gate_skip_commit_gate.log 에 1줄 남긴다.
# 쓰기 범위: 판정 대상 세션의 logs/gate_skip_commit_gate.log 만 쓴다. 다른 세션 경로는 읽지도 쓰지도 않는다.
# 이름에 'guard' 를 넣지 않는다. time_budget 의 고부하 보류 대상이 되면 예산 초과 때 통과 대신 보류가 되기 때문이다.
# 한계: bash -c '...' 안의 git commit, 변수로 만든 명령은 보지 못한다. 같은 uid 의 재판정 표식 위조는 막지 못한다.

trap 'exit 0' ERR

HOOKS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || exit 0
CFG="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
AUDIT="$HOOKS_DIR/../scripts/gate_skip_audit.py"

INPUT=$(timeout 3 cat 2>/dev/null) || exit 0
[[ -n "$INPUT" ]] || exit 0

CMD=$(printf '%s' "$INPUT" | jq -r '.tool_input.command // .tool_input.cmd // empty' 2>/dev/null) || exit 0
[[ "$CMD" == *commit* ]] || exit 0

# 1. git commit 구간 탐지
_is_git_commit() {
  local seg w sub="" skip=0 seen_git=0
  local -a words
  seg="$1"
  read -r -a words <<<"$seg" || true
  for w in "${words[@]}"; do
    if (( skip )); then skip=0; continue; fi
    if (( ! seen_git )); then
      # 앞쪽 변수 대입(GIT_X=1)과 여는 괄호는 건너뛴다
      [[ "$w" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]] && continue
      w="${w#(}"; w="${w#\{}"
      [[ -z "$w" ]] && continue
      [[ "$w" == "git" || "$w" == */git ]] || return 1
      seen_git=1; continue
    fi
    case "$w" in
      -C|-c) skip=1 ;;
      --*|-P) ;;
      *) sub="$w"; break ;;
    esac
  done
  sub="${sub%)}"; sub="${sub%\}}"
  [[ "$sub" == "commit" ]]
}

FOUND=0
SEGS=$(printf '%s\n' "$CMD" | sed -e 's/&&/\n/g' -e 's/||/\n/g' -e 's/[;|&]/\n/g')
while IFS= read -r _seg; do
  if _is_git_commit "$_seg"; then FOUND=1; break; fi
done <<<"$SEGS"
(( FOUND )) || exit 0

# 2. 세션 결정
SID=$(printf '%s' "$INPUT" | jq -r '.session_id // empty' 2>/dev/null | tr -d '[:space:]')
SDIR=""
if [[ "$SID" =~ ^[0-9a-f-]{36}$ && -f "$CFG/session-env/$SID/state" ]]; then
  SDIR="$CFG/session-env/$SID"
elif source "$HOOKS_DIR/lib/chain_agent.sh" 2>/dev/null && chain_agent_resolve 2>/dev/null && [[ -f "$CA_SDIR/state" ]]; then
  SDIR="$CA_SDIR"
fi
[[ -n "$SDIR" ]] || exit 0

_log() {
  mkdir -p "$SDIR/logs" 2>/dev/null || return 0
  printf '%(%Y-%m-%dT%H:%M:%S%z)T\t%s\n' -1 "$1" >> "$SDIR/logs/gate_skip_commit_gate.log" 2>/dev/null || true
}

# 3. 파이프라인 활성 단계에서만 판정
read -r _ST _ < "$SDIR/state" 2>/dev/null || exit 0
case "$_ST" in
  PLAN|DEV|TEST|DONE|FINISH) ;;
  *) exit 0 ;;
esac

if [[ ! -f "$AUDIT" ]]; then
  _log "FAILOPEN audit_missing path=$AUDIT"
  exit 0
fi

# 대입이 실패 rc 를 내면 ERR trap 이 먼저 exit 0 하므로 rc 를 같은 목록 안에서 받는다
RC=0
OUT=$(timeout 4 python3 -I -B "$AUDIT" --check-commit --session "$SDIR" 2>&1) || RC=$?
case "$RC" in
  0) exit 0 ;;
  1)
    REASON="⛔ [F-GATE-SKIP-COMMIT] 이번 사이클에 상태 전이 판정 hook 이 시간 초과로 생략·탈출됐습니다. 재판정 rc=0 전에는 git commit 을 막습니다. 재판정: python3 -B $(cd "$HOOKS_DIR/../scripts" 2>/dev/null && pwd)/gate_skip_audit.py --recheck --session $SDIR (rc=0 뒤 같은 커밋 재시도). recheck 는 bash_exec timeout_ms 를 넉넉히(최대 600000) 주거나 --timeout 을 줄여 실행한다. 상세: ${OUT:0:400}"
    _log "BLOCK state=$_ST"
    jq -cn --arg r "$REASON" '{decision:"block", reason:$r}' 2>/dev/null || true
    printf '%s\n' "$REASON" >&2
    exit 2
    ;;
  *)
    _log "FAILOPEN rc=$RC out=${OUT:0:200}"
    exit 0
    ;;
esac
