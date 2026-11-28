# 하네스 정본 전환(C4 B5·B6)을 단계별로 적용·검증·롤백하는 전환 실행기(실홈은 --live 명시 때만)
"""harness_transition — 하네스 정본 ~/.harness 전환 실행기(ADR-092·ADR-093, C4).

부명령
  preflight     origin master·원본 HEAD·배포 ref 일치, 같은 장치, 보존 세션 사전 해시(preserve_before.json),
                AI hooks 폴더 DISABLE_* 목록·sha(switches_before.json) 기록. 대상 쓰기 없음.
  apply --step  deploy    배포기 `harness_update.py deploy`(--migrate-state·--settings 를 쓰지 않는다)
                settings  사본 → 임시 사본 병합 → 검증 → 교체 → 재검증(실패면 자동 원복) → verified_at
                          → settings_post_merge.json → 전환 표식(state/cutover) → finished_at
                pointers  <홈>/state/ai_root·<사용자 홈>/.config/claude-harness/ai_root
                agents    <사용자 홈>/.claude/agents → <홈>/agents (b6_snapshot.json)
                path      ~/.bashrc 관리 블록(<홈>/bin 을 PATH 앞에, AI/bin 줄 뒤)
                redeploy  전환 뒤 재배포(steps.deploy 는 덮지 않고 redeploys[] 에 덧붙임) 뒤 verify 재실행
                tmux      <사용자 홈>/.tmux.conf → <홈>/current/tmux/tmux.conf 링크 원자 교체(옛 값 기록, 실파일은 backup/tmux 사본)
                oio-rs    선택 링크 <홈>/state/mcp.json → <홈>/config/mcp.rs.json 원자 교체. 사전 카나리아 증거
                          (--precanary, 기본 <홈>/state/evidence/oio_rs_precanary.json)가 없으면 거부(PRECANARY_REQUIRED).
                          --post-check 명령이 실패하면 즉시 python 으로 자동 롤백한다
                repo      BR 커밋을 받은 --ai-root 에서 미추적 잔여물을 <홈>/quarantine/repo-<시각>/ 로 격리하고
                          (.claude/hooks/candidates 는 <AI>/dev/candidates) .claude/<x>·CLAUDE.md·AGENTS.md 를
                          <홈>/<x> 링크로 원자 생성. 비live 는 정본 저장소를 거부, live 는 OLD_SESSIONS>0 이면 대기(rc 4)
                          [C7] bin 도 링크(<홈>/bin). .claude/hooks 의 logs·backup(승격기 상태)은 격리하지 않고
                          src/plugins/harness/hooks 같은 위치로 이어 옮긴다. 원본 hooks 에 사용자 스위치가 있으면 거부(rc 2)
                compat    [C9 B14] <사용자 홈>/.claude/{hooks,lib,scripts,config} 를 <홈>/<x> 직접 링크로 1단 교체
                          (전후 스냅샷 <홈>/state/transition/compat-<시각>.json). 실폴더면 거부, 이미 1단이면 건너뜀.
                          OLD_SESSIONS legacy>0 이면 rc 4 로 거부(live 는 /proc 의 claude, 비live 는 --config-dir 만 본다).
                          settings hook 명령이 쓰는 그 아래 파일 경로(herdr 포함)가 교체 뒤에도 파일로 풀려야 하며,
                          아니면 바꾼 링크를 되돌리고 rc 1
  verify        판 트리 재생(shadow_live.json)·resume_probe.json·preserve_after.json(1회, 이후는 시각 붙은 이름)·
                switches_after.json. 보존 세션이 살아 있으면(등록부 생존) 그 세션의 자기 쓰기는 차이로 세지 않는다(D-20)
  rollback --step settings|pointers|agents|path|deploy|tmux|oio-rs|repo|compat
                compat 롤백은 스냅샷의 이전 링크 값으로 되돌린다(그 사이 다른 값으로 바뀐 링크는 건너뛰고 rc 1).
                repo 롤백은 링크 제거 → 격리 잔여물 복귀 → [C7] 이어 옮김 복귀까지이고, 그 뒤 BR 커밋 revert 는 호출자가 한다.
                oio-rs 롤백은 선택 링크를 python 으로 되돌리고 /mcp 재연결 통지 단계(ROLLBACK_NOTIFY)를 출력한다.
                settings 는 전환 표식을 먼저 지운 뒤 사본 바이트 복원. deploy 는 state/deploy/previous 가 있으면
                `harness_update.py rollback --home`, 없으면(첫 배포) `rollback --home --undeploy`.
  audit         --old-sessions | --hook-errors --since <ISO> [--window 600] | --links [측정 도구 인자…]
  status        전환 기록·전환 표식·active·렌더 모드 요약
  rehearse-e2e  임시 홈에 실제 첫 배포(고정 시험 포함) → settings → pointers → agents → path 를 적용하고
                역순으로 롤백해 rollback_e2e.json 을 남긴다(실홈 무접촉).

대상 선택
  --live              실홈(pwd 데이터베이스의 홈과 그 아래 .harness). 이 플래그가 없으면 실홈에는 쓰지 않는다.
  --home H            임시 하네스 홈(실홈 .harness 이거나 그 아래면 거부). 사용자 홈은 --user-home, 없으면 H 의 부모.
모든 단계는 <홈>/state/transition.json 에 steps.<단계>.started_at·finished_at·이전 값·touched·cutover_at 을 남기고
재실행이 멱등이다. touched 에 사용자 홈의 .claude/session-env, 실홈 세션 폴더, /tmp/cc- 경로가 들어가면 스스로 중단한다.
코드 영역(~/.harness/releases·active·고정 이름 링크)은 배포기로만 바꾸고, 이 실행기는 포인터·state·backup·
settings·agents 링크·.bashrc 만 직접 쓴다.
"""
import argparse
import datetime as _dt
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _find_repo(start):
    """[C7 BR-fixup3, D-71] 자기 위치에서 위로 올라가며 .git 과 tests/harness_canon 이 함께 있는 첫 폴더(AI 저장소 루트).
    판 트리 표식(.harness_root)을 만나거나 끝까지 없으면 None — 고정 '..' 깊이는 BR(.claude/scripts → src/plugins/harness/scripts)로 깨졌다."""
    d = start
    while True:
        if os.path.exists(os.path.join(d, ".harness_root")):
            return None
        if os.path.exists(os.path.join(d, ".git")) and os.path.isdir(os.path.join(d, "tests", "harness_canon")):
            return d
        p = os.path.dirname(d)
        if p == d:
            return None
        d = p


_REPO_FOUND = _find_repo(HERE)
# 못 찾으면(판 트리 실행 등) 예전 값을 그대로 쓴다 — 판 트리 실행 결과 불변. verify 는 그때 명시 오류를 낸다
REPO = _REPO_FOUND or os.path.abspath(os.path.join(HERE, "..", ".."))  # ROOT_DEPTH_OK 판 트리 폴백(예전 값)
UPDATER = os.path.join(HERE, "harness_update.py")
SHADOW = os.path.join(REPO, "tests", "harness_canon", "shadow_replay.py")
PROBE = os.path.join(REPO, "tests", "harness_canon", "resume_probe.py")
STEPS = ("deploy", "settings", "pointers", "agents", "path")
PRESERVE_NAMES = ("state", "status", "classification", "file_assignment.json")
RC_OK, RC_FAIL, RC_PRE, RC_REFUSE, RC_WAIT = 0, 1, 2, 3, 4
BLOCK_BEGIN = "# >>> harness canon PATH (harness_transition)"
BLOCK_END = "# <<< harness canon PATH (harness_transition)"
TOKEN_LEAK = "@HARNESS_"
ERR_RE = re.compile(r"No such file or directory|command not found|Permission denied|"
                    r"Traceback \(most recent call last\)|SyntaxError|exit(?:ed)?(?: code)? 127|rc=127")
TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})")


class Refuse(Exception):
    def __init__(self, msg, rc=RC_REFUSE):
        Exception.__init__(self, msg)
        self.rc = rc


def now():
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _ep(s):
    return _dt.datetime.fromisoformat(str(s)).timestamp()


def real_home():
    try:
        return pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return os.path.expanduser("~")


def _inside(p, root):
    a, b = os.path.realpath(p), os.path.realpath(root)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def _inside_abs(p, root):
    a, b = os.path.abspath(p), os.path.abspath(root)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(65536), b""):
            h.update(b)
    return h.hexdigest()


