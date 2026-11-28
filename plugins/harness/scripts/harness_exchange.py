# 대화 기록·plugins·history·세션 레지스트리를 새 위치로 맞바꾸는 데이터 교환 도구(B7, 실홈은 --live 명시 때만)
"""harness_exchange — 하네스 정본 전환 B7 데이터 교환.

교환 대상(사용자 홈 U, 하네스 홈 H, AI 루트 A)
    projects  옛 A/.wsl-home/claude-projects        → 새 U/.claude/projects 실폴더   (새 위치에 옛 폴더 링크가 있다)
    plugins   옛 A/.wsl-home/claude-plugins         → 새 U/.claude/plugins 실폴더    (같음)
    history   옛 A/.wsl-home/claude-history.jsonl   → 새 U/.claude/history.jsonl 실파일 (같음)
    sessions  옛 U/.cache/claude-shared-sessions    → 새 H/sessions 실폴더          (새 위치가 비어 있다)
    교환 뒤 옛 경로는 새 위치를 가리키는 링크가 된다(옛 경로 폴백은 B14 까지 유지).

절차(계획서 conv_179552300797 §5-5)
    주 수단은 쓰기 중지 게이트다. <H>/state/transition.lock 을 잡고(다른 전환 실행과 배제),
    옛 경로 아래 열린 파일·작업 폴더가 0 인지 /proc 로 확인한 뒤에만 옮긴다(열린 파일이 있으면 rc=4, 아무것도 안 바꾼다).
    옮기는 동작은 renameat2(RENAME_EXCHANGE) 보조다.
      1. (새 위치가 비어 있으면) 새 위치에 옛 경로를 가리키는 링크를 만든다.
      2. 옛 경로 옆에 새 위치를 가리키는 임시 링크 <old>.swap_tmp 를 준비한다.
      3. 새 위치 링크와 옛 실체를 맞바꾼다(새 위치가 실체, 옛 경로는 자기 자신을 가리키는 링크 — 순환 창).
      4. 임시 링크를 옛 경로로 rename 해 덮는다.
    renameat2 가 없으면(또는 시험 주입) 게이트 안에서 unlink·rename·symlink 로 대신한다.
    두 경로의 장치 번호가 다르면 거부한다. 3 직후 중단돼도 다시 apply 하면 순환 창 상태를 알아보고 마무리한다(멱등).

부명령
    plan     --root <U> [--live] [--ai-root A] [--home H] [--items a,b]        상태만 본다(쓰기 0)
    apply    --root <U> [--live --confirm-stopped] [--allow-open] [...]          교환
    rollback --root <U> [--live --confirm-stopped] [--allow-open] [...]          역순 교환(원복)

경로 게이트
    --live 없이: --root 는 실제 사용자 홈·그 조상·실홈 .claude/.harness 아래(세션 work/tmp 제외)·/tmp/cc-* 가 아니어야 하고
                 일반 파일 표식 <root>/.rehearsal_root(내용 비지 않음)가 있어야 한다. A·H 와 모든 대상 실경로는 --root 안이어야 한다.
    --live:      --root 는 실제 사용자 홈이어야 하고, apply·rollback 은 --confirm-stopped(쓰는 세션 전부 중지 확인)가 있어야 하며
                 --allow-open 과 함께 쓰지 못한다.

기록
    <H>/state/transition.json 의 steps.exchange 에 started_at·finished_at·rolled_back_at·items(원래 링크 값·상태)·counts 를
    transition.lock 을 쥔 채 원자 교체로 남긴다(harness_transition 과 같은 파일·같은 잠금).

rc 규약
    0 완료(또는 이미 완료) / 1 실패(파일 수 감소 등) / 2 전제 불충족(충돌 배치·장치 다름·--confirm-stopped 없음)
    3 경로 게이트 거부 / 4 대기(잠금 점유·열린 파일 있음) / 64 인자 오류
"""
import argparse
import ctypes
import fcntl
import json
import os
import sys
import tempfile
import time

RC_OK, RC_FAIL, RC_PRE, RC_GATE, RC_WAIT, RC_ARGS = 0, 1, 2, 3, 4, 64
MARKER = ".rehearsal_root"
RENAME_EXCHANGE = 2
AT_FDCWD = -100
ITEM_NAMES = ("projects", "plugins", "history", "sessions")


