# 상태 전이 판정 hook 5종의 시간 초과 생략·탈출·늦은 차단을 hook_tb.log 에서 찾는 감사 스크립트
#
# 사용: python3 -B gate_skip_audit.py [--session <session-env/UUID 디렉터리>] [--all] [--json]
#   기본 세션 = ${CLAUDE_CONFIG_DIR:-$HOME/.claude}/session-env/$PIPELINE_UUID, 기본 범위 = 이번 사이클(시작 시각 이후)
#   --all 은 사이클 경계를 무시한다(과거 사건 검출 시험용).
# 종료 코드: 0 = 이상 없음(또는 로그 없음), 1 = 생략·탈출·늦은 차단 발견, 2 = 사용 오류
# 배경(conv_179340696995 R7): 2026-10-31 03:39:32 oto_completion_guard 가 13초 초과로 생략 통과됐고
#   03:39:35 늦은 판정이 rc=2(차단)로 끝나 차단이 버려졌다. 래퍼 보류(F-TB-STATE-HOLD)로 막고, 이 스크립트가 재검사·기록한다.
# 한계: 로그에는 도구 이름이 없어 overrun(LOW)이 상태 전이 호출인지 다른 도구 호출인지 가리지 못한다.
#   이미 지나간 전이를 되돌리지 못한다. hook_tb_late.log 는 시각이 없어 보지 않는다(mode=late 줄이 같은 정보를 시각과 함께 낸다).
#
# 커밋 게이트 모드(conv_179438690000, F-GATE-SKIP-COMMIT — PreToolUse_gate_skip_commit_gate.sh 가 부른다):
#   --check-commit --session <디렉터리>
#     이번 사이클(pipeline_start_time 이후) MED(hold_escape)·HIGH(late_block_discarded) 중 가장 늦은 시각 T 를 구한다.
#     없으면 rc=0. 있으면 <디렉터리>/logs/gate_skip_recheck.json 의 ok_after(epoch) > T 이고 rc==0 일 때만 rc=0,
#     아니면 rc=1 + 안내 1줄. LOW(overrun, 도구 불명)는 대상이 아니다. pipeline_start_time 이 없으면 사이클을 모르므로 rc=0.
#   --recheck --session <디렉터리> [--timeout N(기본 60)]
#     goal.json 이 있으면 goal_autoscript_run.sh --goal <goal.json> --before-stage odone --timeout N,
#     없으면 --criteria <디렉터리>/plans/acceptance_criteria.json --timeout N 으로 다시 판정한다(GIT_OPTIONAL_LOCKS=0).
#     판정 rc=0 일 때만 logs/gate_skip_recheck.json 을 tmp→os.replace 로 원자 기록한다. rc≠0 이면 기록하지 않고 rc 를 그대로 돌려준다.
#     판정 기준 파일이 둘 다 없으면 재판정할 기준이 없으므로 rc=0 + 표식에 "no_criteria": true 를 남기고
#     logs/gate_skip_commit_gate.log 에 RECHECK_NO_CRITERIA 1줄을 쓴다(교착 방지, 리드 결정 2026-11-11).
#     실행부 전체가 590초를 넘기면 rc=3(기록 없음). 항목이 많으면 bash_exec timeout_ms 를 넉넉히(최대 600000) 주거나 --timeout 을 줄인다.
#   한계: 같은 uid 가 표식 파일을 직접 써서 위조하는 것은 막지 못한다.
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime

TARGETS = (
    "PreToolUse_done_gate.sh",
    "PreToolUse_oto_completion_guard.sh",
    "PreToolUse_oto_entry_guard.sh",
    "PreToolUse_dev_ac_gate.sh",
    "PreToolUse_docs_update_gate.sh",
)
LINE = re.compile(r"^(\S+) hook=(\S+) policy=(\S+) budget=(\S+) mode=(\S+) rc=(\S+)")
LOOKBACK_SEC = 120


