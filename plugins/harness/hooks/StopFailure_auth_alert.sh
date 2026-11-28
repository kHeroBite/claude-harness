#!/bin/bash
# 인증 만료(StopFailure) 시 ntfy 로 재로그인 안내를 보내는 hook
#
# 입력(stdin JSON, 공식 문서 확인): session_id, hook_event_name, error, error_details, last_assistant_message
# 발송 조건: error 가 authentication_failed 또는 oauth_org_not_allowed 일 때만(matcher 와 별개로 재확인).
# 중복 방지: 자기 session-env/<session_id>/auth_alert_ts 마커 10분 이내면 무동작.
# 환경변수: AUTH_ALERT_DRYRUN=1 이면 실제 발송·마커 기록 없이 판정과 페이로드만 출력한다.
# 항상 exit 0. 실패는 logs/auth_alert.log(release 판 트리에서는 <하네스 홈>/logs) 에 1줄. 본문에 토큰·UUID·경로를 넣지 않는다.

HOOK_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LOG_DIR="$HOOK_DIR/logs"
# legacy 는 위 리터럴 그대로, release(판 트리) 일 때만 해석 모듈 값(<하네스 홈>/logs). 해석 실패 시 리터럴(B3, ADR-092).
_AA_M=
if [ -f "$HOOK_DIR/lib/harness_paths.sh" ] && . "$HOOK_DIR/lib/harness_paths.sh" 2>/dev/null && hp_mode -v _AA_M 2>/dev/null && [ "$_AA_M" = release ]; then
  hp_logs_dir -v LOG_DIR 2>/dev/null || LOG_DIR="$HOOK_DIR/logs"
fi
LOG="$LOG_DIR/auth_alert.log"
DRY="${AUTH_ALERT_DRYRUN:-0}"

_log() { mkdir -p "$LOG_DIR" 2>/dev/null; printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" >>"$LOG" 2>/dev/null; }
_out() { [ "$DRY" = 1 ] && printf '%s\n' "$1"; return 0; }

# rate_limit(모델 한도 정지) 분기. 팀원(agent_id)도 발송한다. 중복 마커 30분.
# 세션 이름은 PIPELINE_UUID 쪽 work_title 을 읽기만 한다(형식 무효면 자기 sid, 없으면 이름 미상).
_rate_main() {
  local sid="$1" aid="$2" cfg="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
  case "$sid" in ''|*[!A-Za-z0-9_-]*) _log "SKIP rate session_id 무효"; _out "RATE_ALERT_SKIP session_id 무효"; return 0 ;; esac
  local puid="${PIPELINE_UUID:-}" base who
  case "$puid" in ''|*[!A-Za-z0-9_-]*) puid="$sid" ;; esac
  base="$cfg/session-env/$puid"
  who="${aid%%@*}"
  who=$(printf '%s' "$who" | python3 -I -c 'import re,sys;s="".join(re.findall(r"[A-Za-z0-9_.\uAC00-\uD7A3-]",sys.stdin.read()));print(s.encode()[:40].decode("utf-8","ignore"),end="")')
  if [ -z "$who" ]; then
    if [ "$puid" != "$sid" ]; then who="팀원"; else who="main"; fi
  fi
  local marker="$base/rate_alert_ts_$who" now last
  now=$(date +%s)
  if [ -f "$marker" ]; then
    last=$(tr -dc '0-9' <"$marker" 2>/dev/null)
    if [ -n "$last" ] && [ $((now - last)) -lt 1800 ]; then
      _out "RATE_ALERT_SKIP 30분 내 중복"; return 0
    fi
  fi
  local title="" when msg
  [ -f "$base/work_title" ] && title=$(head -c 80 "$base/work_title" 2>/dev/null | tr -d '\r\n')
  if [ -z "$title" ] && [ "$base" != "$cfg/session-env/$sid" ] && [ -f "$cfg/session-env/$sid/work_title" ]; then
    title=$(head -c 80 "$cfg/session-env/$sid/work_title" 2>/dev/null | tr -d '\r\n')
  fi
  [ -n "$title" ] || title="이름 미상"
  when=$(date '+%Y-%m-%d %H:%M')
  msg="모델 사용 한도로 작업이 멈췄습니다 — 세션: ${title} / 팀원: ${who} / ${when}."
  local pdir
  pdir=$(mktemp -d 2>/dev/null) || { _log "FAIL mktemp"; return 0; }
  jq -cn --arg m "$msg" '{title:"⏸ 모델 한도 정지", message:$m, tags:["pause_button"]}' >"$pdir/ntfy_payload.json" 2>/dev/null
  local proj res rc
  proj="${HOOK_DIR%/.claude/hooks}"
  local args=(--session-dir "$pdir" --project-dir "$proj" --session-id "$sid")
  [ "$DRY" = 1 ] && args+=(--dry-run)
  res=$(bash "$HOOK_DIR/lib/ntfy_send.sh" "${args[@]}" 2>&1); rc=$?
  rm -rf "$pdir" 2>/dev/null
  if [ "$DRY" = 1 ]; then
    printf 'RATE_ALERT_SEND rc=%s marker=%s\n%s\n' "$rc" "$marker" "$res"
    return 0
  fi
  if [ "$rc" = 0 ]; then
    [ -d "$base" ] && printf '%s\n' "$now" >"$marker" 2>/dev/null
    _log "OK 발송 error=rate_limit who=$who"
  else
    _log "FAIL ntfy rc=$rc error=rate_limit"
  fi
  return 0
}