class Refuse(Exception):
    def __init__(self, msg, rc=RC_PRE):
        Exception.__init__(self, msg)
        self.rc = rc


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("인자 오류: %s\n" % message)
        sys.exit(RC_ARGS)


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def fault(name):
    """시험 주입(HX_FAULT=이름[,이름…]). 실운영에서는 쓰지 않는다."""
    return name in [x.strip() for x in os.environ.get("HX_FAULT", "").split(",") if x.strip()]


def real_home():
    try:
        import pwd
        return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, KeyError):
        return os.path.realpath(os.path.expanduser("~"))


def _inside(p, root):
    r = os.path.realpath(root).rstrip("/") + "/"
    return (os.path.realpath(p).rstrip("/") + "/").startswith(r)


def _under_abs(p, root):
    r = os.path.abspath(root).rstrip("/") + "/"
    return (os.path.abspath(p).rstrip("/") + "/").startswith(r)


def _work_tmp(p):
    return "/session-env/" in p and "/work/tmp/" in (p.rstrip("/") + "/")


# ───────────────────────── 문맥·게이트 ─────────────────────────
def _read_first_line(path):
    try:
        with open(path, encoding="utf-8") as f:
            v = f.readline().strip()
    except OSError:
        return None
    return v if v.startswith("/") else None


def _live_ai_root():
    here = os.path.dirname(os.path.realpath(__file__))
    try:
        sys.path.insert(0, here)
        import harness_ai_root as _air
        r = _air.resolve()
        if r:
            return r
    except Exception:
        pass
    raise Refuse("AI 루트를 정할 수 없다(--ai-root 로 지정)")


def make_ctx(a):
    rh = real_home()
    root = os.path.realpath(os.path.abspath(a.root)) if a.root else ""
    if not root or not os.path.isdir(root):
        raise Refuse("--root 가 폴더가 아니다: %s" % a.root, RC_GATE)
    if a.live:
        if root != rh:
            raise Refuse("--live 는 실제 사용자 홈(%s)만 다룬다: %s" % (rh, root), RC_GATE)
        if a.cmd in ("apply", "rollback"):
            if not a.confirm_stopped:
                raise Refuse("--live %s 는 --confirm-stopped(쓰는 세션 전부 중지 확인)가 필요하다" % a.cmd, RC_PRE)
            if a.allow_open:
                raise Refuse("--live 는 --allow-open 과 함께 쓰지 않는다(쓰기 중지 게이트가 주 수단)", RC_PRE)
        U = rh
        A = os.path.abspath(a.ai_root) if a.ai_root else _live_ai_root()
        H = os.path.abspath(a.home) if a.home else (
            _read_first_line(os.path.join(rh, ".config", "claude-harness", "harness_home")) or os.path.join(rh, ".harness"))
    else:
        bad = None
        if root in ("/", "/home", "/tmp") or root == rh or _inside(rh, root):
            bad = "실제 사용자 홈이거나 그 조상이다"
        elif root.startswith("/tmp/cc-"):
            bad = "실행기 설정 폴더(/tmp/cc-*) 아래다"
        else:
            for sub in (".claude", ".harness"):
                if _inside(root, os.path.join(rh, sub)) and not (sub == ".claude" and _work_tmp(root)):
                    bad = "실홈 %s 아래다(세션 work/tmp 제외)" % sub
        if bad:
            raise Refuse("--live 없이 이 루트는 다룰 수 없다 — %s: %s" % (bad, root), RC_GATE)
        m = os.path.join(root, MARKER)
        if os.path.islink(m) or not os.path.isfile(m) or os.path.getsize(m) == 0:
            raise Refuse("시험 루트 표식이 없다: %s" % m, RC_GATE)
        U = root
        A = os.path.abspath(a.ai_root) if a.ai_root else os.path.join(root, "Project", "AI")
        H = os.path.abspath(a.home) if a.home else os.path.join(root, ".harness")
        for nm, p in (("--ai-root", A), ("--home", H)):
            if not (_under_abs(p, root) and _inside(p if os.path.lexists(p) else os.path.dirname(p), root)):
                raise Refuse("%s 가 --root 밖이다: %s" % (nm, p), RC_GATE)
    items = build_items(U, H, A)
    if a.items:
        want = [x.strip() for x in a.items.split(",") if x.strip()]
        for w in want:
            if w not in ITEM_NAMES:
                raise Refuse("알 수 없는 항목: %s" % w, RC_ARGS)
        items = [it for it in items if it["name"] in want]
    return {"live": bool(a.live), "U": U, "H": H, "A": A, "root": root, "items": items,
            "tj": os.path.join(H, "state", "transition.json"), "lock": os.path.join(H, "state", "transition.lock")}


