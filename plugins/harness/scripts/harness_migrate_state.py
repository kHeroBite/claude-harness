# 코드 폴더(hooks) 안 실행 상태를 하네스 홈으로 옮기는 이관 계획을 JSON 으로 내는 도구(B3, 이번 판은 dry-run 전용)
"""하네스 상태 이관 계획 도구.

사용: python3 -B harness_migrate_state.py --dry-run --home <하네스 홈> [--hooks <hooks 폴더>] [--repo <저장소 루트>]

방침(ADR-092·전환 계획 §4-3).
- 옛 로그(hooks/logs/*)        → keep            : 옮기지 않고 남긴다. 새 기록은 <홈>/logs 로 간다.
- 추적 스위치(git 추적 DISABLE_*) → via_deploy      : 커밋 → 배포로만 옮긴다(이 도구는 쓰지 않는다).
- 미추적 스위치(DISABLE_*)       → move_unchanged  : 내용 무변경으로 <홈>/state/switches/<이름> 에 이어 옮긴다.
- 보관소(hooks/backup/<종류>)    → copy_verify     : <홈>/backup/<종류> 로 복사 + sha256 전수 대조.
- 외부 소유(daemon·jobs·state)   → external_skip   : 손대지 않는다(B0 ⑳).

dry-run 은 아무것도 쓰지 않는다(계획 JSON 을 표준 출력에만 낸다). 실제 이관은 B4 배포기가 이 계획을 소비한다.
--dry-run 없이 부르면 거부한다(rc=2).
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys

SCHEMA = "harness-migrate-state/1"
EXTERNAL = ("daemon", "jobs", "state")
SWITCH_PREFIX = "DISABLE_"


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _tracked(repo, hooks):
    """hooks 폴더 아래 git 추적 파일의 hooks 기준 상대경로 집합. git 이 없거나 실패하면 None(판정불가)."""
    if not repo:
        return None
    try:
        r = subprocess.run(["git", "-C", repo, "ls-files", "-z", "--", os.path.relpath(hooks, repo)],
                           capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out = set()
    for p in r.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if p:
            out.add(os.path.relpath(os.path.join(repo, p), hooks))
    return out


def _repo_of(hooks):
    try:
        r = subprocess.run(["git", "-C", hooks, "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def _files_under(d):
    """d 아래 일반 파일(링크 제외)의 (d 기준 상대경로, 절대경로) 목록, 정렬."""
    out = []
    for root, dirs, files in os.walk(d, followlinks=False):
        dirs.sort()
        for n in sorted(files):
            p = os.path.join(root, n)
            if os.path.isfile(p) and not os.path.islink(p):
                out.append((os.path.relpath(p, d), p))
    return out


def build_plan(hooks, home, repo):
    hooks = os.path.realpath(hooks)
    items, warnings = [], []
    tracked = _tracked(repo, hooks)
    if tracked is None:
        warnings.append("git 추적 목록을 얻지 못해 스위치 추적 여부를 판정할 수 없다 — 해당 스위치는 undetermined")
    try:
        names = sorted(os.listdir(hooks))
    except OSError as e:
        raise SystemExit("hooks 폴더를 읽을 수 없다: %s" % e)
    for n in names:
        p = os.path.join(hooks, n)
        if n.startswith(SWITCH_PREFIX) and (os.path.isfile(p) or os.path.islink(p)):
            if tracked is None:
                act, dst = "undetermined", None
            elif n in tracked:
                act, dst = "via_deploy", os.path.join(home, "state", "switches", n)
            else:
                act, dst = "move_unchanged", os.path.join(home, "state", "switches", n)
            it = {"kind": "switch", "src": p, "dst": dst, "action": act}
            if act == "move_unchanged" and os.path.isfile(p) and not os.path.islink(p):
                it["sha256"] = _sha256(p)
            items.append(it)
        elif n == "logs" and os.path.isdir(p) and not os.path.islink(p):
            fl = _files_under(p)
            items.append({"kind": "logs", "src": p, "dst": None, "action": "keep",
                          "new_location": os.path.join(home, "logs"), "files": len(fl)})
        elif n == "backup" and os.path.isdir(p) and not os.path.islink(p):
            for k in sorted(os.listdir(p)):
                kp = os.path.join(p, k)
                if not os.path.isdir(kp) or os.path.islink(kp):
                    continue
                fl = _files_under(kp)
                items.append({"kind": "backup", "name": k, "src": kp, "dst": os.path.join(home, "backup", k),
                              "action": "copy_verify", "verify": "sha256_all",
                              "files": [{"rel": r, "sha256": _sha256(a)} for r, a in fl]})
        elif n in EXTERNAL and os.path.isdir(p):
            items.append({"kind": "external", "src": p, "dst": None, "action": "external_skip"})
    summary = {}
    for it in items:
        summary[it["action"]] = summary.get(it["action"], 0) + 1
    return {"schema": SCHEMA, "dry_run": True, "hooks": hooks, "home": home, "repo": repo,
            "items": items, "summary": summary, "warnings": warnings}


def main(argv=None):
    ap = argparse.ArgumentParser(description="하네스 상태 이관 계획(dry-run 전용)")
    ap.add_argument("--dry-run", action="store_true", help="계획만 낸다(필수 — 이번 판은 실제 이관을 하지 않는다)")
    ap.add_argument("--home", required=True, help="하네스 홈(절대경로)")
    ap.add_argument("--hooks", default=None, help="원천 hooks 폴더(기본: 이 스크립트의 ../hooks)")
    ap.add_argument("--repo", default=None, help="git 저장소 루트(기본: hooks 폴더의 git toplevel)")
    a = ap.parse_args(argv)
    if not a.dry_run:
        print("harness_migrate_state: 이번 판은 --dry-run 만 지원한다(실제 이관은 B4 배포기가 계획을 소비한다)", file=sys.stderr)
        return 2
    if not os.path.isabs(a.home):
        print("harness_migrate_state: --home 은 절대경로여야 한다", file=sys.stderr)
        return 2
    hooks = a.hooks or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks")
    if not os.path.isdir(hooks):
        print("harness_migrate_state: hooks 폴더가 없다: %s" % hooks, file=sys.stderr)
        return 2
    repo = a.repo or _repo_of(hooks)
    plan = build_plan(hooks, os.path.normpath(a.home), repo)
    json.dump(plan, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
