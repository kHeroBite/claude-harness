# 하네스 임시 파일을 판정·승격·정리하는 단일 스크립트(dry-run 기본)
"""하네스 임시 파일 정리 + 영속 보관 승격.

범위(--scope)
  self      자기 세션(--uuid) — 재사용 산출물 승격(--promote) 후 임시 파일 정리(work/ 통째·중괄호 리터럴 빈 폴더 포함)
  sessions  죽은 세션(등록부 pid 생존 집합에 없음 + 트리 mtime --days 이상) 의 허용 목록 하위 항목
  repo      --project 저장소의 untracked 임시물(__pycache__, .claude/tmp_*, 선택: hooks/candidates)
  tmp       --tmp-dir 직속 하네스 산출물(pload_out*.txt, hook_tb.*) 7일 초과분
  emulator  Android 에뮬레이터 AVD 의 snapshots/ 하위 항목·quickboot saveOnExit=true 점검.
            삭제·보정은 AVD 폴더에 .harness_owned 표식이 있고 AVD 홈이 --avd-home·ANDROID_AVD_HOME·
            INFRA.md 의 avd_home: 줄에서 왔을 때만 한다. 사용자 홈 .android/avd·표식 없는 AVD 는 보고만.
            실행 중 에뮬레이터가 있거나 확인 불가면 삭제 안 함(fail-closed), 최근 1시간 안에 쓴 AVD 도 삭제 안 함.
  gc        자기 세션(--uuid) 장부(file_ledger)·사이클 시작 스냅샷 기준, 이번 사이클이 새로 만든 미추적
            군더더기 정리. 재생성물은 삭제, 판 사본·임시·로그는 세션 gc_quarantine/<ts>/ 로 격리 이동,
            빌드 산출물·미분류·심볼릭 링크·크기 초과는 보고만(hold). 장부 create + ctime·mtime ≥ 사이클 시작 +
            git 미추적 + 시작 스냅샷 부재를 모두 통과해야 처리한다. 진행 중(state·ROOF)·사이클 시작 부재면 변경 0.
  aged      git ignore 빌드 산출물(bin·obj·target·out·logs·publish·dist·build·runs)과 유령 worktree 중 --aged-days
            (worktree 는 --wt-days) 이상 미변경 + WSL·Windows 프로세스·보호 포트(기본 5180·5220)가 쓰지 않는
            것만 후보로 보고한다. 명시 호출 전용(all 미포함). 실삭제는 --apply 와 --select 파일(한 줄 1경로)이 함께 있을 때만
            하며 적용 직전에 같은 판정을 다시 한다. rmtree 가 남기면 /mnt 아래에 한해 cmd.exe rd 의 롱패스(역슬래시 2개 + 물음표 + 역슬래시) 접두사 폴백을 쓴다.
  all       sessions + repo + tmp + emulator (self·gc·aged 미포함)

gc 는 세션 build_outputs.jsonl(빌드 출력 차단 hook 이 새로 만든다고 기록한 경로)도 읽어, 이번 사이클이 만든 것으로
증명되는 미추적 빌드 출력만 회수한다(regen_build_output). 하나라도 불명이면 hold 이다.

--apply 가 없으면 dry-run 이다. dry-run 은 파일 시스템을 바꾸지 않는다(승격도 하지 않는다).
보고서(--report)·로그 파일(--log-file)만 쓴다.

판정 규칙은 모두 이 파일 안에 있다. 셸 명령은 repo·gc 범위의 git 조회와 emulator 범위의
tasklist.exe(실행 중 에뮬레이터 확인) 뿐이다(shell=False).
타 세션 파일 내용은 읽지 않는다. 등록부(sessions/*.json)는 공용 레지스트리다.
"""

import argparse
import datetime
import fcntl
import fnmatch
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time

# ─────────────────────────── 상수 ───────────────────────────
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

# self 모드: 삭제를 허용하는 상태(첫 토큰). 그 밖의 상태·ROOF 는 삭제 0건.
SELF_DELETABLE_STATES = {"FINISH", "IDLE", ""}
SELF_EPHEMERAL_DIRS = ("ack", "teammate_turn", "scope_markers")
SELF_EPHEMERAL_SEC = 60 * 60
PREV_CYCLE_KEEP = 3
SELF_PLANS_DAYS = 7
SELF_GOAL_DAYS = 14
# dash 가 중괄호 확장을 못 해 생긴 리터럴 폴더(예: "{logs,evidence,plans,work}") — 빈 것만 지운다
SELF_BRACE_DIR_RE = re.compile(r"^\{[^/{}]*,[^/{}]*\}$")
# 사이클 임시 작업 폴더 — 승격(1단계) 뒤 삭제 허용 상태에서만 통째로 지운다
SELF_CYCLE_TMP_DIRS = ("work",)
# gc 격리 보관 폴더(gc_quarantine/<ts>/) 기한 — 하위 최대 mtime 이 이보다 오래된 것만 지운다
SELF_GC_QUARANTINE_DAYS = 7

# sessions 모드 허용 목록(이 이름만 지운다 — 나머지는 무접촉)
SESS_DEL_DIRS = {"work", "ack", "teammate_turn", "scope_markers", "panes",
                 "compact", "agents", "agent_keep", "gc_quarantine", "file_ledger"}
SESS_DEL_DIR_RE = re.compile(r"^(c\d+_[A-Za-z0-9_]+|otest_c\d+[A-Za-z0-9_]*|evidence_c\d+_archive)$")
SESS_ROOT_FILE_GLOBS = ("goal_*_completed.json", "observation_checkpoint_count",
                        "sessionstart-hook-*.sh", "hook_debug.log")
SESS_EVIDENCE_KEEP = {"ok_started"}
SESS_LOG_KEEP_PREFIX = "askq_"

# repo 모드
REPO_HARD_EXCLUDE = (".claude/hooks/logs/", ".claude/hooks/backup/", ".claude/hooks/lib/", ".git/")
REPO_REPORT_ONLY = (".claude/hooks/backup/",)
REPO_TMP_DIR_RE = re.compile(r"^\.claude/tmp_[^/]+$")
REPO_CANDIDATE_RE = re.compile(r"^\.claude/hooks/candidates/([^/]+)$")
REPO_CANDIDATE_DAYS = 14
REPO_TMP_ENTRY_DAYS = 7

# tmp 모드
TMP_GLOBS = ("pload_out*.txt", "oload_out*.txt", "hook_tb.*")
TMP_EXCLUDE_PREFIX = ("cc-", "claude-", "tmux-")
TMP_DAYS = 7

# emulator 모드
EMU_OWNED_MARK = ".harness_owned"
EMU_RECENT_SEC = 60 * 60
EMU_USER_AVD_GLOBS = ("/mnt/c/Users/*/.android/avd", "~/.android/avd")
EMU_PROC_PREFIX = ("qemu-system", "emulator")
EMU_SAVE_ON_EXIT_RE = re.compile(rb"^([ \t]*saveOnExit[ \t]*=[ \t]*)true([ \t\r]*)$", re.I | re.M)
EMU_INFRA_LINE_RE = re.compile(r"^\s*[-*]?\s*`?avd_home`?\s*[:=]\s*(.+?)\s*$", re.M)
EMU_WIN_PATH_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")

# 승격
PROMOTE_MAX_BYTES = 512 * 1024
ARCHIVE_KINDS = ("plan", "dev", "test", "lesson", "request")

# self 모드 끝의 otest 산출물 sweep(test_artifacts.py) — 예산 max(최소, min(남은 예산, 최대)), 무제한이면 최대
TEST_ARTIFACTS_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_artifacts.py")
TEST_ARTIFACTS_MIN_SEC = 8
TEST_ARTIFACTS_MAX_SEC = 20
TEST_ARTIFACTS_TIMEOUT_PAD = 5
TEST_ARTIFACTS_LINE_RE = re.compile(
    r"^TEST_ARTIFACTS removed=(\d+) bytes=(\d+) remaining=(\d+) unowned_new=(\d+)\s*$")

LOG_MAX_BYTES = 1024 * 1024
LOG_KEEP_BYTES = 200 * 1024
DAY = 86400


# ─────────────────────────── 공용 유틸 ───────────────────────────
class Budget:
    """time.monotonic 기반 시간 상한. 0 이하면 무제한."""

    def __init__(self, sec):
        self.sec = float(sec or 0)
        self.t0 = time.monotonic()
        self.hit = False

    def exceeded(self):
        if self.sec > 0 and (time.monotonic() - self.t0) >= self.sec:
            self.hit = True
        return self.hit


def iso(epoch):
    return datetime.datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def inside(path, base):
    """realpath 기준으로 path 가 base 안(또는 같음)인지."""
    rp = os.path.realpath(path)
    rb = os.path.realpath(base)
    return rp == rb or rp.startswith(rb.rstrip(os.sep) + os.sep)


def parent_inside(path, base):
    """항목 자신은 symlink 일 수 있으므로 부모 디렉터리 realpath 로 base 안인지 본다."""
    return inside(os.path.dirname(os.path.abspath(path)), base)


def is_empty_lock(entry, st):
    """크기 0 인 정규 파일 *.lock 여부."""
    return entry.name.endswith(".lock") and st.st_size == 0 and entry.is_file(follow_symlinks=False)


def walk_max_mtime(path, cutoff):
    """트리(자신 포함) 최대 mtime. cutoff 보다 새것을 만나면 즉시 그 값을 돌려준다. symlink 미추적.
    하위의 0바이트 *.lock 파일은 산정에서 제외한다."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0.0
    best = st.st_mtime
    if best > cutoff:
        return best
    if not os.path.isdir(path) or os.path.islink(path):
        return best
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    est = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if is_empty_lock(e, est):
                    continue  # 0바이트 *.lock 은 활동 신호가 아니다(flock·일괄 touch 로 갱신됨)
                m = est.st_mtime
                if m > best:
                    best = m
                    if best > cutoff:
                        return best
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                except OSError:
                    pass
    return best


def tree_bytes(path):
    """트리 겉보기 용량 합(lstat st_size). symlink 미추적."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    total = st.st_size
    if os.path.islink(path) or not os.path.isdir(path):
        return total
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    total += e.stat(follow_symlinks=False).st_size
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                except OSError:
                    pass
    return total


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def lmtime(path):
    try:
        return os.lstat(path).st_mtime
    except OSError:
        return 0.0


