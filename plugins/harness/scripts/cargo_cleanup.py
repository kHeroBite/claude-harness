#!/usr/bin/env python3
# 사용 중이 아닌 오래된 cargo target 폴더를 찾아 지우는 독립 정리 스크립트
"""cargo target 자동 정리 (표준 라이브러리만 사용, harness_cleanup.py 와 무관한 독립 파일).

삭제 판정 7조건 (값싼 검사부터, 전부 만족해야 삭제)
 1. cargo target 루트  : 실 디렉터리 + CACHEDIR.TAG(앞 43바이트 서명 일치) + .rustc_info.json
                         + debug/release/<트리플> 하위 실 디렉터리 1개 이상
 2. 보존 지정 아님     : preserve 목록(경로·glob) 또는 폴더 바로 아래 keep_marker(.keep-target)
 3. 유휴               : 트리 최신 mtime(0바이트 .cargo-lock/*.lock 제외)이 idle_hours 이상 경과
                         (디스크 압박이면 pressure.idle_hours)
 4. 프로세스 미사용    : 같은 uid /proc 의 cwd·cmdline·environ·fd 어디에도 후보 경로가 없음
 5. git 추적 없음      : git 작업트리 안이면 ls-files 결과가 비어야 함(실패하면 보존)
 6. 잠금 미보유        : 깊이 3 이내 .cargo-lock 을 flock(LOCK_EX|LOCK_NB) 로 모두 잡을 수 있음
                         (잡은 잠금은 삭제가 끝날 때까지 쥔다)
 7. 위치               : roots 안·exclude 밖·skip_fstypes 아님, 같은 장치만, 링크 미추적

한계
 - 다른 uid 프로세스가 쓰는 target 은 /proc 에서 볼 수 없다(잠금·mtime 이 남은 방어).
 - WSL 안에서 지워도 vhdx 압축 전까지 C: 여유는 늘지 않는다. vhdx 가 더 커지지 않게 막을 뿐이다.

CLI: cargo_cleanup.py [--apply] [--config P] [--idle-hours H] [--budget S] [--report P]
                      [--log-file P] [--now EPOCH] [--fail-open] [--proc-root DIR]
dry-run 이 기본이다.
"""
import argparse
import copy
import fcntl
import fnmatch
import json
import os
import shutil
import stat
import subprocess
import sys
import time

TAG_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"
VHDX_NOTE = "WSL 안 삭제는 vhdx 압축 전까지 C: 여유를 늘리지 않음(vhdx 가 더 커지지 않게 막는 효과만 있음)"
CARGO_COMMS = {"cargo", "rustc", "rust-analyzer", "clippy-driver"}

DEFAULT_CONFIG = {
    "roots": ["~/oh-spike", "~/Project"],
    "max_depth": 6,
    "exclude": ["~/.cargo", "~/.rustup", "~/.cache", "~/.claude"],
    "exclude_names": [".git", "node_modules", "registry"],
    "preserve": ["~/oh-spike/target-b4-shared", "~/oh-spike/target-otest-1"],
    "keep_marker": ".keep-target",
    "idle_hours": 48,
    "pressure": {
        "idle_hours": 12,
        "min_free_gib": {"/mnt/c": 30},
        "min_free_pct": {"/": 10},
    },
    "skip_fstypes": ["9p", "drvfs", "v9fs", "cifs", "smb3", "nfs", "nfs4", "fuse", "fuse.sshfs"],
}


class BudgetExceeded(Exception):
    pass


class Budget:
    """실행 시간 예산(초)."""

    def __init__(self, seconds):
        self.deadline = time.monotonic() + seconds if seconds else None
        self.n = 0

    def exceeded(self):
        return self.deadline is not None and time.monotonic() > self.deadline

    def tick(self):
        self.n += 1
        if self.n % 2000 == 0 and self.exceeded():
            raise BudgetExceeded()


def real(p):
    return os.path.realpath(os.path.expanduser(p))


