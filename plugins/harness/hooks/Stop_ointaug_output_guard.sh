#!/bin/bash
# ointaug 호출 뒤 화면 텍스트에 필수 항목 라벨이 없으면 턴 종료를 막는 Stop hook (F-INTAUG-4)
#
# 배경: 2026-09-13 축소 사고 뒤 문서 절과 F-INTAUG-2(마커 검사)를 넣었지만, 10월 이후 출력 약 193건에서
#   사용자 의도·확장 키워드가 거의 0건이었다. 마커는 화면을 증명하지 못한다. 이 hook 은 마커를 보지 않고
#   transcript 와 last_assistant_message 의 어시스턴트 텍스트만 대조한다.
#
# 공식 근거: https://code.claude.com/docs/en/hooks.md "Stop input"·"Stop decision control".
#   last_assistant_message 는 최종 응답 텍스트이고, transcript 는 Stop 시점에 마지막 메시지를 포함한다는 보장이 없다.
#   그래서 두 곳을 합쳐 대조한다.
#
# 판정 대상: 마지막 Skill(ointaug) 호출 1건. 그 호출을 연 입력 뒤 같은 턴의 어시스턴트 텍스트(호출 앞·뒤)에 필수 라벨이 모두 있어야 한다.
#   호출 앞 텍스트(L-1461): 형식 블록을 호출 앞이나 연속 호출 사이에 놓아도 화면에는 있으므로 인정한다. 이전 턴 텍스트는 보지 않는다.
# 통과: 팀에이전트(agent_id·PIPELINE_UUID·부모 체인) / 호출 없음 / 호출 뒤 새 턴이 열림 /
#   /ox·팀원 메시지·시스템 알림·타 세션 통지로 열린 턴 / compact 경계 / 파싱 실패·입력 이상(fail-open, 로그만).
# 교착 방지: tool_use_id 서명별 2회 차단 뒤 3회차 통과. 통과한 서명은 ointaug_output_escaped 에 남겨 다시 막지 않는다.
#   stop_hook_active 로 바로 통과시키지 않는다. 그렇게 하면 차단 직후 보강 없이 끝내도 통과하기 때문이다.
#   이 서명 상한과 공식 8회 연속 상한이 무한 차단을 막는다.
# 비상 스위치 없음: 에이전트가 만들 수 있는 파일은 우회로가 된다. 과차단이면 2회 뒤 탈출한다.
# 한계: 라벨 존재만 본다. 값의 품질은 판정하지 못한다. 연속 호출의 앞선 호출 누락은 잡지 못한다. 3회차 탈출구가 있다.
# 판정 lib(2026-11-11, conv_179437747610 (4c)): 판정 함수는 lib/ointaug_judge.py 공유본을 쓴다(F-INTAUG-5 와 같은 규칙).
#   탐색 순서와 fail-open 은 맨 아래 실행부 주석 참조. 판정 결과·로그 문구·카운터·차단 동작은 옛 사본과 같다
#   (tests/test_ointaug_judge.sh DIFF-STOP-CUR 가 기준 커밋 bd43d7e1 의 옛 출력과 바이트 비교).

set -u

command -v jq >/dev/null 2>&1 || exit 0
command -v python3 >/dev/null 2>&1 || exit 0

INPUT="$(cat 2>/dev/null)" || exit 0
[[ -z "$INPUT" ]] && exit 0

if ! printf '%s' "$INPUT" | jq -e 'type == "object"' >/dev/null 2>&1; then
    _LOGD="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/logs"
    mkdir -p "$_LOGD" 2>/dev/null
    printf '%s BAD_STDIN\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" >> "${_LOGD}/ointaug_output_guard.log" 2>/dev/null
    exit 0
fi

AID="$(printf '%s' "$INPUT" | jq -r '.agent_id // empty' 2>/dev/null)" || exit 0
[[ -n "$AID" ]] && exit 0
UUID="$(printf '%s' "$INPUT" | jq -r '.session_id // empty' 2>/dev/null)" || exit 0
[[ "$UUID" =~ ^[0-9A-Za-z-]+$ ]] || exit 0
if [[ -n "${PIPELINE_UUID:-}" && "${PIPELINE_UUID}" != "$UUID" ]]; then
    exit 0