def read_small(path, limit=4096):
    """자기 세션 파일 판독 전용(내용 일부)."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return None


def remove_path(path):
    """symlink·파일은 unlink, 실 디렉터리는 rmtree. 대상 symlink 는 따라가지 않는다."""
    if os.path.islink(path) or not os.path.isdir(path):
        os.unlink(path)
    else:
        shutil.rmtree(path)


def rmdir_if_empty(path):
    try:
        if os.path.isdir(path) and not os.path.islink(path) and not os.listdir(path):
            os.rmdir(path)
            return True
    except OSError:
        pass
    return False


# ─────────────────────────── 실행 컨텍스트 ───────────────────────────
class Ctx:
    def __init__(self, args):
        self.args = args
        self.apply = bool(args.apply)
        self.now = float(args.now) if args.now is not None else time.time()
        self.budget = Budget(args.budget)
        self.report = {
            "version": 1,
            "mode": "apply" if self.apply else "dry-run",
            "scopes": [],
            "started": iso(self.now),
            "elapsed_sec": 0.0,
            "candidates": [],
            "promoted": [],
            "skipped": [],
            "totals": {},
            "budget_exceeded": False,
            "auto_disabled": False,
            "errors": [],
        }

    def add(self, scope, path, kind, nbytes, mtime, reason, action):
        item = {"scope": scope, "path": path, "kind": kind, "bytes": int(nbytes),
                "mtime": iso(mtime) if mtime else "", "reason": reason, "action": action,
                "applied": False}
        self.report["candidates"].append(item)
        key = scope if action == "delete" else action
        t = self.report["totals"].setdefault(key, {"count": 0, "bytes": 0})
        t["count"] += 1
        t["bytes"] += int(nbytes)
        return item

    def tally(self, key, nbytes):
        t = self.report["totals"].setdefault(key, {"count": 0, "bytes": 0})
        t["count"] += 1
        t["bytes"] += int(nbytes)

    def skip(self, path, reason):
        self.report["skipped"].append({"path": path, "reason": reason})

    def err(self, msg):
        self.report["errors"].append(msg)

    def out_of_time(self):
        if self.budget.exceeded():
            self.report["budget_exceeded"] = True
            return True
        return False

    def delete(self, item, base):
        """dry-run 이면 아무것도 하지 않는다. apply 이면 base 안 확인 후 삭제."""
        if not self.apply:
            return False
        p = item["path"]
        if not parent_inside(p, base):
            self.err("outside_base: %s" % p)
            return False
        try:
            remove_path(p)
            item["applied"] = True
            return True
        except OSError as e:
            self.err("delete_failed: %s: %s" % (p, e))
            return False


# ─────────────────────────── 생존 판정 ───────────────────────────
def proc_starttime(pid):
    """/proc/<pid>/stat 의 22번째 필드(starttime). 실패 시 None."""
    try:
        with open("/proc/%d/stat" % pid, "r") as f:
            s = f.read()
        return s[s.rindex(")") + 2:].split()[19]
    except (OSError, ValueError, IndexError):
        return None


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False


def live_session_ids(registry_dirs):
    """등록부의 pid 생존(+procStart 일치) 세션 id 집합. 읽은 디렉터리가 0개면 None(fail-closed)."""
    live = set()
    read_dirs = 0
    for d in registry_dirs:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        read_dirs += 1
        for n in names:
            if not n.endswith(".json"):
                continue
            try:
                with open(os.path.join(d, n), "r", encoding="utf-8") as f:
                    data = json.load(f)
                pid = int(data.get("pid"))
                sid = str(data.get("sessionId") or "")
            except (OSError, ValueError, TypeError, AttributeError):
                continue
            if pid <= 0 or not sid or not pid_alive(pid):
                continue
            ps = data.get("procStart")
            if ps not in (None, ""):
                cur = proc_starttime(pid)
                if cur is not None and str(cur) != str(ps).strip():
                    continue  # pid 재사용
            live.add(sid)
    return live if read_dirs > 0 else None


def default_registry_dirs(args):
    dirs = [os.path.join(os.path.expanduser("~"), ".claude", "sessions")]
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg:
        dirs.append(os.path.join(cfg, "sessions"))
    dirs.extend(glob.glob(os.path.join(args.profile_glob, "sessions")))
    seen, out = set(), []
    for d in dirs:
        k = os.path.abspath(d)
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


def profile_link_targets(args):
    """프로필 session-env 의 symlink 이름·대상 basename 집합."""
    roots = []
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg:
        roots.append(os.path.join(cfg, "session-env"))
    roots.extend(glob.glob(os.path.join(args.profile_glob, "session-env")))
    names = set()
    for r in roots:
        try:
            it = os.scandir(r)
        except OSError:
            continue
        with it:
            for e in it:
                if e.is_symlink():
                    names.add(e.name)
                    try:
                        names.add(os.path.basename(os.readlink(e.path).rstrip("/")))
                    except OSError:
                        pass
    return names


# ─────────────────────────── 프로젝트·보관 영역 ───────────────────────────
def find_git_root(start):
    cur = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        nxt = os.path.dirname(cur)
        if nxt == cur:
            return None
        cur = nxt


def resolve_project(args):
    if args.project:
        return os.path.abspath(args.project)
    cwd = os.getcwd()
    return find_git_root(cwd) or cwd


def archive_root(project):
    """<project>/.claude/archive. .claude realpath 가 project 밖이면 None."""
    cdir = os.path.join(project, ".claude")
    if not inside(cdir, project):
        return None
    return os.path.join(os.path.realpath(cdir), "archive")


def load_index_shas(index_path):
    shas = set()
    try:
        with open(index_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    s = json.loads(line).get("sha256")
                except (ValueError, AttributeError):
                    continue
                if s:
                    shas.add(s)
    except OSError:
        pass
    return shas


def append_index(index_path, rec):
    os.makedirs(os.path.dirname(index_path), exist_ok=True)
    with open(index_path, "a", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


# 재사용 후보에서 빼는 이름: 판 사본(_v1·_r2·_old·_bak·_copy·복사본)과 1회성 탐침(probe·탐침)
_판사본_패턴 = re.compile(r"(_v\d+|_r\d+|_old|_bak|_copy|복사본)$", re.IGNORECASE)
_탐침_패턴 = re.compile(r"(probe|탐침)", re.IGNORECASE)


def reusable_excluded(name):
    """재사용 후보 스크립트·규칙 이름이 판 사본·1회성 탐침이면 True."""
    stem = os.path.splitext(name)[0]
    return bool(_판사본_패턴.search(stem) or _탐침_패턴.search(stem))


def _script_kind(name):
    """재사용 후보 스크립트(.py·.sh)면 'test', 아니면 None."""
    if (name.endswith(".py") or name.endswith(".sh")) and not reusable_excluded(name):
        return "test"
    return None


def promote_kind(rel):
    """세션 디렉터리 기준 상대경로 → 보관 분류. 매핑에 없으면 None."""
    parts = rel.split("/")
    name = parts[-1]
    if len(parts) == 1:
        if name in ("file_assignment.json", "goal.json") or fnmatch.fnmatch(name, "goal_*_completed.json"):
            return "plan"
        return None
    if len(parts) == 3:
        # evidence/<하위>/*.py|*.sh — 재사용 후보 검증 스크립트(보관만, 커밋 아님)
        if parts[0] == "evidence":
            return _script_kind(name)
        return None
    if len(parts) != 2:
        return None
    top = parts[0]
    if top == "plans":
        if name == "user_prompt.md":
            return "request"
        if name.startswith("pass_proof_"):
            return "test"
        if name == "errors.md":
            return "lesson"
        if name.endswith(".md") or name.endswith(".json"):
            return "plan"
        return _script_kind(name)
    if top == "work":
        if fnmatch.fnmatch(name, "otest*_result.json"):
            return "test"
        if name.endswith("_result.json"):
            return "dev"
        # 결과 전 고정한 판정·측정 규칙(work/*rules*.md)
        if name.endswith(".md") and "rules" in name and not reusable_excluded(name):
            return "test"
        return None
    if top == "logs" and name in ("errors.md", "review_actions.json"):
        return "lesson"
    return None


def safe_token(s, default):
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", (s or "").strip())[:60]
    return s or default


# ─────────────────────────── self 모드 ───────────────────────────
def run_self(ctx):
    a = ctx.args
    base = a.session_base
    sdir = os.path.join(base, a.uuid)
    if not os.path.isdir(sdir):
        ctx.skip(sdir, "self_dir_missing")
        return
    if not inside(sdir, base):
        ctx.err("self_dir_outside_base: %s" % sdir)
        return

    project = resolve_project(a)
    aroot = archive_root(project)
    index_path = os.path.join(aroot, "INDEX.jsonl") if aroot else None
    index_shas = load_index_shas(index_path) if index_path else set()
    planned_shas = set()

    # 1) 승격 후보
    promote_items = []
    rels = []
    scan_subs = ["", "plans", "work", "logs"]
    # evidence/<하위>/ 1단계 아래까지 스크립트 후보를 찾는다(symlink 하위는 따라가지 않음)
    try:
        with os.scandir(os.path.join(sdir, "evidence")) as ev:
            scan_subs += sorted("evidence/" + e.name for e in ev if e.is_dir(follow_symlinks=False))
    except OSError:
        pass
    for sub in scan_subs:
        d = os.path.join(sdir, sub) if sub else sdir
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                if not e.is_file(follow_symlinks=False):
                    continue
                rel = (sub + "/" + e.name) if sub else e.name
                k = promote_kind(rel)
                if k:
                    rels.append((rel, k))
    if a.promote:
        if aroot is None:
            ctx.skip(os.path.join(project, ".claude"), "claude_dir_outside_project")
        else:
            conv = safe_token(read_small(os.path.join(sdir, "conv_id"), 200), "noconv")
            tier_raw = read_small(os.path.join(sdir, "classification"), 200) or ""
            tier = safe_token(tier_raw.split()[0] if tier_raw.split() else "", "")
            for rel, kind in sorted(rels):
                if ctx.out_of_time():
                    break
                src = os.path.join(sdir, rel)
                try:
                    st = os.lstat(src)
                except OSError:
                    continue
                if st.st_size > PROMOTE_MAX_BYTES:
                    ctx.skip(src, "too_large")
                    continue
                try:
                    digest = sha256(src)
                except OSError as e:
                    ctx.err("sha_failed: %s: %s" % (src, e))
                    continue
                if digest in index_shas or digest in planned_shas:
                    continue
                t = datetime.datetime.fromtimestamp(st.st_mtime)
                fname = "%s_%s_%s" % (t.strftime("%Y%m%d-%H%M"), conv, os.path.basename(rel))
                relpath = "%s/%s/%s" % (kind, t.strftime("%Y-%m"), fname)
                dst = os.path.join(aroot, relpath)
                if os.path.lexists(dst):
                    root_, ext = os.path.splitext(fname)
                    fname = "%s_%s%s" % (root_, digest[:8], ext)
                    relpath = "%s/%s/%s" % (kind, t.strftime("%Y-%m"), fname)
                    dst = os.path.join(aroot, relpath)
                item = ctx.add("self", src, kind, st.st_size, st.st_mtime, "promote_map", "promote")
                planned_shas.add(digest)
                promote_items.append(item)
                if not ctx.apply:
                    continue
                try:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst)
                    if sha256(dst) != digest:
                        os.unlink(dst)
                        ctx.err("promote_sha_mismatch: %s" % src)
                        continue
                    rec = {"ts": iso(time.time()), "uuid8": a.uuid[:8], "conv_id": conv,
                           "tier": tier, "kind": kind, "src": rel, "path": relpath,
                           "sha256": digest, "bytes": st.st_size}
                    append_index(index_path, rec)
                    index_shas.add(digest)
                    item["applied"] = True
                    ctx.report["promoted"].append(rec)
                except OSError as e:
                    ctx.err("promote_failed: %s: %s" % (src, e))

    # dry-run 에서는 승격 예정분을 INDEX 등재로 간주해 삭제 예상치를 보인다.
    known_shas = index_shas | (planned_shas if not ctx.apply else set())

    # 1.5) 중괄호 리터럴 빈 폴더 — 내용이 없으므로 진행 중에도 지운다
    try:
        top_entries = sorted(os.scandir(sdir), key=lambda e: e.name)
    except OSError:
        top_entries = []
    for e in top_entries:
        if not SELF_BRACE_DIR_RE.fullmatch(e.name) or not e.is_dir(follow_symlinks=False):
            continue
        try:
            if os.listdir(e.path):
                ctx.skip(e.path, "brace_dir_not_empty")
                continue
        except OSError:
            continue
        item = ctx.add("self", e.path, "brace_literal_dir", 0, lmtime(e.path), "dash_brace_literal_empty", "delete")
        ctx.delete(item, sdir)

    # 2) 진행 중 보호
    state_raw = read_small(os.path.join(sdir, "state"), 200)
    state_tok = (state_raw.split()[0] if state_raw and state_raw.split() else "").upper()
    status_raw = (read_small(os.path.join(sdir, "status"), 200) or "").upper()
    _루프활성 = "ROOF" in status_raw
    if state_tok not in SELF_DELETABLE_STATES or _루프활성:
        ctx.skip(sdir, "in_progress_protect(state=%s%s)" % (state_tok or "-", ",ROOF" if _루프활성 else ""))
        return

    # 3) 삭제 후보
    items = []
    eph_cut = ctx.now - SELF_EPHEMERAL_SEC
    for sub in SELF_EPHEMERAL_DIRS:
        d = os.path.join(sdir, sub)
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            if walk_max_mtime(e.path, eph_cut) <= eph_cut:
                items.append((e.path, "ephemeral_" + sub, "older_than_60m"))

    pc = os.path.join(sdir, "logs", "prev_cycle")
    try:
        subs = sorted([e for e in os.scandir(pc) if e.is_dir(follow_symlinks=False)],
                      key=lambda e: e.name, reverse=True)
    except OSError:
        subs = []
    for e in subs[PREV_CYCLE_KEEP:]:
        items.append((e.path, "prev_cycle", "keep_latest_%d" % PREV_CYCLE_KEEP))

    # 사이클 임시 작업 폴더(work/) — 재사용분은 1단계에서 승격됐으므로 통째로 지운다.
    # 승격 대상인데 INDEX 에 없는 파일(승격 꺼짐·실패)이 하나라도 있으면 그 폴더는 남긴다.
    for sub in SELF_CYCLE_TMP_DIRS:
        p = os.path.join(sdir, sub)
        if os.path.islink(p) or not os.path.isdir(p):
            continue
        unarchived = []
        for r, _k in rels:
            if not r.startswith(sub + "/"):
                continue
            fp = os.path.join(sdir, r)
            try:
                if os.lstat(fp).st_size > PROMOTE_MAX_BYTES or sha256(fp) in known_shas:
                    continue
            except OSError:
                continue
            unarchived.append(r)
        if unarchived:
            ctx.skip(p, "cycle_tmp_unarchived(%d)" % len(unarchived))
            continue
        items.append((p, "cycle_tmp_" + sub, "cycle_tmp_after_promote"))

    plans_cut = ctx.now - SELF_PLANS_DAYS * DAY
    pd = os.path.join(sdir, "plans")
    try:
        pents = sorted(os.scandir(pd), key=lambda e: e.name)
    except OSError:
        pents = []
    for e in pents:
        if not e.is_file(follow_symlinks=False):
            continue
        if lmtime(e.path) > plans_cut:
            continue
        if promote_kind("plans/" + e.name) is None:
            items.append((e.path, "plans", "older_than_7d_unmapped"))
            continue
        try:
            if sha256(e.path) in known_shas:
                items.append((e.path, "plans", "older_than_7d_archived"))
        except OSError:
            pass

    goal_cut = ctx.now - SELF_GOAL_DAYS * DAY
    for p in sorted(glob.glob(os.path.join(glob.escape(sdir), "goal_*_completed.json"))):
        if os.path.islink(p) or not os.path.isfile(p) or lmtime(p) > goal_cut:
            continue
        try:
            if sha256(p) in known_shas:
                items.append((p, "goal_completed", "older_than_14d_archived"))
        except OSError:
            pass

    # gc 격리 보관(gc_quarantine/<ts>/) — 하위 최대 mtime 이 기한(기본 7일)을 넘긴 묶음만 지운다
    q_days = getattr(a, "quarantine_days", SELF_GC_QUARANTINE_DAYS) or SELF_GC_QUARANTINE_DAYS
    q_cut = ctx.now - q_days * DAY
    gq = os.path.join(sdir, "gc_quarantine")
    if os.path.isdir(gq) and not os.path.islink(gq):
        try:
            qents = sorted(os.scandir(gq), key=lambda e: e.name)
        except OSError:
            qents = []
        for e in qents:
            if not e.is_dir(follow_symlinks=False):
                continue
            if walk_max_mtime(e.path, q_cut) <= q_cut:
                items.append((e.path, "gc_quarantine", "older_than_%dd" % q_days))

    for path, kind, reason in items:
        if ctx.out_of_time():
            break
        item = ctx.add("self", path, kind, tree_bytes(path), lmtime(path), reason, "delete")
        ctx.delete(item, sdir)

    # 4) otest 사이클 산출물 sweep — 진행 중 보호를 통과한 경우에만, 예산 초과여도 최소 시간은 보장
    run_test_artifacts_sweep(ctx, project)


def test_artifacts_budget(ctx):
    """sweep 예산(초). --budget 0(무제한)이면 최대값, 아니면 max(최소, min(남은 예산, 최대))."""
    if ctx.budget.sec <= 0:
        return float(TEST_ARTIFACTS_MAX_SEC)
    남은 = ctx.budget.sec - (time.monotonic() - ctx.budget.t0)
    return float(max(TEST_ARTIFACTS_MIN_SEC, min(남은, TEST_ARTIFACTS_MAX_SEC)))


def run_test_artifacts_sweep(ctx, project):
    """test_artifacts.py sweep 을 1회 부른다. 실패는 ctx.err 만 남기고 계속한다(fail-open).

    dry-run 이면 --apply 없이 불러 결과를 요약에만 싣는다. config-dir 은 session-base 의 부모로
    맞춘다(test_artifacts 의 ledger·wt_lib 가 같은 session-env 를 보게 하는 정합). session-base 이름이
    session-env 가 아니면 다른 세션 디렉터리를 가리킬 수 있으므로 부르지 않는다.
    """
    a = ctx.args
    script = a.test_artifacts
    if not script:
        ctx.skip("test_artifacts", "test_artifacts_disabled")
        return
    if os.path.basename(a.session_base) != "session-env":
        ctx.skip(a.session_base, "test_artifacts_session_base_not_session-env")
        return
    if not os.path.isfile(script):
        ctx.err("test_artifacts_sweep: script_missing: %s" % script)
        return
    config_dir = os.path.dirname(a.session_base)
    budget = int(test_artifacts_budget(ctx))  # 정수 초 — sweep 의 --budget 이 int 로 받아도 통과
    cmd = [sys.executable, "-B", script, "sweep", "--uuid", a.uuid, "--project", project,
           "--config-dir", config_dir, "--budget", str(budget)]
    if ctx.apply:
        cmd.append("--apply")
    env = dict(os.environ, CLAUDE_CONFIG_DIR=config_dir)
    info = {"apply": ctx.apply, "budget_sec": budget, "rc": None,
            "removed": None, "bytes": None, "remaining": None, "unowned_new": None}
    ctx.report["test_artifacts"] = info
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, env=env,
                             timeout=budget + TEST_ARTIFACTS_TIMEOUT_PAD)
    except subprocess.TimeoutExpired:
        ctx.err("test_artifacts_sweep: timeout %.0fs" % (budget + TEST_ARTIFACTS_TIMEOUT_PAD))
        return
    except (OSError, ValueError) as e:
        ctx.err("test_artifacts_sweep: %s: %s" % (type(e).__name__, e))
        return
    info["rc"] = res.returncode
    for line in reversed((res.stdout or "").splitlines()):
        m = TEST_ARTIFACTS_LINE_RE.fullmatch(line.strip())
        if m:
            info["removed"], info["bytes"], info["remaining"], info["unowned_new"] = (int(x) for x in m.groups())
            break
    if res.returncode != 0:
        tail = ((res.stderr or res.stdout or "").strip().splitlines() or [""])[-1][:300]
        ctx.err("test_artifacts_sweep: rc=%d %s" % (res.returncode, tail))
    elif info["removed"] is None:
        ctx.err("test_artifacts_sweep: summary_line_missing")


# ─────────────────────────── sessions 모드 ───────────────────────────
def session_deletables(sdir, purge_plans):
    """죽은 세션 1개에서 허용 목록에 든 하위 항목 (path, kind) 목록. 내용은 읽지 않는다."""
    out = []
    try:
        top = sorted(os.scandir(sdir), key=lambda e: e.name)
    except OSError:
        return out, None
    plans_path = None
    for e in top:
        name = e.name
        is_link = e.is_symlink()
        is_dir = e.is_dir(follow_symlinks=False)
        is_file = e.is_file(follow_symlinks=False)
        if is_dir or is_link:
            if name in SESS_DEL_DIRS or SESS_DEL_DIR_RE.fullmatch(name):
                out.append((e.path, name if name in SESS_DEL_DIRS else "cycle_dir"))
                continue
            if name == "plans":
                if purge_plans:
                    out.append((e.path, "plans"))
                elif is_dir:
                    plans_path = e.path
                continue
        if is_dir and name == "evidence":
            try:
                for c in sorted(os.scandir(e.path), key=lambda x: x.name):
                    if c.name not in SESS_EVIDENCE_KEEP:
                        out.append((c.path, "evidence"))
            except OSError:
                pass
            continue
        if is_dir and name == "logs":
            try:
                for c in sorted(os.scandir(e.path), key=lambda x: x.name):
                    if c.name == "prev_cycle" and (c.is_dir(follow_symlinks=False) or c.is_symlink()):
                        out.append((c.path, "prev_cycle"))
                    elif c.is_file(follow_symlinks=False) and not c.name.startswith(SESS_LOG_KEEP_PREFIX):
                        out.append((c.path, "logs_file"))
            except OSError:
                pass
            continue
        if is_file and any(fnmatch.fnmatch(name, g) for g in SESS_ROOT_FILE_GLOBS):
            out.append((e.path, "root_file"))
    return out, plans_path


def run_sessions(ctx):
    a = ctx.args
    if a.auto and not os.path.isfile(a.marker):
        ctx.report["auto_disabled"] = True
        return
    reg_dirs = a.registry_dir if a.registry_dir else default_registry_dirs(a)
    live = live_session_ids(reg_dirs)
    if live is None:
        ctx.err("registry_unreadable: sessions scope aborted (fail-closed) dirs=%s" % reg_dirs)
        return
    links = profile_link_targets(a)
    base = a.session_base
    if not os.path.isdir(base):
        ctx.skip(base, "session_base_missing")
        return
    cutoff = ctx.now - a.days * DAY
    try:
        entries = sorted(os.scandir(base), key=lambda e: e.name)
    except OSError as e:
        ctx.err("session_base_unreadable: %s" % e)
        return
    processed = 0
    for e in entries:
        if ctx.out_of_time():
            break
        if a.max_dirs and processed >= a.max_dirs:
            break
        name = e.name
        if not UUID_RE.fullmatch(name):
            continue
        if e.is_symlink() or not e.is_dir(follow_symlinks=False):
            continue
        if name in live or name == a.uuid or name in links:
            continue
        if not inside(e.path, base):
            continue
        dels, plans_path = session_deletables(e.path, a.purge_plans)
        if not dels:
            continue
        if walk_max_mtime(e.path, cutoff) > cutoff:
            continue
        processed += 1
        if plans_path:
            ctx.tally("sessions_plans_kept", tree_bytes(plans_path))
        for path, kind in dels:
            if ctx.out_of_time():
                break
            item = ctx.add("sessions", path, kind, tree_bytes(path), lmtime(path),
                           "dead_session_%dd" % a.days, "delete")
            ctx.delete(item, e.path)
        if ctx.apply:
            for sub in ("evidence", "logs"):
                rmdir_if_empty(os.path.join(e.path, sub))
            rmdir_if_empty(e.path)


# ─────────────────────────── repo 모드 ───────────────────────────
def git_untracked(project):
    r = subprocess.run(["git", "-C", project, "status", "--porcelain=v1", "-z", "--untracked-files=normal"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, shell=False)
    if r.returncode != 0:
        return None
    out = []
    for rec in r.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if rec.startswith("?? "):
            out.append(rec[3:])
    return out


def hard_excluded(rel):
    r = rel if rel.endswith("/") else rel + "/"
    return any(r.startswith(p) for p in REPO_HARD_EXCLUDE)


def run_repo(ctx):
    a = ctx.args
    project = resolve_project(a)
    if not os.path.exists(os.path.join(project, ".git")):
        ctx.skip(project, "not_git")
        return
    try:
        untracked = git_untracked(project)
    except (OSError, subprocess.SubprocessError) as e:
        ctx.err("git_status_failed: %s" % e)
        return
    if untracked is None:
        ctx.skip(project, "not_git")
        return
    gp_text = None
    if a.include_candidates:
        try:
            with open(os.path.join(project, ".claude", "hooks", "lib", "guard_promote.json"),
                      "r", encoding="utf-8") as f:
                gp_text = f.read()
        except OSError:
            gp_text = ""  # 등록부 없음 = 핀 없음
    cand_cut = ctx.now - REPO_CANDIDATE_DAYS * DAY
    found = []  # (abs, kind, reason, action)

    for rel in sorted(untracked):
        if ctx.out_of_time():
            break
        relc = rel.rstrip("/")
        absp = os.path.join(project, relc)
        if any((relc + "/").startswith(p) for p in REPO_REPORT_ONLY):
            found.append((absp, "backup", "untracked_backup", "report_only"))
            continue
        if hard_excluded(relc):
            continue
        m = REPO_CANDIDATE_RE.fullmatch(relc)
        if m and rel.endswith("/"):
            if a.include_candidates:
                cid = m.group(1)
                if gp_text is not None and cid in gp_text:
                    ctx.skip(absp, "candidate_pinned")
                elif walk_max_mtime(absp, cand_cut) > cand_cut:
                    ctx.skip(absp, "candidate_young")
                else:
                    found.append((absp, "candidate", "untracked_candidate_14d", "delete"))
                    continue
            # 포함하지 않으면 아래에서 __pycache__ 만 찾는다
        if os.path.islink(absp) or not os.path.isdir(absp):
            continue
        if os.path.basename(relc) == "__pycache__":
            found.append((absp, "pycache", "untracked_pycache", "delete"))
            continue
        if REPO_TMP_DIR_RE.fullmatch(relc):
            found.append((absp, "tmp_dir", "untracked_claude_tmp", "delete"))
            continue
        # 통째로 untracked 인 디렉터리 안을 훑는다(내부도 전부 untracked)
        stack = [absp]
        while stack:
            if ctx.out_of_time():
                break
            cur = stack.pop()
            try:
                it = os.scandir(cur)
            except OSError:
                continue
            with it:
                for e in it:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                    sub_rel = os.path.relpath(e.path, project)
                    if hard_excluded(sub_rel) or e.name == ".git":
                        continue
                    if e.name == "__pycache__":
                        found.append((e.path, "pycache", "untracked_pycache", "delete"))
                    elif REPO_TMP_DIR_RE.fullmatch(sub_rel):
                        found.append((e.path, "tmp_dir", "untracked_claude_tmp", "delete"))
                    else:
                        stack.append(e.path)

    # .claude/tmp/ 직속 항목 중 7일 초과분 — 추적 파일은 건드리지 않는다(untracked 만 후보)
    tmp_root = os.path.join(project, ".claude", "tmp")
    if os.path.isdir(tmp_root) and not os.path.islink(tmp_root):
        tmp_cut = ctx.now - REPO_TMP_ENTRY_DAYS * DAY
        seen = {f[0] for f in found}
        try:
            tmp_entries = sorted(os.scandir(tmp_root), key=lambda e: e.name)
        except OSError:
            tmp_entries = []
        for e in tmp_entries:
            if ctx.out_of_time():
                break
            if e.path in seen or e.is_symlink():
                continue
            rel = ".claude/tmp/" + e.name
            try:
                r = subprocess.run(["git", "-C", project, "ls-files", "-z", "--", rel],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, shell=False)
            except (OSError, subprocess.SubprocessError):
                ctx.skip(e.path, "claude_tmp_git_unknown")
                continue
            if r.returncode != 0 or r.stdout:
                ctx.skip(e.path, "claude_tmp_tracked")
                continue
            if walk_max_mtime(e.path, tmp_cut) > tmp_cut:
                continue
            found.append((e.path, "claude_tmp_entry", "claude_tmp_older_than_7d", "delete"))

    for absp, kind, reason, action in found:
        if ctx.out_of_time():
            break
        if not parent_inside(absp, project):
            continue
        item = ctx.add("repo", absp, kind, tree_bytes(absp), lmtime(absp), reason, action)
        if action == "delete":
            ctx.delete(item, project)


# ─────────────────────────── tmp 모드 ───────────────────────────
def run_tmp(ctx):
    a = ctx.args
    d = a.tmp_dir
    cutoff = ctx.now - TMP_DAYS * DAY
    try:
        entries = sorted(os.scandir(d), key=lambda e: e.name)
    except OSError as e:
        ctx.skip(d, "tmp_unreadable")
        return
    for e in entries:
        if ctx.out_of_time():
            break
        if e.name.startswith(TMP_EXCLUDE_PREFIX):
            continue
        if not e.is_file(follow_symlinks=False):
            continue
        if not any(fnmatch.fnmatch(e.name, g) for g in TMP_GLOBS):
            continue
        st = e.stat(follow_symlinks=False)
        if st.st_mtime > cutoff:
            continue
        item = ctx.add("tmp", e.path, "tmp_file", st.st_size, st.st_mtime, "older_than_7d", "delete")
        ctx.delete(item, d)


# ─────────────────────────── emulator 모드 ───────────────────────────
def alloc_bytes(st):
    """실제 할당 크기(st_blocks×512). sparse 파일은 표시 크기보다 작다."""
    return int(getattr(st, "st_blocks", 0) or 0) * 512


def tree_alloc(path):
    """트리 실제 할당 합과 그 안의 가장 큰 파일(실제 할당 기준). symlink 미추적."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0, None, 0
    total = alloc_bytes(st)
    if os.path.islink(path) or not os.path.isdir(path):
        return total, path, total
    big_path, big = None, 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    est = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                b = alloc_bytes(est)
                total += b
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif b > big:
                        big_path, big = e.path, b
                except OSError:
                    pass
    return total, big_path, big


