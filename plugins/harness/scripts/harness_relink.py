# 프로젝트 폴더의 AI 원본 링크 5종을 ~/.harness 고정 이름으로 재연결하고(스냅샷·되돌리기·인계 목록) 미룬 4종은 수만 보고하는 도구
"""harness_relink.py — 하네스 정본 전환 B6 프로젝트 링크 재연결.

부명령
  dry-run    무엇을 바꿀지 보고만 한다(쓰기 없음)
  apply      스냅샷을 남긴 뒤 재연결한다(실홈·실제 프로젝트 폴더면 --live 필수, 전환 표식 필수).
             프로젝트 루트 위쪽에 유효한 시험 루트 표식(.relink_test_root — 내용이 그 폴더 realpath 이고
             그 폴더가 /tmp·session-env/<ID>/work/tmp 아래, TMPDIR 은 인정 안 함)이 없으면 실제 프로젝트 폴더로 본다.
  rollback   스냅샷대로 되돌린다(그 사이 다른 값으로 바뀐 링크는 건너뛰고 보고한다)
  status     마지막 apply·rollback 기록을 보여 준다

재연결 6종(AI 원본을 가리키는 링크만, 링크 자체 경로 기준)
  CLAUDE.md             → <하네스 홈>/CLAUDE.md
  AGENTS.md             → <하네스 홈>/CLAUDE.md
  .claude/skills        → <하네스 홈>/skills
  .claude/settings.json → <하네스 홈>/project/settings.json
  .claude/commands      → <하네스 홈>/commands
  .mcp.json             → <하네스 홈>/state/mcp.json (C5 B10·§16 선택 링크 → config/mcp.python.json | mcp.rs.json)
미룬 3종(바꾸지 않고 수만 보고 — ADR-093)
  .claude/hooks · .claude/settings.local.json · ~/.tmux.conf
  [C9 B14] --hooks 를 주면 .claude/hooks 도 재연결 대상(→ <하네스 홈>/hooks)이 된다. AI 원본 또는
  <사용자 홈>/.claude/hooks(그 아래 포함)를 가리키는 링크만 바꾸고, git 이 추적하면 인계 목록에 남긴다.
  --hooks 가 없으면 예전처럼 수만 보고한다(DEFERRED_CLAUDE_HOOKS).
  [C9 B14] apply --tracked 를 주면 인계 대상(git 이 120000 으로 추적하는 링크, 현재 대상이 AI 원본 또는
  ${HARNESS_HOME:-$HOME/.harness}/current/hooks)도 그 저장소 작업 트리가 깨끗할 때만 원자 교체하고 스냅샷에 넣는다. 더러우면 바꾸지 않고
  FAILED(dirty_worktree)로 보고한다. 커밋은 하지 않는다(호출자 몫). --tracked 가 없으면 예전처럼 인계만 한다.
  (DEFERRED_ 출력의 .mcp.json 은 AI 원본 .mcp.json 에 oio 밖 서버가 있어 바꾸지 않은 링크 수다 — 잃지 않게 막는다)

.mcp.json 처리(C5 B10)
  선택 링크 <하네스 홈>/state/mcp.json 이 없으면 apply 가 config/mcp.python.json 을 가리키게 만든다(있으면 그대로 — 전환 실행기 몫).
  git 이 추적하는 프로젝트 .mcp.json 링크는 다른 종류처럼 인계 목록에 남긴다.
  AI 원본 루트 .mcp.json 이 git 미추적 실파일이고 서버가 oio 뿐이면 스냅샷 폴더에 사본(origin_mcp.json)을 남기고
  같은 선택 링크로 바꾼다(rollback 이 사본으로 되돌린다). oio 밖 서버가 있으면 원본·프로젝트 .mcp.json 모두 바꾸지 않는다.

제외
  AI 원본 폴더·그 아래(worktree 포함)·AI 원본 git 을 쓰는 worktree·AI 로 풀리는 폴더 링크, 링크의 부모 폴더가 AI 원본 안인 경우.
  git 이 추적하는 링크는 바꾸지 않고 인계 목록에 남긴다(항목마다 path = 링크 자체 경로).
  프로젝트 루트(--projects-dir, 생략 시 harness_ai_root.projects_root — CLAUDE_PROJECT_ROOTS·project_home·INFRA projects_root)
  바로 아래 1단계만 본다(하위 프로젝트는 범위 밖).

쓰기 위치
  프로젝트 링크(재연결 대상만), <하네스 홈>/backup/relink/<시각>/snapshot.json, <하네스 홈>/state/relink.json,
  인계 목록(--handoff-out, 기본 <하네스 홈>/state/relink_handoff.json). 그 밖은 쓰지 않는다.

rc  0 완료 · 1 일부 실패(검증·되돌리기 충돌) · 3 전제 미충족(전환 표식 없음·스냅샷 없음) · 64 인자 오류·실대상 --live 없음
출력  표준 출력은 `KEY VALUE` 줄, 끝 줄 `RESULT DONE`. --out 을 주면 JSON 보고서를 쓴다.
"""
import argparse
import datetime
import importlib.util
import json
import os
import pwd
import subprocess
import sys

