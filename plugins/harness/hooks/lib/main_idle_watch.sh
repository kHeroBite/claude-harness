#!/bin/bash
# 메인이 파이프라인 진행 중(state≠IDLE 또는 auto=ON) 턴을 끝낸 뒤 일정 시간 활동이 없으면 ntfy 를 1회 보내는 1회성 지연 프로세스
# 사용법:
#   main_idle_watch.sh launch <SD> <transcript_path> <project_dir>   — Stop.sh 가 동기로 부른다(빠르게 끝난다)
#       부모 체인에서 claude 실행 파일 첫 조상 pid 를 찾고(lib 선례 main_ask_state.sh _chain_scan — $PPID 는 time_budget.sh 래퍼라 쓰지 않는다),
#       --agent-id(팀원 프로세스)를 만나면 무동작. 못 찾으면 무동작(세션 종료를 판정할 수 없으면 알림을 보내지 않는다).
#       시험용: MAIN_IDLE_CLAUDE_PID 가 숫자면 체인 탐색 대신 그 값을 쓴다.
#       찾으면 setsid -f /bin/bash <이 파일> run ... </dev/null >/dev/null 2>&1 로 분리 기동한다.
#   main_idle_watch.sh run <SD> <transcript_path> <project_dir> <claude_pid>   — 워커 본체
# 워커 절차:
#   a. <SD>/idle_watch.pid 의 이전 pid 는 /proc/<pid>/cmdline 에 main_idle_watch.sh 와 자기 SD 가 둘 다 있을 때만 프로세스 그룹째 TERM.
#      아니면 죽이지 않는다. 그 뒤 자기 pid 를 기록한다(세션당 1개만 생존).
#   b. 기준점: last_prompt_epoch 는 기동 즉시, 트랜스크립트(크기.mtime)는 MAIN_IDLE_SETTLE_SEC(기본 20초) 유예 뒤에 잡는다.
#      Stop hook 이 끝난 뒤 하네스가 트랜스크립트에 stop_hook_summary 줄을 더 쓰므로 즉시 잡으면 매번 active 로 끝난다.
#   c. MAIN_IDLE_POLL_SEC(기본 30초)마다: claude_pid 사망 → session_gone 무발송 종료, 트랜스크립트·last_prompt_epoch 변화 → active 무발송 종료.
#   d. 기동 후 MAIN_IDLE_ALERT_SEC(기본 1800초)가 지나면: state 가 IDLE 이고 auto≠ON → skip idle, <SD>/ask_wait 있음 → skip ask_wait
#      (질문 대기는 ask_notify_worker 가 담당). 아니면 <SD>/idle_watch/ntfy_payload.json 작성 → lib/ntfy_send.sh 1회 → 종료(반복 없음).
#      MAIN_IDLE_DRYRUN 또는 NTFY_DRYRUN 이 비어 있지 않고 0 이 아니면 --dry-run. 시험용 발송기 교체 MAIN_IDLE_NTFY_SEND.
# 기록: <SD>/logs/main_idle_watch.log 1줄씩. 화면 출력 없음. 자기 <SD> 만 쓴다. 데몬이 아니다(Stop 마다 재무장, L-402).

MODE="${1:-}"
SELF="${BASH_SOURCE[0]}"
LIB_DIR="${SELF%/*}"; [ "$LIB_DIR" = "$SELF" ] && LIB_DIR=.

_num() { case "$1" in ""|*[!0-9]*) printf '%s' "$2";; *) printf '%s' "$1";; esac; }