def emu_to_posix(p):
    """Windows 경로(C:\\x\\y)는 /mnt/c/x/y 로 바꾼다. 이미 절대 POSIX 면 그대로. 변환 불가면 None."""
    p = (p or "").strip().strip("`'\"").strip()
    if not p:
        return None
    m = EMU_WIN_PATH_RE.match(p)
    if m:
        rest = m.group(2).replace("\\", "/").strip("/")
        return "/mnt/%s/%s" % (m.group(1).lower(), rest) if rest else "/mnt/%s" % m.group(1).lower()
    p = os.path.expanduser(p)
    if os.path.isabs(p) and "\\" not in p:
        return os.path.normpath(p)
    return None


def emu_is_user_home(path):
    """사용자 홈 .android/avd(또는 그 하위)인지 — 이런 홈은 출처와 무관하게 보고 전용이다."""
    rp = os.path.realpath(path).replace("\\", "/")
    return "/.android/avd" in (rp + "/") or rp.endswith("/.android")


def emu_avd_homes(ctx):
    """(홈 경로, 출처, 삭제 허용 홈 여부) 목록. 출처 ①--avd-home ②ANDROID_AVD_HOME ③INFRA.md avd_home:
    는 신뢰 홈, ④ 사용자 홈 .android/avd 자동 탐색은 보고 전용."""
    a = ctx.args
    raw = []
    for h in (a.avd_home or []):
        raw.append((h, "arg"))
    env = os.environ.get("ANDROID_AVD_HOME")
    if env:
        raw.append((env, "env"))
    infra = os.path.join(resolve_project(a), "INFRA.md")
    text = read_small(infra, 512 * 1024) if os.path.isfile(infra) else None
    for m in EMU_INFRA_LINE_RE.finditer(text or ""):
        raw.append((m.group(1), "infra"))
    out, seen = [], {}
    for h, src in raw:
        p = emu_to_posix(h)
        if p is None:
            ctx.skip(h, "avd_home_unconvertible")
            continue
        trusted = not emu_is_user_home(p)
        k = os.path.realpath(p)
        if k in seen:
            continue
        seen[k] = len(out)
        out.append((p, src, trusted))
    globs = a.user_avd_glob if a.user_avd_glob else EMU_USER_AVD_GLOBS
    for g in globs:
        for p in sorted(glob.glob(os.path.expanduser(g))):
            k = os.path.realpath(p)
            if k in seen:
                # 신뢰 출처로 이미 들어온 홈이라도 사용자 홈이면 보고 전용으로 낮춘다
                i = seen[k]
                out[i] = (out[i][0], out[i][1], False)
                continue
            seen[k] = len(out)
            out.append((p, "user_home", False))
    return out


