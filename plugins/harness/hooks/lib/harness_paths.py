# 하네스 경로를 한 곳에서 해석하는 모듈(B1 파이썬 판) — release·dev·legacy 3모드
"""하네스 경로 해석 모듈.

모드 판정(위에서부터).
- release: 자기 실 hooks 위치에서 위로 판 트리 표식 `.harness_root` 가 있고,
  그 표식 폴더의 부모 이름이 `releases` 다(그 밖 조상의 표식은 무시).
  하네스 홈 = 표식 판 트리의 두 단계 위(`releases` 의 부모).
- dev: 명시 인자 `--home <임시 홈>`(init(home=...))이 있을 때만. 그 홈 아래만 쓴다.
- legacy(self-relative): 그 밖 전부(AI 원본·worktree·/tmp 사본·비표준 설치).
  자기 실 hooks 위치 기준 상대 공식으로 지금 경로와 같은 값을 낸다.
  지금 위치가 없는 새 상태 종류는 자기 실경로가 live hooks(사용자 홈 아래 .claude 의 hooks 실경로)와
  같을 때만 하네스 홈(포인터 `~/.config/claude-harness/harness_home`, 없으면 `~/.harness`)
  아래에, 그 밖의 트리는 `<self>/.state` 아래에 둔다.

환경변수 `oh_home`·`HARNESS_HOME` 은 모드·홈 선택에 쓰지 않는다.
실패는 HarnessPathError 로 알린다. 빈 값으로 경로를 조립하지 않는다.
CLI: python3 -B harness_paths.py --dump [--home H] [--uuid U] [--self P] [--switch N] [--project P] [--lines]
"""
import os
import re
import sys

MARKER = ".harness_root"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class HarnessPathError(ValueError):
    """경로를 안전하게 낼 수 없을 때."""


_CTX = None
_ARGS = {"home": None, "self_path": None, "uuid": None}


def init(home=None, self_path=None, uuid=None):
    """해석 문맥을 다시 정한다. home 은 dev 모드 명시 인자다."""
    global _CTX
    _ARGS["home"] = home
    _ARGS["self_path"] = self_path
    _ARGS["uuid"] = uuid
    _CTX = None


def _env_home():
    h = os.environ.get("HOME", "")
    if not h or not h.startswith("/"):
        return None
    return h.rstrip("/") or "/"


def _read_first_line(path):
    try:
        with open(path, encoding="utf-8") as f:
            line = f.readline().strip()
    except OSError:
        return None
    if not line or not line.startswith("/"):
        return None
    return line.rstrip("/") or "/"


def _resolve_self(self_path):
    if self_path:
        p = os.path.abspath(self_path)
        if os.path.isfile(p):
            p = os.path.dirname(p)
            if os.path.basename(p) == "lib":
                p = os.path.dirname(p)
        return os.path.realpath(p)
    here = os.path.dirname(os.path.realpath(__file__))
    return os.path.realpath(os.path.dirname(here))


def _find_marker(start):
    """표식 폴더의 부모 이름이 releases 일 때만 판 트리로 인정한다(조상 아무 곳의 표식은 무시)."""
    d = start
    while True:
        if (d != "/" and os.path.exists(os.path.join(d, MARKER))
                and os.path.basename(os.path.dirname(d)) == "releases"):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def _ctx():
    global _CTX
    if _CTX is not None:
        return _CTX
    s = _resolve_self(_ARGS["self_path"])
    c = {"self": s, "uuid": _ARGS["uuid"], "env_home": _env_home()}
    root = _find_marker(s)
    if root is not None:
        c["mode"] = "release"
        c["root"] = root
        c["home"] = os.path.dirname(os.path.dirname(root))
    elif _ARGS["home"]:
        h = _ARGS["home"]
        if not h.startswith("/"):
            raise HarnessPathError("--home 은 절대경로여야 한다: %s" % h)
        c["mode"] = "dev"
        c["home"] = os.path.normpath(h)
    else:
        c["mode"] = "legacy"
        live = False
        eh = c["env_home"]
        if eh:
            lh = os.path.join(eh, ".claude", "hooks")
            live = os.path.isdir(lh) and os.path.realpath(lh) == s
        c["live"] = live
        if live:
            ptr = _read_first_line(os.path.join(eh, ".config", "claude-harness", "harness_home"))
            c["home"] = ptr or os.path.join(eh, ".harness")
        else:
            c["home"] = os.path.join(s, ".state")
    _CTX = c
    return c