RC_OK, RC_PARTIAL, RC_PRECOND, RC_ARG = 0, 1, 3, 64
THIS = os.path.realpath(__file__)
MCP_SELECTOR = "state/mcp.json"             # 선택 링크(하네스 홈 기준)
MCP_DEFAULT = "config/mcp.python.json"      # 선택 링크가 없을 때 처음 가리킬 정의
RELINK = (("CLAUDE.md", "CLAUDE.md"), ("AGENTS.md", "CLAUDE.md"), (".claude/skills", "skills"),
          (".claude/settings.json", "project/settings.json"), (".claude/commands", "commands"),
          (".mcp.json", MCP_SELECTOR))
RELINK_KINDS = tuple(k for k, _ in RELINK)
HOOKS_KIND = (".claude/hooks", "hooks")     # [C9 B14] --hooks 때만 재연결 대상에 더한다
# .mcp.json 은 재연결 대상이지만 DEFERRED_ 키는 남긴다(oio 밖 서버 때문에 막힌 링크 수 — 판정 C5-54 가 이 키를 읽는다)
DEFER_KINDS = (".mcp.json", ".claude/hooks", ".claude/settings.local.json", "~/.tmux.conf")


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def user_home():
    try:
        return pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return os.path.expanduser("~")


def under(path, root):
    """realpath 기준으로 path 가 root 와 같거나 그 아래인가."""
    a, b = os.path.realpath(path), os.path.realpath(root)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def lp(x):
    """링크 자체의 정규 경로 — 부모 폴더만 실경로로 풀고 이름은 그대로 둔다(판정기 c63 의 _lp 와 같은 규칙)."""
    return os.path.join(os.path.realpath(os.path.dirname(x)), os.path.basename(x))