def emu_linux_running(proc_root="/proc"):
    """WSL/리눅스 쪽 qemu-system*·emulator* 프로세스 유무. proc_root(기본 /proc)를 못 읽으면 None."""
    try:
        names = os.listdir(proc_root)
    except OSError:
        return None
    for n in names:
        if not n.isdigit():
            continue
        try:
            with open(os.path.join(proc_root, n, "comm"), "r", encoding="utf-8", errors="replace") as f:
                comm = f.read().strip().lower()
        except OSError:
            continue
        if comm.startswith(EMU_PROC_PREFIX):
            return True
    return False


def emu_windows_running(cmd):
    """tasklist.exe 로 Windows 쪽 qemu-system*·emulator* 프로세스 유무. 확인 불가면 None."""
    exe = cmd if os.sep in cmd else shutil.which(cmd)
    if not exe or not os.access(exe, os.X_OK):
        return None
    try:
        r = subprocess.run([exe, "/FO", "CSV", "/NH"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=20, shell=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    lines = [ln.strip() for ln in r.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]
    if not lines:
        return None  # 빈 출력은 정상 tasklist 가 아니다
    for ln in lines:
        name = ln.split(",", 1)[0].strip().strip('"').lower()
        if name.startswith(EMU_PROC_PREFIX):
            return True
    return False


def emu_running_state(ctx, cache):
    """True(실행 중)·False(없음)·None(확인 불가). 실행당 1회만 확인한다."""
    if "v" not in cache:
        lin = emu_linux_running(getattr(ctx.args, "proc_root", "/proc"))
        win = emu_windows_running(ctx.args.tasklist_cmd)
        if lin or win:
            cache["v"] = True
        elif lin is None or win is None:
            cache["v"] = None
        else:
            cache["v"] = False
        ctx.report["emulator_running"] = cache["v"]
    return cache["v"]


def emu_owned(avd):
    """AVD 폴더의 .harness_owned 표식(정규 파일 + 비어 있지 않은 첫 줄) 유무."""
    mark = os.path.join(avd, EMU_OWNED_MARK)
    if os.path.islink(mark) or not os.path.isfile(mark):
        return False
    txt = read_small(mark, 1024)
    return bool(txt and txt.strip().splitlines() and txt.strip().splitlines()[0].strip())


def emu_recent_mtime(avd, snapdir, cutoff):
    """AVD 최근 사용 시각 — 폴더 직속 파일(multiinstance.lock·hardware-qemu.ini 등)과 snapshots 트리 최대 mtime."""
    best = lmtime(avd)
    try:
        with os.scandir(avd) as it:
            for e in it:
                try:
                    if e.is_file(follow_symlinks=False):
                        best = max(best, e.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    pass
    except OSError:
        pass
    if os.path.isdir(snapdir) and not os.path.islink(snapdir):
        best = max(best, walk_max_mtime(snapdir, cutoff))
    return best


def emu_fix_save_on_exit(ctx, item, ini):
    """quickbootChoice.ini 의 saveOnExit = true 를 false 로 바꾼다(apply 만). 줄바꿈 보존·원자 교체."""
    if not ctx.apply:
        return False
    try:
        with open(ini, "rb") as f:
            data = f.read()
        new, n = EMU_SAVE_ON_EXIT_RE.subn(rb"\1false\2", data)
        if n == 0:
            return False
        tmp = ini + ".hc_tmp"
        with open(tmp, "wb") as f:
            f.write(new)
        os.replace(tmp, ini)
        item["applied"] = True
        return True
    except OSError as e:
        ctx.err("fix_failed: %s: %s" % (ini, e))
        return False


def emu_scan_avd(ctx, avd, src, trusted, cache):
    """AVD 1개 점검 — snapshots 하위 항목과 saveOnExit=true 를 보고하고, 조건을 모두 갖추면 삭제·보정한다."""
    owned = emu_owned(avd)
    if not trusted:
        deny = "report_only_user_home" if src == "user_home" or emu_is_user_home(avd) else "report_only_untrusted_home"
    elif not owned:
        deny = "report_only_no_harness_owned"
    else:
        deny = None
    snapdir = os.path.join(avd, "snapshots")
    recent_cut = ctx.now - EMU_RECENT_SEC
    entries = []
    if os.path.islink(snapdir):
        ctx.skip(snapdir, "symlink")
    elif os.path.isdir(snapdir) and inside(snapdir, avd):
        try:
            entries = sorted(os.scandir(snapdir), key=lambda e: e.name)
        except OSError as e:
            ctx.err("snapshots_unreadable: %s: %s" % (snapdir, e))
    recent = emu_recent_mtime(avd, snapdir, recent_cut) > recent_cut if entries else False

    for e in entries:
        if ctx.out_of_time():
            break
        if e.is_symlink():
            ctx.skip(e.path, "symlink")
            continue
        actual, big_path, big = tree_alloc(e.path)
        apparent = tree_bytes(e.path)
        reason = deny
        if reason is None and recent:
            reason = "recently_used"
        if reason is None:
            st = emu_running_state(ctx, cache)
            if st is True:
                reason = "emu_running"
            elif st is None:
                reason = "emu_running_unknown"
        action = "delete" if reason is None else "report_only"
        item = ctx.add("emulator", e.path, "emulator_snapshot", actual, lmtime(e.path),
                       reason or "harness_owned_snapshot(%s)" % src, action)
        item["apparent_bytes"] = int(apparent)
        item["avd_home_source"] = src
        if big_path:
            item["largest_file"] = big_path
            item["largest_bytes"] = int(big)
        if reason in ("recently_used", "emu_running", "emu_running_unknown"):
            ctx.skip(e.path, reason)
        if action == "delete":
            ctx.delete(item, snapdir)

    ini = os.path.join(avd, "quickbootChoice.ini")
    if os.path.islink(ini):
        ctx.skip(ini, "symlink")
        return
    if not os.path.isfile(ini):
        return
    try:
        with open(ini, "rb") as f:
            data = f.read(64 * 1024)
    except OSError:
        return
    if not EMU_SAVE_ON_EXIT_RE.search(data):
        return
    reason = deny
    if reason is None:
        st = emu_running_state(ctx, cache)
        if st is True:
            reason = "emu_running"
        elif st is None:
            reason = "emu_running_unknown"
    action = "fix" if reason is None else "report_only"
    item = ctx.add("emulator", ini, "emulator_quickboot_save", 0, lmtime(ini),
                   reason or "saveOnExit=true(%s)" % src, action)
    item["avd_home_source"] = src
    if action == "fix":
        emu_fix_save_on_exit(ctx, item, ini)


def run_emulator(ctx):
    a = ctx.args
    if a.auto and not os.path.isfile(a.marker):
        ctx.report["auto_disabled"] = True
        return
    cache = {}
    for home, src, trusted in emu_avd_homes(ctx):
        if ctx.out_of_time():
            break
        if not os.path.isdir(home):
            ctx.skip(home, "avd_home_missing")
            continue
        try:
            entries = sorted(os.scandir(home), key=lambda e: e.name)
        except OSError as e:
            ctx.skip(home, "avd_home_unreadable")
            continue
        for e in entries:
            if not e.name.endswith(".avd"):
                continue
            if e.is_symlink():
                ctx.skip(e.path, "symlink")
                continue
            if not e.is_dir(follow_symlinks=False):
                continue
            emu_scan_avd(ctx, e.path, src, trusted, cache)


# ─────────────────────────── gc 모드 ───────────────────────────
# 재생성물(즉시 삭제) — 디렉터리 이름·파일 glob
GC_REGEN_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "htmlcov"}
GC_REGEN_FILE_GLOBS = ("*.pyc", ".coverage", ".coverage.*")
# 군더더기(격리 이동, 파일만) — 판 사본 꼬리·접미사·이름 glob
GC_CRUFT_STEM_RE = re.compile(r"(_v\d+|_r\d+|_old|_bak|_copy|복사본)$", re.IGNORECASE)
GC_CRUFT_SUFFIXES = (".bak", ".orig", ".rej", "~")
GC_CRUFT_GLOBS = ("*.tmp", "*.swp", "tmp_*", "scratch*", "nohup.out", "*.log")
# 빌드 산출물(경로 구성요소 중 하나라도 해당하면 보고만, 트리 순회 안 함)
GC_BUILD_NAMES = {"target", "bin", "obj", "node_modules", "dist", "build"}
# 보호 경로(루트 기준 상대경로 접두사 — 무조건 제외)
GC_PROTECT_PREFIX = (".git/", "plan/", "tests/", "test/", "tools/", ".claude/archive/",
                     ".claude/hooks/lib/", ".claude/hooks/backup/", ".claude/hooks/logs/",
                     ".claude/hooks/candidates/", ".claude/worktrees/")
GC_PROTECT_NAMES = {"INFRA.md"}
GC_FIRST_OPS = {"create", "mkdir"}
GC_WALK_LIMIT = 2000
GC_SNAPSHOT_TOL_SEC = 1.0
GC_ACTIVE_STATES = SELF_DELETABLE_STATES


def gc_session_dirs(a):
    """자기 UUID 세션 폴더(존재하는 것만, realpath 중복 제거). 첫 항목이 주 폴더(보고·격리 위치).

    --session-base 가 기본값(~/.claude/session-env)일 때만 CLAUDE_CONFIG_DIR/session-env 도 합친다
    (두 base 가 미러된 현 환경 대응). 타 세션 폴더는 보지 않는다.
    """
    bases = [a.session_base]
    default_base = os.path.abspath(os.path.join(os.path.expanduser("~"), ".claude", "session-env"))
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg and os.path.abspath(a.session_base) == default_base:
        bases.append(os.path.join(cfg, "session-env"))
    out, seen = [], set()
    for b in bases:
        d = os.path.join(b, a.uuid)
        if not os.path.isdir(d):
            continue
        k = os.path.realpath(d)
        if k in seen:
            continue
        seen.add(k)
        out.append(d)
    return out


def gc_load_ledger_lib(ctx):
    """file_ledger.py 를 경로로 불러온다. HC_GC_LEDGER_LIB(절대경로)가 있으면 그 파일. 실패 시 None."""
    path = os.environ.get("HC_GC_LEDGER_LIB") or ""
    if not (path and os.path.isabs(path)):
        path = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                             "..", "hooks", "lib", "file_ledger.py"))
    if not os.path.isfile(path):
        ctx.skip(path, "gc_ledger_lib_missing")
        return None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("hc_file_ledger", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception as e:  # noqa: BLE001 — lib 오류는 장부 후보 0 으로 처리
        ctx.err("gc_ledger_lib_import: %s: %s" % (type(e).__name__, e))
        return None


def gc_cycle_start(sess_dirs):
    """pipeline_start_time 첫 토큰 → 없으면 evidence/ok_started mtime. 둘 다 없으면 None.
    ms·ns 표기(10자리 초과 정수)는 file_ledger.cycle_start 와 같게 앞 10자리 초로 맞춘다."""
    for d in sess_dirs:
        raw = read_small(os.path.join(d, "pipeline_start_time"), 200)
        if raw and raw.split():
            tok = raw.split()[0]
            try:
                v = float(tok)
            except ValueError:
                continue
            if v >= 1e11:
                digits = re.sub(r"[^0-9]", "", tok)
                v = float(digits[:10]) if digits else v
            return v
    for d in sess_dirs:
        p = os.path.join(d, "evidence", "ok_started")
        if os.path.isfile(p) and not os.path.islink(p):
            return lmtime(p)
    return None


def gc_git(root, args, timeout=30):
    r = subprocess.run(["git", "-C", root] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout, shell=False)
    return r.returncode, r.stdout


def gc_toplevel(project):
    try:
        rc, out = gc_git(project, ["rev-parse", "--show-toplevel"])
    except (OSError, subprocess.SubprocessError):
        return None
    if rc != 0:
        return None
    top = out.decode("utf-8", "surrogateescape").strip()
    return os.path.realpath(top) if top else None


def gc_tracked(root, rel):
    """rel(또는 그 아래)에 git 추적 파일이 있는가. 판정 불가면 None."""
    try:
        rc, out = gc_git(root, ["ls-files", "-z", "--", ":(literal)" + rel])
    except (OSError, subprocess.SubprocessError):
        return None
    if rc != 0:
        return None
    return bool(out)


def gc_own_worktree(a, root):
    """root 가 자기 세션 worktree 인가. 시험용 HC_GC_WORKTREE(절대경로)가 있으면 그 값과 비교한다."""
    env = os.environ.get("HC_GC_WORKTREE") or ""
    if env and os.path.isabs(env):
        return os.path.realpath(env) == root
    libdir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks", "lib"))
    if not os.path.isfile(os.path.join(libdir, "wt_lib.py")):
        return False
    try:
        if libdir not in sys.path:
            sys.path.insert(0, libdir)
        import wt_lib  # noqa: E402
        cd = wt_lib.common_dir(root)
        w = wt_lib.session_worktree(a.uuid, cd) if cd else None
        return bool(w) and os.path.realpath(w) == root
    except Exception:  # noqa: BLE001 — 판정 실패는 worktree 아님(보수)
        return False


def gc_protect_prefixes(root):
    """보호 접두사 + docs_gate canon·plan/index.json assets 의 plan_root·test_root·tools_root."""
    out = set(GC_PROTECT_PREFIX)
    for p, key in ((os.path.join(root, ".claude", "docs_gate.json"), "canon"),
                   (os.path.join(root, "plan", "index.json"), "assets")):
        try:
            with open(p, "r", encoding="utf-8") as f:
                src = json.load(f).get(key) or {}
        except (OSError, ValueError, AttributeError):
            continue
        if not isinstance(src, dict):
            continue
        for k in ("plan_root", "test_root", "tools_root"):
            v = src.get(k)
            if isinstance(v, str) and v.strip().strip("/") and not v.startswith("/") and ".." not in v.split("/"):
                out.add(v.strip().strip("/") + "/")
    return tuple(sorted(out))


def gc_protected(g, absp, rel):
    """보호 사유(없으면 None)."""
    if rel in ("", "."):
        return "project_root"
    r = rel + "/"
    for p in g["prefixes"]:
        if r.startswith(p):
            return "protected:" + p.rstrip("/")
    parts = rel.split("/")
    if ".git" in parts:
        return "git_dir"
    if "session-env" in parts:
        return "session_env"
    if parts[-1] in GC_PROTECT_NAMES:
        return "protected_name"
    par = os.path.dirname(absp)
    for h in g["homes"]:
        if inside(par, h) or inside(h, absp):
            return "claude_home"
    return None


def gc_nested_repo(absp, root, is_dir):
    """root 와 absp 사이(또는 absp 자신)에 별도 git 저장소 경계가 있는가."""
    if is_dir and os.path.lexists(os.path.join(absp, ".git")):
        return True
    cur = os.path.dirname(absp)
    while cur != root and cur.startswith(root + os.sep):
        if os.path.lexists(os.path.join(cur, ".git")):
            return True
        cur = os.path.dirname(cur)
    return False


def gc_in_snapshot(rel, snap):
    """시작 스냅샷에 rel·그 조상·그 하위가 있는가."""
    if rel in snap:
        return True
    parts = rel.split("/")
    for i in range(1, len(parts)):
        if "/".join(parts[:i]) in snap:
            return True
    pre = rel + "/"
    return any(s.startswith(pre) for s in snap)


def gc_times_ok(path, start, limit=GC_WALK_LIMIT):
    """자신(디렉터리면 하위 전부)의 ctime·mtime 이 모두 start 이상인가. symlink 미추적, 한도 초과는 False."""
    stack = [path]
    n = 0
    while stack:
        cur = stack.pop()
        try:
            st = os.lstat(cur)
        except OSError:
            return False
        if st.st_mtime < start or st.st_ctime < start:
            return False
        n += 1
        if n > limit:
            return False
        if stat.S_ISDIR(st.st_mode):
            try:
                with os.scandir(cur) as it:
                    stack.extend(e.path for e in it)
            except OSError:
                return False
    return True


def gc_is_cruft(name):
    stem = os.path.splitext(name)[0]
    if GC_CRUFT_STEM_RE.search(stem) or GC_CRUFT_STEM_RE.search(name):
        return True
    if name.endswith(GC_CRUFT_SUFFIXES):
        return True
    return any(fnmatch.fnmatchcase(name, p) for p in GC_CRUFT_GLOBS)


def gc_judge(g, absp, rel, child=False):
    """한 항목 판정 → (action, kind, reason) | ("descend", ...) | ("skip", reason, None).

    순서: 보호 → 저장소 경계 → 스냅샷 → git 추적 → 심볼릭 링크 → 빌드 산출물 → 시각 → 분류.
    child=True 는 이미 검증된 새 미추적 디렉터리의 하위라 git 추적 조회를 생략한다.
    """
    why = gc_protected(g, absp, rel)
    if why:
        return ("skip", why, None)
    try:
        st = os.lstat(absp)
    except OSError:
        return ("skip", "missing", None)
    is_link = stat.S_ISLNK(st.st_mode)
    is_dir = stat.S_ISDIR(st.st_mode)
    if not is_link and gc_nested_repo(absp, g["root"], is_dir):
        return ("skip", "nested_repo", None)
    snap = g["snap"]
    if snap is None:
        return ("hold", "no_snapshot", "no_start_snapshot")
    if gc_in_snapshot(rel, snap):
        return ("skip", "in_start_snapshot", None)
    if not child:
        tracked = gc_tracked(g["root"], rel)
        if tracked is None:
            return ("skip", "git_unknown", None)
        if tracked:
            return ("skip", "tracked", None)
    if is_link:
        return ("hold", "symlink", "symlink_not_followed")
    parts = rel.split("/")
    if any(p in GC_BUILD_NAMES for p in parts):
        return ("hold", "build_output", "build_output")
    if not gc_times_ok(absp, g["start"]):
        return ("skip", "older_than_cycle", None)
    name = parts[-1]
    if is_dir:
        if name in GC_REGEN_DIRS:
            return ("delete", "regen_dir", "regenerable_dir")
        if SELF_BRACE_DIR_RE.fullmatch(name):
            try:
                if not os.listdir(absp):
                    return ("delete", "brace_literal", "dash_brace_literal_empty")
            except OSError:
                return ("skip", "unreadable", None)
        return ("descend", "dir", None)
    if not stat.S_ISREG(st.st_mode):
        return ("hold", "special_file", "not_regular_file")
    if any(fnmatch.fnmatchcase(name, p) for p in GC_REGEN_FILE_GLOBS):
        return ("delete", "regen_file", "regenerable_file")
    if gc_is_cruft(name):
        if st.st_size > g["max_bytes"]:
            return ("hold", "too_large", "too_large")
        return ("quarantine", "cruft", "cruft_name")
    return ("hold", "unclassified", "unclassified")


def gc_walk_new_dir(ctx, g, absp, rel, plan):
    """새 미추적 디렉터리(검증 통과) 하위를 훑어 항목별 판정을 plan 에 더한다(child=True)."""
    stack = [(absp, rel)]
    n = 0
    while stack:
        if ctx.out_of_time():
            return
        cur, crel = stack.pop()
        try:
            with os.scandir(cur) as it:
                ents = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for e in ents:
            n += 1
            if n > GC_WALK_LIMIT:
                ctx.skip(absp, "gc_walk_limit")
                return
            erel = crel + "/" + e.name
            res = gc_judge(g, e.path, erel, child=True)
            if res[0] == "descend":
                stack.append((e.path, erel))
            elif res[0] == "skip":
                ctx.skip(e.path, "gc_" + res[1])
            else:
                plan.append((e.path, erel) + res)


def gc_quarantine_move(ctx, item, absp, rel, qdir, manifest, reason):
    """absp 를 qdir/rel 로 옮기고 sha256 대조. 불일치면 원위치 복구 시도."""
    dest = os.path.join(qdir, rel)
    try:
        st = os.lstat(absp)
        if not stat.S_ISREG(st.st_mode):
            ctx.err("gc_quarantine_not_regular: %s" % absp)
            return False
        digest = sha256(absp)
        if os.path.lexists(dest):
            ctx.err("gc_quarantine_dest_exists: %s" % dest)
            return False
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(absp, dest)
    except OSError as e:
        ctx.err("gc_quarantine_failed: %s: %s" % (absp, e))
        return False
    try:
        ok = sha256(dest) == digest
    except OSError:
        ok = False
    if not ok:
        try:
            if not os.path.lexists(absp):
                shutil.move(dest, absp)
        except OSError as e:
            ctx.err("gc_quarantine_restore_failed: %s: %s" % (absp, e))
        ctx.err("gc_quarantine_sha_mismatch: %s" % absp)
        return False
    manifest.append({"orig": absp, "rel": rel, "sha256": digest, "bytes": st.st_size, "reason": reason})
    item["applied"] = True
    return True


def gc_build_output_plan(ctx, g, sess_dirs):
    """세션 build_outputs.jsonl 경로 판정 → plan 항목(삭제 또는 hold). 출처가 이 사이클로 증명될 때만 삭제한다.

    조건: 저장소 안·보호 아님·실 디렉터리·미추적·시작 스냅샷에 없음·mtime·ctime ≥ 사이클 시작·
    WSL(그리고 /mnt 면 Windows) 미사용. 하나라도 불명이면 hold, 이미 있던 경로·추적 경로는 skip.
    """
    root = g["root"]
    paths = set()
    for d in sess_dirs:
        raw = read_small(os.path.join(d, "build_outputs.jsonl"), 1024 * 1024)
        for ln in (raw or "").splitlines():
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            p = rec.get("path") if isinstance(rec, dict) else None
            if isinstance(p, str) and os.path.isabs(p):
                paths.add(os.path.normpath(p))
    out = []
    if not paths:
        return out
    st_state = AgedState(getattr(ctx.args, "protect_port", None))
    for p in sorted(paths):
        if not p.startswith(root + os.sep):
            ctx.skip(p, "gc_build_outside_root")
            continue
        if not os.path.lexists(p):
            continue
        rel = os.path.relpath(p, root)
        why = gc_protected(g, p, rel)
        if why:
            ctx.skip(p, "gc_build_" + why)
            continue
        lst = os.lstat(p)
        if stat.S_ISLNK(lst.st_mode):
            out.append((p, rel, "hold", "build_output", "symlink_not_followed"))
            continue
        if not stat.S_ISDIR(lst.st_mode):
            out.append((p, rel, "hold", "build_output", "not_directory"))
            continue
        if gc_nested_repo(p, root, True):
            ctx.skip(p, "gc_build_nested_repo")
            continue
        if g["snap"] is None:
            out.append((p, rel, "hold", "build_output", "no_start_snapshot"))
            continue
        if gc_in_snapshot(rel, g["snap"]):
            ctx.skip(p, "gc_build_in_start_snapshot")
            continue
        tracked = gc_tracked(root, rel)
        if tracked is None:
            out.append((p, rel, "hold", "build_output", "git_unknown"))
            continue
        if tracked:
            ctx.skip(p, "gc_build_tracked")
            continue
        if lst.st_mtime < g["start"] or lst.st_ctime < g["start"]:
            ctx.skip(p, "gc_build_older_than_cycle")
            continue
        if p in st_state.wsl_used([p]):
            out.append((p, rel, "hold", "build_output", "in_use_wsl"))
            continue
        if aged_is_mnt(p):
            wb = st_state.win_block(p)
            if wb:
                out.append((p, rel, "hold", "build_output", wb))
                continue
        out.append((p, rel, "delete", "regen_build_output", "regen_build_output"))
    return out


def run_gc(ctx):
    a = ctx.args
    gc = {"cycle_start": None, "deleted": [], "quarantined": [], "held": [], "quarantine_dir": "",
          "blocked": "", "applied": False}
    ctx.report["gc"] = gc
    sess_dirs = gc_session_dirs(a)
    if not sess_dirs:
        gc["blocked"] = "session_dir_missing"
        ctx.skip(os.path.join(a.session_base, a.uuid), "gc_session_dir_missing")
        return
    sdir = sess_dirs[0]
    if not a.report:
        a.report = os.path.join(sdir, "logs", "gc_report.json")

    start = gc_cycle_start(sess_dirs)
    if start is None:
        gc["blocked"] = "no_cycle_start"
        return
    gc["cycle_start"] = iso(start)

    # 진행 중 보호 — apply 여도 변경 0(보고만)
    state_raw = read_small(os.path.join(sdir, "state"), 200)
    state_tok = (state_raw.split()[0] if state_raw and state_raw.split() else "").upper()
    status_raw = (read_small(os.path.join(sdir, "status"), 200) or "").upper()
    if state_tok not in GC_ACTIVE_STATES or "ROOF" in status_raw:
        gc["blocked"] = "in_progress(state=%s%s)" % (state_tok or "-", ",ROOF" if "ROOF" in status_raw else "")
    can_apply = ctx.apply and not gc["blocked"]

    project = resolve_project(a)
    root = gc_toplevel(project)
    if not root:
        gc["blocked"] = gc["blocked"] or "not_git"
        ctx.skip(project, "gc_not_git")
        return

    lib = gc_load_ledger_lib(ctx)
    snap = None
    if lib is not None:
        try:
            s = lib.load_snapshot(sess_dirs, root)
        except Exception as e:  # noqa: BLE001
            ctx.err("gc_load_snapshot: %s: %s" % (type(e).__name__, e))
            s = None
        if isinstance(s, dict) and isinstance(s.get("untracked"), list):
            try:
                fresh = abs(float(s.get("cycle_start")) - start) <= GC_SNAPSHOT_TOL_SEC
            except (TypeError, ValueError):
                fresh = False
            if fresh:
                snap = {x.strip("/") for x in s["untracked"] if isinstance(x, str) and x.strip("/")}
            else:
                ctx.skip(root, "gc_snapshot_stale")
    homes = []
    for h in (os.path.join(os.path.expanduser("~"), ".claude"), os.environ.get("CLAUDE_CONFIG_DIR") or ""):
        if h and os.path.exists(h):
            homes.append(h)
    g = {"root": root, "start": start, "snap": snap, "prefixes": gc_protect_prefixes(root),
         "homes": homes, "max_bytes": int(a.max_item_mb * 1024 * 1024)}

    # 후보 (L) 장부: ts ≥ 사이클 시작, 경로별 첫 op 가 create·mkdir, 지금 존재
    cands = {}  # rel -> source
    if lib is not None:
        try:
            entries = lib.load_entries(sess_dirs) or []
        except Exception as e:  # noqa: BLE001
            ctx.err("gc_load_entries: %s: %s" % (type(e).__name__, e))
            entries = []
        rows = []
        for e in entries:
            if not isinstance(e, dict):
                continue
            try:
                ts = float(e.get("ts"))
            except (TypeError, ValueError):
                continue
            p = e.get("path")
            if ts < start or not isinstance(p, str) or not os.path.isabs(p):
                continue
            rows.append((ts, os.path.normpath(p), str(e.get("op") or "")))
        rows.sort(key=lambda r: r[0])
        first = {}
        for _ts, p, op in rows:
            first.setdefault(p, op)
        for p, op in sorted(first.items()):
            if op not in GC_FIRST_OPS or not os.path.lexists(p):
                continue
            if not p.startswith(root + os.sep):
                continue
            cands.setdefault(os.path.relpath(p, root), "L")

    # 후보 (S) 자기 세션 worktree 일 때만: 지금 untracked 중 시작 스냅샷에 없는 항목
    if snap is not None and gc_own_worktree(a, root):
        try:
            ut = git_untracked(root)
        except (OSError, subprocess.SubprocessError) as e:
            ctx.err("gc_git_status_failed: %s" % e)
            ut = None
        for rel in ut or []:
            r = rel.rstrip("/")
            if r and not gc_in_snapshot(r, snap):
                cands.setdefault(r, "S")

    # 판정
    plan = []  # (abs, rel, action, kind, reason)
    for rel in sorted(cands):
        if ctx.out_of_time():
            break
        absp = os.path.join(root, rel)
        res = gc_judge(g, absp, rel)
        if res[0] == "skip":
            ctx.skip(absp, "gc_" + res[1])
        elif res[0] == "descend":
            if cands[rel] == "S":
                gc_walk_new_dir(ctx, g, absp, rel, plan)
            else:
                ctx.skip(absp, "gc_dir_not_regen")
        else:
            plan.append((absp, rel) + res)

    # 빌드 출력 차단 hook 이 이번 사이클에 새로 만든다고 기록한 경로(build_outputs.jsonl) — 앞에 두어 보류 판정보다 우선
    plan[:0] = gc_build_output_plan(ctx, g, sess_dirs)

    # 중복·하위 제거(삭제·보류 디렉터리 하위는 다시 처리하지 않음)
    plan.sort(key=lambda x: x[1])
    done_dirs = []
    seen = set()
    final = []
    for absp, rel, action, kind, reason in plan:
        if rel in seen or any(rel.startswith(d + "/") for d in done_dirs):
            continue
        seen.add(rel)
        if action in ("delete", "hold") and os.path.isdir(absp) and not os.path.islink(absp):
            done_dirs.append(rel)
        final.append((absp, rel, action, kind, reason))

    # 처분
    qdir = os.path.join(sdir, "gc_quarantine",
                        datetime.datetime.fromtimestamp(ctx.now).strftime("%Y%m%dT%H%M%S"))
    manifest = []
    for absp, rel, action, kind, reason in final:
        if ctx.out_of_time():
            break
        try:
            mt = os.lstat(absp).st_mtime
        except OSError:
            continue
        nbytes = tree_bytes(absp) if action in ("delete", "quarantine") else 0
        item = ctx.add("gc", absp, kind, nbytes, mt, reason, action)
        ent = {"path": absp, "reason": reason, "applied": False}
        if action == "delete":
            gc["deleted"].append(ent)
            if can_apply:
                ent["applied"] = ctx.delete(item, root)
        elif action == "quarantine":
            ent["dest"] = os.path.join(qdir, rel)
            gc["quarantined"].append(ent)
            if can_apply:
                ent["applied"] = gc_quarantine_move(ctx, item, absp, rel, qdir, manifest, reason)
        else:
            gc["held"].append(ent)
    if manifest:
        gc["quarantine_dir"] = qdir
        try:
            with open(os.path.join(qdir, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False, indent=1)
        except OSError as e:
            ctx.err("gc_manifest_write_failed: %s" % e)
    gc["applied"] = bool(can_apply)


# ─────────────────────────── aged 모드 ───────────────────────────
AGED_NAMES = {"bin", "obj", "target", "out", "logs", "publish", "dist", "build", "runs"}
AGED_SKIP_DIRS = {".git", "node_modules", "session-env", ".claude"}
AGED_MAX_DEPTH = 6
AGED_PORTS = (5180, 5220)
AGED_WIN_TIMEOUT = 30
AGED_RD_TIMEOUT = 120
AGED_GIT_CHUNK = 100
AGED_DEFAULT_REPORT = os.path.join(os.path.expanduser("~"), ".claude", "logs", "aged_report.json")
AGED_WIN_PS = (
    "$p=@(Get-CimInstance Win32_Process | Select-Object @{n='pid';e={$_.ProcessId}},"
    "@{n='exe';e={$_.ExecutablePath}},@{n='cmd';e={$_.CommandLine}});"
    "$l=@(Get-NetTCPConnection -State Listen | Select-Object @{n='port';e={$_.LocalPort}},"
    "@{n='pid';e={$_.OwningProcess}});"
    "@{processes=$p;listen=$l} | ConvertTo-Json -Depth 4 -Compress")
AGED_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\"'\s]+")


def aged_mnt_prefix():
    """시험용 HC_AGED_MNT_PREFIX 가 있으면 그 경로를 C: 드라이브(/mnt/c)로 취급한다."""
    v = os.environ.get("HC_AGED_MNT_PREFIX") or ""
    return os.path.realpath(v) if v else ""


def aged_win_path(p):
    """posix 경로 → Windows 경로(C:\\...). /mnt 아래가 아니면 None."""
    pre = aged_mnt_prefix()
    if pre and (p == pre or p.startswith(pre + os.sep)):
        return "C:\\" + p[len(pre):].lstrip(os.sep).replace("/", "\\")
    m = re.match(r"^/mnt/([A-Za-z])(?:/(.*))?$", p)
    if m:
        return m.group(1).upper() + ":\\" + (m.group(2) or "").replace("/", "\\")
    return None


def aged_posix_from_win(w):
    """Windows 경로 → posix 경로(변환 불가면 None)."""
    m = re.match(r"^([A-Za-z]):[\\/]*(.*)$", w or "")
    if not m:
        return None
    rest = m.group(2).replace("\\", "/")
    pre = aged_mnt_prefix()
    if pre and m.group(1).upper() == "C":
        return os.path.join(pre, rest) if rest else pre
    return "/mnt/" + m.group(1).lower() + ("/" + rest if rest else "")


def aged_is_mnt(p):
    return aged_win_path(p) is not None


def aged_git_root_of(path):
    """path(파일·폴더)에서 위로 올라가며 .git 이 있는 첫 폴더. 없으면 None."""
    cur = path if os.path.isdir(path) else os.path.dirname(path)
    while cur and cur != os.path.dirname(cur):
        if os.path.lexists(os.path.join(cur, ".git")):
            return os.path.realpath(cur)
        cur = os.path.dirname(cur)
    return None


class AgedState:
    """실행당 1회 수집하는 사용 중 정보(WSL /proc, Windows 프로세스·리스닝 포트)."""

    def __init__(self, ports):
        self.ports = tuple(ports) if ports else AGED_PORTS
        self._wsl = None
        self._win = None
        self.win_status = "not_needed"
        self.protected_roots = set()

    def wsl_paths(self):
        if self._wsl is not None:
            return self._wsl
        paths = set()
        me = os.getpid()
        try:
            pids = [x for x in os.listdir("/proc") if x.isdigit() and int(x) != me]
        except OSError:
            pids = []
        for pid in pids:
            base = "/proc/" + pid
            for link in ("cwd", "exe"):
                try:
                    paths.add(os.readlink(os.path.join(base, link)))
                except OSError:
                    pass
            try:
                for fd in os.listdir(base + "/fd"):
                    try:
                        paths.add(os.readlink(os.path.join(base, "fd", fd)))
                    except OSError:
                        pass
            except OSError:
                pass
            try:
                with open(base + "/cmdline", "rb") as f:
                    raw = f.read(65536)
                for tok in raw.split(b"\0"):
                    t = tok.decode("utf-8", "replace")
                    for v in (t, t.split("=", 1)[-1]):
                        if v.startswith("/"):
                            paths.add(v)
            except OSError:
                pass
        self._wsl = {p[:-10] if p.endswith(" (deleted)") else p for p in paths}
        return self._wsl

    def wsl_used(self, cands):
        """cands(절대경로 모음) 중 WSL 프로세스가 그 경로 또는 하위를 쓰는 것의 집합."""
        cs = set(cands)
        used = set()
        for p in self.wsl_paths():
            cur = p
            while cur and cur != "/":
                if cur in cs:
                    used.add(cur)
                cur = os.path.dirname(cur)
        return used

    def win(self):
        """Windows 수집 결과(dict) 또는 실패 시 None. 실행당 1회."""
        if self._win is not None or self.win_status in ("failed", "ok", "fixture"):
            return self._win
        try:
            fx = os.environ.get("HC_AGED_WIN_PROBE")
            if fx:
                with open(fx, "rb") as f:
                    raw = f.read()
                status = "fixture"
            else:
                r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", AGED_WIN_PS],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=AGED_WIN_TIMEOUT, shell=False)
                if r.returncode != 0:
                    raise OSError("powershell rc=%d" % r.returncode)
                raw = r.stdout
                status = "ok"
            data = json.loads(raw.decode("utf-8-sig", "replace").strip())
            procs = data.get("processes") or []
            listen = data.get("listen") or []
            if isinstance(procs, dict):
                procs = [procs]
            if isinstance(listen, dict):
                listen = [listen]
            texts, by_pid = [], {}
            for pr in procs:
                if not isinstance(pr, dict):
                    continue
                exe = str(pr.get("exe") or "")
                cmd = str(pr.get("cmd") or "")
                texts.append((exe + "\n" + cmd).lower().replace("/", "\\"))
                by_pid[str(pr.get("pid"))] = (exe, cmd)
            roots = set()
            for ln in listen:
                if not isinstance(ln, dict):
                    continue
                try:
                    port = int(ln.get("port"))
                except (TypeError, ValueError):
                    continue
                if port not in self.ports:
                    continue
                exe, cmd = by_pid.get(str(ln.get("pid")), ("", ""))
                for w in [exe] + AGED_WIN_PATH_RE.findall(cmd):
                    pp = aged_posix_from_win(w) if w else None
                    gr = aged_git_root_of(pp) if pp else None
                    if gr:
                        roots.add(gr)
            self.protected_roots = roots
            self._win = {"texts": texts}
            self.win_status = status
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            self._win = None
            self.win_status = "failed"
        return self._win

    def win_block(self, path):
        """/mnt 아래 path 의 Windows 쪽 사용 판정 → 건너뛸 사유(없으면 None)."""
        w = self.win()
        if w is None:
            return "win_probe_failed"
        rp = os.path.realpath(path)
        for root in self.protected_roots:
            if rp == root or rp.startswith(root + os.sep):
                return "protected_port_root"
        wp = (aged_win_path(path) or "").lower().replace("/", "\\")
        if not wp:
            return None
        for t in w["texts"]:
            i = t.find(wp)
            while i >= 0:
                nxt = t[i + len(wp):i + len(wp) + 1]
                if nxt in ("", "\\", "\"", "'", " ", ";", ",", "\n"):
                    return "in_use_win"
                i = t.find(wp, i + 1)
        return None


def aged_default_roots():
    out = []
    for base in (os.path.expanduser("~/Project"), "/mnt/c/DATA/Project"):
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        for n in names:
            d = os.path.join(base, n)
            if os.path.isdir(d) and not os.path.islink(d) and os.path.lexists(os.path.join(d, ".git")):
                out.append(d)
    return out


def aged_discover(ctx, root, found, skips):
    """root 아래에서 이름이 AGED_NAMES 인 디렉터리를 모은다(후보 아래로는 내려가지 않는다)."""
    wt_dir = os.path.join(root, ".claude", "worktrees")
    stack = [(root, 0)]
    while stack:
        if ctx.out_of_time():
            return False
        cur, depth = stack.pop()
        try:
            with os.scandir(cur) as it:
                ents = list(it)
        except OSError:
            continue
        for e in ents:
            try:
                is_link = e.is_symlink()
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            name = e.name
            if is_link:
                if name.lower() in AGED_NAMES:
                    skips.append((e.path, "symlink"))
                continue
            if not is_dir or e.path == wt_dir:
                continue
            if name.lower() in AGED_NAMES:
                found.append(e.path)
                continue
            if name in AGED_SKIP_DIRS or depth + 1 >= AGED_MAX_DEPTH:
                continue
            if os.path.lexists(os.path.join(e.path, ".git")):
                continue  # 다른 저장소는 그 저장소의 루트로 따로 본다
            stack.append((e.path, depth + 1))
    return True


def aged_wt_lib():
    libdir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "hooks", "lib"))
    if not os.path.isfile(os.path.join(libdir, "wt_lib.py")):
        return None
    try:
        if libdir not in sys.path:
            sys.path.insert(0, libdir)
        import wt_lib  # noqa: E402
        return wt_lib
    except Exception:  # noqa: BLE001 — 판정 불가면 worktree 는 보지 않는다(보수)
        return None


