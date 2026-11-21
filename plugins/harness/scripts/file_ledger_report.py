#!/usr/bin/env python3
# 파일 장부를 읽어 이번 사이클의 생성·수정·삭제 파일 목록을 보고하는 읽기 전용 도구
"""파일 장부 보고 CLI (읽기 전용, stdout 만 쓴다).

사용: python3 -B file_ledger_report.py [--session D | --uuid U [--config-dir C]]
        [--since EPOCH | --all] [--json] [--limit N] [--project DIR]
rc: 0 정상, 2 사용법, 3 세션·장부 lib 문제.
마지막 줄은 항상 `LEDGER created=N modified=N deleted=N tmp=N total=N` 형식이다.
"""
import argparse
import datetime
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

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
            tmp, area = True, "session"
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


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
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

    since_txt = datetime.datetime.fromtimestamp(since).isoformat() if since is not None else "전체"
    last = "LEDGER created=%d modified=%d deleted=%d tmp=%d total=%d" % (
        counts["created"], counts["modified"], counts["deleted"], counts["tmp"], counts["total"])

    if a.json:
        obj = {"session": sess, "since": since, "note": ";".join(notes), "counts": counts,
               "files": files}
        if untracked is not None:
            obj["untracked_new"] = untracked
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
    if notes:
        print("note: " + ";".join(notes))
    print(last)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