def build_items(U, H, A):
    wh = os.path.join(A, ".wsl-home")
    return [
        {"name": "projects", "old": os.path.join(wh, "claude-projects"), "new": os.path.join(U, ".claude", "projects"),
         "kind": "dir", "mode": "link_at_new"},
        {"name": "plugins", "old": os.path.join(wh, "claude-plugins"), "new": os.path.join(U, ".claude", "plugins"),
         "kind": "dir", "mode": "link_at_new"},
        {"name": "history", "old": os.path.join(wh, "claude-history.jsonl"), "new": os.path.join(U, ".claude", "history.jsonl"),
         "kind": "file", "mode": "link_at_new"},
        {"name": "sessions", "old": os.path.join(U, ".cache", "claude-shared-sessions"), "new": os.path.join(H, "sessions"),
         "kind": "dir", "mode": "empty_new"},
    ]


# ───────────────────────── 상태 판정 ─────────────────────────
def _real_kind(p, kind):
    if os.path.islink(p):
        return False
    return os.path.isdir(p) if kind == "dir" else os.path.isfile(p)


def _self_loop(p):
    try:
        return os.path.islink(p) and os.readlink(p) in (p, os.path.abspath(p))
    except OSError:
        return False


def classify(c, it):
    """상태: done·pending·loop(apply 중단 뒤)·rb_loop(rollback 중단 뒤)·absent·conflict(사유)."""
    old, new, kind = it["old"], it["new"], it["kind"]
    if not c["live"]:
        for p in (old, new):
            if os.path.lexists(p) and not _self_loop(p) and not _inside(p, c["root"]):
                return "conflict", "실경로가 --root 밖이다: %s → %s" % (p, os.path.realpath(p))
    oe, ne = os.path.lexists(old), os.path.lexists(new)
    ol, nl = os.path.islink(old), os.path.islink(new)
    if ne and _real_kind(new, kind):
        if ol and _self_loop(old):
            return "loop", ""
        if ol and os.path.realpath(old) == os.path.realpath(new):
            return "done", ""
        if not oe:
            return "conflict", "새 위치만 실체이고 옛 경로가 없다(옛 링크 복구 필요)"
        return "conflict", "새 위치·옛 경로가 둘 다 실체이거나 옛 링크가 다른 곳을 가리킨다"
    if oe and _real_kind(old, kind):
        if nl and _self_loop(new):
            return "rb_loop", ""
        if not ne:
            return ("pending", "") if it["mode"] == "empty_new" else ("conflict", "새 위치 링크가 없다")
        if nl and os.path.realpath(new) == os.path.realpath(old):
            return "pending", ""
        return "conflict", "새 위치가 옛 실체를 가리키는 링크가 아니다"
    if not oe and (not ne or (nl and not os.path.exists(new))):
        return "absent", ""
    return "conflict", "알 수 없는 배치(old=%s new=%s)" % ("link" if ol else ("있음" if oe else "없음"),
                                                     "link" if nl else ("있음" if ne else "없음"))


def same_device(it):
    try:
        d_old = os.lstat(it["old"]).st_dev
        d_new = os.stat(os.path.dirname(it["new"]) or "/").st_dev
    except OSError:
        return False
    if fault("devdiff"):
        return False
    return d_old == d_new


def count_files(p):
    if os.path.isfile(p):
        return 1
    n = 0
    for _dp, _dn, fn in os.walk(p):
        n += len(fn)
    return n


