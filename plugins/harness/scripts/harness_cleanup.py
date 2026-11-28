# 하네스 임시 파일을 판정·승격·정리하는 단일 스크립트(dry-run 기본)
"""하네스 임시 파일 정리 + 영속 보관 승격.

범위(--scope)
  self      자기 세션(--uuid) — 재사용 산출물 승격(--promote) 후 임시 파일 정리(work/ 통째·중괄호 리터럴 빈 폴더 포함)
  sessions  죽은 세션(등록부 pid 생존 집합에 없음 + 트리 mtime --days(기본 30) 이상) 의 허용 목록 하위 항목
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
  budget    자기 세션(--uuid) work/ 크기 측정(경고 --warn-gb·상한 --cap-gb, 경고형)과 끝난 팀원(완료·conv 일치·60초 경과·
            agent_keep 없음·이후 활동 없음)의 work/tmp/<단계>/<팀원>/·work/<팀원>/ 즉시 정리. 보존 목록은 지우지 않는다.
            결과는 <세션>/logs/work_budget.json(--apply 때). 명시 호출 전용(all 미포함)
  convlog   대화 기록 폴더(--conv-root, 기본 ~/.claude/projects)에서 --days(기본 7)일 넘은 대화 기록 정리. 프로젝트 폴더 안의
            '<세션ID>.jsonl + <세션ID>/' 를 1건으로 묶어 묶음 안 최신 mtime 으로 판정하고 통째로 지운다. 보호 사유(keep_list·
            live_process·live_session·in_use·symlink_member·unknown_member·recent·latest_in_project·latest_in_project_role·project_symlink)가 하나라도 있으면
            남기고 사유별로 보고한다. 등록부·proc·보호 목록 파일을 못 읽으면 후보 0건(fail-closed). 파일 내용은 읽지 않는다.
            명시 호출 전용(all 미포함). --apply 가 없으면 파일 시스템을 바꾸지 않는다.
  work      하네스 홈 work/<실행기 ID>/ 중 죽은 것(등록부 생존 세션·명부·실행기 설정 폴더 어디에도 안 걸림 +
            트리 mtime --days(기본 30) 이상, .harness_keep 표식 없음)과 session-env 의 끊긴 링크(대상 work/<ID>/env/<UUID> 소멸).
            새 대상이라 별도 승인 표식(--work-marker)이 없으면 --apply 여도 삭제 0(보고만). 링크는 따라가지 않고 링크만 지운다.
            명시 호출 전용(all 미포함).
  all       sessions + repo + tmp + emulator (self·gc·aged 미포함)

--b9-dry-run(--scope 없이 단독) B9 이동 계획만 보고한다. 저장소별 .claude/archive 를 <하네스 홈>/archive/<프로젝트>/ 로
            복사할 계획의 건수 대조(원본 파일 수 = 계획 수·대상 충돌 0 이면 archive_match=1, INDEX.jsonl 대조는 참고값),
            ~/.claude 의 캐시·기록·백업·공유 상태 이동 후보, 저장소 .claude 잔여물 격리 후보, /tmp/cc-<ID> 고아 후보
            (프로세스 환경·등록부 생존 없음 + 1일 넘음), 죽은 등록 수를 낸다. 삭제·이동 0 이고 로그도 쓰지 않는다(--report 만).
            설정 폴더별·원자 재기록 단일 파일 11개(B9_ATOMIC_KEEP)는 후보에서 빼고 제자리에 둔다.
--b9-apply --approval <승인 json> --report <보고서>(단독) 승인 선택지(A·B·D) 범위만 옮긴다. 첫 단계로 전역 git 무시 파일에
            .claude/archive 1줄을 더하고, 같은 파일시스템 항목은 rename + 옛 위치 호환 링크, 다른 파일시스템 archive 는
            복사·건수·sha 대조 뒤 원본을 저장소 밖 격리 폴더(--b9-quarantine-base)로 rename 하고 링크를 둔다. 삭제 0,
            session-env·살아 있는 /tmp/cc-<ID>·git 추적 파일은 건드리지 않는다. C(보류) 답이면 거부(rc 3).
--b9-rollback <보고서>(단독) 링크를 걷고 원위치로 되돌린다. 이동 뒤 새 위치에 생긴 파일도 옮기고, 이름이 겹치면 그 항목만
            거부한다(rc 5). 전역 git 무시 1줄은 남긴다.

gc 는 세션 build_outputs.jsonl(빌드 출력 차단 hook 이 새로 만든다고 기록한 경로)도 읽어, 이번 사이클이 만든 것으로
증명되는 미추적 빌드 출력만 회수한다(regen_build_output). 하나라도 불명이면 hold 이다.

--apply 가 없으면 dry-run 이다. dry-run 은 파일 시스템을 바꾸지 않는다(승격도 하지 않는다).
보고서(--report)·로그 파일(--log-file)만 쓴다.

판정 규칙은 모두 이 파일 안에 있다. 셸 명령은 repo·gc 범위의 git 조회와 emulator 범위의
tasklist.exe(실행 중 에뮬레이터 확인) 뿐이다(shell=False).
타 세션 파일 내용은 읽지 않는다. 등록부(sessions/*.json)는 공용 레지스트리다.
"""

import argparse
import collections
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
import tempfile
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

# 새 하네스 상태 위치(B3 상태 분리, ADR-092) — 정리 대상 인식에만 쓴다(삭제하지 않고 보호·보고한다).
#   프로젝트 하네스 폴더 <저장소>/.harness/ 와 하네스 홈의 logs·cache·quarantine(경로 해석 모듈 harness_paths 가 정한다).
HARNESS_PROJECT_DIR = ".harness"
HARNESS_STATE_KINDS = ("logs", "cache", "quarantine")