def mode():
    return _ctx()["mode"]


def harness_home():
    return _ctx()["home"]


def state_dir():
    return os.path.join(_ctx()["home"], "state")


def logs_dir(kind="hooks"):
    c = _ctx()
    if c["mode"] == "legacy":
        return os.path.join(c["self"], "logs")
    if kind in ("", "hooks", None):
        return os.path.join(c["home"], "logs")
    _check_name(kind)
    return os.path.join(c["home"], "logs", kind)


def backup_dir(kind=""):
    c = _ctx()
    base = c["self"] if c["mode"] == "legacy" else c["home"]
    if not kind:
        return os.path.join(base, "backup")
    _check_name(kind)
    return os.path.join(base, "backup", kind)


def cache_dir():
    return os.path.join(_ctx()["home"], "cache")


def shared_dir():
    return os.path.join(_ctx()["home"], "shared")


def quarantine_dir():
    return os.path.join(_ctx()["home"], "quarantine")


def _check_name(name):
    if not name or not ID_RE.fullmatch(name):
        raise HarnessPathError("이름이 올바르지 않다: %r" % (name,))


def _switch_base(basis, c):
    """legacy 기준별 hooks 폴더(스위치 파일이 놓이는 곳)."""
    if not basis or basis == "self":
        return c["self"]
    if basis.startswith("self:"):
        d = basis[5:]
        if not d:
            raise HarnessPathError("self: 기준 폴더가 비었다")
        return d
    if basis == "home":
        if not c["env_home"]:
            raise HarnessPathError("HOME 이 없어 home 기준을 낼 수 없다")
        return os.path.join(c["env_home"], ".claude", "hooks")
    if basis == "config":
        cfg = os.environ.get("CLAUDE_CONFIG_DIR", "")
        if cfg:
            return cfg + "/hooks"
        if not c["env_home"]:
            raise HarnessPathError("HOME 이 없어 config 기준을 낼 수 없다")
        return os.path.join(c["env_home"], ".claude", "hooks")
    raise HarnessPathError("알 수 없는 기준: %s" % basis)


def switch_file(name, basis=None):
    """비상 스위치 파일 경로. 기준 self[:<폴더>]·home·config·env:<변수>[:<대체 기준>]."""
    c = _ctx()
    fname = name if name.startswith("DISABLE_") else "DISABLE_" + name
    _check_name(fname)
    env_var = None
    if basis and basis.startswith("env:"):
        rest = basis[4:]
        env_var, _, fb = rest.partition(":")
        if not env_var or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env_var):
            raise HarnessPathError("env: 기준 변수 이름이 올바르지 않다")
        basis = fb or None
        if basis and basis.startswith("env:"):
            raise HarnessPathError("env: 기준을 겹칠 수 없다")
    if c["mode"] != "legacy":
        return os.path.join(c["home"], "state", "switches", fname)
    if env_var:
        v = os.environ.get(env_var, "")
        if v:
            return v
    return _switch_base(basis, c) + "/" + fname


def lkg_dir():
    c = _ctx()
    if c["mode"] != "legacy":
        return os.path.join(c["home"], "state", "lkg")
    v = os.environ.get("TB_LKG_DIR", "")
    if v:
        return v
    if not c["env_home"]:
        raise HarnessPathError("HOME 이 없어 LKG 위치를 낼 수 없다")
    return c["env_home"] + "/.local/state/hook_lkg"


def work_dir(lid=None):
    if lid is None:
        lid = launcher_id()
    _check_name(lid)
    return os.path.join(_ctx()["home"], "work", lid)


def work_shared():
    return os.path.join(work_dir(), "shared")


def _cfg_dir(c):
    cfg = os.environ.get("CLAUDE_CONFIG_DIR", "")
    if cfg:
        return cfg
    if not c["env_home"]:
        raise HarnessPathError("HOME·CLAUDE_CONFIG_DIR 이 없어 세션 폴더를 낼 수 없다")
    return os.path.join(c["env_home"], ".claude")


def _uuid_of(uuid, c):
    u = uuid or c["uuid"]
    if not u or not UUID_RE.fullmatch(u):
        raise HarnessPathError("세션 UUID 가 없거나 꼴이 아니다: %r" % (u,))
    return u


