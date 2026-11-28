#!/usr/bin/env python3
# 미커밋 변경을 git 객체(commit-tree)로만 남기고 커밋 해시를 세션 폴더에 기록하는 WIP 스냅샷 도구
"""wip_snapshot.py --uuid U --worktree DIR [--min-interval 600] [--max-untracked-mb 50] [--max-files 5000]

절차: 세션·git 검증 → worktree 별 스로틀 → 미추적 상한 검사 → 실제 인덱스 사본(임시 인덱스)에 git add -A →
write-tree → HEAD 와 직전 스냅샷 트리와 같으면 건너뜀 → commit-tree(-p HEAD)로 객체만 만든다.
실제 인덱스·작업 트리·브랜치·ref·stash 는 바꾸지 않는다(만드는 것은 객체와 세션 폴더 기록뿐).
기록: <세션>/agent_state/wip_snapshots.jsonl {ts,worktree,head,sha,tree,files,untracked_bytes} 최근 50개(원자 재작성).
출력은 한 줄 'WIP sha=<sha>' 또는 'WIP skip:<사유>' 이고 종료코드는 항상 0(fail-open)이다.
참조 없는 객체라 git gc 의 prune 기한 뒤 사라질 수 있다.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
KEEP = 50
GIT_TIMEOUT = 20


class Skip(Exception):
    pass


def git(wt, args, env=None, inp=None):
    """git 을 shell=False·timeout 으로 부른다. 실패하면 Skip."""
    e = dict(os.environ)
    e.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    if env:
        e.update(env)
    try:
        r = subprocess.run(["git", "-C", wt] + args, input=inp, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=GIT_TIMEOUT, env=e, check=False)
    except subprocess.TimeoutExpired:
        raise Skip("git_timeout")
    except OSError:
        raise Skip("git_missing")
    if r.returncode != 0:
        raise Skip("git_error")
    return r.stdout


def _load_harness_paths():
    """같은 배치의 hooks/lib/harness_paths.py 를 경로로 적재한다(없거나 실패하면 None)."""
    import importlib.util
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "lib", "harness_paths.py")
    if not os.path.isfile(p):
        return None
    try:
        spec = importlib.util.spec_from_file_location("_wip_harness_paths", p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    except Exception:
        return None


def session_dir(uuid):
    """세션 폴더 실경로. harness_paths.session_dir()(허용 실체 루트 집합) 판정, 모듈이 없을 때만 옛 base 비교."""
    hp = _load_harness_paths()
    if hp is not None:
        try:
            hp.init(uuid=uuid)
            real = os.path.realpath(hp.session_dir(uuid))
        except Exception:
            return ""
        return real if os.path.isdir(real) else ""
    cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    base = os.path.realpath(os.path.join(os.path.abspath(cfg), "session-env"))
    real = os.path.realpath(os.path.join(base, uuid))
    if os.path.dirname(real) != base or not os.path.isdir(real):
        return ""
    return real


def atomic_write(path, text):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".wip_", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_records(path):
    out = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


def untracked_stats(wt, max_files, max_bytes):
    """미추적(무시 제외) 파일 수와 바이트. 상한을 넘으면 Skip."""
    raw = git(wt, ["ls-files", "--others", "--exclude-standard", "-z"])
    names = [n for n in raw.split(b"\0") if n]
    if len(names) > max_files:
        raise Skip("untracked_limit")
    total = 0
    for n in names:
        try:
            st = os.lstat(os.path.join(wt, os.fsdecode(n)))
        except OSError:
            continue
        total += st.st_size
        if total > max_bytes:
            raise Skip("untracked_limit")
    return len(names), total


def snapshot(a):
    sd = session_dir(a.uuid)
    if not sd:
        raise Skip("no_session")
    wt = os.path.realpath(a.worktree) if a.worktree else ""
    if not wt or not os.path.isdir(wt):
        raise Skip("no_worktree")
    try:
        top = git(wt, ["rev-parse", "--show-toplevel"]).decode("utf-8", "replace").strip()
    except Skip:
        raise Skip("not_git")
    if not top:
        raise Skip("not_git")
    try:
        head = git(wt, ["rev-parse", "--verify", "-q", "HEAD"]).decode().strip()
    except Skip:
        raise Skip("no_head")
    # worktree 별 스로틀
    h = hashlib.sha1(top.encode("utf-8", "replace")).hexdigest()[:12]
    stamp = os.path.join(sd, "logs", "wip_last_" + h)
    try:
        if time.time() - os.stat(stamp).st_mtime < a.min_interval:
            raise Skip("throttle")
    except OSError:
        pass
    atomic_write(stamp, "%d\n" % int(time.time()))
    nfiles_u, ubytes = untracked_stats(top, a.max_files, int(a.max_untracked_mb * 1024 * 1024))
    idx_real = git(top, ["rev-parse", "--path-format=absolute", "--git-path", "index"]).decode().strip()
    tdir = os.path.join(sd, "work", "tmp", "upkeep")
    os.makedirs(tdir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="wip_", dir=tdir)
    try:
        idx = os.path.join(work, "index")
        if os.path.isfile(idx_real):
            shutil.copyfile(idx_real, idx)
        env = {"GIT_INDEX_FILE": idx, "GIT_AUTHOR_NAME": "wip-snapshot", "GIT_AUTHOR_EMAIL": "wip@localhost",
               "GIT_COMMITTER_NAME": "wip-snapshot", "GIT_COMMITTER_EMAIL": "wip@localhost"}
        git(top, ["add", "-A"], env=env)
        tree = git(top, ["write-tree"], env=env).decode().strip()
        head_tree = git(top, ["rev-parse", "HEAD^{tree}"]).decode().strip()
        if tree == head_tree:
            raise Skip("no_change")
        rec_path = os.path.join(sd, "agent_state", "wip_snapshots.jsonl")
        recs = read_records(rec_path)
        for r in reversed(recs):
            if r.get("worktree") == top:
                if r.get("tree") == tree:
                    raise Skip("no_change")
                break
        sha = git(top, ["commit-tree", tree, "-p", head, "-m", "wip snapshot"], env=env).decode().strip()
        changed = git(top, ["diff-tree", "-r", "--name-only", "-z", head, tree]).split(b"\0")
        nchanged = len([c for c in changed if c])
        rec = {"ts": int(time.time()), "worktree": top, "head": head, "sha": sha, "tree": tree,
               "files": nchanged, "untracked_bytes": ubytes}
        os.makedirs(os.path.dirname(rec_path), exist_ok=True)
        lock = os.path.join(os.path.dirname(rec_path), ".wip_snapshots.lock")
        with open(lock, "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            recs = read_records(rec_path)
            recs.append(rec)
            recs = recs[-KEEP:]
            atomic_write(rec_path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
        return sha
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv):
    ap = argparse.ArgumentParser(description="WIP 스냅샷(commit-tree 객체만)")
    ap.add_argument("--uuid", default=os.environ.get("PIPELINE_UUID", ""))
    ap.add_argument("--worktree", default="")
    ap.add_argument("--min-interval", type=int, default=600, dest="min_interval")
    ap.add_argument("--max-untracked-mb", type=float, default=50.0, dest="max_untracked_mb")
    ap.add_argument("--max-files", type=int, default=5000, dest="max_files")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        print("WIP skip:bad_args")
        return 0
    try:
        if not UUID_RE.match(a.uuid or ""):
            raise Skip("bad_uuid")
        sha = snapshot(a)
        print("WIP sha=%s" % sha)
    except Skip as s:
        print("WIP skip:%s" % s)
    except Exception as exc:  # fail-open
        print("WIP skip:error %s" % type(exc).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