def aged_worktrees(ctx, root, skips):
    """root/.claude/worktrees/* → (실 worktree 경로 목록, 유령 폴더 목록)."""
    wt_dir = os.path.join(root, ".claude", "worktrees")
    real, ghost = [], []
    try:
        names = sorted(os.listdir(wt_dir))
    except OSError:
        return real, ghost
    wl = aged_wt_lib()
    if wl is None:
        ctx.err("aged_wt_lib_unavailable")
        return real, ghost
    try:
        common = wl.common_dir(root)
    except Exception:  # noqa: BLE001
        common = None
    complete = True
    for n in names:
        if ctx.out_of_time():  # worktree 마다 git 을 부르므로 예산을 지킨다(남은 것은 미탐색)
            complete = False
            break
        p = os.path.join(wt_dir, n)
        if os.path.islink(p) or not os.path.isdir(p):
            continue
        try:
            ok = wl.is_real_worktree(p, common)
        except Exception:  # noqa: BLE001
            skips.append((p, "worktree_unknown"))
            continue
        (real if ok else ghost).append(p)
    ctx.aged_wt_complete = complete
    return real, ghost


def aged_git_flags(git_root, rels, check_ignore=True):
    """(ignored 집합|None, tracked 집합|None) — rels 는 git_root 기준 상대경로."""
    ignored = set()
    tracked = set()
    try:
        if check_ignore and rels:
            inp = ("\0".join(rels) + "\0").encode("utf-8", "surrogateescape")
            r = subprocess.run(["git", "-C", git_root, "check-ignore", "-z", "--stdin"], input=inp,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, shell=False)
            if r.returncode not in (0, 1):
                ignored = None
            else:
                ignored = {x.decode("utf-8", "surrogateescape") for x in r.stdout.split(b"\0") if x}
        for i in range(0, len(rels), AGED_GIT_CHUNK):
            chunk = rels[i:i + AGED_GIT_CHUNK]
            r = subprocess.run(["git", "-C", git_root, "ls-files", "-z", "--"] + [":(literal)" + x for x in chunk],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, shell=False)
            if r.returncode != 0:
                return ignored, None
            for f in r.stdout.split(b"\0"):
                if not f:
                    continue
                cur = f.decode("utf-8", "surrogateescape")
                while cur:
                    tracked.add(cur)
                    cur = os.path.dirname(cur)
    except (OSError, subprocess.SubprocessError):
        return None, None
    return ignored, tracked