def _load_harness_paths():
    """저장소 .claude/hooks/lib/harness_paths.py 를 경로로 적재한다(sys.path 무변경, 호출마다 새 문맥)."""
    import importlib.util
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "lib", "harness_paths.py")
    spec = importlib.util.spec_from_file_location("_hc_harness_paths", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def self_dir_ok(uuid, sdir, base):
    """자기 세션 폴더 판정. base 안 실폴더이거나, 링크면 harness_paths.session_dir()(허용 실체 루트 집합 —
    session-env 실폴더 또는 하네스 홈 work/<실행기 ID>/env/<UUID>)가 받아 준 같은 실체일 때만 참."""
    if inside(sdir, base):
        return True
    try:
        hp = _load_harness_paths()
        hp.init(uuid=uuid)
        return os.path.realpath(hp.session_dir(uuid)) == os.path.realpath(sdir)
    except Exception:
        return False


def harness_state_locations(home=None):
    """새 하네스 상태 위치 {logs, cache, quarantine} 절대경로. home 은 dev 모드 명시 인자(시험용).
    해석 모듈이 없거나 실패하면 빈 dict(그때는 인식만 빠지고 기존 동작 그대로다)."""
    try:
        hp = _load_harness_paths()
        if home:
            hp.init(home=home)
        h = hp.harness_home()
        return {"logs": os.path.join(h, "logs"), "cache": hp.cache_dir(), "quarantine": hp.quarantine_dir()}
    except Exception:
        return {}


_HS_REALS = None


def harness_state_reals():
    """harness_state_locations() 의 실경로 목록(프로세스당 1회 계산)."""
    global _HS_REALS
    if _HS_REALS is None:
        _HS_REALS = [os.path.realpath(p) for p in harness_state_locations().values() if p]
    return _HS_REALS


def is_harness_state_path(p, reals=None):
    """p 가 새 하네스 상태 위치(하네스 홈 logs·cache·quarantine 또는 프로젝트 .harness 폴더) 자신이거나 그 아래인가."""
    rp = os.path.realpath(p)
    for r in (harness_state_reals() if reals is None else reals):
        if rp == r or rp.startswith(r.rstrip(os.sep) + os.sep):
            return True
    parts = rp.split(os.sep)
    return HARNESS_PROJECT_DIR in parts


# repo 모드
REPO_HARD_EXCLUDE = (".claude/hooks/logs/", ".claude/hooks/backup/", ".claude/hooks/lib/", ".git/",
                     HARNESS_PROJECT_DIR + "/")
REPO_REPORT_ONLY = (".claude/hooks/backup/",)
REPO_TMP_DIR_RE = re.compile(r"^\.claude/tmp_[^/]+$")
REPO_CANDIDATE_RE = re.compile(r"^\.claude/hooks/candidates/([^/]+)$")
REPO_CANDIDATE_DAYS = 14
REPO_TMP_ENTRY_DAYS = 7

# tmp 모드
TMP_GLOBS = ("pload_out*.txt", "oload_out*.txt", "hook_tb.*")
TMP_EXCLUDE_PREFIX = ("cc-", "claude-", "tmux-")
TMP_DAYS = 7

# 죽은 세션 회수 기준(일) — sessions·work 범위의 --days 기본값, finish 의 sessions 단계, B9 선택지 B·D 의 죽은 등록 기준.
# 사용자 결정 2026-11-28: 7일 → 30일로 되돌림(ADR-085 결정 5 변경). 대화 기록(convlog)은 별도 결정이라 CONVLOG_DAYS 를 따른다.
DEAD_SESSION_DAYS = 30
CONVLOG_DAYS = 7  # convlog 범위 --days 기본값(사용자 결정 2026-11-24, 대화 기록 7일 초과분)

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


def live_session_ids(registry_dirs, bad=None):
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
                if bad is not None:
                    bad.append(n)  # 깨진 등록부 항목(판정은 그대로 진행, 건수만 보고)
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
    if not self_dir_ok(a.uuid, sdir, base):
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


# ─────────────────────────── work 모드(B8 회수 경로) ───────────────────────────
WORK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
WORK_APPROVAL_NAME = "harness_cleanup_work.approved"  # 하네스 홈 state/ 아래, 사용자 dry-run 확인 뒤 생기는 별도 승인 표식


def work_root_default():
    """하네스 홈 work 폴더(해석 모듈 기준). 실패하면 빈 문자열."""
    try:
        return os.path.join(_load_harness_paths().harness_home(), "work")
    except Exception:
        return ""


def work_alive_reason(path, wid, live, ledger_dir, a):
    """work/<ID> 가 살아 있다고 볼 사유(없으면 빈 문자열). 판단이 서지 않으면 살아 있는 쪽으로 기운다."""
    envd = os.path.join(path, "env")
    try:
        sids = [n for n in os.listdir(envd) if UUID_RE.fullmatch(n)]
    except FileNotFoundError:
        sids = []
    except OSError:
        return "env_unreadable"
    if a.uuid and a.uuid in sids:
        return "self_session"
    if any(s in live for s in sids):
        return "live_session"
    if any(s in set(a.keep_session or []) for s in sids):
        return "keep_session"
    led = os.path.join(ledger_dir, wid + ".jsonl")
    if os.path.lexists(led):
        try:
            with open(led, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = re.search(r'"sid"\s*:\s*"([0-9a-f-]{36})"', line)
                    if m and m.group(1) in live:
                        return "live_ledger"
        except OSError:
            return "ledger_unreadable"
    # 실행기 설정 폴더가 남아 있으면(실행기 생존 또는 /tmp 고아 — 고아 회수는 B9 tmpcfg 범위) 보류한다
    pg = a.profile_glob or "/tmp/cc-*"
    if os.path.lexists(os.path.join(os.path.dirname(pg), "cc-" + wid)):
        return "launcher_dir_present"
    return ""


def run_work(ctx):
    """하네스 홈 work/<실행기 ID>/ 중 죽은 것과 session-env 의 끊긴 링크(대상이 work/<ID>/env/<UUID>)를 회수 후보로 낸다.

    죽음 판정은 등록부 생존 세션·명부(ledger)·실행기 설정 폴더 어디에도 걸리지 않고 트리 mtime 이 --days 이상인 것.
    새 대상이므로 sessions 승인 표식(--marker)으로는 지우지 않는다. 별도 승인 표식(--work-marker, 기본
    <하네스 홈>/state/harness_cleanup_work.approved)이 없으면 --apply 여도 삭제 0 이고 action=report_no_approval 로 보고만 한다.
    """
    a = ctx.args
    root = a.work_root or work_root_default()
    rep = {"root": root, "approved": False, "marker": "", "candidates": 0, "dangling_links": 0,
           "deleted": 0, "held": []}
    ctx.report["work"] = rep
    if not root or os.path.islink(root) or not os.path.isdir(root):
        ctx.skip(root or "-", "work_root_missing")
        return
    marker = a.work_marker or os.path.join(os.path.dirname(root), "state", WORK_APPROVAL_NAME)
    approved = os.path.isfile(marker) and not os.path.islink(marker)
    rep["approved"], rep["marker"] = approved, marker
    act = "delete" if approved else "report_no_approval"
    reg_dirs = a.registry_dir if a.registry_dir else default_registry_dirs(a)
    live = live_session_ids(reg_dirs)
    if live is None:
        ctx.err("registry_unreadable: work scope aborted (fail-closed) dirs=%s" % reg_dirs)
        return
    ledger_dir = os.path.join(os.path.dirname(root), "ledger")
    cutoff = ctx.now - a.days * DAY
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError as e:
        ctx.err("work_root_unreadable: %s" % e)
        return
    for e in entries:
        if ctx.out_of_time():
            break
        if not WORK_ID_RE.fullmatch(e.name) or e.is_symlink() or not e.is_dir(follow_symlinks=False):
            continue
        why = work_alive_reason(e.path, e.name, live, ledger_dir, a)
        if not why:
            mk = budget_scan_marks(e.path, time.monotonic() + 5.0, 20000, max_depth=3, want_git=False)
            why = "keep_marker" if mk == "keep" else ("mark_scan_incomplete" if mk is None else "")
        if not why and walk_max_mtime(e.path, cutoff) > cutoff:
            why = "recent"
        if why:
            rep["held"].append({"path": e.path, "reason": why})
            continue
        item = ctx.add("work", e.path, "work_dir", tree_bytes(e.path), lmtime(e.path), "dead_work_%dd" % a.days, act)
        rep["candidates"] += 1
        if approved and ctx.delete(item, root):
            rep["deleted"] += 1
    # 끊긴 링크: session-env/<UUID> 링크의 대상이 <root>/<ID>/env/<UUID> 꼴이고 이미 없다 — 링크만 지운다
    bases = [a.session_base]
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg:
        bases.append(os.path.join(cfg, "session-env"))
    seen = set()
    rroot = os.path.realpath(root)
    for b in bases:
        try:
            it = list(os.scandir(b))
        except OSError:
            continue
        for e in it:
            if not UUID_RE.fullmatch(e.name) or not e.is_symlink() or e.name == a.uuid:
                continue
            try:
                tgt = os.readlink(e.path)
            except OSError:
                continue
            tgt = os.path.normpath(os.path.join(os.path.dirname(e.path), tgt))
            envd = os.path.dirname(tgt)
            idd = os.path.dirname(envd)
            shaped = (os.path.basename(tgt) == e.name and os.path.basename(envd) == "env"
                      and WORK_ID_RE.fullmatch(os.path.basename(idd)) is not None
                      and os.path.realpath(os.path.dirname(idd)) == rroot)
            if not shaped or os.path.lexists(tgt) or e.name in live:
                continue
            k = os.path.abspath(e.path)
            if k in seen:
                continue
            seen.add(k)
            item = ctx.add("work", e.path, "dangling_link", 0, lmtime(e.path), "dangling_work_link", act)
            rep["dangling_links"] += 1
            if approved and ctx.delete(item, b):
                rep["deleted"] += 1


# ─────────────────────────── repo 모드 ───────────────────────────
def git_untracked(project):
    # [D-93] 선택 잠금 끔(index.lock 미생성) + 시간 초과는 SIGTERM 먼저, 2초 뒤 SIGKILL(바깥 timeout 은 예비)
    r = subprocess.run(["timeout", "-k", "2", "60", "git", "--no-optional-locks", "-C", project,
                        "status", "--porcelain=v1", "-z", "--untracked-files=normal"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=65, shell=False,
                       env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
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
                     ".claude/hooks/candidates/", ".claude/worktrees/", HARNESS_PROJECT_DIR + "/")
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
            if name == HARNESS_PROJECT_DIR or is_harness_state_path(e.path):
                skips.append((e.path, "harness_state"))   # 새 하네스 상태 위치 — 인식만 하고 정리하지 않는다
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
# ─────────────────────────── budget 모드 ───────────────────────────
BUDGET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
BUDGET_DONE_AGE_SEC = 60
BUDGET_SKIP_NAMES = ("tmp", "respawn")
GIB = 1024 ** 3


def budget_walk(path, deadline, entry_cap, counter):
    """path 트리의 바이트 합. 심볼릭 링크는 따라가지 않고 링크 자체 크기만 센다. (바이트, partial)."""
    total = 0
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                counter[0] += 1
                if counter[0] > entry_cap or (counter[0] % 512 == 0 and time.monotonic() >= deadline):
                    return total, True
                try:
                    st = e.stat(follow_symlinks=False)
                    total += st.st_size
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                except OSError:
                    continue
    return total, False


def budget_level(total, warn_b, cap_b):
    if total >= cap_b:
        return "over"
    if total >= warn_b:
        return "warn"
    return "ok"


def budget_finished_agent(sdir, work, name, conv, now):
    """끝난 팀원인지 판정. (True, 사유) 또는 (False, 보호 사유)."""
    rpath = os.path.join(work, name + "_result.json")
    try:
        rst = os.lstat(rpath)
        if not stat.S_ISREG(rst.st_mode):
            return False, "result_not_regular"
        with open(rpath, "r", encoding="utf-8") as f:
            res = json.load(f)
    except (OSError, ValueError):
        return False, "result_unreadable"
    if not isinstance(res, dict) or res.get("status") != "completed":
        return False, "not_completed"
    if not conv or res.get("conv_id") != conv:
        return False, "conv_mismatch"
    if now - rst.st_mtime < BUDGET_DONE_AGE_SEC:
        return False, "too_recent"
    if os.path.lexists(os.path.join(sdir, "agent_keep", name)):
        return False, "agent_keep"
    spath = os.path.join(sdir, "agent_state", name + ".json")
    # 같은 이름으로 재spawn 된 팀원은 옛 result 가 completed 인 채 새 작업을 한다. 상태 저장 hook 은
    # 비동기·실패 무출력이라 파일이 없을 수 있으므로, 상태를 확인할 수 없으면 보수적으로 보호한다.
    try:
        with open(spath, "r", encoding="utf-8") as f:
            upd = float(json.load(f).get("updated_at"))
    except (OSError, ValueError, AttributeError, TypeError):
        return False, "no_agent_state"
    if upd > rst.st_mtime + BUDGET_DONE_AGE_SEC:
        return False, "active_after_done"
    return True, "finished"


def budget_atomic_write(path, obj):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".work_budget.", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


BUDGET_DEAD_AGE_SEC = 3600   # 죽은 팀원 판정: 폴더 안 최신 mtime 이 이만큼 지났고 쓰는 프로세스가 없음
BUDGET_REGEN_AGE_SEC = 1800  # 재생성 폴더: 안 바뀐 지 이 시간 이상이고 쓰는 프로세스가 없음
BUDGET_REGEN_DEPTH = 5       # work 아래 재생성 폴더 탐색 깊이(경로 성분 수)
BUDGET_REGEN_NAMES = ("target", "node_modules")
BUDGET_KEEP_MARK = ".harness_keep"  # 이 이름의 일반 파일이 든 폴더와 하위는 재생성·죽은 팀원 삭제에서 제외(기한 없음)
# 기존 항목 보류 기준 시각. 2026-11-25 00:00:00 KST(= epoch 1795532400, UTC 2026-11-24 15:00:00).
# 폴더 안 최신 mtime 이 이 시각보다 이전이면 이 규칙 이전에 만든 폴더로 보고 지우지 않는다(held reason=legacy_hold).
BUDGET_LEGACY_BEFORE = 1795532400


def budget_proc_paths(proc_root, uid=None):
    """같은 uid 프로세스가 쓰는 경로(cwd·cmdline 의 절대경로 토큰) 모음. (집합, 읽기 성공 여부)."""
    paths = set()
    me = str(os.getpid())
    uid = os.getuid() if uid is None else uid
    try:
        pids = [x for x in os.listdir(proc_root) if x.isdigit() and x != me]
    except OSError:
        return paths, False
    for pid in pids:
        base = os.path.join(proc_root, pid)
        try:
            if os.stat(base).st_uid != uid:
                continue
        except OSError:
            continue
        try:
            paths.add(os.readlink(os.path.join(base, "cwd")))
        except OSError:
            pass
        try:
            with open(os.path.join(base, "cmdline"), "rb") as f:
                raw = f.read(65536)
            for tok in raw.split(b"\0"):
                t = tok.decode("utf-8", "replace")
                for v in (t, t.split("=", 1)[-1]):
                    if v.startswith("/"):
                        paths.add(v)
        except OSError:
            pass
    return {p[:-10] if p.endswith(" (deleted)") else p for p in paths}, True


def budget_used(paths, target):
    """paths 중 target 자신이거나 그 하위를 가리키는 것이 있으면 True."""
    cands = {target, os.path.realpath(target)}
    for p in paths:
        for c in cands:
            if p == c or p.startswith(c.rstrip(os.sep) + os.sep):
                return True
    return False


def budget_newest_mtime(path, deadline):
    """path 트리의 최신 mtime. 시간 상한에 닿으면 현재 시각(최근 수정으로 간주해 보호)을 돌려준다."""
    newest = lmtime(path)
    stack = [path]
    n = 0
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                n += 1
                if n % 256 == 0 and time.monotonic() >= deadline:
                    return time.time()
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if st.st_mtime > newest:
                    newest = st.st_mtime
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
    return newest


def budget_has_git(path, deadline=None, entry_cap=200000, skip_regen=False, max_depth=None):
    """path 아래에 .git 이 있으면 True, 없으면 False, 시간·항목 상한에 걸려 끝까지 못 봤으면 None.

    너비 우선 탐색이다. max_depth 가 None 이면 깊이 제한이 없다. skip_regen 이 True 면 target·node_modules 안은 건너뛴다.
    호출자는 None 을 상황에 맞게 처리한다(죽은 팀원 폴더는 보호, 표식 충족 재생성 폴더는 삭제하되 보고).
    """
    if deadline is None:
        deadline = time.monotonic() + 5.0
    queue = collections.deque([(path, 0)])
    n = 0
    while queue:
        d, depth = queue.popleft()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                n += 1
                if n > entry_cap or (n % 256 == 0 and time.monotonic() >= deadline):
                    return None
                if e.name == ".git":
                    return True
                if skip_regen and e.name in BUDGET_REGEN_NAMES:
                    continue
                if max_depth is not None and depth + 1 >= max_depth:
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        queue.append((e.path, depth + 1))
                except OSError:
                    continue
    return False


def budget_scan_marks(path, deadline, entry_cap, skip_regen=False, max_depth=None, want_git=True):
    """path 아래(자신 포함)에서 보호 표식을 한 번의 너비 우선 순회로 찾는다.

    돌려주는 값은 "keep"(.harness_keep 일반 파일 — symlink 표식은 무시), "git"(.git 항목), False(끝까지 보고 없음),
    None(시간·항목 상한에 걸려 끝까지 못 봄)이다. 둘 다 있으면 keep 을 우선한다.
    """
    queue = collections.deque([(path, 0)])
    n = 0
    found_git = False
    while queue:
        d, depth = queue.popleft()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                n += 1
                if n > entry_cap or (n % 256 == 0 and time.monotonic() >= deadline):
                    return "git" if found_git else None
                if e.name == BUDGET_KEEP_MARK:
                    try:
                        if e.is_file(follow_symlinks=False):
                            return "keep"
                    except OSError:
                        pass
                if e.name == ".git":
                    if want_git:
                        found_git = True
                    continue
                if skip_regen and e.name in BUDGET_REGEN_NAMES:
                    continue
                if max_depth is not None and depth + 1 >= max_depth:
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        queue.append((e.path, depth + 1))
                except OSError:
                    continue
    return "git" if found_git else False


def budget_keep_above(t, work):
    """t 의 상위 폴더들(t 의 부모부터 세션 work 폴더 자신까지)에 보호 표식 일반 파일이 있으면 True."""
    d = os.path.dirname(t)
    while inside(d, work):
        p = os.path.join(d, BUDGET_KEEP_MARK)
        if os.path.isfile(p) and not os.path.islink(p):
            return True
        if d == work:
            break
        d = os.path.dirname(d)
    return False


def budget_regen_ok(parent, name, path):
    """재생성 가능 폴더 표식 조건. target 은 CACHEDIR.TAG 또는 옆 Cargo.toml, node_modules 는 옆 package.json."""
    if name == "target":
        return os.path.isfile(os.path.join(path, "CACHEDIR.TAG")) or os.path.isfile(os.path.join(parent, "Cargo.toml"))
    if name == "node_modules":
        return os.path.isfile(os.path.join(parent, "package.json"))
    return False


def budget_regen_scan(work, deadline):
    """work 아래 재생성 폴더 후보 목록. (후보 경로 목록, 시간 상한에 걸려 일부만 봤는지)."""
    found = []
    stack = [(work, 1)]
    n = 0
    while stack:
        d, depth = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                n += 1
                if n % 256 == 0 and time.monotonic() >= deadline:
                    return found, True
                try:
                    if e.is_symlink() or not e.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if e.name == ".git":
                    continue
                if e.name in BUDGET_REGEN_NAMES:
                    if depth <= BUDGET_REGEN_DEPTH and budget_regen_ok(d, e.name, e.path):
                        found.append(e.path)
                    continue
                if depth < BUDGET_REGEN_DEPTH:
                    stack.append((e.path, depth + 1))
    return found, False


def budget_notice(level, total, partial, du_ok, cleaned, freed, repo_held, disk_free, warn_b):
    """work_budget.json 의 notice(한국어 1~3줄, 마침표 종결)."""
    lv = {"ok": "정상", "warn": "경고", "over": "상한 초과"}.get(level, level)
    first = "세션 work 용량은 %s%s 이며 수준은 %s 입니다." % (human(total), "+" if partial else "", lv)
    if partial and not du_ok:
        first = first[:-1] + " (일부 측정)."
    lines = [first]
    extra = []
    if cleaned:
        extra.append("이번에 %d건 %s 를 정리했습니다." % (len(cleaned), human(freed)))
    if repo_held:
        extra.append("저장소 사본 %d건(%s)은 미커밋 작업 보호를 위해 지우지 않았으니 직접 확인해 주십시오." % (
            len(repo_held), human(sum(h["bytes"] for h in repo_held))))
    if disk_free is not None and disk_free["free_bytes"] < 15 * GIB:
        extra.append("%s 여유 공간은 %s 입니다." % (disk_free["path"], human(disk_free["free_bytes"])))
    return lines + extra[:2]


def run_budget(ctx):
    a = ctx.args
    base = a.session_base
    sdir = os.path.join(base, a.uuid)
    if not os.path.isdir(sdir):
        ctx.skip(sdir, "budget_dir_missing")
        return
    if not self_dir_ok(a.uuid, sdir, base):
        ctx.err("budget_dir_outside_base: %s" % sdir)
        return
    work = os.path.join(sdir, "work")
    if os.path.islink(work):
        ctx.err("budget_work_is_symlink: %s" % work)
        return
    wtmp = os.path.join(work, "tmp")
    if os.path.islink(wtmp):
        ctx.err("budget_work_tmp_is_symlink: %s" % wtmp)
        return
    warn_b = int(a.warn_gb * GIB)
    cap_b = int(a.cap_gb * GIB)
    deadline = time.monotonic() + max(0.0, a.walk_budget)
    counter = [0]
    partial = False
    entries = []  # (이름, 종류, 바이트)
    total = 0
    try:
        it = os.scandir(work)
    except OSError:
        it = None
    if it is not None:
        with it:
            for e in sorted(it, key=lambda x: x.name):
                if partial:
                    break
                try:
                    st = e.stat(follow_symlinks=False)
                    isdir = e.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                n = st.st_size
                if isdir:
                    sub, partial = budget_walk(e.path, deadline, a.entry_cap, counter)
                    n += sub
                total += n
                entries.append((e.name, "dir" if isdir else "file", n))
    held = []
    for name, kind, n in entries:
        if kind == "dir" and name not in BUDGET_SKIP_NAMES:
            held.append({"path": os.path.join(work, name), "bytes": n, "reason": "unclassified_work_dir"})
    # 끝난 팀원 조기 정리
    conv = (read_small(os.path.join(sdir, "conv_id"), 200) or "").strip()
    if a.agent:
        names = [a.agent]
    else:
        names = []
        try:
            for fn in sorted(os.listdir(work)):
                if fn.endswith("_result.json"):
                    names.append(fn[:-len("_result.json")])
        except OSError:
            pass
    cleaned = []
    freed = 0
    for name in names:
        if not BUDGET_NAME_RE.fullmatch(name) or name in BUDGET_SKIP_NAMES:
            continue
        ok, why = budget_finished_agent(sdir, work, name, conv, ctx.now)
        targets = []
        try:
            stages = sorted(os.listdir(wtmp))
        except OSError:
            stages = []
        for stg in stages:
            targets.append(os.path.join(wtmp, stg, name))
        targets.append(os.path.join(work, name))
        for t in targets:
            if os.path.islink(t) or not os.path.isdir(t):
                continue
            if not ok:
                held.append({"path": t, "bytes": 0, "reason": "agent_protected:" + why})
                continue
            if not parent_inside(t, work):
                ctx.err("budget_outside_work: %s" % t)
                continue
            # 보호 표식(.harness_keep): 상위·자신·안쪽 어디에 있어도 조기 정리에서 제외한다. 안쪽 확인이 상한에 걸리면 보호한다.
            nb, _ = budget_walk(t, float("inf"), 10 ** 9, [0])
            mark = "keep" if budget_keep_above(t, work) else budget_scan_marks(
                t, time.monotonic() + max(1.0, a.walk_budget), a.git_scan_cap, want_git=False)
            if mark:
                held.append({"path": t, "bytes": nb, "reason": "keep_marker"})
                continue
            if mark is None:
                held.append({"path": t, "bytes": nb, "reason": "agent_protected:keep_scan_limit"})
                continue
            item = ctx.add("budget", t, "agent_work", nb, lmtime(t), "finished_agent:" + name, "delete")
            if ctx.delete(item, work):
                freed += nb
                cleaned.append({"path": t, "bytes": nb})
    # 죽은 팀원 정리(agent_state·result 가 없어도): 폴더 안 최신 mtime 60분 이상 + 쓰는 프로세스 0 + agent_keep 없음.
    # .git 이 있는 저장소 사본은 지우지 않고 크기만 held(repo_copy)로 보고한다.
    proc_root = getattr(a, "proc_root", "/proc")
    used, proc_ok = budget_proc_paths(proc_root)
    dead_deadline = time.monotonic() + max(1.0, a.walk_budget) * 2
    repo_held = []
    regen_unchecked = []
    if not proc_ok:
        ctx.skip(proc_root, "budget_proc_unreadable")
    else:
        # 재생성 폴더(target·node_modules) 정리: 표식 조건 + 쓰는 프로세스 0 + 30분 이상 미변경
        regen, regen_partial = budget_regen_scan(work, dead_deadline)
        if regen_partial:
            ctx.skip(work, "budget_regen_scan_partial")
        for t in regen:
            if not os.path.isdir(t) or os.path.islink(t):
                continue
            # work/tmp/<단계>/ 바로 아래는 팀원 폴더 자리이므로 이름이 target·node_modules 여도 재생성 후보가 아니다
            if os.path.dirname(os.path.dirname(t)) == wtmp:
                continue
            nb, _ = budget_walk(t, float("inf"), 10 ** 9, [0])
            if budget_used(used, t):
                held.append({"path": t, "bytes": nb, "reason": "regen_in_use"})
                continue
            newest = budget_newest_mtime(t, dead_deadline)
            if ctx.now - newest < BUDGET_REGEN_AGE_SEC:
                held.append({"path": t, "bytes": nb, "reason": "regen_recent"})
                continue
            if not parent_inside(t, work):
                ctx.err("budget_outside_work: %s" % t)
                continue
            if budget_keep_above(t, work):
                held.append({"path": t, "bytes": nb, "reason": "keep_marker"})
                continue
            # 얕은 한 번의 순회로 .harness_keep 과 .git 을 함께 찾는다(깊이 3·항목 2000 상한)
            git = budget_scan_marks(t, time.monotonic() + max(1.0, a.walk_budget), 2000, False, 3)
            if git == "keep":
                held.append({"path": t, "bytes": nb, "reason": "keep_marker"})
                continue
            if git:
                h = {"path": t, "bytes": nb, "reason": "repo_copy"}
                held.append(h)
                repo_held.append(h)
                continue
            if newest < a.legacy_before:
                held.append({"path": t, "bytes": nb, "reason": "legacy_hold"})
                continue
            if git is None:
                regen_unchecked.append(t)  # 표식 조건은 충족했으므로 삭제하되 .git 미확인 사실을 보고서에 남긴다
            item = ctx.add("budget", t, "regen_dir", nb, lmtime(t), "regen:" + os.path.basename(t), "delete")
            if ctx.delete(item, work):
                freed += nb
                cleaned.append({"path": t, "bytes": nb, "kind": "regen"})
        try:
            stages = sorted(os.listdir(wtmp))
        except OSError:
            stages = []
        for stg in stages:
            sp = os.path.join(wtmp, stg)
            if os.path.islink(sp) or not os.path.isdir(sp):
                continue
            try:
                members = sorted(os.listdir(sp))
            except OSError:
                continue
            for name in members:
                if not BUDGET_NAME_RE.fullmatch(name) or (a.agent and name != a.agent):
                    continue
                t = os.path.join(sp, name)
                if os.path.islink(t) or not os.path.isdir(t):
                    continue
                if os.path.lexists(os.path.join(sdir, "agent_keep", name)):
                    continue
                newest = budget_newest_mtime(t, dead_deadline)
                if ctx.now - newest < BUDGET_DEAD_AGE_SEC:
                    continue
                if budget_used(used, t):
                    continue
                try:
                    with open(os.path.join(sdir, "agent_state", name + ".json"), "r", encoding="utf-8") as f:
                        if ctx.now - float(json.load(f).get("updated_at")) < BUDGET_DEAD_AGE_SEC:
                            continue
                except (OSError, ValueError, AttributeError, TypeError):
                    pass
                nb, _ = budget_walk(t, float("inf"), 10 ** 9, [0])
                if budget_keep_above(t, work):
                    held.append({"path": t, "bytes": nb, "reason": "keep_marker"})
                    continue
                git = budget_scan_marks(t, time.monotonic() + max(1.0, a.walk_budget), a.git_scan_cap)
                if git == "keep":
                    held.append({"path": t, "bytes": nb, "reason": "keep_marker"})
                    continue
                if git is not False:
                    # True=저장소 사본, None=탐색이 상한에 걸려 확인 못 함 → 둘 다 지우지 않는다(미커밋 작업 보호)
                    h = {"path": t, "bytes": nb, "reason": "repo_copy" if git else "repo_scan_limit"}
                    held.append(h)
                    repo_held.append(h)
                    continue
                if newest < a.legacy_before:
                    held.append({"path": t, "bytes": nb, "reason": "legacy_hold"})
                    continue
                if not parent_inside(t, work):
                    ctx.err("budget_outside_work: %s" % t)
                    continue
                item = ctx.add("budget", t, "agent_work", nb, lmtime(t), "dead_agent:" + name, "delete")
                if ctx.delete(item, work):
                    freed += nb
                    cleaned.append({"path": t, "bytes": nb, "kind": "dead_agent"})
    cleaned_paths = {c["path"] for c in cleaned}
    held = [h for h in held if h["path"] not in cleaned_paths]
    total_after = max(0, total - freed)
    # 측정이 상한에 닿아 끊겼으면 실제보다 작게 잰 것이므로 du 로 보조 측정하고 level 을 최소 warn 으로 올린다.
    du_ok = False
    if partial:
        try:
            cmd = ["nice", "-n", "19", "du", "-sxk", work]
            if shutil.which("ionice"):
                cmd = ["ionice", "-c", "3"] + cmd
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
            kb = int(r.stdout.split()[0])
            total_after = max(total_after, kb * 1024)
            du_ok = True
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            du_ok = False
    level = budget_level(total_after, warn_b, cap_b)
    if partial and level == "ok":
        level = "warn"
    disk_free = None
    dpath = getattr(a, "disk_path", "/mnt/c")
    try:
        disk_free = {"path": dpath, "free_bytes": int(shutil.disk_usage(dpath).free)}
    except OSError:
        disk_free = None
    notice = budget_notice(level, total_after, partial, du_ok, cleaned, freed, repo_held, disk_free, warn_b)
    top = sorted(entries, key=lambda x: -x[2])[:5]
    rep = {"ts": iso(ctx.now), "uuid8": a.uuid[:8], "total_bytes": total_after, "partial": bool(partial),
           "du_measured": du_ok, "level": level, "warn_bytes": warn_b, "cap_bytes": cap_b, "cleaned": cleaned,
           "held": held, "regen_git_unchecked": regen_unchecked, "disk_free": disk_free, "notice": notice,
           "top": [{"name": n, "kind": k, "bytes": b} for n, k, b in top]}
    ctx.report["budget"] = rep
    if ctx.apply:
        try:
            budget_atomic_write(os.path.join(sdir, "logs", "work_budget.json"), rep)
        except OSError as e:
            ctx.err("budget_report_write_failed: %s" % e)
    print("BUDGET level=%s total=%s%s cleaned=%d held=%d" % (
        level, human(total_after), "+" if partial else "", len(cleaned), len(held)))


# ─────────────────────────── convlog 모드 ───────────────────────────
CONV_KNOWN_DIRS = ("subagents", "tool-results")
CONV_KNOWN_FILES = ("custom-title.json",)
CONV_TOP_N = 20
CONV_UUID_FIND = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def conv_fatal(ctx, msg):
    """오류를 남기고 이번 실행을 후보 0건으로 끝낸다(rc 는 main 이 --fail-open 으로 결정)."""
    ctx.err(msg)
    ctx.fatal = True


def conv_load_keep(ctx):
    """보호 세션 ID 집합(--keep-session + 보호 목록 파일). 못 읽거나 형식이 틀리면 None."""
    a = ctx.args
    keep = set(a.keep_session or [])
    path = a.keep_file
    if path and os.path.lexists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except (OSError, UnicodeDecodeError) as e:
            conv_fatal(ctx, "keep_file_unreadable: %s: %s" % (path, e))
            return None
        for n, line in enumerate(lines, 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if not UUID_RE.fullmatch(s):
                conv_fatal(ctx, "keep_line_invalid: %s line %d" % (path, n))
                return None
            keep.add(s)
    return keep


def conv_role_key(rec):
    """재개 색인 기록 1건의 롤 키. value 에서 '#이름' 을 뗀 role[:area] 소문자, 없거나 비면 all."""
    v = rec.get("value")
    if not (isinstance(v, str) and v.strip()):
        r, ar = rec.get("role"), rec.get("area")
        v = (r + (":" + ar if isinstance(ar, str) and ar.strip() else "")) if isinstance(r, str) else ""
    key = "".join(v.split("#")[0].split()).lower()
    return key or "all"


def conv_load_roles(ctx):
    """공용 재개 색인 <role_registry>/*/resume_index.jsonl 을 읽어 sid→롤 키 사전을 만든다.
    같은 sid 는 마지막 줄(파일 간에는 updated_ts 큰 쪽)이 이긴다. 폴더 없음은 missing, 못 읽으면 None."""
    base = os.path.expanduser(ctx.args.role_registry)
    meta = {"dir": base, "files": 0, "sids": 0, "bad_lines": 0, "missing": False}
    if not os.path.isdir(base):
        meta["missing"] = True
        return {}, meta
    try:
        subs = sorted(e.name for e in os.scandir(base) if e.is_dir())
    except OSError as e:
        conv_fatal(ctx, "role_index_unreadable: %s: %s" % (base, e))
        return None, meta
    roles, stamp = {}, {}
    for sub in subs:
        path = os.path.join(base, sub, "resume_index.jsonl")
        if not os.path.lexists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except (OSError, UnicodeDecodeError) as e:
            conv_fatal(ctx, "role_index_unreadable: %s: %s" % (path, e))
            return None, meta
        meta["files"] += 1
        for line in lines:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
                sid = rec["sid"]
                if not (isinstance(rec, dict) and isinstance(sid, str) and UUID_RE.fullmatch(sid)):
                    raise ValueError("sid")
            except (ValueError, KeyError, TypeError):
                meta["bad_lines"] += 1
                continue
            ts = rec.get("updated_ts")
            ts = ts if isinstance(ts, (int, float)) else 0
            if sid in roles and ts < stamp[sid]:
                continue
            roles[sid], stamp[sid] = conv_role_key(rec), ts
    meta["sids"] = len(roles)
    return roles, meta


def conv_proc_ids(proc_root):
    """같은 uid 프로세스 argv 에 나타난 세션 ID 형식 문자열 집합. (집합, 읽기 성공 여부)."""
    ids = set()
    me = str(os.getpid())
    uid = os.getuid()
    try:
        pids = [x for x in os.listdir(proc_root) if x.isdigit() and x != me]
    except OSError:
        return ids, False
    for pid in pids:
        base = os.path.join(proc_root, pid)
        try:
            if os.stat(base).st_uid != uid:
                continue
            with open(os.path.join(base, "cmdline"), "rb") as f:
                raw = f.read(65536)
        except OSError:
            continue
        ids.update(CONV_UUID_FIND.findall(raw.decode("utf-8", "replace")))
    return ids, True


def conv_scan_project(proj):
    """프로젝트 폴더 직속을 (units, non_record 건수, non_record 바이트)로 나눈다. 읽기 실패 시 None."""
    try:
        ents = sorted(os.scandir(proj), key=lambda e: e.name)
    except OSError:
        return None
    units = {}
    non_n = non_b = 0
    for e in ents:
        name = e.name
        try:
            link = e.is_symlink()
            isdir = e.is_dir(follow_symlinks=False)
            isfile = e.is_file(follow_symlinks=False)
        except OSError:
            link = isdir = isfile = False
        sid = kind = None
        if name.endswith(".jsonl") and UUID_RE.fullmatch(name[:-6]) and (isfile or link):
            sid, kind = name[:-6], "file"
        elif UUID_RE.fullmatch(name) and (isdir or link):
            sid, kind = name, "dir"
        if sid is None:
            non_n += 1
            non_b += tree_bytes(e.path)
            continue
        u = units.setdefault(sid, {"file": None, "dir": None, "link": False})
        u[kind] = e.path
        u["link"] = u["link"] or link
    return units, non_n, non_b


def conv_unit_mtime(u):
    m = 0.0
    if u["file"]:
        m = max(m, lmtime(u["file"]))
    if u["dir"]:
        m = max(m, walk_max_mtime(u["dir"], float("inf")))
    return m


def conv_unknown_member(u):
    """세션 폴더 직속에 알려진 항목(subagents/·tool-results/·custom-title.json) 밖의 것이 있는가."""
    if not u["dir"]:
        return False
    try:
        with os.scandir(u["dir"]) as it:
            for c in it:
                if c.is_symlink():
                    return True
                if c.is_dir(follow_symlinks=False) and c.name in CONV_KNOWN_DIRS:
                    continue
                if c.is_file(follow_symlinks=False) and c.name in CONV_KNOWN_FILES:
                    continue
                return True
    except OSError:
        return True
    return False


def run_convlog(ctx):
    a = ctx.args
    root = os.path.realpath(os.path.expanduser(a.conv_root))
    home = os.path.realpath(os.path.expanduser("~"))
    parts = [x for x in root.split(os.sep) if x]
    if root in (os.sep, home) or len(parts) < 3:
        conv_fatal(ctx, "unsafe_root: convlog scope aborted root=%s" % root)
        return
    if not os.path.isdir(root):
        ctx.skip(root, "conv_root_missing")
        return
    keep = conv_load_keep(ctx)
    if keep is None:
        return
    reg_dirs = a.registry_dir if a.registry_dir else default_registry_dirs(a)
    bad_reg = []
    live = live_session_ids(reg_dirs, bad_reg)
    if live is None:
        conv_fatal(ctx, "registry_unreadable: convlog scope aborted (fail-closed) dirs=%s" % reg_dirs)
        return
    proc_ids, ok1 = conv_proc_ids(a.proc_root)
    proc_paths, ok2 = budget_proc_paths(a.proc_root)
    if not (ok1 and ok2):
        conv_fatal(ctx, "proc_unreadable: convlog scope aborted (fail-closed) proc_root=%s" % a.proc_root)
        return
    roles, role_meta = conv_load_roles(ctx)
    if roles is None:
        return
    cutoff = ctx.now - a.days * DAY
    rep = {"role_index": role_meta, "root": root, "days": a.days, "keep_list_size": len(keep), "projects": 0, "units_total": 0,
           "delete": {"units": 0, "bytes": 0}, "protected": {}, "non_record": {"count": 0, "bytes": 0},
           "dir_only": 0, "top": [], "incomplete": False, "partial_failed": [],
           "registry_bad_entries": len(bad_reg)}
    ctx.report["convlog"] = rep
    tops = []

    def protect(reason, nbytes):
        p = rep["protected"].setdefault(reason, {"units": 0, "bytes": 0})
        p["units"] += 1
        p["bytes"] += int(nbytes)
        ctx.tally("convlog_keep_" + reason, nbytes)

    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError as e:
        ctx.err("conv_root_unreadable: %s" % e)
        return
    for pe in entries:
        if ctx.out_of_time():
            rep["incomplete"] = True
            break
        if pe.is_symlink():
            protect("project_symlink", 0)
            continue
        if not pe.is_dir(follow_symlinks=False):
            rep["non_record"]["count"] += 1
            rep["non_record"]["bytes"] += tree_bytes(pe.path)
            continue
        proj = pe.path
        scanned = conv_scan_project(proj)
        if scanned is None:
            ctx.skip(proj, "project_unreadable")
            continue
        units, non_n, non_b = scanned
        rep["projects"] += 1
        rep["non_record"]["count"] += non_n
        rep["non_record"]["bytes"] += non_b
        info = {}
        for sid, u in units.items():
            info[sid] = (conv_unit_mtime(u), (tree_bytes(u["file"]) if u["file"] else 0)
                         + (tree_bytes(u["dir"]) if u["dir"] else 0))
            rep["units_total"] += 1
            if u["dir"] and not u["file"]:
                rep["dir_only"] += 1
        latest = max((m for m, _ in info.values()), default=0.0)
        latest_role = {}  # 롤 키별 최신 mtime. 보호 사유와 무관하게 모든 묶음을 비교한다
        for sid, (m, _) in info.items():
            rk = roles.get(sid, "all")
            latest_role[rk] = max(latest_role.get(rk, 0.0), m)
        for sid in sorted(units):
            u = units[sid]
            m, nbytes = info[sid]
            paths = [p for p in (u["file"], u["dir"]) if p]
            if sid in keep:
                protect("keep_list", nbytes)
            elif sid in proc_ids:
                protect("live_process", nbytes)
            elif sid in live or sid == a.uuid:
                protect("live_session", nbytes)
            elif any(budget_used(proc_paths, p) for p in paths):
                protect("in_use", nbytes)
            elif u["link"]:
                protect("symlink_member", nbytes)
            elif conv_unknown_member(u):
                protect("unknown_member", nbytes)
            elif m > cutoff:
                protect("recent", nbytes)
            elif m >= latest:
                protect("latest_in_project", nbytes)
            elif m >= latest_role[roles.get(sid, "all")]:
                protect("latest_in_project_role", nbytes)
            else:
                if ctx.apply and conv_unit_mtime(u) > cutoff:
                    protect("changed_since_scan", nbytes)  # 스캔 뒤 새로 쓰인 기록
                    continue
                reason = "conv_older_%dd" % a.days
                items = []
                if u["dir"]:
                    items.append(ctx.add("convlog", u["dir"], "conv_dir", tree_bytes(u["dir"]), lmtime(u["dir"]), reason, "delete"))
                if u["file"]:
                    items.append(ctx.add("convlog", u["file"], "conv_file", tree_bytes(u["file"]), lmtime(u["file"]), reason, "delete"))
                before = tree_bytes(u["dir"]) if u["dir"] else 0
                failed = False
                for it in items:  # 세션 폴더 먼저, jsonl 나중. 앞 항목이 실패하면 나머지는 지우지 않는다
                    if failed:
                        break
                    if ctx.apply and not ctx.delete(it, proj):
                        failed = True
                if failed:
                    left = [it["path"] for it in items if not it["applied"]]
                    after = tree_bytes(u["dir"]) if u["dir"] and os.path.lexists(u["dir"]) else 0
                    rep["partial_failed"].append({
                        "project": os.path.basename(proj), "session": sid, "reason": "partial_failed",
                        "remaining": left,
                        "dir_partially_removed": bool(u["dir"] and after < before)})  # True 면 되돌릴 수 없는 일부 삭제
                    continue
                rep["delete"]["units"] += 1
                rep["delete"]["bytes"] += nbytes
                tops.append({"project": os.path.basename(proj), "session": sid, "bytes": nbytes, "mtime": iso(m)})
    tops.sort(key=lambda t: t["bytes"], reverse=True)
    rep["top"] = tops[:CONV_TOP_N]


def human(n):
    n = float(n)
    for u in ("B", "K", "M", "G"):
        if n < 1024 or u == "G":
            return ("%d%s" % (n, u)) if u == "B" else ("%.1f%s" % (n, u))
        n /= 1024.0


def print_summary(ctx):
    r = ctx.report
    if "finish_line" in r:  # finish 는 TASKSTOP_PENDING 원문 재출력 뒤 마지막 줄에 FINISH 요약만 낸다
        for ln in r.get("finish_taskstop_lines", []):
            print(ln)
        print(r["finish_line"])
        return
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
    cv = r.get("convlog")
    if cv:
        print("CONVLOG units=%d delete=%d bytes=%d protected=%d incomplete=%s partial_failed=%d registry_bad_entries=%d"
              % (cv["units_total"], cv["delete"]["units"], cv["delete"]["bytes"],
                 sum(v["units"] for v in cv["protected"].values()), str(cv["incomplete"]).lower(),
                 len(cv["partial_failed"]), cv["registry_bad_entries"]))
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


# ─────────────────────────── B9 dry-run(이동 계획 보고, 삭제·이동 0) ───────────────────────────
# 분류표(docs/research/claude-dir-classification-2026-11-25.md §3-1·§3-2)의 B9 행. (이름 또는 glob, 종류, 새 위치 상대경로)
# 설정 폴더(계정)별로 따로 쓰이거나 임시 파일 → os.replace 로 통째 다시 쓰이는 단일 파일은 옮기지 않고 제자리에 둔다.
# 옮기고 옛 위치에 링크를 두면 다음 원자 쓰기가 링크를 실파일로 덮어 상태가 갈라진다(C9 계획 §14.2 쓰기 주체 표).
B9_ATOMIC_KEEP = (
    ".account_email_cache", ".mcp_status_cache", ".statusline_state.json", ".usage_cache.json",
    ".weekly_remaining_cache", ".wt_title_watch.json", ".wt_title_watch.stamp", "openai_cost.txt",
    "openai_cost_fetcher.py", "task_start_time.txt", "convlog_keep.list",
)
B9_CLAUDE_HOME_ITEMS = (
    ("logs", "logs", "logs"), ("cas_debug.log", "logs", "logs"),
    # ~/.claude/backup 은 하네스 홈 backup/(rc·relink·settings 등 이미 있음) 아래 하위 폴더로 옮긴다(대상 충돌 방지)
    ("backup", "backup", "backup/claude_home"), ("backup_db", "backup", "backup/db"),
    ("settings.json.bak-*", "backup", "backup/settings"), ("settings.json.bak_*", "backup", "backup/settings"),
    ("peer_hub", "shared", "shared/peer_hub"), ("peer_inbox", "shared", "shared/peer_inbox"),
    ("peer_hosts", "shared", "shared/peer_hosts"), ("conv_inbox", "shared", "shared/conv_inbox"),
    ("conv_stage", "shared", "shared/conv_stage"), ("role_registry", "shared", "shared/role_registry"),
    ("oio-bg", "shared", "shared/oio-bg"),
    ("scratch_tc2run_odev5.txt", "quarantine", "quarantine"),
)
B9_REPO_ITEMS = (
    ("settings_hooks_manifest.json.bak-sync-*", "quarantine"), ("statusline.py", "quarantine"),
    ("tmux.conf", "quarantine"), ("task_start_time.txt", "quarantine"), ("staging", "quarantine"),
    ("tmp_otest*", "quarantine"), ("tmp_gpp_e3_*", "quarantine"), ("backup_hookrestore_*", "quarantine"),
    ("backup_odev*_*", "quarantine"), ("__pycache__", "quarantine"), (".git", "quarantine"),
)
B9_TMPCFG_DAYS = 1
B9_ARCHIVE_KINDS = ("plan", "dev", "test", "lesson", "request")


def b9_main_root(project):
    """worktree 면 주 작업 폴더(공통 .git 의 부모)로 바꾼다. 실패하면 그대로."""
    if not project:
        return project
    try:
        cp = subprocess.run(["git", "--no-optional-locks", "-C", project, "rev-parse", "--path-format=absolute",
                             "--git-common-dir"], capture_output=True, text=True, timeout=10)
        common = (cp.stdout or "").strip()
        if cp.returncode == 0 and common and os.path.basename(common) == ".git":
            return os.path.dirname(common)
    except (OSError, subprocess.SubprocessError):
        pass
    return project


def b9_archive_sources(a):
    """(프로젝트 이름, archive 실폴더) 목록. 링크인 archive·프로젝트는 건너뛴다(링크 대상 중복 방지)."""
    roots = []
    main = b9_main_root(a.project or find_git_root(os.getcwd()))
    if main:
        roots.append(main)
    for r in (a.root or aged_default_roots()):
        if r not in roots:
            roots.append(r)
    out, seen = [], set()
    for r in roots:
        arc = os.path.join(r, ".claude", "archive")
        if os.path.islink(arc) or not os.path.isdir(arc):
            continue
        k = os.path.realpath(arc)
        if k in seen:
            continue
        seen.add(k)
        out.append((os.path.basename(r.rstrip("/")) or "root", arc))
    return out


def b9_archive_plan(name, arc, dest_root, deadline):
    """archive 한 곳의 복사 계획(원본 무접촉). 원본 파일 수·계획 수·충돌·INDEX 대조를 센다."""
    r = {"project": name, "src": arc, "dst": os.path.join(dest_root, name), "files": 0, "planned": 0,
         "bytes": 0, "conflicts": 0, "same": 0, "index_rows": 0, "index_missing": 0, "unindexed": 0,
         "incomplete": False}
    rels = set()
    for dp, dns, fns in os.walk(arc):
        if time.monotonic() > deadline:
            r["incomplete"] = True
            break
        dns[:] = [d for d in dns if not os.path.islink(os.path.join(dp, d))]
        for fn in fns:
            p = os.path.join(dp, fn)
            if os.path.islink(p):
                continue
            rel = os.path.relpath(p, arc)
            r["files"] += 1
            try:
                st = os.lstat(p)
            except OSError:
                continue
            r["bytes"] += st.st_size
            dst = os.path.join(r["dst"], rel)
            try:
                dt = os.lstat(dst)
                if dt.st_size == st.st_size:
                    r["same"] += 1
                else:
                    r["conflicts"] += 1
            except FileNotFoundError:
                pass
            except OSError:
                r["conflicts"] += 1
            if rel not in rels:
                rels.add(rel)
                r["planned"] += 1
    idx = os.path.join(arc, "INDEX.jsonl")
    paths = set()
    try:
        with open(idx, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.strip():
                    continue
                r["index_rows"] += 1
                try:
                    pth = json.loads(line).get("path")
                except (ValueError, AttributeError):
                    pth = None
                if isinstance(pth, str):
                    paths.add(pth)
                    if not os.path.lexists(os.path.join(arc, pth)):
                        r["index_missing"] += 1
    except OSError:
        pass
    r["unindexed"] = sum(1 for x in rels if x != "INDEX.jsonl" and x not in paths)
    return r


def b9_proc_config_dirs(proc_root="/proc"):
    """같은 uid 프로세스의 CLAUDE_CONFIG_DIR 실경로 집합(읽지 못한 프로세스는 건너뛴다)."""
    out = set()
    try:
        pids = [n for n in os.listdir(proc_root) if n.isdigit()]
    except OSError:
        return out
    for pid in pids:
        try:
            with open(os.path.join(proc_root, pid, "environ"), "rb") as f:
                env = f.read()
        except OSError:
            continue
        for kv in env.split(b"\0"):
            if kv.startswith(b"CLAUDE_CONFIG_DIR="):
                v = kv[len(b"CLAUDE_CONFIG_DIR="):].decode("utf-8", "replace").rstrip("/")
                if v:
                    out.add(os.path.realpath(v))
    return out


def b9_tmpcfg(a, now, deadline):
    """/tmp/cc-<ID> 실행기 설정 폴더 판정(보고만). 생존=프로세스 환경 또는 그 폴더 sessions 등록부의 살아 있는 pid."""
    rep = {"live": 0, "orphans": [], "recent": 0, "held": []}
    cfgs = b9_proc_config_dirs(a.proc_root)
    cutoff = now - B9_TMPCFG_DAYS * DAY
    for d in sorted(glob.glob(a.profile_glob)):
        if time.monotonic() > deadline:
            rep["held"].append({"path": d, "reason": "budget"})
            continue
        if os.path.islink(d) or not os.path.isdir(d):
            continue
        wid = os.path.basename(d)[3:] if os.path.basename(d).startswith("cc-") else ""
        if not UUID_RE.fullmatch(wid):
            rep["held"].append({"path": d, "reason": "not_launcher_dir"})
            continue
        if os.path.realpath(d) in cfgs:
            rep["live"] += 1
            continue
        live = live_session_ids([os.path.join(d, "sessions")])
        if live:
            rep["live"] += 1
            continue
        if lmtime(d) > cutoff or walk_max_mtime(d, cutoff) > cutoff:
            rep["recent"] += 1
            continue
        rep["orphans"].append({"path": d, "bytes": tree_bytes(d)})
    return rep


def b9_dead_registrations(reg_dirs):
    """등록부 항목 중 pid 가 죽었거나(또는 procStart 불일치) 깨진 것 — 격리 이동 후보 수(보고만)."""
    dead, total = b9_dead_registration_list(reg_dirs)
    return {"total": total, "dead": len(dead), "paths": dead[:50]}


def b9_dead_registration_list(reg_dirs):
    """(죽은 등록 경로 전체 목록, 전체 수). b9_dead_registrations 와 --b9-apply 선택지 B·D 가 함께 쓴다."""
    dead, total = [], 0
    for d in reg_dirs:
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            if not n.endswith(".json"):
                continue
            total += 1
            p = os.path.join(d, n)
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                pid = int(data.get("pid"))
            except (OSError, ValueError, TypeError, AttributeError):
                dead.append(p)
                continue
            alive = pid > 0 and pid_alive(pid)
            ps = data.get("procStart")
            if alive and ps not in (None, ""):
                cur = proc_starttime(pid)
                alive = cur is None or str(cur) == str(ps).strip()
            if not alive:
                dead.append(p)
    return dead, total


def b9_dest_home(a):
    """B9 대상은 배포된 하네스 홈이다(해석 모듈의 dev 모드 저장소 상태 폴더가 아니다): 인자 → HARNESS_HOME → ~/.harness."""
    v = a.b9_dest_home or os.environ.get("HARNESS_HOME") or os.path.join(os.path.expanduser("~"), ".harness")
    return os.path.abspath(os.path.expanduser(v))


def b9_match_items(base, specs):
    """base 직속에서 specs(이름·glob, …) 에 맞는 항목을 (경로, spec) 목록으로. 링크도 항목으로 센다(따라가지 않음)."""
    out, seen = [], set()
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for spec in specs:
        pat = spec[0]
        for n in names:
            if (fnmatch.fnmatchcase(n, pat) if any(c in pat for c in "*?[") else n == pat) and n not in seen:
                seen.add(n)
                out.append((os.path.join(base, n), spec))
    return out


def run_b9_dry_run(a):
    """B9 이동 계획을 읽기 전용으로 산출한다. 파일 시스템을 바꾸지 않는다(--report 만 쓴다).

    archive 대조: 각 원본 archive 의 파일 수 == 복사 계획 수, 대상(<하네스 홈>/archive/<프로젝트>) 크기 충돌 0,
    계획끼리 대상 중복 0 이면 archive_match=1. INDEX.jsonl 행·누락·미색인 수는 참고값으로 따로 보고한다.
    """
    now = float(a.now) if a.now is not None else time.time()
    deadline = time.monotonic() + (a.budget if a.budget > 0 else 60.0)
    dest = b9_dest_home(a)
    rep = {"version": 1, "mode": "b9-dry-run", "started": iso(now), "dest_home": dest, "deleted": 0, "moved": 0,
           "archive": [], "moves": [], "tmpcfg": {}, "registrations": {}, "errors": [],
           "atomic_kept": list(B9_ATOMIC_KEEP)}
    srcs = b9_archive_sources(a)
    dsts = collections.Counter()
    for name, arc in srcs:
        r = b9_archive_plan(name, arc, os.path.join(dest, "archive"), deadline)
        rep["archive"].append(r)
        dsts[os.path.realpath(r["dst"])] += 1
    files = sum(r["files"] for r in rep["archive"])
    planned = sum(r["planned"] for r in rep["archive"])
    conflicts = sum(r["conflicts"] for r in rep["archive"])
    dup = sum(1 for v in dsts.values() if v > 1)
    incomplete = any(r["incomplete"] for r in rep["archive"])
    match = int(bool(srcs) and files == planned and conflicts == 0 and dup == 0 and not incomplete)
    chome = os.path.abspath(a.b9_claude_home or os.path.join(os.path.expanduser("~"), ".claude"))
    for p, spec in b9_match_items(chome, B9_CLAUDE_HOME_ITEMS):
        rep["moves"].append({"path": p, "kind": spec[1], "to": os.path.join(dest, spec[2], os.path.basename(p))
                             if spec[2] in ("cache", "logs", "quarantine", "backup/settings") else os.path.join(dest, spec[2]),
                             "link": os.path.islink(p), "bytes": 0 if os.path.islink(p) else tree_bytes(p)})
    main = b9_main_root(a.project or find_git_root(os.getcwd()))
    if main:
        for p, spec in b9_match_items(os.path.join(main, ".claude"), B9_REPO_ITEMS):
            rep["moves"].append({"path": p, "kind": spec[1], "to": os.path.join(dest, "quarantine", os.path.basename(p)),
                                 "link": os.path.islink(p), "bytes": 0 if os.path.islink(p) else tree_bytes(p)})
    rep["tmpcfg"] = b9_tmpcfg(a, now, deadline)
    reg_dirs = a.registry_dir if a.registry_dir else [os.path.join(chome, "sessions")]
    rep["registrations"] = b9_dead_registrations(reg_dirs)
    kinds = collections.Counter(m["kind"] for m in rep["moves"])
    rep.update({"archive_match": match, "archive_files": files, "archive_planned": planned,
                "archive_conflicts": conflicts, "archive_dup_dst": dup, "archive_incomplete": incomplete})
    line = ("B9_DRYRUN deleted=0 moved=0 archive_match=%d archive_sources=%d archive_files=%d planned=%d conflicts=%d"
            " dup_dst=%d index_rows=%d index_missing=%d unindexed=%d move_cands=%d %s tmpcfg_live=%d tmpcfg_orphans=%d"
            " tmpcfg_recent=%d dead_registrations=%d/%d incomplete=%s"
            % (match, len(srcs), files, planned, conflicts, dup, sum(r["index_rows"] for r in rep["archive"]),
               sum(r["index_missing"] for r in rep["archive"]), sum(r["unindexed"] for r in rep["archive"]),
               len(rep["moves"]), " ".join("%s=%d" % (k, kinds[k]) for k in sorted(kinds)),
               rep["tmpcfg"]["live"], len(rep["tmpcfg"]["orphans"]), rep["tmpcfg"]["recent"],
               rep["registrations"]["dead"], rep["registrations"]["total"], str(incomplete).lower()))
    for r in rep["archive"]:
        print("  archive %-12s files=%d planned=%d conflicts=%d index_rows=%d index_missing=%d unindexed=%d → %s"
              % (r["project"], r["files"], r["planned"], r["conflicts"], r["index_rows"], r["index_missing"],
                 r["unindexed"], r["dst"]))
    for m in rep["moves"]:
        print("  move %-10s %9s %s → %s%s" % (m["kind"], human(m["bytes"]), m["path"], m["to"], " (link)" if m["link"] else ""))
    for o in rep["tmpcfg"]["orphans"]:
        print("  tmpcfg_orphan %9s %s" % (human(o["bytes"]), o["path"]))
    print(line)
    if a.report:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(a.report)), exist_ok=True)
            with open(a.report, "w", encoding="utf-8") as f:
                json.dump(rep, f, ensure_ascii=False, indent=1)
        except OSError as e:
            print("  error report_write_failed: %s" % e)
            return 1
    return 0


# ─────────────────────────── B9 apply·rollback(승인 파일 필수, 삭제 0) ───────────────────────────
# 승인 선택지별 범위. C(보류)는 실행하지 않는다. 선택지 라벨은 글자로 시작한다(사후 질문 c9_b9_approval).
B9_APPROVAL_SCOPES = {
    "A": ("archive", "logs", "backup", "shared", "quarantine"),
    "B": ("archive", "logs", "backup", "shared", "quarantine", "registrations"),
    "D": ("archive", "logs", "backup", "shared", "quarantine", "registrations", "nested_git"),
}
# /mnt/c archive 원본 격리 위치의 기준 폴더. 저장소 밖이고 archive 와 같은 파일시스템이어야 한다(rename 만 한다).
B9_QUARANTINE_BASE = "/mnt/c/DATA/Project/.harness_b9_quarantine"
B9_REG_DAYS = DEAD_SESSION_DAYS  # 선택지 B·D: 수정 시각이 이 일수 이상 지난 죽은 등록만 격리한다(죽은 세션 기준과 같다)
B9_GIT_IGNORE_LINE = ".claude/archive"  # 끝 / 없는 꼴 — archive 가 링크로 바뀌어도 무시된다
B9_GIT_IGNORE_SAME = (".claude/archive", "**/.claude/archive")
B9_KEEP_SESSIONS = ("51481ffa-57f8-416f-92ea-cb681856d30b",)  # 사용자 지정 보존 세션(등록도 무접촉)


def b9_quarantine_root(repo, ts, base=None):
    """archive 원본의 격리 폴더 = <기준>/<저장소 이름>/archive-<ts>. 저장소 안 경로는 쓰지 않는다(git add -A 노출 방지)."""
    name = os.path.basename(os.path.abspath(repo).rstrip("/")) or "root"
    return os.path.join(os.path.abspath(base or B9_QUARANTINE_BASE), name, "archive-" + ts)


def b9_git_ignore_path():
    """전역 git 무시 파일 경로: core.excludesFile(GIT_CONFIG_GLOBAL 존중) → $XDG_CONFIG_HOME/git/ignore → ~/.config/git/ignore."""
    try:
        cp = subprocess.run(["git", "config", "--global", "--get", "core.excludesFile"], capture_output=True,
                            text=True, timeout=10)
        v = (cp.stdout or "").strip()
        if cp.returncode == 0 and v:
            return os.path.abspath(os.path.expanduser(v))
    except (OSError, subprocess.SubprocessError):
        pass
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = xdg if xdg.startswith("/") else os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "git", "ignore")


def b9_git_ignore_step(dest, ts):
    """--b9-apply 첫 단계: 전역 git 무시 파일에 .claude/archive 1줄을 더한다(있으면 건너뜀, 원본 백업). 실패하면 예외."""
    path = b9_git_ignore_path()
    r = {"path": path, "line": B9_GIT_IGNORE_LINE, "added": False, "backup": None, "existed": False}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        r["existed"] = True
    except FileNotFoundError:
        text = ""
    if any(ln.strip() in B9_GIT_IGNORE_SAME for ln in text.splitlines()):
        return r
    if r["existed"]:
        bdir = os.path.join(dest, "backup", "b9")
        os.makedirs(bdir, exist_ok=True)
        r["backup"] = os.path.join(bdir, "git_ignore." + ts)
        shutil.copy2(path, r["backup"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:  # 덧붙이기 — 무시 파일이 링크여도 링크를 유지한다
        f.write(("" if not text or text.endswith("\n") else "\n") + B9_GIT_IGNORE_LINE + "\n")
    r["added"] = True
    return r


def b9_session_snapshot(chome):
    """session-env 최상위 항목 이름 → inode(lstat, 읽기만). 다른 세션 폴더는 열지 않는다."""
    d = os.path.join(chome, "session-env")
    out = {}
    try:
        names = os.listdir(d)
    except OSError:
        return out
    for n in names:
        try:
            out[n] = os.lstat(os.path.join(d, n)).st_ino
        except OSError:
            pass
    return out


def b9_untracked(root):
    """git status 의 미추적(??) 줄 집합. 실패하면 None."""
    try:
        cp = subprocess.run(["git", "--no-optional-locks", "-C", root, "status", "--porcelain"],
                            capture_output=True, text=True, timeout=60, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.SubprocessError):
        return None
    if cp.returncode != 0:
        return None
    return {ln for ln in (cp.stdout or "").splitlines() if ln.startswith("??")}


def b9_git_tracked(root, path):
    """path 아래에 git 추적 파일이 하나라도 있으면 True(판정 실패도 True — 보수)."""
    try:
        cp = subprocess.run(["git", "--no-optional-locks", "-C", root, "ls-files", "-z", "--",
                             os.path.relpath(path, root)], capture_output=True, text=True, timeout=30,
                            env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.SubprocessError):
        return True
    return cp.returncode != 0 or bool((cp.stdout or "").strip("\0"))


def b9_dev(path):
    """path 또는 가장 가까운 존재하는 조상의 파일시스템 장치 번호."""
    p = os.path.abspath(path)
    while not os.path.lexists(p):
        q = os.path.dirname(p)
        if q == p:
            break
        p = q
    try:
        return os.stat(p).st_dev
    except OSError:
        return None


def b9_inside_git(path):
    """path 의 조상 중 .git 을 가진 폴더가 있으면 그 폴더(저장소 안), 없으면 None."""
    p = os.path.abspath(path)
    while True:
        if os.path.lexists(os.path.join(p, ".git")):
            return p
        q = os.path.dirname(p)
        if q == p:
            return None
        p = q


def b9_files(root):
    """root 아래 일반 파일 상대경로 → sha256(링크는 따라가지 않고 대상 문자열로 센다)."""
    out = {}
    for dp, dns, fns in os.walk(root):  # followlinks=False — 디렉터리 링크는 내려가지 않고 항목으로 센다
        dlinks = [d for d in dns if os.path.islink(os.path.join(dp, d))]
        dns[:] = [d for d in dns if d not in dlinks]
        for n in fns + dlinks:
            p = os.path.join(dp, n)
            rel = os.path.relpath(p, root)
            if os.path.islink(p):
                out[rel] = "link:" + os.readlink(p)
                continue
            h = hashlib.sha256()
            try:
                with open(p, "rb") as f:
                    for blk in iter(lambda: f.read(1 << 20), b""):
                        h.update(blk)
            except OSError:
                out[rel] = None
                continue
            out[rel] = h.hexdigest()
    return out


def b9_load_approval(path):
    """승인 파일(JSON)의 선택지 글자. {"source_ref":"c9_b9_approval","choice":"A"|"B"|"C"|"D", ...}."""
    with open(path, "r", encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict):
        raise ValueError("승인 파일이 객체가 아니다")
    ch = str(d.get("choice") or d.get("answer") or "").strip()[:1].upper()
    if ch not in ("A", "B", "C", "D"):
        raise ValueError("승인 선택지(choice)가 A·B·C·D 로 시작하지 않는다")
    return ch, d


def b9_apply_candidates(a, dest, scopes, ts, now):
    """승인 범위 안 이동 후보와 건너뜀 목록. 파일 시스템을 바꾸지 않는다."""
    chome = os.path.abspath(a.b9_claude_home or os.path.join(os.path.expanduser("~"), ".claude"))
    qdir = os.path.join(dest, "quarantine", "b9-" + ts)
    cands, skipped = [], []

    def add(src, dst, kind, link, method="rename", extra=None):
        it = {"src": src, "dst": dst, "kind": kind, "compat_link": link, "method": method}
        it.update(extra or {})
        if os.path.basename(src.rstrip("/")) in B9_ATOMIC_KEEP:
            skipped.append({"src": src, "reason": "atomic_keep"})
        elif os.path.islink(src):
            skipped.append({"src": src, "reason": "already_link"})
        elif os.path.lexists(dst):
            skipped.append({"src": src, "dst": dst, "reason": "dst_exists"})
        elif method == "rename" and b9_dev(src) != b9_dev(dst):
            skipped.append({"src": src, "dst": dst, "reason": "cross_device"})
        else:
            cands.append(it)

    for p, spec in b9_match_items(chome, B9_CLAUDE_HOME_ITEMS):
        kind = spec[1]
        if kind not in scopes:
            skipped.append({"src": p, "reason": "scope"})
            continue
        if kind == "quarantine":
            add(p, os.path.join(qdir, "home", os.path.basename(p)), kind, False)
            continue
        dst = os.path.join(dest, spec[2], os.path.basename(p)) \
            if spec[2] in ("cache", "logs", "backup/settings") else os.path.join(dest, spec[2])
        add(p, dst, kind, True)
    main = b9_main_root(a.project or find_git_root(os.getcwd()))
    if main:
        for p, spec in b9_match_items(os.path.join(main, ".claude"), B9_REPO_ITEMS):
            nested = os.path.basename(p) == ".git"
            if ("nested_git" if nested else "quarantine") not in scopes:
                skipped.append({"src": p, "reason": "scope"})
                continue
            if not nested and b9_git_tracked(main, p):
                skipped.append({"src": p, "reason": "git_tracked"})  # 옮기면 저장소에 추적 파일 삭제가 생긴다
                continue
            add(p, os.path.join(qdir, "repo", os.path.basename(p)), "nested_git" if nested else "quarantine", False)
    if "registrations" in scopes:
        reg_dirs = a.registry_dir if a.registry_dir else [os.path.join(chome, "sessions")]
        dead, _ = b9_dead_registration_list(reg_dirs)
        for p in dead:
            try:
                old = now - os.lstat(p).st_mtime >= B9_REG_DAYS * DAY
            except OSError:
                continue
            sid = ""
            try:
                with open(p, "r", encoding="utf-8") as f:
                    sid = str((json.load(f) or {}).get("sessionId") or "")
            except (OSError, ValueError, AttributeError):
                pass
            if sid in B9_KEEP_SESSIONS:
                skipped.append({"src": p, "reason": "keep_session"})
            elif not old:
                skipped.append({"src": p, "reason": "registration_recent"})
            else:
                add(p, os.path.join(qdir, "sessions", os.path.basename(p)), "registrations", False)
    if "archive" in scopes:
        for name, arc in b9_archive_sources(a):
            root = os.path.dirname(os.path.dirname(arc))
            dst = os.path.join(dest, "archive", name)
            if not a.b9_force_copy and b9_dev(arc) == b9_dev(dst):
                add(arc, dst, "archive", True, "rename", {"repo": root})
                continue
            q = b9_quarantine_root(root, ts, a.b9_quarantine_base)
            inside = b9_inside_git(os.path.dirname(q))
            if inside:
                skipped.append({"src": arc, "quarantine": q, "reason": "quarantine_inside_repo:" + inside})
            elif b9_dev(q) != b9_dev(arc):
                skipped.append({"src": arc, "quarantine": q, "reason": "quarantine_cross_device"})
            else:
                add(arc, dst, "archive", True, "copy", {"repo": root, "quarantine": q})
    return cands, skipped, chome


def b9_do_move(it, rep):
    """후보 하나를 옮긴다. rename: 새 위치로 rename + (호환)옛 위치 링크. copy: 복사·대조 → 원본 격리 rename → 링크."""
    src, dst = it["src"], it["dst"]
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if it["method"] == "copy":
        before = b9_files(src)
        shutil.copytree(src, dst, symlinks=True, copy_function=shutil.copy2)
        got, again = b9_files(dst), b9_files(src)
        if got != before or again != before:
            rep["archive_skipped"].append({"src": src, "copy": dst, "files_before": len(before),
                                           "files_copy": len(got), "files_now": len(again),
                                           "reason": "count_or_sha_mismatch"})
            return False  # 원본·옛 위치 무변경, 복사본은 남긴다(삭제 0)
        it["files"] = len(before)
        q = it["quarantine"]
        os.makedirs(os.path.dirname(q), exist_ok=True)
        t0 = time.monotonic()
        os.rename(src, q)
        os.symlink(dst, src)
        it["window_ms"] = round((time.monotonic() - t0) * 1000, 3)
        rep["quarantine_roots"].append(q)
        return True
    t0 = time.monotonic()
    os.rename(src, dst)
    if it["compat_link"]:
        try:
            os.symlink(dst, src)
        except OSError:
            os.rename(dst, src)  # 링크를 못 두면 원위치로 되돌린다
            raise
    it["window_ms"] = round((time.monotonic() - t0) * 1000, 3)
    return True


def run_b9_apply(a):
    """B9 실제 이동(승인 파일 필수). 삭제 0. session-env·살아 있는 /tmp/cc 는 대상이 아니다."""
    now = float(a.now) if a.now is not None else time.time()
    ts = time.strftime("%Y%m%dT%H%M%S", time.localtime(now))
    try:
        choice, appr = b9_load_approval(a.approval)
    except (OSError, ValueError) as e:
        print("B9_APPLY refused: 승인 파일을 읽을 수 없다 (%s)" % e)
        return 2
    if choice == "C":
        print("B9_APPLY refused: 승인 답이 C(보류)다 — 아무것도 옮기지 않는다")
        return 3
    scopes = B9_APPROVAL_SCOPES[choice]
    dest = b9_dest_home(a)
    rep = {"version": 1, "mode": "b9-apply", "started": iso(now), "ts": ts, "dest_home": dest,
           "approval": {"path": os.path.abspath(a.approval), "choice": choice,
                        "source_ref": appr.get("source_ref")}, "scopes": list(scopes),
           "deleted": 0, "planned": 0, "moved_items": [], "skipped": [], "archive_skipped": [], "errors": [],
           "atomic_kept": list(B9_ATOMIC_KEEP), "quarantine_roots": [], "git_ignore": None,
           "touched_session_env": 0, "tmpcfg_live_moved": 0}
    os.makedirs(os.path.join(dest, "state"), exist_ok=True)
    lockf = open(os.path.join(dest, "state", "b9_apply.lock"), "a")
    try:
        try:
            fcntl.flock(lockf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("B9_APPLY refused: 다른 b9 실행이 잠금을 쥐고 있다")
            return 4
        cands, skipped, chome = b9_apply_candidates(a, dest, scopes, ts, now)
        rep["skipped"] = skipped
        rep["planned"] = len(cands)
        rep["session_env_before"] = b9_session_snapshot(chome)
        roots = []
        main = b9_main_root(a.project or find_git_root(os.getcwd()))
        for r in [main] + [c["repo"] for c in cands if c.get("repo")]:
            if r and r not in roots:
                roots.append(r)
        before = {r: b9_untracked(r) for r in roots}
        try:
            rep["git_ignore"] = b9_git_ignore_step(dest, ts)  # 첫 단계 — 실패하면 아무것도 옮기지 않는다
        except OSError as e:
            rep["errors"].append("git_ignore_step: %s" % e)
            cands = []
        senv = os.path.realpath(os.path.join(chome, "session-env"))
        for it in cands:
            rs = os.path.realpath(it["src"])
            if rs == senv or rs.startswith(senv + "/"):
                rep["skipped"].append({"src": it["src"], "reason": "session_env"})  # 구성상 없음 — 이중 방어
                rep["planned"] -= 1
                continue
            if rs.startswith("/tmp/cc-"):
                rep["skipped"].append({"src": it["src"], "reason": "tmpcfg"})
                rep["planned"] -= 1
                continue
            try:
                if b9_do_move(it, rep):
                    rep["moved_items"].append(it)
                else:
                    rep["planned"] -= 1
            except OSError as e:
                rep["errors"].append("%s: %s" % (it["src"], e))
                break  # 첫 오류에서 멈춘다(보수) — 이미 옮긴 항목은 보고서로 되돌릴 수 있다
        rep["session_env_after"] = b9_session_snapshot(chome)
        rep["git_untracked_new"] = {}
        rep["check_ignore"] = {}
        for r in roots:
            aft = b9_untracked(r)
            rep["git_untracked_new"][r] = sorted(aft - before[r]) if aft is not None and before[r] is not None \
                else ["<git status 실패>"]
            if os.path.islink(os.path.join(r, ".claude", "archive")):
                try:
                    cp = subprocess.run(["git", "--no-optional-locks", "-C", r, "check-ignore", "-q", ".claude/archive"],
                                        capture_output=True, timeout=20)
                    rep["check_ignore"][r] = cp.returncode
                except (OSError, subprocess.SubprocessError):
                    rep["check_ignore"][r] = 99
        rep["git_untracked_new_total"] = sum(len(v) for v in rep["git_untracked_new"].values())
        rep["finished"] = iso(time.time())
    finally:
        lockf.close()
    for it in rep["moved_items"]:
        print("  moved %-12s %s → %s%s" % (it["kind"], it["src"], it["dst"], " (link)" if it["compat_link"] else ""))
    for s in rep["skipped"]:
        if s["reason"] != "scope":
            print("  skip  %-22s %s" % (s["reason"], s["src"]))
    print("B9_APPLY choice=%s planned=%d moved=%d deleted=0 skipped=%d archive_skipped=%d errors=%d git_untracked_new=%d"
          " touched_session_env=0 tmpcfg_live_moved=0"
          % (choice, rep["planned"], len(rep["moved_items"]), len(rep["skipped"]), len(rep["archive_skipped"]),
             len(rep["errors"]), rep["git_untracked_new_total"]))
    try:
        os.makedirs(os.path.dirname(os.path.abspath(a.report)), exist_ok=True)
        with open(a.report, "w", encoding="utf-8") as f:
            json.dump(rep, f, ensure_ascii=False, indent=1)
    except OSError as e:
        print("  error report_write_failed: %s" % e)
        return 1
    return 1 if rep["errors"] else 0


def b9_merge_plan(frm, to):
    """frm 의 파일을 to 로 옮길 때 이름이 겹치는 상대경로 목록(내용이 같으면 겹침이 아니다)."""
    fa, fb = b9_files(frm), b9_files(to) if os.path.isdir(to) else {}
    return [rel for rel, h in fa.items() if rel in fb and fb[rel] != h], fa, fb


def run_b9_rollback(a):
    """--b9-apply 보고서대로 되돌린다. 이동 뒤 새 위치에 생긴 파일도 원위치로 옮기고, 이름이 겹치면 그 항목만 거부한다.
    전역 git 무시에 더한 1줄은 남긴다(무해). 삭제 0 — 지우는 것은 b9 가 만든 호환 링크뿐이다."""
    try:
        with open(a.b9_rollback, "r", encoding="utf-8") as f:
            src_rep = json.load(f)
    except (OSError, ValueError) as e:
        print("B9_ROLLBACK refused: 보고서를 읽을 수 없다 (%s)" % e)
        return 2
    if not isinstance(src_rep, dict) or src_rep.get("mode") != "b9-apply":
        print("B9_ROLLBACK refused: b9-apply 보고서가 아니다")
        return 2
    rep = {"version": 1, "mode": "b9-rollback", "started": iso(time.time()), "from_report": os.path.abspath(a.b9_rollback),
           "restored": [], "refused": [], "errors": [], "deleted": 0, "links_removed": 0, "left_copies": [],
           "git_ignore_kept": (src_rep.get("git_ignore") or {}).get("path")}
    for it in reversed(src_rep.get("moved_items") or []):
        src, dst = it.get("src"), it.get("dst")
        ours = os.path.islink(src) and os.path.realpath(src) == os.path.realpath(dst)
        try:
            if it.get("method") == "copy":
                q = it.get("quarantine")
                if not q or not os.path.isdir(q):
                    rep["refused"].append({"src": src, "reason": "quarantine_missing"})
                    continue
                if os.path.lexists(src) and not ours:
                    rep["refused"].append({"src": src, "reason": "src_occupied"})
                    continue
                conflicts, fa, fb = b9_merge_plan(dst, q) if os.path.isdir(dst) else ([], {}, {})
                if conflicts:
                    rep["refused"].append({"src": src, "reason": "conflict", "paths": conflicts[:20]})
                    continue
                added = [rel for rel in fa if rel not in fb]
                for rel in added:  # 새 위치에만 생긴 파일을 격리 원본에 복사한다(새 위치 사본은 남긴다)
                    os.makedirs(os.path.dirname(os.path.join(q, rel)), exist_ok=True)
                    shutil.copy2(os.path.join(dst, rel), os.path.join(q, rel), follow_symlinks=False)
                if ours:
                    os.unlink(src)
                    rep["links_removed"] += 1
                os.rename(q, src)
                rep["left_copies"].append(dst)
                rep["restored"].append({"src": src, "from": q, "added": len(added)})
                continue
            if not os.path.lexists(dst):
                rep["refused"].append({"src": src, "reason": "dst_missing"})
                continue
            if ours:
                os.unlink(src)
                rep["links_removed"] += 1
                os.rename(dst, src)
                rep["restored"].append({"src": src, "from": dst, "added": None})
            elif not os.path.lexists(src):
                os.makedirs(os.path.dirname(src), exist_ok=True)
                os.rename(dst, src)
                rep["restored"].append({"src": src, "from": dst, "added": None})
            elif os.path.isdir(src) and not os.path.islink(src) and os.path.isdir(dst):
                conflicts, fa, fb = b9_merge_plan(dst, src)
                if conflicts:
                    rep["refused"].append({"src": src, "reason": "conflict", "paths": conflicts[:20]})
                    continue
                moved = 0
                for rel in fa:
                    if rel in fb:
                        continue  # 내용이 같은 파일은 그대로 둔다
                    os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
                    os.rename(os.path.join(dst, rel), os.path.join(src, rel))
                    moved += 1
                rep["restored"].append({"src": src, "from": dst, "added": moved, "merged": True})
            else:
                rep["refused"].append({"src": src, "reason": "src_occupied"})
        except OSError as e:
            rep["errors"].append("%s: %s" % (src, e))
    for r in rep["restored"]:
        print("  restored %s ← %s" % (r["src"], r["from"]))
    for r in rep["refused"]:
        print("  refused  %-18s %s" % (r["reason"], r["src"]))
    print("B9_ROLLBACK restored=%d refused=%d errors=%d links_removed=%d deleted=0"
          % (len(rep["restored"]), len(rep["refused"]), len(rep["errors"]), rep["links_removed"]))
    if a.report:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(a.report)), exist_ok=True)
            with open(a.report, "w", encoding="utf-8") as f:
                json.dump(rep, f, ensure_ascii=False, indent=1)
        except OSError as e:
            print("  error report_write_failed: %s" % e)
            return 1
    if rep["errors"]:
        return 1
    return 5 if rep["refused"] else 0


# ─────────────────────────── 인자 ───────────────────────────
def build_parser():
    home = os.path.expanduser("~")
    p = argparse.ArgumentParser(description="하네스 임시 파일 판정·승격·정리(dry-run 기본)")
    p.add_argument("--scope", choices=["self", "sessions", "repo", "tmp", "emulator", "gc", "aged", "budget", "convlog", "finish", "work", "all"],
                   help="정리 범위(필수. --b9-dry-run 단독 실행 때만 생략)")
    p.add_argument("--b9-dry-run", action="store_true",
                   help="B9 이동 계획 보고(archive 건수 대조·캐시·백업·공유 상태·격리 후보·/tmp/cc-<ID> 고아·죽은 등록). 삭제·이동 0, --report 만 쓴다")
    p.add_argument("--b9-dest-home", help="b9: 새 위치 하네스 홈(기본 HARNESS_HOME, 없으면 ~/.harness)")
    p.add_argument("--b9-claude-home", help="b9: 옛 위치 사용자 설정 폴더(기본 ~/.claude)")
    p.add_argument("--b9-apply", action="store_true",
                   help="B9 실제 이동(단독). --approval <승인 json>(choice A·B·D) 과 --report 필수. 삭제 0, 옛 위치에 호환 링크")
    p.add_argument("--approval", help="b9-apply: 사용자 승인 파일 {\"source_ref\":\"c9_b9_approval\",\"choice\":\"A|B|C|D\"}")
    p.add_argument("--b9-rollback", metavar="REPORT", help="b9-apply 보고서대로 되돌린다(추가분 원위치, 겹치면 그 항목만 거부)")
    p.add_argument("--b9-quarantine-base", default=B9_QUARANTINE_BASE,
                   help="b9-apply: /mnt/c archive 원본 격리 기준 폴더(저장소 밖·같은 파일시스템, 기본 %s)" % B9_QUARANTINE_BASE)
    p.add_argument("--b9-force-copy", action="store_true", help=argparse.SUPPRESS)  # 시험 전용: archive 를 복사·격리 경로로
    p.add_argument("--stages", help="finish: 실행할 단계 쉼표 목록(기본 stage_tmp,budget,self,sessions,repo,gc,flags,ledger. preidle·postidle 은 명시할 때만)")
    p.add_argument("--finish-override", action="append", help=argparse.SUPPRESS)
    p.add_argument("--finish-tune", action="append", help=argparse.SUPPRESS)
    p.add_argument("--uuid")
    p.add_argument("--project")
    p.add_argument("--promote", action="store_true")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--auto", action="store_true")
    p.add_argument("--enable-auto", action="store_true")
    p.add_argument("--days", type=int, default=None,
                   help="sessions·work: 죽은 세션 기준 일수(기본 %d) / convlog: 대화 기록 기준 일수(기본 %d)"
                   % (DEAD_SESSION_DAYS, CONVLOG_DAYS))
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
    p.add_argument("--agent", help="budget: 이 팀원만 조기 정리 판정(생략하면 work/*_result.json 의 모든 팀원)")
    p.add_argument("--warn-gb", type=float, default=float(os.environ.get("HC_WORK_WARN_GB", "2")),
                   help="budget: work 크기 경고 임계 GiB(기본 2, 환경변수 HC_WORK_WARN_GB)")
    p.add_argument("--cap-gb", type=float, default=float(os.environ.get("HC_WORK_CAP_GB", "8")),
                   help="budget: work 크기 상한 GiB(기본 8, 환경변수 HC_WORK_CAP_GB). 경고형 상한이라 추가 삭제는 하지 않는다")
    p.add_argument("--walk-budget", type=float, default=5.0, help="budget: 크기 측정 시간 상한 초(기본 5)")
    p.add_argument("--entry-cap", type=int, default=300000, help="budget: 측정 항목 수 상한(기본 30만)")
    p.add_argument("--git-scan-cap", type=int, default=200000, help="budget: 죽은 팀원 폴더의 .git 탐색 항목 수 상한(넘으면 보호)")
    p.add_argument("--legacy-before", type=float, default=BUDGET_LEGACY_BEFORE,
                   help="budget: 폴더 안 최신 mtime 이 이 epoch 초보다 이전인 재생성·죽은 팀원 폴더는 지우지 않고 legacy_hold 로 남긴다(기본 2026-11-25 00:00 KST, 0 이면 끔)")
    p.add_argument("--disk-path", default="/mnt/c", help="budget: 여유 공간을 재는 경로(기본 /mnt/c, 없으면 disk_free 는 null)")
    p.add_argument("--conv-root", default=os.path.join(home, ".claude", "projects"),
                   help="convlog: 대화 기록 폴더(프로젝트 폴더들의 상위, 기본 ~/.claude/projects)")
    p.add_argument("--keep-session", action="append", default=[],
                   help="convlog: 기한과 무관하게 보존할 세션 ID(반복 가능)")
    p.add_argument("--keep-file", default=os.path.join(home, ".claude", "convlog_keep.list"),
                   help="convlog: 보존 세션 ID 목록 파일(한 줄 1 ID, # 주석·빈 줄 허용, 기본 ~/.claude/convlog_keep.list)")
    p.add_argument("--role-registry", default=os.environ.get("ROLE_REGISTRY_DIR", "").strip()
                   or os.path.join(home, ".claude", "role_registry"),
                   help="convlog: 공용 재개 색인 폴더(<폴더>/*/resume_index.jsonl, 기본 ROLE_REGISTRY_DIR 또는 ~/.claude/role_registry). 같은 프로젝트·같은 롤의 최신 1건을 보호하는 근거")
    p.add_argument("--work-root", help="work: 하네스 홈 work 폴더(기본 해석 모듈 harness_home()/work)")
    p.add_argument("--work-marker", help="work: 별도 승인 표식 파일(기본 <하네스 홈>/state/%s). 없으면 --apply 여도 삭제 0" % WORK_APPROVAL_NAME)
    p.add_argument("--select", help="aged: --apply 때 지울 경로 목록 파일(한 줄 1경로, dry-run 보고서의 candidates 경로)")
    return p


def validate(p, a):
    b9 = [x for x in (a.b9_dry_run, a.b9_apply, a.b9_rollback) if x]
    if len(b9) > 1:
        p.error("--b9-dry-run·--b9-apply·--b9-rollback 은 하나만 쓸 수 있습니다")
    if b9:
        if a.scope or a.apply or a.promote or a.enable_auto:
            p.error("b9 모드는 단독 실행 전용입니다(--scope·--apply·--promote·--enable-auto 와 함께 쓸 수 없습니다)")
        if a.b9_apply and (not a.approval or not a.report):
            p.error("--b9-apply 는 --approval <승인 파일> 과 --report <보고서> 가 필요합니다")
    elif not a.scope:
        p.error("--scope 가 필요합니다")
    if a.uuid is not None and not UUID_RE.fullmatch(a.uuid):
        p.error("--uuid 형식이 UUID 가 아닙니다")
    if a.scope == "self" and not a.uuid:
        p.error("--scope self 는 --uuid 가 필요합니다")
    if a.scope == "gc" and not a.uuid:
        p.error("--scope gc 는 --uuid 가 필요합니다")
    if a.scope == "budget" and not a.uuid:
        p.error("--scope budget 은 --uuid 가 필요합니다")
    if a.scope == "finish":
        if not a.uuid or not a.project:
            p.error("--scope finish 는 --uuid 와 --project 가 필요합니다")
        valid = [s[0] for s in FINISH_ALL]
        if a.stages is not None:
            names = [s for s in a.stages.split(",") if s]
            if not names or any(n not in valid for n in names):
                p.error("--stages 는 %s 중 쉼표 목록이어야 합니다" % ",".join(valid))
    elif a.stages is not None:
        p.error("--stages 는 --scope finish 에서만 쓸 수 있습니다")
    if a.agent is not None and not BUDGET_NAME_RE.fullmatch(a.agent):
        p.error("--agent 이름 형식이 맞지 않습니다")
    if a.warn_gb <= 0 or a.cap_gb <= 0 or a.warn_gb > a.cap_gb:
        p.error("--warn-gb/--cap-gb 는 0 보다 크고 warn 이 cap 이하여야 합니다")
    if a.walk_budget < 0 or a.entry_cap < 1:
        p.error("--walk-budget/--entry-cap 값이 잘못됐습니다")
    if a.quarantine_days < 1:
        p.error("--quarantine-days 는 1 이상이어야 합니다")
    if a.max_item_mb <= 0:
        p.error("--max-item-mb 는 0 보다 커야 합니다")
    if a.days is None:  # 범위별 기본값 — 죽은 세션(sessions·work·all) 30일, 대화 기록(convlog) 7일
        a.days = CONVLOG_DAYS if a.scope == "convlog" else DEAD_SESSION_DAYS
    if a.days < 1:
        p.error("--days 는 1 이상이어야 합니다")
    for k in a.keep_session:
        if not UUID_RE.fullmatch(k):
            p.error("--keep-session 형식이 UUID 가 아닙니다")
    if a.max_dirs < 0 or a.budget < 0:
        p.error("--max-dirs/--budget 은 0 이상이어야 합니다")
    if a.aged_days < 1 or a.wt_days < 1:
        p.error("--aged-days/--wt-days 는 1 이상이어야 합니다")
    if a.scope == "aged" and a.apply and not a.select:
        p.error("apply_requires_select: aged 의 --apply 는 --select 파일(지울 경로 목록)이 필요합니다")
    if a.select is not None and not os.path.isfile(a.select):
        p.error("--select 파일이 없습니다: %s" % a.select)


# ─────────────────────────── finish: ofinish 정리 일괄 실행 ───────────────────────────
# 단계 정의: (이름, 최소 필요 시간 초, 단계 상한 초). 최소 필요 시간 = 내부 --budget + 5(내부 예산 없는 단계는 고정값)
FINISH_STAGES = (("stage_tmp", 5, 15), ("budget", 10, 20), ("self", 30, 45), ("sessions", 25, 40),
                 ("repo", 15, 30), ("gc", 25, 40), ("flags", 3, 10), ("ledger", 10, 30))
FINISH_OPTIONAL = (("preidle", 10, 20), ("postidle", 3, 5))
FINISH_ALL = FINISH_STAGES + FINISH_OPTIONAL
FINISH_DEFAULT_BUDGET = 85.0
FINISH_KILL_GRACE = 2.0
FINISH_FLAG_FILES = ("skill_direct", "otest_done", "ui_test_done", "reroute_count", "classification",
                     "session_full", "agent_stats.json", "checkpoint.jsonl", ".phase_batches.written")
FINISH_FLAG_DIRS = ("agents", "evidence", "panes", "compact", "work")
FINISH_PRE_FILES = ("team_name", "classification", "entry_tier", "peer_notified.json",
                    "peer_check_done", "peer_finish_done")
FINISH_POST_FILES = ("ofinish_recurse_count", "docs_gate_tier")


def finish_kill_group(proc):
    """걸림 보호 종료. 새 세션으로 띄운 자식의 양수 pgid 만 os.killpg 한다(셸 kill·음수 pid 금지)."""
    import signal
    pgid = proc.pid
    note = ""
    try:
        own = os.getpgid(0)
    except OSError:
        own = -1
    if pgid > 1 and pgid != own:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        end = time.monotonic() + FINISH_KILL_GRACE
        while time.monotonic() < end and proc.poll() is None:
            time.sleep(0.05)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    else:
        note = "killpg_skipped_pgid(손자 프로세스 잔존 가능)"
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    return note


def finish_run_child(cmd, timeout, env=None):
    """하위 프로세스 1개를 새 세션으로 실행. (rc, 출력, timed_out, note). 출력은 임시 파일로 받아 손자가 파이프를 잡아도 막히지 않는다."""
    with tempfile.TemporaryFile() as out:
        try:
            proc = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    start_new_session=True, env=env)
        except OSError as e:
            return 127, "", False, "spawn_failed: %s" % e
        timed_out, note = False, ""
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            note = finish_kill_group(proc)
        out.seek(0)
        text = out.read().decode("utf-8", "replace")
    rc = proc.returncode if proc.returncode is not None else -9
    return rc, text, timed_out, note


def finish_session_dir(a):
    d = gc_session_dirs(a)
    return d[0] if d else None


def finish_state(sd):
    try:
        with open(os.path.join(sd, "state"), encoding="utf-8") as f:
            t = f.read().split()
        return t[0] if t else ""
    except OSError:
        return ""


def finish_rm(path, apply):
    """파일·링크·폴더 하나를 지운다(부재는 정상). 반환: 지운 것(또는 dry-run 이면 지울 것)이 있으면 True."""
    if not os.path.lexists(path):
        return False
    if not apply:
        return True
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        return True
    except OSError:
        return False


def finish_roof(sd):
    if os.path.exists(os.path.join(sd, "oroof_active")) or os.path.exists(os.path.join(sd, "oroof_active.json")):
        return True
    try:
        with open(os.path.join(sd, "status"), encoding="utf-8") as f:
            return "ROOF" in f.read()
    except OSError:
        return False


def finish_rm_keep(path, apply, held):
    """폴더를 지우되 보호 표식(.harness_keep 일반 파일)이 든 폴더는 남긴다. 표식 없는 형제·파일은 지운다.

    held 에 보존한 폴더 경로를 더한다. 반환: 지운 것(또는 dry-run 이면 지울 것)이 있으면 True.
    """
    if not os.path.isdir(path) or os.path.islink(path):
        return finish_rm(path, apply)
    mark = os.path.join(path, BUDGET_KEEP_MARK)
    if os.path.isfile(mark) and not os.path.islink(mark):
        held.append(path)
        return False
    found = budget_scan_marks(path, time.monotonic() + 2.0, 2000, want_git=False)
    if found is False:
        return finish_rm(path, apply)
    removed = False  # 표식이 있거나 끝까지 못 봤으면 한 단계씩 내려가 표식 없는 항목만 지운다
    try:
        ents = sorted(os.listdir(path))
    except OSError:
        held.append(path)
        return False
    for ent in ents:
        removed = finish_rm_keep(os.path.join(path, ent), apply, held) or removed
    if apply:
        rmdir_if_empty(path)
    return removed


def finish_flags(sd, apply):
    """CLEANUP_FILES 4-1 삭제 목록. 반환 note. 폴더 안팎의 .harness_keep 표식 폴더는 ROOF 여부와 무관하게 남긴다.

    D-41: ROOF(검증 루프 진행 중)이면 evidence/ 는 통째로 남긴다. oroof·oto Phase 2 가 ofinish 뒤에
    evidence/ 판정 증거(build_result·test_result·record 증거)를 읽기 때문이다. 다른 4-1 폴더·파일은 종전대로 지운다.
    """
    n = 0
    held = []
    for name in FINISH_FLAG_FILES:
        n += 1 if finish_rm(os.path.join(sd, name), apply) else 0
    sd_mark = os.path.join(sd, BUDGET_KEEP_MARK)
    sd_keep = os.path.isfile(sd_mark) and not os.path.islink(sd_mark)  # 상위(세션 폴더) 표식이면 4-1 폴더 전부 보존
    roof = finish_roof(sd)
    for name in FINISH_FLAG_DIRS:
        p = os.path.join(sd, name)
        if sd_keep and os.path.isdir(p) and not os.path.islink(p):
            held.append(p)
            continue
        if roof and name == "evidence" and os.path.isdir(p) and not os.path.islink(p):
            held.append(p)  # D-41: ROOF 중 판정 증거 보존
            continue
        n += 1 if finish_rm_keep(p, apply, held) else 0
    if not roof:
        n += 1 if finish_rm(os.path.join(sd, "team_name"), apply) else 0
        keep = os.path.join(sd, "agent_keep")
        if os.path.isdir(keep) and not os.path.islink(keep):
            for ent in sorted(os.listdir(keep)):
                if ent.startswith("oqa-"):
                    continue  # ofinish 핵심 원칙 '보존_제외' — oqa 질답 팀원 keep 은 남긴다
                n += 1 if finish_rm(os.path.join(keep, ent), apply) else 0
            if apply:
                rmdir_if_empty(keep)
        elif os.path.lexists(keep):
            n += 1 if finish_rm(keep, apply) else 0
    return "removed=%d roof=%s%s%s" % (n, str(roof).lower(), " held_keep=%d" % len(held) if held else "",
                                       "" if apply else " dry-run")


def finish_read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f), ""
    except FileNotFoundError:
        return None, "report_missing"
    except (OSError, ValueError):
        return None, "report_broken"


def finish_banner(sd):
    """Step 5 배너 값. 원본 JSON 이 없거나 깨지면 해당 행에 skip_reason."""
    lg = os.path.join(sd, "logs")
    b = {}
    d, why = finish_read_json(os.path.join(lg, "gc_report.json"))
    if d is None:
        b["gc"] = {"skip_reason": why}
    else:
        g = d.get("gc") if isinstance(d, dict) else None
        if not isinstance(g, dict):
            b["gc"] = {"skip_reason": "gc_missing"}
        else:
            held = g.get("held") or []
            b["gc"] = {"deleted": sum(1 for x in (g.get("deleted") or []) if x.get("applied")),
                       "quarantined": sum(1 for x in (g.get("quarantined") or []) if x.get("applied")),
                       "held": len(held),
                       "held_top": [{"path": x.get("path"), "reason": x.get("reason")} for x in held[:5]],
                       "blocked": g.get("blocked") or ""}
    d, why = finish_read_json(os.path.join(lg, "ledger_report.json"))
    if d is None:
        b["ledger"] = {"skip_reason": why}
    else:
        c = d.get("counts") or {}
        note = d.get("note") or ""
        skipped = [x.split(":", 1)[1] for x in note.split(";") if x.startswith("untracked_skipped:")]
        b["ledger"] = {"created": c.get("created", 0), "modified": c.get("modified", 0),
                       "deleted": c.get("deleted", 0), "untracked_new": c.get("untracked_new", 0),
                       "scan_changed": c.get("scan_changed", 0), "scan_new_dirs": c.get("scan_new_dirs", 0),
                       "scan_partial": "scan_partial" in note.split(";"),
                       "untracked_skipped": skipped[0] if skipped else ""}
    d, why = finish_read_json(os.path.join(lg, "stage_tmp_report.json"))
    if d is None:
        b["stage_tmp"] = {"skip_reason": why}
    else:
        st = d.get("stages") or {}
        t = d.get("total") or {}
        b["stage_tmp"] = {"stages": {k: (v or {}).get("files", 0) for k, v in sorted(st.items())},
                          "total_files": t.get("files", 0), "total_bytes": t.get("bytes", 0)}
    d, why = finish_read_json(os.path.join(lg, "work_budget.json"))
    if d is None:
        b["work"] = {"skip_reason": why}
    else:
        b["work"] = {"total_bytes": d.get("total_bytes", 0), "level": d.get("level", ""),
                     "partial": bool(d.get("partial"))}
    return b


def finish_parse_pairs(items, what):
    out = {}
    for it in items or []:
        k, _, v = it.partition("=")
        if not k or not v:
            raise ValueError("%s 형식은 이름=값 이어야 합니다: %s" % (what, it))
        out[k] = v
    return out


def run_finish(ctx):
    a = ctx.args
    t0 = time.monotonic()
    budget = a.budget if a.budget > 0 else FINISH_DEFAULT_BUDGET
    names_all = [s[0] for s in FINISH_ALL]
    wanted = [s for s in a.stages.split(",") if s] if a.stages else [s[0] for s in FINISH_STAGES]
    overrides = finish_parse_pairs(a.finish_override, "--finish-override")
    tunes = {}
    for k, v in finish_parse_pairs(a.finish_tune, "--finish-tune").items():
        lo, _, hi = v.partition(":")
        tunes[k] = (float(lo), float(hi))
    sd = finish_session_dir(a)
    scripts = os.path.dirname(os.path.abspath(__file__))
    me = os.path.abspath(__file__)
    py = sys.executable or "python3"
    common = ["--session-base", a.session_base, "--log-file", a.log_file, "--marker", a.marker,
              "--profile-glob", a.profile_glob, "--tmp-dir", a.tmp_dir]
    for r in a.registry_dir or []:
        common += ["--registry-dir", r]
    if a.now is not None:
        common += ["--now", repr(a.now)]
    app = ["--apply"] if a.apply else []
    project = a.project or os.getcwd()
    sd_arg = sd or os.path.join(a.session_base, a.uuid)
    cmds = {
        "stage_tmp": [py, "-B", os.path.join(scripts, "stage_tmp.py"), "list", "--json", "--session", sd_arg,
                      "--out", os.path.join(sd_arg, "logs", "stage_tmp_report.json")],
        "budget": [py, "-B", me, "--scope", "budget", "--uuid", a.uuid] + app + ["--fail-open"] + common,
        "self": [py, "-B", me, "--scope", "self", "--uuid", a.uuid, "--project", project, "--promote"] + app
                + ["--budget", "25", "--fail-open"] + common,
        "sessions": [py, "-B", me, "--scope", "sessions", "--uuid", a.uuid, "--days", str(DEAD_SESSION_DAYS)] + app
                    + ["--auto", "--budget", "20", "--max-dirs", "300", "--fail-open"] + common,
        "repo": [py, "-B", me, "--scope", "repo", "--project", project] + app + ["--budget", "10", "--fail-open"] + common,
        "gc": [py, "-B", me, "--scope", "gc", "--uuid", a.uuid, "--project", project] + app
              + ["--budget", "20", "--fail-open"] + common,
        "ledger": [py, "-B", os.path.join(scripts, "file_ledger_report.py"), "--session", sd_arg,
                   "--project", project, "--json", "--scan", "--out", os.path.join(sd_arg, "logs", "ledger_report.json")],
    }
    for k, path in overrides.items():
        base = cmds.get(k, [py, "-B", "x"])
        interp = [py, "-B"] if path.endswith(".py") else ["bash"]
        cmds[k] = interp + [path] + base[3:] if k in cmds else interp + [path]
    prev = []
    if a.stages and sd:
        d, _ = finish_read_json(os.path.join(sd, "logs", "finish_report.json"))
        if isinstance(d, dict):
            prev = [s for s in d.get("stages", []) if isinstance(s, dict)]
    results = {}
    pending_lines = []
    pending_names = []
    for name, mn, cap in FINISH_ALL:
        if name not in wanted:
            continue
        mn, cap = tunes.get(name, (mn, cap))
        rec = {"name": name, "rc": None, "elapsed_sec": 0.0, "timed_out": False, "skipped": False, "note": ""}
        results[name] = rec
        remaining = budget - (time.monotonic() - t0)
        if remaining < mn:
            rec["skipped"] = "deadline"
            rec["note"] = "remaining=%.1f<min=%.1f" % (remaining, mn)
            continue
        needs_sd = name in ("stage_tmp", "flags", "ledger", "preidle", "postidle")
        if needs_sd and not sd:
            rec["skipped"] = "no_session"
            continue
        st = finish_state(sd) if sd else ""
        if name in ("flags", "preidle") and st != "FINISH":
            rec["skipped"] = "not_finish"
            rec["note"] = "state=%s" % (st or "-")
            continue
        if name == "postidle" and st != "IDLE":
            rec["skipped"] = "not_idle"
            rec["note"] = "state=%s" % (st or "-")
            continue
        s0 = time.monotonic()
        timeout = max(mn, min(cap, remaining))
        try:
            if name == "flags":
                rec["rc"] = 0
                rec["note"] = finish_flags(sd, ctx.apply)
            elif name == "postidle":
                n = sum(1 for f in FINISH_POST_FILES if finish_rm(os.path.join(sd, f), ctx.apply))
                rec["rc"] = 0
                rec["note"] = "removed=%d%s" % (n, "" if ctx.apply else " dry-run")
            elif name == "preidle":
                if finish_roof(sd):
                    rec["skipped"] = "roof"
                else:
                    team = ""
                    try:
                        with open(os.path.join(sd, "team_name"), encoding="utf-8") as f:
                            team = f.read().strip()
                    except OSError:
                        pass
                    if "preidle" in overrides:
                        cmd = (([py, "-B"] if overrides["preidle"].endswith(".py") else ["bash"])
                               + [overrides["preidle"], a.uuid, team])
                    else:
                        lib = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"),
                                           "hooks", "lib", "agent_roster_cleanup.sh")
                        cmd = ["bash", "-c", 'export ROSTER_EMIT_TASKSTOP=1; source "$1"; cleanup_agent_roster "$2" "$3"',
                               "_", lib, a.uuid, team]
                    rc, out, to, note = finish_run_child(cmd, timeout)
                    rec["rc"], rec["timed_out"], rec["note"] = rc, to, note
                    for ln in out.splitlines():
                        if ln.startswith("TASKSTOP_PENDING"):
                            pending_lines.append(ln)
                    names = []
                    try:
                        with open(os.path.join(sd, "logs", "taskstop_pending.txt"), encoding="utf-8") as f:
                            names = [x.strip() for x in f.read().splitlines() if x.strip()]
                    except OSError:
                        pass
                    pending_names = names
                    rec["taskstop_pending"] = names
                    n = sum(1 for f in FINISH_PRE_FILES if finish_rm(os.path.join(sd, f), ctx.apply))
                    rec["note"] = (rec["note"] + " removed=%d" % n).strip()
            else:
                rc, out, to, note = finish_run_child(cmds[name], timeout)
                rec["rc"], rec["timed_out"], rec["note"] = rc, to, note
                tail = out.strip().splitlines()[-1:] if out.strip() else []
                if tail and not rec["note"]:
                    rec["note"] = tail[0][:200]
        except Exception as e:  # noqa: BLE001 — 한 단계 예외가 다음 단계를 막지 않는다
            rec["rc"] = 1
            rec["note"] = "exception: %s: %s" % (type(e).__name__, e)
        rec["elapsed_sec"] = round(time.monotonic() - s0, 3)
    merged = []
    for name in names_all:
        if name in results:
            merged.append(results[name])
        else:
            for p in prev:
                if p.get("name") == name:
                    merged.append(p)
    ok = sum(1 for r in merged if not r["skipped"] and r["rc"] == 0 and not r["timed_out"])
    skip = sum(1 for r in merged if r["skipped"])
    fail = len(merged) - ok - skip
    elapsed = round(time.monotonic() - t0, 3)
    rep = {"stages": merged, "elapsed_sec": elapsed,
           "deadline_hit": any(r["skipped"] == "deadline" for r in merged),
           "banner": finish_banner(sd) if sd else {"skip_reason": "no_session"}}
    rep_path = os.path.join(sd, "logs", "finish_report.json") if sd else ""
    if sd:
        try:
            budget_atomic_write(rep_path, rep)
        except OSError as e:
            ctx.err("finish_report_write_failed: %s" % e)
    ctx.report["finish"] = rep
    ctx.report["finish_line"] = "FINISH stages=%d ok=%d fail=%d skipped=%d elapsed=%.1fs report=%s" % (
        len(merged), ok, fail, skip, elapsed, rep_path or "-")
    ctx.report["finish_taskstop_lines"] = pending_lines
    if not a.fail_open and (fail or ctx.report["errors"]):
        ctx.fatal = True


