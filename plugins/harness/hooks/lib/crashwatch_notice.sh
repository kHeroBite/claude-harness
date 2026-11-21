#!/bin/bash
# SessionStart 에서 직전 비정상 종료 이벤트를 새 세션 첫 1회만 1줄로 알리는 읽기 전용 래퍼
# 환경: CW_SRC(SessionStart source 값, startup 일 때만 동작), CRASHWATCH_DISABLE=1 또는 로그폴더 DISABLE 파일이면 중단
# 모든 실패는 무출력 rc=0 (세션 시작을 막지 않는다)

[[ "${CW_SRC:-}" == "startup" ]] || exit 0
[[ "${CRASHWATCH_DISABLE:-0}" == "1" ]] && exit 0
_cw_dir="${CRASHWATCH_DIR:-$HOME/.claude/logs/crashwatch}"
[[ -e "$_cw_dir/DISABLE" ]] && exit 0

# 스크립트 경로 해석 (symlink 된 hooks 에서도 저장소 .claude/scripts 를 찾는다)
_cw_self="$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null)"
_cw_py="${CRASHWATCH_SCRIPT:-$(dirname "$_cw_self")/../../scripts/crashwatch.py}"
[[ -f "$_cw_py" ]] || exit 0

_cw_out="$(timeout 0.5 python3 -I -B "$_cw_py" notice 2>/dev/null </dev/null | head -n 1)" || exit 0
[[ -n "$_cw_out" ]] || exit 0

# 150자 이내 1줄로 자른다
_cw_out="${_cw_out//$'\r'/}"
printf '%s\n' "${_cw_out:0:150}"
exit 0
