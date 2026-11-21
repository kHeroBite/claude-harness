# oia 호출 뒤 확장 블록 텍스트 없이 다른 도구를 부르면 PreToolUse 에서 경고만 내는 판정기 (F-INTAUG-5, 차단 없음)
#
# 호출: PreToolUse_ointaug_turn_gate.sh 가 python3 -B <이 파일> <SESSION_DIR> <<<"$INPUT" 로 부른다.
# 출력: 항상 rc=0 이다. 경고할 때만 stdout 에 경고 문구 1건을 쓰고, turn_gate 가 그 문구를
#   hookSpecificOutput.additionalContext 로 내보낸다(permissionDecision 없음 = 도구 호출은 그대로 진행).
#   내부 오류·lib 부재도 rc=0(fail-open, 로그 INTERNAL_ERROR 만).
#
# 2026-11-11 개정 (conv_179437747610 항목 (4), ADR-050 예정): 차단(rc=2)에서 경고로 낮췄다.
#   근거(가설 A 실측): PreToolUse 시점에는 같은 assistant 메시지의 앞 text 줄이 transcript 에 아직 없을 수 있다.
#   블록을 낸 뒤 도구를 부른 2회차가 막힌 오탐을 재생했고, 0.3초×2 재판독으로도 못 잡았다.
#   잃는 것: "도구 호출보다 확장 블록을 먼저 낸다"는 순서 강제. 진짜 누락 차단은 턴 끝 Stop F-INTAUG-4 가 맡고,
#   ointaug 미호출 차단(F-INTAUG-3)과 증표 위조 차단(turn_gate FORGE_RX)은 그대로다.
# 판정 규칙: 공유 lib ointaug_judge.py (Stop F-INTAUG-4 와 같은 정본). 이 파일 자기 위치에서 import 한다.
# 경고 반복 억제: 호출 서명(tool_use_id)마다 경고는 1회다. 2회째부터는 조용히 통과하고 ok 캐시에 서명을 쓴다.
#   Stop guard 가 이미 탈출시킨 서명도 조용히 통과한다.
# 캐시: 서명이 통과·경고 완료되면 ointaug_output_ok 에 서명을 쓴다. 셸 쪽은 이 파일 mtime 이 ointaug_invoked
#   이후면 python 을 다시 부르지 않는다. 이 파일들은 turn_gate FORGE_RX 로 메인 쓰기를 막는다.
# 2026-11-21 D1 (conv_179522690292 batch 1): "기록된 줄만으로 판정"한다. 판정이 block 이어도 마지막 Skill(oia)
#   호출 뒤에 transcript 에 기록된 다른 tool_use 줄이 없으면(현재 호출이 속한 메시지가 아직 미기록인 정상 상태 포함)
#   판정 불가로 보고 rc 0·무출력·카운터와 ok 캐시 무변경으로 끝내며 로그에 UNFLUSHED 1줄만 남긴다.
#   한계: 같은 메시지에 블록이 정말 없는 경우도 이 시점에는 구분할 수 없다. 그 누락은 Stop F-INTAUG-4 가 잡는다.
import json, os, sys, time

SD = sys.argv[1]
LOG = os.path.join(SD, "logs", "ointaug_output_first.log")
COUNT = os.path.join(SD, "ointaug_output_first_count")
ESCAPED = os.path.join(SD, "ointaug_output_first_escaped")
STOP_ESCAPED = os.path.join(SD, "ointaug_output_escaped")
OK = os.path.join(SD, "ointaug_output_ok")
STABLE_PASS = ("complete", "turn_over", "notif", "ox", "bare", "no_opening", "compact", "escaped")


def log(msg):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), msg))
    except OSError:
        pass


def _load_judge():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import ointaug_judge
    return ointaug_judge