def jload(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def jsave(p, data):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = "%s.tmp.%d" % (p, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, p)


def wbytes(path, data, mode=0o600):
    """같은 폴더 임시 파일 → os.replace(원자 교체)."""
    tmp = "%s.c4tr.%d" % (path, os.getpid())
    with open(tmp, "wb") as f:
        f.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def rbytes(path):
    with open(path, "rb") as f:
        return f.read()


def hook_cmds(d):
    out = []
    for ev in ((d or {}).get("hooks") or {}).values():
        for grp in ev or []:
            for h in (grp or {}).get("hooks") or []:
                c = h.get("command") if isinstance(h, dict) else None
                if isinstance(c, str):
                    out.append(c)
    return out


def fault(name):
    """시험 전용 강제 종료 지점(HARNESS_TRANSITION_TEST=1 + HARNESS_TRANSITION_FAULT=<이름>)."""
    if os.environ.get("HARNESS_TRANSITION_TEST") == "1" and os.environ.get("HARNESS_TRANSITION_FAULT") == name:
        sys.stdout.flush()
        os.kill(os.getpid(), signal.SIGKILL)


def run(cmd, env=None, timeout=600, cwd=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, cwd=cwd,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired as e:
        return 124, "timeout %s" % e
    except OSError as e:
        return 127, str(e)


# ───────────────────────── 문맥 ─────────────────────────
class Ctx(object):
    def __init__(self, live, H, U, ai, ev, ks, settings):
        self.live, self.H, self.U, self.ai, self.ev, self.ks = live, H, U, ai, ev, ks
        self.settings = settings
        self.tj = os.path.join(H, "state", "transition.json")

    def env(self):
        e = dict(os.environ)
        e["HOME"] = self.U
        for k in ("CLAUDE_CONFIG_DIR", "HARNESS_HOME"):
            e.pop(k, None)
        return e


def _ai_root(arg):
    if arg:
        return os.path.abspath(arg)
    try:
        sys.path.insert(0, HERE)
        import harness_ai_root as _air
        r = _air.resolve()
        if r and os.path.isdir(os.path.join(r, ".git")) or (r and os.path.isfile(os.path.join(r, ".git"))):
            return r
    except Exception:
        pass
    return REPO


WORK_TMP_RE = re.compile(r"/session-env/[^/]+/work/tmp(/|$)")


def _work_tmp(p):
    """세션 단계 임시 폴더(session-env/<ID>/work/tmp) 아래인가 — 시험용 임시 홈만 세션 폴더 안에 둘 수 있다."""
    return bool(WORK_TMP_RE.search(os.path.abspath(p)) or WORK_TMP_RE.search(os.path.realpath(p)))


def make_ctx(a):
    rh = real_home()
    rhh = os.path.join(rh, ".harness")
    if a.live:
        if a.home and os.path.realpath(a.home) != os.path.realpath(rhh):
            raise Refuse("--live 는 실홈 하네스만 다룬다(--home 과 함께 쓰지 않는다)")
        if getattr(a, "user_home", None) and os.path.realpath(a.user_home) != os.path.realpath(rh):
            raise Refuse("--live 는 실홈 사용자 홈만 다룬다")
        H, U = rhh, rh
    else:
        if not a.home:
            raise Refuse("임시 홈은 --home 이 필요하다(실홈은 --live 를 명시한다)", RC_PRE)
        H = os.path.abspath(a.home)
        U = os.path.abspath(a.user_home) if getattr(a, "user_home", None) else os.path.dirname(H)
        if _inside(H, rhh) or _inside(rhh, H) or os.path.realpath(U) == os.path.realpath(rh) \
                or _inside(H, os.path.join(rh, ".claude", "hooks")):
            print("REFUSE real_home 실홈(%s)은 --live 없이 다룰 수 없다" % rh)
            raise Refuse("real_home_refuse")
        # [확인 리뷰 R-1] U 가 실홈을 품거나(조상), 실홈 안이면서 세션 폴더 밖이면 거부 — --user-home 으로 게이트를 돌지 못하게 한다
        if _inside(rh, U) or (_inside(U, rh) and not _inside(U, os.path.join(rh, ".claude", "session-env"))):
            print("REFUSE real_home --user-home(%s)이 실홈을 품거나 실홈 안(세션 폴더 밖)이다(--live 없이 다룰 수 없다)" % U)
            raise Refuse("real_home_refuse")
        # [2차 확인 리뷰 R-2] U 가 실행기 설정 폴더(/tmp/cc-*)이거나 세션 폴더 안이면서 work/tmp 밖이면 거부
        if os.path.abspath(U).startswith("/tmp/cc-") or os.path.realpath(U).startswith("/tmp/cc-") \
                or (_inside(U, os.path.join(rh, ".claude", "session-env")) and not _work_tmp(U)):
            print("REFUSE real_home --user-home(%s)이 설정 폴더(/tmp/cc-)이거나 세션 폴더(work/tmp 밖)다" % U)
            raise Refuse("real_home_refuse")
    ai = _ai_root(getattr(a, "ai_root", None))
    ev = os.path.abspath(a.ev) if getattr(a, "ev", None) else os.path.join(H, "state", "evidence")
    ks = getattr(a, "keep_session", None) or os.environ.get("C4_SESSION") or None
    st = os.path.abspath(a.settings) if getattr(a, "settings", None) else os.path.join(U, ".claude", "settings.json")
    if not a.live:
        # [검토 B-1] --settings·--ev 로 --live 게이트를 돌아 실홈을 쓰지 못하게 한다(링크는 realpath 로 본다)
        if not _inside(st, U):
            print("REFUSE real_home --settings 가 임시 사용자 홈(%s) 밖이다(--live 없이 다룰 수 없다): %s" % (U, st))
            raise Refuse("real_home_refuse")
        for root in (rhh, os.path.join(rh, ".claude")):
            if _inside(ev, root) or _inside_abs(ev, root):
                print("REFUSE real_home --ev 가 실홈 %s 아래다(--live 없이 다룰 수 없다): %s" % (root, ev))
                raise Refuse("real_home_refuse")
    return Ctx(a.live, H, U, ai, ev, ks, st)


# ───────────────────────── 기록 ─────────────────────────
def tload(c):
    t = jload(c.tj, None)
    if not isinstance(t, dict):
        t = {"schema": "harness-transition/1", "home": c.H, "user_home": c.U, "live": bool(c.live),
             "steps": {}, "redeploys": [], "touched": [], "cutover_at": None, "history": []}
    t.setdefault("steps", {})
    t.setdefault("redeploys", [])
    t.setdefault("touched", [])
    t.setdefault("history", [])
    return t


def tsave(c, t):
    jsave(c.tj, t)


def forbidden(c, path):
    """touched 금지 경로 — 대상 사용자 홈의 .claude/session-env, 실홈 세션 폴더, /tmp/cc- 설정 폴더."""
    # [검토 W-1] 인자 경로(abspath)와 실제 쓰기 대상(realpath) 둘 다 본다 — 링크가 세션 폴더를 가리켜도 잡는다
    se_u = os.path.join(c.U, ".claude", "session-env")
    rs = os.path.join(real_home(), ".claude", "session-env")
    # [2차 확인 리뷰 R-2] /tmp/cc-·실홈 세션 폴더 검사는 U 안쪽 여부와 무관하게 먼저 한다.
    #   예외는 U 자체가 세션 work/tmp 아래(시험용 임시 홈, make_ctx 가 그 밖은 거부)이고 경로가 그 U 안일 때뿐이다.
    u_tmp = _work_tmp(c.U)
    for ap in (os.path.abspath(path), os.path.realpath(path)):
        if _inside_abs(ap, se_u) or _inside(ap, se_u):
            return True
        if ap.startswith("/tmp/cc-"):
            return True
        if (_inside_abs(ap, rs) or _inside(ap, rs)) and not (u_tmp and _inside_abs(ap, c.U)):
            return True
    return False


def touch(c, t, path):
    if forbidden(c, path):
        t.setdefault("aborted", []).append({"ts": now(), "path": path})
        tsave(c, t)
        raise Refuse("touched 에 세션 폴더(session-env·/tmp/cc-) 경로가 들어간다 — 중단: %s" % path)
    if path not in t["touched"]:
        t["touched"].append(path)


class Lock(object):
    def __init__(self, c):
        os.makedirs(os.path.join(c.H, "state"), mode=0o700, exist_ok=True)
        self.p = os.path.join(c.H, "state", "transition.lock")
        self.f = None

    def __enter__(self):
        self.f = open(self.p, "a")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            raise Refuse("다른 전환 실행이 잠금을 쥐고 있다(LOCKED)", RC_WAIT)
        return self

    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


# ───────────────────────── 상태 판정 ─────────────────────────
def active_release(c):
    a = os.path.join(c.H, "active")
    if not os.path.islink(a) or not os.path.isdir(a):
        return None, None
    rel = os.path.basename(os.readlink(a).rstrip("/"))
    mk = jload(os.path.join(a, ".harness_root"), {}) or {}
    return rel, mk.get("commit")


def render_mode(c):
    """렌더 규칙(D-7): 전환 표식 + active 실재면 release, 아니면 legacy."""
    return "release" if (os.path.isfile(os.path.join(c.H, "state", "cutover"))
                         and os.path.exists(os.path.join(c.H, "active"))) else "legacy"


def _ai_hooks_src(c):
    """[C7] AI 원본의 hooks 개발 원본 — BR 뒤에는 src/plugins/harness/hooks(루트 .claude/hooks 는 배포판 링크라
    원천으로 쓰면 판 트리를 자기 자신과 비교하게 된다). BR 전 배치면 종전대로 .claude/hooks."""
    s = os.path.join(c.ai, "src", "plugins", "harness", "hooks")
    return s if os.path.isdir(s) and not os.path.islink(s) else os.path.join(c.ai, ".claude", "hooks")


def ai_switches(c):
    d = os.path.join(c.ai, ".claude", "hooks")
    out = {}
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for n in names:
        p = os.path.join(d, n)
        if n.startswith("DISABLE_") and os.path.isfile(p) and not os.path.islink(p):
            out[n] = sha256(p)
    return out


def _need_ks(c):
    """[검토 W-4] 보존 세션 UUID 는 코드에 박지 않고 호출자가 넘긴다(--keep-session 또는 환경변수 C4_SESSION)."""
    if not c.ks:
        raise Refuse("보존 대상 세션이 필요하다(--keep-session <UUID> 또는 환경변수 C4_SESSION)", RC_PRE)


def preserve_snapshot(c):
    """보존 대상 세션 폴더의 읽기 전용 해시(쓰기 없음)."""
    _need_ks(c)
    sd = os.path.join(c.U, ".claude", "session-env", c.ks)
    files, keep = {}, 0
    for n in PRESERVE_NAMES:
        p = os.path.join(sd, n)
        if os.path.isfile(p):
            files[n] = sha256(p)
    pl = os.path.join(sd, "plans")
    if os.path.isdir(pl):
        for r, ds, fs in os.walk(pl):
            for f in fs:
                p = os.path.join(r, f)
                if os.path.isfile(p) and not os.path.islink(p):
                    files[os.path.relpath(p, sd)] = sha256(p)
    if os.path.isdir(sd):
        for r, ds, fs in os.walk(sd):
            keep += sum(1 for f in fs if f == ".harness_keep")
    ex = {n: os.path.lexists(os.path.join(sd, n)) for n in PRESERVE_NAMES + ("plans",)}
    return {"session": c.ks, "session_dir": sd, "files": files, "exists": ex, "keep_count": keep, "at": now()}


def _proc_start(pid):
    """/proc/<pid>/stat 22번째 필드(starttime) — 등록부 procStart 와 같은 단위. 실패면 None."""
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8", errors="replace") as f:
            s = f.read()
        return s[s.rindex(")") + 2:].split()[19]
    except (OSError, ValueError, IndexError):
        return None


def _registry_dirs(c):
    """세션 등록부 폴더(<사용자 홈>/.claude/sessions). 실홈일 때만 프로필 설정 폴더 등록부도 본다.

    등록부는 공용 레지스트리(pid·sessionId·procStart)이며, 보존 세션 id 와 일치하는 줄만 쓴다(타 세션 내용은 판정에 쓰지 않는다).
    시험은 HARNESS_TRANSITION_REGISTRY(콜론 구분)로 폴더를 지정한다(HARNESS_TRANSITION_TEST=1 일 때만).
    """
    if os.environ.get("HARNESS_TRANSITION_TEST") == "1" and os.environ.get("HARNESS_TRANSITION_REGISTRY"):
        return [d for d in os.environ["HARNESS_TRANSITION_REGISTRY"].split(":") if d]
    dirs = [os.path.join(c.U, ".claude", "sessions")]
    if c.live:
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        if cfg:
            dirs.append(os.path.join(cfg, "sessions"))
        import glob as _glob
        dirs.extend(sorted(_glob.glob("/tmp/cc-*/sessions")))
    out = []
    for d in dirs:
        if os.path.abspath(d) not in [os.path.abspath(x) for x in out]:
            out.append(d)
    return out


def ks_alive(c):
    """[D-20] 보존 세션이 지금 살아 있는가 — 등록부에 sessionId=보존 세션, pid 생존, procStart 일치(있을 때)."""
    for d in _registry_dirs(c):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if not n.endswith(".json"):
                continue
            data = jload(os.path.join(d, n), None)
            if not isinstance(data, dict) or str(data.get("sessionId") or "") != c.ks:
                continue
            try:
                pid = int(data.get("pid"))
            except (TypeError, ValueError):
                continue
            if pid <= 0:
                continue
            try:
                os.kill(pid, 0)
            except PermissionError:
                pass
            except (OSError, OverflowError):
                continue
            ps = data.get("procStart")
            if ps not in (None, ""):
                cur = _proc_start(pid)
                if cur is not None and str(cur) != str(ps).strip():
                    continue   # pid 재사용
            return True
    return False


def preserve_diff(before, after):
    """보존 해시 비교 → (changed, added, removed) 파일 이름 목록."""
    b, a = (before or {}).get("files") or {}, (after or {}).get("files") or {}
    changed = sorted(k for k in b if k in a and a[k] != b[k])
    added = sorted(k for k in a if k not in b)
    removed = sorted(k for k in b if k not in a)
    return changed, added, removed


def preserve_verdict(c, before, after):
    """[D-20] 보존 세션 비교 판정 → (verdict, detail).

    same              파일 해시가 그대로다.
    live_self_write   보존 세션이 살아 있고(등록부 생존) 차이가 그 세션의 자기 쓰기(내용 변경·새 파일)뿐이다.
                      전환 실행기는 세션 폴더를 쓰지 않으므로(touch() 금지 경로) 살아 있는 세션의 변경은 그 세션 몫이다.
                      핵심 파일(state·status·classification·file_assignment.json) 이나 plans 폴더가 사라지면 차이로 센다.
    DIFF              그 밖의 차이(죽은 세션의 변경, 핵심 파일 삭제 등).
    """
    changed, added, removed = preserve_diff(before, after)
    detail = {"changed": changed, "added": added, "removed": removed, "ks_alive": None}
    if not (changed or added or removed):
        return "same", detail
    alive = ks_alive(c)
    detail["ks_alive"] = alive
    bex, aex = (before or {}).get("exists") or {}, (after or {}).get("exists") or {}
    lost_core = sorted(n for n in PRESERVE_NAMES + ("plans",) if bex.get(n) and not aex.get(n))
    lost_core += sorted(n for n in removed if n in PRESERVE_NAMES and n not in lost_core)
    detail["lost_core"] = lost_core
    if alive and not lost_core:
        return "live_self_write", detail
    return "DIFF", detail


def git_rev(repo, ref):
    rc, out = run(["git", "-C", repo, "rev-parse", "--verify", "%s^{commit}" % ref], timeout=30)
    return out.strip() if rc == 0 else None


# ───────────────────────── preflight ─────────────────────────
def snap_baseline(c):
    """verify 비교 기준(보존 세션 사전 해시 preserve_before.json·AI hooks 스위치 switches_before.json)을 지금 시점으로 찍는다.
    preflight 와 [D-38] deploy·redeploy 시작이 같은 함수로 찍는다 — 기준은 항상 '그 작업 직전' 상태다(오래된 기준을 덮어 쓴다).
    → 찍은 시각(at). 대상 쓰기 없음(증거 폴더만)."""
    os.makedirs(c.ev, exist_ok=True)
    at = now()
    jsave(os.path.join(c.ev, "preserve_before.json"), preserve_snapshot(c))
    jsave(os.path.join(c.ev, "switches_before.json"), {"at": at, "dir": os.path.join(c.ai, ".claude", "hooks"),
                                                      "switches": ai_switches(c)})
    return at


def cmd_preflight(c, a):
    _need_ks(c)
    head = git_rev(c.ai, "HEAD")
    om = git_rev(c.ai, "refs/remotes/origin/master")
    ref = git_rev(c.ai, a.ref) if a.ref else head
    probs = []
    if not head:
        probs.append("AI 원본 HEAD 판독 실패")
    if a.ref and not ref:
        probs.append("ref 를 풀 수 없다 %s" % a.ref)
    if om is None:
        (probs if c.live else []).append("origin/master 없음")
    elif head and om != head:
        probs.append("origin master(%s) ≠ 원본 HEAD(%s)" % (om[:12], head[:12]))
    if ref and head and ref != head:
        probs.append("배포 ref(%s) ≠ 원본 HEAD(%s)" % (ref[:12], head[:12]))
    base = c.H if os.path.exists(c.H) else os.path.dirname(c.H)
    same = os.stat(base).st_dev == os.stat(c.ai).st_dev
    if not same:
        (probs if c.live else []).append("하네스 홈과 AI 원본이 다른 장치")
    snap_baseline(c)
    pf = {"at": now(), "live": bool(c.live), "home": c.H, "user_home": c.U, "ai_root": c.ai, "head": head,
          "origin_master": om, "ref": ref, "same_device": same, "problems": probs,
          "render": render_mode(c), "active": active_release(c)[0]}
    jsave(os.path.join(c.ev, "preflight.json"), pf)
    for p in probs:
        print("PREFLIGHT PROBLEM %s" % p)
    print("PREFLIGHT %s head=%s origin=%s ref=%s same_device=%s" % (
        "FAIL" if probs else "OK", (head or "-")[:12], (om or "-")[:12], (ref or "-")[:12], same))
    return RC_FAIL if probs else RC_OK


# ───────────────────────── deploy·redeploy ─────────────────────────
def _gate_of(rc, out):
    lines = [l for l in out.splitlines() if l.startswith("GATE protected")]
    if rc != 0:
        return "fail"
    if any("result=fail" in l for l in lines):
        return "fail"
    if any(l.startswith("WAIVER use") for l in out.splitlines()):
        return "waiver"
    if any(l.strip() == "GATE protected none" for l in lines):
        return "none"
    return "pass" if lines else "unchanged"


def _hold_of(out):
    """배포기 보류 줄 'DEPLOY HOLD <사유> id=<id>' → '<사유> id=<id>' (없으면 None). 실패 추적용 기록."""
    m = None
    for l in out.splitlines():
        mm = re.match(r"DEPLOY HOLD (\S+(?: id=\S+)?)", l)
        if mm:
            m = mm
    return m.group(1) if m else None


def _deploy_limits(a):
    """[D-34] --test-timeout(배포기 보호 파일 고정 시험 1건 제한 초)·--case-timeout(고정 시험 사례별 제한 초, GP_CASE_TIMEOUT)
    → (test_timeout|None, case_timeout|None). 없으면 None 이고 배포기 기본값(900초·시험 기본 60초)이 그대로 쓰인다."""
    tt = getattr(a, "test_timeout", None)
    ct = getattr(a, "case_timeout", None)
    if tt is not None and tt < 1:
        raise Refuse("--test-timeout 은 1 이상 정수여야 한다: %s" % tt, RC_PRE)
    if ct is not None and not 5 <= ct <= 600:
        raise Refuse("--case-timeout 은 5~600 정수여야 한다(시험 쪽 GP_CASE_TIMEOUT 범위): %s" % ct, RC_PRE)
    return tt, ct


def _run_deploy(c, ref, t, a=None):
    sha = git_rev(c.ai, ref)
    if not sha:
        raise Refuse("ref 를 풀 수 없다: %s" % ref, RC_PRE)
    tt, ct = _deploy_limits(a)
    touch(c, t, os.path.join(c.H, "active"))
    touch(c, t, os.path.join(c.H, "releases"))
    cmd = [sys.executable, "-B", UPDATER, "deploy", "--src-git", c.ai, "--ref", sha, "--home", c.H]
    env = c.env()
    outer = int(os.environ.get("HARNESS_TRANSITION_DEPLOY_TIMEOUT", "5400"))
    if tt is not None:
        cmd += ["--test-timeout", str(tt)]
        # 바뀐 보호 파일마다 새 시험·현재 판 시험 2회가 돌므로 바깥 제한이 그보다 짧으면 늘린다
        outer = max(outer, tt * 4 + 600)
    if ct is not None:
        env["GP_CASE_TIMEOUT"] = str(ct)
    rc, out = run(cmd, env=env, timeout=outer)
    for l in out.splitlines():
        if l.startswith(("DEPLOY", "GATE", "WAIVER")):
            print(l)
    rel = None
    m = re.search(r"DEPLOY (?:OK|UP_TO_DATE) release=(\S+)", out)
    if m:
        rel = m.group(1)
    return rc, out, sha, rel


def step_deploy(c, a, t):
    st = t["steps"].setdefault("deploy", {})
    ref = a.ref or "HEAD"
    sha = git_rev(c.ai, ref)
    rel0, commit0 = active_release(c)
    if st.get("finished_at") and st.get("rc") == 0 and commit0 and commit0 == sha:
        print("APPLY deploy SKIP already release=%s commit=%s" % (rel0, sha[:12]))
        return RC_OK
    first = not os.path.lexists(os.path.join(c.H, "active"))
    st.clear()
    # 상태 이전 옵션(--migrate-state)·settings 병합 옵션은 쓰지 않는다(D-11·D-12). 기록에도 그 낱말을 남기지 않는다(C4-61 판정).
    tt, ct = _deploy_limits(a)
    ba = snap_baseline(c) if c.ks else None  # [D-38] verify 기준을 배포 직전 시점으로
    st.update({"started_at": now(), "ref": sha, "first_deploy": first, "prev_active": rel0,
               "test_timeout": tt, "case_timeout": ct, "baseline_at": ba})
    tsave(c, t)
    fault("deploy_started")
    rc, out, sha, rel = _run_deploy(c, ref, t, a)
    st.update({"finished_at": now(), "rc": rc, "release": rel, "protected_gate": _gate_of(rc, out)})
    if rc != 0:
        st["hold"] = _hold_of(out)
    tsave(c, t)
    print("APPLY deploy %s rc=%d release=%s gate=%s" % ("OK" if rc == 0 else "FAIL", rc, rel, st["protected_gate"]))
    return RC_OK if rc == 0 else RC_FAIL


def step_redeploy(c, a, t):
    if not a.ref:
        raise Refuse("redeploy 는 --ref 가 필요하다", RC_PRE)
    tt, ct = _deploy_limits(a)
    # [D-38] verify 비교 기준을 재배포 직전 시점으로 먼저 찍는다(preflight 를 따로 안 돌려도 기준 부재로 switches DIFF 가 나지 않게)
    ba = snap_baseline(c) if c.ks else None
    r = {"started_at": now(), "ref": git_rev(c.ai, a.ref), "test_timeout": tt, "case_timeout": ct, "baseline_at": ba}
    t["redeploys"].append(r)
    tsave(c, t)
    rc, out, sha, rel = _run_deploy(c, a.ref, t, a)
    r.update({"finished_at": now(), "rc": rc, "release": rel, "protected_gate": _gate_of(rc, out)})
    if rc != 0:
        r["hold"] = _hold_of(out)
    tsave(c, t)
    print("APPLY redeploy %s rc=%d release=%s" % ("OK" if rc == 0 else "FAIL", rc, rel))
    if rc != 0:
        return RC_FAIL
    if getattr(a, "no_verify", False):
        return RC_OK
    vrc = cmd_verify(c, a)
    r["verify_rc"] = vrc
    t2 = tload(c)
    for x in t2["redeploys"]:
        if x.get("started_at") == r["started_at"]:
            x["verify_rc"] = vrc
    tsave(c, t2)
    return RC_OK if vrc == 0 else RC_FAIL


# ───────────────────────── settings ─────────────────────────
def _target(path):
    return os.path.realpath(path) if os.path.islink(path) else path


def _preserve_names(dm):
    return [str(x) for x in (dm or {}).get("settings_preserve") or []]


def verify_settings(c, d, base, man, dm, text=None):
    """병합 결과 d 를 사본 base·매니페스트 man 과 대조한다 → 문제 목록."""
    probs = []
    if text is None:
        text = json.dumps(d, ensure_ascii=False)
    if TOKEN_LEAK in text:
        probs.append("토큰(@HARNESS_) 잔존")
    pres = _preserve_names(dm)
    mc, dc = hook_cmds(man), hook_cmds(d)
    extra = [x for x in dc if any(p in x for p in pres) and not any(p in m for p in pres for m in mc)]
    if len(dc) - len(extra) != len(mc):
        probs.append("hook 명령 수 %d ≠ 매니페스트 %d" % (len(dc) - len(extra), len(mc)))
    lit = c.U + "/.claude/hooks/"
    old = [x for x in dc if lit in x and not any(p in x for p in pres)]
    if old:
        probs.append("옛 hooks 경로 %d건 잔존" % len(old))
    miss = []
    for x in dc:
        for p in re.findall(re.escape(c.H) + r"/[^\s'\";|&]+", x):
            if not os.path.exists(p):
                miss.append(p)
    if miss:
        probs.append("없는 hook 경로 %s" % miss[:3])
    sl = d.get("statusLine") if isinstance(d.get("statusLine"), dict) else {}
    if c.H + "/statusline.py" not in str(sl.get("command") or ""):
        probs.append("statusLine 이 %s/statusline.py 가 아니다" % c.H)
    strip = lambda x: {k: v for k, v in (x or {}).items() if k not in ("hooks", "statusLine")}
    if strip(d) != strip(base):
        probs.append("hooks·statusLine 밖 키가 바뀜")
    sub = lambda x: {k: v for k, v in (((x or {}).get("statusLine")) or {}).items() if k != "command"}
    if isinstance((base or {}).get("statusLine"), dict) and sub(d) != sub(base):
        probs.append("statusLine command 밖 하위 키가 바뀜 %s → %s" % (sub(base), sub(d)))
    return probs


def step_settings(c, a, t):
    st = t["steps"].setdefault("settings", {})
    cur = os.path.join(c.H, "current")
    sync = os.path.join(cur, "hooks", "lib", "settings_hooks_sync.py")
    man_p = os.path.join(cur, "settings_hooks_manifest.json")
    dm_p = os.path.join(cur, "config", "deploy_map.json")
    if not (os.path.exists(os.path.join(c.H, "active")) and os.path.isfile(sync) and os.path.isfile(man_p)
            and os.path.isfile(dm_p)):
        raise Refuse("배포 판이 없거나 고정 이름 링크가 끊겼다(active·current) — deploy 먼저", RC_PRE)
    if not os.path.isfile(c.settings):
        raise Refuse("settings 파일 없음: %s" % c.settings, RC_PRE)
    man, dm = jload(man_p, {}), jload(dm_p, {})
    tgt = _target(c.settings)
    if st.get("finished_at") and not st.get("rolled_back_at") and os.path.isfile(os.path.join(c.H, "state", "cutover")):
        cur_d = jload(tgt, {})
        if not verify_settings(c, cur_d, jload(st.get("backup", ""), {}) or {}, man, dm):
            print("APPLY settings SKIP already verified_at=%s" % st.get("verified_at"))
            return RC_OK
    bdir = os.path.join(c.H, "backup", "settings")
    resume = bool(st.get("started_at") and not st.get("finished_at") and st.get("backup")
                  and os.path.isfile(st["backup"]) and not st.get("rolled_back_at"))
    touch(c, t, c.settings)
    touch(c, t, tgt)
    touch(c, t, os.path.join(c.H, "state", "cutover"))
    touch(c, t, bdir)
    if not resume:
        os.makedirs(bdir, mode=0o700, exist_ok=True)
        bk = os.path.join(bdir, "settings-%s-%d.json" % (_dt.datetime.now().strftime("%Y%m%dT%H%M%S"), os.getpid()))
        shutil.copyfile(tgt, bk)
        os.chmod(bk, 0o600)
        st.clear()
        st.update({"started_at": now(), "backup": bk, "backup_sha256": sha256(bk), "target": tgt})
        tsave(c, t)
    else:
        print("APPLY settings RESUME backup=%s" % st["backup"])
    bk = st["backup"]
    base_b = rbytes(bk)
    base = json.loads(base_b.decode("utf-8"))
    fd, tmp = tempfile.mkstemp(prefix=".merge-", suffix=".json", dir=bdir)
    os.close(fd)
    try:
        with open(tmp, "wb") as f:
            f.write(base_b)
        rc, out = run([sys.executable, "-B", sync, "--from-manifest", man_p, "--home", c.H, "--rewrite", dm_p, tmp],
                      env=c.env(), timeout=120)
        for l in out.splitlines():
            if l.startswith("MERGE"):
                print(l)
        if rc != 0:
            st.update({"failed_at": now(), "fail": "merge rc=%d" % rc})
            tsave(c, t)
            print("APPLY settings FAIL merge rc=%d (live 무변경, 전환 표식 없음)" % rc)
            return RC_FAIL
        mtext = rbytes(tmp).decode("utf-8", "replace")
        try:
            merged = json.loads(mtext)
        except ValueError:
            merged = {}
        probs = verify_settings(c, merged, base, man, dm, mtext)
        if probs:
            st.update({"failed_at": now(), "fail": "; ".join(probs)})
            tsave(c, t)
            for p in probs:
                print("APPLY settings VERIFY_FAIL %s" % p)
            print("APPLY settings FAIL 사전 검증 실패(live 무변경, 전환 표식 없음)")
            return RC_FAIL
        mode = os.stat(tgt).st_mode & 0o777
        wbytes(tgt, rbytes(tmp), mode)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    fault("settings_after_replace")
    ltext = rbytes(tgt).decode("utf-8", "replace")
    try:
        live_d = json.loads(ltext)
    except ValueError:
        live_d = {}
    probs = verify_settings(c, live_d, base, man, dm, ltext)
    if probs:
        wbytes(tgt, base_b, os.stat(tgt).st_mode & 0o777)
        st.update({"failed_at": now(), "fail": "재검증 실패 → 원복: " + "; ".join(probs), "restored": True})
        tsave(c, t)
        print("APPLY settings FAIL 재검증 실패 → 사본으로 자동 원복")
        return RC_FAIL
    st["verified_at"] = now()
    tsave(c, t)
    spm = os.path.join(c.ev, "settings_post_merge.json")
    jsave(spm, {
        "at": now(), "settings": live_d, "settings_path": tgt, "backup": bk,
        "sync": os.path.realpath(sync), "sync_sha256": sha256(os.path.realpath(sync)),
        "manifest_sha256": sha256(man_p), "release": active_release(c)[0]})
    os.chmod(spm, 0o600)   # [검토 W-2] settings 전문이 들어 있다
    fault("settings_before_cutover")
    rel, commit = active_release(c)
    wbytes(os.path.join(c.H, "state", "cutover"),
           (json.dumps({"at": now(), "release": rel, "commit": commit}, ensure_ascii=False) + "\n").encode())
    t["cutover_at"] = now()
    st["finished_at"] = now()
    st.pop("rolled_back_at", None)
    tsave(c, t)
    print("APPLY settings OK verified_at=%s cutover_at=%s" % (st["verified_at"], t["cutover_at"]))
    return RC_OK


# ───────────────────────── pointers·agents·path ─────────────────────────
def _ptr_paths(c):
    return [os.path.join(c.H, "state", "ai_root"), os.path.join(c.U, ".config", "claude-harness", "ai_root")]


def _read_opt(p):
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def step_pointers(c, a, t):
    st = t["steps"].setdefault("pointers", {})
    want = c.ai + "\n"
    ps = _ptr_paths(c)
    for p in ps:
        touch(c, t, p)
    if all(_read_opt(p) == want for p in ps) and st.get("finished_at") and not st.get("rolled_back_at"):
        print("APPLY pointers SKIP already")
        return RC_OK
    if not st.get("started_at") or st.get("finished_at"):
        st.clear()
        st.update({"started_at": now(), "prev": {p: _read_opt(p) for p in ps}})
        tsave(c, t)
    for p in ps:
        os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
        wbytes(p, want.encode("utf-8"), 0o644)
    st["finished_at"] = now()
    tsave(c, t)
    print("APPLY pointers OK %s" % " ".join(ps))
    return RC_OK


def _agents_path(c):
    return os.path.join(c.U, ".claude", "agents")


def _symlink_replace(target, path):
    tmp = "%s.c4tr.%d" % (path, os.getpid())
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, path)


def step_agents(c, a, t):
    st = t["steps"].setdefault("agents", {})
    p, want = _agents_path(c), os.path.join(c.H, "agents")
    touch(c, t, p)
    if os.path.islink(p) and os.readlink(p) == want:
        st.setdefault("started_at", now())
        st["finished_at"] = st.get("finished_at") or now()
        st.pop("rolled_back_at", None)
        tsave(c, t)
        print("APPLY agents SKIP already")
        return RC_OK
    if not os.path.exists(want):
        raise Refuse("%s 가 없다(배포 판 확인)" % want, RC_PRE)
    if os.path.exists(p) and not os.path.islink(p):
        raise Refuse("agents 가 실폴더다(링크만 바꾼다): %s" % p)
    prev = os.readlink(p) if os.path.islink(p) else None
    st.clear()
    st.update({"started_at": now(), "prev": prev})
    tsave(c, t)
    jsave(os.path.join(c.ev, "b6_snapshot.json"), {"at": now(), "agents_path": p, "agents_prev": prev,
                                                  "agents_new": want})
    os.makedirs(os.path.dirname(p), exist_ok=True)
    _symlink_replace(want, p)
    st["finished_at"] = now()
    tsave(c, t)
    print("APPLY agents OK %s -> %s (prev=%s)" % (p, want, prev))
    return RC_OK


def _bashrc(c):
    return os.path.join(c.U, ".bashrc")


def _block(c):
    return [BLOCK_BEGIN, 'export PATH="%s/bin:$PATH"' % c.H, BLOCK_END]


def step_path(c, a, t):
    st = t["steps"].setdefault("path", {})
    p = _bashrc(c)
    touch(c, t, p)
    text = _read_opt(p)
    if text is not None and BLOCK_BEGIN in text:
        st.setdefault("started_at", now())
        st["finished_at"] = st.get("finished_at") or now()
        st.pop("rolled_back_at", None)
        tsave(c, t)
        print("APPLY path SKIP already")
        return RC_OK
    if not os.path.exists(os.path.join(c.H, "bin")):
        raise Refuse("%s/bin 이 없다(배포 판 확인)" % c.H, RC_PRE)
    bdir = os.path.join(c.H, "backup", "rc")
    touch(c, t, bdir)
    os.makedirs(bdir, mode=0o700, exist_ok=True)
    bk = None
    if text is not None:
        bk = os.path.join(bdir, "bashrc-%s-%d" % (_dt.datetime.now().strftime("%Y%m%dT%H%M%S"), os.getpid()))
        shutil.copyfile(p, bk)
    st.clear()
    st.update({"started_at": now(), "prev_exists": text is not None, "backup": bk,
               "prev_sha256": sha256(p) if text is not None else None})
    tsave(c, t)
    lines = (text or "").split("\n")
    trail = text is not None and text.endswith("\n")
    if trail:
        lines = lines[:-1]
    idx = [i for i, l in enumerate(lines) if l.strip().startswith("export PATH=") and "/Project/AI/bin:" in l]
    at = (max(idx) + 1) if idx else len(lines)
    new = lines[:at] + _block(c) + lines[at:]
    mode = os.stat(p).st_mode & 0o777 if text is not None else 0o644
    wbytes(p, ("\n".join(new) + "\n").encode("utf-8"), mode)
    st["finished_at"] = now()
    tsave(c, t)
    print("APPLY path OK %s 블록 %d행 뒤" % (p, at))
    return RC_OK


# ───────────────────────── tmux(D-14 이월) ─────────────────────────
def _tmux_paths(c):
    """(~/.tmux.conf, 판 트리 tmux.conf 고정 이름 경로) — 대상은 current 를 거쳐 재배포 때 새 판을 따라간다."""
    return os.path.join(c.U, ".tmux.conf"), os.path.join(c.H, "current", "tmux", "tmux.conf")


def step_tmux(c, a, t):
    """~/.tmux.conf 를 판 트리 tmux.conf 링크로 원자 교체한다. 옛 값(링크면 대상, 실파일이면 사본)은 기록·보관한다.

    떠 있는 tmux 서버는 다음 source-file 때 반영된다(재기동하지 않는다).
    """
    st = t["steps"].setdefault("tmux", {})
    p, want = _tmux_paths(c)
    touch(c, t, p)
    if os.path.islink(p) and os.readlink(p) == want and os.path.isfile(p):
        st.setdefault("started_at", now())
        st["finished_at"] = st.get("finished_at") or now()
        st.pop("rolled_back_at", None)
        tsave(c, t)
        print("APPLY tmux SKIP already %s -> %s" % (p, want))
        return RC_OK
    if not os.path.isfile(want):
        raise Refuse("판 트리 tmux.conf 가 없다(배포 판 확인): %s" % want, RC_PRE)
    if os.path.isdir(p) and not os.path.islink(p):
        raise Refuse("~/.tmux.conf 가 폴더다(파일·링크만 바꾼다): %s" % p)
    prev_link = os.readlink(p) if os.path.islink(p) else None
    bk = None
    if os.path.isfile(p) and not os.path.islink(p):
        bdir = os.path.join(c.H, "backup", "tmux")
        touch(c, t, bdir)
        os.makedirs(bdir, mode=0o700, exist_ok=True)
        bk = os.path.join(bdir, "tmux.conf-%s-%d" % (_dt.datetime.now().strftime("%Y%m%dT%H%M%S"), os.getpid()))
        shutil.copyfile(p, bk)
        os.chmod(bk, 0o600)
    st.clear()
    st.update({"started_at": now(), "prev_link": prev_link, "backup": bk,
               "backup_sha256": sha256(bk) if bk else None, "prev_exists": os.path.lexists(p)})
    tsave(c, t)
    fault("tmux_before_replace")
    _symlink_replace(want, p)
    st["finished_at"] = now()
    st.pop("rolled_back_at", None)
    tsave(c, t)
    print("APPLY tmux OK %s -> %s (prev_link=%s backup=%s) — 떠 있는 tmux 는 다음 source-file 때 반영" % (
        p, want, prev_link, bk))
    return RC_OK


def rb_tmux(c, t):
    st = t["steps"].get("tmux") or {}
    p, want = _tmux_paths(c)
    touch(c, t, p)
    if not st.get("started_at"):
        print("ROLLBACK tmux SKIP 적용 기록 없음")
        return RC_OK
    if st.get("rolled_back_at") and not st.get("finished_at"):
        print("ROLLBACK tmux SKIP already rolled_back_at=%s" % st["rolled_back_at"])
        return RC_OK
    if os.path.lexists(p) and not (os.path.islink(p) and os.readlink(p) == want):
        print("ROLLBACK tmux REFUSE ~/.tmux.conf 가 전환 뒤 바뀌었다(덮지 않는다): %s" % p)
        return RC_FAIL
    ok = True
    if st.get("prev_link"):
        _symlink_replace(st["prev_link"], p)
        ok = os.readlink(p) == st["prev_link"]
    elif st.get("backup") and os.path.isfile(st["backup"]):
        wbytes(p, rbytes(st["backup"]), 0o644)
        ok = sha256(p) == st.get("backup_sha256")
    elif not st.get("prev_exists"):
        if os.path.lexists(p):
            os.unlink(p)
    else:
        ok = False
    st["rolled_back_at"] = now() if ok else None
    if ok:
        st["finished_at"] = None
    tsave(c, t)
    print("ROLLBACK tmux %s prev_link=%s backup=%s" % ("OK" if ok else "FAIL", st.get("prev_link"), st.get("backup")))
    return RC_OK if ok else RC_FAIL


# ───────────────────────── repo(BR 원본 폴더 전환, 계획 conv_179552300797 §5-12 (5)) ─────────────────────────
# AI 루트에 남는 미추적 배포판 링크(상대 위치 → 하네스 홈 고정 이름). .mcp.json 은 harness_relink(선택 링크)가,
# .claude/settings.local.json 은 개인 설정 실파일이라 이 단계가 건드리지 않는다.
REPO_LINKS = ((".claude/hooks", "hooks"), (".claude/skills", "skills"), (".claude/scripts", "scripts"),
              (".claude/agents", "agents"), (".claude/commands", "commands"), (".claude/config", "config"),
              (".claude/lib", "lib"), (".claude/settings.json", "project/settings.json"),
              ("CLAUDE.md", "CLAUDE.md"), ("AGENTS.md", "CLAUDE.md"),
              ("bin", "bin"))   # [C7] bin 추가 — crontab·PATH 가 AI bin 을 가리킨다(하네스 홈 bin 에 추적 파일이 모두 있다)
REPO_DEV_KEEP = {".claude/hooks": ("candidates",)}   # 개발 자산 — 격리 대신 <AI>/dev/<이름> 으로
REPO_NEW_SKILLS = os.path.join("src", "plugins", "harness", "skills")
# [C7] 승격기 상태 이어 옮김 — 등록부 sha·지문·로그(logs/)와 미추적 승격 백업(backup/)을 격리하지 않고 src 개발 원본
#   hooks 의 같은 상대 위치로 옮긴다(격리하면 BR 뒤 src 승격기 verify 가 DRIFT registry 가 된다). 바이트 그대로 옮긴다.
#   대상 폴더가 src 쪽에 없으면 폴더째 옮기고, 있으면 파일마다 없을 때만 옮긴다(있고 바이트가 같으면 격리로 두고,
#   다르면 격리로 두고 carry_conflicts 로 보고한다). 롤백은 격리 복귀 뒤에 이어 옮긴 것과 그 뒤 새로 생긴 것을 되돌린다.
REPO_SRC_CARRY = {".claude/hooks": ("logs", "backup")}
REPO_SRC_OF = {".claude/hooks": os.path.join("src", "plugins", "harness", "hooks")}
REPO_SWITCH_PREFIX = "DISABLE_"   # [C7] 사용자 스위치 접두 — 도구가 옮기지 않는다(원본 hooks 에 있으면 거부)


def _git_out(repo, args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    return run(["git", "-C", repo, "--no-optional-locks"] + args, env=env, timeout=120)


def _git_common(repo):
    rc, out = _git_out(repo, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    return os.path.realpath(out.strip()) if rc == 0 and out.strip() else None


def _canon_ai_roots():
    roots = [os.environ.get("HARNESS_CANON_AI")] if os.environ.get("HARNESS_CANON_AI") else []
    try:
        sys.path.insert(0, HERE)
        import harness_ai_root as _air
        r = _air.resolve()
        if r:
            roots.append(r)
    except Exception:
        pass
    return [r for r in roots if r and os.path.isdir(r)]


def _repo_old_sessions(c):
    """실행 폴더 hooks 가 AI 원본 .claude/hooks 실경로로 풀리는 기동 세션 수(OLD_SESSIONS, 링크 교체 전 측정)."""
    aih = os.path.realpath(os.path.join(c.ai, ".claude", "hooks"))
    n = 0
    for cfg in _claude_cfgs():
        hk = os.path.join(cfg, "hooks")
        if os.path.lexists(hk) and _inside(os.path.realpath(hk), aih):
            n += 1
    return n


def _repo_targets(c):
    return [(rel, os.path.join(c.ai, rel), os.path.join(c.H, dst)) for rel, dst in REPO_LINKS]


def _repo_pre(c, a):
    """적용 전 거부 조건 — 새 배치 아님·추적 경로 잔존·정본 저장소(비live)·옛 세션(live)·사용자 스위치 존재(C7)."""
    if not os.path.isdir(os.path.join(c.ai, ".git")) and not os.path.isfile(os.path.join(c.ai, ".git")):
        raise Refuse("AI 루트가 git 저장소가 아니다: %s" % c.ai, RC_PRE)
    sk = os.path.join(c.ai, REPO_NEW_SKILLS)
    if not (os.path.isdir(sk) and not os.path.islink(sk)):
        raise Refuse("BR 커밋을 받지 않았다(%s 없음) — BR 커밋 뒤에 실행한다" % REPO_NEW_SKILLS, RC_PRE)
    # [C7] C6 F8 자체 정책을 도구 조건으로 굳힌다 — 원본 hooks 바로 아래 사용자 스위치가 있으면 격리(이동)하지 않고 거부
    hk = os.path.join(c.ai, ".claude", "hooks")
    if os.path.isdir(hk) and not os.path.islink(hk):
        sw = sorted(n for n in os.listdir(hk) if n.startswith(REPO_SWITCH_PREFIX))
        if sw:
            raise Refuse("SWITCH_PRESENT %d — 원본 .claude/hooks 에 사용자 스위치가 있다(도구가 옮기지 않는다, 사용자가 정리한 뒤 재실행)"
                         % len(sw), RC_PRE)
    if not c.live:
        cd = _git_common(c.ai)
        if not cd:      # [D-84 자체 발견] 공통 git 폴더를 못 읽으면 정본 저장소 판별이 빈다 — 거부(fail-closed)
            raise Refuse("git 공통 폴더 판독 실패(%s) — 정본 저장소 여부를 확인하지 못했다" % c.ai, RC_PRE)
        for r in _canon_ai_roots():
            if cd and _git_common(r) == cd:
                raise Refuse("정본 AI 저장소(%s)는 --live 없이 다룰 수 없다 — 격리 복제본만" % r)
    else:
        n = _repo_old_sessions(c)
        if n:
            raise Refuse("OLD_SESSIONS %d — 실행 폴더가 AI 원본 .claude/hooks 를 가리키는 세션이 있다(재시작 뒤 재실행)" % n,
                         RC_WAIT)
    for rel, p, want in _repo_targets(c):
        rc, out = _git_out(c.ai, ["ls-files", "--", rel])
        if rc != 0:     # [D-84 자체 발견] 추적 여부를 못 읽으면 잔존 검사를 통과시키지 않는다(fail-closed)
            raise Refuse("git ls-files 실패(%s) — 추적 경로 잔존 여부를 확인하지 못해 링크를 만들지 않는다" % rel, RC_PRE)
        if out.strip():
            raise Refuse("추적 파일이 아직 %s 에 있다(BR 미완) — 링크를 만들지 않는다" % rel, RC_PRE)
        if not os.path.exists(want) and not os.path.islink(want):
            raise Refuse("하네스 홈 고정 이름이 없다(배포 확인): %s" % want, RC_PRE)


def _repo_tracked(ai, rel):
    rc, out = _git_out(ai, ["ls-files", "-z", "--", rel])
    return set(x for x in out.split("\0") if x) if rc == 0 else None


def _repo_walk(top):
    """top 아래 일반 파일·링크의 top 기준 상대 경로(링크 폴더는 따라가지 않는다)."""
    res = []
    for d, dirs, files in os.walk(top):
        for n in list(dirs):
            if os.path.islink(os.path.join(d, n)):
                res.append(os.path.relpath(os.path.join(d, n), top))
                dirs.remove(n)
        for n in files:
            res.append(os.path.relpath(os.path.join(d, n), top))
    return sorted(res)


def _same_bytes(a, b):
    if os.path.islink(a) or os.path.islink(b):
        return os.path.islink(a) and os.path.islink(b) and os.readlink(a) == os.readlink(b)
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(1 << 20), fb.read(1 << 20)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


def _repo_carry(c, t, rel, p, ent):
    """[C7] 승격기 상태 이어 옮김(격리 전). 기록을 먼저 남기고(write-ahead) 옮긴다. 재실행은 이미 옮긴 것을 건너뛴다."""
    srel = REPO_SRC_OF.get(rel)
    if not srel:
        return
    car = ent.setdefault("carried", [])
    pre = ent.setdefault("carry_pre", {})
    conf = ent.setdefault("carry_conflicts", [])
    done = {(x["from"], x["to"]) for x in car}
    for name in REPO_SRC_CARRY.get(rel, ()):
        src = os.path.join(p, name)
        if not os.path.lexists(src) or os.path.islink(src):
            continue
        dst_rel = os.path.join(srel, name)
        dst = os.path.join(c.ai, dst_rel)
        if not os.path.lexists(dst):
            rec = {"from": src, "to": dst, "kind": "dir", "name": name}
            if (src, dst) not in done:
                car.append(rec)
                pre[name] = []
                tsave(c, t)
            touch(c, t, dst)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.rename(src, dst)
            tsave(c, t)
            continue
        if name not in pre:     # src 쪽에 이미 있던 미추적 파일(롤백 때 되돌리지 않는다)
            trk = _repo_tracked(c.ai, dst_rel)
            if trk is None:     # [D-84] 추적 목록을 못 읽으면 추적 파일을 미추적으로 오인한다 — 멈춘다(write-ahead 라 재실행이 이어 간다)
                raise Refuse("git ls-files 실패(%s) — 추적 여부를 모르는 채 옮기지 않는다" % dst_rel, RC_FAIL)
            pre[name] = [r for r in _repo_walk(dst) if os.path.join(dst_rel, r) not in trk]
            tsave(c, t)
        for r in _repo_walk(src):
            f, g = os.path.join(src, r), os.path.join(dst, r)
            if os.path.lexists(g):
                if not _same_bytes(f, g) and r not in [x["rel"] for x in conf if x["name"] == name]:
                    conf.append({"name": name, "rel": r})
                    tsave(c, t)
                continue          # 같으면 격리로 둔다, 다르면 격리로 두고 보고한다(어느 쪽도 덮지 않는다)
            if (f, g) not in done:
                car.append({"from": f, "to": g, "kind": "file", "name": name})
                tsave(c, t)
            touch(c, t, g)
            os.makedirs(os.path.dirname(g), exist_ok=True)
            os.rename(f, g)
        tsave(c, t)


def _repo_carry_back(c, t, rel, ai, ent):
    """[C7] 이어 옮김 복귀(격리 복귀 뒤). 이어 옮긴 것과 그 뒤 src 쪽에 새로 생긴 미추적 파일을 원래 위치로 되돌린다.
    원래 위치에 이미 무엇이 있으면 덮지 않고 carry_back_conflicts 로 남긴다.
    [D-84] 충돌이 남거나 추적 목록(git ls-files)을 못 읽으면 실패로 센다 — (옮긴 수, 성공 여부)를 돌려준다.
    추적 목록을 못 읽은 이름은 하나도 옮기지 않는다(추적 파일을 미추적으로 오인해 옮기지 않게)."""
    srel = REPO_SRC_OF.get(rel)
    if not srel or not ent.get("carried"):
        return 0, True
    p = os.path.join(ai, rel)
    ent["carry_back_conflicts"] = []        # 이번 실행 기준으로 다시 센다(재실행 때 중복 누적 방지)
    ent.pop("carry_back_error", None)
    n, bad, good = 0, ent["carry_back_conflicts"], True
    for name in REPO_SRC_CARRY.get(rel, ()):
        dst_rel = os.path.join(srel, name)
        dst = os.path.join(ai, dst_rel)
        back = os.path.join(p, name)
        whole = [x for x in ent["carried"] if x.get("kind") == "dir" and x.get("name") == name]
        if whole and os.path.isdir(dst) and not os.path.islink(dst) and not os.path.lexists(back):
            touch(c, t, back)
            os.rename(dst, back)       # 폴더째 옮긴 것은 그 뒤 새로 쓴 줄·새 항목까지 그대로 되돌아간다
            n += 1
            continue
        if not os.path.isdir(dst):
            continue
        trk = _repo_tracked(ai, dst_rel)
        if trk is None:
            ent.setdefault("carry_back_error", []).append("git ls-files 실패: %s" % dst_rel)
            good = False
            continue
        keep = set(ent.get("carry_pre", {}).get(name, []))
        for r in _repo_walk(dst):
            if os.path.join(dst_rel, r) in trk or r in keep:
                continue
            f, g = os.path.join(dst, r), os.path.join(back, r)
            if os.path.lexists(g):
                bad.append({"name": name, "rel": r})
                continue
            touch(c, t, g)
            os.makedirs(os.path.dirname(g), exist_ok=True)
            os.rename(f, g)
            n += 1
        for d, _dirs, _files in sorted(os.walk(dst), key=lambda x: -len(x[0])):   # 비운 폴더만 치운다(추적 폴더는 비지 않는다)
            if d != dst and not os.listdir(d):
                os.rmdir(d)
    tsave(c, t)
    return n, good and not bad


def step_repo(c, a, t):
    """원본 폴더 잔여물 격리 → 배포판 링크 원자 생성. 항목마다 원래 상태를 먼저 기록해 재실행이 멱등이다."""
    st = t["steps"].setdefault("repo", {})
    if st.get("finished_at") and not st.get("rolled_back_at"):
        done = all(os.path.islink(p) and os.readlink(p) == want for _r, p, want in _repo_targets(c))
        if done:
            print("APPLY repo SKIP already %d links" % len(REPO_LINKS))
            return RC_OK
    if not st.get("started_at") or st.get("rolled_back_at"):
        _repo_pre(c, a)
        ts = _dt.datetime.now().strftime("%Y%m%dT%H%M%S")
        st.clear()
        st.update({"started_at": now(), "ai_root": c.ai, "quarantine": os.path.join(c.H, "quarantine", "repo-" + ts),
                   "entries": {}})
        tsave(c, t)
    q = st["quarantine"]
    for rel, p, want in _repo_targets(c):
        ent = st["entries"].get(rel)
        if os.path.islink(p) and os.readlink(p) == want:
            if ent is None:
                st["entries"][rel] = {"prev": "absent", "want": want, "done": True}
            else:
                ent["done"] = True
            tsave(c, t)
            continue
        touch(c, t, p)
        if ent is None:
            if os.path.islink(p):
                ent = {"prev": "link", "prev_link": os.readlink(p)}
            elif os.path.isdir(p):
                ent = {"prev": "dir", "moved_to": os.path.join(q, rel), "dev": []}
            elif os.path.lexists(p):
                ent = {"prev": "file", "moved_to": os.path.join(q, rel)}
            else:
                ent = {"prev": "absent"}
            ent["want"] = want
            st["entries"][rel] = ent
            tsave(c, t)          # 원래 상태를 먼저 기록(write-ahead)
        if ent["prev"] == "dir" and os.path.isdir(p) and not os.path.islink(p):
            _repo_carry(c, t, rel, p, ent)     # [C7] 승격기 상태 이어 옮김 — 격리보다 먼저
            for keep in REPO_DEV_KEEP.get(rel, ()):
                src = os.path.join(p, keep)
                if os.path.lexists(src):
                    dst = os.path.join(c.ai, "dev", keep)
                    if os.path.lexists(dst):
                        dst = "%s.%s" % (dst, os.path.basename(q))
                    touch(c, t, dst)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    os.rename(src, dst)
                    ent["dev"].append({"name": keep, "to": dst})
                    tsave(c, t)
        if ent["prev"] in ("dir", "file") and os.path.lexists(p) and not os.path.islink(p):
            touch(c, t, ent["moved_to"])
            os.makedirs(os.path.dirname(ent["moved_to"]), mode=0o700, exist_ok=True)
            os.rename(p, ent["moved_to"])
            tsave(c, t)
        fault("repo_before_link")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        _symlink_replace(want, p)
        ent["done"] = True
        tsave(c, t)
    st["finished_at"] = now()
    st.pop("rolled_back_at", None)
    tsave(c, t)
    moved = sum(1 for e in st["entries"].values() if e.get("prev") in ("dir", "file"))
    carried = sum(len(e.get("carried", [])) for e in st["entries"].values())
    cconf = sum(len(e.get("carry_conflicts", [])) for e in st["entries"].values())
    print("APPLY repo OK links=%d quarantined=%d dev=%d carried=%d carry_conflicts=%d quarantine=%s" % (
        len(REPO_LINKS), moved, sum(len(e.get("dev", [])) for e in st["entries"].values()), carried, cconf, q))
    return RC_OK


def rb_repo(c, t):
    """링크 제거 → 격리 잔여물 복귀(BR 커밋 revert 전에 실행한다 — 링크가 남아 있으면 git 이 그 아래에 쓰지 못한다)."""
    st = t["steps"].get("repo") or {}
    if not st.get("started_at"):
        print("ROLLBACK repo SKIP 적용 기록 없음")
        return RC_OK
    if st.get("rolled_back_at"):
        print("ROLLBACK repo SKIP already rolled_back_at=%s" % st["rolled_back_at"])
        return RC_OK
    ai = st.get("ai_root") or c.ai
    ok, bad = True, []
    for rel, dst in reversed(REPO_LINKS):
        ent = (st.get("entries") or {}).get(rel)
        if not ent:
            continue
        p = os.path.join(ai, rel)
        touch(c, t, p)
        if os.path.lexists(p):
            if os.path.islink(p) and os.readlink(p) == ent.get("want"):
                os.unlink(p)
            elif ent["prev"] == "link" and os.path.islink(p) and os.readlink(p) == ent.get("prev_link"):
                pass                  # 앞선 롤백이 이미 되돌렸다(재실행)
            elif not (ent["prev"] in ("dir", "file") and not os.path.lexists(ent.get("moved_to", ""))):
                bad.append(rel)       # 전환 뒤 다른 것이 생겼다 — 덮지 않는다
                ok = False
                continue
        if ent["prev"] == "link":
            _symlink_replace(ent["prev_link"], p)
        elif ent["prev"] in ("dir", "file") and os.path.lexists(ent.get("moved_to", "")):
            os.rename(ent["moved_to"], p)
            st.setdefault("rb_log", []).append("quarantine:" + rel)
        for d in ent.get("dev", []) or []:
            if os.path.lexists(d["to"]) and os.path.isdir(p):
                os.rename(d["to"], os.path.join(p, d["name"]))
        if ent.get("carried") and os.path.isdir(p) and not os.path.islink(p):
            nb, cok = _repo_carry_back(c, t, rel, ai, ent)   # [C7] 격리 복귀 뒤 이어 옮김 복귀(순서 고정)
            st.setdefault("rb_log", []).append("carry:%s:%d" % (rel, nb))
            if not cok:           # [D-84] 이어 옮김 복귀가 덜 끝났다 — rolled_back_at 을 남기지 않아 재실행이 이어 간다
                bad.append("carry:%s(conflicts=%d%s)" % (rel, len(ent.get("carry_back_conflicts") or []),
                                                         ",ls-files" if ent.get("carry_back_error") else ""))
                ok = False
        ent["done"] = False
        tsave(c, t)
    if ok:
        st["rolled_back_at"] = now()
        st["finished_at"] = None
    tsave(c, t)
    print("ROLLBACK repo %s%s — 이어서 BR 커밋을 revert 한다" % ("OK" if ok else "FAIL", (" refused=%s" % ",".join(bad)) if bad else ""))
    return RC_OK if ok else RC_FAIL


# ───────────────────────── oio-rs 선택 링크(§16) ─────────────────────────
OIO_SEL_NAMES = {"python": "mcp.python.json", "rs": "mcp.rs.json"}
ROLLBACK_NOTIFY_MSG = ("ROLLBACK_NOTIFY 전환 창에 시작한 세션은 /mcp 재연결(또는 재시작)해야 파이썬 판으로 돌아온다 — "
                       "메인이 같은 프로젝트·다른 프로젝트 세션에 [작업종료][영향] 통지를 보낸다(새 세션은 곧바로 파이썬 판)")


def _oio_sel(c):
    return os.path.join(c.H, "state", "mcp.json")


def _oio_cfg(c, kind):
    return os.path.join(c.H, "config", OIO_SEL_NAMES[kind])


def _oio_cur_kind(c):
    p = _oio_sel(c)
    if not os.path.islink(p):
        return None
    tgt = os.readlink(p)
    for k, n in OIO_SEL_NAMES.items():
        if os.path.basename(tgt) == n:
            return k
    return "other"


def _oio_cfg_ok(path):
    d = jload(path, None)
    return isinstance(d, dict) and list((d.get("mcpServers") or {}).keys()) == ["oio"]


def _pin_sha(c):
    """판 트리 핀(<current>/mcp-servers/oio-rs/artifact.pin)의 sha256 값(없으면 None)."""
    txt = _read_opt(os.path.join(c.H, "current", "mcp-servers", "oio-rs", "artifact.pin")) or ""
    m = re.search(r"(?m)^sha256=([0-9a-f]{64})$", txt)
    return m.group(1) if m else None


def precanary_check(c, path):
    """[W2-1] 사전 카나리아 증거 검사 → 문제 목록(빈 목록이면 통과).

    증거 JSON 필드: result="PASS", tools_ok>=5, artifact_sha256=<64hex>, epoch=<생성 시각>.
    artifact_sha256 은 판 트리 핀과 같아야 하고, 산출물 <홈>/artifacts/oio-rs/<sha>/oio-rs 실파일 sha 도 같아야 한다.
    생성 뒤 HARNESS_TRANSITION_PRECANARY_MAX_AGE 초(기본 86400) 안이어야 한다.
    """
    probs = []
    d = jload(path, None) if path else None
    if not isinstance(d, dict):
        return ["사전 카나리아 증거 없음·파싱 실패: %s" % path]
    if d.get("result") != "PASS":
        probs.append("result=%s(PASS 아님)" % d.get("result"))
    try:
        if int(d.get("tools_ok") or 0) < 5:
            probs.append("tools_ok=%s(5 미만)" % d.get("tools_ok"))
    except (TypeError, ValueError):
        probs.append("tools_ok 숫자 아님")
    try:
        age = time.time() - float(d.get("epoch"))
        lim = float(os.environ.get("HARNESS_TRANSITION_PRECANARY_MAX_AGE", "86400"))
        if age < -60 or age > lim:
            probs.append("증거 시각이 허용 범위 밖(age=%ds, 상한 %ds)" % (int(age), int(lim)))
    except (TypeError, ValueError):
        probs.append("epoch 없음")
    asha = str(d.get("artifact_sha256") or "")
    pin = _pin_sha(c)
    if not re.fullmatch(r"[0-9a-f]{64}", asha):
        probs.append("artifact_sha256 형식 오류")
    elif not pin:
        probs.append("판 트리 핀(mcp-servers/oio-rs/artifact.pin) 없음")
    elif asha != pin:
        probs.append("증거 산출물 sha 가 핀과 다름")
    else:
        art = os.path.join(c.H, "artifacts", "oio-rs", pin, "oio-rs")
        if not os.path.isfile(art) or os.path.islink(art):
            probs.append("산출물 없음: %s" % art)
        elif sha256(art) != pin:
            probs.append("산출물 실파일 sha 가 핀과 다름")
    return probs


def _oio_switch(c, t, kind):
    sel = _oio_sel(c)
    touch(c, t, sel)
    _symlink_replace(_oio_cfg(c, kind), sel)
    return _oio_cur_kind(c) == kind


def step_oio_rs(c, a, t):
    """선택 링크 <홈>/state/mcp.json 을 mcp.rs.json 으로 원자 교체한다(새 세션부터 Rust 판).

    선행: 선택 링크가 있고(relink 가 python 으로 만든다) 두 설정이 서버 키 oio 하나이며, 사전 카나리아 증거가 통과해야 한다.
    --post-check 명령(여러 개)이 하나라도 실패하면 즉시 rollback(python) 하고 RC_FAIL 을 돌려준다(자동 롤백).
    """
    st = t["steps"].setdefault("oio-rs", {})
    sel = _oio_sel(c)
    cur = _oio_cur_kind(c)
    if cur is None:
        raise Refuse("선택 링크가 없다(relink 가 먼저 python 으로 만든다): %s" % sel, RC_PRE)
    for k in ("python", "rs"):
        if not _oio_cfg_ok(_oio_cfg(c, k)):
            raise Refuse("설정이 없거나 서버 키가 oio 하나가 아니다: %s" % _oio_cfg(c, k), RC_PRE)
    if cur == "rs" and st.get("finished_at") and not st.get("rolled_back_at"):
        print("APPLY oio-rs SKIP already selector=rs")
        return RC_OK
    pc = os.path.abspath(a.precanary) if getattr(a, "precanary", None) else \
        os.path.join(c.H, "state", "evidence", "oio_rs_precanary.json")
    probs = precanary_check(c, pc)
    if probs:
        for p in probs:
            print("PRECANARY PROBLEM %s" % p)
        print("APPLY oio-rs REFUSE PRECANARY_REQUIRED 사전 카나리아 증거가 없거나 불충분하다(선택 링크 무변경): %s" % pc)
        st.update({"refused_at": now(), "refuse": "precanary: " + "; ".join(probs)})
        tsave(c, t)
        return RC_REFUSE
    prev = os.readlink(sel)
    st.clear()
    st.update({"started_at": now(), "prev": prev, "precanary": pc, "precanary_sha256": sha256(pc)})
    tsave(c, t)
    fault("oio_rs_before_switch")
    if not _oio_switch(c, t, "rs"):
        st.update({"failed_at": now(), "fail": "교체 뒤 선택 링크가 rs 가 아님"})
        tsave(c, t)
        print("APPLY oio-rs FAIL 교체 확인 실패")
        return RC_FAIL
    st["switched_at"] = now()
    tsave(c, t)
    print("APPLY oio-rs SWITCHED selector=rs (새 세션부터 Rust 판, 떠 있는 세션은 /mcp 재연결 전까지 파이썬 판)")
    tmo = int(getattr(a, "post_check_timeout", None) or 900)
    for cmd in getattr(a, "post_check", None) or []:
        rc, out = run(["bash", "-c", cmd], env=dict(os.environ), timeout=tmo)
        for l in out.splitlines()[-5:]:
            print("POST_CHECK | %s" % l)
        if rc != 0:
            print("APPLY oio-rs POST_CHECK_FAIL rc=%d cmd=%s — 자동 롤백" % (rc, cmd))
            t2 = tload(c)
            st2 = t2["steps"].setdefault("oio-rs", {})
            st2.update({"post_check_failed_at": now(), "post_check_rc": rc, "post_check_cmd": cmd})
            tsave(c, t2)
            rrc = rb_oio_rs(c, t2, auto=True)
            print("AUTO_ROLLBACK %s selector=%s" % ("OK" if rrc == RC_OK else "FAIL", _oio_cur_kind(c)))
            return RC_FAIL
    st["finished_at"] = now()
    tsave(c, t)
    print("APPLY oio-rs OK selector=rs")
    return RC_OK


def rb_oio_rs(c, t, auto=False):
    st = t["steps"].setdefault("oio-rs", {})
    sel = _oio_sel(c)
    if _oio_cur_kind(c) is None:
        print("ROLLBACK oio-rs SKIP 선택 링크 없음")
        return RC_OK
    if not _oio_cfg_ok(_oio_cfg(c, "python")):
        print("ROLLBACK oio-rs FAIL 파이썬 설정 없음: %s" % _oio_cfg(c, "python"))
        return RC_FAIL
    ok = _oio_switch(c, t, "python")
    st["rolled_back_at"] = now() if ok else None
    st["auto_rollback"] = bool(auto)
    if ok:
        st["finished_at"] = None
    tsave(c, t)
    print("ROLLBACK oio-rs %s selector=%s%s" % ("OK" if ok else "FAIL", _oio_cur_kind(c), " (auto)" if auto else ""))
    print(ROLLBACK_NOTIFY_MSG)
    print("USER_ROLLBACK ln -sfn %s %s.tmp && mv -Tf %s.tmp %s" % (_oio_cfg(c, "python"), sel, sel, sel))
    return RC_OK if ok else RC_FAIL


# ───────────────────────── rollback ─────────────────────────
def rb_settings(c, t):
    st = t["steps"].get("settings") or {}
    cm = os.path.join(c.H, "state", "cutover")
    if os.path.lexists(cm):          # 전환 표식을 먼저 지운다(렌더·ensure_link 가 곧바로 legacy)
        touch(c, t, cm)
        os.unlink(cm)
    t["cutover_at"] = None
    tsave(c, t)
    bk = st.get("backup")
    if not bk or not os.path.isfile(bk):
        print("ROLLBACK settings MARKER_ONLY 사본 기록 없음(표식만 지움)")
        st["rolled_back_at"] = now()
        tsave(c, t)
        return RC_OK if not st.get("started_at") else RC_FAIL
    tgt = st.get("target") or _target(c.settings)
    touch(c, t, c.settings)
    touch(c, t, tgt)
    fault("settings_rollback_after_marker")
    wbytes(tgt, rbytes(bk), os.stat(tgt).st_mode & 0o777 if os.path.exists(tgt) else 0o600)
    ok = sha256(tgt) == sha256(bk)
    st["rolled_back_at"] = now()
    st["finished_at"] = None
    tsave(c, t)
    print("ROLLBACK settings %s bytes=%s" % ("OK" if ok else "FAIL", "same" if ok else "diff"))
    return RC_OK if ok else RC_FAIL


def rb_pointers(c, t):
    st = t["steps"].get("pointers") or {}
    prev = st.get("prev") or {}
    for p in _ptr_paths(c):
        touch(c, t, p)
        v = prev.get(p)
        if v is None:
            if os.path.lexists(p):
                os.unlink(p)
        else:
            wbytes(p, v.encode("utf-8"), 0o644)
    st["rolled_back_at"] = now()
    st["finished_at"] = None
    tsave(c, t)
    print("ROLLBACK pointers OK")
    return RC_OK


def rb_agents(c, t):
    st = t["steps"].get("agents") or {}
    p = _agents_path(c)
    touch(c, t, p)
    prev = st.get("prev")
    if os.path.islink(p) and os.readlink(p) == os.path.join(c.H, "agents"):
        if prev:
            _symlink_replace(prev, p)
        else:
            os.unlink(p)
    st["rolled_back_at"] = now()
    st["finished_at"] = None
    tsave(c, t)
    print("ROLLBACK agents OK prev=%s" % prev)
    return RC_OK


def rb_path(c, t):
    st = t["steps"].get("path") or {}
    p = _bashrc(c)
    touch(c, t, p)
    text = _read_opt(p)
    if text is not None and BLOCK_BEGIN in text:
        out, skip = [], False
        for l in text.split("\n"):
            if l == BLOCK_BEGIN:
                skip = True
                continue
            if skip and l == BLOCK_END:
                skip = False
                continue
            if not skip:
                out.append(l)
        new = "\n".join(out)
        if st.get("prev_exists") is False and not new.strip():
            os.unlink(p)
        else:
            wbytes(p, new.encode("utf-8"), os.stat(p).st_mode & 0o777)
    same = None
    if st.get("prev_sha256") and os.path.isfile(p):
        same = sha256(p) == st["prev_sha256"]
    st["rolled_back_at"] = now()
    st["finished_at"] = None
    tsave(c, t)
    print("ROLLBACK path OK bytes=%s" % {True: "same", False: "diff", None: "-"}[same])
    return RC_OK


def rb_deploy(c, t):
    if os.path.lexists(os.path.join(c.H, "state", "cutover")):
        raise Refuse("전환 표식이 남아 있다 — rollback --step settings 를 먼저 한다")
    st = t["steps"].get("deploy") or {}
    prev = _read_opt(os.path.join(c.H, "state", "deploy", "previous"))
    touch(c, t, os.path.join(c.H, "active"))
    cmd = [sys.executable, "-B", UPDATER, "rollback", "--home", c.H]
    if not (prev and prev.strip()):
        cmd.append("--undeploy")
    rc, out = run(cmd, env=c.env(), timeout=120)
    for l in out.splitlines():
        if l.startswith(("ROLLBACK", "UNDEPLOY")):
            print(l)
    st["rolled_back_at"] = now() if rc == 0 else None
    st["rollback_rc"] = rc
    st["rollback_kind"] = "undeploy" if "--undeploy" in cmd else "previous"
    if rc == 0:
        st["finished_at"] = None
    tsave(c, t)
    print("ROLLBACK deploy %s rc=%d kind=%s" % ("OK" if rc == 0 else "FAIL", rc, st["rollback_kind"]))
    return RC_OK if rc == 0 else RC_FAIL


# ───────────────────────── compat(C9 B14 — ~/.claude 링크층 1단 교체) ─────────────────────────
COMPAT_NAMES = ("hooks", "lib", "scripts", "config")


def _compat_targets(c):
    return [(n, os.path.join(c.U, ".claude", n), os.path.join(c.H, n)) for n in COMPAT_NAMES]


def _old_sessions_legacy(c, cfg_dirs):
    """설정 폴더 hooks 가 하네스 홈 밖으로 풀리는 세션 수(audit --old-sessions 의 legacy 와 같은 기준)."""
    n = 0
    for cfg in cfg_dirs:
        hk = os.path.join(cfg, "hooks")
        if os.path.lexists(hk) and not _inside(hk, c.H):
            n += 1
    return n


def _compat_hook_files(c):
    """settings hook 명령이 쓰는 <사용자 홈>/.claude/{hooks,lib,scripts,config}/… 경로 중 지금 파일로 풀리는 것(herdr 포함)."""
    base = os.path.join(c.U, ".claude") + os.sep
    pat = re.compile(re.escape(base) + r"(?:%s)/[^\s'\";|&]+" % "|".join(COMPAT_NAMES))
    out = set()
    for x in hook_cmds(jload(c.settings, {}) or {}):
        for q in pat.findall(x):
            if os.path.isfile(q):
                out.add(q)
    return sorted(out)


def step_compat(c, a, t):
    st = t["steps"].setdefault("compat", {})
    tg = _compat_targets(c)
    for _n, p, _w in tg:
        touch(c, t, p)
    todo = [(n, p, w) for n, p, w in tg if not (os.path.islink(p) and os.readlink(p) == w)]
    if not todo:
        st.setdefault("started_at", now())
        st["finished_at"] = st.get("finished_at") or now()
        st.pop("rolled_back_at", None)
        tsave(c, t)
        print("APPLY compat SKIP already")
        return RC_OK
    for n, p, w in todo:
        if not os.path.exists(w):
            raise Refuse("%s 가 없다(배포 판 확인)" % w, RC_PRE)
        if os.path.lexists(p) and not os.path.islink(p):
            raise Refuse("%s 가 실폴더다(링크만 바꾼다): %s" % (n, p))
    cfgs = list(_claude_cfgs()) if c.live else list(getattr(a, "config_dir", None) or [])
    legacy = _old_sessions_legacy(c, cfgs)
    if legacy:
        raise Refuse("OLD_SESSIONS legacy=%d — 하네스 홈 밖 hooks 로 기동한 세션이 있다(재시작 뒤 재실행)" % legacy, RC_WAIT)
    files_before = _compat_hook_files(c)
    ts = _dt.datetime.now().strftime("%Y%m%dT%H%M%S") + "-%d" % os.getpid()
    snap = os.path.join(c.H, "state", "transition", "compat-%s.json" % ts)
    before = {p: (os.readlink(p) if os.path.islink(p) else None) for _n, p, _w in tg}
    st.clear()
    st.update({"started_at": now(), "prev": before, "snapshot": snap, "old_sessions_legacy": legacy,
               "old_sessions_total": len(cfgs), "hook_files": files_before})
    tsave(c, t)
    jsave(snap, {"at": now(), "home": c.H, "user_home": c.U, "live": bool(c.live), "before": before,
                 "want": {p: w for _n, p, w in tg}, "old_sessions_legacy": legacy, "hook_files": files_before})
    done = []
    try:
        for n, p, w in todo:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            _symlink_replace(w, p)
            done.append(p)
            fault("compat_mid")
    finally:
        tsave(c, t)
    lost = [q for q in files_before if not os.path.isfile(q)]
    if lost:
        for p in done:          # 바꾼 것만 되돌린다
            prev = before.get(p)
            if prev:
                _symlink_replace(prev, p)
            elif os.path.islink(p):
                os.unlink(p)
        st["failed_at"] = now()
        st["lost"] = lost
        tsave(c, t)
        print("APPLY compat FAIL 교체 뒤 hook 파일이 풀리지 않아 되돌렸다: %s" % " ".join(lost[:5]))
        return RC_FAIL
    after = {p: os.readlink(p) for _n, p, _w in tg}
    st["after"] = after
    st["finished_at"] = now()
    st.pop("rolled_back_at", None)
    tsave(c, t)
    snapd = jload(snap, {}) or {}
    snapd.update({"after": after, "finished_at": st["finished_at"]})
    jsave(snap, snapd)
    print("APPLY compat OK changed=%d legacy=%d hook_files=%d snapshot=%s" % (len(done), legacy, len(files_before), snap))
    return RC_OK


def rb_compat(c, t):
    st = t["steps"].get("compat") or {}
    prev = st.get("prev")
    if prev is None and st.get("snapshot"):
        prev = (jload(st["snapshot"], {}) or {}).get("before")
    if prev is None:
        raise Refuse("compat 스냅샷이 없다(apply --step compat 기록 없음)", RC_PRE)
    want = {p: w for _n, p, w in _compat_targets(c)}
    restored, conflict = [], []
    for p, v in sorted(prev.items()):
        touch(c, t, p)
        cur = os.readlink(p) if os.path.islink(p) else None
        if cur == v:
            continue
        if cur != want.get(p):
            conflict.append(p)
            continue
        if v:
            _symlink_replace(v, p)
        else:
            os.unlink(p)
        restored.append(p)
    st["rolled_back_at"] = now()
    st["finished_at"] = None
    st["rollback_conflict"] = conflict
    tsave(c, t)
    print("ROLLBACK compat %s restored=%d conflict=%d" % ("OK" if not conflict else "PARTIAL", len(restored), len(conflict)))
    return RC_OK if not conflict else RC_FAIL


ROLLBACK = {"settings": rb_settings, "pointers": rb_pointers, "agents": rb_agents, "path": rb_path,
            "deploy": rb_deploy, "tmux": rb_tmux, "oio-rs": rb_oio_rs, "repo": rb_repo, "compat": rb_compat}
APPLY = {"deploy": step_deploy, "settings": step_settings, "pointers": step_pointers, "agents": step_agents,
         "path": step_path, "redeploy": step_redeploy, "tmux": step_tmux, "oio-rs": step_oio_rs, "repo": step_repo,
         "compat": step_compat}


# ───────────────────────── verify ─────────────────────────
def exec_bit_check(c, rel_dir=None):
    """활성 판(또는 rel_dir 판)의 직접 실행 대상 중 실행 비트가 없는 파일(판정 규칙은 exec_bit_scan 한 곳)."""
    import importlib.util
    mp = os.path.join(HERE, "exec_bit_scan.py")
    root = rel_dir or os.path.join(c.H, "active")
    res = {"at": now(), "release": root, "count": None, "sites": None, "missing": []}
    try:
        spec = importlib.util.spec_from_file_location("exec_bit_scan", mp)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        plug, bdir = os.path.join(root, "plugins", "harness"), os.path.join(root, "bin")
        if not os.path.isdir(plug):
            raise FileNotFoundError(plug)
        allp = mod.sites(plug, bdir)
        miss = [(p, w) for p, w in sorted(allp.items()) if not mod.stat_mode(p)]
        res.update(count=len(miss), sites=len(allp),
                   missing=[{"path": os.path.relpath(p, root), "why": " | ".join(w[:2])} for p, w in miss])
    except Exception as e:  # 판정 불가는 통과가 아니다 — count None 으로 남겨 verify 를 실패시킨다
        res["error"] = "%s: %s" % (type(e).__name__, e)
    return res


def cmd_verify(c, a):
    _need_ks(c)
    os.makedirs(c.ev, exist_ok=True)
    rc_all = RC_OK
    if not _REPO_FOUND:
        # [C7 BR-fixup3, D-71] 재생·탐침 시험은 AI 저장소에만 있다 — 없는 경로 실행 오류 대신 원인을 적는다(rc 는 아래에서 예전처럼 실패)
        print("VERIFY REPO_NOT_FOUND 이 실행기 위치(%s)에서 위로 .git+tests/harness_canon 저장소를 찾지 못했다 — "
              "AI 원본 저장소의 src/plugins/harness/scripts/harness_transition.py 로 실행하라" % HERE)
    if not getattr(a, "skip_replay", False):
        fd, co = tempfile.mkstemp(prefix="c4tr_cases_", suffix=".json")
        os.close(fd)
        try:
            rc, out = run([sys.executable, "-B", SHADOW, "--release-tree", os.path.join(c.H, "hooks"),
                           "--source-hooks", _ai_hooks_src(c), "--case-out", co],
                          env=dict(os.environ), timeout=900)
            sm = re.findall(r"^SAMPLES (\d+)", out, re.M)
            mm = re.findall(r"^MISMATCH (\d+)", out, re.M)
            cases = jload(co, {}) or {}
        finally:
            os.unlink(co)
        sl = {"home": c.H, "samples": int(sm[-1]) if sm else 0, "mismatch": int(mm[-1]) if mm else -1,
              "rc": rc, "release": active_release(c)[0], "cases": cases, "at": now(), "epoch": time.time(),
              "tail": out.splitlines()[-8:]}
        jsave(os.path.join(c.ev, "shadow_live.json"), sl)
        print("VERIFY replay rc=%d samples=%s mismatch=%s cases=%s" % (rc, sl["samples"], sl["mismatch"],
                                                                     ",".join(sorted(cases))))
        if rc != 0 or sl["mismatch"] != 0:
            rc_all = RC_FAIL
    else:
        print("VERIFY replay SKIPPED")
    rc, out = run([sys.executable, "-B", PROBE, "--session", c.ks, "--user-home", c.U, "--harness-home", c.H,
                   "--ai-root", c.ai, "--out", os.path.join(c.ev, "resume_probe.json")], env=dict(os.environ),
                  timeout=60)
    print("VERIFY resume_probe rc=%d %s" % (rc, (out.strip().splitlines() or [""])[-1]))
    if rc != 0:
        rc_all = RC_FAIL
    pa = preserve_snapshot(c)
    pf = os.path.join(c.ev, "preserve_after.json")
    if os.path.exists(pf):
        pf = os.path.join(c.ev, "preserve_after_%s.json" % _dt.datetime.now().strftime("%Y%m%dT%H%M%S"))
    pb = jload(os.path.join(c.ev, "preserve_before.json"), {}) or {}
    verdict, detail = preserve_verdict(c, pb, pa)
    pa["verdict"], pa["diff"] = verdict, detail
    jsave(pf, pa)
    if verdict == "live_self_write":
        print("VERIFY preserve live_self_write ks_alive=1 changed=%d added=%d removed=%d file=%s" % (
            len(detail["changed"]), len(detail["added"]), len(detail["removed"]), pf))
    else:
        print("VERIFY preserve %s file=%s" % (verdict, pf))
    if verdict == "DIFF":
        print("VERIFY preserve DIFF ks_alive=%s changed=%d added=%d removed=%d lost_core=%s" % (
            int(bool(detail.get("ks_alive"))), len(detail["changed"]), len(detail["added"]), len(detail["removed"]),
            ",".join(detail.get("lost_core") or []) or "-"))
        rc_all = RC_FAIL
    # [C7 D-77] 판 트리에서 인터프리터 없이 직접 실행되는 파일의 실행 비트(git 100644 → 판 -r--r--r-- 로 126 실패)
    eb = exec_bit_check(c)
    jsave(os.path.join(c.ev, "exec_bit.json"), eb)
    for m in eb.get("missing", [])[:20]:
        print("VERIFY exec_bit MISS %s %s" % (m["path"], m["why"]))
    print("VERIFY exec_bit missing=%s sites=%s" % (eb.get("count", "UNKNOWN"), eb.get("sites", "UNKNOWN")))
    if eb.get("count") != 0:
        rc_all = RC_FAIL
    sw = {"at": now(), "dir": os.path.join(c.ai, ".claude", "hooks"), "switches": ai_switches(c)}
    jsave(os.path.join(c.ev, "switches_after.json"), sw)
    sb = (jload(os.path.join(c.ev, "switches_before.json"), {}) or {}).get("switches")
    print("VERIFY switches %s" % ("same" if sb == sw["switches"] else "DIFF"))
    if sb != sw["switches"]:
        rc_all = RC_FAIL
    print("VERIFY %s render=%s" % ("OK" if rc_all == 0 else "FAIL", render_mode(c)))
    return rc_all


# ───────────────────────── audit ─────────────────────────
def _claude_cfgs():
    """같은 uid 의 claude 프로세스 설정 폴더(읽기 전용, /proc environ)."""
    out, uid = {}, os.getuid()
    for n in os.listdir("/proc"):
        if not n.isdigit():
            continue
        d = "/proc/" + n
        try:
            if os.stat(d).st_uid != uid:
                continue
            with open(d + "/comm", encoding="utf-8", errors="replace") as f:
                comm = f.read().strip()
            with open(d + "/cmdline", "rb") as f:
                a0 = os.path.basename(f.read().split(b"\0")[0].decode("utf-8", "replace"))
            if comm != "claude" and a0 != "claude":
                continue
            with open(d + "/environ", "rb") as f:
                env = dict(x.split(b"=", 1) for x in f.read().split(b"\0") if b"=" in x)
        except (OSError, ValueError):
            continue
        cfg = (env.get(b"CLAUDE_CONFIG_DIR") or b"").decode("utf-8", "replace") or \
            os.path.join((env.get(b"HOME") or real_home().encode()).decode("utf-8", "replace"), ".claude")
        out.setdefault(cfg, []).append(int(n))
    return out


def _mask_cfg(cfg):
    """/tmp/cc-<ID> 의 ID 를 가린다(타 세션 식별자 노출 금지, 불변식 (c))."""
    return re.sub(r"^/tmp/cc-[^/]+", "/tmp/cc-<가림>", cfg)


def audit_old_sessions(c, a):
    cfgs = {d: [] for d in a.config_dir} if a.config_dir else _claude_cfgs()
    rows, cnt = [], {"legacy": 0, "release": 0, "unknown": 0}
    for cfg, pids in sorted(cfgs.items()):
        hk = os.path.join(cfg, "hooks")
        if os.path.lexists(hk):
            mode = "release" if _inside(hk, c.H) else "legacy"
        else:
            mode = "unknown"
        cnt[mode] += 1
        rows.append({"config_dir": cfg, "pids": pids, "hooks": os.path.realpath(hk) if os.path.lexists(hk) else None,
                     "mode": mode})
        # [검토 W-9] 표준 출력에는 타 세션 설정 폴더 꼬리·pid 를 싣지 않는다(상세는 --out 0600 에만)
        print("SESSION mode=%s cfg=%s pids=%d" % (mode, _mask_cfg(cfg), len(pids)))
    res = {"at": now(), "home": c.H, "total": len(rows), "counts": cnt, "rows": rows}
    if a.out:
        jsave(a.out, res)
        os.chmod(a.out, 0o600)
    print("OLD_SESSIONS total=%d legacy=%d release=%d unknown=%d" % (len(rows), cnt["legacy"], cnt["release"],
                                                                     cnt["unknown"]))
    return RC_OK


def _log_ts(line):
    m = TS_RE.search(line[:40])
    if not m:
        return None
    try:
        return _dt.datetime.fromisoformat("%sT%s" % m.groups()).timestamp()
    except ValueError:
        return None


def audit_hook_errors(c, a):
    if not a.since:
        raise Refuse("--hook-errors 는 --since 가 필요하다", RC_PRE)
    t0 = _ep(a.since)
    t1 = t0 + int(a.window)
    if time.time() < t1:
        print("HOOK_ERRORS WAIT 관측 창이 아직 끝나지 않았다(남은 %d초)" % int(t1 - time.time()))
        return RC_WAIT
    logs = list(a.log or [])
    if not logs:
        for base in (os.path.join(c.H, "logs"), os.path.join(c.ai, ".claude", "hooks", "logs")):
            for r, ds, fs in os.walk(base):
                logs += [os.path.join(r, f) for f in fs if f.endswith(".log")]
    rows, scanned = [], 0
    for p in logs:
        try:
            if os.path.getmtime(p) < t0:
                continue
            with open(p, encoding="utf-8", errors="replace") as f:
                scanned += 1
                for line in f:
                    ts = _log_ts(line)
                    if ts is None or ts < t0 or ts > t1:
                        continue
                    if ERR_RE.search(line):
                        rows.append({"file": p, "line": line.rstrip()[:300]})
        except OSError:
            continue
    static = []
    s = jload(c.settings, {}) or {}
    for x in hook_cmds(s):
        for q in re.findall(re.escape(c.H) + r"/[^\s'\";|&]+", x):
            if not os.path.exists(q):
                static.append(q)
    res = {"since": a.since, "window_sec": int(a.window), "errors": len(rows) + len(static), "log_errors": rows[:200],
           "static_missing": static[:50], "files_scanned": scanned, "at": now()}
    if a.out:
        jsave(a.out, res)
    print("HOOK_ERRORS errors=%d log=%d static=%d scanned=%d window=%d" % (res["errors"], len(rows), len(static),
                                                                          scanned, int(a.window)))
    return RC_OK if res["errors"] == 0 else RC_FAIL


def audit_links(c, a):
    tool = os.path.join(HERE, "harness_canon_audit.py")
    rc, out = run([sys.executable, "-B", tool, "--links"] + list(a.rest or []), env=dict(os.environ), timeout=300)
    sys.stdout.write(out)
    return rc


def cmd_audit(c, a):
    if a.old_sessions:
        return audit_old_sessions(c, a)
    if a.hook_errors:
        return audit_hook_errors(c, a)
    if a.links:
        return audit_links(c, a)
    raise Refuse("audit 는 --old-sessions·--hook-errors·--links 중 하나가 필요하다", RC_PRE)


def cmd_status(c, a):
    t = tload(c)
    rel, commit = active_release(c)
    st = {k: {x: v.get(x) for x in ("started_at", "verified_at", "finished_at", "rolled_back_at") if v.get(x)}
          for k, v in t["steps"].items()}
    print(json.dumps({"home": c.H, "user_home": c.U, "live": bool(c.live), "active": rel,
                      "commit": (commit or "")[:12] or None, "cutover": os.path.isfile(os.path.join(c.H, "state", "cutover")),
                      "render": render_mode(c), "cutover_at": t.get("cutover_at"), "steps": st,
                      "redeploys": len(t["redeploys"]), "touched": len(t["touched"])}, ensure_ascii=False))
    print("STATUS render=%s active=%s" % (render_mode(c), rel or "-"))
    return RC_OK


# ───────────────────────── rehearse-e2e ─────────────────────────
def cmd_rehearse(a):
    rh = real_home()
    X = os.path.abspath(a.home)
    if _inside(X, os.path.join(rh, ".harness")) or os.path.realpath(X) == os.path.realpath(rh):
        print("REFUSE real_home 실증 홈이 실홈이다")
        return RC_REFUSE
    U = os.path.join(X, "userhome")
    H = os.path.join(U, ".harness")
    if os.path.lexists(H):
        print("REFUSE 실증 홈이 이미 있다(첫 배포 실증은 빈 홈에서만): %s" % H)
        return RC_REFUSE
    ev = os.path.abspath(a.ev) if a.ev else X
    ns = argparse.Namespace(live=False, home=H, user_home=U, ai_root=a.ai_root, ev=os.path.join(X, "ev"),
                            keep_session=None, settings=None, ref=a.ref, no_verify=True)
    c = make_ctx(ns)   # [otest T-2] 거부 판정을 사본 만들기 전에 한다(거부면 아무것도 만들지 않는다)
    # [검토 W-2] 실홈 사본(.bashrc·settings)은 남이 못 읽게 0700 폴더·0600 파일로 두고 실증이 끝나면 지운다(증거는 sha 만)
    x_new = not os.path.exists(X)
    os.makedirs(os.path.join(U, ".claude"), mode=0o700, exist_ok=True)
    for d in ([X] if x_new else []) + [U, os.path.join(U, ".claude")]:
        os.chmod(d, 0o700)
    copies = []

    def _priv_copy(src, dst):
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o600)
        copies.append(dst)
    try:
        ss = a.settings_src or os.path.join(rh, ".claude", "settings.json")
        _priv_copy(ss, os.path.join(U, ".claude", "settings.json"))
        br = a.bashrc_src or os.path.join(rh, ".bashrc")
        if os.path.isfile(br):
            _priv_copy(br, os.path.join(U, ".bashrc"))
        ns.hooks_prep = rehearse_prep_hooks(c, U)
        return _rehearse_body(a, X, U, H, c, ns, ev, copies)
    finally:
        # [otest T-2] 어떤 경로로 끝나든(거부·예외 포함) 실홈 사본을 남기지 않는다
        for p in copies:
            if os.path.lexists(p):
                os.unlink(p)
        hp = getattr(ns, "hooks_prep", None)
        if hp and os.path.islink(hp):      # [otest T-5] 실증 홈 안 hooks 링크도 정리(링크만 지운다, 대상은 건드리지 않음)
            os.unlink(hp)


def rehearse_prep_hooks(c, U):
    """[otest T-5] 실증 사용자 홈의 .claude/hooks 를 AI 원본(배포 원본 저장소) hooks 로 링크한다.

    배포기 고정 시험(test_gp_gate 등)은 $HOME/.claude/hooks/write_guard.sh 를 읽는데, 실증은 HOME=<실증 userhome> 으로
    배포기를 띄우므로 그 파일이 없어 ABORT → DEPLOY HOLD 가 된다. 실홈 live hooks 가 아니라 실증 대상 소스(c.ai)를 가리키게
    하고, 링크는 실증 홈 안에만 만든다(이미 있으면 건드리지 않는다). 반환: 만든 링크 경로(없으면 None).
    """
    src = _ai_hooks_src(c)
    dst = os.path.join(U, ".claude", "hooks")
    if not _inside_abs(dst, U) or os.path.lexists(dst) or not os.path.isdir(src):
        return None
    os.makedirs(os.path.dirname(dst), mode=0o700, exist_ok=True)
    os.symlink(src, dst)
    return dst


def _rehearse_body(a, X, U, H, c, ns, ev, copies):
    """rehearse-e2e 본체 — 첫 배포 → 전 단계 → 역순 롤백, rollback_e2e.json 기록(사본 정리는 호출자 finally)."""
    res = {"home": X, "harness_home": H, "user_home": U, "ref": git_rev(c.ai, a.ref), "started_at": now(),
           "applied": [], "rolled_back": [], "first_deploy": True,
           "hooks_prep": getattr(ns, "hooks_prep", None)}
    res["settings_sha_before"] = sha256(c.settings)
    rc = RC_OK
    t = tload(c)
    try:
        with Lock(c):
            for s in STEPS:
                t = tload(c)
                r = APPLY[s](c, ns, t)
                if s == "deploy":
                    d = tload(c)["steps"].get("deploy") or {}
                    res.update({"deploy_rc": d.get("rc"), "protected_gate": d.get("protected_gate"),
                                "release": d.get("release"), "first_deploy": bool(d.get("first_deploy"))})
                if r != RC_OK:
                    res["fail_step"] = s
                    rc = RC_FAIL
                    break
                res["applied"].append(s)
            res["render_applied"] = render_mode(c)
            for s in reversed(res["applied"]):
                t = tload(c)
                r = ROLLBACK[s](c, t)
                if r != RC_OK:
                    res["rollback_fail_step"] = s
                    rc = RC_FAIL
                    break
                res["rolled_back"].append(s)
    except Refuse as e:
        res["refuse"] = str(e)
        rc = e.rc
    res["settings_sha_after"] = sha256(c.settings)
    res["active_after"] = os.path.lexists(os.path.join(H, "active"))
    res["cutover_after"] = os.path.lexists(os.path.join(H, "state", "cutover"))
    res["render_after"] = render_mode(c)
    res["agents_after"] = os.path.lexists(os.path.join(U, ".claude", "agents"))
    res["copies_removed"] = []
    for p in copies:
        try:
            os.unlink(p)
            res["copies_removed"].append(os.path.relpath(p, X))
        except OSError:
            pass
    res["finished_at"] = now()
    res["rc"] = rc
    os.makedirs(ev, exist_ok=True)
    jsave(os.path.join(ev, "rollback_e2e.json"), res)
    ok = (rc == 0 and res["settings_sha_before"] == res["settings_sha_after"] and not res["active_after"]
          and not res["cutover_after"] and res["render_after"] == "legacy")
    print("REHEARSE %s applied=%s rolled_back=%s gate=%s out=%s" % (
        "OK" if ok else "FAIL", ",".join(res["applied"]), ",".join(res["rolled_back"]), res.get("protected_gate"),
        os.path.join(ev, "rollback_e2e.json")))
    return RC_OK if ok else RC_FAIL


# ───────────────────────── CLI ─────────────────────────
def _common(p):
    p.add_argument("--live", action="store_true", help="실홈 대상(명시 때만)")
    p.add_argument("--home", help="임시 하네스 홈(실홈 .harness 거부)")
    p.add_argument("--user-home", help="임시 사용자 홈(생략 시 --home 의 부모)")
    p.add_argument("--ai-root", help="AI 원본 저장소(생략 시 포인터·해석 모듈)")
    p.add_argument("--ev", help="증거 폴더(생략 시 <홈>/state/evidence)")
    p.add_argument("--settings", help="대상 settings(생략 시 <사용자 홈>/.claude/settings.json)")
    p.add_argument("--keep-session", help="보존 대상 세션 UUID(preflight·verify 필수, 생략 시 환경변수 C4_SESSION)")


def build_parser():
    ap = argparse.ArgumentParser(description="하네스 정본 전환 실행기 — preflight·apply·verify·rollback·audit·status·"
                                             "rehearse-e2e")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preflight", help="사전 점검·사전 해시·스위치 목록")
    _common(p)
    p.add_argument("--ref")
    p = sub.add_parser("apply", help="단계 적용")
    _common(p)
    p.add_argument("--step", required=True, choices=sorted(APPLY))
    p.add_argument("--ref")
    p.add_argument("--no-verify", action="store_true", help="redeploy 뒤 verify 생략(시험용)")
    p.add_argument("--skip-replay", action="store_true", help="verify 의 판 트리 재생 생략(시험용)")
    p.add_argument("--precanary", help="oio-rs 사전 카나리아 증거 JSON(생략 시 <홈>/state/evidence/oio_rs_precanary.json)")
    p.add_argument("--post-check", action="append", help="oio-rs 전환 뒤 실행할 확인 명령(실패하면 자동 롤백, 여러 번 가능)")
    p.add_argument("--post-check-timeout", type=int, default=900, help="--post-check 명령 하나의 제한 초")
    p.add_argument("--test-timeout", type=int, default=None,
                   help="deploy·redeploy: 배포기 보호 파일 고정 시험 1건 제한 초(생략 시 배포기 기본 900)")
    p.add_argument("--case-timeout", type=int, default=None,
                   help="deploy·redeploy: 고정 시험 사례별 제한 초 GP_CASE_TIMEOUT(5~600, 생략 시 시험 기본 60)")
    p.add_argument("--config-dir", action="append",
                   help="compat: 비live 때 OLD_SESSIONS 를 셀 설정 폴더(시험용, live 는 /proc 의 claude 를 본다)")
    p = sub.add_parser("verify", help="재생·탐침·보존·스위치 사후 기록")
    _common(p)
    p.add_argument("--skip-replay", action="store_true")
    p = sub.add_parser("rollback", help="단계 롤백")
    _common(p)
    p.add_argument("--step", required=True, choices=sorted(ROLLBACK))
    p = sub.add_parser("audit", help="옛 세션·hook 오류·링크 측정")
    _common(p)
    p.add_argument("--old-sessions", action="store_true")
    p.add_argument("--config-dir", action="append", help="--old-sessions 대상 설정 폴더(생략 시 /proc 의 claude)")
    p.add_argument("--hook-errors", action="store_true")
    p.add_argument("--since")
    p.add_argument("--window", type=int, default=600)
    p.add_argument("--log", action="append")
    p.add_argument("--links", action="store_true")
    p.add_argument("--out")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    p = sub.add_parser("status", help="전환 상태 요약")
    _common(p)
    p = sub.add_parser("rehearse-e2e", help="임시 홈 첫 배포 → 전 단계 → 역순 롤백 실증")
    p.add_argument("--home", required=True)
    p.add_argument("--ref", required=True)
    p.add_argument("--ai-root")
    p.add_argument("--ev")
    p.add_argument("--settings-src")
    p.add_argument("--bashrc-src")
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        if a.cmd == "rehearse-e2e":
            return cmd_rehearse(a)
        c = make_ctx(a)
        if a.cmd == "preflight":
            return cmd_preflight(c, a)
        if a.cmd == "status":
            return cmd_status(c, a)
        if a.cmd == "audit":
            return cmd_audit(c, a)
        with Lock(c):
            if a.cmd == "verify":
                return cmd_verify(c, a)
            t = tload(c)
            if a.cmd == "apply":
                return APPLY[a.step](c, a, t)
            if a.cmd == "rollback":
                t["history"].append({"ts": now(), "action": "rollback", "step": a.step})
                tsave(c, t)
                return ROLLBACK[a.step](c, t)
    except Refuse as e:
        print("REFUSE %s" % e)
        return e.rc
    return RC_FAIL


if __name__ == "__main__":
    sys.exit(main())