def open_users(reals):
    """reals(실경로) 아래를 여는 fd·cwd 를 가진 프로세스 목록 — 자기 자신 제외, 읽을 수 없는 프로세스는 건너뛴다."""
    me = os.getpid()
    pre = [r.rstrip("/") for r in reals if r]
    hits = []

    def match(t):
        return any(t == r or t.startswith(r + "/") for r in pre)

    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == me:
            continue
        base = os.path.join("/proc", pid)
        try:
            cwd = os.readlink(os.path.join(base, "cwd"))
            if match(cwd):
                hits.append((int(pid), "cwd", cwd))
        except OSError:
            pass
        try:
            fds = os.listdir(os.path.join(base, "fd"))
        except OSError:
            continue
        for fd in fds:
            try:
                t = os.readlink(os.path.join(base, "fd", fd))
            except OSError:
                continue
            if match(t):
                hits.append((int(pid), "fd", t))
    return hits


# ───────────────────────── 기록·잠금 ─────────────────────────
def jload(p):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def jsave(p, data):
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tj.", dir=os.path.dirname(p))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def tload(c):
    t = jload(c["tj"])
    if not isinstance(t, dict):
        t = {"schema": "harness-transition/1", "home": c["H"], "user_home": c["U"], "live": c["live"],
             "steps": {}, "redeploys": [], "touched": [], "cutover_at": None, "history": []}
    t.setdefault("steps", {})
    t.setdefault("history", [])
    return t


class Lock(object):
    """harness_transition 과 같은 transition.lock(flock, 비대기)."""

    def __init__(self, c):
        self.p = c["lock"]
        self.f = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.p), mode=0o700, exist_ok=True)
        self.f = open(self.p, "a")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            raise Refuse("다른 전환 실행이 transition.lock 을 쥐고 있다(LOCKED)", RC_WAIT)
        return self

    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


# ───────────────────────── 교환 동작 ─────────────────────────
_RENAMEAT2 = []


def _renameat2():
    if fault("no_renameat2"):
        return None
    if not _RENAMEAT2:
        fn = None
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            fn = getattr(libc, "renameat2", None)
            if fn is not None:
                fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
                fn.restype = ctypes.c_int
        except OSError:
            fn = None
        _RENAMEAT2.append(fn)
    return _RENAMEAT2[0]


def _exchange(a, b):
    fn = _renameat2()
    rc = fn(AT_FDCWD, os.fsencode(a), AT_FDCWD, os.fsencode(b), RENAME_EXCHANGE)
    if rc != 0:
        err = ctypes.get_errno()
        raise OSError(err, "renameat2 교환 실패: %s" % os.strerror(err))


def _place_link(target, path):
    """path 를 target 을 가리키는 링크로 원자 교체한다(옆 임시 링크 → rename)."""
    tmp = path + ".swap_tmp"
    if os.path.islink(tmp):
        os.unlink(tmp)
    elif os.path.lexists(tmp):
        raise Refuse("임시 링크 자리에 링크가 아닌 것이 있다: %s" % tmp)
    os.symlink(target, tmp)
    os.rename(tmp, path)


def do_apply_item(it, st):
    old, new = it["old"], it["new"]
    if st == "loop":
        _place_link(new, old)
        return "renameat2" if _renameat2() else "fallback"
    if it["mode"] == "empty_new" and not os.path.lexists(new):
        os.makedirs(os.path.dirname(new), mode=0o700, exist_ok=True)
        os.symlink(old, new)                      # 1. 새 위치에 옛 경로 링크
    if _renameat2():
        tmp = old + ".swap_tmp"
        if os.path.islink(tmp):
            os.unlink(tmp)
        os.symlink(new, tmp)                      # 2. 옛 경로 옆 임시 링크(→ 새 위치)
        _exchange(new, old)                       # 3. 교환 — 새 위치 실체, 옛 경로 순환 창
        if fault("crash_after_exchange"):
            os._exit(70)
        os.rename(tmp, old)                       # 4. 옛 경로를 새 위치 링크로 덮는다
        return "renameat2"
    os.unlink(new)                                # 대체 경로(게이트 안에서만): 링크 제거 → 실체 이동 → 옛 경로 링크
    os.rename(old, new)
    _place_link(new, old)
    return "fallback"