def aged_scan(ctx, path, cutoff):
    """트리 한 번 걷기 → (status, 최대 mtime, 바이트). status: ok|recent|nested|budget."""
    best = 0.0
    total = 0
    n = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            st = os.lstat(cur)
        except OSError:
            continue
        if st.st_mtime > best:
            best = st.st_mtime
        if st.st_mtime > cutoff:
            return "recent", best, total
        total += st.st_size
        n += 1
        if n % 2000 == 0 and ctx.out_of_time():  # 파일 수가 많은 평탄한 트리도 예산을 지킨다
            return "budget", best, total
        if not stat.S_ISDIR(st.st_mode):
            continue
        try:
            with os.scandir(cur) as it:
                for e in it:
                    if e.name == ".git":
                        return "nested", best, total
                    stack.append(e.path)
        except OSError:
            pass
    return "ok", best, total


def aged_rd_fallback(path):
    """\\?\\ 접두사 cmd.exe rd. 시험은 HC_AGED_RD_CMD 로 대체 명령을 지정한다."""
    wp = aged_win_path(path)
    if not wp:
        return False
    base = shlex.split(os.environ.get("HC_AGED_RD_CMD") or "cmd.exe")
    cmd = base + ["/c", "rd", "/s", "/q", "\\\\?\\" + wp]
    try:
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=AGED_RD_TIMEOUT,
                       shell=False, cwd=os.path.dirname(path) or None)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def aged_delete(item):
    """선택·재판정을 통과한 후보 1건 삭제 → deleted|partial|failed."""
    p = item["path"]
    if os.path.islink(p) or not os.path.isdir(p) or not parent_inside(p, item["root"]):
        return "failed"
    shutil.rmtree(p, ignore_errors=True)
    if not os.path.lexists(p):
        return "deleted"
    aged_rd_fallback(p)
    if not os.path.lexists(p):
        return "deleted"
    return "partial" if tree_bytes(p) < item["bytes"] else "failed"