main() {
  command -v jq >/dev/null 2>&1 || { _log "SKIP jq 없음"; return 0; }
  local in err sid aid
  in=$(cat 2>/dev/null)
  err=$(printf '%s' "$in" | jq -r '.error // empty' 2>/dev/null)
  sid=$(printf '%s' "$in" | jq -r '.session_id // empty' 2>/dev/null)
  aid=$(printf '%s' "$in" | jq -r '.agent_id // empty' 2>/dev/null)
  case "$err" in
    rate_limit) _rate_main "$sid" "$aid"; return 0 ;;
    authentication_failed|oauth_org_not_allowed) ;;
    *) _out "AUTH_ALERT_SKIP 유형 무관(${err:-없음})"; return 0 ;;
  esac
  if [ -n "$aid" ]; then _out "AUTH_ALERT_SKIP 서브에이전트"; return 0; fi
  case "$sid" in ''|*[!A-Za-z0-9_-]*) _log "SKIP session_id 무효"; _out "AUTH_ALERT_SKIP session_id 무효"; return 0 ;; esac

  local cfg="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
  local sdir="$cfg/session-env/$sid"
  local marker="$sdir/auth_alert_ts" now last
  now=$(date +%s)
  if [ -f "$marker" ]; then
    last=$(tr -dc '0-9' <"$marker" 2>/dev/null)
    if [ -n "$last" ] && [ $((now - last)) -lt 600 ]; then
      _out "AUTH_ALERT_SKIP 10분 내 중복"; return 0
    fi
  fi

  # 세션 이름·프로필명(없으면 미상). 경로·UUID 는 쓰지 않는다.
  local title prof when msg
  title=""
  [ -f "$sdir/work_title" ] && title=$(head -c 80 "$sdir/work_title" 2>/dev/null | tr -d '\r\n')
  [ -n "$title" ] || title="이름 미상"
  prof="${CLAUDE_PROFILE_NAME:-미상}"
  when=$(date '+%Y-%m-%d %H:%M')
  msg="cas 로그인 만료 — 세션: ${title} / 프로필: ${prof} / ${when}. 해당 세션에서 /login 으로 재로그인하세요."

  local pdir
  pdir=$(mktemp -d 2>/dev/null) || { _log "FAIL mktemp"; return 0; }
  jq -cn --arg m "$msg" '{title:"🔑 로그인 만료", message:$m, tags:["key"]}' >"$pdir/ntfy_payload.json" 2>/dev/null
  local proj res rc
  proj="${HOOK_DIR%/.claude/hooks}"
  local args=(--session-dir "$pdir" --project-dir "$proj" --session-id "$sid")
  [ "$DRY" = 1 ] && args+=(--dry-run)
  res=$(bash "$HOOK_DIR/lib/ntfy_send.sh" "${args[@]}" 2>&1); rc=$?
  rm -rf "$pdir" 2>/dev/null
  if [ "$DRY" = 1 ]; then
    printf 'AUTH_ALERT_SEND rc=%s\n%s\n' "$rc" "$res"
    return 0
  fi
  if [ "$rc" = 0 ]; then
    [ -d "$sdir" ] && printf '%s\n' "$now" >"$marker" 2>/dev/null
    _log "OK 발송 error=$err"
  else
    _log "FAIL ntfy rc=$rc error=$err"
  fi
  return 0
}

main
exit 0
