# TMUX 가 빠진 메인(데몬 bg-pty-host 세션)에서 팀원 swarm tmux 서버를 사용자 tmux 창으로 붙이는 공용 함수
#
# 배경 (계획서 §12-3, 2026-11-13 실측):
#   Claude Code 데몬이 bg-pty-host 를 띄울 때 자식 환경에서 TMUX·TMUX_PANE 만 빠지고 CAS_TMUX_SPAWNED=1 은 남는다.
#   그래서 메인은 팀원 pane 을 자기 창에 나누지 못하고, 팀원은 별도 서버 claude-swarm-<메인PID> 에만 생긴다.
#   사용자는 그 서버를 보지 못한다. 런처는 원인이 아니라 고칠 수 없으므로 hook 에서 사용자 소켓에 창을 하나 만들어
#   그 창이 swarm 서버에 attach 하게 한다.
#
# 동작 조건 (전부 참일 때만, 하나라도 아니면 무동작):
#   1. $TMUX 가 비었다            — tmux 안 메인은 원래대로 pane 분할이 보이므로 손대지 않는다
#   2. CAS_TMUX_SPAWNED=1          — cas 가 tmux 를 띄운 세션에서만(사용자 소켓이 있다는 전제)
#   3. PIPELINE_UUID 가 비었다     — 메인만. 팀원은 하지 않는다
#   4. swarm 소켓과 사용자 소켓이 둘 다 있고 서버가 살아 있다
#   5. 붙일 tmux 세션을 정확히 1곳으로 판별했다 — 사용자 소켓의 pane 중 자손에 claude 프로세스가 있고
#      그 프로세스 환경의 CLAUDE_AS_UUID 가 이 메인과 같고 TMUX_PANE 이 그 pane 인 곳(cas 가 실행마다 새로 정하는 값,
#      bg 메인도 그대로 물려받는다 — 2026-11-13 실측). 0곳이나 2곳 이상이면 어디에도 붙이지 않는다(fail-closed, 세션 격리).
#      -t 없이 new-window 를 부르면 tmux 가 최근 활성 세션을 골라 다른 Claude 세션 화면에 창이 끼었다(2026-11-13 실사고).
# 안전:
#   - 사용자 서버에는 새 창 1개(-d, 포커스 이동 없음)만 만든다. 기존 세션·창은 죽이거나 바꾸지 않는다.
#   - 같은 swarm 으로 두 번 만들지 않는다(세션 폴더 표식 swarm_view_<PID> + 같은 이름 창 존재 확인).
#   - 항상 rc=0, 무출력(fail-open). 실패해도 호출한 hook 을 막지 않는다.
#   - 세션 폴더는 자기 UUID 하위에만 표식을 쓴다(세션 격리 §(a)).
# dash 호환(POSIX sh 만): [[ ]]·배열·${var:0:n} 를 쓰지 않는다.
#
# 덮어쓰기(시험·특수 환경용):
#   SWARM_VIEW_MAIN_PID   메인 claude PID(기본: 조상 중 첫 claude 프로세스. 그것이 팀원·데몬이면 무동작)
#   SWARM_VIEW_SWARM_SOCKET swarm 소켓 이름(기본 claude-swarm-<메인PID>)
#   CAS_TMUX_SOCKET       사용자 소켓 이름(기본 claude-<메인 checkout 루트 이름>, cas 명명 규칙과 같다)
#
# 계약:
#   swarm_view_attach <UUID>   위 조건이면 창 team-<UUID 앞 8자> 를 만든다. 항상 rc=0