def run(ctx):
    a = ctx.args
    scopes = ["sessions", "repo", "tmp", "emulator"] if a.scope == "all" else [a.scope]
    ctx.report["scopes"] = scopes
    fns = {"self": run_self, "sessions": run_sessions, "repo": run_repo, "tmp": run_tmp,
           "emulator": run_emulator, "gc": run_gc, "aged": run_aged, "budget": run_budget,
           "convlog": run_convlog, "finish": run_finish, "work": run_work}
    for s in scopes:
        # self 는 내부 루프가 예산을 스스로 지키고, 끝의 test_artifacts sweep 은 예산 초과여도 최소 시간을 보장한다
        if s not in ("self", "convlog") and ctx.out_of_time():  # convlog 는 프로젝트 경계에서 스스로 멈추고 incomplete 로 보고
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
    if a.b9_dry_run:
        return run_b9_dry_run(a)  # 로그 파일도 쓰지 않는다(읽기 전용 보고)
    if a.b9_apply:
        return run_b9_apply(a)
    if a.b9_rollback:
        return run_b9_rollback(a)
    a.session_base = os.path.abspath(a.session_base)
    if a.scope == "finish" and a.budget == 0:
        a.budget = FINISH_DEFAULT_BUDGET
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
    if getattr(ctx, "fatal", False) and not a.fail_open:
        rc = rc or 1  # convlog fail-closed 중단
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