def session_dir(uuid=None):
    """세션 폴더(경로 계약). 실체가 허용 루트 집합 안이고 이름이 UUID 일 때만."""
    c = _ctx()
    u = _uuid_of(uuid, c)
    p = os.path.join(_cfg_dir(c), "session-env", u)
    if not os.path.lexists(p):
        return p
    if not os.path.isdir(p):
        raise HarnessPathError("세션 폴더 실체가 폴더가 아니다")
    real = os.path.realpath(p)
    if os.path.basename(real) != u:
        raise HarnessPathError("세션 폴더 실체 이름이 UUID 와 다르다")
    parent = os.path.dirname(real)
    roots = {os.path.realpath(os.path.join(_cfg_dir(c), "session-env"))}
    if c["env_home"]:
        roots.add(os.path.realpath(os.path.join(c["env_home"], ".claude", "session-env")))
    if parent in roots:
        return p
    work = os.path.join(c["home"], "work")
    if (os.path.isdir(work) and os.path.basename(parent) == "env"
            and os.path.dirname(os.path.dirname(parent)) == os.path.realpath(work)):
        return p
    raise HarnessPathError("세션 폴더 실체가 허용 루트 밖이다")


def launcher_id(uuid=None):
    """실행기 ID. ① session-env 링크 대상 ② 명부 역조회 ③ /tmp/cc-<ID> 또는 세션 UUID."""
    c = _ctx()
    u = uuid or c["uuid"]
    if u and UUID_RE.fullmatch(u):
        try:
            p = os.path.join(_cfg_dir(c), "session-env", u)
        except HarnessPathError:
            p = None
        if p and os.path.islink(p) and os.path.isdir(p):
            tgt = os.path.realpath(p)
            m = re.search(r"/work/([^/]+)/env/" + re.escape(u) + r"$", tgt)
            if m and ID_RE.fullmatch(m.group(1)):
                return m.group(1)
        led = os.path.join(c["home"], "ledger")
        try:
            names = sorted(os.listdir(led))
        except OSError:
            names = []
        needle = '"sid":"%s"' % u
        first = None
        for n in names:
            if not n.endswith(".jsonl") or not ID_RE.fullmatch(n[:-6]):
                continue
            try:
                with open(os.path.join(led, n), encoding="utf-8") as f:
                    for line in f:
                        flat = line.replace(" ", "")
                        if needle not in flat:
                            continue
                        # [B8] 재기동 resume 줄의 원래 실행기 ID(orig_lid)가 파일 이름 순서보다 먼저다(lib/ledger.py lookup 과 같은 규칙)
                        m = re.search(r'"orig_lid":"([^"]+)"', flat)
                        if m and ID_RE.fullmatch(m.group(1)):
                            return m.group(1)
                        if first is None:
                            first = n[:-6]
            except OSError:
                continue
        if first is not None:
            return first
    cfg = os.environ.get("CLAUDE_CONFIG_DIR", "")
    m = re.fullmatch(r"/tmp/cc-([A-Za-z0-9._-]+)/?", cfg)
    if m:
        return m.group(1)
    if u and UUID_RE.fullmatch(u):
        return u
    raise HarnessPathError("실행기 ID 를 정할 수 없다(세션 UUID 없음)")


def ledger_file():
    return os.path.join(_ctx()["home"], "ledger", launcher_id() + ".jsonl")


def ledger_dir():
    """명부 폴더(<하네스 홈>/ledger). 파일 단위 기록은 lib/ledger.py 가 한다."""
    return os.path.join(_ctx()["home"], "ledger")


def env_dir(uuid=None, lid=None):
    """[B8] release 새 세션의 세션 상태 실체 <홈>/work/<실행기 ID>/env/<세션 UUID> (session-env/<UUID> 링크의 대상)."""
    c = _ctx()
    u = _uuid_of(uuid, c)
    return os.path.join(work_dir(lid if lid is not None else launcher_id(u)), "env", u)


def gp_store():
    c = _ctx()
    base = c["self"] if c["mode"] == "legacy" else c["home"]
    return os.path.join(base, "backup", "guard_promote")