fi
if source "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib/chain_agent.sh" 2>/dev/null && chain_agent_resolve 2>/dev/null; then
    exit 0
fi

# 자기 세션 디렉터리에만 쓴다. 없으면 서명 카운터를 둘 곳이 없으므로 통과한다.
SD=""
for _d in "${CLAUDE_CONFIG_DIR:-}/session-env/${UUID}" "${HOME}/.claude/session-env/${UUID}"; do
    [[ -d "$_d" ]] || continue
    [[ -z "$SD" ]] && SD="$_d"
    if [[ -f "${_d}/state" ]]; then SD="$_d"; break; fi
done
[[ -z "$SD" ]] && exit 0
# [INTAUG3-MIDTURN] 메인 턴 종료 시각 — UPS 가 turn_tool_at 과 비교해 턴 중 입력을 가린다. F-INTAUG-4 판정과 무관하다.
: > "$SD/turn_stop_at" 2>/dev/null || true

# [F-OTEAM] 텍스트로만 답하고 끝내는 경로를 막는다. 인자 없는 호출은 취소가 정상 종료이므로 막지 않고 표식만 지운다.
#   이 판정은 Skill 호출 전에 끝낸 턴도 잡는다. 2회 뒤 통과는 위 F-INTAUG-4 와 같은 교착 방지다.
if [[ -f "$SD/oteam_required" && ! -f "$SD/oteam_spawned" ]]; then
    if [[ "$(head -c 5 "$SD/oteam_required" 2>/dev/null)" == "noarg" ]]; then
        rm -f "$SD/oteam_required" "$SD/oteam_stop_count" 2>/dev/null
    else
        _OT_N="$(head -c 4 "$SD/oteam_stop_count" 2>/dev/null)"
        [[ "$_OT_N" =~ ^[0-9]+$ ]] || _OT_N=0
        if (( _OT_N >= 2 )); then
            rm -f "$SD/oteam_required" "$SD/oteam_stop_count" 2>/dev/null
            mkdir -p "$SD/logs" 2>/dev/null
            printf '%s ESCAPE sid=%s\n' "$(date -Iseconds)" "$UUID" >> "$SD/logs/oteam_gate.log" 2>/dev/null
        else
            printf '%s' "$((_OT_N + 1))" > "$SD/oteam_stop_count" 2>/dev/null
            jq -cn --arg r "⛔ [F-OTEAM] /oteam 요구사항이 팀에이전트에 넘어가지 않았다($((_OT_N + 1))/2). Skill('oteam') 절차대로 Agent 를 호출하라. 막혔다면 차단 문구를 사용자에게 보고하고 끝내라. 메인이 직접 처리하지 않는다." '{decision:"block",reason:$r}'
            exit 2
        fi
    fi
fi

# [OIA-HYBRID] 전문 적재 표식·경량 증표 유효 판정(ADR-079). 스위치(lib/oia_hybrid.json)는 읽지 않는다 —
#   스위치를 끈 뒤 남은 경량 증표는 다음 입력의 ointaug_required 갱신으로 무효가 된다.
#   full_valid: oia_full_loaded 가 일반 파일·비링크 AND oia 스킬 본문(이 스크립트 위치 기준 ../skills/oia/SKILL.md)보다 새것(본문이 없으면 거짓)
#               AND oia_ctx_reset 이 없거나 그보다 엄격히 새것(같은 mtime·링크·일반 파일 아님은 거짓).
#   lite_valid: oia_lite_invoked 가 일반 파일·비링크 AND ointaug_required 가 그보다 새것이 아님 AND full_valid.
#   거짓이면 현행(전문) 판정 그대로다. 두 함수는 if 조건 안에서만 부른다(ERR trap 회피).
_oh_full_valid() {  # $1=세션 폴더
  local _f="$1/oia_full_loaded" _r="$1/oia_ctx_reset" _sk
  [[ -f "$_f" && ! -L "$_f" ]] || return 1
  _sk=$(realpath -e -- "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/../skills/oia/SKILL.md" 2>/dev/null) || return 1
  [[ -n "$_sk" && -f "$_sk" && "$_f" -nt "$_sk" ]] || return 1
  if [[ -e "$_r" || -L "$_r" ]]; then
    [[ -f "$_r" && ! -L "$_r" && "$_f" -nt "$_r" ]] || return 1
  fi
  return 0
}
_oh_lite_valid() {  # $1=세션 폴더
  local _l="$1/oia_lite_invoked" _q="$1/ointaug_required"
  [[ -f "$_l" && ! -L "$_l" ]] || return 1
  if [[ -e "$_q" && "$_q" -nt "$_l" ]]; then return 1; fi
  _oh_full_valid "$1"
}
# [OIA-HYBRID] 경량 턴(lite_valid)이면 판정을 judge_lite 로 넘긴다. 서명 재료는 증표의 input_id 다(줄 번호 금지, N9).
#   input_id 줄이 없거나 형식이 다르면 증표 mtime 으로 대신한다(판정은 그대로 한다).
_OH_LITE=0
_OH_LITE_ID=""
if _oh_lite_valid "$SD"; then
    _OH_LITE=1
    _OH_LITE_ID="$(sed -n 's/^input_id=//p' "$SD/oia_lite_invoked" 2>/dev/null | head -n1)" || _OH_LITE_ID=""
    [[ "$_OH_LITE_ID" =~ ^[A-Za-z0-9_-]{1,64}$ ]] || _OH_LITE_ID="mt$(stat -c %Y "$SD/oia_lite_invoked" 2>/dev/null)"
