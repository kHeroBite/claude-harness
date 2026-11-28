# UI 변경 여부를 git 실측으로 판정해 evidence/ui_touched.json 을 자동으로 쓰는 스크립트
"""ui_touched_auto — UI 변경이 없는 사이클의 DONE 전이 막힘(ui_test_done 부재) 해소.

사용: python3 -B ui_touched_auto.py --session-dir SD [--repo DIR] [--cwd DIR] [--dry-run]

판정 순서 (하나라도 걸리면 무동작 — 기존 요구 유지):
  1. 비어 있지 않은 evidence/ui_test_not_required 가 있으면 무동작.
     evidence/ui_touched.json 이 있으면 source 가 정확히 "ui_touched_auto" 이고
     user_override 가 true 가 아닐 때만 재판정해 덮어쓴다(false→true 포함).
     source 가 다르거나 없거나, user_override=true 이거나, JSON 판독 실패면 건드리지 않는다.
  2. classification 이 O5 면 무동작(O5 는 부재 시 항상 UI 시험 필수).
  3. 변경 파일 = (a) pipeline_start_time 이후 커밋 + (b) git diff HEAD + (c) 미추적
     + (d) 기본 브랜치가 아닌 브랜치면 merge-base..HEAD. 모두 core.quotepath=off.
  4. UI 판정 = oplan_normal SKILL.md Step_8.5 UI_PATTERN_REGEX ∪ otest_ui 목록 보충(.cshtml).
  5. git 실패·timeout(호출마다 10초)·변경 0건이면 무동작(fail-safe).
  6. UI 0건 + 변경 ≥1건 → touched=false, UI ≥1건 → touched=true(요구 강화 방향) 원자 쓰기.

판정 lib(ui_marker_check.sh)·done_gate 는 이 파일을 기존 규칙대로 읽을 뿐이며 여기서 바꾸지 않는다.
stdout 에 결과 1줄(JSON)을 쓰고 rc 는 항상 0 이다(사용법 오류만 2).
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile

SOURCE = "ui_touched_auto"
GIT_TIMEOUT = 10

# 출처: .claude/skills/oplan_normal/SKILL.md Step_8.5 UI_PATTERN_REGEX (글자 단위 동일)
#       ∪ otest_ui 목록 보충 \.cshtml$ — 저장소 상대 경로 전체에 re.search 로 적용한다.
UI_PATTERN_REGEX = (
    r'\.(Designer\.cs|xaml|xaml\.cs|axaml|tsx|jsx|razor|css|html|vue)$'
    r'|(^|/)Form[^/]*\.cs$|(^|/)Page[^/]*\.cs$|.*Control\.cs$'
    r'|(^|/)View[^/]*\.cs$|(^|/)ViewModel[^/]*\.cs$'
    r'|\.cshtml$'
)
UI_RE = re.compile(UI_PATTERN_REGEX)


class GitFail(Exception):
    """git 호출 실패·timeout — 판정 근거 없음."""


def _out(result, **kw):
    d = {"result": result}
    d.update(kw)
    print(json.dumps(d, ensure_ascii=False))
    return 0


def _home_dir(sd):
    return os.path.join(os.path.expanduser("~"), ".claude", "session-env", os.path.basename(sd.rstrip("/")))


def _cands(sd, rel):
    """SD 우선, 다르면 HOME 쪽 같은 UUID 경로도(ui_marker_check.sh _umc_find 와 같은 규칙)."""
    out = [os.path.join(sd, rel)]
    hd = _home_dir(sd)
    if os.path.realpath(hd) != os.path.realpath(sd):
        out.append(os.path.join(hd, rel))
    return out


def _read_first(sd, rel):
    for p in _cands(sd, rel):
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    return f.read()
            except OSError:
                return None
    return None


def _git(repo, *args):
    try:
        # [D-93] git diff 는 선택 잠금 끔과 무관하게 index.lock 을 잡는다(git 2.43 실측) — 시간 초과는 SIGTERM 먼저, 2초 뒤 SIGKILL
        r = subprocess.run(["timeout", "-k", "2", str(GIT_TIMEOUT), "git", "--no-optional-locks",
                            "-c", "core.quotepath=off", "-C", repo] + list(args),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=GIT_TIMEOUT + 5, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except (subprocess.TimeoutExpired, OSError) as e:
        raise GitFail("%s: %s" % (" ".join(args[:2]), e.__class__.__name__))
    if r.returncode != 0:
        raise GitFail("%s rc=%d %s" % (" ".join(args[:2]), r.returncode, r.stderr.strip()[:200]))
    return r.stdout


def _lines(s):
    return [x for x in (l.strip() for l in s.splitlines()) if x]


def _git_try(repo, *args):
    """실패해도 예외 없이 None (판정 근거가 아닌 보조 조회 전용)."""
    try:
        return _git(repo, *args)
    except GitFail:
        return None


def _resolve_repo(sd, repo, cwd):
    if repo:
        return repo
    common = None
    if cwd:
        c = _git_try(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
        common = c.strip() if c else None
    try:
        with open(os.path.join(sd, "worktrees.json"), encoding="utf-8") as f:
            wj = json.load(f)
    except (OSError, ValueError):
        wj = None
    if isinstance(wj, dict):
        ents = [(k, v) for k, v in wj.items() if isinstance(v, dict) and v.get("worktree")]
        pick = None
        if common:
            pick = next((v for k, v in ents if os.path.realpath(k) == os.path.realpath(common)), None)
        if pick is None and len(ents) == 1:
            pick = ents[0][1]
        if pick and os.path.isdir(pick["worktree"]):
            return pick["worktree"]
    base = cwd or os.getcwd()
    t = _git_try(base, "rev-parse", "--show-toplevel")
    return t.strip() if t else None


def _default_branch(repo):
    s = _git_try(repo, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")
    if s and s.strip():
        return s.strip().replace("refs/remotes/", "", 1)
    for b in ("master", "main"):
        if _git_try(repo, "rev-parse", "-q", "--verify", "refs/heads/" + b) is not None:
            return b
    return None


def changed_files(repo, start_epoch):
    files = set()
    files.update(_lines(_git(repo, "log", "--since=@%d" % start_epoch, "--name-only", "--format=")))
    files.update(_lines(_git(repo, "diff", "--name-only", "HEAD")))
    files.update(_lines(_git(repo, "ls-files", "-o", "--exclude-standard")))
    cur = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    dflt = _default_branch(repo)
    if dflt and cur != dflt.split("/", 1)[-1] and cur != dflt:
        mb = _git(repo, "merge-base", "HEAD", dflt).strip()
        files.update(_lines(_git(repo, "diff", "--name-only", mb + "..HEAD")))
    return sorted(files)


def _atomic_write(path, obj):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ui_touched.", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def run(sd, repo=None, cwd=None, dry_run=False):
    sd = os.path.abspath(sd)
    if not os.path.isdir(sd):
        return _out("skip", reason="session_dir 없음: " + sd)
    # 1-a. 사유 있는 ui_test_not_required → 이미 면제됨
    nr = _read_first(sd, "evidence/ui_test_not_required")
    if nr is not None and nr.strip():
        return _out("skip", reason="ui_test_not_required 존재")
    # 1-b. 기존 ui_touched.json — 자동 생성분만 재판정
    for p in _cands(sd, "evidence/ui_touched.json"):
        if not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                cur = json.load(f)
        except (OSError, ValueError):
            return _out("skip", reason="기존 ui_touched.json 판독 실패 — 무변경: " + p)
        if not isinstance(cur, dict) or cur.get("source") != SOURCE:
            return _out("skip", reason="기존 ui_touched.json source≠%s — 무변경: %s" % (SOURCE, p))
        if cur.get("user_override") is True:
            return _out("skip", reason="기존 ui_touched.json user_override=true — 무변경: " + p)
    # 2. O5 무동작
    cls = (_read_first(sd, "classification") or "").strip().upper()
    if cls == "O5":
        return _out("skip", reason="classification=O5")
    # 3. 변경 파일 실측
    pst = (_read_first(sd, "pipeline_start_time") or "").strip()
    if not pst.isdigit():
        return _out("skip", reason="pipeline_start_time 부재/형식 오류")
    repo = _resolve_repo(sd, repo, cwd)
    if not repo or not os.path.isdir(repo):
        return _out("skip", reason="저장소 결정 실패")
    try:
        files = changed_files(repo, int(pst))
    except GitFail as e:
        return _out("skip", reason="git 실패: %s" % e)
    if not files:
        return _out("skip", reason="변경 0건 — 판정 근거 없음")
    # 4. UI 판정
    ui = [f for f in files if UI_RE.search(f)]
    obj = {
        "touched": bool(ui),
        "user_override": False,
        "source": SOURCE,
        "changed": len(files),
        "ui": len(ui),
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "repo": repo,
    }
    if ui:
        obj["ui_files"] = ui[:50]
    target = os.path.join(sd, "evidence", "ui_touched.json")
    if not dry_run:
        try:
            _atomic_write(target, obj)
        except OSError as e:
            return _out("skip", reason="쓰기 실패: %s" % e)
    return _out("written" if not dry_run else "dry_run", path=target,
                touched=obj["touched"], changed=obj["changed"], ui=obj["ui"])


def main(argv=None):
    ap = argparse.ArgumentParser(description="UI 변경 여부 자동 판정 → evidence/ui_touched.json")
    ap.add_argument("--session-dir", required=True)
    ap.add_argument("--repo")
    ap.add_argument("--cwd")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        return run(a.session_dir, a.repo, a.cwd, a.dry_run)
    except Exception as e:  # 예기치 못한 오류도 무동작(기존 요구 유지)
        return _out("skip", reason="내부 오류: %s" % e.__class__.__name__)


if __name__ == "__main__":
    sys.exit(main())
