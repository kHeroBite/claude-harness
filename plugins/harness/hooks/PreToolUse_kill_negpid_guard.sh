#!/bin/bash
# 음수 pid 인자를 가진 kill 명령을 deny 로 막는 얇은 PreToolUse 가드(판정은 lib/kill_negpid_guard.py)
#
# 등록: PreToolUse matcher "Bash|mcp__oio__bash_exec|Monitor" — time_budget.sh 2.5 closed_ro 래퍼 경유(timeout 5s)
# 빠른 경로: 입력에 kill 문자열이 없으면 python 기동 없이 즉시 통과한다.
# 비상 스위치: hooks/DISABLE_KILL_NEGPID_GUARD 파일이 있으면 통과한다(사용자만 생성).
# 항상 exit 0 이고 차단은 deny JSON(stdout)으로만 표현한다. 판정 timeout·예외는 의도된 fail-open 이다.
# 세션 격리: 아무 파일도 쓰지 않는다(코어의 내부 오류 1줄 로그만 hooks/logs 에 남을 수 있다).

trap 'exit 0' ERR
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
[ -f "${BASH_SOURCE[0]%/*}/lib/harness_paths.sh" ] && . "${BASH_SOURCE[0]%/*}/lib/harness_paths.sh" 2>/dev/null || :
_HP_SW1=; hp_switch_file -v _HP_SW1 DISABLE_KILL_NEGPID_GUARD "self:$HERE" 2>/dev/null && [ -n "$_HP_SW1" ] || _HP_SW1="$HERE/DISABLE_KILL_NEGPID_GUARD"
_HP_SW2=; hp_switch_file -v _HP_SW2 DISABLE_KILL_NEGPID_GUARD home 2>/dev/null && [ -n "$_HP_SW2" ] || _HP_SW2="${HARNESS_HOME:-$HOME/.harness}/current/hooks/DISABLE_KILL_NEGPID_GUARD"
[[ -f "$_HP_SW1" ]] && exit 0
[[ -f "$_HP_SW2" ]] && exit 0

INPUT=$(timeout 3 cat 2>/dev/null) || exit 0
case "$INPUT" in
  *kill*) ;;
  *) exit 0 ;;
esac

LIB="$HERE/lib/kill_negpid_guard.py"
[[ -f "$LIB" ]] || LIB="${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/kill_negpid_guard.py"
[[ -f "$LIB" ]] || exit 0

printf '%s' "$INPUT" | timeout 4 python3 -I "$LIB" 2>/dev/null
exit 0