if [ "$MODE" = launch ]; then
  SD="${2:-}"; TRP="${3:-}"; PROJ="${4:-}"
  exec </dev/null >/dev/null 2>&1
  [ -n "$SD" ] && [ -d "$SD" ] || exit 0
  CPID=""
  case "${MAIN_IDLE_CLAUDE_PID:-}" in
    ""|*[!0-9]*)
      pid=$$
      for i in 1 2 3 4 5 6 7 8; do
        case "$pid" in ""|0|1|*[!0-9]*) break;; esac
        if [ -r "/proc/$pid/cmdline" ]; then
          first=""
          while IFS= read -r -d '' a; do
            [ -z "$first" ] && first="$a"
            [ "$a" = "--agent-id" ] && exit 0
          done < "/proc/$pid/cmdline"
          case "$first" in claude|*/claude|*/claude/versions/*) CPID="$pid"; break;; esac
        fi
        read -r s < "/proc/$pid/stat" 2>/dev/null || break
        s="${s##*) }"
        read -r _ ppid _ <<<"$s"
        pid="$ppid"
      done ;;
    *) CPID="$MAIN_IDLE_CLAUDE_PID" ;;
  esac
  mkdir -p "$SD/logs" 2>/dev/null
  if [ -z "$CPID" ]; then
    printf '%s launch skip no_claude_pid\n' "$(date +%Y-%m-%dT%H:%M:%S)" >> "$SD/logs/main_idle_watch.log" 2>/dev/null
    exit 0
  fi
  command -v setsid >/dev/null 2>&1 || exit 0
  setsid -f /bin/bash "$SELF" run "$SD" "$TRP" "$PROJ" "$CPID" </dev/null >/dev/null 2>&1
  exit 0
fi

[ "$MODE" = run ] || exit 0
SD="${2:-}"; TRP="${3:-}"; PROJ="${4:-}"; CPID="${5:-}"
exec </dev/null >/dev/null 2>&1
[ -n "$SD" ] && [ -d "$SD" ] || exit 0
case "$CPID" in ""|*[!0-9]*) exit 0;; esac
LOGD="$SD/logs"; IW="$SD/idle_watch"; PIDF="$SD/idle_watch.pid"
mkdir -p "$LOGD" "$IW" 2>/dev/null

_log() {
  local ts
  printf -v ts '%(%Y-%m-%dT%H:%M:%S)T' -1
  printf '%s pid=%s %s\n' "$ts" "$$" "$1" >> "$LOGD/main_idle_watch.log" 2>/dev/null
  return 0
}
SLEEP_PID=""
_drop_pid() { local p; [ -r "$PIDF" ] && read -r p < "$PIDF"; [ "${p:-}" = "$$" ] && rm -f "$PIDF" 2>/dev/null; return 0; }
trap '[ -n "$SLEEP_PID" ] && kill "$SLEEP_PID" 2>/dev/null; _log "killed"; _drop_pid; exit 0' TERM INT HUP

# a. 이전 워커 정리 — cmdline 이 이 스크립트 + 자기 SD 일 때만
if [ -r "$PIDF" ]; then
  read -r OLD < "$PIDF" 2>/dev/null
  case "${OLD:-}" in ""|*[!0-9]*) OLD="";; esac
  if [ -n "$OLD" ] && [ "$OLD" != "$$" ] && [ -r "/proc/$OLD/cmdline" ]; then
    CL=$(tr '\0' ' ' < "/proc/$OLD/cmdline" 2>/dev/null)
    case "$CL" in
      *main_idle_watch.sh*" $SD "*) kill -TERM -- "-$OLD" 2>/dev/null || kill -TERM "$OLD" 2>/dev/null; _log "replaced old=$OLD"; for _w in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do [ -d "/proc/$OLD" ] || break; sleep 0.2; done ;;
      *) _log "keep_foreign old=$OLD" ;;
    esac
  fi
fi
printf '%s\n' "$$" > "$PIDF" 2>/dev/null

ALERT=$(_num "${MAIN_IDLE_ALERT_SEC:-}" 1800)
POLL=$(_num "${MAIN_IDLE_POLL_SEC:-}" 30); [ "$POLL" = 0 ] && POLL=30
SETTLE=$(_num "${MAIN_IDLE_SETTLE_SEC:-}" 20)
_lpe() { stat -c %Y "$SD/last_prompt_epoch" 2>/dev/null || printf none; }
_trs() { [ -n "$TRP" ] && stat -c '%s.%Y' "$TRP" 2>/dev/null || printf none; }
_nap() { sleep "$1" & SLEEP_PID=$!; wait "$SLEEP_PID"; SLEEP_PID=""; }
_alive() { [ -d "/proc/$CPID" ] || { _log "skip session_gone claude_pid=$CPID"; _drop_pid; exit 0; }; }

printf -v T0 '%(%s)T' -1
LPE0=$(_lpe)
_log "start alert=${ALERT}s poll=${POLL}s settle=${SETTLE}s claude_pid=$CPID"

# b. 유예 — 이 동안 트랜스크립트 변화는 Stop 직후 하네스 기록이므로 보지 않는다
[ "$SETTLE" -gt 0 ] && _nap "$SETTLE"
_alive
[ "$(_lpe)" = "$LPE0" ] || { _log "active last_prompt_epoch"; _drop_pid; exit 0; }
TRS0=$(_trs)

# c. 감시
while :; do
  printf -v NOW '%(%s)T' -1
  [ $((NOW - T0)) -ge "$ALERT" ] && break
  _nap "$POLL"
  _alive
  [ "$(_lpe)" = "$LPE0" ] || { _log "active last_prompt_epoch"; _drop_pid; exit 0; }
  [ "$(_trs)" = "$TRS0" ] || { _log "active transcript"; _drop_pid; exit 0; }
done

# d. 기한 도달 — 최종 판정 후 1회 발송
ST=""; [ -r "$SD/state" ] && read -r ST _ < "$SD/state"
AUTO=$(tr -d '[:space:]' < "$SD/auto" 2>/dev/null)
if [ "$AUTO" != ON ] && { [ -z "$ST" ] || [ "$ST" = IDLE ]; }; then _log "skip idle state=${ST:-none}"; _drop_pid; exit 0; fi
if [ -f "$SD/ask_wait" ]; then _log "skip ask_wait"; _drop_pid; exit 0; fi
command -v jq >/dev/null 2>&1 || { _log "skip no_jq"; _drop_pid; exit 0; }
TITLE=""; [ -r "$SD/work_title" ] && IFS= read -r TITLE < "$SD/work_title"
TITLE="${TITLE//$'\r'/}"; TITLE="${TITLE:0:80}"; [ -n "$TITLE" ] || TITLE="이름 미상"
MIN=$(( (NOW - T0) / 60 ))
jq -n --arg t "💤 메인 유휴 ${MIN}분" --arg m "세션: ${TITLE}, 단계: ${ST:-미상}${AUTO:+ (auto=$AUTO)}" \
  '{title:$t, message:$m, tags:["zzz"], priority:4}' > "$IW/ntfy_payload.json" 2>/dev/null \
  || { _log "skip payload_fail"; _drop_pid; exit 0; }
SENDER="${MAIN_IDLE_NTFY_SEND:-}"
[ -n "$SENDER" ] && [ -f "$SENDER" ] || SENDER="$LIB_DIR/ntfy_send.sh"
[ -f "$SENDER" ] || { _log "skip no_ntfy_send"; _drop_pid; exit 0; }
DRY=""
for v in "${MAIN_IDLE_DRYRUN:-}" "${NTFY_DRYRUN:-}"; do [ -n "$v" ] && [ "$v" != 0 ] && DRY="--dry-run"; done
SID="${SD%/}"; SID="${SID##*/}"
ARGS=(--session-dir "$IW" --session-id "$SID")
[ -n "$PROJ" ] && [ -d "$PROJ" ] && ARGS+=(--project-dir "$PROJ")
[ -n "$DRY" ] && ARGS+=("$DRY")
OUT=$(bash "$SENDER" "${ARGS[@]}" 2>&1); RC=$?
OUT="${OUT//$'\n'/ }"
_log "sent rc=$RC ${DRY:+dry-run }out=${OUT:0:1500}"
_drop_pid
exit 0
