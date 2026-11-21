#!/bin/bash
# hook 공용 jsonl 로그 함수 hlog (실제 처리는 hlog.py 에 위임, 항상 rc 0)
# 사용: source hlog.sh; hlog <session|harness|global> <주체> <ev> <ok|warn|block|error|skip> [k=v ...]

_HLOG_PY="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)/hlog.py"

hlog() {
  [ -f "$_HLOG_PY" ] || return 0
  python3 -B "$_HLOG_PY" "$@" >/dev/null 2>&1 || true
  return 0
}

# 직접 실행(bash hlog.sh <인자…>)도 지원한다
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  hlog "$@"
  exit 0
fi
