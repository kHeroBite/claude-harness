# 파일 생성·수정 장부(ledger) 기록·사이클 시작 미추적 스냅샷·로더를 제공하는 라이브러리
"""파일 변경 장부.

부명령
  record                       stdin=PostToolUse hook JSON → 자기 세션 file_ledger/ledger.jsonl 1줄 append.
                               출력 없음, 항상 rc 0(fail-open).
  record --spool F --sess D --ts T
                               래퍼가 남긴 spool 파일 F(D/file_ledger/spool/ 안)를 읽어 기록하고 지운다.
                               래퍼가 분리 프로세스로 띄운다(래퍼 동기 구간에 python·git 없음).
  snapshot --uuid U --root R [--config-dir C]
                               git status 의 미추적(??) 목록을 file_ledger/snap_<sha1(R)[:12]>.json 에 저장. rc 0.

함수(정리 엔진 harness_cleanup.py --scope gc 가 import)
  load_entries(sess_dirs) -> list[dict]
  load_snapshot(sess_dirs, root) -> dict | None
  snap_name(root) -> str

세션 격리 §(a): 쓰기는 <CLAUDE_CONFIG_DIR 또는 ~/.claude>/session-env/<U>/ 가 이미 있을 때만 그 안에만 한다.
세션 폴더를 새로 만들지 않는다(타 세션 폴더 생성 금지).
"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# 정본 전환 뒤 세션 폴더 실체 꼴 …/work/<실행기 ID>/env/<UUID>/
WORK_ENV_RE = re.compile(r"/work/[A-Za-z0-9][A-Za-z0-9._-]*/env/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/")
PARENT_RE = re.compile(r"--parent-session-id\s+(" + UUID_RE.pattern + r")")

LEDGER_DIR = "file_ledger"
LEDGER_FILE = "ledger.jsonl"
LEDGER_OLD = "ledger.1.jsonl"
LEDGER_LOCK = "ledger.lock"
ROTATE_BYTES = 2 * 1024 * 1024
LOCK_WAIT_SEC = 1.0
SNAP_LOCK_STALE_SEC = 60
GIT_ROOT_TIMEOUT = 2
GIT_STATUS_TIMEOUT = 20

# 기록 대상 도구
OIO = "mcp__oio__"
TOOLS = {
    OIO + "file_write", OIO + "file_edit", OIO + "file_copy", OIO + "file_move", OIO + "file_rename",
    OIO + "dir_create", OIO + "dir_move", OIO + "dir_rename", OIO + "file_delete", OIO + "dir_delete",
    "Write", "Edit", "MultiEdit",
}
MOVE_TOOLS = {OIO + "file_move", OIO + "file_rename", OIO + "dir_move", OIO + "dir_rename"}

# 경로 인자 별칭
PATH_KEYS = ("path", "file_path", "filepath")
SRC_KEYS = ("source", "src")
DST_KEYS = ("destination", "dest", "dst", "to", "target", "new_path")
NAME_KEYS = ("new_name", "name")


# ───────────────────────── 공용 ─────────────────────────

def config_base(config_dir=None):
    """세션 폴더의 기준 설정 폴더. 인자 > CLAUDE_CONFIG_DIR > ~/.claude."""
    if config_dir:
        return config_dir
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def session_dir(uuid, config_dir=None):
    """UUID 형식이 맞고 세션 폴더가 이미 있으면 그 경로, 아니면 None(만들지 않는다)."""
    if not uuid or not UUID_RE.fullmatch(uuid):
        return None
    d = os.path.join(config_base(config_dir), "session-env", uuid)
    return d if os.path.isdir(d) else None


def snap_name(root):
    """저장소 루트별 시작 스냅샷 파일 이름(snap_<sha1(realpath(root))[:12]>.json)."""
    rp = os.path.realpath(root) if root else ""
    return "snap_" + hashlib.sha1(rp.encode("utf-8", "surrogateescape")).hexdigest()[:12] + ".json"


def cycle_start(sess):
    """사이클 시작 시각(epoch 초 정수). pipeline_start_time → evidence/ok_started mtime → None."""
    try:
        with open(os.path.join(sess, "pipeline_start_time"), "r", encoding="utf-8", errors="replace") as f:
            digits = re.sub(r"[^0-9]", "", f.read(64))
        if digits:
            return int(digits[:10])  # ms·ns 표기여도 초 단위 10자리로 맞춘다
    except (OSError, ValueError):
        pass
    try:
        return int(os.stat(os.path.join(sess, "evidence", "ok_started")).st_mtime)
    except OSError:
        return None


def _ancestor_parent_uuid(max_depth=12):
    """조상 프로세스 argv 의 --parent-session-id 값(최대 12단계)."""
    pid = os.getpid()
    for _ in range(max_depth):
        if not pid or pid == 1:
            break
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as f:
                argv = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
            m = PARENT_RE.search(argv)
            if m:
                return m.group(1)
            ppid = None
            with open("/proc/%d/status" % pid, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("PPid:"):
                        ppid = int(line.split()[1])
                        break
            pid = ppid
        except (OSError, ValueError, IndexError):
            break
    return None


def resolve_session(data):
    """조상 argv → PIPELINE_UUID → 입력 session_id 순으로 세션 폴더가 이미 있는 첫 UUID 의 폴더."""
    cands = [_ancestor_parent_uuid(), os.environ.get("PIPELINE_UUID", ""), str(data.get("session_id") or "")]
    for u in cands:
        d = session_dir((u or "").strip())
        if d:
            return d
    return None


def _abs(p, base):
    if not isinstance(p, str) or not p.strip():
        return None
    p = os.path.expanduser(p.strip())
    if not os.path.isabs(p):
        p = os.path.join(base or os.getcwd(), p)
    return os.path.realpath(os.path.normpath(p))  # realpath -m 상당(없는 경로도 정규화)


def _first(ti, keys):
    for k in keys:
        v = ti.get(k)
        if isinstance(v, str) and v.strip():
            return v
    return None


def _resp_dict(resp):
    """tool_response 를 dict 로 판독(dict / JSON 문자열 / MCP content 목록). 실패 시 {}."""
    if isinstance(resp, dict):
        if "success" in resp or "action" in resp or "type" in resp:
            return resp
        content = resp.get("content")
        if isinstance(content, list):
            return _resp_dict(content)
        return resp
    if isinstance(resp, str):
        try:
            v = json.loads(resp)
            return v if isinstance(v, dict) else {}
        except ValueError:
            return {}
    if isinstance(resp, list):
        for it in resp:
            txt = it.get("text") if isinstance(it, dict) else (it if isinstance(it, str) else None)
            if isinstance(txt, str):
                try:
                    v = json.loads(txt)
                    if isinstance(v, dict):
                        return v
                except ValueError:
                    continue
    return {}


def git_root(path):
    """path(없으면 가장 가까운 기존 조상) 기준 git toplevel. 실패·저장소 밖이면 ""."""
    d = path if os.path.isdir(path) else os.path.dirname(path)
    while d and not os.path.isdir(d):
        nd = os.path.dirname(d)
        if nd == d:
            break
        d = nd
    if not d or not os.path.isdir(d):
        return ""
    try:
        r = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"], capture_output=True,
                           text=True, timeout=GIT_ROOT_TIMEOUT)
        if r.returncode == 0 and r.stdout.strip():
            return os.path.realpath(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


# ───────────────────────── record ─────────────────────────

def classify(tool, ti, resp, base):
    """도구 입력·응답 → [(op, 절대경로)]. 대상 아님·판독 불가면 []."""
    out = []
    if tool == OIO + "file_write":
        p = _abs(_first(ti, PATH_KEYS), base)
        act = str(resp.get("action") or "")
        op = "create" if act == "created" else ("modify" if act == "overwritten" else "write")
        if p:
            out.append((op, p))
    elif tool in (OIO + "file_edit", "Edit", "MultiEdit"):
        p = _abs(_first(ti, PATH_KEYS), base)
        if p:
            out.append(("modify", p))
    elif tool == "Write":
        p = _abs(_first(ti, PATH_KEYS), base)
        op = "create" if str(resp.get("type") or "") == "create" else "write"
        if p:
            out.append((op, p))
    elif tool == OIO + "file_copy":
        d = _abs(_first(ti, DST_KEYS), base)
        if d:
            out.append(("create", d))
    elif tool in MOVE_TOOLS:
        s = _abs(_first(ti, SRC_KEYS + PATH_KEYS), base)
        d_raw = _first(ti, DST_KEYS)
        d = _abs(d_raw, base) if d_raw else None
        if not d and s:
            nm = _first(ti, NAME_KEYS)
            if nm:
                d = _abs(nm if os.path.isabs(nm) else os.path.join(os.path.dirname(s), nm), base)
        if s:
            out.append(("move_out", s))
        if d:
            out.append(("move_in", d))
    elif tool == OIO + "dir_create":
        p = _abs(_first(ti, PATH_KEYS), base)
        if p:
            out.append(("mkdir", p))
    elif tool in (OIO + "file_delete", OIO + "dir_delete"):
        p = _abs(_first(ti, PATH_KEYS), base)
        if p:
            out.append(("delete", p))
    return out


def _lock(fd, wait=LOCK_WAIT_SEC):
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            if time.monotonic() >= end:
                return False
            time.sleep(0.05)


def append_lines(sess, lines):
    """장부에 줄 추가(flock 1초 시도, 실패 시 건너뜀). 2MB 초과 시 1세대 회전."""
    ldir = os.path.join(sess, LEDGER_DIR)
    os.makedirs(ldir, exist_ok=True)
    lfd = os.open(os.path.join(ldir, LEDGER_LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if not _lock(lfd):
            return False
        path = os.path.join(ldir, LEDGER_FILE)
        try:
            if os.path.getsize(path) > ROTATE_BYTES:
                os.replace(path, os.path.join(ldir, LEDGER_OLD))
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            for ln in lines:
                f.write(ln + "\n")
        return True
    finally:
        os.close(lfd)


def maybe_spawn_snapshot(sess, root, cur_start):
    """root 의 시작 스냅샷이 없거나 사이클이 바뀌었으면 분리 프로세스로 1회 생성(즉시 반환)."""
    ldir = os.path.join(sess, LEDGER_DIR)
    snap = os.path.join(ldir, snap_name(root))
    try:
        with open(snap, "r", encoding="utf-8") as f:
            if json.load(f).get("cycle_start") == cur_start:
                return
    except (OSError, ValueError, AttributeError):
        pass
    lock = snap[:-5] + ".lock"
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            if time.time() - os.stat(lock).st_mtime < SNAP_LOCK_STALE_SEC:
                return
            os.unlink(lock)
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError:
            return
    except OSError:
        return
    os.close(fd)
    uuid = os.path.basename(sess)
    cfg = os.path.dirname(os.path.dirname(sess))
    try:
        subprocess.Popen([sys.executable or "python3", "-B", os.path.abspath(__file__), "snapshot",
                          "--uuid", uuid, "--root", root, "--config-dir", cfg],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
    except OSError:
        try:
            os.unlink(lock)
        except OSError:
            pass


def _valid_sess(sess):
    """래퍼가 넘긴 세션 폴더가 <base>/session-env/<UUID> 또는 정본 전환 뒤의 실체
    <하네스 홈>/work/<실행기 ID>/env/<UUID> 형식의 기존 폴더인지 확인(실경로 기준)."""
    if not sess:
        return None
    sess = os.path.realpath(sess)
    if not (os.path.isdir(sess) and UUID_RE.fullmatch(os.path.basename(sess))):
        return None
    parent = os.path.dirname(sess)
    if os.path.basename(parent) == "session-env":
        return sess
    # work/<실행기 ID>/env/<UUID> — 부모 이름 env, 그 두 단계 위 이름 work
    if (os.path.basename(parent) == "env"
            and os.path.basename(os.path.dirname(os.path.dirname(parent))) == "work"):
        return sess
    return None


def _sweep_spool(spool_dir, max_age=3600):
    """중단으로 남은 오래된 spool 파일 정리(자기 세션 폴더 안만)."""
    try:
        now = time.time()
        for n in os.listdir(spool_dir):
            p = os.path.join(spool_dir, n)
            try:
                if n.endswith(".json") and now - os.stat(p).st_mtime > max_age:
                    os.unlink(p)
            except OSError:
                continue
    except OSError:
        pass


def cmd_record_spool(spool, sess, ts):
    """래퍼가 남긴 spool 파일을 읽어 기록하고 지운다(분리 프로세스에서 실행)."""
    sess = _valid_sess(sess)
    try:
        if not sess or not spool or os.path.dirname(os.path.realpath(spool)) != os.path.join(sess, LEDGER_DIR, "spool"):
            return
        with open(spool, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read()
        try:
            t = float(ts) if ts else None
        except ValueError:
            t = None
        cmd_record(raw, sess=sess, ts=t)
    finally:
        if spool and sess and os.path.dirname(os.path.realpath(spool)) == os.path.join(sess, LEDGER_DIR, "spool"):
            try:
                os.unlink(spool)
            except OSError:
                pass
            _sweep_spool(os.path.dirname(os.path.realpath(spool)))


def cmd_record(raw, sess=None, ts=None):
    try:
        data = json.loads(raw)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    tool = str(data.get("tool_name") or "")
    if tool not in TOOLS:
        return
    ti = data.get("tool_input")
    if not isinstance(ti, dict):
        return
    resp_raw = data.get("tool_response")
    resp = _resp_dict(resp_raw)
    if resp.get("success") is False or resp.get("is_error") is True:
        return
    if isinstance(resp_raw, dict) and (resp_raw.get("success") is False or resp_raw.get("is_error") is True):
        return
    sess = sess or resolve_session(data)
    if not sess:
        return
    items = classify(tool, ti, resp, str(data.get("cwd") or ""))
    # 세션 폴더 쓰기는 장부 대상 밖이다. 경로는 실경로라 링크 세션은 work/<실행기 ID>/env/<UUID> 로 풀린다.
    items = [(op, p) for op, p in items if "/session-env/" not in p + "/" and not WORK_ENV_RE.search(p + "/")]
    if not items:
        return
    actor = data.get("agent_id")
    actor = actor if isinstance(actor, str) and actor.strip() else "main"
    # ts = 도구 실행 직후 래퍼가 잰 시각(분리 기록은 순서가 뒤섞여 append 될 수 있어 이 값으로 정렬한다)
    ns = int(ts * 1e9) if ts else time.time_ns()
    lines, roots = [], []
    for k, (op, p) in enumerate(items):
        root = git_root(p)
        if root and root not in roots:
            roots.append(root)
        lines.append(json.dumps({"ts": round(ns / 1e9, 6), "ns": ns + k, "tool": tool, "op": op, "path": p,
                                 "root": root, "actor": actor}, ensure_ascii=False))
    append_lines(sess, lines)
    cur = cycle_start(sess)
    for root in roots:
        maybe_spawn_snapshot(sess, root, cur)


# ───────────────────────── snapshot ─────────────────────────

def untracked_list(root):
    # [D-93] 선택 잠금 끔(index.lock 미생성) + 시간 초과는 SIGTERM 먼저, 2초 뒤 SIGKILL(바깥 timeout 은 예비)
    r = subprocess.run(["timeout", "-k", "2", str(GIT_STATUS_TIMEOUT),
                        "git", "-C", root, "--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=normal"],
                       capture_output=True, timeout=GIT_STATUS_TIMEOUT + 5,
                       env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    if r.returncode != 0:
        raise RuntimeError("git status 실패")
    toks = r.stdout.decode("utf-8", "surrogateescape").split("\0")
    out, i = [], 0
    while i < len(toks):
        t = toks[i]
        i += 1
        if len(t) < 4:
            continue
        xy, rel = t[:2], t[3:]
        if xy[0] in "RC":
            i += 1  # 이름 바꾸기·복사 항목은 원래 이름 필드가 하나 더 붙는다
        if xy == "??":
            out.append(rel)
    return out


def cmd_snapshot(uuid, root, config_dir=None):
    sess = session_dir(uuid, config_dir)
    if not sess or not root:
        return 0
    root = os.path.realpath(root)
    ldir = os.path.join(sess, LEDGER_DIR)
    snap = os.path.join(ldir, snap_name(root))
    lock = snap[:-5] + ".lock"
    tmp = "%s.%d.tmp" % (snap, os.getpid())
    try:
        os.makedirs(ldir, exist_ok=True)
        cs = cycle_start(sess)
        untracked = untracked_list(root)
        # 스냅샷은 사이클 첫 기록 뒤(분리 기동)에 찍히므로, 그 사이 장부에 이번 사이클 생성(create·mkdir)으로
        # 남은 경로가 '사이클 전부터 있던 미추적' 으로 섞인다. 정확히 같은 경로만 뺀다(조상 폴더 항목은 그대로 둔다
        # — 기존 미추적 폴더 안에 만든 파일은 gc 가 보존 쪽으로 판정한다). 위조 줄로 빠진 항목도 gc 의
        # mtime·ctime ≥ 사이클 시작 검증을 다시 통과해야 하므로 사이클 전 파일은 보호된다(선언<검증).
        created = set()
        for e in load_entries([sess]):
            if e.get("op") not in ("create", "mkdir") or (cs is not None and e["ts"] < cs):
                continue
            p = e["path"]
            if p.startswith(root + os.sep):
                rel = p[len(root) + 1:]
                created.add(rel)
                created.add(rel + "/")
        data = {"root": root, "ts": round(time.time(), 3), "cycle_start": cs,
                "untracked": [u for u in untracked if u not in created]}
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, snap)
    except Exception:  # noqa: BLE001 — fail-open
        try:
            os.unlink(tmp)
        except OSError:
            pass
    finally:
        try:
            os.unlink(lock)
        except OSError:
            pass
    return 0


# ───────────────────────── 로더 ─────────────────────────

def _uniq_dirs(sess_dirs):
    seen, out = set(), []
    for d in sess_dirs or []:
        if not d:
            continue
        rp = os.path.realpath(d)
        if rp in seen or not os.path.isdir(rp):
            continue
        seen.add(rp)
        out.append(rp)
    return out


def load_entries(sess_dirs):
    """여러 세션 폴더(두 base 미러 포함)의 장부를 합쳐 ts 순으로 반환. 손상 줄·중복 줄은 건너뛴다."""
    entries, seen = [], set()
    for d in _uniq_dirs(sess_dirs):
        for name in (LEDGER_OLD, LEDGER_FILE):
            try:
                with open(os.path.join(d, LEDGER_DIR, name), "r", encoding="utf-8", errors="replace") as f:
                    for ln in f:
                        ln = ln.strip()
                        if not ln:
                            continue
                        try:
                            e = json.loads(ln)
                        except ValueError:
                            continue
                        if not isinstance(e, dict) or not isinstance(e.get("path"), str):
                            continue
                        try:
                            e["ts"] = float(e.get("ts"))
                        except (TypeError, ValueError):
                            continue
                        key = (e["ts"], e.get("tool"), e.get("op"), e["path"])
                        if key in seen:
                            continue
                        seen.add(key)
                        entries.append(e)
            except OSError:
                continue
    # 분리 프로세스 기록은 append 순서가 실행 순서와 다를 수 있다 — 래퍼 시각 ns(없으면 ts)로 정렬한다.
    def _key(e):
        ns = e.get("ns")
        return ns if isinstance(ns, int) else int(e["ts"] * 1e9)
    entries.sort(key=_key)
    return entries


def load_snapshot(sess_dirs, root):
    """root 의 시작 스냅샷(여러 세션 폴더 중 ts 최신). 없거나 손상이면 None."""
    best = None
    name = snap_name(root)
    for d in _uniq_dirs(sess_dirs):
        try:
            with open(os.path.join(d, LEDGER_DIR, name), "r", encoding="utf-8") as f:
                s = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(s, dict) or not isinstance(s.get("untracked"), list):
            continue
        try:
            newer = best is None or float(s.get("ts") or 0) > float(best.get("ts") or 0)
        except (TypeError, ValueError):
            newer = best is None
        if newer:
            best = s
    return best


# ───────────────────────── main ─────────────────────────

def main(argv):
    if not argv:
        return 0
    if argv[0] == "record":
        ropts = {"--spool": None, "--sess": None, "--ts": None}
        i = 1
        while i < len(argv):
            if argv[i] in ropts and i + 1 < len(argv):
                ropts[argv[i]] = argv[i + 1]
                i += 2
            else:
                i += 1
        try:
            if ropts["--spool"]:
                cmd_record_spool(ropts["--spool"], ropts["--sess"], ropts["--ts"])
            else:
                cmd_record(sys.stdin.read())
        except Exception:  # noqa: BLE001 — 어떤 예외도 rc 0·무출력
            pass
        return 0
    if argv[0] == "snapshot":
        opts = {"--uuid": None, "--root": None, "--config-dir": None}
        i = 1
        while i < len(argv):
            if argv[i] in opts and i + 1 < len(argv):
                opts[argv[i]] = argv[i + 1]
                i += 2
            else:
                i += 1
        try:
            return cmd_snapshot(opts["--uuid"], opts["--root"], opts["--config-dir"])
        except Exception:  # noqa: BLE001
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
