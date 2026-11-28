#!/usr/bin/env python3
# oUpdate 엔진 — 배포 repo 의 최신 판을 HARNESS_HOME/releases 로 받아 active 링크를 원자 교체하고 연쇄 적용(requires·breaking·migrations·post_actions)을 처리한다
"""harness_update.py (py3.10, Tier3 범용 — 프로젝트명·경로 하드코딩 없음)

하위 명령
  status [--no-fetch]
  apply [--ref R] [--force] [--dry-run] [--accept-breaking] [--non-interactive] [--yes] [--no-sudo]
        [--skip-plugin-update] [--ai-root P]
  rollback [--home H]   (--home 이 있으면 배포 롤백: H/state/deploy/previous 판으로 active 원자 교체)
  rollback --home H --undeploy   (첫 배포 되돌리기: previous 가 없을 때만 active·고정 이름 링크 제거, releases 유지.
        같은 uid 의 claude 세션 설정 폴더 링크가 H 아래를 가리키면 REFUSE live_sessions=N)
  deploy --src-git R --ref C [--home H] [--rehearse] [--settings S] [--migrate-state] [--test-timeout N] [--keep N]
        (이 머신 하네스 홈 배포: git archive 무변환 → src/plugins/harness/config/deploy_map.json 배치 → 게이트 4종 → active 원자 교체.
         rc 0 OK·UP_TO_DATE·REHEARSE PASS / 1 FAIL / 2 전제 / 3 REFUSE(조상 아님) / 4 LOCKED / 8 HOLD(보호 시험 실패))
  verify
  selftest
  write-release --repo R --version V --summary S --source-commit C [--breaking] [--post-action KIND:TEXT]...
  lint-release F [--repo R]
공통: --harness-home H (생략 시 자기 위치 → HARNESS_HOME → rc 표식 블록 → install.json → ~/.harness)

종료코드: 0 OK·UP_TO_DATE / 1 FAIL(원복) / 2 전제 불충족 / 3 REFUSE / 4 LOCKED / 5 PARTIAL / 6 NEEDS / 7 BREAKING

apply 순서(고정): mktemp 추출 → 사전 검증 → requires → breaking → migrations(pre) → 대상 home releases/ 로 rename·copy
                → active 원자 교체(+링크·src ff·플러그인·venv·facade·current) → migrations(post) → 사후 검증 → 후처리(설치기 사본 교체·--post-update)
                → post_actions·state 확정·prune (UP_TO_DATE 에서도 후처리만 멱등 실행)
자격증명 파일은 열지 않는다. settings.json·실행 중 프로세스·tmux·current(이미 있으면)는 바꾸지 않는다.
"""
import argparse
import ast
import datetime as _dt
import fcntl
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
try:
    import harness_ai_root as _air  # 같은 폴더 모듈
except ImportError:  # pragma: no cover - 배포 트리 손상 시
    _air = None

RC_OK, RC_FAIL, RC_PRE, RC_REFUSE, RC_LOCKED, RC_PARTIAL, RC_NEEDS, RC_BREAKING = 0, 1, 2, 3, 4, 5, 6, 7

PLUG = "plugins/harness"
PLUGIN_JSON = PLUG + "/.claude-plugin/plugin.json"
MARKET_JSON = ".claude-plugin/marketplace.json"
PLUGIN_ID = "harness@harness-marketplace"
MARKET_NAME = "harness-marketplace"
CODEX_PLUGIN_ID = "codex@openai-codex"
CODEX_CONNECT_CMD = "claude plugin marketplace add openai/codex-plugin-cc && claude plugin install codex@openai-codex"
BIN_NAMES = ("cc", "ccc", "lcc", "lccc", "claude-as", "cas")
RC_FILES = (".bashrc", ".bash_profile", ".bash_login", ".profile")
BLOCK_BEGIN = "# >>> harness PATH"
BLOCK_END = "# <<< harness PATH"
REQUIRED_TREE_FILES = (
    PLUG + "/skills/oUpdate/SKILL.md",
    PLUG + "/skills/ocopy/SKILL.md",
    PLUG + "/scripts/harness_update.py",
    PLUG + "/scripts/harness_ai_root.py",
    PLUG + "/scripts/ocopy_link.py",
    "requires.txt",
)
# 설치 진입 스크립트 — 신 이름을 먼저 보고 구 이름(호환 래퍼)을 폴백으로 본다
INSTALLER_NAMES = ("install_harness.sh", "install-online.sh")
INSTALLER_COPY = "install_harness.sh"  # HARNESS_HOME 에 두는 설치기 사본 이름
POST_TIMEOUT = 300
RELEASE_KEYS = {"schema": int, "version": str, "source_commit": str, "built_at": str, "summary": str,
                "breaking": bool, "requires": list, "migrations": list, "post_actions": list, "history": list}
POST_KINDS = ("new_shell", "restart_cc", "reload_plugin", "note")
NEEDS_KINDS = ("required", "optional")
HISTORY_MAX = 20
KEEP_RELEASES = 3
GIT_TIMEOUT = 85
PLUGIN_TIMEOUT = 90


# ───────────────────────── 공통 도우미 ─────────────────────────
def _now():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _home():
    return os.path.expanduser("~")


def _p(*a):
    print(*a, flush=True)


def _trace(step):
    """시험용 단계 기록(HARNESS_UPDATE_TRACE 파일이 지정됐을 때만)."""
    path = os.environ.get("HARNESS_UPDATE_TRACE")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(step + "\n")


def _fault(name):
    """시험용 고장 주입 — HARNESS_UPDATE_TEST=1 일 때만 읽는다."""
    if os.environ.get("HARNESS_UPDATE_TEST") != "1":
        return False
    return name in (os.environ.get("HARNESS_UPDATE_TEST_FAULT") or "").split(",")


def _redact(s):
    """URL 의 사용자정보(토큰) 부분을 지운다."""
    return re.sub(r"(https?://)[^/@\s]+@", r"\1", s or "")


def vtuple(v):
    """'1.3.0' → (1,3,0). 숫자가 아닌 조각은 0 으로 본다."""
    out = []
    for part in re.split(r"[.\-+]", str(v or "").lstrip("v")):
        m = re.match(r"\d+", part)
        out.append(int(m.group(0)) if m else 0)
    while len(out) < 3:
        out.append(0)
    return tuple(out)


def _load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {} if default is None else default


def _save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def git(args, cwd=None, timeout=GIT_TIMEOUT, binary=False):
    return subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=not binary, timeout=timeout)


def atomic_symlink(target, path):
    """임시 링크 + rename 으로 링크를 원자 교체한다."""
    tmp = "%s.tmp.%d" % (path, os.getpid())
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, path)


def _abs_link_target(path):
    v = os.readlink(path)
    return v if os.path.isabs(v) else os.path.normpath(os.path.join(os.path.dirname(path), v))


def _inside(p, root):
    p = os.path.normpath(p)
    root = os.path.normpath(root)
    return p == root or p.startswith(root + os.sep)


def _is_interactive(args):
    return (not getattr(args, "non_interactive", False)) and sys.stdin.isatty()


# ───────────────────────── 경로 해석 ─────────────────────────
def rc_block_value(var):
    """rc 표식 블록에서 export 값을 읽는다."""
    for name in RC_FILES:
        path = os.path.join(_home(), name)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        inside, val = False, None
        for s in lines:
            if s == BLOCK_BEGIN:
                inside = True
                continue
            if s == BLOCK_END:
                inside = False
                continue
            m = re.match(r'^export %s="(.*)"$' % re.escape(var), s) if inside else None
            if m:
                val = m.group(1)
        if val:
            return val
    return None


def is_legacy_layout(h):
    """HARNESS_HOME/current 가 src/plugins/harness 를 가리키고 active 가 없으면 레거시."""
    cur = os.path.join(h, "current")
    src = os.path.join(h, "src")
    if os.path.lexists(os.path.join(h, "active")) or not os.path.islink(cur):
        return False
    if not os.path.isdir(os.path.join(src, ".git")):
        return False
    return os.path.realpath(cur) == os.path.realpath(os.path.join(src, PLUG))


def _self_home():
    """이 스크립트가 <H>/releases/<r>/plugins/harness/scripts/ 안에 있으면 H."""
    d = HERE
    for _ in range(3):
        d = os.path.dirname(d)
    if os.path.basename(os.path.dirname(d)) == "releases":
        return os.path.dirname(os.path.dirname(d))
    return None


def _m0003_moved_to(home):
    """home 이 m0003 이 남긴 호환 링크(옛 <AI>/.harness → 새 본문)면 새 본문 경로, 아니면 None.

    판정은 링크 실경로 아래 state/m0003.json 의 old_home·new_home 이 이 링크와 그 실경로에 일치하고 stage=done 일 때만이다.
    """
    if not home or not os.path.islink(home):
        return None
    real = os.path.realpath(home)
    rec = _load_json(os.path.join(real, "state", "m0003.json"))
    if rec.get("stage") == "done" and os.path.normpath(rec.get("old_home") or "") == os.path.normpath(home) \
            and os.path.realpath(rec.get("new_home") or "") == real:
        return real
    return None


def resolve_home(arg=None, ai_root=None):
    cands = [arg, _self_home(), os.environ.get("HARNESS_HOME"), rc_block_value("HARNESS_HOME")]
    ph = _air.read_project_home() if _air else None
    if ph:
        h = os.path.join(os.path.abspath(ph), "AI", ".harness")
        if os.path.exists(os.path.join(h, "install.json")) or os.path.exists(os.path.join(h, "update_state.json")):
            cands.append(h)
    cands.append(os.path.join(_home(), ".harness"))
    home = next(os.path.abspath(os.path.expanduser(c)) for c in cands if c)
    # m0003 이 옛 수신 배치(<AI>/.harness)를 새 자리(~/.harness)로 옮겼으면 호환 링크 대신 새 본문을 쓴다
    moved = _m0003_moved_to(home)
    if moved:
        return moved
    # 레거시 home 이 이미 새 home 으로 이전됐으면 새 home 을 쓴다
    if not arg:
        roots = [ai_root] if ai_root else []
        if ph:
            roots.append(os.path.join(os.path.abspath(ph), "AI"))
        for r in roots:
            nh = os.path.join(r, ".harness")
            st = _load_json(os.path.join(nh, "update_state.json"))
            if st.get("legacy_home") and os.path.realpath(st["legacy_home"]) == os.path.realpath(home):
                return nh
    return home


def resolve_ai_root(arg, home):
    if arg:
        return os.path.abspath(os.path.expanduser(arg))
    inst = _load_json(os.path.join(home, "install.json"))
    if inst.get("ai_root"):
        return inst["ai_root"]
    # <AI>/.harness 구조면 부모 폴더의 facade 표식으로 AI 루트를 안다
    parent = os.path.dirname(os.path.abspath(home))
    if _air and _air.has_marker(parent):
        mk = _load_json(os.path.join(parent, _air.MARKER_NAME))
        if os.path.realpath(mk.get("harness_home") or "") == os.path.realpath(home):
            return parent
    if _air:
        return _air.resolve()
    return None


# ───────────────────────── 상태 ─────────────────────────
def state_path(home):
    return os.path.join(home, "update_state.json")


def load_state(home):
    st = _load_json(state_path(home))
    for k, v in (("schema", 1), ("current", None), ("previous", None), ("pending", None), ("plugin", None)):
        st.setdefault(k, v)
    st.setdefault("migrations_done", [])
    st.setdefault("history", [])
    return st


def save_state(home, st):
    st["history"] = (st.get("history") or [])[-HISTORY_MAX:]
    _save_json(state_path(home), st)


class Lock:
    """HARNESS_HOME/.update.lock flock(비차단)."""

    def __init__(self, home, path=None):
        self.path = path or os.path.join(home, ".update.lock")
        self.fd = None

    def acquire(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            self.fd = None
            return False
        return True

    def release(self):
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None


# ───────────────────────── 메타(RELEASE.json·requires) ─────────────────────────
def parse_requires(text):
    """requires.txt → [{name,min,need,install{...}}]."""
    out = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split("|")
        item = {"name": parts[0].strip(), "min": (parts[1].strip() if len(parts) > 1 else ""),
                "need": (parts[2].strip() if len(parts) > 2 and parts[2].strip() else "required")}
        inst = {}
        for p in parts[3:]:
            if "=" in p:
                k, v = p.split("=", 1)
                inst[k.strip()] = v.strip()
        if inst:
            item["install"] = inst
        out.append(item)
    return out


def tree_version(root):
    rel = _load_json(os.path.join(root, "RELEASE.json"))
    if rel.get("version"):
        return rel["version"]
    return _load_json(os.path.join(root, PLUGIN_JSON)).get("version")


def _migration_decl(path):
    """마이그레이션 스크립트의 MIGRATION_ID·SINCE·PHASE 상수를 ast 로 읽는다(실행하지 않음)."""
    try:
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), path)
    except (OSError, SyntaxError):
        return {}
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                out[node.targets[0].id] = node.value.value
    return out


