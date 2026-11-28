#!/usr/bin/env python3
# 파일 장부를 읽어 이번 사이클의 생성·수정·삭제 파일 목록을 보고하는 읽기 전용 도구
"""파일 장부 보고 CLI (읽기 전용, stdout 과 --out 파일만 쓴다).

사용: python3 -B file_ledger_report.py [--session D | --uuid U [--config-dir C]]
        [--since EPOCH | --all] [--json] [--limit N] [--project DIR]
        [--out PATH] [--scan [--scan-budget 15] [--scan-dir-cap 200000]]
rc: 0 정상, 2 사용법, 3 세션·장부 lib 문제·--out 쓰기 실패.
마지막 줄은 항상 `LEDGER created=N modified=N deleted=N tmp=N total=N` 형식이다.
--json 은 stdout 에 JSON 한 줄 + LEDGER 줄을 찍는다(순수 JSON 이 아니다). 순수 JSON 이 필요하면 --out 을 쓴다.
--out 파일은 json.load 로 바로 읽히며 mkstemp→os.replace 로 원자 저장한다.
--scan 은 장부 밖 셸 생성 파일을 세션 폴더·--project 저장소·자기 worktree·셸 흔적(file_ledger/shell.jsonl)의 폴더에서
폴더 mtime ≥ 기준·항목 ctime ≥ 기준으로 보완 수집한다(새 폴더는 new_dirs 로 접음, 예산·폴더 수 초과 시 partial).
한계: 같은 폴더에 새 항목이 없는 상태에서 기존 파일만 셸로 고친 것은 폴더 mtime 이 안 바뀌어 잡지 못한다.
area 는 work/tmp 아래 session, work 보존 목록(직속 파일·respawn/) session_keep, 그 밖 work 하위 폴더 session_unclassified.
"""
import argparse
import datetime
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time

GC_SNAPSHOT_TOL_SEC = 1.0  # gc 의 시작 스냅샷 신선도 허용 오차와 같은 값(복제, harness_cleanup 미import)
ACT_KO = {"created": "생성", "modified": "수정", "deleted": "삭제"}


