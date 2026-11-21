#!/bin/bash
# 시스템 종료 직전에 자기 세션의 재개 지점(종료 마커·미커밋 변경 스냅샷·보존 사본)을 기록하는 스크립트
# 사용법: oshutdown_save.sh <세션 UUID 36자> [git 작업 폴더 절대경로]
# 쓰기는 $HOME/.claude/session-env/<UUID>/ 하위뿐이다(세션 격리). git 은 읽기만 하며 커밋·스테이징·되돌리기를 하지 않는다.
# 출력 마지막 줄은 OSHUTDOWN_RESULT {json} 이다. 실패해도 가능한 만큼 기록하고 rc 로 알린다(0=전부, 3=일부 건너뜀).

UUID="${1:-}"
PROJ="${2:-}"
if ! printf '%s' "$UUID" | grep -Eq '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'; then
  echo "OSHUTDOWN_ERROR UUID 형식 오류(36자 필요)" >&2
  exit 2
fi
SD="$HOME/.claude/session-env/$UUID"
if [ ! -d "$SD" ]; then
  echo "OSHUTDOWN_ERROR 세션 디렉터리 없음: $SD" >&2
  exit 2
fi
TS=$(date +%s)
OUT="$SD/shutdown"
WIP="$OUT/wip"
mkdir -p "$WIP" 2>/dev/null || { echo "OSHUTDOWN_ERROR 기록 폴더 생성 실패" >&2; exit 2; }
SKIPPED=0

rd() { local v=""; [ -r "$SD/$1" ] && IFS= read -r v < "$SD/$1" 2>/dev/null; printf '%s' "$v"; }

# 1) 팀원 인계 기록 목록(팀원이 work/<이름>_handoff.md 로 남긴 것)
HANDOFFS=$(ls -1 "$SD"/work/*_handoff.md 2>/dev/null | tr '\n' '\n')

# 2) git 미커밋 변경 스냅샷(읽기 전용). 패치는 20MB 초과 시 건너뛴다.
GIT_JSON="null"
if [ -n "$PROJ" ] && git -C "$PROJ" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  BR=$(git -C "$PROJ" rev-parse --abbrev-ref HEAD 2>/dev/null)
  HD=$(git -C "$PROJ" rev-parse HEAD 2>/dev/null)
  git -C "$PROJ" diff --name-status HEAD > "$WIP/tracked_changes.txt" 2>/dev/null
  git -C "$PROJ" ls-files --others --exclude-standard > "$WIP/untracked_files.txt" 2>/dev/null
  git -C "$PROJ" status --short > "$WIP/status.txt" 2>/dev/null
  PSZ=$(git -C "$PROJ" diff --binary HEAD 2>/dev/null | wc -c)
  if [ "${PSZ:-0}" -le 20971520 ]; then
    git -C "$PROJ" diff --binary HEAD > "$WIP/tracked.patch" 2>/dev/null
  else
    echo "패치 ${PSZ}바이트가 20MB 초과라 생략" > "$WIP/tracked.patch.skipped"; SKIPPED=1
  fi
  GIT_JSON=$(python3 -B - "$PROJ" "$BR" "$HD" "$WIP" <<'PY'
import json, sys, os
proj, br, hd, wip = sys.argv[1:5]
def n(p):
    try:
        return len([l for l in open(os.path.join(wip, p), encoding="utf-8", errors="replace") if l.strip()])
    except OSError:
        return 0
print(json.dumps({"repo": proj, "branch": br, "head": hd,
                  "tracked_changed": n("tracked_changes.txt"), "untracked": n("untracked_files.txt"),
                  "patch": os.path.exists(os.path.join(wip, "tracked.patch"))}, ensure_ascii=False))
PY
)
else
  [ -n "$PROJ" ] && SKIPPED=1
fi

# 3) 종료 마커(oresume 이 읽는다)
python3 -B - "$SD" "$OUT" "$TS" "$UUID" "$GIT_JSON" "$HANDOFFS" \
  "$(rd state)" "$(rd status)" "$(rd conv_id)" "$(rd team_name)" "$(rd classification)" \
  "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)" <<'PY'
import json, os, sys
sd, out, ts, uuid, git_json, handoffs, state, status, conv, team, cls, boot = sys.argv[1:13]
agents = []
ad = os.path.join(sd, "agents")
if os.path.isdir(ad):
    agents = sorted(f for f in os.listdir(ad) if not f.endswith((".failed", ".json")))
marker = {
    "schema": "oshutdown/1",
    "saved_at": int(ts),
    "session_uuid": uuid,
    "boot_id": boot,
    "state_line": state,
    "status": status,
    "conv_id": conv,
    "classification": cls,
    "team_name": team,
    "teammates": agents,
    "handoff_files": [h for h in handoffs.split("\n") if h],
    "git": json.loads(git_json) if git_json and git_json != "null" else None,
    "resume_hint": "oresume: 이 마커가 있으면 PAUSE 토큰을 제거하고 handoff_files 내용을 재spawn 프롬프트에 넣는다. 재개 뒤 마커를 shutdown_marker.consumed.json 으로 바꾼다.",
}
tmp = os.path.join(out, ".marker.tmp")
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(marker, f, ensure_ascii=False, indent=1)
os.replace(tmp, os.path.join(out, "shutdown_marker.json"))
PY
[ -f "$OUT/shutdown_marker.json" ] || { echo "OSHUTDOWN_ERROR 마커 기록 실패" >&2; exit 2; }

# 4) 재기동 복원용 보존 사본(rp_save 는 재개 가능한 파이프라인일 때만 사본을 남긴다)
PRESERVED="no"
PDIR=""
RP="${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/resume_preserve.sh"
[ -f "$RP" ] || RP="${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/resume_preserve.sh"
if [ -f "$RP" ]; then
  # shellcheck disable=SC1090
  . "$RP"
  rp_save "$SD" shutdown
  LATEST="$SD/resume_preserve/latest.json"
  if [ -f "$LATEST" ] && grep -q '"reason":"shutdown"' "$LATEST" 2>/dev/null; then
    PDIR=$(sed -n 's/.*"dir": *"\([^"]*\)".*/\1/p' "$LATEST" | head -n 1)
    if [ -n "$PDIR" ] && [ -d "$PDIR" ]; then
      mkdir -p "$PDIR/shutdown" 2>/dev/null
      cp -p "$OUT/shutdown_marker.json" "$PDIR/shutdown/" 2>/dev/null
      cp -rp "$WIP" "$PDIR/shutdown/" 2>/dev/null
      for h in $HANDOFFS; do cp -p "$h" "$PDIR/shutdown/" 2>/dev/null; done
      PRESERVED="yes"
    fi
  fi
fi
[ "$PRESERVED" = "yes" ] || SKIPPED=1

python3 -B - "$OUT/shutdown_marker.json" "$PRESERVED" "$PDIR" "$SKIPPED" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
print("OSHUTDOWN_RESULT " + json.dumps({
    "marker": sys.argv[1], "preserved": sys.argv[2], "preserve_dir": sys.argv[3],
    "state": m["state_line"], "status": m["status"], "conv_id": m["conv_id"],
    "teammates": len(m["teammates"]), "handoffs": len(m["handoff_files"]),
    "git": m["git"], "skipped_any": sys.argv[4] == "1"}, ensure_ascii=False))
PY
[ "$SKIPPED" = "0" ] && exit 0
exit 3
