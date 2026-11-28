# 실행기 세션 사본(/tmp/cc-<ID>)의 ② 부류 파일을 프로필로 주기 동기화하는 도구 — settings.json 의 hooks 키는 전파하지 않는다
"""주기 동기화(B8, 기준 계획 §5-10 ②).

대상(② 부류 — 종전에는 종료 때만 동기화): settings.json · .claude.json · history.jsonl · plans/ · backups/
판정은 실행기 sync_back 과 같다.
  - mtime 비교: 세션 사본이 프로필보다 새로울 때만 쓴다(다른 세션이 더 최근에 쓴 프로필은 덮지 않는다).
  - 계정 전환: 세션 계정(oauthAccount.accountUuid)이 시작 계정·프로필 계정과 같을 때만 .claude.json 을 쓴다.
    다르면(세션 /login·다른 세션의 프로필 계정 변경) 계정 파일은 건드리지 않는다(종료 시 실행기의 계정 전파가 맡는다).
  - settings.json: 세션 사본의 hooks 키는 전파하지 않는다. 프로필에 hooks 키가 있으면 그 값을 그대로 둔다.
  - 자격증명(.credentials.json)은 다루지 않는다(실행기 감시 루프가 즉시 전파한다).
폴더(plans·backups)는 새로운 파일만 덧쓰고 지우지 않는다(종료 시 sync_back 이 --delete 로 맞춘다).

CLI
  python3 -B profile_sync.py once     --tmp <세션 사본> --profile <프로필>       → stdout "SYNCED <n>"
  python3 -B profile_sync.py settings --tmp <세션 사본> --profile <프로필>       → settings.json 하나만(종료 경로)
  python3 -B profile_sync.py loop     --tmp <세션 사본> --profile <프로필> [--interval 60] [--parent-pid N]
"""
import json
import os
import signal
import sys
import tempfile
import time

FILES = ("settings.json", ".claude.json", "history.jsonl")
DIRS = ("plans", "backups")
ACCOUNT_FILES = (".claude.json",)
DROP_KEYS = ("hooks",)
DEFAULT_INTERVAL = 60