def aged_load_select(path):
    out = set()
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for ln in f:
            ln = ln.strip()
            if ln and not ln.startswith("#"):
                out.add(os.path.realpath(ln))
    return out


def run_aged(ctx):
    a = ctx.args
    ag = {"roots": [], "candidates": [], "skipped": [], "deleted": [], "failed": [], "total_bytes": 0,
          "win_probe": "not_needed", "budget_exceeded": False, "applied": bool(ctx.apply),
          "incomplete": False, "unexplored_roots": [], "unjudged": []}
    ctx.report["aged"] = ag
    if not a.report:
        a.report = AGED_DEFAULT_REPORT
    select = aged_load_select(a.select) if a.select else None
    roots = [os.path.realpath(r) for r in (a.root or [])] or aged_default_roots()
    st = AgedState(a.protect_port)
    now = ctx.now

    def skip(path, reason):
        ag["skipped"].append({"path": path, "reason": reason})

    # 1) 항목 수집(루트별) — kind·기준 일수·git 루트를 붙인다
    items = []
    unexplored = []
    for ri, root in enumerate(roots):
        if ctx.out_of_time():
            unexplored.extend(roots[ri:])
            break
        if not os.path.isdir(root) or not os.path.lexists(os.path.join(root, ".git")):
            skip(root, "root_missing_or_not_git")
            continue
        ag["roots"].append(root)
        sk = []
        found = []
        done = aged_discover(ctx, root, found, sk)
        for p in found:
            items.append({"path": p, "kind": "artifact", "days": a.aged_days, "git_root": root, "root": root})
        ctx.aged_wt_complete = True
        real, ghost = aged_worktrees(ctx, root, sk)
        done = done and ctx.aged_wt_complete
        for w in real:
            found = []
            done = aged_discover(ctx, w, found, sk) and done
            for p in found:
                items.append({"path": p, "kind": "worktree_artifact", "days": a.wt_days, "git_root": w, "root": w})
        for g in ghost:
            items.append({"path": g, "kind": "ghost_worktree", "days": a.wt_days, "git_root": root,
                          "root": os.path.join(root, ".claude", "worktrees")})
        for p, why in sk:
            skip(p, why)
        if not done:
            unexplored.append(root)
        if os.environ.get("HC_AGED_ROOT_DELAY"):  # 시험용: 루트 하나를 끝낸 뒤 지연시켜 예산 초과를 재현
            time.sleep(float(os.environ["HC_AGED_ROOT_DELAY"]))
    # 판정 단계는 탐색과 별도 예산(--aged-grace)을 쓴다. 탐색이 상한을 넘겼어도 모은 후보를 버리지 않는다
    if a.budget > 0:
        ctx.budget = Budget(a.aged_grace)
    unjudged = []
    if select is not None:
        items = [it for it in items if os.path.realpath(it["path"]) in select]

    # 2) 값싼 판정: 링크·cargo 소유·git ignored/tracked
    live = []
    for it in items:
        p = it["path"]
        if os.path.islink(p) or not os.path.isdir(p):
            skip(p, "not_real_dir")
            continue
        if it["kind"] != "ghost_worktree" and os.path.basename(p).lower() == "target" and not aged_is_mnt(p):
            skip(p, "owned_by_cargo_cleanup")
            continue
        live.append(it)
    by_root = {}
    for it in live:
        by_root.setdefault(it["git_root"], []).append(it)
    passed = []
    gl = list(by_root.items())
    for gi, (gr, group) in enumerate(gl):
        if ctx.out_of_time():
            for _gr, grp in gl[gi:]:
                unjudged.extend(i["path"] for i in grp)
            break
        normal = [it for it in group if it["kind"] != "ghost_worktree"]
        ghosts = [it for it in group if it["kind"] == "ghost_worktree"]
        for sub, chk in ((normal, True), (ghosts, False)):
            if not sub:
                continue
            rels = [os.path.relpath(it["path"], gr) for it in sub]
            ignored, tracked = aged_git_flags(gr, rels, check_ignore=chk)
            for it, rel in zip(sub, rels):
                if tracked is None or (chk and ignored is None):
                    skip(it["path"], "git_unknown")
                elif rel in tracked:
                    skip(it["path"], "tracked")
                elif chk and rel not in ignored:
                    skip(it["path"], "not_ignored")
                else:
                    passed.append(it)

    # 3) 사용 중(WSL)·Windows 사용 중·노화·중첩 저장소
    used = st.wsl_used([it["path"] for it in passed])
    for pi, it in enumerate(passed):
        if ctx.out_of_time():
            ag["budget_exceeded"] = True
            unjudged.extend(i["path"] for i in passed[pi:])
            break
        p = it["path"]
        if p in used:
            skip(p, "in_use_wsl")
            continue
        if aged_is_mnt(p):
            why = st.win_block(p)
            if why:
                skip(p, why)
                continue
        status, mt, nbytes = aged_scan(ctx, p, now - it["days"] * DAY)
        if status == "budget":
            ag["budget_exceeded"] = True
            unjudged.extend(i["path"] for i in passed[pi:])
            break
        if status == "recent":
            skip(p, "recent")
            continue
        if status == "nested":
            skip(p, "nested_repo")
            continue
        it["bytes"] = int(nbytes)
        it["max_mtime"] = iso(mt) if mt else ""
        it["reason"] = "aged_%dd" % it["days"]
        ag["candidates"].append({"path": p, "kind": it["kind"], "bytes": it["bytes"],
                                 "max_mtime": it["max_mtime"], "reason": it["reason"]})
        it["_ok"] = True
    ag["win_probe"] = st.win_status
    ag["budget_exceeded"] = bool(ag["budget_exceeded"] or ctx.budget.hit or ctx.report["budget_exceeded"])
    ag["unexplored_roots"] = unexplored
    ag["unjudged"] = unjudged
    ag["incomplete"] = bool(unexplored or unjudged)
    ag["total_bytes"] = sum(c["bytes"] for c in ag["candidates"])

    # 4) 삭제 — --select 에 있고 위 재판정을 통과한 것만
    if ctx.apply and select is not None:
        for it in passed:
            if not it.get("_ok"):
                continue
            res = aged_delete(it)
            ent = {"path": it["path"], "result": res, "bytes": it["bytes"]}
            if res == "deleted":
                ag["deleted"].append(ent)
            else:
                ag["failed"].append(ent)
                if res == "partial":
                    ag["deleted"].append(ent)
    if st.win_status == "failed":
        ctx.err("aged_win_probe_failed")


