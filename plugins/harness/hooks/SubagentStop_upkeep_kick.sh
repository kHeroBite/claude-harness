#!/bin/bash
# 팀원 종료(SubagentStop) 때 session_upkeep.py 를 분리 기동하는 독립 hook(판정·출력 없음, 항상 exit 0)
#
# 동작: 입력에 agent_id 가 있는 팀원 종료일 때만, 조상 프로세스 argv 의 --parent-session-id(36자 UUID)로
#       자기 세션을 찾아 session_upkeep.py 를 nice·ionice·nohup·setsid 로 분리 기동한다(기다리지 않는다).
#       호출 주기는 session_upkeep 의 --min-interval(기본 120초) 스로틀이 정한다.
# 안전: 판정·차단·stdout 출력 없음. UUID 를 못 구하거나 세션 폴더·스크립트가 없으면 아무것도 하지 않는다.
#       자기 세션 폴더만 확인하고 다른 세션 폴더는 읽지도 쓰지도 않는다. 실패는 전부 무시한다.
# 시험용 env: UK_PROC_ROOT, UK_START_PID, UK_UPKEEP_SCRIPT, UK_MIN_INTERVAL

trap 'exit 0' ERR
exec >/dev/null 2>&1

INPUT=""
IFS= read -r -d '' -t 3 INPUT || true   # EOF 에서 rc=1 이 정상이다(ERR trap 회피)
[[ -n "$INPUT" ]] || exit 0

# 팀원(서브에이전트) 종료 입력만 대상이다 — agent_id 가 없으면 메인 세션이므로 통과
re_aid='"agent_id"[[:space:]]*:[[:space:]]*"[^"]+'
[[ $INPUT =~ $re_aid ]] || exit 0

# 소속 세션 UUID: 조상 argv 의 --parent-session-id 값을 내장 명령만으로 찾는다
PR=${UK_PROC_ROOT:-/proc}
p=${UK_START_PID:-$PPID}
UUID=""
for _ in 1 2 3 4 5 6 7 8; do
  [[ "$p" =~ ^[0-9]+$ ]] && (( p > 1 )) || break
  mapfile -d '' -t ARGV 2>/dev/null < "$PR/$p/cmdline" || break
  for (( i = 0; i + 1 < ${#ARGV[@]}; i++ )); do
    [[ "${ARGV[i]}" == "--parent-session-id" ]] && { UUID=${ARGV[i+1]}; break 2; }
  done
  read -r STAT 2>/dev/null < "$PR/$p/stat" || break
  STAT=${STAT##*) }
  read -r _S p _R <<< "$STAT" || break
done
[[ $UUID =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || exit 0

SD="$HOME/.claude/session-env/$UUID"
[[ -d "$SD" ]] || exit 0
SCRIPT=${UK_UPKEEP_SCRIPT:-${HARNESS_HOME:-$HOME/.harness}/current/scripts/session_upkeep.py}
[[ -f "$SCRIPT" ]] || exit 0

CMD=(nice -n 19)
command -v ionice >/dev/null 2>&1 && CMD=(ionice -c3 nice -n 19)
CMD+=(python3 -B "$SCRIPT" --uuid "$UUID" --min-interval "${UK_MIN_INTERVAL:-120}")
re_cwd='"cwd"[[:space:]]*:[[:space:]]*"(/[^"\\]*)"'
if [[ $INPUT =~ $re_cwd && -d "${BASH_REMATCH[1]}" ]]; then
  CMD+=(--cwd "${BASH_REMATCH[1]}")
fi

cd "$SD" 2>/dev/null || exit 0
nohup setsid "${CMD[@]}" </dev/null >/dev/null 2>&1 &
exit 0