def _acct_uuid(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    a = d.get("oauthAccount") if isinstance(d, dict) else None
    u = a.get("accountUuid") if isinstance(a, dict) else ""
    return u if isinstance(u, str) else ""


def account_same(tmp, profile):
    """세션 계정 == 시작 계정 == 프로필 계정일 때만 True(계정 파일 동기화 허용)."""
    s = _acct_uuid(os.path.join(tmp, ".claude.json"))
    p = _acct_uuid(os.path.join(profile, ".claude.json"))
    try:
        with open(os.path.join(tmp, ".cas_start_uuid"), encoding="utf-8") as f:
            t = f.readline().strip()
    except OSError:
        t = None
    if not s or p is None:
        return False
    if t is not None and t != s:
        return False
    return s == p


def _newer(src, dst):
    try:
        ss = os.stat(src)
    except OSError:
        return False
    try:
        ds = os.stat(dst)
    except OSError:
        return True
    return ss.st_mtime > ds.st_mtime


def _write_atomic(dst, data, mtime):
    """dst 가 링크면 실경로에 덮어쓴다(sync_back 의 cp -p 와 같은 의미). 아니면 같은 폴더 임시 파일 → rename."""
    if os.path.islink(dst):
        real = os.path.realpath(dst)
        with open(real, "wb") as f:
            f.write(data)
        os.utime(real, (mtime, mtime))
        return
    d = os.path.dirname(dst) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".psync.", dir=d)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.utime(tmp, (mtime, mtime))
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def sync_settings(tmp, profile):
    """settings.json — hooks 키 제외. 쓰면 True."""
    src = os.path.join(tmp, "settings.json")
    dst = os.path.join(profile, "settings.json")
    if not os.path.isfile(src) or not _newer(src, dst):
        return False
    try:
        with open(src, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(s, dict):
        return False
    prof = {}
    if os.path.isfile(dst):
        try:
            with open(dst, encoding="utf-8") as f:
                prof = json.load(f)
        except (OSError, ValueError):
            prof = {}
        if not isinstance(prof, dict):
            prof = {}
    out = {k: v for k, v in s.items() if k not in DROP_KEYS}
    for k in DROP_KEYS:
        if k in prof:
            out[k] = prof[k]
    data = (json.dumps(out, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _write_atomic(dst, data, os.stat(src).st_mtime)
    return True


def _copy_file(src, dst):
    if os.path.islink(src) or not os.path.isfile(src) or not _newer(src, dst):
        return False
    with open(src, "rb") as f:
        data = f.read()
    _write_atomic(dst, data, os.stat(src).st_mtime)
    return True


def _copy_tree(src, dst):
    n = 0
    if not os.path.isdir(src) or os.path.islink(src):
        return 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        rel = os.path.relpath(root, src)
        for fn in files:
            s = os.path.join(root, fn)
            d = os.path.normpath(os.path.join(dst, rel, fn))
            try:
                if _copy_file(s, d):
                    n += 1
            except OSError:
                continue
    return n


def once(tmp, profile):
    if not os.path.isdir(tmp) or not os.path.isdir(profile):
        return 0
    n = 0
    same = account_same(tmp, profile)
    for fn in FILES:
        if fn in ACCOUNT_FILES and not same:
            continue
        try:
            if fn == "settings.json":
                n += 1 if sync_settings(tmp, profile) else 0
            elif _copy_file(os.path.join(tmp, fn), os.path.join(profile, fn)):
                n += 1
        except OSError:
            continue
    for dn in DIRS:
        n += _copy_tree(os.path.join(tmp, dn), os.path.join(profile, dn))
    return n


def _alive(pid):
    if not pid:
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def loop(tmp, profile, interval, parent_pid):
    stop = {"v": False}

    def _term(_s, _f):
        stop["v"] = True

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGHUP, _term)
    while not stop["v"]:
        t_end = time.monotonic() + interval
        while not stop["v"] and time.monotonic() < t_end:
            time.sleep(min(1.0, max(0.05, t_end - time.monotonic())))
        if stop["v"] or not os.path.isdir(tmp) or not _alive(parent_pid):
            break
        try:
            once(tmp, profile)
        except Exception:  # 주기 동기화 실패는 다음 주기에 다시 한다(세션 진행 방해 금지)
            pass
    return 0


def _main(argv):
    if not argv or argv[0] not in ("once", "settings", "loop"):
        sys.stderr.write(__doc__)
        return 2
    cmd = argv[0]
    opts = {"tmp": None, "profile": None, "interval": str(DEFAULT_INTERVAL), "parent_pid": "0"}
    i = 1
    while i < len(argv):
        k = argv[i][2:].replace("-", "_") if argv[i].startswith("--") else None
        if k not in opts or i + 1 >= len(argv):
            sys.stderr.write("profile_sync: 인자 오류 %s\n" % argv[i])
            return 2
        opts[k] = argv[i + 1]
        i += 2
    tmp, profile = opts["tmp"], opts["profile"]
    if not tmp or not profile or not tmp.startswith("/") or not profile.startswith("/"):
        sys.stderr.write("profile_sync: --tmp·--profile 은 절대경로\n")
        return 2
    if os.path.realpath(tmp) == os.path.realpath(profile):
        sys.stderr.write("profile_sync: 사본과 프로필이 같다\n")
        return 2
    if cmd == "settings":
        try:
            print("SYNCED %d" % (1 if sync_settings(tmp, profile) else 0))
        except OSError as e:
            sys.stderr.write("profile_sync: %s\n" % e)
            return 1
        return 0
    if cmd == "once":
        print("SYNCED %d" % once(tmp, profile))
        return 0
    try:
        interval = max(1, int(opts["interval"]))
        ppid = int(opts["parent_pid"])
    except ValueError:
        sys.stderr.write("profile_sync: --interval·--parent-pid 는 정수\n")
        return 2
    return loop(tmp, profile, interval, ppid)


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
