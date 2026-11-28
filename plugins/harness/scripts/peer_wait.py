# 공용 자산 반영 전 10분 대기를 odone·ofinish 작업과 겹치게 하는 예고·대기 도구(호출형, 상주 없음)
"""사용법: python3 -B peer_wait.py --session <세션폴더> {announce|wait|status|clear} [옵션]

announce [--minutes 10] [--note 텍스트] : 반영 예고 시각 기록(재호출 = 시계 초기화). 10분 미만은 REJECT rc2
wait [--max 80]                         : 남은 시간이 있으면 최대 max 초 기다린다. 끝나면 READY rc0, 남으면 WAIT rc10
status                                  : REMAINING=<초> 또는 NO_ANNOUNCE
clear --reason <10자 이상>               : 예고 파일 삭제(ADR-005 조건이 먼저 충족됐을 때만)
--now <epoch 초> 는 시험 전용이다(운영에서는 쓰지 않는다).
--session 은 절대경로이고 state 파일이 있는 기존 세션 폴더여야 한다. 아니면 REJECT rc2(UUID 문자열만 넘기면 거부된다).
"""
import argparse
import json
import os
import sys
import time

MIN_MINUTES = 10
MAX_REMAIN = 600
WAIT_CAP = 85


def _paths(session):
    logs = os.path.join(session, "logs")
    return logs, os.path.join(logs, "peer_wait.json"), os.path.join(logs, "peer_wait.log")


def _session_reject(session):
    """[C7 D-90] --session 은 절대경로이고 이미 있는 세션 폴더(state 파일 존재)여야 한다.
    UUID 같은 상대 문자열을 받으면 cwd 아래에 logs/ 폴더를 새로 만들어 예고가 엉뚱한 곳에 기록됐다(실사고).
    거부 사유 문자열, 통과면 None."""
    if not session or not os.path.isabs(session):
        return "not_absolute"
    if not os.path.isdir(session):
        return "not_dir"
    if not os.path.isfile(os.path.join(session, "state")):
        return "no_state"
    return None


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def _load(path):
    """손상·부재는 None(NO_ANNOUNCE 로 보고)."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        float(d["announced_at"])
        float(d["wait_until"])
        return d
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _remaining(d, now):
    # 시계 역행·비정상 값은 600초로 자른다(기록 시점 기준으로 계산)
    rem = float(d["wait_until"]) - now
    return min(rem, MAX_REMAIN)


def _write_atomic(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _one_line(s):
    """[D-87] 이력 로그 1줄 보장 — \\n 뿐 아니라 \\r·\\v·\\f·\\x1c~\\x1e·\\x85·U+2028/2029 등 줄 경계 문자를 공백으로 바꾼다
    (\\r 이 남으면 표시·줄 단위 판독기에서 가짜 이력 줄을 만들 수 있다)."""
    return " ".join((s or "").splitlines())


def cmd_announce(a, now):
    if a.minutes < MIN_MINUTES:
        print("REJECT minutes<%d" % MIN_MINUTES)
        return 2
    logs, pj, plog = _paths(a.session)
    until = now + a.minutes * 60
    _write_atomic(pj, {"announced_at": now, "wait_until": until, "minutes": a.minutes, "note": a.note or ""})
    # [C7 D-73] 예고 이력 — json 은 다음 예고가 덮으므로 이전 예고 증거가 사라졌다. 1줄씩 덧붙인다(실패해도 예고는 유효)
    try:
        os.makedirs(logs, exist_ok=True)
        with open(plog, "a", encoding="utf-8") as f:
            f.write("%s announce announced_at=%.3f until=%.3f minutes=%g note=%s\n"
                    % (_iso(now), now, until, a.minutes, _one_line(a.note)))
    except OSError:
        pass
    print("ANNOUNCED until=%s remaining=%d" % (_iso(until), int(a.minutes * 60)))
    return 0


def cmd_status(a, now):
    _, pj, _ = _paths(a.session)
    d = _load(pj)
    if d is None:
        print("NO_ANNOUNCE")
        return 0
    print("REMAINING=%d" % max(0, int(_remaining(d, now))))
    return 0


def cmd_wait(a, now_fn):
    _, pj, _ = _paths(a.session)
    d = _load(pj)
    if d is None:
        print("NO_ANNOUNCE")
        return 3
    mx = max(1, min(a.max, WAIT_CAP))
    rem = _remaining(d, now_fn())
    if rem <= 0:
        print("READY waited=0")
        return 0
    t0 = time.monotonic()
    budget = min(rem, mx)
    while True:
        elapsed = time.monotonic() - t0
        left = budget - elapsed
        if left <= 0:
            break
        time.sleep(min(1.0, left))
    waited = int(round(time.monotonic() - t0))
    rem2 = _remaining(d, now_fn())
    if rem2 <= 0:
        print("READY waited=%d" % waited)
        return 0
    print("WAIT remaining=%d" % int(rem2))
    return 10


def cmd_clear(a, now):
    reason = (a.reason or "").strip()
    if len(reason) < 10:
        print("REJECT reason<10자")
        return 2
    logs, pj, plog = _paths(a.session)
    try:
        os.remove(pj)
        removed = True
    except OSError:
        removed = False
    os.makedirs(logs, exist_ok=True)
    with open(plog, "a", encoding="utf-8") as f:
        f.write("%s clear removed=%s reason=%s\n" % (_iso(now), removed, _one_line(reason)))
    print("CLEARED removed=%s" % removed)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="peer_wait.py")
    p.add_argument("--session", required=True)
    p.add_argument("--now", type=float, default=None, help="시험 전용 현재 시각(epoch 초)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("announce")
    s.add_argument("--minutes", type=float, default=MIN_MINUTES)
    s.add_argument("--note", default="")
    s = sub.add_parser("wait")
    s.add_argument("--max", type=int, default=80)
    sub.add_parser("status")
    s = sub.add_parser("clear")
    s.add_argument("--reason", default="")
    a = p.parse_args(argv)
    bad = _session_reject(a.session)
    if bad:
        print("REJECT session %s: %s (절대경로이고 state 파일이 있는 세션 폴더만 받는다)" % (bad, a.session))
        return 2

    real0 = time.time()
    if a.now is None:
        now_fn = time.time
    else:
        # 주입 시각 + 실제 경과
        now_fn = lambda: a.now + (time.time() - real0)
    now = now_fn()
    if a.cmd == "announce":
        return cmd_announce(a, now)
    if a.cmd == "status":
        return cmd_status(a, now)
    if a.cmd == "wait":
        return cmd_wait(a, now_fn)
    return cmd_clear(a, now)


if __name__ == "__main__":
    sys.exit(main())