def lint_release(path, repo=None):
    """RELEASE.json 스키마 검사. 반환: 오류 목록(빈 목록이면 통과)."""
    errs = []
    try:
        with open(path, encoding="utf-8") as f:
            rel = json.load(f)
    except (OSError, ValueError) as e:
        return ["읽기/JSON 실패: %s" % e.__class__.__name__]
    if not isinstance(rel, dict):
        return ["최상위가 객체가 아님"]
    repo = repo or os.path.dirname(os.path.abspath(path))
    for k, t in RELEASE_KEYS.items():
        if k not in rel:
            errs.append("필수 키 없음: %s" % k)
        elif not isinstance(rel[k], t) or (t is int and isinstance(rel[k], bool)):
            errs.append("타입 오류: %s" % k)
    if errs:
        return errs
    if rel["schema"] != 1:
        errs.append("schema 는 1 이어야 함")
    ver = rel["version"]
    if not re.fullmatch(r"^\d+\.\d+\.\d+$", ver):
        errs.append("version 형식 오류: %s" % ver)
    pj = os.path.join(repo, PLUGIN_JSON)
    if os.path.exists(pj) and _load_json(pj).get("version") != ver:
        errs.append("plugin.json version 불일치")
    mj = os.path.join(repo, MARKET_JSON)
    if os.path.exists(mj):
        mv = [p.get("version") for p in _load_json(mj).get("plugins", []) if p.get("name") == "harness"]
        if mv and mv[0] != ver:
            errs.append("marketplace.json version 불일치")
    for i, r in enumerate(rel["requires"]):
        if not isinstance(r, dict) or not r.get("name") or r.get("need") not in NEEDS_KINDS \
                or not isinstance(r.get("min", ""), str):
            errs.append("requires[%d] 형식 오류" % i)
    ids = set()
    for i, m in enumerate(rel["migrations"]):
        if not isinstance(m, dict) or not all(isinstance(m.get(k), str) and m.get(k) for k in ("id", "since", "phase", "script")):
            errs.append("migrations[%d] 형식 오류" % i)
            continue
        if m["phase"] not in ("pre", "post"):
            errs.append("migrations[%d] phase 오류" % i)
        if m["id"] in ids:
            errs.append("migrations id 중복: %s" % m["id"])
        ids.add(m["id"])
        if not os.path.isfile(os.path.join(repo, m["script"])):
            errs.append("migration 스크립트 없음: %s" % m["script"])
    for i, a in enumerate(rel["post_actions"]):
        if not isinstance(a, dict) or a.get("kind") not in POST_KINDS or not isinstance(a.get("text"), str):
            errs.append("post_actions[%d] 형식 오류" % i)
    prev = None
    for i, h in enumerate(rel["history"]):
        if not isinstance(h, dict) or not isinstance(h.get("version"), str):
            errs.append("history[%d] 형식 오류" % i)
            continue
        if prev is not None and vtuple(h["version"]) <= vtuple(prev):
            errs.append("history 가 단조 증가가 아님(%s 뒤 %s)" % (prev, h["version"]))
        prev = h["version"]
    if prev is not None and vtuple(prev) >= vtuple(ver):
        errs.append("history 마지막 판(%s)이 version 이상" % prev)
    if len(rel["history"]) > HISTORY_MAX:
        errs.append("history 가 %d 건 초과" % HISTORY_MAX)
    return errs


def cmd_lint_release(a):
    errs = lint_release(a.file, a.repo)
    if errs:
        _p("LINT FAIL %s" % a.file)
        for e in errs:
            _p("  - " + e)
        return RC_FAIL
    _p("LINT OK %s" % a.file)
    return RC_OK


def cmd_write_release(a):
    repo = os.path.abspath(a.repo)
    path = os.path.join(repo, "RELEASE.json")
    old = _load_json(path)
    history = list(old.get("history") or [])
    if old.get("version") and vtuple(old["version"]) < vtuple(a.version):
        history.append({"version": old["version"], "breaking": bool(old.get("breaking")),
                        "summary": old.get("summary", ""), "post_actions": old.get("post_actions") or []})
    history = [h for h in history if vtuple(h.get("version")) < vtuple(a.version)][-HISTORY_MAX:]
    migrations = [m for m in (old.get("migrations") or []) if isinstance(m, dict) and m.get("id")]
    known = {m["id"] for m in migrations}
    mdir = os.path.join(repo, PLUG, "scripts", "migrations")
    if os.path.isdir(mdir):
        for fn in sorted(os.listdir(mdir)):
            if not re.fullmatch(r"^m\d{4}_.*\.py$", fn):
                continue
            d = _migration_decl(os.path.join(mdir, fn))
            mid = d.get("MIGRATION_ID") or fn[:-3]
            if mid in known:
                continue
            migrations.append({"id": mid, "since": d.get("SINCE") or a.version, "phase": d.get("PHASE") or "pre",
                               "script": "%s/scripts/migrations/%s" % (PLUG, fn)})
            known.add(mid)
    req_path = os.path.join(repo, "requires.txt")
    requires = []
    if os.path.exists(req_path):
        with open(req_path, encoding="utf-8") as f:
            requires = parse_requires(f.read())
    post = []
    for spec in a.post_action or []:
        kind, _, text = spec.partition(":")
        post.append({"kind": kind.strip(), "text": text.strip()})
    rel = {"schema": 1, "version": a.version, "source_commit": a.source_commit, "built_at": _now(),
           "summary": a.summary, "breaking": bool(a.breaking), "requires": requires,
           "migrations": migrations, "post_actions": post, "history": history}
    _save_json(path, rel)
    errs = lint_release(path, repo)
    if errs:
        _p("WRITE_RELEASE LINT_FAIL %s" % path)
        for e in errs:
            _p("  - " + e)
        return RC_FAIL
    _p("WRITE_RELEASE OK %s version=%s migrations=%d history=%d" % (path, a.version, len(migrations), len(history)))
    return RC_OK


# ───────────────────────── git 대상 결정·추출 ─────────────────────────
def latest_target(src, ref=None):
    """대상 sha 와 라벨. ref > 최신 v* 태그 > 원격 기본 브랜치 HEAD."""
    if ref:
        for cand in (ref, "origin/" + ref):
            r = git(["-C", src, "rev-parse", "--verify", "-q", cand + "^{commit}"])
            if r.returncode == 0:
                return r.stdout.strip(), ref
        return None, ref
    tags = [t for t in git(["-C", src, "tag", "-l", "v*"]).stdout.split() if re.fullmatch(r"^v\d+\.\d+\.\d+$", t)]
    if tags:
        t = max(tags, key=vtuple)
        r = git(["-C", src, "rev-parse", "--verify", "-q", t + "^{commit}"])
        if r.returncode == 0:
            return r.stdout.strip(), t
    for cand in ("origin/HEAD", "origin/main", "origin/master", "HEAD"):
        r = git(["-C", src, "rev-parse", "--verify", "-q", cand + "^{commit}"])
        if r.returncode == 0:
            return r.stdout.strip(), cand
    return None, None


def meta_at(src, sha):
    """대상 커밋의 RELEASE.json(없으면 plugin.json version 만)."""
    r = git(["-C", src, "show", "%s:RELEASE.json" % sha])
    if r.returncode == 0:
        try:
            rel = json.loads(r.stdout)
            if isinstance(rel, dict) and rel.get("version"):
                return rel
        except ValueError:
            pass
    r = git(["-C", src, "show", "%s:%s" % (sha, PLUGIN_JSON)])
    ver = None
    if r.returncode == 0:
        try:
            ver = json.loads(r.stdout).get("version")
        except ValueError:
            ver = None
    return {"version": ver or "0.0.0", "history": [], "migrations": [], "post_actions": [], "breaking": False,
            "summary": ""}


def extract_tree(src, sha, dest):
    """git archive 결과를 dest 에 푼다(tar 명령 없이 tarfile)."""
    r = git(["-C", src, "archive", "--format=tar", sha], binary=True)
    if r.returncode != 0:
        raise RuntimeError("git archive 실패")
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tf:
        try:
            tf.extractall(dest, filter="tar")
        except TypeError:  # filter 미지원 파이썬
            tf.extractall(dest)


def pre_verify(tree):
    """사전 검증. 반환: 오류 목록."""
    errs = []
    if os.path.exists(os.path.join(tree, "RELEASE.json")):
        errs += ["RELEASE: " + e for e in lint_release(os.path.join(tree, "RELEASE.json"), tree)]
        for f in REQUIRED_TREE_FILES:
            if not os.path.exists(os.path.join(tree, f)):
                errs.append("필수 파일 없음: " + f)
        if not find_installer(tree):
            errs.append("필수 파일 없음: install_harness.sh (또는 install-online.sh)")
    vers = [tree_version(tree), _load_json(os.path.join(tree, PLUGIN_JSON)).get("version")]
    mv = [p.get("version") for p in _load_json(os.path.join(tree, MARKET_JSON)).get("plugins", [])
          if p.get("name") == "harness"]
    if mv:
        vers.append(mv[0])
    if not vers[1]:
        errs.append("plugin.json 없음")
    elif len(set(vers)) != 1:
        errs.append("version 불일치 %s" % "/".join(str(v) for v in vers))
    hooks_dir = os.path.join(tree, PLUG, "hooks")
    hj = os.path.join(hooks_dir, "hooks.json")
    if os.path.exists(hj):
        try:
            with open(hj, encoding="utf-8") as f:
                json.load(f)
        except ValueError:
            errs.append("hooks.json JSON 오류")
    if os.path.isdir(hooks_dir):
        for fn in sorted(os.listdir(hooks_dir)):
            if fn.endswith(".sh"):
                r = subprocess.run(["bash", "-n", os.path.join(hooks_dir, fn)], capture_output=True, timeout=30)
                if r.returncode != 0:
                    errs.append("bash -n 실패: hooks/" + fn)
    sdir = os.path.join(tree, PLUG, "scripts")
    for d in (sdir, os.path.join(sdir, "migrations")):
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".py"):
                try:
                    with open(os.path.join(d, fn), encoding="utf-8") as f:
                        ast.parse(f.read(), fn)
                except (SyntaxError, ValueError, UnicodeDecodeError):
                    errs.append("파이썬 문법 오류: " + os.path.relpath(os.path.join(d, fn), tree))
    return errs


# ───────────────────────── 연쇄 범위·플러그인·링크 ─────────────────────────
def chain_range(meta, cur_ver):
    """현재 < v ≤ 대상 범위의 판 메타 목록(오래된 순)."""
    items = []
    for h in meta.get("history") or []:
        if cur_ver is None or vtuple(h.get("version")) > vtuple(cur_ver):
            items.append(h)
    # 같은 판 재적용(--force)·--ref 하향은 대상 판 자신을 범위에 넣지 않는다
    if cur_ver is None or vtuple(meta.get("version")) > vtuple(cur_ver):
        items.append({"version": meta.get("version"), "breaking": bool(meta.get("breaking")),
                      "summary": meta.get("summary", ""), "post_actions": meta.get("post_actions") or []})
    return items


def _installed_plugins():
    bases = ([_air.config_dir()] if _air else []) + [os.path.join(_home(), ".claude")]
    for base in bases:
        data = _load_json(os.path.join(base, "plugins", "installed_plugins.json"))
        plugins = data.get("plugins", data) if isinstance(data, dict) else {}
        if isinstance(plugins, dict) and plugins:
            return plugins
    return {}


def _plugin_version(plugins, pid):
    v = plugins.get(pid)
    if isinstance(v, list) and v:
        v = v[0]
    return v.get("version") if isinstance(v, dict) else None


def _claude_bin():
    c = shutil.which("claude")
    if c:
        return c
    c = os.path.join(_home(), ".local", "bin", "claude")
    return c if os.access(c, os.X_OK) else None