fi

PY_SRC="$(cat <<'PYEOF'
# 판정 규칙(라벨·턴 경계·호출 탐색)은 공유 lib ointaug_judge.py 가 단일 정본이다. 여기에는 카운터·탈출·사유 문구만 둔다.
import json, os, sys, time

SD = sys.argv[1]
LOG = os.path.join(SD, "logs", "ointaug_output_guard.log")
COUNT = os.path.join(SD, "ointaug_output_block_count")
ESCAPED = os.path.join(SD, "ointaug_output_escaped")


def log(msg):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), msg))
    except OSError:
        pass

def main():
    # 판정 lib 폴더는 bash 실행부가 찾아 OINTAUG_JUDGE_DIR 로 넘긴다. 없거나 import 실패면 로그 1줄 뒤 rc 3(fail-open).
    jd = os.environ.get("OINTAUG_JUDGE_DIR", "")
    try:
        if not jd or not os.path.isfile(os.path.join(jd, "ointaug_judge.py")):
            raise ImportError("ointaug_judge.py 없음: %s" % (jd or "(빈 경로)"))
        sys.path.insert(0, jd)
        import ointaug_judge as J
    except Exception as ex:
        log("INTERNAL_ERROR %s: %s" % (type(ex).__name__, ex))
        return 3
    data = json.loads(sys.stdin.read())
    try:
        wait = float(os.environ.get("OINTAUG_GUARD_RETRY_SLEEP", "0.4"))
    except ValueError:
        wait = 0.4
    # transcript 는 비동기로 기록된다. 차단 판정일 때만 짧게 다시 읽어 지연 오탐을 줄인다.
    # [OIA-HYBRID] 경량 턴은 judge_lite(서명 lite:<input_id>). 그 밖은 judge 그대로다.
    lite = os.environ.get("OINTAUG_LITE") == "1" and hasattr(J, "judge_lite")
    lite_id = os.environ.get("OINTAUG_LITE_ID", "")

    def _judge():
        if lite:
            return J.judge_lite(data, J.STOP_TAIL_BYTES, True, lite_id, log=log)
        return J.judge(data, J.STOP_TAIL_BYTES, True, log=log)

    v = _judge()
    for _ in range(2):
        if v[0] != "block":
            break
        time.sleep(wait)
        v = _judge()
    if v[0] != "block":
        if v[1] == "complete" and os.path.exists(COUNT):
            os.remove(COUNT)
        return 0

    sig, miss = v[1], v[2]
    seen = []
    if os.path.exists(ESCAPED):
        with open(ESCAPED, encoding="utf-8") as f:
            seen = f.read().split()
    if sig in seen:
        return 0
    prior = 0
    if os.path.exists(COUNT):
        with open(COUNT, encoding="utf-8") as f:
            rows = f.read().split("\n")
        if rows and rows[0] == sig and len(rows) > 1 and rows[1].isdigit():
            prior = int(rows[1])
    if prior >= 2:
        log("ESCAPE sig=%s missing=%s" % (sig, ",".join(miss)))
        with open(ESCAPED, "a", encoding="utf-8") as f:
            f.write(sig + "\n")
        os.remove(COUNT)
        return 0
    with open(COUNT, "w", encoding="utf-8") as f:
        f.write("%s\n%d\n" % (sig, prior + 1))
    log("BLOCK sig=%s n=%d missing=%s" % (sig, prior + 1, ",".join(miss)))
    head = "⛔ [F-INTAUG-4] oia 호출 뒤 화면 출력에 필수 항목이 없습니다. 누락: "
    if sig.startswith("lite:"):
        # [OIA-HYBRID] 경량 턴: 2회차는 1줄(R8), 1회차는 머리 문장만 다르다
        if prior >= 1:
            short = ("⛔ [F-INTAUG-4] 확장 블록 누락 반복(2/2) — 누락: " + ", ".join(miss)
                     + ". 응답 텍스트로 📌 [oia 확장] 블록 전체를 출력하십시오.")
            print(json.dumps({"decision": "block", "reason": short}, ensure_ascii=False))
            return 2
        head = "⛔ [F-INTAUG-4] 이번 입력의 화면 출력에 oia 확장 블록 필수 항목이 없습니다(Skill 호출 없이 처리하는 입력도 블록은 필수). 누락: "
    reason = (
        head + ", ".join(miss) + ". "
        "thinking(생각) 안에 쓴 구상은 화면 출력이 아닙니다. 형식 블록은 응답 텍스트로 내야 합니다. "  # [OIA-DUAL] B2-11
        "빠진 라벨만 덧붙이지 말고 아래 형식 전체를 지금 출력하십시오. 라벨은 줄 맨 앞에 `라벨:` 로 쓰고 값을 같은 줄에 적습니다.\n"
        "📌 [oia 확장]\n원문: {사용자 원문 전체}\n사용자 의도: {1줄}\n기술 타당성: {가능/불가능/부분가능} — {근거 1줄}\n"
        "확장 키워드: {쉼표 나열}\n\n확장 질의:\n{최소 3줄}\n- 대상: {…}\n- 조건: {…}\n- 성공기준: {…}\n- 컨텍스트: {…}"
    )
    print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
    return 2


