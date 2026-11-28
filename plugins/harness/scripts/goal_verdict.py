# goal 판정 결과를 기록하고, 변경이 문서뿐이면 kind=test 항목 판정을 재사용하는 ofinish 절차용 래퍼
"""사용법
  python3 -B goal_verdict.py record --goal <goal.json> --repo <저장소> [--before-stage odone] [--timeout N]
  python3 -B goal_verdict.py run    --goal <goal.json> --repo <저장소> [--timeout N]

실행부는 goal_autoscript_run.sh 그대로(--goal·--id·--timeout·--before-stage 만 넘기며 --repo 는 넘기지 않는다).
--repo 는 이 스크립트가 git 판정(head·변경 경로)과 실행 cwd 에만 쓴다.
재사용 규칙: 기록 부재·손상·goal 해시/repo 불일치·diff 실패·애매함 → 전체 판정(통과 쪽으로 떨어지지 않음).
rc: 0 전부 PASS / 1 FAIL / 3 판정불가(실행부 규약 그대로).
환경변수 GOAL_VERDICT_RUNNER 는 시험용 실행부 대체 경로다.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

DOC_ALLOW_FILES = {"HISTORY.md", "LESSONS.md", "LESSONS_ARCHIVE.md", "PROJECT.md", "hooks.md",
                   "tests/README.md", ".claude/rules/docs-map.md"}
DOC_ALLOW_PREFIX = ("docs/", "plan/", ".claude/archive/")
STATES = ("PASS", "FAIL", "UNDET", "NOSCRIPT")


def runner_path():
    env = os.environ.get("GOAL_VERDICT_RUNNER")
    if env:
        return env
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return os.path.join(base, "hooks", "lib", "goal_autoscript_run.sh")


def git(repo, args, timeout=20, inp=None):
    r = subprocess.run(["git", "-C", repo] + args, capture_output=True, timeout=timeout, input=inp)
    if r.returncode != 0:
        raise RuntimeError("git %s rc=%d" % (" ".join(args[:2]), r.returncode))
    return r.stdout


def names(raw):
    return [p for p in raw.decode("utf-8", "replace").split("\0") if p]


def hash_paths(repo, paths):
    """경로 → blob 해시 또는 '<deleted>'(없는 경로)."""
    out, exist = {}, []
    for p in paths:
        if os.path.isfile(os.path.join(repo, p)):
            exist.append(p)
        else:
            out[p] = "<deleted>"
    if exist:
        raw = git(repo, ["hash-object", "--stdin-paths"], timeout=60, inp=("\n".join(exist) + "\n").encode())
        hs = raw.decode().split()
        if len(hs) != len(exist):
            raise RuntimeError("hash-object 결과 수 불일치")
        out.update(dict(zip(exist, hs)))
    return out


def untracked(repo):
    return names(git(repo, ["ls-files", "-z", "--others", "--exclude-standard"]))


def snapshot(repo, base):
    """base 대비 변경 경로(커밋·작업트리·미추적) 집합."""
    ch = set(names(git(repo, ["diff", "-z", "--name-only", base])))
    ch.update(untracked(repo))
    return ch


def sha256_file(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def parse_results(text):
    res = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1] in STATES:
            res[parts[0]] = parts[1]
    return res


def run_runner(goal, cwd, ids=None, before_stage=None, timeout=None):
    cmd = ["bash", runner_path(), "--goal", goal]
    if ids:
        cmd += ["--id", ",".join(ids)]
    if before_stage:
        cmd += ["--before-stage", before_stage]
    if timeout:
        cmd += ["--timeout", str(timeout)]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    return r.returncode, r.stdout, r.stderr


def vpath(goal):
    d = os.path.dirname(os.path.abspath(goal))
    return os.path.join(d, "logs", "goal_verdict.json"), os.path.join(d, "logs", "goal_verdict_finish.json")


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def cmd_record(a):
    goal = os.path.abspath(a.goal)
    repo = os.path.abspath(a.repo)
    rc, out, err = run_runner(goal, repo, before_stage=a.before_stage, timeout=a.timeout)
    sys.stdout.write(out)
    sys.stderr.write(err)
    try:
        head = git(repo, ["rev-parse", "HEAD"]).decode().strip()
        ch = hash_paths(repo, sorted(snapshot(repo, "HEAD")))
        rec = {"recorded_at": time.time(), "goal_sha256": sha256_file(goal), "repo": repo, "head": head,
               "before_stage": a.before_stage or "", "rc": rc, "results": parse_results(out), "changed": ch}
        write_json(vpath(goal)[0], rec)
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        sys.stderr.write("goal_verdict: 기록 실패(%s) — 다음 run 은 전체 판정\n" % e)
    return rc


def doc_ok(p):
    return p in DOC_ALLOW_FILES or p.startswith(DOC_ALLOW_PREFIX)


def plan_reuse(goal_d, repo, rec):
    """(재판정 id 목록 또는 None=전체, 재사용 id 목록, 사유)."""
    items = [i for i in goal_d.get("acceptance", [])
             if (i.get("status") or "open") not in ("blocked", "blocked_by")]
    if rec is None:
        return None, [], "기록 부재·손상"
    try:
        cur = snapshot(repo, rec["head"])
        recch = rec.get("changed") or {}
        union = sorted(cur | set(recch))
        curh = hash_paths(repo, union)
    except (RuntimeError, OSError, subprocess.SubprocessError, KeyError) as e:
        return None, [], "git 판정 실패: %s" % e
    d = sorted(p for p in union if (p not in recch) or recch[p] != curh.get(p))
    if any(not doc_ok(p) for p in d):
        return None, [], "문서 외 경로 변경: %s" % [p for p in d if not doc_ok(p)][:3]
    gdir = os.path.dirname(os.path.abspath(goal_d["_path"]))
    results = rec.get("results") or {}
    rejudge, reuse = [], []
    for it in items:
        iid = it.get("id", "?")
        script = str(it.get("auto_script") or "") + " " + json.dumps(it.get("cache_inputs") or [])
        if results.get(iid) != "PASS":
            rejudge.append(iid)
            continue
        if d and it.get("kind") != "test":
            rejudge.append(iid)
            continue
        if any(p in script or os.path.basename(p) in script for p in d):
            rejudge.append(iid)
            continue
        stale = False
        try:
            for fn in os.listdir(gdir):
                fp = os.path.join(gdir, fn)
                if os.path.isfile(fp) and fn in script and os.path.getmtime(fp) > float(rec["recorded_at"]):
                    stale = True
                    break
        except (OSError, ValueError, KeyError):
            stale = True
        (rejudge if stale else reuse).append(iid)
    return rejudge, reuse, "변경 경로 %d건(문서만)" % len(d)


def cmd_run(a):
    goal = os.path.abspath(a.goal)
    repo = os.path.abspath(a.repo)
    try:
        with open(goal, encoding="utf-8") as f:
            gd = json.load(f)
    except (OSError, ValueError):
        gd = None
    if gd is not None and gd.get("locked") is not True:
        print("SKIP locked=false")
        return 0
    _, fin = vpath(goal)
    rec = None
    try:
        with open(vpath(goal)[0], encoding="utf-8") as f:
            rec = json.load(f)
        if rec.get("goal_sha256") != sha256_file(goal) or rec.get("repo") != repo:
            rec = None
    except (OSError, ValueError, TypeError):
        rec = None
    rejudge, reuse, why = (None, [], "goal 읽기 실패") if gd is None else (None, [], "")
    if gd is not None:
        gd["_path"] = goal
        try:
            rejudge, reuse, why = plan_reuse(gd, repo, rec)
        except Exception as e:  # 내부 오류는 전체 판정(통과 쪽으로 떨어지지 않음)
            rejudge, reuse, why = None, [], "내부 오류: %s" % e
    if rejudge is None or not reuse:
        rc, out, err = run_runner(goal, repo, timeout=a.timeout)
        sys.stdout.write(out)
        sys.stderr.write(err)
        write_json(fin, {"reused": [], "rejudged": "ALL", "reason": why or "재사용 대상 없음", "rc": rc})
        return rc
    rc, out, err = (0, "", "")
    if rejudge:
        rc, out, err = run_runner(goal, repo, ids=rejudge, timeout=a.timeout)
    for iid in reuse:
        print("%s\tPASS\t[재사용 %s]" % (iid, time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(rec["recorded_at"]))))
    sys.stdout.write(out)
    sys.stderr.write(err)
    res = parse_results(out)
    if rejudge and rc not in (0, 1, 3):
        rc = 3
    if rejudge and not res and rc == 0:
        rc = 3  # 재판정 결과가 읽히지 않으면 통과로 보지 않는다
    write_json(fin, {"reused": reuse, "rejudged": rejudge, "reason": why, "rc": rc})
    return rc


def main(argv=None):
    p = argparse.ArgumentParser(prog="goal_verdict.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    for n in ("record", "run"):
        s = sub.add_parser(n)
        s.add_argument("--goal", required=True)
        s.add_argument("--repo", required=True)
        s.add_argument("--timeout", type=int, default=None)
        if n == "record":
            s.add_argument("--before-stage", dest="before_stage", default=None)
    a = p.parse_args(argv)
    return cmd_record(a) if a.cmd == "record" else cmd_run(a)


if __name__ == "__main__":
    sys.exit(main())