def do_rollback_item(it, st, orig_link):
    old, new = it["old"], it["new"]
    if st == "rb_loop":
        pass
    elif _renameat2():
        tmp = new + ".swap_tmp"
        if os.path.islink(tmp):
            os.unlink(tmp)
        os.symlink(orig_link or old, tmp)
        _exchange(old, new)                       # 옛 경로 실체, 새 위치 순환 창
        if fault("crash_after_exchange"):
            os._exit(70)
        os.rename(tmp, new)
    else:
        os.unlink(old)
        os.rename(new, old)
        os.symlink(orig_link or old, new)
    if st == "rb_loop":
        _place_link(orig_link or old, new)
    if it["mode"] == "empty_new" and os.path.islink(new):
        os.unlink(new)                            # 원래 비어 있던 새 위치는 비운다


# ───────────────────────── 부명령 ─────────────────────────
def _states(c):
    out = []
    for it in c["items"]:
        st, why = classify(c, it)
        out.append((it, st, why))
    return out


def cmd_plan(c, a):
    states = _states(c)
    for it, st, why in states:
        dev = same_device(it) if st in ("pending", "loop") else None
        print("ITEM %s state=%s same_dev=%s old=%s new=%s%s" % (it["name"], st, dev, it["old"], it["new"],
                                                                (" why=" + why) if why else ""))
    reals = [os.path.realpath(it["old"]) for it, st, _ in states if st == "pending"]
    users = open_users(reals) if reals else []
    print("PLAN live=%d items=%d pending=%d open_files=%d" % (
        int(c["live"]), len(states), sum(1 for _, s, _ in states if s in ("pending", "loop")), len(users)))
    return RC_OK if not any(s == "conflict" for _, s, _ in states) else RC_PRE


def _gate_open(reals, allow_open):
    users = open_users(reals) if reals else []
    for pid, kind, path in users[:20]:
        print("OPEN pid=%d %s %s" % (pid, kind, path))
    if users and not allow_open:
        print("OPEN_FILES=%d — 쓰기 중지 게이트 미통과(아무것도 바꾸지 않음)" % len(users))
        raise Refuse("옛 경로를 연 프로세스가 있다(%d건)" % len(users), RC_WAIT)
    return len(users)


def cmd_apply(c, a):
    with Lock(c):
        states = _states(c)
        bad = [(it, why) for it, st, why in states if st == "conflict"]
        for it, why in bad:
            print("CONFLICT %s %s" % (it["name"], why))
        if bad:
            raise Refuse("충돌 배치 %d건 — 교환하지 않는다" % len(bad))
        todo = [(it, st) for it, st, _ in states if st in ("pending", "loop", "rb_loop")]
        t = tload(c)
        ex = t["steps"].setdefault("exchange", {})
        ex.setdefault("items", {})
        if not todo:
            if not ex.get("finished_at"):
                ex["finished_at"] = now()
                t["history"].append({"ts": now(), "step": "exchange", "action": "apply_noop"})
                jsave(c["tj"], t)
            print("EXCHANGE already_done items=%d" % len(states))
            return RC_OK
        for it, st in todo:
            if st == "pending" and not same_device(it):
                raise Refuse("장치 번호가 다르다(같은 파일 시스템에서만 교환): %s ↔ %s" % (it["old"], it["new"]))
        if a.allow_open and not _renameat2():
            raise Refuse("renameat2 가 없으면 --allow-open 을 쓰지 않는다(대체 경로는 게이트 필수)")
        reals = [os.path.realpath(it["old"]) for it, st in todo if st in ("pending", "rb_loop")] + \
                [os.path.realpath(it["new"]) for it, st in todo if st == "loop"]
        n_open = _gate_open(reals, a.allow_open)
        ex["started_at"] = ex.get("started_at") or now()
        ex["finished_at"] = None
        ex["live"] = c["live"]
        counts = {}
        for it, st in todo:
            rec = ex["items"].setdefault(it["name"], {})
            if st == "rb_loop":
                _place_link(rec.get("orig_new_link") or it["old"], it["new"])
                if it["mode"] == "empty_new" and os.path.islink(it["new"]):
                    os.unlink(it["new"])
                st = "pending"
            if st == "pending":
                rec.setdefault("orig_new_link", os.readlink(it["new"]) if os.path.islink(it["new"]) else None)
                rec["old"], rec["new"], rec["mode"] = it["old"], it["new"], it["mode"]
                before = count_files(it["old"])
            else:
                before = count_files(it["new"])
            rec["state"] = "exchanging"
            jsave(c["tj"], t)
            how = do_apply_item(it, st)
            after = count_files(it["new"])
            counts[it["name"]] = (before, after)
            rec.update(state="done", method=how, files_before=before, files_after=after, done_at=now())
            jsave(c["tj"], t)
        shrink = [n for n, (b, f) in counts.items() if f < b]
        ex["finished_at"] = now() if not shrink else None
        t["history"].append({"ts": now(), "step": "exchange", "action": "apply", "items": sorted(counts)})
        jsave(c["tj"], t)
    match = all(b == f for b, f in counts.values())
    print("EXCHANGE apply items=%s count_match=%d open_files=%d" % (",".join(sorted(counts)), int(match), n_open))
    if shrink:
        print("FAIL 파일 수 감소: %s" % ",".join(shrink))
        return RC_FAIL
    return RC_OK