try:
    rc = main()
except Exception as ex:  # fail-open: 어떤 내부 오류도 차단이 되면 안 된다.
    log("INTERNAL_ERROR %s: %s" % (type(ex).__name__, ex))
    rc = 0
sys.exit(rc)
PYEOF
)"

# 판정 lib 탐색(F5): 스크립트 자기 위치/lib → CLAUDE_CONFIG_DIR/hooks/lib → ${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib 순서로 첫 존재 폴더를 넘긴다.
#   플러그인 설치본·/tmp/cc-… 설정 폴더 세션도 자기 위치 lib 로 찾는다.
#   못 찾거나 import 실패면 PY_SRC 가 logs/ointaug_output_guard.log 에 INTERNAL_ERROR 1줄을 남기고 rc 3 → 아래에서 stderr 경고 1줄 뒤 통과(fail-open).
#   Stop hook 이 rc 0 일 때 stderr 는 사용자·모델 화면에 보이지 않는다. 실효 신호는 로그 줄이고 stderr 는 수동 실행·디버그용 보조다.
_JD=""
for _c in "$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd -P)/lib" \
          "${CLAUDE_CONFIG_DIR:+${CLAUDE_CONFIG_DIR}/hooks/lib}" \
          "${HARNESS_HOME:-$HOME/.harness}/current/hooks/lib"; do
    if [[ -n "$_c" && -f "$_c/ointaug_judge.py" ]]; then _JD="$_c"; break; fi
done

OUT="$(OINTAUG_LITE="$_OH_LITE" OINTAUG_LITE_ID="$_OH_LITE_ID" OINTAUG_JUDGE_DIR="$_JD" python3 -B -c "$PY_SRC" "$SD" <<<"$INPUT" 2>/dev/null)"
RC=$?
if [[ "$RC" -eq 2 && -n "$OUT" ]]; then
    printf '%s\n' "$OUT"
    exit 2
fi
if [[ "$RC" -eq 3 ]]; then
    printf '⚠️ [F-INTAUG-4] 판정 lib 를 찾지 못해 이번 턴 대조를 건너뜀: %s\n' "${_JD:-(탐색 3곳 모두 없음)}" >&2
fi
exit 0