def _ai_root_mod():
    p = os.path.join(os.path.dirname(THIS), "harness_ai_root.py")
    if not os.path.isfile(p):
        return None
    try:
        spec = importlib.util.spec_from_file_location("harness_ai_root_relink", p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    except Exception:
        return None


def _git_tracked_links(pd, rels):
    """pd 저장소에서 rels 중 git 이 심볼릭 링크(mode 120000)로 추적하는 상대 경로 집합. 저장소가 아니면 빈 집합."""
    if not rels or not os.path.exists(os.path.join(pd, ".git")):
        return set()
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=off", "-C", pd, "ls-files", "-s", "--"] + sorted(rels),
                           capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if r.returncode != 0:
        return set()
    return {l.split("\t", 1)[1] for l in r.stdout.splitlines() if l.startswith("120000 ") and "\t" in l}


def _excluded(pd, origin):
    """프로젝트 폴더 제외 사유. 없으면 None."""
    if os.path.realpath(pd) == os.path.realpath(origin):
        return "ai_root"
    if under(pd, origin):
        return "worktree"
    g = os.path.join(pd, ".git")
    if os.path.isfile(g):
        try:
            with open(g, encoding="utf-8", errors="replace") as f:
                first = f.readline().strip()
        except OSError:
            first = ""
        if first.startswith("gitdir:") and under(first[len("gitdir:"):].strip(), os.path.join(origin, ".git")):
            return "worktree"
    return None


def _points_ai(q, origin):
    """링크 q 가 AI 원본을 가리키는가 — 실경로 기준, 또는 링크 문자열 자체가 원본 아래(원본 .mcp.json 이 이미 링크가 된 뒤에도 잡는다)."""
    if under(q, origin):
        return True
    try:
        raw = os.readlink(q)
    except OSError:
        return False
    a = lp(os.path.abspath(raw if os.path.isabs(raw) else os.path.join(os.path.dirname(q), raw)))
    o = os.path.realpath(origin).rstrip(os.sep)
    return a == o or a.startswith(o + os.sep)


def _origin_mcp(origin, hh):
    """AI 원본 루트 .mcp.json 상태 — (교체 허용 여부, 상태 dict). oio 밖 서버가 있으면 잃지 않게 막는다."""
    p = os.path.join(origin, ".mcp.json")
    want = os.path.join(hh, MCP_SELECTOR)
    st = {"path": p, "target": want}
    if os.path.islink(p):
        st["state"] = "already" if os.readlink(p) == want else "link_other"
        return True, st
    if not os.path.lexists(p):
        st["state"] = "absent"
        return True, st
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        servers = set((d.get("mcpServers") or {}).keys()) if isinstance(d, dict) else None
    except (OSError, ValueError):
        servers = None
    if servers is None or not servers <= {"oio"}:
        st["state"] = "blocked"
        st["why"] = "unparsable" if servers is None else "extra_servers:" + ",".join(sorted(servers - {"oio"}))
        return False, st
    if p in {os.path.join(origin, x) for x in _git_tracked_files(origin, [".mcp.json"])}:
        st["state"] = "tracked"
        return True, st
    st["state"] = "relink"
    return True, st


def _git_tracked_files(pd, rels):
    """pd 저장소에서 rels 중 git 이 추적하는 경로(종류 무관) 집합."""
    if not os.path.exists(os.path.join(pd, ".git")):
        return set()
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=off", "-C", pd, "ls-files", "--"] + sorted(rels),
                           capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return set(r.stdout.splitlines()) if r.returncode == 0 else set()


def _points_claude_hooks(q, home):
    """링크 q 의 문자열이 <사용자 홈>/.claude/hooks 이거나 그 아래인가(링크 자체 문자열 기준 — 1단 교체 뒤에도 잡는다)."""
    try:
        raw = os.readlink(q)
    except OSError:
        return False
    a = os.path.normpath(os.path.abspath(raw if os.path.isabs(raw) else os.path.join(os.path.dirname(q), raw)))
    ch = os.path.normpath(os.path.join(home, ".claude", "hooks"))
    return a == ch or a.startswith(ch + os.sep)


def scan(projects_dir, origin, hh, home, hooks=False):
    """프로젝트 루트 1단계를 훑어 재연결 후보·인계·미룬 종류 수·.claude/hooks 링크 상태를 모은다(읽기 전용).

    hooks=True 면 .claude/hooks 도 재연결 종류로 본다([C9 B14]).
    """
    out = {"projects_dir": projects_dir, "origin": origin, "harness_home": hh, "projects": [], "excluded": [],
           "entries": [], "deferred": {k: 0 for k in DEFER_KINDS}, "hooks_links": {}, "hooks_mode": bool(hooks)}
    relink = RELINK + ((HOOKS_KIND,) if hooks else ())
    mcp_ok, out["origin_mcp"] = _origin_mcp(origin, hh)
    mcp_target_ok = os.path.exists(os.path.join(hh, MCP_SELECTOR)) or os.path.exists(os.path.join(hh, MCP_DEFAULT))
    claude_hooks = os.path.join(home, ".claude", "hooks")
    names = sorted(os.listdir(projects_dir)) if os.path.isdir(projects_dir) else []
    seen = set()
    for n in names:
        pd = os.path.join(projects_dir, n)
        if not os.path.isdir(pd):
            continue
        why = _excluded(pd, origin)
        if why:
            out["excluded"].append({"project": n, "reason": why})
            continue
        real = os.path.realpath(pd)
        if real in seen:      # 같은 폴더를 가리키는 폴더 링크는 한 번만 본다
            out["excluded"].append({"project": n, "reason": "duplicate_dir"})
            continue
        seen.add(real)
        out["projects"].append(n)
        for kind, rel_t in relink:
            q = os.path.join(pd, kind)
            if not os.path.islink(q):
                continue
            want = os.path.join(hh, rel_t)
            raw = os.readlink(q)
            ent = {"project": n, "kind": kind, "path": lp(q), "raw": raw, "target": want}
            is_mcp = kind == ".mcp.json"
            is_hooks = kind == HOOKS_KIND[0]
            if raw == want:
                ent["state"] = "already"
            elif is_hooks and not (under(q, origin) or _points_claude_hooks(q, home)):
                continue          # AI 원본·${HARNESS_HOME:-$HOME/.harness}/current/hooks 를 가리키지 않는 hooks 링크는 대상 밖
            elif not is_hooks and not (_points_ai(q, origin) if is_mcp else under(q, origin)):
                continue          # AI 원본을 가리키지 않는 링크는 대상 밖
            elif under(os.path.dirname(q), origin):
                ent["state"] = "parent_in_ai"
            elif is_mcp and not mcp_ok:
                out["deferred"][kind] += 1      # 원본에 oio 밖 서버 — 바꾸면 잃으므로 막는다(인계·AI_LINKS 아님)
                continue
            elif not (mcp_target_ok if is_mcp else os.path.exists(want)):
                ent["state"] = "target_missing"
            else:
                ent["state"] = "relink"
            out["entries"].append(ent)
        # 판정과 같은 기준으로 AI 를 가리키는 모든 재연결 종류 링크의 추적 여부를 본다
        cand = [e for e in out["entries"] if e["project"] == n and e["state"] in ("relink", "target_missing", "parent_in_ai")]
        tracked = _git_tracked_links(real, [os.path.relpath(e["path"], real) for e in cand])
        for e in cand:
            if os.path.relpath(e["path"], real) in tracked:
                e["state"] = "handoff"
                e["tracked"] = True
        q = os.path.join(pd, ".claude", "settings.local.json")
        if os.path.islink(q) and under(q, origin):
            out["deferred"][".claude/settings.local.json"] += 1
        q = os.path.join(pd, ".claude", "hooks")
        if os.path.islink(q):
            raw = os.readlink(q)
            out["hooks_links"][lp(q)] = raw
            if under(q, origin) or os.path.abspath(os.path.join(os.path.dirname(q), raw)).startswith(claude_hooks):
                out["deferred"][".claude/hooks"] += 1
    tmux = os.path.join(home, ".tmux.conf")
    out["deferred"]["~/.tmux.conf"] = 1 if (os.path.islink(tmux) and under(tmux, origin)) else 0
    return out


def counts(sc):
    """종류별 수 — AI_LINKS 는 git 미추적이라 이 도구가 바꿀 수 있는데 아직 AI 를 가리키는 링크다."""
    kinds = {}
    for k in RELINK_KINDS + ((HOOKS_KIND[0],) if sc.get("hooks_mode") else ()):
        es = [e for e in sc["entries"] if e["kind"] == k]
        kinds[k] = {"AI_LINKS": sum(1 for e in es if e["state"] in ("relink", "target_missing", "parent_in_ai")),
                    "HANDOFF_LINKS": sum(1 for e in es if e["state"] == "handoff"),
                    "HARNESS_LINKS": sum(1 for e in es if e["state"] == "already")}
    return {"kinds": kinds, "deferred": dict(sc["deferred"]),
            "AI_LINKS": sum(v["AI_LINKS"] for v in kinds.values()),
            "HANDOFF_LINKS": sum(v["HANDOFF_LINKS"] for v in kinds.values())}


def _worktree_clean(repo):
    """repo 작업 트리가 깨끗한가(git status --porcelain 빈 출력). 판독 실패는 깨끗하지 않음으로 본다(fail-closed)."""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    try:
        r = subprocess.run(["git", "-C", repo, "--no-optional-locks", "status", "--porcelain"],
                           capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and not r.stdout.strip()


def _repo_of(path):
    """링크 경로가 속한 프로젝트 폴더(링크 부모의 부모가 .claude 면 그 위, 아니면 링크 부모)."""
    d = os.path.dirname(path)
    return os.path.dirname(d) if os.path.basename(d) == ".claude" else d


def handoff_entries(sc):
    return [{"path": e["path"], "project": e["project"], "kind": e["kind"], "current_target": e["raw"],
             "wanted_target": e["target"], "status": "pending"} for e in sc["entries"] if e["state"] == "handoff"]


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def _swap_link(path, target):
    """같은 폴더 임시 링크를 만들고 os.replace 로 원자 교체한다."""
    tmp = os.path.join(os.path.dirname(path), ".%s.relink-%d" % (os.path.basename(path), os.getpid()))
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, path)


TEST_MARK = ".relink_test_root"


def _temp_root_ok(d):
    """시험 루트로 인정하는 위치 — /tmp 또는 세션 단계 임시 폴더(session-env/<ID>/work/tmp) 아래.

    [2차 확인 리뷰] 환경변수 TMPDIR 은 인정하지 않는다(실프로젝트 조상으로 주면 게이트를 여는 통로가 된다).
    """
    import re
    if d.startswith("/tmp" + os.sep):
        return True
    return re.search(r"/session-env/[^/]+/work/tmp(/|$)", d) is not None


def _test_root(path):
    """path 위쪽에 유효한 시험 루트 표식(.relink_test_root)이 있으면 True — 시험 트리가 세션 임시 폴더 아래에 있어도 쓰게 한다.

    [확인 리뷰 relink 표식] 빈 표식 하나로 게이트가 열리지 않게, 표식 내용이 그 폴더의 realpath 와 같고
    그 폴더가 시스템·세션 임시 폴더 아래일 때만 인정한다(어긋난 표식은 무시하고 위로 계속 본다).
    """
    d = os.path.realpath(path)
    while d and d != os.sep:
        m = os.path.join(d, TEST_MARK)
        if os.path.isfile(m) and not os.path.islink(m) and _temp_root_ok(d):
            try:
                with open(m, encoding="utf-8") as f:
                    body = f.read().strip()
            except OSError:
                body = ""
            if body == d:
                return True
        d = os.path.dirname(d)
    return False


def _forbidden(path, hh):
    """세션 폴더·임시 설정 폴더·하네스 홈 코드 영역 쓰기 금지(이 도구가 쓰는 곳은 프로젝트 링크·state·backup 뿐)."""
    p = os.path.realpath(os.path.dirname(path))
    if ("/session-env/" in p + "/" and not _test_root(p)) or p.startswith("/tmp/cc-"):
        return True
    # 링크 자체 위치로 본다(링크를 따라가면 재연결 뒤 대상이 하네스 홈 안이라 거짓 금지가 된다) — under() 는 realpath 라 쓰지 않는다
    me = lp(path)

    def _in(root):
        r = os.path.realpath(root).rstrip(os.sep)
        return me == r or me.startswith(r + os.sep)
    return _in(hh) and not (_in(os.path.join(hh, "state")) or _in(os.path.join(hh, "backup")))


def emit(kv):
    for k, v in kv:
        s = v if isinstance(v, str) and v and " " not in v else json.dumps(v, ensure_ascii=False)
        print("%s %s" % (k, s))
    print("RESULT DONE")


def _is_live(a):
    """실대상 판정 — 실홈 하네스이거나, 프로젝트 루트 위쪽에 시험 루트 표식이 없으면 실제 대상이다.

    [검토 W-3] 고정 상수 경로 비교에 기대지 않는다(상수와 다른 실제 프로젝트 루트를 임시 하네스 홈과 함께 줘도 --live 를 요구).
    """
    real_hh = os.path.join(user_home(), ".harness")
    return (os.path.realpath(a.harness_home) == os.path.realpath(real_hh)
            or not _test_root(a.projects_dir))


def cmd_scan_report(a, apply_mode=False):
    sc = scan(a.projects_dir, a.origin, a.harness_home, a.home, hooks=getattr(a, "hooks", False))
    c = counts(sc)
    kv = [("PROJECTS", len(sc["projects"])), ("EXCLUDED", len(sc["excluded"]))]
    kv += [("RELINK_PLANNED", sum(1 for e in sc["entries"] if e["state"] == "relink")),
           ("HANDOFF", c["HANDOFF_LINKS"]), ("TARGET_MISSING", sum(1 for e in sc["entries"] if e["state"] == "target_missing")),
           ("ALREADY", sum(1 for e in sc["entries"] if e["state"] == "already")), ("AI_LINKS", c["AI_LINKS"])]
    kv += [("DEFERRED_%s" % k.replace("~/", "HOME_").replace(".claude/", "CLAUDE_").replace(".", "_").upper(), v)
           for k, v in c["deferred"].items()]
    sel = os.path.join(a.harness_home, MCP_SELECTOR)
    kv += [("ORIGIN_MCP", sc["origin_mcp"]["state"]),
           ("MCP_SELECTOR", os.path.realpath(sel) if os.path.lexists(sel) else "absent")]
    return sc, c, kv


def _ensure_selector(hh):
    """선택 링크가 없으면 기본 정의(config/mcp.python.json)를 가리키게 만든다. 만들었으면 True."""
    sel = os.path.join(hh, MCP_SELECTOR)
    if os.path.lexists(sel):
        return False
    os.makedirs(os.path.dirname(sel), exist_ok=True)
    _swap_link(sel, os.path.join(hh, MCP_DEFAULT))
    return True


def _replace_file_from(src, dst):
    """src 사본으로 dst 를 원자 교체한다(같은 폴더 임시 파일 → os.replace, 권한 보존)."""
    import shutil
    tmp = os.path.join(os.path.dirname(dst), ".%s.relink-%d" % (os.path.basename(dst), os.getpid()))
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def cmd_dry_run(a):
    sc, c, kv = cmd_scan_report(a)
    if a.out:
        _write_json(a.out, {"mode": "dry-run", "at": now_iso(), "scan": sc, "counts": c})
        kv.append(("OUT", os.path.realpath(a.out)))
    emit(kv)
    return RC_OK


def cmd_apply(a):
    if not os.path.isfile(os.path.join(a.harness_home, "state", "cutover")):
        sys.stderr.write("전제 미충족: 전환 표식(%s/state/cutover)이 없다\n" % a.harness_home)
        return RC_PRECOND
    sc, c, kv = cmd_scan_report(a)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-%d" % os.getpid()
    snap = os.path.join(a.harness_home, "backup", "relink", ts, "snapshot.json")
    todo = [e for e in sc["entries"] if e["state"] == "relink"]
    pre_failed = []
    if getattr(a, "tracked", False):
        # [C9 B14] 추적 링크 — 저장소 작업 트리가 깨끗하고 120000 추적(scan 이 handoff 로 표시)일 때만 교체 대상으로 올린다
        clean = {}
        for e in sc["entries"]:
            if e["state"] != "handoff" or not e.get("tracked"):
                continue
            repo = _repo_of(e["path"])
            if repo not in clean:
                clean[repo] = _worktree_clean(repo)
            if clean[repo]:
                e["state"] = "relink"
                todo.append(e)
            else:
                pre_failed.append({"path": e["path"], "why": "dirty_worktree"})
    om = sc["origin_mcp"]
    om_todo = om["state"] == "relink"
    for e in todo:
        if _forbidden(e["path"], a.harness_home):
            sys.stderr.write("거부: 금지 위치 쓰기 %s\n" % e["path"])
            return RC_ARG
    if om_todo and _forbidden(om["path"], a.harness_home):
        sys.stderr.write("거부: 금지 위치 쓰기 %s\n" % om["path"])
        return RC_ARG
    om_backup = os.path.join(os.path.dirname(snap), "origin_mcp.json") if om_todo else None
    _write_json(snap, {"created_at": now_iso(), "projects_dir": a.projects_dir, "origin": a.origin,
                       "harness_home": a.harness_home,
                       "entries": [{"path": e["path"], "raw_before": e["raw"], "target": e["target"], "kind": e["kind"],
                                    "project": e["project"], "tracked": bool(e.get("tracked"))} for e in todo],
                       "origin_mcp": ({"path": om["path"], "backup": om_backup, "target": om["target"]} if om_todo else None),
                       "hooks_links_before": sc["hooks_links"], "deferred": sc["deferred"]})
    done, failed = [], list(pre_failed)
    selector_created = False
    if om_todo or any(e["kind"] == ".mcp.json" for e in todo):
        try:
            selector_created = _ensure_selector(a.harness_home)
        except OSError as ex:
            failed.append({"path": os.path.join(a.harness_home, MCP_SELECTOR), "why": str(ex)})
            todo = [e for e in todo if e["kind"] != ".mcp.json"]
            om_todo = False
    for e in todo:
        try:
            if os.readlink(e["path"]) != e["raw"]:      # 훑은 뒤 바뀌었으면 건너뛴다
                failed.append({"path": e["path"], "why": "changed_since_scan"})
                continue
            _swap_link(e["path"], e["target"])
            if os.readlink(e["path"]) != e["target"]:
                failed.append({"path": e["path"], "why": "verify"})
                continue
            done.append({"path": e["path"], "target": e["target"], "kind": e["kind"], "project": e["project"],
                         "tracked": bool(e.get("tracked"))})
        except OSError as ex:
            failed.append({"path": e["path"], "why": str(ex)})
    origin_relinked = False
    if om_todo:   # 프로젝트 링크를 먼저 바꾼 뒤(원본이 실파일일 때 훑은 결과 기준) 원본 실파일을 사본 → 링크로
        import shutil
        try:
            shutil.copy2(om["path"], om_backup)
            _swap_link(om["path"], om["target"])
            origin_relinked = os.readlink(om["path"]) == om["target"]
            if not origin_relinked:
                failed.append({"path": om["path"], "why": "verify"})
        except OSError as ex:
            failed.append({"path": om["path"], "why": str(ex)})
    ho = handoff_entries(sc)
    if om["state"] == "tracked":
        ho.append({"path": om["path"], "project": "(origin)", "kind": ".mcp.json", "current_target": "(git 추적 파일)",
                   "wanted_target": om["target"], "status": "pending"})
    ho_path = a.handoff_out or os.path.join(a.harness_home, "state", "relink_handoff.json")
    _write_json(ho_path, {"created_at": now_iso(), "entries": ho})
    st = {"applied_at": now_iso(), "snapshot": snap, "relinked": done, "failed": failed, "handoff_file": ho_path,
          "handoff": ho, "hooks_links_before": sc["hooks_links"], "deferred": sc["deferred"],
          "origin_mcp_relinked": origin_relinked, "selector_created": selector_created}
    _write_json(os.path.join(a.harness_home, "state", "relink.json"), st)
    kv += [("RELINKED", len(done)), ("ORIGIN_MCP_RELINKED", 1 if origin_relinked else 0),
           ("SELECTOR_CREATED", 1 if selector_created else 0),
           ("FAILED", len(failed)), ("SNAPSHOT", snap), ("HANDOFF_FILE", ho_path)]
    if a.out:
        _write_json(a.out, dict(st, mode="apply", counts=c))
    emit(kv)
    return RC_OK if not failed else RC_PARTIAL


def cmd_rollback(a):
    stf = os.path.join(a.harness_home, "state", "relink.json")
    snap = a.snapshot
    st = {}
    if os.path.isfile(stf):
        st = _read_json(stf)
    snap = snap or st.get("snapshot")
    if not snap or not os.path.isfile(snap):
        sys.stderr.write("전제 미충족: 스냅샷이 없다\n")
        return RC_PRECOND
    s = _read_json(snap)
    restored, already, conflict = [], [], []
    for e in s.get("entries") or []:
        p = e["path"]
        if _forbidden(p, a.harness_home):
            conflict.append({"path": p, "why": "forbidden"})
            continue
        try:
            cur = os.readlink(p) if os.path.islink(p) else None
        except OSError:
            cur = None
        if cur == e["raw_before"]:
            already.append(p)
        elif cur == e["target"]:
            _swap_link(p, e["raw_before"])
            restored.append(p) if os.readlink(p) == e["raw_before"] else conflict.append({"path": p, "why": "verify"})
        else:
            conflict.append({"path": p, "why": "changed_since_apply", "now": cur})
    om = s.get("origin_mcp")
    if om:   # 원본 .mcp.json — 지금도 apply 가 만든 링크면 사본으로 되돌린다(그 사이 바뀌었으면 건너뛰고 보고)
        p = om["path"]
        cur = os.readlink(p) if os.path.islink(p) else None
        if not os.path.islink(p) and os.path.isfile(p):
            already.append(p)
        elif cur == om["target"] and om.get("backup") and os.path.isfile(om["backup"]):
            try:
                _replace_file_from(om["backup"], p)
                restored.append(p) if (os.path.isfile(p) and not os.path.islink(p)) else conflict.append({"path": p, "why": "verify"})
            except OSError as ex:
                conflict.append({"path": p, "why": str(ex)})
        else:
            conflict.append({"path": p, "why": "changed_since_apply", "now": cur})
    nst = {"rolled_back_at": now_iso(), "snapshot": snap, "last_applied_at": st.get("applied_at"), "relinked": [],
           "restored": restored, "conflict": conflict, "hooks_links_before": s.get("hooks_links_before") or {},
           "deferred": s.get("deferred") or {}}
    _write_json(stf, nst)
    emit([("RESTORED", len(restored)), ("ALREADY", len(already)), ("CONFLICT", len(conflict)), ("SNAPSHOT", snap)])
    return RC_OK if not conflict else RC_PARTIAL


def cmd_status(a):
    stf = os.path.join(a.harness_home, "state", "relink.json")
    if not os.path.isfile(stf):
        emit([("STATE", "none")])
        return RC_OK
    st = _read_json(stf)
    emit([("APPLIED_AT", st.get("applied_at") or "-"), ("ROLLED_BACK_AT", st.get("rolled_back_at") or "-"),
          ("RELINKED", len(st.get("relinked") or [])), ("HANDOFF", len(st.get("handoff") or [])),
          ("SNAPSHOT", st.get("snapshot") or "-")])
    return RC_OK


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("인자 오류: %s\n" % message)
        sys.exit(RC_ARG)


def main(argv=None):
    ap = _Parser(description="프로젝트 링크 재연결(하네스 정본 전환 B6)")
    ap.add_argument("cmd", choices=("dry-run", "apply", "rollback", "status"))
    ap.add_argument("--projects-dir")
    ap.add_argument("--origin", help="AI 원본 루트(기본: harness_ai_root 해석)")
    ap.add_argument("--home", help=('사용자 홈(~/.tmux.conf·' + (os.environ.get("HARNESS_HOME") or os.path.expanduser("~/.harness")) + "/current" + '/hooks 판정용)'))
    ap.add_argument("--harness-home", help="하네스 홈(기본 <홈>/.harness)")
    ap.add_argument("--snapshot", help="rollback 에 쓸 스냅샷(기본 state/relink.json 의 마지막 스냅샷)")
    ap.add_argument("--handoff-out", help="인계 목록 파일(기본 <하네스 홈>/state/relink_handoff.json)")
    ap.add_argument("--out", help="JSON 보고서 경로")
    ap.add_argument("--live", action="store_true", help="실홈·실제 프로젝트 폴더 대상 쓰기 허용")
    ap.add_argument("--hooks", action="store_true",
                    help="[C9 B14] .claude/hooks 링크도 <하네스 홈>/hooks 로 재연결(git 추적이면 인계)")
    ap.add_argument("--tracked", action="store_true",
                    help="[C9 B14] apply: git 추적 링크도 그 저장소 작업 트리가 깨끗할 때만 교체(커밋은 하지 않는다)")
    a = ap.parse_args(argv)
    m = _ai_root_mod()
    a.home = os.path.realpath(a.home or user_home())
    a.harness_home = os.path.abspath(a.harness_home or os.path.join(a.home, ".harness"))
    if not a.origin and m:
        try:
            a.origin = m.resolve()
        except Exception:
            a.origin = None
    if not a.projects_dir and m:
        try:
            a.projects_dir = m.projects_root()
        except Exception:
            a.projects_dir = None
    if not a.projects_dir:
        # [otest T-3] 프로젝트 루트 리터럴을 두지 않는다 — 해석 모듈(환경변수·project_home·INFRA)이 못 정하면 인자를 요구
        sys.stderr.write("인자 오류: 프로젝트 루트를 정할 수 없다(--projects-dir 또는 CLAUDE_PROJECT_ROOTS)\n")
        return RC_ARG
    if not a.origin or not os.path.isdir(a.origin):
        sys.stderr.write("인자 오류: AI 원본 루트를 정할 수 없다(--origin)\n")
        return RC_ARG
    a.origin = os.path.realpath(a.origin)
    if a.out and os.path.isdir(a.out):
        sys.stderr.write("인자 오류: --out 이 디렉터리다\n")
        return RC_ARG
    if a.cmd in ("apply", "rollback") and _is_live(a) and not a.live:
        sys.stderr.write("거부: 실홈·실제 프로젝트 폴더 대상 %s 은 --live 가 필요하다\n" % a.cmd)
        return RC_ARG
    return {"dry-run": cmd_dry_run, "apply": cmd_apply, "rollback": cmd_rollback, "status": cmd_status}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