def cmd_rollback(c, a):
    with Lock(c):
        states = _states(c)
        bad = [(it, why) for it, st, why in states if st == "conflict"]
        for it, why in bad:
            print("CONFLICT %s %s" % (it["name"], why))
        if bad:
            raise Refuse("충돌 배치 %d건 — 원복하지 않는다" % len(bad))
        t = tload(c)
        ex = t["steps"].setdefault("exchange", {})
        ex.setdefault("items", {})
        todo = [(it, st) for it, st, _ in states if st in ("done", "loop", "rb_loop")]
        if not todo:
            print("ROLLBACK nothing items=%d" % len(states))
            return RC_OK
        if a.allow_open and not _renameat2():
            raise Refuse("renameat2 가 없으면 --allow-open 을 쓰지 않는다")
        reals = [os.path.realpath(it["new"]) for it, st in todo if st != "rb_loop"] + \
                [os.path.realpath(it["old"]) for it, st in todo if st == "rb_loop"]
        n_open = _gate_open(reals, a.allow_open)
        counts = {}
        for it, st in todo:
            rec = ex["items"].setdefault(it["name"], {})
            if st == "loop":
                _place_link(it["new"], it["old"])
                st = "done"
            before = count_files(it["new"] if st == "done" else it["old"])
            rec["state"] = "rolling_back"
            jsave(c["tj"], t)
            do_rollback_item(it, st, rec.get("orig_new_link"))
            after = count_files(it["old"])
            counts[it["name"]] = (before, after)
            rec.update(state="rolled_back", rolled_back_at=now())
            jsave(c["tj"], t)
        ex["finished_at"] = None
        ex["rolled_back_at"] = now()
        t["history"].append({"ts": now(), "step": "exchange", "action": "rollback", "items": sorted(counts)})
        jsave(c["tj"], t)
    shrink = [n for n, (b, f) in counts.items() if f < b]
    print("ROLLBACK items=%s count_match=%d open_files=%d" % (
        ",".join(sorted(counts)), int(all(b == f for b, f in counts.values())), n_open))
    return RC_FAIL if shrink else RC_OK


def main(argv=None):
    p = _Parser(description="하네스 정본 전환 B7 데이터 교환")
    sub = p.add_subparsers(dest="cmd")
    for name in ("plan", "apply", "rollback"):
        s = sub.add_parser(name)
        s.add_argument("--root", required=True, help="사용자 홈(시험은 표식이 있는 임시 홈)")
        s.add_argument("--live", action="store_true")
        s.add_argument("--confirm-stopped", action="store_true")
        s.add_argument("--allow-open", action="store_true", help="열린 파일이 있어도 renameat2 로 진행(리허설용)")
        s.add_argument("--ai-root")
        s.add_argument("--home", help="하네스 홈(기본 <root>/.harness, live 는 포인터 또는 ~/.harness)")
        s.add_argument("--items", help="쉼표 목록(projects,plugins,history,sessions)")
        s.error = p.error
    a = p.parse_args(argv)
    if a.cmd is None:
        p.error("부명령이 필요하다(plan|apply|rollback)")
    try:
        c = make_ctx(a)
        if a.cmd == "plan":
            return cmd_plan(c, a)
        if a.cmd == "apply":
            return cmd_apply(c, a)
        return cmd_rollback(c, a)
    except Refuse as e:
        print("REFUSE %s" % e)
        return e.rc
    except OSError as e:
        print("ERROR %s" % e)
        return RC_FAIL


if __name__ == "__main__":
    sys.exit(main())
