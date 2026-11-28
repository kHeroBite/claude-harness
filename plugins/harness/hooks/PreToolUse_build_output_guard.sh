#!/bin/bash
# 프로젝트 트리 안 새 이름 빌드 출력(dotnet -o·cargo --target-dir 등)을 실행 전에 막는 PreToolUse hook (항상 exit 0)
# 빠른 경로: 빌드 키워드 또는 출력 옵션이 없으면 python 을 띄우지 않고 즉시 통과한다. 판정은 lib/build_output_judge.py.
# 스위치: 설정폴더/hooks/DISABLE_BUILD_OUTPUT_GUARD 파일(사용자 전용), env BOG_MODE=block|warn
# 시험용 env: BOG_DISABLE_FILE(스위치 경로 덮어쓰기), BOG_PY(python 실행 파일)
trap 'exit 0' ERR
CFG="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
[ -f "${BASH_SOURCE[0]%/*}/lib/harness_paths.sh" ] && . "${BASH_SOURCE[0]%/*}/lib/harness_paths.sh" 2>/dev/null || :
_HP_SW1=; hp_switch_file -v _HP_SW1 DISABLE_BUILD_OUTPUT_GUARD env:BOG_DISABLE_FILE:config 2>/dev/null && [ -n "$_HP_SW1" ] || _HP_SW1="${BOG_DISABLE_FILE:-$CFG/hooks/DISABLE_BUILD_OUTPUT_GUARD}"
[ -e "$_HP_SW1" ] && exit 0
INPUT="$(cat 2>/dev/null || true)"
[ -n "$INPUT" ] || exit 0
# 빠른 경로 1: 빌드 도구 키워드 또는 .sh 실행이 없으면 통과
printf '%s' "$INPUT" | grep -qE 'dotnet|msbuild|cargo|vite|tsc|webpack|npm|npx|pnpm|yarn|bunx|\.sh([^[:alnum:]_]|$)' || exit 0
# 빠른 경로 2: 출력 옵션 또는 .sh 실행이 없으면 통과
printf '%s' "$INPUT" | grep -qE '(^|[^[:alnum:]_-])-o([^[:alnum:]_-]|$)|--output|OutDir|OutputPath|PublishDir|BaseOutputPath|BaseIntermediateOutputPath|--target-dir|CARGO_TARGET_DIR|--outDir|--out-dir|--artifact-dir|\.sh([^[:alnum:]_]|$)' || exit 0
HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
LIB="$HOOK_DIR/lib/build_output_judge.py"
[ -f "$LIB" ] || LIB="$CFG/hooks/lib/build_output_judge.py"
[ -f "$LIB" ] || exit 0
PY="${BOG_PY:-python3}"
if command -v timeout >/dev/null 2>&1; then
  printf '%s' "$INPUT" | timeout 2 "$PY" -B "$LIB" 2>/dev/null || true
else
  printf '%s' "$INPUT" | "$PY" -B "$LIB" 2>/dev/null || true
fi
exit 0