def parse_ts(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None


def default_session():
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    uuid = os.environ.get("PIPELINE_UUID", "")
    return os.path.join(base, "session-env", uuid) if uuid else ""


def cycle_start(session):
    try:
        with open(os.path.join(session, "pipeline_start_time"), encoding="utf-8") as f:
            return float(f.read().strip().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def audit(session, scan_all):
    path = os.path.join(session, "logs", "hook_tb.log")
    if not os.path.isfile(path):
        return None, []
    start = None if scan_all else cycle_start(session)
    events = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            m = LINE.match(raw)
            if not m or m.group(2) not in TARGETS:
                continue
            ts = parse_ts(m.group(1))
            if ts is None:
                continue
            if start is not None and ts.timestamp() < start:
                continue
            events.append({"ts": ts, "hook": m.group(2), "mode": m.group(5), "rc": m.group(6)})
    found = []
    for i, e in enumerate(events):
        stamp = e["ts"].strftime("%Y-%m-%dT%H:%M:%S%z")
        if e["mode"] == "overrun_hold_escape":
            found.append({"level": "MED", "kind": "hold_escape", "hook": e["hook"], "ts": stamp,
                          "note": "보류 6회 뒤 판정 생략 통과"})
        elif e["mode"] == "overrun":
            found.append({"level": "LOW", "kind": "overrun_skip", "hook": e["hook"], "ts": stamp,
                          "note": "시간 초과 판정 생략 통과(도구 종류는 로그에 없음)"})
        elif e["mode"] == "late" and e["rc"] == "2":
            prev = None
            for p in reversed(events[:i]):
                if p["hook"] != e["hook"] or (e["ts"] - p["ts"]).total_seconds() > LOOKBACK_SEC:
                    continue
                if p["mode"] in ("overrun", "overrun_hold_escape", "overrun_hold"):
                    prev = p["mode"]
                    break
            if prev in ("overrun", "overrun_hold_escape"):
                found.append({"level": "HIGH", "kind": "late_block_discarded", "hook": e["hook"], "ts": stamp,
                              "note": "생략 통과 뒤 늦은 판정이 차단(rc=2)으로 끝남 — 차단이 버려졌다"})
    order = {"HIGH": 0, "MED": 1, "LOW": 2}
    found.sort(key=lambda x: (order[x["level"]], x["ts"]))
    return path, found


RECHECK_NAME = "gate_skip_recheck.json"
RECHECK_TOTAL_SEC = 590


def recheck_cmd(session):
    return "python3 -B %s --recheck --session %s" % (os.path.abspath(__file__), session)


def check_commit(session):
    """커밋 직전 판정 — 0 통과, 1 차단(재판정 필요)."""
    if cycle_start(session) is None:
        return 0
    path, found = audit(session, False)
    if path is None:
        return 0
    serious = [f for f in found if f["level"] in ("HIGH", "MED")]
    if not serious:
        return 0
    last = max(serious, key=lambda f: parse_ts(f["ts"]).timestamp())
    t_last = parse_ts(last["ts"]).timestamp()
    try:
        with open(os.path.join(session, "logs", RECHECK_NAME), encoding="utf-8") as f:
            mark = json.load(f)
        ok_after = float(mark.get("ok_after"))
        mark_rc = mark.get("rc")
    except (OSError, ValueError, TypeError, AttributeError):
        ok_after, mark_rc = None, None
    if ok_after is not None and mark_rc == 0 and ok_after > t_last:
        return 0
    print("gate_skip_audit: 이번 사이클에 판정 hook 이 생략·탈출됐습니다(%d건, 마지막 %s %s %s). 재판정 rc=0 전에는 커밋할 수 없습니다. 재판정: %s"
          % (len(serious), last["ts"], last["hook"], last["kind"], recheck_cmd(session)))
    return 1


def recheck(session, timeout):
    """goal/AC 재판정 — rc=0 일 때만 표식을 기록한다."""
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    runner = os.path.join(base, "hooks", "lib", "goal_autoscript_run.sh")
    goal = os.path.join(session, "goal.json")
    crit = os.path.join(session, "plans", "acceptance_criteria.json")
    if os.path.isfile(goal):
        mode, cmd = "goal", ["bash", runner, "--goal", goal, "--before-stage", "odone", "--timeout", str(timeout)]
    elif os.path.isfile(crit):
        mode, cmd = "criteria", ["bash", runner, "--criteria", crit, "--timeout", str(timeout)]
    else:
        mode, cmd = "none", None
    _, found = audit(session, False)
    serious = [f for f in found if f["level"] in ("HIGH", "MED")]
    escape_ts = max((f["ts"] for f in serious), key=lambda s: parse_ts(s).timestamp()) if serious else ""
    if cmd is None:
        # 재판정할 기준이 없다 — 교착을 막기 위해 표식을 쓰되 no_criteria 를 남긴다(리드 결정 2026-11-11)
        print("gate_skip_audit: 재판정 기준이 없습니다(goal.json·plans/acceptance_criteria.json 둘 다 없음) — no_criteria 표식을 쓰고 커밋을 허용합니다.")
        _write_mark(session, {"ok_after": time.time(), "rc": 0, "mode": mode, "escape_ts": escape_ts, "no_criteria": True})
        try:
            with open(os.path.join(session, "logs", "gate_skip_commit_gate.log"), "a", encoding="utf-8") as f:
                f.write("%s\tRECHECK_NO_CRITERIA escape_ts=%s\n" % (datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"), escape_ts))
        except OSError:
            pass
        return 0
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, env=env, timeout=RECHECK_TOTAL_SEC)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        print("gate_skip_audit: 재판정이 %d초를 넘겨 중단했습니다 — 표식을 쓰지 않습니다." % RECHECK_TOTAL_SEC, file=sys.stderr)
        return 3
    except OSError as e:
        print("gate_skip_audit: 재판정 실행 실패: %s — 표식을 쓰지 않습니다." % e, file=sys.stderr)
        return 3
    if rc != 0:
        print("gate_skip_audit: 재판정 rc=%d(%s) — 표식을 쓰지 않습니다. 실패 항목을 고친 뒤 다시 실행하세요." % (rc, mode))
        return rc
    _write_mark(session, {"ok_after": time.time(), "rc": 0, "mode": mode, "escape_ts": escape_ts})
    print("gate_skip_audit: 재판정 rc=0(%s) — 표식 기록 %s" % (mode, os.path.join(session, "logs", RECHECK_NAME)))
    return 0


def _write_mark(session, mark):
    logs = os.path.join(session, "logs")
    os.makedirs(logs, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".gate_skip_recheck.", dir=logs)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(mark, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(logs, RECHECK_NAME))
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv):
    session, scan_all, as_json = "", False, False
    mode, timeout = "audit", 60
    usage = "사용: gate_skip_audit.py [--session <디렉터리>] [--all] [--json] | --check-commit --session <디렉터리> | --recheck --session <디렉터리> [--timeout N]"
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--all":
            scan_all = True
        elif a == "--json":
            as_json = True
        elif a == "--check-commit":
            mode = "check-commit"
        elif a == "--recheck":
            mode = "recheck"
        elif a == "--timeout" and i + 1 < len(argv) and re.fullmatch(r"[0-9]{1,3}", argv[i + 1]) and int(argv[i + 1]) > 0:
            i += 1
            timeout = int(argv[i])
        elif a == "--session" and i + 1 < len(argv):
            i += 1
            session = argv[i]
        else:
            print(usage, file=sys.stderr)
            return 2
        i += 1
    if mode != "audit" and (scan_all or as_json):
        print(usage, file=sys.stderr)
        return 2
    session = session or default_session()
    if not session or not os.path.isdir(session):
        print("gate_skip_audit: 세션 디렉터리를 찾지 못했습니다(--session 지정 필요).", file=sys.stderr)
        return 2
    if mode == "check-commit":
        return check_commit(session)
    if mode == "recheck":
        return recheck(session, timeout)
    path, found = audit(session, scan_all)
    if path is None:
        print("gate_skip_audit: hook_tb.log 없음 — 검사할 기록이 없습니다.")
        return 0
    if as_json:
        print(json.dumps({"log": path, "all": scan_all, "findings": found}, ensure_ascii=False))
        return 1 if found else 0
    counts = {k: sum(1 for f in found if f["level"] == k) for k in ("HIGH", "MED", "LOW")}
    if not found:
        print("gate_skip_audit: 이상 없음(상태 전이 판정 hook 5종 생략·탈출·늦은 차단 0건).")
        return 0
    print("gate_skip_audit: %d건 (HIGH %d, MED %d, LOW %d) — 판정 hook 이 시간 초과로 생략되었거나 차단이 버려졌습니다."
          % (len(found), counts["HIGH"], counts["MED"], counts["LOW"]))
    for f in found:
        print("  [%s] %s %s %s — %s" % (f["level"], f["ts"], f["hook"], f["kind"], f["note"]))
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