# 조상 프로세스 중 argv0 basename 이 claude 인 첫 PID 를 출력한다(없으면 rc=1)
_sv_main_pid() {
    if [ -n "${SWARM_VIEW_MAIN_PID:-}" ]; then
        case "$SWARM_VIEW_MAIN_PID" in ''|*[!0-9]*) return 1 ;; esac
        printf '%s\n' "$SWARM_VIEW_MAIN_PID"
        return 0
    fi
    _sv_p="$PPID"
    _sv_i=0
    while [ "$_sv_i" -lt 12 ]; do
        case "$_sv_p" in ''|*[!0-9]*|0|1) return 1 ;; esac
        _sv_a0=$(tr '\0' '\n' < "/proc/$_sv_p/cmdline" 2>/dev/null | head -n 1)
        # claude 바이너리는 argv0 이 'claude' 이거나 설치 경로 '.../claude/versions/<판>' 이다(2026-11-13 실측)
        _sv_hit=0
        case "${_sv_a0##*/}" in claude) _sv_hit=1 ;; esac
        case "$_sv_a0" in */claude/versions/*) _sv_hit=1 ;; esac
        if [ "$_sv_hit" = 1 ]; then
            # 첫 claude 조상이 팀원(--agent-id)·데몬 계열이면 메인이 아니다 — 더 올라가지 않고 무동작
            _sv_cl=" $(tr '\0' ' ' < "/proc/$_sv_p/cmdline" 2>/dev/null) "
            case "$_sv_cl" in
                *" --agent-id "*|*" bg-pty-host "*|*" bg-spare "*|*" daemon "*) return 1 ;;
            esac
            printf '%s\n' "$_sv_p"
            return 0
        fi
        _sv_p=$(awk '/^PPid:/{print $2}' "/proc/$_sv_p/status" 2>/dev/null)
        _sv_i=$((_sv_i + 1))
    done
    return 1
}

# 사용자 소켓 이름 — CAS_TMUX_SOCKET 또는 claude-<메인 checkout 루트 basename>
_sv_user_socket() {
    if [ -n "${CAS_TMUX_SOCKET:-}" ]; then
        printf '%s\n' "$CAS_TMUX_SOCKET"
        return 0
    fi
    _sv_dir="${CLAUDE_PROJECT_DIR:-$PWD}"
    _sv_gcd=$(git -C "$_sv_dir" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
    if [ -n "$_sv_gcd" ]; then
        _sv_root=$(dirname "$_sv_gcd")
    else
        _sv_root="$_sv_dir"
    fi
    _sv_name=$(basename "$_sv_root")
    [ -n "$_sv_name" ] || return 1
    printf 'claude-%s\n' "$_sv_name"
}

# 사용자 소켓($1)에서 이 메인을 띄운 cas pane 의 tmux 세션 id 를 출력한다. 정확히 1곳일 때만 rc=0, 아니면 rc=1
_sv_target_session() {
    _sv_tu="$1"
    _sv_as="${CLAUDE_AS_UUID:-}"
    case "$_sv_as" in ''|*[!0-9a-f-]*) return 1 ;; esac
    _sv_tab=$(ps -eo pid=,ppid= 2>/dev/null) || return 1
    _sv_panes=$(env -u TMUX -u TMUX_PANE tmux -L "$_sv_tu" list-panes -a -F '#{pane_id} #{pane_pid} #{session_id}' 2>/dev/null) || return 1
    _sv_hits=$(printf '%s\n' "$_sv_panes" | while read -r _sv_pn _sv_pp _sv_sid; do
        case "$_sv_pp" in ''|*[!0-9]*) continue ;; esac
        # pane 프로세스와 그 자손 PID 를 나열한다
        for _sv_d in $(printf '%s\n' "$_sv_tab" | awk -v r="$_sv_pp" '
            { k[$2] = k[$2] " " $1 }
            END {
                st = r
                while (st != "") {
                    sub(/^ +/, "", st); i = index(st, " ")
                    if (i == 0) { p = st; st = "" } else { p = substr(st, 1, i - 1); st = substr(st, i + 1) }
                    if (p == "" || (p in seen)) continue
                    seen[p] = 1; print p
                    if (p in k) st = st k[p]
                }
            }'); do
            _sv_a0=$(tr '\0' '\n' 2>/dev/null < "/proc/$_sv_d/cmdline" | head -n 1)
            _sv_hit=0
            case "${_sv_a0##*/}" in claude) _sv_hit=1 ;; esac
            case "$_sv_a0" in */claude/versions/*) _sv_hit=1 ;; esac
            [ "$_sv_hit" = 1 ] || continue
            _sv_ev=$(tr '\0' '\n' 2>/dev/null < "/proc/$_sv_d/environ")
            printf '%s\n' "$_sv_ev" | grep -qxF "CLAUDE_AS_UUID=$_sv_as" || continue
            printf '%s\n' "$_sv_ev" | grep -qxF "TMUX_PANE=$_sv_pn" || continue
            printf '%s\n' "$_sv_sid"
            break
        done
    done | sort -u)
    [ -n "$_sv_hits" ] || return 1
    [ "$(printf '%s\n' "$_sv_hits" | wc -l)" -eq 1 ] || return 1
    printf '%s\n' "$_sv_hits"
}

swarm_view_attach() {
    _sv_uuid="${1:-}"
    [ -z "${TMUX:-}" ] || return 0
    [ "${CAS_TMUX_SPAWNED:-}" = "1" ] || return 0
    [ -z "${PIPELINE_UUID:-}" ] || return 0
    command -v tmux >/dev/null 2>&1 || return 0
    case "$_sv_uuid" in
        [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]-*) ;;
        *) return 0 ;;
    esac
    case "$_sv_uuid" in */*|*..*) return 0 ;; esac

    _sv_pid=$(_sv_main_pid) || return 0
    _sv_sockdir="${TMUX_TMPDIR:-/tmp}/tmux-$(id -u)"
    _sv_swarm="${SWARM_VIEW_SWARM_SOCKET:-claude-swarm-$_sv_pid}"
    _sv_user=$(_sv_user_socket) || return 0
    case "$_sv_swarm$_sv_user" in */*) return 0 ;; esac
    [ "$_sv_swarm" != "$_sv_user" ] || return 0
    [ -S "$_sv_sockdir/$_sv_swarm" ] || return 0
    [ -S "$_sv_sockdir/$_sv_user" ] || return 0
    env -u TMUX -u TMUX_PANE tmux -L "$_sv_swarm" has-session >/dev/null 2>&1 || return 0
    env -u TMUX -u TMUX_PANE tmux -L "$_sv_user" has-session >/dev/null 2>&1 || return 0

    _sv_win="team-$(printf '%.8s' "$_sv_uuid")"
    _sv_sdir="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/$_sv_uuid"
    _sv_mark="$_sv_sdir/swarm_view_$_sv_pid"
    [ -e "$_sv_mark" ] && return 0
    if env -u TMUX -u TMUX_PANE tmux -L "$_sv_user" list-windows -a -F '#{window_name}' 2>/dev/null | grep -qxF "$_sv_win"; then
        [ -d "$_sv_sdir" ] && : > "$_sv_mark" 2>/dev/null
        return 0
    fi
    _sv_tgt=$(_sv_target_session "$_sv_user") || return 0
    case "$_sv_tgt" in \$[0-9]*) ;; *) return 0 ;; esac
    if env -u TMUX -u TMUX_PANE tmux -L "$_sv_user" new-window -d -t "$_sv_tgt:" -n "$_sv_win" \
        "env -u TMUX -u TMUX_PANE tmux -L '$_sv_swarm' attach" >/dev/null 2>&1; then
        [ -d "$_sv_sdir" ] && : > "$_sv_mark" 2>/dev/null
    fi
    return 0
}