def project_harness_dir(project):
    if not project or not project.startswith("/"):
        raise HarnessPathError("프로젝트 경로는 절대경로여야 한다")
    return os.path.join(project.rstrip("/") or "/", ".harness")


def ai_root():
    c = _ctx()
    s = c["self"]
    if c["mode"] == "legacy" and s.endswith("/.claude/hooks"):
        return s[: -len("/.claude/hooks")] or "/"
    cands = [os.path.join(c["home"], "state", "ai_root")]
    if c["env_home"]:
        cands.append(os.path.join(c["env_home"], ".config", "claude-harness", "ai_root"))
    for p in cands:
        v = _read_first_line(p)
        if v:
            return v
    raise HarnessPathError("AI 루트를 정할 수 없다(포인터 없음)")


def ensure(path):
    """폴더를 0700 으로 만든다. 링크·파일이면 거부한다."""
    if not path or not path.startswith("/"):
        raise HarnessPathError("ensure 는 절대경로만 받는다")
    if os.path.islink(path):
        raise HarnessPathError("링크는 거부한다: %s" % path)
    if os.path.exists(path):
        if not os.path.isdir(path):
            raise HarnessPathError("폴더가 아니다: %s" % path)
        return path
    old = os.umask(0o077)
    try:
        os.makedirs(path, mode=0o700)
    finally:
        os.umask(old)
    if os.path.islink(path):
        raise HarnessPathError("링크는 거부한다: %s" % path)
    os.chmod(path, 0o700)
    return path


DUMP_KEYS = (
    "mode", "harness_home", "state_dir", "logs_dir", "logs_dir:guard_promote",
    "backup_dir", "backup_dir:settings_hooks_sync", "cache_dir", "shared_dir",
    "quarantine_dir", "switch_file:self", "switch_file:home", "switch_file:config",
    "lkg_dir", "work_dir", "work_shared", "session_dir", "launcher_id",
    "ledger_file", "gp_store", "project_harness_dir", "ai_root",
)


def dump(switch="SAMPLE", project=None):
    calls = {
        "mode": mode, "harness_home": harness_home, "state_dir": state_dir,
        "logs_dir": logs_dir, "logs_dir:guard_promote": lambda: logs_dir("guard_promote"),
        "backup_dir": backup_dir,
        "backup_dir:settings_hooks_sync": lambda: backup_dir("settings_hooks_sync"),
        "cache_dir": cache_dir, "shared_dir": shared_dir, "quarantine_dir": quarantine_dir,
        "switch_file:self": lambda: switch_file(switch),
        "switch_file:home": lambda: switch_file(switch, "home"),
        "switch_file:config": lambda: switch_file(switch, "config"),
        "lkg_dir": lkg_dir, "work_dir": work_dir, "work_shared": work_shared,
        "session_dir": session_dir, "launcher_id": launcher_id, "ledger_file": ledger_file,
        "gp_store": gp_store, "project_harness_dir": lambda: project_harness_dir(project),
        "ai_root": ai_root,
    }
    out = {}
    for k in DUMP_KEYS:
        try:
            out[k] = calls[k]()
        except HarnessPathError:
            out[k] = None
    return out


USAGE = ("usage: harness_paths.py --dump [--home H] [--uuid U] [--self P] "
         "[--switch N] [--project P] [--lines]\n")


def _main(argv):
    # argparse 적재 비용(시험 지연)을 피하려고 직접 파싱한다.
    opts = {"--home": None, "--uuid": None, "--self": None, "--switch": "SAMPLE", "--project": None}
    flags = {"--dump": False, "--lines": False}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in flags:
            flags[a] = True
            i += 1
        elif a in opts and i + 1 < len(argv):
            opts[a] = argv[i + 1]
            i += 2
        else:
            sys.stderr.write(USAGE)
            return 2
    if not flags["--dump"]:
        sys.stderr.write(USAGE)
        return 2
    try:
        init(home=opts["--home"], self_path=opts["--self"], uuid=opts["--uuid"])
        d = dump(opts["--switch"], opts["--project"])
    except HarnessPathError as e:
        print("harness_paths: %s" % e, file=sys.stderr)
        return 1
    if flags["--lines"]:
        for k in DUMP_KEYS:
            v = d[k]
            sys.stdout.write("%s\t%s\n" % (k, "" if v is None else v))
    else:
        import json
        sys.stdout.write(json.dumps(d, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