def inside(p, base):
    """p 가 base 와 같거나 그 안에 있는가(둘 다 realpath 전제)."""
    return p == base or p.startswith(base.rstrip(os.sep) + os.sep)


def load_config(path=None, errors=None):
    """인자 > $HOME/.claude/cargo_cleanup.json > 스크립트 옆 default.json > 내장값. 누락 키는 병합."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [path] if path else [
        os.path.join(os.path.expanduser("~"), ".claude", "cargo_cleanup.json"),
        os.path.join(here, "cargo_cleanup.default.json"),
    ]
    for c in cands:
        if not c or not os.path.isfile(c):
            continue
        try:
            with open(c, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("최상위가 객체가 아님")
        except Exception as e:  # JSON 오류는 errors 에 넣고 내장값 사용
            if errors is not None:
                errors.append("config %s: %s" % (c, e))
            continue
        for k, v in data.items():
            if k == "pressure" and isinstance(v, dict):
                cfg["pressure"].update(v)
            else:
                cfg[k] = v
        break
    return cfg


def mount_table():
    rows = []
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 3:
                    rows.append((parts[1].replace("\\040", " "), parts[2]))
    except OSError:
        pass
    return rows


def fs_type(path, table=None):
    """/proc/mounts 최장 접두 일치 파일시스템 종류. 모르면 ''."""
    rp = real(path)
    best, kind = "", ""
    for mp, t in (table if table is not None else mount_table()):
        if inside(rp, mp) and len(mp) >= len(best):
            best, kind = mp, t
    return kind


def disk_pressure(cfg):
    """압박이면 사유 문자열, 아니면 None. statvfs 실패는 무시."""
    pr = cfg.get("pressure") or {}
    for mp, gib in (pr.get("min_free_gib") or {}).items():
        try:
            st = os.statvfs(mp)
            if st.f_bavail * st.f_frsize < float(gib) * (1 << 30):
                return "%s 여유 < %sGiB" % (mp, gib)
        except Exception:
            pass
    for mp, pct in (pr.get("min_free_pct") or {}).items():
        try:
            st = os.statvfs(mp)
            if st.f_blocks and st.f_bavail * 100.0 / st.f_blocks < float(pct):
                return "%s 여유 < %s%%" % (mp, pct)
        except Exception:
            pass
    return None


def is_cargo_target_root(path):
    """조건 1: cargo target 루트인가."""
    try:
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            return False
        tag = os.path.join(path, "CACHEDIR.TAG")
        if not stat.S_ISREG(os.lstat(tag).st_mode):
            return False
        with open(tag, "rb") as f:
            if f.read(len(TAG_SIGNATURE)) != TAG_SIGNATURE:
                return False
        if not stat.S_ISREG(os.lstat(os.path.join(path, ".rustc_info.json")).st_mode):
            return False
        with os.scandir(path) as it:
            for e in it:
                if not e.is_dir(follow_symlinks=False):
                    continue
                n = e.name
                if n in ("debug", "release") or fnmatch.fnmatch(n, "*-*-*"):
                    return True
    except OSError:
        return False
    return False


def is_preserved(path, cfg):
    """조건 2: 'preserve' / 'keep_marker' / None."""
    rp = real(path)
    for item in cfg.get("preserve") or []:
        item = os.path.expanduser(str(item))
        if any(ch in item for ch in "*?["):
            probe = rp
            while True:
                if fnmatch.fnmatch(probe, item):
                    return "preserve"
                parent = os.path.dirname(probe)
                if parent == probe:
                    break
                probe = parent
        elif inside(rp, os.path.realpath(item)):
            return "preserve"
    marker = cfg.get("keep_marker") or ".keep-target"
    if os.path.lexists(os.path.join(path, marker)):
        return "keep_marker"
    return None


def walk_max_mtime(path, cutoff=None, budget=None):
    """링크 미추적 최신 mtime. 0바이트 .cargo-lock/*.lock 제외. cutoff 이상이면 조기 종료."""
    best = 0.0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            st = os.lstat(d)
            best = max(best, st.st_mtime)
            if cutoff is not None and best >= cutoff:
                return best
            with os.scandir(d) as it:
                for e in it:
                    if budget:
                        budget.tick()
                    try:
                        s = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(s.st_mode):
                        stack.append(e.path)
                        continue
                    if s.st_size == 0 and (e.name == ".cargo-lock" or e.name.endswith(".lock")):
                        continue
                    if s.st_mtime > best:
                        best = s.st_mtime
                        if cutoff is not None and best >= cutoff:
                            return best
        except OSError:
            continue
    return best


def tree_bytes(path, budget=None):
    total = 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    if budget:
                        budget.tick()
                    try:
                        s = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(s.st_mode):
                        stack.append(e.path)
                    else:
                        total += s.st_size
        except OSError:
            continue
    return total


def _read(p):
    try:
        with open(p, "rb") as f:
            return f.read()
    except OSError:
        return None


def cargo_in_use(path, proc_root="/proc"):
    """조건 4: 사용 중이면 사유 문자열, 아니면 None. 읽기 실패 pid 는 건너뜀."""
    cand = real(path)
    parent = os.path.dirname(cand)
    me = os.getpid()
    uid = os.getuid()
    try:
        pids = [n for n in os.listdir(proc_root) if n.isdigit()]
    except OSError:
        return None
    for pid in pids:
        if int(pid) == me:
            continue
        pdir = os.path.join(proc_root, pid)
        try:
            if os.stat(pdir).st_uid != uid:
                continue
        except OSError:
            continue
        cwd = None
        try:
            cwd = os.path.realpath(os.readlink(os.path.join(pdir, "cwd")))
        except OSError:
            pass
        if cwd:
            if inside(cwd, cand):
                return "pid %s cwd 가 후보 안" % pid
            if cwd == parent:
                comm = (_read(os.path.join(pdir, "comm")) or b"").decode("utf-8", "replace").strip()
                if comm in CARGO_COMMS or comm.startswith("cargo-"):
                    return "pid %s(%s) cwd 가 후보의 부모" % (pid, comm)
        cmd = _read(os.path.join(pdir, "cmdline"))
        if cmd:
            for a in cmd.split(b"\0"):
                if not a:
                    continue
                s = a.decode("utf-8", "replace")
                cands = [s]
                if "=" in s:
                    cands.append(s.split("=", 1)[1])
                for c in cands:
                    if c.startswith(cand):
                        return "pid %s cmdline 이 후보 경로 접두" % pid
                    if os.path.isabs(c) and inside(os.path.realpath(c), cand):
                        return "pid %s cmdline 이 후보 경로 접두" % pid
        env = _read(os.path.join(pdir, "environ"))
        if env:
            for kv in env.split(b"\0"):
                for key in (b"CARGO_TARGET_DIR=", b"CARGO_BUILD_TARGET_DIR="):
                    if kv.startswith(key):
                        v = os.path.expanduser(kv[len(key):].decode("utf-8", "replace"))
                        if not os.path.isabs(v) and cwd:
                            v = os.path.join(cwd, v)
                        if inside(os.path.realpath(v), cand):
                            return "pid %s 환경변수 %s 가 후보 안" % (pid, key[:-1].decode())
        fddir = os.path.join(pdir, "fd")
        try:
            fds = os.listdir(fddir)
        except OSError:
            fds = []
        for fd in fds:
            try:
                t = os.readlink(os.path.join(fddir, fd))
            except OSError:
                continue
            if t.startswith("/") and inside(os.path.realpath(t), cand):
                return "pid %s fd 가 후보 안 파일을 열고 있음" % pid
    return None


def git_tracked(path):
    """조건 5: git 작업트리 안이면 추적 파일이 있는가. 판정 불가면 True(보존)."""
    p = os.path.dirname(real(path))
    in_repo = False
    while True:
        if os.path.lexists(os.path.join(p, ".git")):
            in_repo = True
            break
        up = os.path.dirname(p)
        if up == p:
            break
        p = up
    if not in_repo:
        return False
    try:
        r = subprocess.run(
            ["git", "-C", os.path.dirname(real(path)), "ls-files", "-z", "--", real(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5,
            env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"), shell=False,
        )
    except Exception:
        return True
    if r.returncode != 0:
        return True
    return bool(r.stdout.strip(b"\0\n "))


def lock_all(path, max_depth=3):
    """조건 6: .cargo-lock 을 모두 잡는다. 성공하면 fd 목록, 하나라도 실패하면 None."""
    files = []
    base_depth = path.rstrip(os.sep).count(os.sep)
    for dp, dns, fns in os.walk(path, followlinks=False):
        if dp.rstrip(os.sep).count(os.sep) - base_depth >= max_depth:
            dns[:] = []
        if ".cargo-lock" in fns:
            files.append(os.path.join(dp, ".cargo-lock"))
    fds = []
    for f in files:
        try:
            if stat.S_ISLNK(os.lstat(f).st_mode):
                continue
            fd = os.open(f, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            release_locks(fds)
            return None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            release_locks(fds)
            return None
        fds.append(fd)
    return fds


def release_locks(fds):
    for fd in fds or []:
        try:
            os.close(fd)  # close 하면 flock 도 해제된다
        except OSError:
            pass


def find_targets(cfg, notes=None):
    """roots 아래 cargo target 루트 후보 목록(후보 아래로는 내려가지 않는다)."""
    skip_fs = set(cfg.get("skip_fstypes") or [])
    excl = [real(x) for x in cfg.get("exclude") or []]
    names = set(cfg.get("exclude_names") or [])
    max_depth = int(cfg.get("max_depth", 6))
    table = mount_table()
    out, seen = [], set()
    for root in cfg.get("roots") or []:
        rr = real(root)
        if not os.path.isdir(rr):
            continue
        if fs_type(rr, table) in skip_fs:
            if notes is not None:
                notes.append({"path": rr, "reason": "fstype:%s" % fs_type(rr, table)})
            continue
        try:
            dev = os.lstat(rr).st_dev
        except OSError:
            continue
        stack = [(rr, 0)]
        while stack:
            d, depth = stack.pop()
            if any(inside(d, x) for x in excl):
                continue
            try:
                if os.lstat(d).st_dev != dev:
                    continue
                if is_cargo_target_root(d):
                    if d not in seen:
                        seen.add(d)
                        out.append(d)
                    continue
                if depth >= max_depth:
                    continue
                with os.scandir(d) as it:
                    for e in it:
                        if e.name in names or not e.is_dir(follow_symlinks=False):
                            continue
                        stack.append((e.path, depth + 1))
            except OSError:
                continue
    return sorted(out)


def write_log(log_file, line):
    """1MB 초과 시 뒤 200KB 만 남기고 한 줄 추가."""
    if not log_file:
        return
    try:
        os.makedirs(os.path.dirname(log_file) or ".", exist_ok=True)
        try:
            if os.path.getsize(log_file) > (1 << 20):
                with open(log_file, "rb") as f:
                    f.seek(-200 * 1024, os.SEEK_END)
                    tail = f.read()
                with open(log_file, "wb") as f:
                    f.write(tail)
        except OSError:
            pass
        with open(log_file, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S"), line))
    except OSError:
        pass


def write_report(path, report):
    if not path:
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def run(cfg, apply, now, budget_sec, proc_root, idle_override, log_file, errors):
    t0 = time.monotonic()
    budget = Budget(budget_sec)
    press = disk_pressure(cfg)
    idle_h = float(idle_override) if idle_override is not None else (
        float((cfg.get("pressure") or {}).get("idle_hours", 12)) if press else float(cfg.get("idle_hours", 48)))
    cutoff = now - idle_h * 3600
    roots_real = [real(r) for r in cfg.get("roots") or []]
    notes = []
    cands, skipped = [], []
    for path in find_targets(cfg, notes):
        if budget.exceeded():
            skipped.append({"path": path, "reason": "budget"})
            continue
        why = is_preserved(path, cfg)
        if why:
            skipped.append({"path": path, "reason": why})
            continue
        try:
            mt = walk_max_mtime(path, cutoff, budget)
        except BudgetExceeded:
            skipped.append({"path": path, "reason": "budget"})
            continue
        if mt >= cutoff:
            skipped.append({"path": path, "reason": "recent"})
            continue
        use = cargo_in_use(path, proc_root)
        if use:
            skipped.append({"path": path, "reason": "in_use_proc", "detail": use})
            continue
        if git_tracked(path):
            skipped.append({"path": path, "reason": "git_tracked"})
            continue
        fds = lock_all(path)
        if fds is None:
            skipped.append({"path": path, "reason": "locked"})
            continue
        try:
            try:
                size = tree_bytes(path, budget)
            except BudgetExceeded:
                skipped.append({"path": path, "reason": "budget"})
                continue
            item = {"path": path, "bytes": size, "mtime": int(mt), "action": "delete", "applied": False}
            if apply:
                parent = os.path.dirname(os.path.realpath(path))
                if os.path.islink(path) or not any(inside(parent, r) for r in roots_real):
                    skipped.append({"path": path, "reason": "preserve", "detail": "삭제 직전 위치 재확인 실패"})
                    continue
                errs = []
                shutil.rmtree(path, onerror=lambda fn, p, ex: errs.append("%s: %s" % (p, ex[1])))
                item["applied"] = not os.path.lexists(path)
                for e in errs[:5]:
                    errors.append("rmtree " + e)
                write_log(log_file, "삭제 path=%s bytes=%d mtime=%s idle_h=%s applied=%s 사유=유휴+미사용+무잠금" % (
                    path, size, time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(mt)), idle_h, item["applied"]))
            cands.append(item)
        finally:
            release_locks(fds)
    totals = {
        "candidates": len(cands),
        "bytes": sum(c["bytes"] for c in cands),
        "deleted": sum(1 for c in cands if c["applied"]),
        "deleted_bytes": sum(c["bytes"] for c in cands if c["applied"]),
        "skipped": len(skipped),
    }
    return {
        "version": 1, "mode": "apply" if apply else "dry-run", "pressure": bool(press),
        "idle_hours": idle_h, "candidates": cands, "skipped": skipped, "totals": totals,
        "errors": errors, "roots_skipped": notes,
        "elapsed_sec": round(time.monotonic() - t0, 2), "note": VHDX_NOTE,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="cargo target 자동 정리(기본 dry-run)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--config")
    ap.add_argument("--idle-hours", type=float)
    ap.add_argument("--budget", type=float, default=240)
    ap.add_argument("--report")
    ap.add_argument("--log-file", default=os.path.join(os.path.expanduser("~"), ".claude", "logs", "cargo_cleanup.log"))
    ap.add_argument("--now", type=float)
    ap.add_argument("--fail-open", action="store_true")
    ap.add_argument("--proc-root", default="/proc")
    a = ap.parse_args(argv)
    errors = []
    try:
        cfg = load_config(a.config, errors)
        rep = run(cfg, a.apply, a.now if a.now is not None else time.time(), a.budget,
                  a.proc_root, a.idle_hours, a.log_file, errors)
        write_report(a.report, rep)
        t = rep["totals"]
        line = "mode=%s pressure=%s idle_h=%s 후보=%d(%.2fGiB) 삭제=%d(%.2fGiB) 보존=%d 오류=%d | %s" % (
            rep["mode"], rep["pressure"], rep["idle_hours"], t["candidates"], t["bytes"] / (1 << 30),
            t["deleted"], t["deleted_bytes"] / (1 << 30), t["skipped"], len(errors), VHDX_NOTE)
        write_log(a.log_file, line)
        print(line)
        return 0
    except Exception as e:
        write_log(a.log_file, "예외 %r" % (e,))
        print("cargo_cleanup 예외: %r" % (e,), file=sys.stderr)
        return 0 if a.fail_open else 1


if __name__ == "__main__":
    sys.exit(main())