def _read_words(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().split()
    except OSError:
        return []


def _write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _recorded_tool_after_call(data, J):
    """D1: 마지막 Skill(oia) 호출 블록 뒤(같은 메시지 뒤쪽 블록 + 이후 assistant 줄)에 기록된 tool_use 가 있으면 참."""
    tp = data.get("transcript_path") or ""
    tp = os.path.expanduser(tp) if isinstance(tp, str) else ""
    if not tp or not os.path.isfile(tp):
        return False
    lines = J.read_tail(tp, J.FIRST_TAIL_BYTES)
    found_after = False
    for i in range(len(lines) - 1, -1, -1):
        try:
            e = json.loads(lines[i])
        except ValueError:
            continue
        if J.kind(e) != "assistant":
            continue
        bs = J.blocks(e)
        hit = [n for n, b in enumerate(bs) if J.is_call(b)]
        if hit:
            return found_after or any(b.get("type") == "tool_use" for b in bs[hit[-1] + 1:])
        if any(b.get("type") == "tool_use" for b in bs):
            found_after = True
    return False


def main():
    data = json.loads(sys.stdin.read())
    J = _load_judge()
    try:
        wait = float(os.environ.get("OINTAUG_FIRST_RETRY_SLEEP", "0.3"))
    except ValueError:
        wait = 0.3
    v = J.judge(data, J.FIRST_TAIL_BYTES, False)
    for _ in range(2):
        if v[0] != "block":
            break
        time.sleep(wait)
        v = J.judge(data, J.FIRST_TAIL_BYTES, False)
    if v[0] != "block":
        if v[1] in STABLE_PASS and v[2]:
            _write(OK, v[2] + "\n")
        return 0

    sig, miss = v[1], v[2]
    if sig in _read_words(ESCAPED) or sig in _read_words(STOP_ESCAPED):
        _write(OK, sig + "\n")
        return 0
    if not _recorded_tool_after_call(data, J):
        # D1: 현재 호출이 속한 메시지가 아직 기록되지 않았을 수 있다 — 판정 불가, 무출력·카운터·캐시 무변경
        log("UNFLUSHED sig=%s tool=%s missing=%s" % (sig, data.get("tool_name"), ",".join(miss)))
        return 0
    rows = _read_words(COUNT)
    if len(rows) >= 2 and rows[0] == sig and rows[1].isdigit() and int(rows[1]) >= 1:
        # 같은 서명은 이미 1회 경고했다 — 조용히 통과하고 이번 호출 동안 다시 읽지 않게 캐시한다
        log("QUIET sig=%s tool=%s missing=%s" % (sig, data.get("tool_name"), ",".join(miss)))
        with open(ESCAPED, "a", encoding="utf-8") as f:
            f.write(sig + "\n")
        if os.path.exists(COUNT):
            os.remove(COUNT)
        _write(OK, sig + "\n")
        return 0
    _write(COUNT, "%s\n1\n" % sig)
    log("WARN sig=%s tool=%s missing=%s" % (sig, data.get("tool_name"), ",".join(miss)))
    print(
        "⚠️ [F-INTAUG-5] 경고(차단 아님): Skill('oia') 호출 뒤 확장 블록 화면 텍스트가 아직 보이지 않는 상태에서 "
        + str(data.get("tool_name")) + " 를 호출했다. 이 도구 호출은 그대로 진행된다. 누락으로 보이는 라벨: "
        + ", ".join(miss) + ".\n"
        "응답 text 로 블록을 냈다면 무시해도 된다(thinking·도구 입력 안 블록은 화면 출력이 아님).\n"
        "아직 내지 않았다면 다음 도구를 부르기 전에 아래 형식 전체를 응답 텍스트로 출력하라. 턴 끝까지 없으면 Stop F-INTAUG-4 가 막는다.\n"
        "📌 [oia 확장]\n원문: {사용자 원문 전체}\n사용자 의도: {1줄}\n기술 타당성: {가능/불가능/부분가능} — {근거 1줄}\n"
        "확장 키워드: {쉼표 나열}\n\n확장 질의:\n{최소 3줄}\n- 대상: {…}\n- 조건: {…}\n- 성공기준: {…}\n- 컨텍스트: {…}\n"
        "같은 호출에 대한 이 경고는 1회만 나온다."
    )
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception as ex:  # fail-open
        log("INTERNAL_ERROR %s: %s" % (type(ex).__name__, ex))
        rc = 0
    sys.exit(rc)