def load_lib():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.environ.get("FLR_LEDGER_LIB") or os.path.join(here, "..", "hooks", "lib", "file_ledger.py")
    try:
        spec = importlib.util.spec_from_file_location("flr_file_ledger", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for need in ("load_entries", "cycle_start", "untracked_list", "load_snapshot", "UUID_RE"):
            getattr(mod, need)
        return mod
    except Exception:  # noqa: BLE001
        return None


def rp(p):
    try:
        return os.path.realpath(p)
    except (OSError, ValueError):
        return p


def under(path, base):
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


def fold(entries, since, sess, cfg_real, root_hint=None):
    """같은 경로 항목을 ns 순으로 접어 파일 목록으로 만든다."""
    per = {}
    order = []
    for e in entries:
        if since is not None and e["ts"] < since:
            continue
        p = e["path"]
        if p not in per:
            per[p] = []
            order.append(p)
        per[p].append(e)
    sess_real = rp(sess)
    work_real = os.path.join(sess_real, "work")
    tmp_real = rp(tempfile.gettempdir())
    files = []
    for p in order:
        es = per[p]
        ops = [str(x.get("op")) for x in es]
        if ops[-1] in ("delete", "move_out"):
            action = "deleted"
        elif ops[0] in ("create", "mkdir", "move_in"):
            action = "created"
        else:
            action = "modified"
        actors = sorted({str(x.get("actor")) for x in es if x.get("actor")})
        real = rp(p)
        has_root = any(x.get("root") for x in es)
        if under(real, work_real):
            # work/tmp 아래 = 임시, work 직속 파일·respawn/ = 보존 목록(keep), 그 밖 work 하위 폴더 = 미분류 임시
            parts = os.path.relpath(real, work_real).split(os.sep)
            if parts[0] == "tmp" and len(parts) > 1:
                tmp, area = True, "session"
            elif parts[0] in (".", "respawn") or (len(parts) == 1 and ops[0] != "mkdir"):
                tmp, area = False, "session_keep"
            else:
                tmp, area = True, "session_unclassified"
        elif under(real, sess_real):
            tmp, area = False, "session"
        elif any(under(real, c) for c in cfg_real):
            tmp, area = False, ("repo" if has_root else "other")
        elif under(real, tmp_real):
            tmp, area = True, "tmp"
        else:
            tmp, area = False, ("repo" if has_root else "other")
        files.append({"path": p, "action": action, "actors": actors, "tmp": tmp, "area": area,
                      "ops": ops, "first_ts": es[0]["ts"], "last_ts": es[-1]["ts"]})
    return files


def untracked_new(lib, sess, project, baseline, ledger_paths):
    """장부 밖 새 미추적 목록. (목록, 건너뜀 사유) 를 돌려준다."""
    try:
        r = subprocess.run(["git", "-C", project, "rev-parse", "--show-toplevel"],
                           capture_output=True, timeout=5)
        if r.returncode != 0:
            return None, "not_git"
        root = rp(r.stdout.decode("utf-8", "surrogateescape").strip())
    except Exception:  # noqa: BLE001
        return None, "git_failed"
    try:
        snap = lib.load_snapshot([sess], root)
    except Exception:  # noqa: BLE001
        snap = None
    if snap is None:
        return None, "no_snapshot"
    try:
        scs = float(snap.get("cycle_start"))
        if baseline is None or abs(scs - float(baseline)) > GC_SNAPSHOT_TOL_SEC:
            return None, "snapshot_stale"
    except (TypeError, ValueError):
        return None, "snapshot_stale"
    try:
        now_list = lib.untracked_list(root)
    except Exception:  # noqa: BLE001
        return None, "git_failed"
    before = {str(u).strip("/") for u in snap.get("untracked", [])}
    out = []
    for u in now_list:
        s = u.strip("/")
        if not s or s in before:
            continue
        ab = os.path.join(root, s)
        if any(lp == ab or lp.startswith(ab + os.sep) for lp in ledger_paths):
            continue
        out.append(ab)
    return sorted(out), None


SCAN_SKIP_DIRS = (".git",)
SCAN_BAD_ROOTS = ("/", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/proc", "/sys", "/dev", "/var",
                  "/opt", "/boot", "/mnt", "/tmp", "/run", "/home", "/root", "/snap", "/srv")
SCAN_MAX_LISTED = 2000
SCAN_ROOT_CAP = 30
SCAN_ABS_TOKEN = re.compile(r"/[A-Za-z0-9_.@+\-/]{2,}")


def scan_roots(sess, project, shell_roots):
    """스캔 뿌리: 세션 폴더·--project git 저장소·세션 worktrees.json 의 자기 worktree·셸 흔적 폴더."""
    cand = [sess]
    if project:
        try:
            r = subprocess.run(["git", "-C", project, "rev-parse", "--show-toplevel"], capture_output=True, timeout=5)
            if r.returncode == 0:
                cand.append(r.stdout.decode("utf-8", "surrogateescape").strip())
        except Exception:  # noqa: BLE001
            pass
    try:
        with open(os.path.join(sess, "worktrees.json"), encoding="utf-8") as f:
            for v in json.load(f).values():
                if isinstance(v, dict) and v.get("worktree"):
                    cand.append(str(v["worktree"]))
    except (OSError, ValueError, AttributeError):
        pass
    cand += shell_roots
    home = rp(os.path.expanduser("~"))
    out = []
    for c in cand:
        c = rp(c)
        if not os.path.isdir(c) or c == home or home.startswith(c.rstrip(os.sep) + os.sep) or c in SCAN_BAD_ROOTS:
            continue
        if c in out or any(under(c, o) for o in out):
            continue
        out = [o for o in out if not under(o, c)] + [c]
        if len(out) >= SCAN_ROOT_CAP:
            break
    return out


def shell_trace_roots(sess):
    """장부 shell.jsonl(명령 흔적)의 working_dir 와 명령 안 절대경로 토큰 중 존재하는 폴더."""
    found = []
    try:
        f = open(os.path.join(sess, "file_ledger", "shell.jsonl"), encoding="utf-8", errors="replace")
    except OSError:
        return found
    with f:
        for line in f:
            try:
                o = json.loads(line)
            except ValueError:
                continue  # 잘린 조각 때문에 깨진 줄은 건너뛴다
            if not isinstance(o, dict):
                continue
            # 흔적 hook(PostToolUse_file_ledger.sh)이 쓰는 필드는 wd·cmd 다. 옛 이름도 함께 읽는다.
            wd = str(o.get("wd") or o.get("working_dir") or "")
            toks = [wd] + SCAN_ABS_TOKEN.findall(str(o.get("cmd") or o.get("command") or ""))
            for t in toks:
                if t.startswith("/") and t not in found:
                    d = t if os.path.isdir(t) else os.path.dirname(t)
                    if d and os.path.isdir(d) and d not in found:
                        found.append(d)
    return found


def scan_new_tree(path, lpaths, deadline, cap, counter):
    """새 폴더 안의 (장부에 없는 파일 수, 바이트, partial). 폴더 항목 자체는 세지 않는다."""
    files = total = 0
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
                if counter[0] > cap or (counter[0] % 256 == 0 and time.monotonic() >= deadline):
                    return files, total, True
                try:
                    if e.is_dir(follow_symlinks=False):
                        if e.name not in SCAN_SKIP_DIRS:
                            stack.append(e.path)
                    elif e.path not in lpaths:
                        files += 1
                        total += e.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
    return files, total, False


def scan_shell_files(roots, baseline, lpaths, ledger_dirs, budget_sec, dir_cap, skip_dirs=()):
    """폴더만 걸으며 폴더 mtime ≥ baseline 인 폴더에서만 항목을 lstat 한다.

    파일 ctime ≥ baseline → changed, 폴더 ctime ≥ baseline → 새 폴더로 접어 new_dirs 에 {path, files, bytes}.
    장부에 있는 경로는 뺀다. 심볼릭 링크는 따라가지 않는다. 예산·폴더 수 상한을 넘으면 partial.
    """
    t0 = time.monotonic()
    deadline = t0 + max(0.0, budget_sec)
    counter = [0]
    changed, new_dirs = [], []
    partial = False
    for root in roots:
        stack = [root]
        while stack and not partial:
            d = stack.pop()
            counter[0] += 1
            if counter[0] > dir_cap or time.monotonic() >= deadline:
                partial = True
                break
            try:
                # 폴더 mtime < baseline 이면 이 폴더 직속에는 새 항목이 없다(하위 폴더만 내려간다)
                scan_children_only = os.lstat(d).st_mtime < baseline
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                for e in it:
                    try:
                        if e.is_symlink():
                            continue
                        isdir = e.is_dir(follow_symlinks=False)
                        if isdir:
                            if e.name in SCAN_SKIP_DIRS or e.path in skip_dirs:
                                continue
                            if not scan_children_only and e.stat(follow_symlinks=False).st_ctime >= baseline:
                                if e.path in ledger_dirs:
                                    continue
                                n, b, p = scan_new_tree(e.path, lpaths, deadline, dir_cap, counter)
                                if p:
                                    partial = True
                                if n:
                                    new_dirs.append({"path": e.path, "files": n, "bytes": b})
                                continue
                            stack.append(e.path)
                        elif not scan_children_only and e.path not in lpaths:
                            st = e.stat(follow_symlinks=False)
                            if st.st_ctime >= baseline:
                                changed.append({"path": e.path, "bytes": st.st_size, "mtime": st.st_mtime})
                    except OSError:
                        continue
    return {"roots": roots, "changed": changed[:SCAN_MAX_LISTED], "new_dirs": new_dirs[:SCAN_MAX_LISTED],
            "partial": partial, "elapsed": round(time.monotonic() - t0, 3),
            "truncated": len(changed) > SCAN_MAX_LISTED or len(new_dirs) > SCAN_MAX_LISTED,
            "changed_total": len(changed), "new_dirs_total": len(new_dirs)}


def write_out(path, obj):
    """순수 JSON 을 임시 파일에 쓴 뒤 교체한다(원자 저장)."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".flr_out.", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--out", help="순수 JSON 을 이 경로에 원자 저장(stdout 계약·마지막 LEDGER 줄은 유지)")
    ap.add_argument("--scan", action="store_true", help="장부 밖 셸 생성 파일을 폴더 mtime·ctime 으로 보완 수집")
    ap.add_argument("--scan-budget", type=float, default=15.0, help="--scan 시간 상한 초(기본 15)")
    ap.add_argument("--scan-dir-cap", type=int, default=200000, help="--scan 폴더 수 상한(기본 20만)")
    ap.add_argument("--session")
    ap.add_argument("--uuid")
    ap.add_argument("--config-dir")
    ap.add_argument("--since")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--project")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    since_arg = None
    if a.since is not None:
        try:
            since_arg = float(a.since)
        except ValueError:
            print("ERROR since_not_number", file=sys.stderr)
            return 2

    lib = load_lib()
    if lib is None:
        print("ERROR ledger_lib_unavailable", file=sys.stderr)
        return 3

    sess = None
    if a.session:
        sess = a.session if os.path.isdir(a.session) else None
    else:
        uuid = a.uuid or os.environ.get("PIPELINE_UUID")
        sess = lib.session_dir(uuid, a.config_dir) if uuid else None
    if not sess:
        print("ERROR session_not_found", file=sys.stderr)
        return 3

    notes = []
    cs = lib.cycle_start(sess)
    if a.all:
        since = None
    elif since_arg is not None:
        since = since_arg
    else:
        since = cs
        if cs is None:
            notes.append("cycle_start_unknown")

    cfg_real = set()
    for c in (os.environ.get("CLAUDE_CONFIG_DIR"), os.path.join(os.path.expanduser("~"), ".claude"),
              a.config_dir):
        if c:
            cfg_real.add(rp(c))
    # 세션 폴더가 속한 설정 폴더(<설정>/session-env/<UUID>)도 포함한다
    cfg_real.add(rp(os.path.dirname(os.path.dirname(sess))))

    entries = lib.load_entries([sess])
    files = fold(entries, since, sess, cfg_real)
    counts = {"created": 0, "modified": 0, "deleted": 0, "tmp": 0, "total": len(files)}
    for f in files:
        counts[f["action"]] += 1
        if f["tmp"]:
            counts["tmp"] += 1

    untracked = None
    if a.project:
        baseline = since_arg if (since_arg is not None and not a.all) else cs
        lpaths = {f["path"] for f in files}
        untracked, why = untracked_new(lib, sess, a.project, baseline, lpaths)
        if untracked is None:
            notes.append("untracked_skipped:" + why)
        counts["untracked_new"] = len(untracked) if untracked is not None else 0

    scan = None
    if a.scan:
        base_ts = since_arg if (since_arg is not None and not a.all) else cs
        if base_ts is None:
            notes.append("scan_skipped:no_baseline")
        else:
            sess_real = rp(sess)
            lp = {f["path"] for f in files}
            lp |= {rp(p) for p in lp}
            ldirs = {f["path"] for f in files if f["ops"] and f["ops"][0] == "mkdir"}
            roots = scan_roots(sess_real, a.project, shell_trace_roots(sess))
            scan = scan_shell_files(roots, base_ts, lp, ldirs | {rp(p) for p in ldirs}, a.scan_budget,
                                    a.scan_dir_cap, {os.path.join(sess_real, "file_ledger")})
            counts["scan_changed"] = scan["changed_total"]
            counts["scan_new_dirs"] = scan["new_dirs_total"]
            if scan["partial"]:
                notes.append("scan_partial")

    since_txt = datetime.datetime.fromtimestamp(since).isoformat() if since is not None else "전체"
    last = "LEDGER created=%d modified=%d deleted=%d tmp=%d total=%d" % (
        counts["created"], counts["modified"], counts["deleted"], counts["tmp"], counts["total"])

    obj = {"session": sess, "since": since, "note": ";".join(notes), "counts": counts, "files": files}
    if untracked is not None:
        obj["untracked_new"] = untracked
    if scan is not None:
        obj["scan"] = scan
    if a.out:
        try:
            write_out(a.out, obj)
        except OSError as e:
            print("ERROR out_write_failed: %s" % e, file=sys.stderr)
            return 3

    if a.json:
        print(json.dumps(obj, ensure_ascii=False))
        print(last)
        return 0

    lim = max(a.limit, 0)
    print("장부 보고: 생성 %d / 수정 %d / 삭제 %d (임시 %d) — 기준 %s" % (
        counts["created"], counts["modified"], counts["deleted"], counts["tmp"], since_txt))
    for f in files[:lim]:
        print("%s\t%s\t%s\t%s" % (ACT_KO[f["action"]], "임시" if f["tmp"] else "-",
                                  ",".join(f["actors"]) or "-", f["path"]))
    if len(files) > lim:
        print("... 외 %d건" % (len(files) - lim))
    if untracked is not None:
        print("-- 장부 밖 새 미추적 %d건" % len(untracked))
        for u in untracked[:lim]:
            print("미추적\t-\t-\t%s" % u)
        if len(untracked) > lim:
            print("... 외 %d건" % (len(untracked) - lim))
    if scan is not None:
        print("-- 셸 생성 추정(스캔) 변경 파일 %d건 / 새 폴더 %d건%s" % (
            scan["changed_total"], scan["new_dirs_total"], " (partial)" if scan["partial"] else ""))
        for c in scan["changed"][:lim]:
            print("스캔\t-\t-\t%s" % c["path"])
        for nd in scan["new_dirs"][:lim]:
            print("새폴더\t-\t-\t%s (파일 %d, %d바이트)" % (nd["path"], nd["files"], nd["bytes"]))
    if notes:
        print("note: " + ";".join(notes))
    print(last)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