# ─────────────────────────── 출력·로그 ───────────────────────────
def human(n):
    n = float(n)
    for u in ("B", "K", "M", "G"):
        if n < 1024 or u == "G":
            return ("%d%s" % (n, u)) if u == "B" else ("%.1f%s" % (n, u))
        n /= 1024.0


def print_summary(ctx):
    r = ctx.report
    print("[harness_cleanup] mode=%s scopes=%s elapsed=%.2fs budget_exceeded=%s auto_disabled=%s errors=%d"
          % (r["mode"], ",".join(r["scopes"]), r["elapsed_sec"], r["budget_exceeded"],
             r["auto_disabled"], len(r["errors"])))
    print("%-22s %8s %10s" % ("분류", "건수", "용량"))
    for k in sorted(r["totals"]):
        t = r["totals"][k]
        print("%-22s %8d %10s" % (k, t["count"], human(t["bytes"])))
    ta = r.get("test_artifacts")
    if ta:
        print("test_artifacts removed=%s remaining=%s unowned_new=%s bytes=%s rc=%s"
              % (ta["removed"], ta["remaining"], ta["unowned_new"], ta["bytes"], ta["rc"]))
    g = r.get("gc")
    if g:
        print("GC deleted=%d quarantined=%d held=%d" % (len(g["deleted"]), len(g["quarantined"]), len(g["held"])))
        if g.get("blocked"):
            print("  gc blocked: %s" % g["blocked"])
    ag = r.get("aged")
    if ag:
        print("AGED candidates=%d bytes=%d deleted=%d" % (len(ag["candidates"]), ag["total_bytes"],
                                                          sum(1 for d in ag["deleted"] if d.get("result") == "deleted")))
        print("  win_probe=%s skipped=%d failed=%d budget_exceeded=%s incomplete=%s unexplored=%d unjudged=%d"
              % (ag["win_probe"], len(ag["skipped"]), len(ag["failed"]), ag["budget_exceeded"],
                 str(ag["incomplete"]).lower(), len(ag["unexplored_roots"]), len(ag["unjudged"])))
        for c in sorted(ag["candidates"], key=lambda c: c["bytes"], reverse=True)[:20]:
            print("  %-17s %9s  %s" % (c["kind"], human(c["bytes"]), c["path"]))
    top = sorted(r["candidates"], key=lambda c: c["bytes"], reverse=True)[:20]
    if top:
        print("상위 %d건:" % len(top))
        for c in top:
            print("  %-11s %-8s %9s  %s" % (c["action"], c["scope"], human(c["bytes"]), c["path"]))
    for s in r["skipped"][:10]:
        print("  skip %s: %s" % (s["reason"], s["path"]))
    for e in r["errors"][:10]:
        print("  error %s" % e)


def write_log(path, ctx, rc):
    r = ctx.report
    cnt = sum(1 for c in r["candidates"] if c["action"] == "delete")
    byt = sum(c["bytes"] for c in r["candidates"] if c["action"] == "delete")
    line = "%s %s %s %d %d %.2f %d\n" % (iso(time.time()), r["mode"], ",".join(r["scopes"]) or "-",
                                       cnt, byt, r["elapsed_sec"], rc)
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
        if os.path.getsize(path) > LOG_MAX_BYTES:
            with open(path, "rb") as f:
                f.seek(-LOG_KEEP_BYTES, os.SEEK_END)
                tail = f.read()
            nl = tail.find(b"\n")
            if nl >= 0:
                tail = tail[nl + 1:]
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(tail)
            os.replace(tmp, path)
    except OSError:
        pass


# ─────────────────────────── 인자 ───────────────────────────
def build_parser():
    home = os.path.expanduser("~")
    p = argparse.ArgumentParser(description="하네스 임시 파일 판정·승격·정리(dry-run 기본)")
    p.add_argument("--scope", required=True, choices=["self", "sessions", "repo", "tmp", "emulator", "gc", "aged", "all"])
    p.add_argument("--uuid")
    p.add_argument("--project")
    p.add_argument("--promote", action="store_true")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--auto", action="store_true")
    p.add_argument("--enable-auto", action="store_true")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--budget", type=float, default=0.0)
    p.add_argument("--max-dirs", type=int, default=0)
    p.add_argument("--include-candidates", action="store_true")
    p.add_argument("--purge-plans", action="store_true")
    p.add_argument("--report")
    p.add_argument("--fail-open", action="store_true")
    p.add_argument("--session-base", default=os.path.join(home, ".claude", "session-env"))
    p.add_argument("--registry-dir", action="append")
    p.add_argument("--profile-glob", default="/tmp/cc-*")
    p.add_argument("--tmp-dir", default="/tmp")
    p.add_argument("--marker", default=os.path.join(home, ".claude", "logs", "harness_cleanup_auto.enabled"))
    p.add_argument("--log-file", default=os.path.join(home, ".claude", "logs", "harness_cleanup.log"))
    p.add_argument("--avd-home", action="append",
                   help="emulator: 삭제 허용 AVD 홈(반복 가능, Windows 경로 허용). ANDROID_AVD_HOME·INFRA.md avd_home: 와 함께 신뢰 홈")
    p.add_argument("--user-avd-glob", action="append",
                   help="emulator: 보고 전용 사용자 AVD 홈 glob(기본 /mnt/c/Users/*/.android/avd, ~/.android/avd)")
    p.add_argument("--tasklist-cmd", default="tasklist.exe",
                   help="emulator: 실행 중 에뮬레이터 확인 명령(확인 불가면 삭제 안 함)")
    p.add_argument("--proc-root", default="/proc",
                   help="emulator: 리눅스 프로세스 목록 루트(기본 /proc, 시험은 가짜 proc 로 격리)")
    p.add_argument("--now", type=float)
    p.add_argument("--test-artifacts", default=TEST_ARTIFACTS_SCRIPT,
                   help="self 모드 끝에 부를 test_artifacts.py 경로(빈 문자열이면 sweep 생략)")
    p.add_argument("--quarantine-days", type=int, default=SELF_GC_QUARANTINE_DAYS,
                   help="self: gc_quarantine/<ts>/ 보존 일수(기본 7)")
    p.add_argument("--max-item-mb", type=float, default=20.0,
                   help="gc: 격리 이동 대상 1건 크기 상한(MB). 넘으면 hold(too_large)")
    p.add_argument("--root", action="append",
                   help="aged: 점검할 저장소 루트(반복 가능). 없으면 ~/Project/*·/mnt/c/DATA/Project/* 중 .git 이 있는 폴더")
    p.add_argument("--aged-days", type=int, default=14, help="aged: 이 일수 이상 미변경이어야 후보(기본 14)")
    p.add_argument("--wt-days", type=int, default=3, help="aged: worktree 안 산출물·유령 worktree 기준 일수(기본 3)")
    p.add_argument("--protect-port", type=int, action="append",
                   help="aged: 이 포트를 리스닝하는 프로세스가 속한 저장소 루트는 통째로 제외(반복 가능, 기본 5180·5220)")
    p.add_argument("--aged-budget", type=float, default=150.0,
                   help="aged: 탐색 시간 상한 초(기본 150). --budget 을 주면 그 값이 우선, 0 이하면 무제한")
    p.add_argument("--aged-grace", type=float, default=120.0,
                   help="aged: 후보 판정(git·사용 중·노화 걷기) 단계의 별도 시간 상한 초(기본 120)")
    p.add_argument("--select", help="aged: --apply 때 지울 경로 목록 파일(한 줄 1경로, dry-run 보고서의 candidates 경로)")
    return p


def validate(p, a):
    if a.uuid is not None and not UUID_RE.fullmatch(a.uuid):
        p.error("--uuid 형식이 UUID 가 아닙니다")
    if a.scope == "self" and not a.uuid:
        p.error("--scope self 는 --uuid 가 필요합니다")
    if a.scope == "gc" and not a.uuid:
        p.error("--scope gc 는 --uuid 가 필요합니다")
    if a.quarantine_days < 1:
        p.error("--quarantine-days 는 1 이상이어야 합니다")
    if a.max_item_mb <= 0:
        p.error("--max-item-mb 는 0 보다 커야 합니다")
    if a.days < 1:
        p.error("--days 는 1 이상이어야 합니다")
    if a.max_dirs < 0 or a.budget < 0:
        p.error("--max-dirs/--budget 은 0 이상이어야 합니다")
    if a.aged_days < 1 or a.wt_days < 1:
        p.error("--aged-days/--wt-days 는 1 이상이어야 합니다")
    if a.scope == "aged" and a.apply and not a.select:
        p.error("apply_requires_select: aged 의 --apply 는 --select 파일(지울 경로 목록)이 필요합니다")
    if a.select is not None and not os.path.isfile(a.select):
        p.error("--select 파일이 없습니다: %s" % a.select)


def run(ctx):
    a = ctx.args
    scopes = ["sessions", "repo", "tmp", "emulator"] if a.scope == "all" else [a.scope]
    ctx.report["scopes"] = scopes
    fns = {"self": run_self, "sessions": run_sessions, "repo": run_repo, "tmp": run_tmp,
           "emulator": run_emulator, "gc": run_gc, "aged": run_aged}
    for s in scopes:
        # self 는 내부 루프가 예산을 스스로 지키고, 끝의 test_artifacts sweep 은 예산 초과여도 최소 시간을 보장한다
        if s != "self" and ctx.out_of_time():
            break
        fns[s](ctx)
    if a.enable_auto and ctx.apply and not ctx.report["errors"]:
        os.makedirs(os.path.dirname(a.marker) or ".", exist_ok=True)
        with open(a.marker, "w", encoding="utf-8") as f:
            f.write(iso(time.time()) + "\n")
        ctx.report["auto_enabled"] = True


def main(argv=None):
    p = build_parser()
    a = p.parse_args(argv)
    validate(p, a)
    a.session_base = os.path.abspath(a.session_base)
    if a.scope == "aged" and a.budget == 0:
        a.budget = max(0.0, a.aged_budget)
    ctx = Ctx(a)
    rc = 0
    t0 = time.monotonic()
    try:
        run(ctx)
    except Exception as e:  # noqa: BLE001 — fail-open 경로에서 전부 잡는다
        ctx.err("exception: %s: %s" % (type(e).__name__, e))
        rc = 0 if a.fail_open else 1
    ctx.report["elapsed_sec"] = round(time.monotonic() - t0, 3)
    ctx.report["budget_exceeded"] = ctx.report["budget_exceeded"] or ctx.budget.hit
    if a.report:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(a.report)), exist_ok=True)
            with open(a.report, "w", encoding="utf-8") as f:
                json.dump(ctx.report, f, ensure_ascii=False, indent=1)
        except OSError as e:
            ctx.err("report_write_failed: %s" % e)
            if not a.fail_open:
                rc = rc or 1
    try:
        print_summary(ctx)
    except Exception:  # noqa: BLE001
        pass
    write_log(a.log_file, ctx, rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
