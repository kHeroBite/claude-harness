#!/bin/bash
# SessionStart — 디스크 여유 공간이 기준(기본 20GB) 미만이거나 노화 빌드 산출물 후보가 크면 additionalContext 로 경고만 낸다(차단 없음)
# 항상 exit 0, fail-open. 쓰기 없음(세션 격리 무관).
LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)/lib"
MOD="${LIB_DIR}/disk_free_warn.py"

WARN=""
[ -f "$MOD" ] && { WARN=$(timeout 2 python3 -I -B "$MOD" 2>/dev/null) || WARN=""; }

# aged 보고서(읽기만, 7일 넘으면 무시) — 후보 총량이 임계(GiB) 이상이면 /pdisk 안내 1줄
AGED=$(AGED_REPORT_FILE="${AGED_REPORT_FILE:-$HOME/.claude/logs/aged_report.json}" timeout 2 python3 -I -B -c '
import json, os, sys, time
try:
    f = os.environ["AGED_REPORT_FILE"]
    if time.time() - os.stat(f).st_mtime > 7 * 86400:
        sys.exit(0)
    a = json.load(open(f)).get("aged", {})
    try:
        gib = float(os.environ.get("AGED_NOTICE_GIB", "20"))
    except ValueError:
        gib = 20.0
    tb = a.get("total_bytes", 0)
    n = len(a.get("candidates", []))
    if n > 0 and tb >= gib * 1024 ** 3:
        print("🧹 노화 빌드 산출물 정리 후보 %d개 %.1f GiB — /pdisk 로 확인하세요." % (n, tb / 1024 ** 3))
except Exception:
    pass
' 2>/dev/null) || AGED=""

if [ -n "$AGED" ]; then
  if [ -n "$WARN" ]; then WARN="${WARN}"$'\n'"${AGED}"; else WARN="$AGED"; fi
fi
[ -n "$WARN" ] || exit 0

printf '%s' "$WARN" | timeout 2 python3 -I -B -c '
import json, sys
t = sys.stdin.read().strip()
if t:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": t}}, ensure_ascii=False))
' 2>/dev/null
exit 0
