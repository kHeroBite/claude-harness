#!/usr/bin/env python3
# 세션 작업 폴더 누적 방지 정리를 10분 주기로 기동하는 기동기(판정·삭제는 harness_cleanup.py 가 한다)
"""session_upkeep.py --uuid U [--cwd DIR] [--min-interval 600]

흐름: 세션 폴더 검증 → logs/upkeep_last mtime 스로틀(원자 갱신) → 부하 건너뜀 → TASKS 실행.
부하가 높으면 budget 은 nice·ionice 로 그대로 실행하고 wip 만 건너뛴다('UPKEEP ran heavy_skip:<사유>').
출력은 한 줄 'UPKEEP ran' 또는 'UPKEEP skip:<사유>' 이고 종료코드는 항상 0(fail-open)이다.
자기 세션 폴더만 다루며 다른 세션 폴더는 읽지도 쓰지도 않는다.
TASKS 는 (이름, 함수) 목록이다(budget, wip). --cwd 가 있으면 wip 작업이 미커밋 변경을 git 객체로만 남긴다.
환경변수(시험용 덮어쓰기): SU_LOADAVG_FILE, SU_PRESSURE_FILE, SU_CLEANUP_SCRIPT, SU_WIP_SCRIPT.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
LOAD_RATIO_MAX = 2.0      # loadavg1 / cpu 수 가 이 값을 넘으면 건너뜀
IO_PRESSURE_MAX = 20.0    # /proc/pressure/io some avg10 이 이 값을 넘으면 건너뜀
TASK_TIMEOUT = 60


def _load_harness_paths():
    """같은 배치의 hooks/lib/harness_paths.py 를 경로로 적재한다(없거나 실패하면 None)."""
    import importlib.util
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "lib", "harness_paths.py")
    if not os.path.isfile(p):
        return None
    try:
        spec = importlib.util.spec_from_file_location("_su_harness_paths", p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    except Exception:
        return None


def session_dir(uuid):
    """세션 폴더 실경로. 판정은 harness_paths.session_dir()(허용 실체 루트 집합: session-env 실폴더 또는
    하네스 홈 work/<실행기 ID>/env/<UUID>)에 맡긴다. 해석 모듈이 없을 때만 옛 base 비교로 폴백한다."""
    if not UUID_RE.match(uuid or ""):
        return ""
    hp = _load_harness_paths()
    if hp is not None:
        try:
            hp.init(uuid=uuid)
            real = os.path.realpath(hp.session_dir(uuid))
        except Exception:
            return ""  # 허용 루트 밖·이름 불일치 등은 거부한다
        return real if os.path.isdir(real) else ""
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    base = os.path.realpath(os.path.join(os.path.abspath(cfg), "session-env"))
    real = os.path.realpath(os.path.join(base, uuid))
    # 세션 폴더가 base 밖으로 풀리면(심볼릭 링크 등) 거부한다
    if os.path.dirname(real) != base or not os.path.isdir(real):
        return ""
    return real


def load_skip_reason():
    """부하가 높으면 사유 문자열을 돌려주고 아니면 빈 문자열."""
    try:
        with open(os.environ.get("SU_LOADAVG_FILE", "/proc/loadavg")) as fh:
            l1 = float(fh.read().split()[0])
        if l1 / float(os.cpu_count() or 1) > LOAD_RATIO_MAX:
            return "load"
    except (OSError, ValueError, IndexError):
        pass
    try:
        with open(os.environ.get("SU_PRESSURE_FILE", "/proc/pressure/io")) as fh:
            for line in fh:
                if line.startswith("some"):
                    m = re.search(r"avg10=([0-9.]+)", line)
                    if m and float(m.group(1)) > IO_PRESSURE_MAX:
                        return "io_pressure"
    except (OSError, ValueError):
        pass
    return ""


def touch_atomic(path):
    """스로틀 표식을 임시 파일 교체로 갱신한다(mtime 이 지금이 된다)."""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".upkeep_", dir=d)
    try:
        os.write(fd, ("%d\n" % int(time.time())).encode())
        os.close(fd)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def task_budget(ctx):
    """harness_cleanup --scope budget 을 --apply --fail-open 으로 기동한다."""
    script = os.environ.get("SU_CLEANUP_SCRIPT") or os.path.join(os.path.dirname(os.path.realpath(__file__)),
                                                                 "harness_cleanup.py")
    if not os.path.isfile(script):
        return "no_script"
    cmd = [sys.executable, "-B", script, "--scope", "budget", "--uuid", ctx["uuid"], "--apply", "--fail-open",
           "--session-base", os.path.dirname(ctx["sd"]),
           "--report", os.path.join(ctx["sd"], "logs", "work_budget_run.json")]
    if ctx.get("loaded"):
        # 부하가 높을 때도 측정은 하되 우선순위를 낮춰 부하를 더하지 않는다
        cmd = ["nice", "-n", "19"] + cmd
        if shutil.which("ionice"):
            cmd = ["ionice", "-c", "3"] + cmd
    try:
        subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=TASK_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return "error"
    return ""


def task_wip(ctx):
    """--cwd 가 있으면 wip_snapshot.py 로 미커밋 변경을 git 객체로만 남긴다(git 아님·변경 없음은 그쪽이 건너뜀)."""
    cwd = ctx.get("cwd") or ""
    if not cwd or not os.path.isdir(cwd):
        return "no_cwd"
    script = os.environ.get("SU_WIP_SCRIPT") or os.path.join(os.path.dirname(os.path.realpath(__file__)),
                                                             "wip_snapshot.py")
    if not os.path.isfile(script):
        return "no_script"
    # 호출 주기는 이 기동기의 스로틀이 정하므로 wip 쪽 스로틀은 느슨하게(경계 어긋남 방지) 둔다
    cmd = [sys.executable, "-B", script, "--uuid", ctx["uuid"], "--worktree", cwd, "--min-interval", "300"]
    try:
        subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=TASK_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return "error"
    return ""


# (이름, 함수, 무거운 작업 여부) — 부하가 높으면 무거운 작업만 건너뛴다(budget 측정은 항상 실행)
TASKS = [("budget", task_budget, False), ("wip", task_wip, True)]


def main(argv):
    ap = argparse.ArgumentParser(description="세션 정리 기동기")
    ap.add_argument("--uuid", default=os.environ.get("PIPELINE_UUID", ""))
    ap.add_argument("--cwd", default="")
    ap.add_argument("--min-interval", type=int, default=600, dest="min_interval")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        print("UPKEEP skip:bad_args")
        return 0
    try:
        if not UUID_RE.match(a.uuid or ""):
            print("UPKEEP skip:bad_uuid")
            return 0
        sd = session_dir(a.uuid)
        if not sd:
            print("UPKEEP skip:no_session")
            return 0
        stamp = os.path.join(sd, "logs", "upkeep_last")
        try:
            if time.time() - os.stat(stamp).st_mtime < a.min_interval:
                print("UPKEEP skip:throttle")
                return 0
        except OSError:
            pass
        why = load_skip_reason()
        touch_atomic(stamp)
        ctx = {"uuid": a.uuid, "sd": sd, "cwd": a.cwd, "loaded": bool(why)}
        for _name, fn, heavy in TASKS:
            if why and heavy:
                continue  # 부하 높음 — 무거운 작업(wip)만 건너뜀
            try:
                fn(ctx)
            except Exception:  # 한 작업의 실패가 다음 작업을 막지 않는다
                pass
        print("UPKEEP ran" + (" heavy_skip:" + why if why else ""))
    except Exception as exc:  # fail-open: 어떤 오류도 rc 0
        print("UPKEEP skip:error %s" % type(exc).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
