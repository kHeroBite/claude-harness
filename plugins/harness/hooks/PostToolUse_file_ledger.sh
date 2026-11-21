#!/bin/bash
# 파일 생성·수정 도구 실행을 자기 세션 장부(file_ledger/ledger.jsonl)에 기록하는 PostToolUse hook 래퍼
# 기록만 하고 차단하지 않는다. 어떤 경우에도 exit 0.
# 동기 구간에는 python·git 을 띄우지 않는다. 입력을 자기 세션 spool 파일로 받아 두고 기록은 분리 프로세스가 한다.
# FILE_LEDGER_SYNC=1 이면 시험용으로 동기 실행한다.
INPUT=$(cat 2>/dev/null) || exit 0
# 빠른 경로: 대상 도구가 아니면 바로 종료
case "$INPUT" in
  *'"tool_name":"mcp__oio__file_'*|*'"tool_name": "mcp__oio__file_'*) ;;
  *'"tool_name":"mcp__oio__dir_'*|*'"tool_name": "mcp__oio__dir_'*) ;;
  *'"tool_name":"Write"'*|*'"tool_name": "Write"'*) ;;
  *'"tool_name":"Edit"'*|*'"tool_name": "Edit"'*) ;;
  *'"tool_name":"MultiEdit"'*|*'"tool_name": "MultiEdit"'*) ;;
  *) exit 0 ;;
esac
LIB="$(dirname -- "${BASH_SOURCE[0]}")/lib/file_ledger.py"
[ -f "$LIB" ] || exit 0

# 세션 UUID 후보: 조상 argv --parent-session-id(최대 12단계) → PIPELINE_UUID → 입력 session_id (bash 내장만 사용)
_UUID_RE='^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
_cands=()
_p=$$; _i=0
while [[ -n "$_p" && "$_p" != 1 && $_i -lt 12 ]]; do
  _args=()
  mapfile -d '' -t _args < "/proc/$_p/cmdline" 2>/dev/null || break
  _n=${#_args[@]}; _j=0; _hit=""
  while (( _j < _n - 1 )); do
    if [[ "${_args[_j]}" == "--parent-session-id" ]]; then _hit="${_args[_j+1]}"; break; fi
    _j=$((_j + 1))
  done
  if [[ -n "$_hit" ]]; then _cands+=("$_hit"); break; fi
  _pp=""
  while IFS=$':\t ' read -r _k _v _; do
    [[ "$_k" == PPid ]] && { _pp="$_v"; break; }
  done < "/proc/$_p/status" 2>/dev/null
  _p="$_pp"; _i=$((_i + 1))
done
_cands+=("${PIPELINE_UUID:-}")
if [[ "$INPUT" =~ \"session_id\"[[:space:]]*:[[:space:]]*\"([0-9a-f-]{36})\" ]]; then
  _cands+=("${BASH_REMATCH[1]}")
fi
_BASE="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
SESS=""
for _u in "${_cands[@]}"; do
  [[ "$_u" =~ $_UUID_RE ]] || continue
  [[ -d "$_BASE/session-env/$_u" ]] && { SESS="$_BASE/session-env/$_u"; break; }
done
[ -n "$SESS" ] || exit 0   # 세션 폴더가 없으면 아무것도 만들지 않는다

TS="${EPOCHREALTIME:-}"
[[ "$TS" =~ ^[0-9]+[.,][0-9]+$ ]] || TS=""
TS="${TS/,/.}"
SPOOL="$SESS/file_ledger/spool"
[[ -d "$SPOOL" ]] || mkdir -p -- "$SPOOL" 2>/dev/null || exit 0
F="$SPOOL/${TS:-0}.$$.json"
printf '%s' "$INPUT" > "$F" 2>/dev/null || { rm -f -- "$F" 2>/dev/null; exit 0; }
command -v python3 >/dev/null 2>&1 || { rm -f -- "$F" 2>/dev/null; exit 0; }
if [[ "${FILE_LEDGER_SYNC:-}" == 1 ]]; then
  python3 -B "$LIB" record --spool "$F" --sess "$SESS" --ts "$TS" </dev/null >/dev/null 2>&1
else
  nohup setsid python3 -B "$LIB" record --spool "$F" --sess "$SESS" --ts "$TS" </dev/null >/dev/null 2>&1 &
fi
exit 0