def plugin_update(skip):
    """반환 'n/a' | 'updated' | 'partial'."""
    plugins = _installed_plugins()
    if not any(k.startswith("harness@") for k in plugins):
        return "n/a"
    if skip:
        return "partial"
    claude = _claude_bin()
    if not claude:
        return "partial"
    for cmd in ([claude, "plugin", "marketplace", "update", MARKET_NAME], [claude, "plugin", "update", PLUGIN_ID]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=PLUGIN_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            return "partial"
        if r.returncode != 0:
            return "partial"
    return "updated"


def relink_local_bin(home, legacy_home, changes, out):
    """~/.local/bin 링크: 없으면 생성, 이 home·legacy home 안을 가리키면 재링크, 남의 것은 SKIP."""
    lb = os.path.join(_home(), ".local", "bin")
    for b in BIN_NAMES:
        target = os.path.join(home, "active", "bin", b)
        if not os.path.lexists(target):
            continue
        path = os.path.join(lb, b)
        if os.path.islink(path):
            old = os.readlink(path)
            if old == target:
                continue
            at = _abs_link_target(path)
            if _inside(at, home) or (legacy_home and _inside(at, legacy_home)):
                atomic_symlink(target, path)
                changes.append((path, old))
                out.append("링크 재연결: %s" % path)
            else:
                out.append("링크 SKIP(남의 링크): %s" % path)
        elif os.path.exists(path):
            out.append("링크 SKIP(실파일): %s" % path)
        else:
            os.makedirs(lb, exist_ok=True)
            os.symlink(target, path)
            changes.append((path, None))
            out.append("링크 생성: %s" % path)


def revert_links(changes):
    for path, old in reversed(changes):
        try:
            if old is None:
                if os.path.islink(path):
                    os.unlink(path)
            else:
                atomic_symlink(old, path)
        except OSError:
            pass


def snapshot_links(legacy_home):
    """~/.local/bin 6종과 legacy HARNESS_HOME/bin/* 의 링크 값을 기록한다."""
    links = {}
    lb = os.path.join(_home(), ".local", "bin")
    for n in BIN_NAMES:
        p = os.path.join(lb, n)
        if os.path.islink(p):
            links[p] = os.readlink(p)
    bd = os.path.join(legacy_home, "bin") if legacy_home else None
    if bd and os.path.isdir(bd):
        for n in sorted(os.listdir(bd)):
            p = os.path.join(bd, n)
            if os.path.islink(p):
                links[p] = os.readlink(p)
    return links


def ff_src(src, sha, out, label):
    """src 작업 트리를 대상 sha 로 fast-forward(실패는 경고만)."""
    if not os.path.isdir(os.path.join(src, ".git")):
        return
    if git(["-C", src, "cat-file", "-e", sha + "^{commit}"]).returncode != 0:
        git(["-C", src, "fetch", "--quiet", "origin", "--tags"])
    head = git(["-C", src, "rev-parse", "HEAD"]).stdout.strip()
    if head == sha:
        return
    r = git(["-C", src, "merge", "--ff-only", "--quiet", sha])
    out.append("%s ff: %s" % (label, "OK" if r.returncode == 0 else "건너뜀(ff 불가)"))


def prune(home, st):
    """최신 3개 + current·previous 판만 남긴다."""
    rd = os.path.join(home, "releases")
    if not os.path.isdir(rd):
        return []
    keep = set()
    for k in ("current", "previous"):
        r = (st.get(k) or {}).get("release")
        if r:
            keep.add(r)
    names = [n for n in os.listdir(rd) if os.path.isdir(os.path.join(rd, n))]
    names.sort(key=lambda n: (vtuple(n.split("_")[0]), os.path.getmtime(os.path.join(rd, n))), reverse=True)
    keep.update(names[:KEEP_RELEASES])
    removed = []
    for n in names:
        if n not in keep:
            shutil.rmtree(os.path.join(rd, n), ignore_errors=True)
            removed.append(n)
    return removed


MIGRATION_TIMEOUT = 600  # clone 이 들어가는 마이그레이션(m0001)을 고려한 상한
_SKIP_RE = re.compile(r"^\S+ SKIP\b")


def _mig_timeout():
    """마이그레이션 시간 상한(시험 모드에서만 HARNESS_UPDATE_TEST_MIG_TIMEOUT 로 줄일 수 있다)."""
    v = os.environ.get("HARNESS_UPDATE_TEST_MIG_TIMEOUT") if os.environ.get("HARNESS_UPDATE_TEST") == "1" else None
    return int(v) if v and v.isdigit() else MIGRATION_TIMEOUT


def _last_line(text):
    """stderr 마지막 비지 않은 줄(200자, URL 토큰 제거). 값·diff 본문을 내지 않도록 1줄만 쓴다."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    return _redact(lines[-1])[:200] if lines else ""


def run_migrations(meta, phase, done, tree, mig_home, ai_root):
    """미실행 마이그레이션 실행. 반환 (성공여부, 실행 id, 건너뜀 id).

    스크립트가 '<이름> SKIP …' 줄을 내면 대상 아님으로 보고 기록만 한다(요약의 실행 목록에서 뺀다).
    실패·시간 초과면 --undo 를 시도하고 실패를 돌려준다(엔진이 rc=1 로 원복).
    """
    ran, skipped = [], []
    for m in meta.get("migrations") or []:
        if m.get("phase") != phase or m.get("id") in done:
            continue
        script = os.path.join(tree, m.get("script", ""))
        if not os.path.isfile(script):
            _p("  마이그레이션 스크립트 없음: %s" % m.get("id"))
            return False, ran, skipped
        cmd = [sys.executable, "-B", script, "--harness-home", mig_home, "--ai-root", ai_root]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=_mig_timeout())
            rc, out, err = r.returncode, r.stdout or "", r.stderr or ""
        except subprocess.TimeoutExpired:
            rc, out, err = -1, "", "시간 초과(%d초)" % _mig_timeout()
        for line in out.splitlines():
            _p("  " + line)
        if rc != 0:
            reason = _last_line(err)
            _p("  마이그레이션 실패: %s rc=%d%s" % (m.get("id"), rc, (" 사유: " + reason) if reason else ""))
            try:
                u = subprocess.run(cmd + ["--undo"], capture_output=True, text=True, timeout=MIGRATION_TIMEOUT)
                for line in (u.stdout or "").splitlines():
                    _p("  " + line)
            except subprocess.TimeoutExpired:
                _p("  마이그레이션 undo 시간 초과: %s" % m.get("id"))
            return False, ran, skipped
        if any(_SKIP_RE.match(l) for l in out.splitlines()):
            skipped.append(m.get("id"))
        else:
            ran.append(m.get("id"))
    return True, ran, skipped


def find_installer(tree):
    """트리의 설치 스크립트 경로(신 이름 우선, 구 이름 폴백). 없으면 None."""
    for n in INSTALLER_NAMES:
        p = os.path.join(tree, n)
        if os.path.isfile(p):
            return p
    return None


def replace_installer(home, src_installer):
    """대상 판 설치기를 <home>/install_harness.sh 로 원자 교체. 반환 (status, reason)."""
    if not src_installer or os.path.basename(src_installer) != INSTALLER_COPY:
        return "skipped", "대상 판에 install_harness.sh 없음"
    dst = os.path.join(home, INSTALLER_COPY)
    if os.path.isdir(dst):
        return "failed", "설치기 사본 경로가 디렉터리"
    tmp = os.path.join(home, ".%s.tmp.%d" % (INSTALLER_COPY, os.getpid()))
    try:
        with open(src_installer, "rb") as f:
            data = f.read()
        if os.path.isfile(dst):
            with open(dst, "rb") as f:
                same = f.read() == data
            if same:
                os.chmod(dst, 0o755)
                return "ok", "무변경"
        with open(tmp, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o755)
        os.replace(tmp, dst)
    except OSError as e:
        if os.path.lexists(tmp):
            os.remove(tmp)
        return "failed", "교체 실패(%s)" % e.__class__.__name__
    return "ok", "교체"


def post_update(home, src_installer):
    """후처리: 설치기 사본 교체 → <home>/install_harness.sh --post-update 호출 → POST 줄 파싱.

    반환 {"installer","marketplace","codex"} 각 {"status","reason"}. 어떤 실패도 예외·rc 로 전파하지 않는다.
    """
    res = {}
    st_, why = replace_installer(home, src_installer)
    res["installer"] = {"status": st_, "reason": why}
    for step in ("marketplace", "codex"):
        res[step] = {"status": "skipped", "reason": "설치기 사본 없음"}
    if st_ == "failed":
        for step in ("marketplace", "codex"):
            res[step]["reason"] = "설치기 교체 실패 — 호출 생략"
        return res
    if st_ != "ok":
        return res
    sh = os.path.join(home, INSTALLER_COPY)
    env = dict(os.environ)
    env["PATH"] = os.path.join(_home(), ".local", "bin") + os.pathsep + env.get("PATH", "")
    try:
        r = subprocess.run(["sh", sh, "--post-update", home, "--non-interactive"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=POST_TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        for step in ("marketplace", "codex"):
            res[step] = {"status": "failed", "reason": "시간 초과"}
        return res
    except OSError as e:
        for step in ("marketplace", "codex"):
            res[step] = {"status": "failed", "reason": "실행 실패(%s)" % e.__class__.__name__}
        return res
    found = 0
    for line in (r.stdout or "").splitlines():
        m = re.fullmatch(r"^POST (marketplace|codex) (ok|skipped|failed)\s*(.*)$", line.strip())
        if m:
            res[m.group(1)] = {"status": m.group(2), "reason": _redact(m.group(3).strip())[:200]}
            found += 1
    if r.returncode != 0 and not found:
        for step in ("marketplace", "codex"):
            res[step] = {"status": "skipped", "reason": "설치기가 --post-update 미지원(rc=%d)" % r.returncode}
    return res


def _run_post(home, installer_src):
    """후처리를 실행하고 3줄을 출력한다. 예외도 삼켜 apply 결과를 바꾸지 않는다."""
    try:
        res = post_update(home, installer_src)
    except Exception as e:
        res = {k: {"status": "failed", "reason": "예외(%s)" % e.__class__.__name__} for k in ("installer", "marketplace", "codex")}
    res["at"] = _now()
    for step in ("installer", "marketplace", "codex"):
        v = res.get(step) or {}
        _p("후처리 %s: %s %s" % (step, v.get("status", "skipped"), v.get("reason", "")))
    return res


def run_requires(tree, args):
    """대상 트리 install_harness.sh(없으면 install-online.sh) --deps-only 위임. 반환 (rc, 출력)."""
    sh = find_installer(tree)
    req = os.path.join(tree, "requires.txt")
    if not sh or not os.path.isfile(req):
        return 0, "install_harness.sh·install-online.sh·requires.txt 없음 — 건너뜀"
    inter = _is_interactive(args)
    cmd = ["sh", sh, "--deps-only", "--requires", req]
    if not inter:
        cmd.append("--non-interactive")
    if args.yes:
        cmd.append("--yes")
    if args.no_sudo:
        cmd.append("--no-sudo")
    try:
        r = subprocess.run(cmd, stdin=None if inter else subprocess.DEVNULL,
                           capture_output=not inter, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        return 3, "install-online --deps-only 시간 초과"
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def legacy_lock_path(home, ai_root):
    """레거시 home 은 무변경 원칙이라 lock 을 그 밖에 둔다. 일반 home 이면 None(기본 위치).

    새 home(<AI>/.harness)이 이미 있으면 그 안, 없으면 ${XDG_RUNTIME_DIR:-$HOME/.cache}/claude-harness/update.lock.
    """
    if not is_legacy_layout(home):
        return None
    if not ai_root and _air:
        pr = _air.projects_root()
        ai_root = os.path.join(pr, "AI") if pr else None
    if ai_root:
        nh = os.path.join(ai_root, ".harness")
        if os.path.realpath(nh) != os.path.realpath(home) and os.path.isdir(nh):
            return os.path.join(nh, ".update.lock")
    base = os.environ.get("XDG_RUNTIME_DIR") or os.path.join(_home(), ".cache")
    return os.path.join(base, "claude-harness", "update.lock")


_TMP_DIRS = []  # 이번 실행이 만든 mkdtemp 폴더(종료 시 반드시 정리)


def ensure_facade(home, ai_root, plugin_is_active=None):
    """AI facade·current 링크를 멱등 갱신하고 바뀐 항목 설명을 돌려준다."""
    notes = []
    if not os.path.islink(os.path.join(home, "active")):
        return notes
    if ai_root:
        if plugin_is_active is None:
            plugin_is_active = _air.plugin_active() if _air else False
        # 새 active 트리의 모듈로 실행한다(구판 엔진이 돌려도 신판 facade·env 규칙이 1회에 적용되게).
        new_mod = os.path.join(home, "active", PLUG, "scripts", "harness_ai_root.py")
        flines = None
        if os.path.isfile(new_mod):
            cmd = [sys.executable, "-B", new_mod, "ensure", "--harness-home", home, "--ai-root", ai_root,
                   "--plugin-active" if plugin_is_active else "--no-plugin-active"]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                if r.returncode in (0, 3):
                    flines = (r.stdout or "").splitlines()
            except (OSError, subprocess.TimeoutExpired):
                flines = None
        if flines is None and _air:  # 새 트리에 모듈이 없거나(하향) 실행 실패 → 현재 모듈로 폴백
            _frc, flines = _air.ensure(home, ai_root, plugin_is_active)
        notes.extend(l for l in (flines or []) if not l.startswith(("FACADE KEEP", "ENV KEEP")))
    cur_link = os.path.join(home, "current")
    if not os.path.lexists(cur_link):
        os.symlink(os.path.join(home, "active", PLUG), cur_link)
        notes.append("current 생성: %s" % cur_link)
    return notes


def deps_summary(text):
    """install-online --deps-only 출력의 'DEP <이름> <단계> …' 줄을 '이름=단계' 로 요약한다."""
    items = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "DEP":
            items.append("%s=%s" % (parts[1], parts[2]))
    if items:
        return " ".join(items)
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    return lines[-1] if lines else "OK"


def _cleanup(path):
    if path and os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)


# ───────────────────────── apply ─────────────────────────
def cmd_apply(a):
    ai_arg = os.path.abspath(a.ai_root) if a.ai_root else None
    home = resolve_home(a.harness_home, ai_arg)
    ai_root = resolve_ai_root(a.ai_root, home)
    if ai_root and _air and _air.is_canon(ai_root):
        _p("OUPDATE REFUSE — 이 머신은 정본(배포자)이다. 배포는 /oUpload 를 쓴다 (ai_root=%s)" % ai_root)
        return RC_REFUSE
    src = os.path.join(home, "src")
    if git(["-C", src, "rev-parse", "--git-dir"]).returncode != 0:
        _p("OUPDATE FAIL 전제: %s 에 git clone 이 없다" % src)
        return RC_PRE
    act = os.path.join(home, "active")
    if os.path.exists(act) and not os.path.islink(act):
        _p("OUPDATE REFUSE — %s 가 링크가 아닌 실경로다" % act)
        return RC_REFUSE
    lock = Lock(home, legacy_lock_path(home, ai_root))
    if not lock.acquire():
        _p("OUPDATE LOCKED — 다른 oUpdate 가 실행 중이다 (%s)" % lock.path)
        return RC_LOCKED
    try:
        return _apply_locked(a, home, ai_root, src)
    finally:
        while _TMP_DIRS:
            _cleanup(_TMP_DIRS.pop())
        lock.release()


def _apply_locked(a, home, ai_root, src):
    st = load_state(home)
    legacy = is_legacy_layout(home)
    if legacy and not ai_root and _air:
        pr = _air.projects_root()
        ai_root = os.path.join(pr, "AI") if pr else None
    if legacy and not ai_root:
        _p("OUPDATE FAIL 전제: 레거시 이전 대상 AI 루트를 정할 수 없다(--ai-root 필요)")
        return RC_PRE
    # pending 복구: 중단된 적용 흔적이 있으면 active 를 current 판으로 되돌린다
    if st.get("pending"):
        cur_rel = (st.get("current") or {}).get("release")
        if cur_rel and os.path.isdir(os.path.join(home, "releases", cur_rel)):
            atomic_symlink(os.path.join("releases", cur_rel), os.path.join(home, "active"))
        _p("PENDING 복구: 중단된 적용(%s)을 정리했다" % (st["pending"].get("to") or "?"))
        st["pending"] = None
        save_state(home, st)
    # 1. fetch·대상 결정
    r = git(["-C", src, "fetch", "--quiet", "origin", "--tags"])
    if r.returncode != 0:
        _p("OUPDATE FAIL 전제: git fetch 실패 (%s)" % _redact(r.stderr.strip()[:200]))
        return RC_PRE
    sha, label = latest_target(src, a.ref)
    if not sha:
        _p("OUPDATE FAIL 전제: 대상(%s)을 찾지 못했다" % (a.ref or "최신"))
        return RC_PRE
    meta = meta_at(src, sha)
    tver = meta.get("version")
    cur = st.get("current")
    legacy_prev = None
    if cur:
        cur_ver, cur_sha = cur.get("version"), cur.get("sha")
    elif legacy:
        cur_ver = _load_json(os.path.join(src, PLUGIN_JSON)).get("version")
        cur_sha = git(["-C", src, "rev-parse", "HEAD"]).stdout.strip()
        legacy_prev = {"version": cur_ver, "sha": cur_sha, "legacy": True, "legacy_home": home,
                       "legacy_src": src, "links": snapshot_links(home)}
    else:
        cur_ver = cur_sha = None
    if cur_ver and not a.force:
        # 레거시는 같은 sha 여도 이전이 남아 있으므로 UP_TO_DATE 로 끝내지 않는다
        if not legacy and (cur_sha == sha or vtuple(tver) == vtuple(cur_ver)):
            for n in ensure_facade(home, ai_root):  # 멱등 — 플러그인·rules 가 뒤에 생긴 경우를 반영
                _p("  · " + n)
            if not a.dry_run:
                st["post_update"] = _run_post(home, find_installer(os.path.join(home, "active")))
                save_state(home, st)
            _p("OUPDATE UP_TO_DATE %s (%s)" % (cur_ver, (cur_sha or sha)[:12]))
            return RC_OK
        if vtuple(tver) < vtuple(cur_ver) and not a.ref:
            _p("OUPDATE REFUSE_DOWNGRADE 대상 %s < 현재 %s — 되돌리려면 --ref 를 지정한다" % (tver, cur_ver))
            return RC_PRE
    # 2. 임시 위치 추출(어느 home 과도 무관) — 예외로 끝나도 cmd_apply 의 finally 가 지운다
    tmp = tempfile.mkdtemp(prefix="oupdate.")
    _TMP_DIRS.append(tmp)
    tree = os.path.join(tmp, "tree")
    try:
        extract_tree(src, sha, tree)
    except (RuntimeError, OSError, tarfile.TarError) as e:
        _cleanup(tmp)
        _p("OUPDATE FAIL 전제: 추출 실패 (%s)" % e.__class__.__name__)
        return RC_PRE
    _trace("extract")
    # 3. 사전 검증
    errs = pre_verify(tree)
    _trace("preverify")
    if errs:
        _cleanup(tmp)
        _p("OUPDATE FAIL 사전 검증 — 현행 유지")
        for e in errs[:20]:
            _p("  - " + e)
        return RC_FAIL
    rng = chain_range(meta, cur_ver)
    if a.dry_run:
        _cleanup(tmp)
        _p("OUPDATE DRY-RUN %s → %s (%s) 사전검증=PASS 범위=%s" % (cur_ver or "-", tver, sha[:12],
                                                                ",".join(str(i["version"]) for i in rng)))
        return RC_OK
    # 4. requires
    rq_rc, rq_out = run_requires(tree, a)
    _trace("requires")
    if rq_rc not in (0, 3, 4):  # install-online --deps-only: 3 누락·4 python 미달 외는 인자·실행 오류
        _cleanup(tmp)
        _p("OUPDATE FAIL 전제: install-online.sh --deps-only rc=%d (현행 유지)" % rq_rc)
        for line in rq_out.splitlines()[-10:]:
            _p("  " + line)
        return RC_PRE
    if rq_rc != 0:
        _cleanup(tmp)
        _p("OUPDATE NEEDS — 필수 도구가 모자라 적용하지 않았다(현행 유지)")
        for line in rq_out.splitlines()[-30:]:
            _p("  " + line)
        _p("  설치한 뒤 /oUpdate 를 다시 실행한다(사용자 공간 설치만 자동: --yes --no-sudo)")
        return RC_NEEDS
    # 5. breaking — 새 설치(현재 판 없음)는 깨질 것이 없으므로 묻지 않는다
    brk = [i for i in rng if i.get("breaking")] if cur_ver else []
    _trace("breaking")
    if brk:
        for i in brk:
            _p("⚠️ 큰 변경: %s %s" % (i.get("version"), i.get("summary", "")))
        if not a.accept_breaking:
            ok = False
            if _is_interactive(a):
                try:
                    ok = input("큰 변경을 적용할까요? [y/N] ").strip().lower() in ("y", "yes")
                except EOFError:
                    ok = False
            if not ok:
                _cleanup(tmp)
                _p("OUPDATE BREAKING — 확인이 필요하다. 내용을 읽고 --accept-breaking 으로 다시 실행한다(현행 유지)")
                return RC_BREAKING
    # 6. migrations(pre) — 대상 트리(임시 위치)의 스크립트로 실행
    done = list(st.get("migrations_done") or [])
    mig_ai = ai_root or os.path.dirname(home)
    ok, ran_pre, skip_pre = run_migrations(meta, "pre", done, tree, home, mig_ai)
    _trace("migrate_pre")
    if not ok:
        _cleanup(tmp)
        _p("OUPDATE FAIL 마이그레이션(pre) — 원복했다(현행 유지)")
        return RC_FAIL
    # 대상 home 결정: 레거시 이전이 일어났으면 새 home
    target_home = home
    if legacy and ai_root:
        nh = os.path.join(ai_root, ".harness")
        if os.path.realpath(nh) != os.path.realpath(home) and os.path.isdir(os.path.join(nh, "src", ".git")):
            target_home = nh
    if target_home != home:
        nst = load_state(target_home)
        for k in ("legacy_src", "legacy_home", "m0001"):
            if k in nst:
                st[k] = nst[k]
        st["legacy_src"] = st.get("legacy_src") or src
        st["legacy_home"] = st.get("legacy_home") or home
    if legacy_prev is not None:
        legacy_prev["rc_backup"] = (st.get("m0001") or {}).get("rc_backups") or {}
    legacy_home = st.get("legacy_home")
    rel_name = "%s_%s" % (tver, sha[:12])
    rel_dir = os.path.join(target_home, "releases", rel_name)
    os.makedirs(os.path.dirname(rel_dir), exist_ok=True)
    rel_created = not os.path.isdir(rel_dir)
    if rel_created:
        try:
            os.rename(tree, rel_dir)
        except OSError:
            shutil.copytree(tree, rel_dir, symlinks=True)
    _cleanup(tmp)
    _trace("release")
    # 7. pending → active 원자 교체 → 링크·src·플러그인·venv·facade·current
    act = os.path.join(target_home, "active")
    prev_active = os.readlink(act) if os.path.islink(act) else None
    st["pending"] = {"to": tver, "sha": sha, "release": rel_name, "at": _now()}
    save_state(target_home, st)
    atomic_symlink(os.path.join("releases", rel_name), act)
    _trace("active")
    changes, notes = [], []

    def restore(reason):
        if prev_active:
            atomic_symlink(prev_active, act)
        elif os.path.islink(act):
            os.unlink(act)
        revert_links(changes)
        if rel_created:  # 이번 실행에서 만든 판 폴더는 남기지 않는다
            _cleanup(rel_dir)
        st["pending"] = None
        save_state(target_home, st)
        _p("OUPDATE FAIL %s — active·링크를 원복했다" % reason)
        return RC_FAIL

    relink_local_bin(target_home, legacy_home, changes, notes)
    ff_src(os.path.join(target_home, "src"), sha, notes, "src")
    lsrc = st.get("legacy_src")
    if lsrc and os.path.realpath(lsrc) != os.path.realpath(os.path.join(target_home, "src")):
        ff_src(lsrc, sha, notes, "legacy_src")
    plugin = plugin_update(a.skip_plugin_update)
    hv = os.path.join(_home(), ".harness")
    if os.path.realpath(target_home) != os.path.realpath(hv) and os.path.isdir(os.path.join(target_home, "venv", "oio")):
        compat = os.path.join(hv, "venv", "oio")
        if not os.path.lexists(compat):
            os.makedirs(os.path.dirname(compat), exist_ok=True)
            os.symlink(os.path.join(target_home, "venv", "oio"), compat)
            notes.append("venv 호환 링크: %s" % compat)
    notes.extend(ensure_facade(target_home, ai_root, plugin != "n/a" or (_air.plugin_active() if _air else False)))
    # 8. migrations(post) — 새 판 트리의 스크립트로 실행
    ok, ran_post, skip_post = run_migrations(meta, "post", done + ran_pre + skip_pre, rel_dir, target_home, mig_ai)
    _trace("migrate_post")
    if not ok:
        return restore("마이그레이션(post)")
    # 9. 사후 검증
    verr = []
    if os.readlink(act) != os.path.join("releases", rel_name):
        verr.append("active 링크 불일치")
    if tree_version(act) != tver:
        verr.append("active version 불일치")
    eng = os.path.join(act, PLUG, "scripts", "harness_update.py")
    if os.path.isfile(eng):
        r = subprocess.run([sys.executable, "-B", eng, "selftest"], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            verr.append("selftest 실패")
    if _fault("postverify"):
        verr.append("시험 고장 주입(postverify)")
    _trace("postverify")
    if verr:
        return restore("사후 검증(%s)" % ", ".join(verr))
    if plugin == "updated" and _plugin_version(_installed_plugins(), PLUGIN_ID) not in (None, tver):
        plugin = "partial"
    pu = _run_post(target_home, find_installer(rel_dir))
    if pu["marketplace"].get("status") == "ok" and "재등록" in (pu["marketplace"].get("reason") or ""):
        p2 = plugin_update(a.skip_plugin_update)  # marketplace 소스가 바뀌었으면 새 소스에서 1회 더 갱신
        if p2 != "n/a":
            plugin = p2
            if plugin == "updated" and _plugin_version(_installed_plugins(), PLUGIN_ID) not in (None, tver):
                plugin = "partial"
    # 10. post_actions(안내만)·state 확정·prune
    actions, seen = [], set()
    for item in rng:
        for pa in item.get("post_actions") or []:
            key = (pa.get("kind"), pa.get("text"))
            if key not in seen:
                seen.add(key)
                actions.append(pa)
    if CODEX_PLUGIN_ID not in _installed_plugins():
        actions.append({"kind": "note", "text": "codex 플러그인 연결: " + CODEX_CONNECT_CMD})
    if plugin == "updated":  # 공식 문서: 실행 중 세션은 적재한 판을 유지, /reload-plugins 또는 다음 기동에 새 판
        actions.append({"kind": "reload_plugin", "text": "실행 중 세션은 /reload-plugins 로 새 hook·스킬을 적재한다(새 세션은 자동)"})
    if plugin == "partial":
        actions.append({"kind": "reload_plugin", "text": "플러그인 갱신 재시도: claude plugin marketplace update %s && claude plugin update %s"
                        % (MARKET_NAME, PLUGIN_ID)})
    _trace("post_actions")
    if legacy_prev is not None:
        st["previous"] = legacy_prev
    elif not (cur and cur.get("release") == rel_name):  # 같은 판 재적용(--force)은 previous 를 유지한다
        st["previous"] = cur
    st["current"] = {"version": tver, "sha": sha, "release": rel_name, "at": _now()}
    st["pending"] = None
    st["plugin"] = plugin
    st["post_update"] = pu
    st["migrations_done"] = done + [i for i in ran_pre + skip_pre + ran_post + skip_post if i not in done]
    result = "PARTIAL" if plugin == "partial" else "OK"
    st["history"].append({"from": cur_ver, "to": tver, "at": _now(), "breaking": bool(brk),
                          "post_actions": actions, "result": result, "post_update": pu})
    save_state(target_home, st)
    removed = prune(target_home, st)
    # 요약(서버 E2E 증거)
    for i in brk:
        _p("⚠️ 큰 변경: %s %s" % (i.get("version"), i.get("summary", "")))
    _p("OUPDATE %s %s → %s (%s) verify=PASS plugin=%s ai_root=%s"
       % (result, cur_ver or "-", tver, sha[:12], plugin, ai_root or "-"))
    for i in rng:
        if i.get("summary"):
            _p("변경: %s %s" % (i.get("version"), i.get("summary")))
    _p("요구 도구: %s" % deps_summary(rq_out))
    _p("마이그레이션: %s" % (" ".join(ran_pre + ran_post) or "없음"))
    for pa in actions:
        _p("해야 할 일: [%s] %s" % (pa.get("kind"), pa.get("text")))
    for n in notes:
        _p("  · " + n)
    if removed:
        _p("  · 정리한 판: %s" % " ".join(removed))
    return RC_PARTIAL if plugin == "partial" else RC_OK


# ───────────────────────── deploy(이 머신 하네스 홈 판 트리 배포, C3 B4·ADR-092) ─────────────────────────
# 원천은 AI 저장소 커밋 트리(git archive)이고 내용을 바꾸지 않는다. 배치는 커밋 안 src/plugins/harness/config/deploy_map.json 이 정한다.
# 게이트 4종: ①판 트리 무결성(git blob 해시 대조) ②바뀐 보호 파일의 고정 시험(실패 → 보류, 사용자 일회 면제만 인정)
#             ③현재 판이 새 커밋의 조상 ④배포 잠금(flock) 직렬화. 교체는 <홈>/active 링크 1개의 원자 교체다.
RC_HOLD = 8
DEPLOY_MAP_REL = "src/plugins/harness/config/deploy_map.json"
DEPLOY_HOOKS_SRC = "src/plugins/harness/hooks"   # [C7] BR 뒤 hooks 개발 원본(배치표 src 와 같은 저장소 상대경로)
DEPLOY_KEEP = 5
DEPLOY_TEST_TIMEOUT = 900
DEPLOY_WAIVER_TTL = 86400
_SUMMARY_RE = re.compile(r"PASS=(\d+) FAIL=(\d+)(?: SKIP=(\d+))?")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class DeployError(Exception):
    def __init__(self, msg, rc=RC_FAIL):
        Exception.__init__(self, msg)
        self.rc = rc


class _Out:
    """출력 줄을 화면에 내고 배포 기록 파일용으로 모은다."""

    def __init__(self):
        self.lines = []

    def __call__(self, s):
        self.lines.append(s)
        _p(s)


def _mkdir700(p):
    if os.path.islink(p):
        raise DeployError("링크 폴더 거부: %s" % p)
    os.makedirs(p, mode=0o700, exist_ok=True)
    if os.path.islink(p) or not os.path.isdir(p):
        raise DeployError("폴더가 아니다: %s" % p)
    os.chmod(p, 0o700)


def _deploy_paths(home):
    sd = os.path.join(home, "state", "deploy")
    return {"home": home, "releases": os.path.join(home, "releases"), "state": os.path.join(home, "state"),
            "sd": sd, "logs": os.path.join(home, "logs", "deploy"), "backup": os.path.join(home, "backup"),
            "lock": os.path.join(sd, "deploy.lock"), "previous": os.path.join(sd, "previous"),
            "pins": os.path.join(sd, "pins.jsonl"), "history": os.path.join(sd, "history.jsonl"),
            "waiver": os.path.join(sd, "waiver.json"), "consumed": os.path.join(sd, "consumed"),
            "tmp": os.path.join(sd, "tmp"), "active": os.path.join(home, "active")}


def _deploy_home(arg):
    h = os.path.normpath(os.path.abspath(os.path.expanduser(arg or os.path.join(_home(), ".harness"))))
    # 원칙: 하네스 홈은 Claude Code 설정 폴더(~/.claude)나 .claude 이름 폴더가 될 수 없다.
    #   예외는 세션 임시 폴더(~/.claude/session-env/…, 시험용 임시 홈)뿐이다.
    rh, cfg = os.path.realpath(h), os.path.realpath(os.path.join(_home(), ".claude"))
    in_cfg = _inside(rh, cfg) and not _inside(rh, os.path.join(cfg, "session-env"))
    if os.path.basename(h) == ".claude" or os.path.basename(rh) == ".claude" or in_cfg:
        raise DeployError("하네스 홈은 Claude Code 설정 폴더(.claude)가 될 수 없다(원칙): %s" % h, RC_PRE)
    return h


def _ensure_layout(dp):
    for k in ("home", "releases", "state", "sd", "tmp"):
        _mkdir700(dp[k])
    _mkdir700(os.path.dirname(dp["logs"]))
    _mkdir700(dp["logs"])
    _mkdir700(dp["backup"])


def _write_line_file(path, text):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    os.replace(tmp, path)


def _read_line_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.readline().strip() or None
    except OSError:
        return None


def _append_jsonl(path, obj):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")


def _current_release(dp):
    if not os.path.islink(dp["active"]):
        return None
    v = os.readlink(dp["active"])
    name = os.path.basename(v.rstrip("/"))
    return name if os.path.isdir(os.path.join(dp["releases"], name)) else None


def _marker_of(dp, rel):
    return _load_json(os.path.join(dp["releases"], rel, ".harness_root")) if rel else {}


def _git_blob_sha1(path, link=False):
    import hashlib
    data = os.readlink(path).encode("utf-8", "surrogateescape") if link else open(path, "rb").read()
    h = hashlib.sha1(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


def _sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _ls_tree(src, sha):
    """커밋 트리 전체 {경로: (mode, oid)} — 하위 모듈(commit) 항목은 뺀다."""
    r = git(["-C", src, "ls-tree", "-r", "-z", "--full-tree", sha], binary=True)
    if r.returncode != 0:
        raise DeployError("git ls-tree 실패: %s" % r.stderr.decode("utf-8", "replace").strip())
    out = {}
    for ent in r.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if not ent:
            continue
        meta, path = ent.split("\t", 1)
        mode, typ, oid = meta.split()
        if typ == "blob":
            out[path] = (mode, oid)
    return out


def _load_deploy_map(src, sha):
    r = git(["-C", src, "show", "%s:%s" % (sha, DEPLOY_MAP_REL)])
    if r.returncode != 0:
        raise DeployError("커밋에 배치표가 없다: %s" % DEPLOY_MAP_REL)
    try:
        m = json.loads(r.stdout)
    except ValueError as e:
        raise DeployError("배치표 JSON 오류: %s" % e)
    maps = m.get("mappings")
    if not isinstance(maps, list) or not maps:
        raise DeployError("배치표 mappings 없음")
    srcs, dsts = [], []
    for x in maps:
        s, d = str(x.get("src") or "").strip("/"), str(x.get("dst") or "").strip("/")
        if not s or not d or os.path.isabs(s) or os.path.isabs(d) or ".." in s.split("/") or ".." in d.split("/"):
            raise DeployError("배치표 항목 오류: %r" % x)
        if ".claude" in d.split("/"):
            raise DeployError("배치표 dst 에 .claude 가 있다(원칙 위반): %s" % d)
        srcs.append(s)
        dsts.append(d)
    for lst, what in ((srcs, "src"), (dsts, "dst")):
        for i, a_ in enumerate(lst):
            for b_ in lst[i + 1:]:
                if a_ == b_ or a_.startswith(b_ + "/") or b_.startswith(a_ + "/"):
                    raise DeployError("배치표 %s 겹침: %s · %s" % (what, a_, b_))
    if DEPLOY_HOOKS_SRC not in srcs:
        raise DeployError("배치표에 필수 매핑 %s 가 없다" % DEPLOY_HOOKS_SRC)
    m["_maps"] = [(s, d, bool(x.get("required")) or s == DEPLOY_HOOKS_SRC) for s, d, x in zip(srcs, dsts, maps)]
    return m


def _extract_paths(src, sha, paths, dest):
    """git archive 의 지정 경로만 dest 에 푼다(절대경로·상위 경로·장치 파일 거부)."""
    proc = subprocess.Popen(["git", "-C", src, "archive", "--format=tar", sha, "--"] + paths,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
            for mem in tf:
                name = os.path.normpath(mem.name)
                if name.startswith("/") or name == ".." or name.startswith("../"):
                    raise DeployError("archive 경로 거부: %s" % mem.name)
                if not (mem.isreg() or mem.isdir() or mem.issym()):
                    raise DeployError("archive 항목 종류 거부: %s" % mem.name)
                if mem.isdir():
                    os.makedirs(os.path.join(dest, name), exist_ok=True)
                    continue
                out = os.path.join(dest, name)
                os.makedirs(os.path.dirname(out), exist_ok=True)
                if mem.issym():
                    os.symlink(mem.linkname, out)
                    continue
                fo = tf.extractfile(mem)
                with open(out, "wb") as f:
                    shutil.copyfileobj(fo, f)
                os.chmod(out, 0o755 if mem.mode & 0o111 else 0o644)
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        rc = proc.wait(timeout=GIT_TIMEOUT)
    if rc != 0:
        raise DeployError("git archive 실패: %s" % err.strip())


def _present_maps(tree, dmap, out):
    present = []
    for s, d, req in dmap["_maps"]:
        if s in tree or any(p.startswith(s + "/") for p in tree):
            present.append((s, d))
        elif req:
            raise DeployError("필수 매핑 원천이 커밋에 없다: %s" % s)
        else:
            out("DEPLOY WARN map_src_missing src=%s" % s)
    return present


def _expected(tree, present):
    expect = {}
    for s, d in present:
        for p, (mode, oid) in tree.items():
            if p == s:
                expect[d] = (mode, oid)
            elif p.startswith(s + "/"):
                expect[d + p[len(s):]] = (mode, oid)
    return expect


def _verify_tree(root, expect, skip=()):
    """판 트리 root 를 기대 목록(git ls-tree)과 대조한다 → 불일치 목록. skip 은 배포기가 만든 파일(표식 등)."""
    got = set()
    bad = []
    for r, dirs, files in os.walk(root):
        for n in dirs + files:
            if n == ".claude":
                raise DeployError("판 트리에 .claude 가 있다(원칙 위반): %s" % os.path.relpath(os.path.join(r, n), root))
        for n in files + [x for x in dirs if os.path.islink(os.path.join(r, x))]:
            got.add(os.path.relpath(os.path.join(r, n), root))
    got -= set(skip)
    for rel, (mode, oid) in sorted(expect.items()):
        p = os.path.join(root, rel)
        if rel not in got:
            bad.append("missing:" + rel)
            continue
        islink = mode == "120000"
        if islink != os.path.islink(p) or _git_blob_sha1(p, islink) != oid:
            bad.append("sha:" + rel)
        elif not islink and (mode == "100755") != bool(os.stat(p).st_mode & 0o100):
            bad.append("mode:" + rel)
    bad += ["extra:" + x for x in sorted(got - set(expect))]
    return bad


def _build_tree(src, sha, dmap, stage, raw, out):
    """매핑대로 판 트리를 만들고 무결성(git blob 해시)을 대조한다. → 파일 수"""
    tree = _ls_tree(src, sha)
    present = _present_maps(tree, dmap, out)
    _extract_paths(src, sha, [s for s, _ in present], raw)
    for s, d in present:
        os.makedirs(os.path.dirname(os.path.join(stage, d)), exist_ok=True)
        os.rename(os.path.join(raw, s), os.path.join(stage, d))
    expect = _expected(tree, present)
    bad = _verify_tree(stage, expect)
    out("GATE integrity files=%d mismatch=%d" % (len(expect), len(bad)))
    if bad:
        raise DeployError("integrity %s" % " ".join(bad[:5]))
    return len(expect)


def _write_marker(root, dmap, sha, ref, rel, nfiles):
    marker = {"schema": "harness-release/1", "commit": sha, "ref": ref, "release": rel, "built_at": _now(),
              "files": nfiles}
    _save_json(os.path.join(root, dmap.get("marker") or ".harness_root"), marker)
    return marker


def build_release_tree(src, ref, dest, release=None, out=None, dmap=None, ref_label=None):
    """판 트리 생성 순수 함수(배치표 매핑·무결성 대조·표식) — 활성화·state·게이트·잠금과 무관하다.

    src 저장소의 ref 커밋을 git archive 로 받아 커밋 안 배치표대로 dest(없거나 빈 폴더)에 판 트리를 만든다.
    표식(.harness_root)까지 쓰고 읽기 전용 처리는 하지 않는다. deploy 와 재생 시험(shadow_replay)이 함께 쓴다.
    반환: {"commit", "release", "files", "hooks_dst", "root"}. 실패는 DeployError.
    """
    out = out or (lambda _s: None)
    src = os.path.abspath(src)
    r = git(["-C", src, "rev-parse", "--verify", "%s^{commit}" % ref])
    if r.returncode != 0:
        raise DeployError("ref 를 풀 수 없다: %s" % ref, RC_PRE)
    sha = r.stdout.strip()
    dmap = dmap or _load_deploy_map(src, sha)
    hooks_dst = [d for s, d, _ in dmap["_maps"] if s == DEPLOY_HOOKS_SRC][0]
    dest = os.path.abspath(dest)
    if os.path.lexists(dest) and (os.path.islink(dest) or not os.path.isdir(dest) or os.listdir(dest)):
        raise DeployError("판 트리 대상이 비어 있지 않다: %s" % dest)
    os.makedirs(dest, exist_ok=True)
    raw = tempfile.mkdtemp(prefix=".raw-", dir=os.path.dirname(dest))
    try:
        nfiles = _build_tree(src, sha, dmap, dest, raw, out)
    finally:
        _rm_tree(raw)
    rel = release or "%s_%s" % (_dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"), sha[:12])
    _write_marker(dest, dmap, sha, ref_label or ref, rel, nfiles)
    return {"commit": sha, "release": rel, "files": nfiles, "hooks_dst": hooks_dst, "root": dest}


def _reusable_release(dp, src, sha, dmap, exclude, out):
    """같은 커밋으로 이미 만든 판이 있고 무결성 대조가 통과하면 (그 이름, 파일 수), 없으면 (None, 0). 최신 판 우선."""
    try:
        names = sorted((n for n in os.listdir(dp["releases"]) if not n.startswith(".")), reverse=True)
    except OSError:
        return None, 0
    cands = [n for n in names if n not in exclude and os.path.isdir(os.path.join(dp["releases"], n))
             and _marker_of(dp, n).get("commit") == sha]
    if not cands:
        return None, 0
    tree = _ls_tree(src, sha)
    expect = _expected(tree, _present_maps(tree, dmap, out))
    skip = [str(g.get("dst") or "") for g in dmap.get("generated") or []] + [dmap.get("marker") or ".harness_root"]
    for n in cands:
        bad = _verify_tree(os.path.join(dp["releases"], n), expect, skip)
        if not bad:
            out("GATE integrity files=%d mismatch=0 reuse=%s" % (len(expect), n))
            return n, len(expect)
        out("DEPLOY WARN reuse_rejected release=%s mismatch=%d" % (n, len(bad)))
    return None, 0


def _run_fixed_test(plugin_root, hooks_rel, t, scratch_base, timeout, log_path, test_src=None):
    """판 트리 사본에서 고정 시험을 돌린다 → (통과 여부, 요약 문자열).

    test_src 를 주면 사본의 시험 파일 자리(t["test"])를 그 파일(현재 active 판의 시험)로 바꿔 돌린다.
    """
    scratch = tempfile.mkdtemp(prefix="test-", dir=scratch_base)
    try:
        dst = os.path.join(scratch, "harness")
        shutil.copytree(plugin_root, dst, symlinks=True)
        for r_, _ds, _fs in os.walk(dst):  # 읽기 전용 판 트리(재사용)에서 복사해도 시험이 사본에 쓸 수 있게
            os.chmod(r_, 0o700)
        hooks = os.path.join(dst, hooks_rel)
        test, live = os.path.join(hooks, t["test"]), os.path.join(hooks, t["live"])
        if test_src:
            if os.path.lexists(test):
                os.unlink(test)
            os.makedirs(os.path.dirname(test), exist_ok=True)
            shutil.copyfile(test_src, test)
        if not os.path.isfile(test):
            return False, "test_missing"
        try:
            r = subprocess.run(["timeout", str(timeout), "bash", test, live], cwd=hooks, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=timeout + 30, start_new_session=True)
            rc, outp = r.returncode, (r.stdout or "") + (r.stderr or "")
        except subprocess.TimeoutExpired:
            rc, outp = 124, "timeout"
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(outp)
        m = None
        for line in outp.splitlines():
            mm = _SUMMARY_RE.search(line)
            if mm:
                m = mm
        if not m:
            return False, "rc=%d no_summary" % rc
        p, fl, sk = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        ok = rc == 0 and fl == 0 and p >= int(t.get("min_pass") or 0) and sk <= int(t.get("max_skip") or 0)
        return ok, "rc=%d PASS=%d FAIL=%d SKIP=%d min_pass=%s" % (rc, p, fl, sk, t.get("min_pass"))
    finally:
        _rm_tree(scratch)


def _rm_tree(p):
    """읽기 전용 비트가 있어도 지운다(링크는 따라가지 않는다)."""
    if not os.path.lexists(p):
        return
    if os.path.islink(p) or not os.path.isdir(p):
        os.unlink(p)
        return
    for root, dirs, files in os.walk(p):
        for n in dirs:
            q = os.path.join(root, n)
            if not os.path.islink(q):
                os.chmod(q, 0o700)
    os.chmod(p, 0o700)
    shutil.rmtree(p)


def _reg_targets(root, hooks_dst):
    if not root:
        return {}
    reg = _load_json(os.path.join(root, hooks_dst, "lib", "guard_promote.json"))
    t = reg.get("targets") if isinstance(reg, dict) else None
    return t if isinstance(t, dict) else {}


def _safe_rel(rel):
    return bool(rel) and not rel.startswith("/") and ".." not in rel.split("/")


def _protected_gate(dp, stage, hooks_dst, out, timeout, log_dir, cur=None):
    """바뀐 보호 파일의 고정 시험 → (결과 목록 [{id,live,sha256,result}], 실패 id 목록).

    변경 판정 기준은 현재 활성 판 트리(읽기 전용, F-HH-PROT 코드 영역 보호)의 같은 파일 sha256 이다.
    pins.jsonl 은 기록용일 뿐 판정에 쓰지 않는다(위조 한 줄로 시험을 건너뛰는 우회 차단).
    보호 대상은 현재 판 등록부와 새 판 등록부의 합집합이다. 새 등록부에서 사라진 대상은 실패로 본다.
    현재 판이 없으면(첫 배포) 등록부 핀(core_sha256)을 믿지 않고 대상 전부를 시험한다.
    min_pass 는 두 등록부 중 큰 값, max_skip 은 작은 값을 쓴다(새 등록부의 자기 신고로 기준을 낮추지 못하게).
    """
    cur_root = os.path.join(dp["releases"], cur) if cur else None
    new_t, old_t = _reg_targets(stage, hooks_dst), _reg_targets(cur_root, hooks_dst)
    ids = sorted(set(new_t) | set(old_t))
    if not ids:
        out("GATE protected none")
        return [], []
    plugin_root = os.path.dirname(os.path.join(stage, hooks_dst))
    hooks_rel = os.path.basename(hooks_dst)
    res, failed = [], []
    for tid in ids:
        t, o = new_t.get(tid), old_t.get(tid)
        if not isinstance(t, dict):
            out("GATE protected id=%s result=fail reason=registry_removed" % tid)
            failed.append(tid)
            res.append({"id": tid, "live": str((o or {}).get("live") or ""), "sha256": None, "result": "fail"})
            continue
        t = dict(t)
        if isinstance(o, dict):
            try:
                t["min_pass"] = max(int(t.get("min_pass") or 0), int(o.get("min_pass") or 0))
                t["max_skip"] = min(int(t.get("max_skip") or 0), int(o.get("max_skip") or 0))
            except (TypeError, ValueError):
                pass
        live_rel = str(t.get("live") or "")
        lp = os.path.join(stage, hooks_dst, live_rel)
        if not _safe_rel(live_rel) or not _safe_rel(str(t.get("test") or "")) or not os.path.isfile(lp):
            out("GATE protected id=%s result=fail reason=live_missing" % tid)
            failed.append(tid)
            res.append({"id": tid, "live": live_rel, "sha256": None, "result": "fail"})
            continue
        sha = _sha256_file(lp)
        if sha != t.get("core_sha256"):
            out("DEPLOY WARN unregistered id=%s live=%s" % (tid, live_rel))
        base = None
        if cur_root:
            old_live = str((o or {}).get("live") or live_rel)
            bp = os.path.join(cur_root, hooks_dst, old_live)
            if _safe_rel(old_live) and os.path.isfile(bp) and not os.path.islink(bp):
                base = _sha256_file(bp)
        if base is not None and sha == base:
            out("GATE protected id=%s result=unchanged" % tid)
            res.append({"id": tid, "live": live_rel, "sha256": sha, "result": "unchanged"})
            continue
        ok, summ = _run_fixed_test(plugin_root, hooks_rel, t, dp["tmp"], timeout,
                                   os.path.join(log_dir, "test_%s.out" % tid))
        # 현재 active 판의 같은 시험(있고 새 시험과 다르면)으로도 새 코어를 시험한다 — 가드·시험 동시 약화 차단.
        #   기준값(min_pass·max_skip)은 현재 판 등록부 값을 쓴다. 둘 다 통과해야 pass.
        if cur_root and isinstance(o, dict):
            old_test = str(o.get("test") or "")
            otp = os.path.join(cur_root, hooks_dst, old_test)
            ntp = os.path.join(stage, hooks_dst, str(t.get("test") or ""))
            if _safe_rel(old_test) and os.path.isfile(otp) and not os.path.islink(otp) \
                    and not (os.path.isfile(ntp) and _sha256_file(ntp) == _sha256_file(otp)):
                t_old = dict(t)
                t_old["min_pass"], t_old["max_skip"] = o.get("min_pass") or 0, o.get("max_skip") or 0
                ok2, summ2 = _run_fixed_test(plugin_root, hooks_rel, t_old, dp["tmp"], timeout,
                                             os.path.join(log_dir, "test_%s.cur.out" % tid), test_src=otp)
                summ = "%s cur_test=%s(%s)" % (summ, "pass" if ok2 else "fail", summ2)
                ok = ok and ok2
        r_ = "pass" if ok else "fail"
        out("GATE protected id=%s result=%s %s" % (tid, r_, summ))
        res.append({"id": tid, "live": live_rel, "sha256": sha, "result": r_})
        if not ok:
            failed.append(tid)
    return res, failed


FAILED_LOG_KEEP = 10


def _keep_failed_logs(dp, log_dir, failed, rel, out):
    """[otest T-10] 실패한 고정 시험 로그(test_<id>.out·.cur.out)를 임시 폴더가 지워지기 전에
    <홈>/logs/deploy/failed/<시각>_<판>/ 로 옮겨 둔다(0700 폴더·0600 파일, 최근 FAILED_LOG_KEEP 개만 유지). 실패해도 배포 판정은 그대로."""
    try:
        base = os.path.join(dp["logs"], "failed")
        _mkdir700(base)
        dst = os.path.join(base, "%s_%s" % (_dt.datetime.now().strftime("%Y%m%dT%H%M%S"), rel))
        _mkdir700(dst)
        kept = 0
        for tid in failed:
            for suf in (".out", ".cur.out"):
                src = os.path.join(log_dir, "test_%s%s" % (tid, suf))
                if os.path.isfile(src) and not os.path.islink(src):
                    p = os.path.join(dst, os.path.basename(src))
                    shutil.copyfile(src, p)
                    os.chmod(p, 0o600)
                    kept += 1
        olds = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d))
                      and not os.path.islink(os.path.join(base, d)))
        for d in olds[:-FAILED_LOG_KEEP]:
            _rm_tree(os.path.join(base, d))
        out("GATE logs kept=%d dir=%s" % (kept, dst))
    except OSError as e:
        out("GATE logs keep_failed %s" % e)


def _valid_waiver(dp):
    """사용자 일회 면제 표식(/odeploywaiver 로 UPS 가 기록) → dict 또는 None(사유 문자열과 함께)."""
    p = dp["waiver"]
    if not os.path.lexists(p):
        return None, "absent"
    if os.path.islink(p) or not os.path.isfile(p):
        return None, "not_regular"
    st = os.stat(p)
    if st.st_uid != os.getuid():
        return None, "owner"
    w = _load_json(p, default={})
    if not isinstance(w, dict) or w.get("version") != 1 or w.get("kind") != "deploy_waiver" or w.get("once") is not True:
        return None, "schema"
    reason = w.get("reason")
    if not isinstance(reason, str) or len(reason.strip()) < 10:
        return None, "reason"
    if not isinstance(w.get("session_id"), str) or not _UUID_RE.match(w["session_id"]):
        return None, "session"
    ca = w.get("created_at")
    if not isinstance(ca, int) or isinstance(ca, bool):
        return None, "created_at"
    import time as _time
    if not (0 <= _time.time() - ca <= DEPLOY_WAIVER_TTL):
        return None, "expired"
    return w, "ok"


def _consume_waiver(dp):
    import time as _time
    _mkdir700(dp["consumed"])
    dst = os.path.join(dp["consumed"], "waiver_%d.json" % int(_time.time()))
    os.replace(dp["waiver"], dst)
    return dst


def _migrate(src, home, out, execute):
    """harness_migrate_state 계획을 실행한다(execute=False 면 계획 요약만)."""
    import harness_migrate_state as hms  # 같은 폴더 모듈
    hooks = os.path.join(src, DEPLOY_HOOKS_SRC)
    if not os.path.isdir(hooks):
        out("MIGRATE skip no_hooks")
        return {"skipped": True}
    plan = hms.build_plan(hooks, home, src)
    done = []
    for it in plan["items"]:
        act = it.get("action")
        if act == "move_unchanged" and it.get("kind") == "switch":
            s, d, sha = it["src"], it["dst"], it.get("sha256")
            name = os.path.basename(s)
            if not execute:
                out("MIGRATE switch %s plan sha256=%s" % (name, sha))
                continue
            if os.path.islink(s) or not os.path.isfile(s):
                raise DeployError("migrate 스위치가 일반 파일이 아니다: %s" % s)
            _mkdir700(os.path.dirname(os.path.dirname(d)))
            _mkdir700(os.path.dirname(d))
            if os.path.lexists(d):
                if os.path.islink(d) or _sha256_file(d) != sha:
                    raise DeployError("migrate 스위치 충돌(대상에 다른 내용): %s" % d)
            else:
                tmp = "%s.tmp.%d" % (d, os.getpid())
                shutil.copy2(s, tmp)
                if _sha256_file(tmp) != sha:
                    os.unlink(tmp)
                    raise DeployError("migrate 스위치 sha 불일치: %s" % s)
                os.replace(tmp, d)
            os.unlink(s)
            out("MIGRATE switch %s moved sha256=%s" % (name, sha))
            done.append({"kind": "switch", "name": name, "dst": d, "sha256": sha})
        elif act == "copy_verify":
            files = it.get("files") or []
            if not execute:
                out("MIGRATE backup %s plan files=%d" % (it.get("name"), len(files)))
                continue
            _mkdir700(os.path.dirname(it["dst"]))
            _mkdir700(it["dst"])
            nv = 0
            for f in files:
                sp, dp_ = os.path.join(it["src"], f["rel"]), os.path.join(it["dst"], f["rel"])
                if os.path.lexists(dp_):
                    if os.path.islink(dp_) or _sha256_file(dp_) != f["sha256"]:
                        raise DeployError("migrate 보관소 충돌: %s" % dp_)
                else:
                    os.makedirs(os.path.dirname(dp_), mode=0o700, exist_ok=True)
                    shutil.copy2(sp, dp_)
                if _sha256_file(dp_) != f["sha256"]:
                    raise DeployError("migrate 보관소 sha 불일치: %s" % dp_)
                nv += 1
            out("MIGRATE backup %s files=%d verified=%d" % (it.get("name"), len(files), nv))
            done.append({"kind": "backup", "name": it.get("name"), "files": len(files), "verified": nv})
        elif act == "undetermined":
            out("MIGRATE WARN undetermined %s" % it.get("src"))
    return {"plan_summary": plan.get("summary"), "done": done, "warnings": plan.get("warnings")}


def _make_readonly(root):
    for r, dirs, files in os.walk(root, topdown=False):
        for n in files:
            q = os.path.join(r, n)
            if not os.path.islink(q):
                os.chmod(q, os.stat(q).st_mode & ~0o222)
        for n in dirs:
            q = os.path.join(r, n)
            if not os.path.islink(q):
                os.chmod(q, 0o555)
    os.chmod(root, 0o555)


def _impact(src, cur_commit, sha, out):
    try:
        lib = os.path.join(os.path.dirname(HERE), "hooks", "lib")
        if lib not in sys.path:
            sys.path.insert(0, lib)
        import peer_impact
        if cur_commit:
            r = git(["-C", src, "diff", "--name-only", cur_commit, sha])
            paths = r.stdout.split("\n") if r.returncode == 0 else ["hooks/x"]
        else:
            paths = ["hooks/x"]
        out("IMPACT %s" % peer_impact.classify_deploy(paths))
    except Exception as e:  # 통지 판정 실패는 배포를 막지 않는다
        out("IMPACT unknown (%s)" % type(e).__name__)


def _link_fixed(dp, dmap, out):
    for ln in dmap.get("links") or []:
        name, target = str(ln.get("name") or ""), str(ln.get("target") or "").strip("/")
        if not name or "/" in name or name in (".", "..", "active", "releases", "state", "logs", "backup") or not target:
            continue
        p = os.path.join(dp["home"], name)
        want = os.path.join("active", target)
        if not os.path.lexists(p):
            os.symlink(want, p)
        elif not os.path.islink(p) or os.readlink(p) != want:
            out("DEPLOY WARN fixed_link_kept %s" % name)


def _prune_releases(dp, keep_names, keep):
    rels = sorted(n for n in os.listdir(dp["releases"]) if not n.startswith(".")
                  and os.path.isdir(os.path.join(dp["releases"], n)))
    old = [n for n in rels if n not in keep_names]
    for n in old[:max(0, len(old) - keep)]:
        _rm_tree(os.path.join(dp["releases"], n))


def _sweep_stale(dp):
    """잠금을 잡은 뒤 앞선 배포가 끊기며 남긴 작업 폴더(releases/.stage-*·.raw-*, state/deploy/tmp/*)를 지운다."""
    for base, pfx in ((dp["releases"], (".stage-", ".raw-")), (dp["tmp"], ("run-", "test-"))):
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for n in names:
            if n.startswith(pfx):
                _rm_tree(os.path.join(base, n))


def _deploy_locked(a, dp, out):
    _sweep_stale(dp)
    src = os.path.abspath(a.src_git)
    if os.path.realpath(dp["home"]).startswith(os.path.realpath(src) + os.sep):
        raise DeployError("하네스 홈이 원천 저장소 안이다: %s" % dp["home"], RC_PRE)
    r = git(["-C", src, "rev-parse", "--verify", "%s^{commit}" % a.ref])
    if r.returncode != 0:
        raise DeployError("ref 를 풀 수 없다: %s" % a.ref, RC_PRE)
    sha = r.stdout.strip()
    cur = _current_release(dp)
    cur_commit = _marker_of(dp, cur).get("commit") if cur else None
    if cur and not cur_commit:
        raise DeployError("현재 판 표식에 commit 이 없다: %s" % cur, RC_REFUSE)
    if cur_commit == sha:
        out("GATE ancestor same")
        out("DEPLOY UP_TO_DATE release=%s commit=%s" % (cur, sha[:12]))
        return RC_OK
    if cur_commit:
        rr = git(["-C", src, "merge-base", "--is-ancestor", cur_commit, sha])
        if rr.returncode != 0:
            out("DEPLOY REFUSE non_ancestor current=%s new=%s" % (cur_commit[:12], sha[:12]))
            return RC_REFUSE
        out("GATE ancestor ok")
    else:
        out("GATE ancestor first")
    dmap = _load_deploy_map(src, sha)
    hooks_dst = [d for s, d, _ in dmap["_maps"] if s == DEPLOY_HOOKS_SRC][0]
    # 같은 커밋의 판이 이미 있으면(롤백 뒤 재배포 등) 무결성 대조가 통과할 때 새로 만들지 않고 그 판을 다시 쓴다
    reuse, nfiles = _reusable_release(dp, src, sha, dmap, {cur} if cur else set(), out)
    if reuse:
        rel = reuse
    else:
        base = "%s_%s" % (_dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"), sha[:12])
        rel, n_ = base, 2
        while os.path.lexists(os.path.join(dp["releases"], rel)):  # 같은 이름인데 재사용 불가(내용 다름) → 접미사
            if n_ > 99:
                raise DeployError("판 이름 접미사 한도 초과: %s" % base)
            rel, n_ = "%s-%d" % (base, n_), n_ + 1
    stage = None if reuse else tempfile.mkdtemp(prefix=".stage-", dir=dp["releases"])
    raw = None
    log_dir = tempfile.mkdtemp(prefix="run-", dir=dp["tmp"])
    gate_root = os.path.join(dp["releases"], rel) if reuse else stage
    swapped = False
    try:
        if not reuse:
            nfiles = build_release_tree(src, sha, stage, release=rel, out=out, dmap=dmap, ref_label=a.ref)["files"]
        res, failed = _protected_gate(dp, gate_root, hooks_dst, out, a.test_timeout, log_dir, cur)
        waiver = None
        if failed:
            _keep_failed_logs(dp, log_dir, failed, rel, out)
            w, why = _valid_waiver(dp)
            if not w:
                out("WAIVER none (%s)" % why)
                if not a.rehearse:
                    _append_jsonl(dp["history"], {"ts": _now(), "action": "hold", "from": cur, "to": rel,
                                                  "commit": sha, "result": "protected_test_fail", "ids": failed})
                out("DEPLOY %s protected_test_fail id=%s" % ("REHEARSE FAIL" if a.rehearse else "HOLD", ",".join(failed)))
                return RC_HOLD
            waiver = w
            for x in res:
                if x["id"] in failed:
                    x["result"] = "waiver"
            out("WAIVER %s reason=%s" % ("available" if a.rehearse else "use", w.get("reason", "")[:80]))
        tested = sum(1 for x in res if x["result"] in ("pass", "waiver"))
        if a.migrate_state:
            mres = _migrate(src, dp["home"], out, execute=not a.rehearse)
        else:
            mres = None
        if a.rehearse:
            out("DEPLOY REHEARSE PASS release=%s commit=%s files=%d tested=%d" % (rel, sha[:12], nfiles, tested))
            return RC_OK
        if mres is not None:
            _save_json(os.path.join(dp["sd"], "migrate_last.json"), mres)
        if not reuse:
            _make_readonly(stage)
            os.rename(stage, os.path.join(dp["releases"], rel))
            stage = None
        atomic_symlink(os.path.join("releases", rel), dp["active"])
        swapped = True
        if _fault("deploy_post_swap") or not os.path.isfile(os.path.join(dp["active"], ".harness_root")):
            raise DeployError("post_swap 확인 실패")
        _link_fixed(dp, dmap, out)
        if a.settings:
            mp = os.path.join(dp["active"], os.path.dirname(hooks_dst))
            cmd = [sys.executable, "-B", os.path.join(dp["active"], hooks_dst, "lib", "settings_hooks_sync.py"),
                   "--from-manifest", os.path.join(mp, "settings_hooks_manifest.json"), "--home", dp["home"],
                   "--rewrite", os.path.join(mp, "config", "deploy_map.json"), os.path.abspath(a.settings)]
            sr = subprocess.run(cmd, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
            for line in (sr.stdout + sr.stderr).splitlines():
                if line.startswith("MERGE"):
                    out(line)
            # [C4 B5] 매니페스트는 @HARNESS_HOME@/ 토큰을 쓴다. 렌더는 동기화기(settings_hooks_sync, 판의 deploy_map 토큰 규칙)
            #   한 곳이 맡고, 결과에 토큰이 남으면 동기화기가 쓰지 않고 rc 4 로 끝낸다 → 배포를 되돌린다
            if sr.returncode == 4:
                raise DeployError("settings 병합 거부 token_leak(판 deploy_map 에 토큰 규칙 없음) rc=4")
            if sr.returncode != 0:
                raise DeployError("settings 병합 실패 rc=%d" % sr.returncode)
        if cur:
            _write_line_file(dp["previous"], cur)
        if waiver:
            out("WAIVER consumed %s" % _consume_waiver(dp))
        for x in res:
            if x["result"] in ("pass", "waiver"):  # pins.jsonl 은 기록용(판정 입력 아님)
                _append_jsonl(dp["pins"], {"ts": _now(), "id": x["id"], "live": x["live"], "sha256": x["sha256"],
                                           "result": x["result"], "release": rel, "commit": sha})
        _append_jsonl(dp["history"], {"ts": _now(), "action": "deploy", "from": cur, "to": rel, "commit": sha,
                                      "result": "ok"})
        _impact(src, cur_commit, sha, out)
        _prune_releases(dp, {rel, cur}, max(0, int(a.keep) - 2))
        out("DEPLOY OK release=%s commit=%s prev=%s%s" % (rel, sha[:12], cur or "-", " reused" if reuse else ""))
        return RC_OK
    except DeployError:
        if swapped:
            if cur:
                atomic_symlink(os.path.join("releases", cur), dp["active"])
            else:
                os.unlink(dp["active"])
            _append_jsonl(dp["history"], {"ts": _now(), "action": "deploy", "from": cur, "to": rel, "commit": sha,
                                          "result": "reverted"})
            out("DEPLOY REVERTED active=%s" % (cur or "-"))
        raise
    finally:
        for p in (stage, raw, log_dir):
            if p:
                _rm_tree(p)


def cmd_deploy(a):
    out = _Out()
    rc = RC_FAIL
    try:
        dp = _deploy_paths(_deploy_home(a.home))
        _ensure_layout(dp)
        lock = Lock(dp["home"], dp["lock"])
        if not lock.acquire():
            out("DEPLOY LOCKED")
            return RC_LOCKED
        try:
            if os.environ.get("HARNESS_UPDATE_TEST") == "1":
                hold = os.environ.get("HARNESS_DEPLOY_TEST_HOLD_SEC") or ""
                if hold.isdigit():
                    import time as _time
                    _time.sleep(min(30, int(hold)))
            rc = _deploy_locked(a, dp, out)
        finally:
            lock.release()
    except DeployError as e:
        rc = e.rc
        out("DEPLOY %sFAIL %s" % ("REHEARSE " if getattr(a, "rehearse", False) else "", e))
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        rc = RC_FAIL
        out("DEPLOY %sFAIL %s: %s" % ("REHEARSE " if getattr(a, "rehearse", False) else "", type(e).__name__, e))
    try:
        if os.path.isdir(dp["logs"]):
            with open(os.path.join(dp["logs"], "deploy_%s.log" % _dt.datetime.now(_dt.timezone.utc)
                                   .strftime("%Y%m%dT%H%M%SZ")), "a", encoding="utf-8") as f:
                f.write("\n".join(out.lines) + "\n")
    except (OSError, NameError):
        pass
    return rc


def cmd_deploy_rollback(a):
    """배포 롤백 — state/deploy/previous 판으로 active 를 원자 교체한다(src/bin/harness-rollback 과 같은 동작)."""
    try:
        dp = _deploy_paths(_deploy_home(a.home))
    except DeployError as e:
        _p("ROLLBACK FAIL %s" % e)
        return e.rc
    if not os.path.isdir(dp["sd"]):
        _p("ROLLBACK FAIL no_previous")
        return RC_PRE
    lock = Lock(dp["home"], dp["lock"])
    if not lock.acquire():
        _p("ROLLBACK LOCKED")
        return RC_LOCKED
    try:
        prev = _read_line_file(dp["previous"])
        cur = _current_release(dp)
        if not prev or "/" in prev or prev.startswith(".") or not os.path.isdir(os.path.join(dp["releases"], prev)) \
                or prev == cur:
            _p("ROLLBACK FAIL no_previous")
            return RC_PRE
        atomic_symlink(os.path.join("releases", prev), dp["active"])
        if cur:
            _write_line_file(dp["previous"], cur)
        _append_jsonl(dp["history"], {"ts": _now(), "action": "rollback", "from": cur, "to": prev,
                                      "commit": _marker_of(dp, prev).get("commit"), "result": "ok"})
        _p("ROLLBACK OK %s -> %s" % (cur or "-", prev))
        return RC_OK
    finally:
        lock.release()


# 세션 설정 폴더에서 하네스 홈을 가리키는지 볼 링크 이름(--undeploy 사전 확인)
UNDEPLOY_LINK_NAMES = ("hooks", "lib", "scripts", "config", "agents", "skills")


def _proc_environ(pid):
    try:
        with open("/proc/%s/environ" % pid, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    env = {}
    for kv in raw.split(b"\0"):
        k, sep, v = kv.partition(b"=")
        if sep:
            env[k.decode("utf-8", "surrogateescape")] = v.decode("utf-8", "surrogateescape")
    return env


def _is_claude_proc(d):
    try:
        with open(os.path.join(d, "comm"), encoding="utf-8", errors="replace") as f:
            if f.read().strip() == "claude":
                return True
        with open(os.path.join(d, "cmdline"), "rb") as f:
            argv0 = f.read().split(b"\0")[0].decode("utf-8", "replace")
    except OSError:
        return False
    return os.path.basename(argv0) == "claude"


def _live_sessions_on(home):
    """같은 uid 의 살아 있는 claude 프로세스 중 설정 폴더 링크가 home 아래를 가리키는 pid 목록(읽기 전용).

    설정 폴더는 그 프로세스 환경의 CLAUDE_CONFIG_DIR, 없으면 <그 프로세스 HOME>/.claude 다. 다른 세션 폴더에는 쓰지 않는다.
    """
    uid, me, rh, hits = os.getuid(), os.getpid(), os.path.realpath(home), []
    try:
        names = os.listdir("/proc")
    except OSError:
        return hits
    for n in names:
        if not n.isdigit() or int(n) == me:
            continue
        d = "/proc/" + n
        try:
            if os.stat(d).st_uid != uid:
                continue
        except OSError:
            continue
        if not _is_claude_proc(d):
            continue
        env = _proc_environ(n)
        if env is None:
            continue
        cfg = env.get("CLAUDE_CONFIG_DIR") or os.path.join(env.get("HOME") or _home(), ".claude")
        for name in UNDEPLOY_LINK_NAMES:
            p = os.path.join(cfg, name)
            try:
                if not os.path.islink(p):
                    continue
                if _inside(_abs_link_target(p), home) or _inside(_abs_link_target(p), rh) \
                        or _inside(os.path.realpath(p), rh):
                    hits.append(int(n))
                    break
            except OSError:
                continue
    return sorted(hits)


def _undeploy_link_names(dp):
    """고정 이름 링크 표 — 활성 판의 배치표, 없으면 이 배포기 옆 배치표(../config/deploy_map.json)."""
    import glob
    cands = []
    for pat in ("config", "*/config", "*/*/config", "*/*/*/config"):
        cands += sorted(glob.glob(os.path.join(dp["active"], pat, "deploy_map.json")))
    cands.append(os.path.join(HERE, "..", "config", "deploy_map.json"))
    for c in cands:
        m = _load_json(c)
        if isinstance(m, dict) and isinstance(m.get("links"), list):
            return [(str(x.get("name") or ""), str(x.get("target") or "").strip("/")) for x in m["links"]
                    if isinstance(x, dict)], c
    return [], None


def cmd_deploy_undeploy(a):
    """첫 배포 되돌리기 — previous 가 없을 때만 active 와 고정 이름 링크를 지운다(releases 는 남긴다)."""
    try:
        dp = _deploy_paths(_deploy_home(a.home))
    except DeployError as e:
        _p("UNDEPLOY FAIL %s" % e)
        return e.rc
    if not os.path.isdir(dp["sd"]):
        _p("UNDEPLOY FAIL no_deploy_state")
        return RC_PRE
    lock = Lock(dp["home"], dp["lock"])
    if not lock.acquire():
        _p("UNDEPLOY LOCKED")
        return RC_LOCKED
    try:
        prev = _read_line_file(dp["previous"])
        if prev:
            _p("UNDEPLOY REFUSE has_previous=%s (rollback --home 을 쓴다)" % prev)
            return RC_REFUSE
        # [검토 W-5] 전환 표식이 남아 있으면 새 세션이 release 렌더로 끊긴 고정 이름을 가리키게 된다 — 표식부터 지우게 한다
        if os.path.lexists(os.path.join(dp["home"], "state", "cutover")):
            _p("UNDEPLOY REFUSE cutover_marker (전환 표식을 먼저 지운다: harness_transition.py rollback --step settings)")
            return RC_REFUSE
        links, map_path = _undeploy_link_names(dp)
        reserved = (".", "..", "active", "releases", "state", "logs", "backup")
        rm = []
        for name, target in links:
            if not name or "/" in name or name in reserved or not target:
                continue
            p = os.path.join(dp["home"], name)
            if os.path.islink(p) and os.readlink(p) == os.path.join("active", target):
                rm.append(p)
        has_active = os.path.islink(dp["active"])
        if not has_active and not rm:
            _p("UNDEPLOY NOOP no_active")
            return RC_OK
        live = _live_sessions_on(dp["home"])
        if live:
            _p("UNDEPLOY REFUSE live_sessions=%d pids=%s" % (len(live), ",".join(str(x) for x in live[:10])))
            return RC_REFUSE
        cur = _current_release(dp)
        for p in rm:
            os.unlink(p)
        if has_active:
            os.unlink(dp["active"])
        _append_jsonl(dp["history"], {"ts": _now(), "action": "undeploy", "from": cur, "to": None,
                                      "commit": _marker_of(dp, cur).get("commit") if cur else None,
                                      "removed": [os.path.basename(p) for p in rm], "result": "ok"})
        _p("UNDEPLOY OK active=%s removed=%d map=%s" % (cur or "-", len(rm), map_path or "-"))
        return RC_OK
    finally:
        lock.release()


# ───────────────────────── status·verify·rollback·selftest ─────────────────────────
def cmd_status(a):
    home = resolve_home(a.harness_home, a.ai_root)
    ai_root = resolve_ai_root(a.ai_root, home)
    if ai_root and _air and _air.is_canon(ai_root):
        _p("STATUS MODE=canon ai_root=%s — 정본(배포자) 머신이다. 배포는 /oUpload 를 쓴다" % ai_root)
        return RC_OK
    st = load_state(home)
    src = os.path.join(home, "src")
    _p("STATUS home=%s ai_root=%s" % (home, ai_root or "-"))
    cur = st.get("current")
    if cur:
        _p("현재: %s (%s) release=%s" % (cur.get("version"), (cur.get("sha") or "")[:12], cur.get("release")))
    elif is_legacy_layout(home):
        _p("현재: 레거시 %s" % _load_json(os.path.join(src, PLUGIN_JSON)).get("version"))
    else:
        _p("현재: 미설치")
    if st.get("previous"):
        pv = st["previous"]
        _p("이전: %s (%s)%s" % (pv.get("version"), (pv.get("sha") or "")[:12], " legacy" if pv.get("legacy") else ""))
    if st.get("pending"):
        _p("중단된 적용: %s" % st["pending"].get("to"))
    _p("플러그인: %s" % (st.get("plugin") or "-"))
    if git(["-C", src, "rev-parse", "--git-dir"]).returncode != 0:
        _p("판정: NO_SRC")
        return RC_PRE
    if not a.no_fetch:
        git(["-C", src, "fetch", "--quiet", "origin", "--tags"])
    sha, label = latest_target(src, None)
    if not sha:
        _p("판정: NO_TARGET")
        return RC_PRE
    meta = meta_at(src, sha)
    _p("대상: %s (%s) %s" % (meta.get("version"), sha[:12], label))
    if cur and cur.get("sha") == sha:
        _p("판정: UP_TO_DATE")
    else:
        rng = chain_range(meta, (cur or {}).get("version"))
        big = cur and any(i.get("breaking") for i in rng)
        _p("판정: UPDATE_AVAILABLE%s" % (" (큰 변경 포함 — --accept-breaking 필요)" if big else ""))
    return RC_OK


def cmd_verify(a):
    home = resolve_home(a.harness_home, a.ai_root)
    st = load_state(home)
    errs = []
    act = os.path.join(home, "active")
    cur = st.get("current") or {}
    if not os.path.islink(act):
        errs.append("active 링크 없음")
    else:
        if cur.get("release") and os.readlink(act) != os.path.join("releases", cur["release"]):
            errs.append("active 가 current 판을 가리키지 않음")
        if not os.path.isdir(act):
            errs.append("active 대상 없음")
        elif tree_version(act) != cur.get("version"):
            errs.append("active version 불일치")
        for f in (PLUGIN_JSON, PLUG + "/scripts/harness_update.py"):
            if not os.path.exists(os.path.join(act, f)):
                errs.append("파일 없음: " + f)
    lb = os.path.join(_home(), ".local", "bin")
    for b in BIN_NAMES:
        p = os.path.join(lb, b)
        if os.path.islink(p) and _inside(_abs_link_target(p), home) and not os.path.exists(p):
            errs.append("깨진 링크: " + p)
    if st.get("pending"):
        errs.append("중단된 적용 흔적(pending)")
    if errs:
        _p("VERIFY FAIL")
        for e in errs:
            _p("  - " + e)
        return RC_FAIL
    _p("VERIFY PASS %s (%s)" % (cur.get("version"), (cur.get("sha") or "")[:12]))
    return RC_OK


def cmd_rollback(a):
    home = resolve_home(a.harness_home, a.ai_root)
    ai_root = resolve_ai_root(a.ai_root, home)
    if ai_root and _air and _air.is_canon(ai_root):
        _p("OUPDATE REFUSE — 이 머신은 정본(배포자)이다")
        return RC_REFUSE
    lock = Lock(home, legacy_lock_path(home, ai_root))
    if not lock.acquire():
        _p("OUPDATE LOCKED")
        return RC_LOCKED
    try:
        st = load_state(home)
        prev, cur = st.get("previous"), st.get("current")
        if not prev:
            _p("ROLLBACK FAIL 전제: 되돌릴 이전 판이 없다")
            return RC_PRE
        if prev.get("legacy"):
            lsrc = prev.get("legacy_src") or st.get("legacy_src")
            r = git(["-C", lsrc, "reset", "--keep", "--quiet", prev["sha"]])
            if r.returncode != 0:
                _p("ROLLBACK FAIL 레거시 src reset --keep 실패")
                return RC_FAIL
            for p, v in sorted((prev.get("links") or {}).items()):
                if os.path.islink(p) or not os.path.exists(p):
                    atomic_symlink(v, p)
            backups = prev.get("rc_backup") or (st.get("m0001") or {}).get("rc_backups") or {}
            for p, bak in sorted(backups.items()):
                if os.path.isfile(bak):
                    shutil.copy2(bak, p)
            st["previous"], st["current"] = cur, prev
            st["history"].append({"from": (cur or {}).get("version"), "to": prev.get("version"), "at": _now(),
                                  "breaking": False, "post_actions": [], "result": "ROLLBACK_LEGACY"})
            save_state(home, st)
            _p("OUPDATE ROLLBACK %s → %s (레거시 %s) 링크·rc 복원"
               % ((cur or {}).get("version"), prev.get("version"), prev["sha"][:12]))
            _p("해야 할 일: [new_shell] 새 셸을 연다(exec $SHELL -l)")
            return RC_OK
        rel = prev.get("release")
        if not rel or not os.path.isdir(os.path.join(home, "releases", rel)):
            _p("ROLLBACK FAIL 이전 판 폴더가 없다(%s)" % rel)
            return RC_PRE
        atomic_symlink(os.path.join("releases", rel), os.path.join(home, "active"))
        st["previous"], st["current"] = cur, prev
        st["history"].append({"from": (cur or {}).get("version"), "to": prev.get("version"), "at": _now(),
                              "breaking": False, "post_actions": [], "result": "ROLLBACK"})
        save_state(home, st)
        _p("OUPDATE ROLLBACK %s → %s (%s)" % ((cur or {}).get("version"), prev.get("version"), (prev.get("sha") or "")[:12]))
        return RC_OK
    finally:
        lock.release()


def cmd_selftest(_a):
    errs = []
    if vtuple("1.10.0") <= vtuple("1.9.9") or vtuple("v1.3.0") != (1, 3, 0):
        errs.append("vtuple")
    if parse_requires("git|2.0|required|apt=git\n# c\nx||optional")[1]["need"] != "optional":
        errs.append("parse_requires")
    rng = chain_range({"version": "1.0.2", "history": [{"version": "1.0.0"}, {"version": "1.0.1", "breaking": True}],
                       "breaking": False}, "1.0.0")
    if [i["version"] for i in rng] != ["1.0.1", "1.0.2"]:
        errs.append("chain_range")
    # 자격증명 스캔이 이메일로 오판하지 않도록 시험 URL 을 나눠 조립한다
    if _redact("https://" + "tok" + "@" + "github" + ".com/x") != "https://github" + ".com/x":
        errs.append("redact")
    if _air is None:
        errs.append("harness_ai_root import")
    for fn in ("harness_ai_root.py", "ocopy_link.py"):
        p = os.path.join(HERE, fn)
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    ast.parse(f.read(), p)
            except SyntaxError:
                errs.append("문법: " + fn)
    if errs:
        _p("SELFTEST FAIL " + ",".join(errs))
        return RC_FAIL
    _p("SELFTEST PASS")
    return RC_OK


def main(argv=None):
    ap = argparse.ArgumentParser(description="oUpdate 엔진")
    ap.add_argument("--harness-home")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status")
    p.add_argument("--no-fetch", action="store_true")
    p.add_argument("--ai-root")
    p = sub.add_parser("apply")
    p.add_argument("--ref")
    p.add_argument("--force", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--accept-breaking", action="store_true")
    p.add_argument("--non-interactive", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--no-sudo", action="store_true")
    p.add_argument("--skip-plugin-update", action="store_true")
    p.add_argument("--ai-root")
    for name in ("rollback", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--ai-root")
        if name == "rollback":
            # --home 이 있을 때만 배포(deploy) 롤백이다. 없으면 기존 oUpdate rollback 그대로
            p.add_argument("--home", help="배포 롤백 대상 하네스 홈(deploy 가 만든 releases·active·state/deploy)")
            p.add_argument("--undeploy", action="store_true",
                           help="--home 과 함께: previous 가 없을 때(첫 배포)만 active·고정 이름 링크를 지운다(releases 유지)")
    p = sub.add_parser("deploy", description="AI 저장소 커밋 트리를 하네스 홈 releases/<판> 으로 무변환 배포하고 active 를 원자 교체한다")
    p.add_argument("--src-git", required=True, help="원천 AI git 저장소")
    p.add_argument("--ref", required=True, help="배포할 커밋(ref)")
    p.add_argument("--home", help="대상 하네스 홈(생략 시 ~/.harness)")
    p.add_argument("--rehearse", action="store_true", help="게이트·판 트리 구성까지만 하고 교체·기록하지 않는다")
    p.add_argument("--settings", help="병합할 대상 settings 파일(주면 교체 직후 settings_hooks_sync.py --from-manifest 실행)")
    p.add_argument("--migrate-state", action="store_true", help="harness_migrate_state 계획(스위치 이어 옮김·보관소 복사 대조)을 실행")
    p.add_argument("--test-timeout", type=int, default=DEPLOY_TEST_TIMEOUT, help="보호 파일 고정 시험 1건 제한 시간(초)")
    p.add_argument("--keep", type=int, default=DEPLOY_KEEP, help="남길 판 수(현재·직전 포함)")
    sub.add_parser("selftest")
    p = sub.add_parser("write-release")
    p.add_argument("--repo", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--summary", required=True)
    p.add_argument("--source-commit", required=True)
    p.add_argument("--breaking", action="store_true")
    p.add_argument("--post-action", action="append")
    p = sub.add_parser("lint-release")
    p.add_argument("file")
    p.add_argument("--repo")
    a = ap.parse_args(argv)
    if not hasattr(a, "ai_root"):
        a.ai_root = None
    if a.cmd == "deploy":
        return cmd_deploy(a)
    if a.cmd == "rollback" and getattr(a, "undeploy", False):
        if not getattr(a, "home", None):
            _p("UNDEPLOY FAIL --undeploy 는 --home 과 함께만 쓴다")
            return RC_PRE
        return cmd_deploy_undeploy(a)
    if a.cmd == "rollback" and getattr(a, "home", None):
        return cmd_deploy_rollback(a)
    fn = {"status": cmd_status, "apply": cmd_apply, "rollback": cmd_rollback, "verify": cmd_verify,
          "selftest": cmd_selftest, "write-release": cmd_write_release, "lint-release": cmd_lint_release}[a.cmd]
    return fn(a)


if __name__ == "__main__":
    sys.exit(main())
