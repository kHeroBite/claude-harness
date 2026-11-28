# 폴더·파일·로그·설정 배치 정책을 감사하고 이행 dry-run 목록을 내는 layout_audit 스크립트(차단 없음, 읽기 전용)
"""사용법
  python3 -B layout_audit.py --project <루트> [--dirs] [--files] [--logs] [--config|--check-config]
        [--scan-secrets] [--plan-migration [--out 파일]] [--baseline [파일]] [--no-baseline]
        [--default-only] [--strict] [--home-settings 파일] [--session-settings 파일]
  절을 하나도 고르지 않으면 4절 전부 감사한다.
  rc: 0 정상(새 위반 없음) / 1 위반 있음(--strict 면 경고·grandfathered 도 위반) / 2 실행 실패.
  --baseline [파일]  현재 위반 전부를 동결해 파일에 쓴다(기본 <프로젝트>/.harness/layout_baseline.json 이 있으면 그것, 없으면 .claude/layout_baseline.json).
                     이후 실행은 그 파일에 있는 키(범주|규칙|경로)를 '동결'로 보고 새 위반만 rc=1 로 센다.
  --plan-migration   실이행 없이 이동·삭제·순환·선언 후보 목록(탭 구분)만 출력한다. 파일·git 을 바꾸지 않는다.
  --scan-secrets     로그 폴더의 비밀 후보를 읽기 전용으로 점검한다(값은 출력하지 않고 위치만 보고한다).
"""
import argparse
import datetime
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_POLICY = os.path.join(os.path.dirname(HERE), "config", "layout_policy_default.json")
SECTIONS = ("dirs", "files", "logs", "config")


class AuditError(Exception):
    pass


def _bp(project, name):
    """[BP 2026-11-26] 프로젝트 하네스 파일 이중 읽기 — <프로젝트>/.harness/<이름> 이 있으면 그것, 없으면 .claude/<이름>(canon_root.bp_path 와 같은 규칙)."""
    new = os.path.join(project, ".harness", name)
    return new if os.path.isfile(new) else os.path.join(project, ".claude", name)


# ---------------------------------------------------------------- 정책 적재
def _merge(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = _merge(a[k], v) if k in a else v
        return out
    if isinstance(a, list) and isinstance(b, list):
        return a + [x for x in b if x not in a]
    return b


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise AuditError("정책 파일을 읽지 못했다 %s (%s)" % (path, e))


def load_policy(project, default_only):
    pol = _load_json(DEFAULT_POLICY)
    decl_path = _bp(project, "layout_policy.json")  # [BP] .harness 우선·.claude 폴백
    if not default_only and os.path.isfile(decl_path):
        decl = _load_json(decl_path)
        # 초안 스키마의 최상위 키를 절 안으로 옮겨 두 형태를 모두 받는다
        legacy = {"dirs": ("root_dirs_extra", "tool_dirs", "source_roots", "grandfathered", "ttl_days"),
                  "files": ("root_files_extra",)}
        for sec, keys in legacy.items():
            for k in keys:
                if k in decl:
                    decl.setdefault(sec, {})[k] = decl.pop(k)
        decl.pop("schema", None)
        decl.pop("extends", None)
        pol = _merge(pol, decl)
    return pol


# ---------------------------------------------------------------- 파일 목록
def _git(project, *args, timeout=60):
    return subprocess.run(["git", "-C", project] + list(args), capture_output=True, timeout=timeout)


def list_files(project):
    """(전체 경로 목록, 추적 경로 집합, git 여부)를 돌려준다."""
    try:
        r = _git(project, "ls-files", "-co", "--exclude-standard", "-z")
        t = _git(project, "ls-files", "-z")
    except (OSError, subprocess.TimeoutExpired):
        r = t = None
    if r is not None and r.returncode == 0 and t is not None and t.returncode == 0:
        allf = [p for p in r.stdout.decode("utf-8", "replace").split("\0") if p]
        tr = set(p for p in t.stdout.decode("utf-8", "replace").split("\0") if p)
        return sorted(set(allf)), tr, True
    out = []
    for dp, dn, fn in os.walk(project):
        dn[:] = [d for d in dn if d not in (".git", "node_modules", "__pycache__", ".venv")]
        for n in fn:
            out.append(os.path.relpath(os.path.join(dp, n), project))
    return sorted(out), set(), False


def _under(path, prefix):
    prefix = prefix.rstrip("/")
    return path == prefix or path.startswith(prefix + "/")


def _skipped(path, pol):
    d = pol["dirs"]
    if any(_under(path, p) for p in d["skip_prefixes"]):
        return True
    comps = path.split("/")[:-1]
    return any(c in d["skip_names"] for c in comps) or "/fixtures/" in "/" + path


def _match_any(name, pats):
    return any(fnmatch.fnmatch(name, p) for p in pats)


# ---------------------------------------------------------------- 위반 기록
class Report:
    def __init__(self):
        self.items = []

    def add(self, cat, rule, path, msg, sev="error", action=None):
        self.items.append({"cat": cat, "rule": rule, "path": path, "msg": msg, "sev": sev, "action": action})


def key_of(v):
    return "%s|%s|%s" % (v["cat"], v["rule"], v["path"])


# ---------------------------------------------------------------- dirs
def check_dirs(project, files, pol, rep):
    d = pol["dirs"]
    allowed = set(d["root_dirs"]) | set(d["root_dirs_extra"])
    for t in d["tool_dirs"]:
        allowed.add((t["path"] if isinstance(t, dict) else t).split("/")[0])
    name_re = re.compile(d["root_name_regex"])
    seen_root = set()
    for p in files:
        if "/" not in p:
            continue
        top = p.split("/")[0]
        if top in seen_root:
            continue
        seen_root.add(top)
        if top in allowed:
            continue
        rep.add("dirs", "root_dir_unlisted", top, "루트 폴더 허용 목록에 없음", action="DECLARE")
        if not name_re.match(top):
            rep.add("dirs", "root_dir_name", top, "루트 폴더 명명 규칙(소문자·_) 위반", action="REVIEW")
    forb = [re.compile(x) for x in d["forbidden_name_regexes"]]
    reported = set()
    for p in files:
        if _skipped(p, pol):
            continue
        comps = p.split("/")[:-1]
        for i, c in enumerate(comps):
            cur = "/".join(comps[:i + 1])
            if any(_under(cur, r) for r in reported):
                break
            if any(rx.search(c) for rx in forb):
                reported.add(cur)
                rep.add("dirs", "forbidden_dir_name", cur, "판 사본·날짜·팀원·회차 이름 폴더", action="DELETE")
                break


# ---------------------------------------------------------------- files
def _repo_root_from_here():
    """[C7 BR-fixup3] 하네스 정본 저장소 루트 — 자기 실경로에서 위로 올라가며 .git 과 하네스 개발 원본(src/plugins/harness 또는 옛 .claude/hooks)이
    있는 첫 폴더. 고정 깊이(HERE/../..)는 BR 뒤 개발 원본에서 src/plugins 를 가리켰다. 판 트리 표식(.harness_root)을 만나거나 못 찾으면
    예전 값(판 트리 실행 결과 불변)."""
    d = os.path.realpath(HERE)
    while not os.path.exists(os.path.join(d, ".harness_root")):
        if os.path.exists(os.path.join(d, ".git")) and (os.path.isdir(os.path.join(d, "src", "plugins", "harness"))
                                                         or os.path.isdir(os.path.join(d, ".claude", "hooks"))):
            return d
        p = os.path.dirname(d)
        if p == d:
            break
        d = p
    return os.path.realpath(os.path.join(HERE, "..", ".."))  # ROOT_DEPTH_OK 예전 값(판 트리 폴백)


def _harness_roots(pol):
    roots = []
    hr = pol["files"].get("harness_root") or os.environ.get("AI_HARNESS_ROOT")
    base = _repo_root_from_here()
    for r in (hr, base):
        if r:
            roots.append(os.path.realpath(r))
            m = re.match(r"^(.*?)/\.claude/worktrees/", os.path.realpath(r) + "/")
            if m:
                roots.append(m.group(1))
    return roots


def check_files(project, files, tracked, pol, rep):
    f = pol["files"]
    root_ok = list(f["root_files"]) + list(f["root_files_extra"])
    forb = [re.compile(x) for x in f["forbidden_patterns"]]
    max_b = int(float(f["max_size_mb"]) * 1024 * 1024)
    magics = [bytes.fromhex(m) for m in f["binary_magics"]]
    exempt = f["forbidden_exempt_prefixes"]
    link_names = set(f["link_files"])
    roots = _harness_roots(pol)
    consumer = f.get("project_role", "consumer") != "harness"
    for p in files:
        ab = os.path.join(project, p)
        islink = os.path.islink(ab)
        if "/" not in p:
            if p in link_names:
                continue
            if not _match_any(p, root_ok):
                ext = os.path.splitext(p)[1].lower()
                act = "MOVE" if ext in (".html", ".pdf") else "DELETE"
                rep.add("files", "root_file_unlisted", p, "루트 파일 허용 목록에 없음", action=act)
        if _skipped(p, pol):
            continue
        base = os.path.basename(p)
        if not any(p.startswith(x) for x in exempt) and any(rx.search(base) for rx in forb):
            rep.add("files", "forbidden_file", p, "판 사본·백업·날짜 접미사 파일", action="DELETE")
        if islink:
            continue
        try:
            size = os.path.getsize(ab)
        except OSError:
            continue
        if size > max_b:
            rep.add("files", "binary_or_large", p, "%.1fMB 초과(상한 %sMB)" % (size / 1048576.0, f["max_size_mb"]),
                    action="MOVE_OUT")
        elif p in tracked and size >= 4:
            try:
                with open(ab, "rb") as fh:
                    head = fh.read(4)
            except OSError:
                continue
            if any(head.startswith(m) for m in magics):
                rep.add("files", "binary_or_large", p, "추적 중인 실행 파일(ELF·PE)", action="MOVE_OUT")
    for n in sorted(link_names):
        ab = os.path.join(project, n)
        if not os.path.lexists(ab) or not consumer:
            continue
        if not os.path.islink(ab):
            rep.add("files", "link_replaced", n, "링크여야 할 파일이 실파일로 바뀜(정본과 대조 필요)", action="REPORT")
            continue
        tgt = os.path.realpath(ab)
        if not os.path.exists(tgt):
            rep.add("files", "link_target_missing", n, "링크 대상 없음", action="REPORT")
        elif not any(_under(tgt, r) for r in roots):
            rep.add("files", "link_target_not_canonical", n, "링크 대상이 하네스 정본 경로가 아님", action="REPORT")


# ---------------------------------------------------------------- logs
def _protected(rel, pol):
    pats = pol["logs"]["protected"]
    return _match_any(os.path.basename(rel), pats) or _match_any(rel, pats)


def check_logs(project, files, tracked, pol, rep):
    lg = pol["logs"]
    allowed_ext = tuple(lg["allowed_ext"])
    reg = [r["name"] for r in lg["registry"]]
    now = time.time()
    for rel_dir, cfg in lg["dirs"].items():
        base = os.path.join(project, rel_dir)
        if cfg.get("tracked_forbidden"):
            for p in files:
                if _under(p, rel_dir) and p in tracked:
                    rep.add("logs", "log_in_project", p, "저장소 안 1회성 결과·로그(추적 중)",
                            action="REPORT_ONLY" if _protected(p, pol) else "MOVE")
            continue
        if not os.path.isdir(base):
            continue
        max_b = int(cfg.get("max_bytes", 1048576))
        ttl = cfg.get("ttl_subdirs", {})
        ttl_acc = {}
        for dp, dn, fn in os.walk(base):
            relroot = os.path.relpath(dp, base)
            top = "" if relroot == "." else relroot.split(os.sep)[0]
            if relroot == ".":
                for e in dn + fn:
                    if not (_match_any(e, reg) or _protected(e, pol)):
                        rep.add("logs", "log_orphan", rel_dir + "/" + e, "logs.registry 에 쓰는 주체가 없음", sev="warn",
                                action="REPORT")
            for n in fn:
                ab = os.path.join(dp, n)
                rel = os.path.relpath(ab, project)
                try:
                    st = os.lstat(ab)
                except OSError:
                    continue
                prot = _protected(n, pol) or _protected(os.path.relpath(ab, base), pol)
                if top in ttl:
                    age = (now - st.st_mtime) / 86400.0
                    if age > ttl[top] and not prot:
                        a = ttl_acc.setdefault(top, [0, 0])
                        a[0] += 1
                        a[1] += st.st_size
                if st.st_size > max_b:
                    rep.add("logs", "log_oversize", rel, "%.1fMB 가 상한 %.1fMB 초과" % (st.st_size / 1048576.0, max_b / 1048576.0),
                            action="REPORT_ONLY" if prot else "ROTATE")
                if relroot == "." and not n.endswith(allowed_ext) and not prot:
                    rep.add("logs", "log_nonlog", rel, "logs 폴더에 로그가 아닌 파일", sev="warn", action="MOVE")
        for sub, (cnt, tot) in sorted(ttl_acc.items()):
            rep.add("logs", "log_ttl", rel_dir + "/" + sub, "TTL %s일 초과 파일 %d개(%.1fMB)" % (ttl[sub], cnt, tot / 1048576.0),
                    sev="warn", action="DELETE")
    pats = [re.compile(x) for x in lg["canon_log_patterns"]]
    for p in files:
        if not any(_under(p, c) for c in lg["canon_dirs"]):
            continue
        if any(x in "/" + p for x in lg["canon_log_exempt"]) or "/__pycache__/" in "/" + p:
            continue
        if any(rx.search(os.path.basename(p)) for rx in pats):
            rep.add("logs", "log_in_canon", p, "정본·소스·시험 영역 안의 로그·결과 파일", action="MOVE")


def scan_secrets(project, pol, rep, extra_dirs):
    lg = pol["logs"]
    pats = [re.compile(x) for x in lg["secret_patterns"]]
    dirs = [os.path.join(project, d) for d, c in lg["dirs"].items()] + list(extra_dirs)
    for base in dirs:
        if not os.path.isdir(base):
            continue
        for dp, dn, fn in os.walk(base):
            for n in fn:
                ab = os.path.join(dp, n)
                try:
                    with open(ab, "rb") as fh:
                        data = fh.read(2 * 1024 * 1024).decode("utf-8", "replace")
                except OSError:
                    continue
                for ln, line in enumerate(data.splitlines(), 1):
                    for i, rx in enumerate(pats):
                        if rx.search(line):
                            rep.add("logs", "secret_in_log", "%s:%d" % (os.path.relpath(ab, project) if _under(ab, project) else ab, ln),
                                    "비밀 후보 패턴 #%d 일치(값은 출력하지 않음)" % i, action="REPORT")
                            break


# ---------------------------------------------------------------- config
def _hooks_sha(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None, "읽기·파싱 실패"
    return hashlib.sha256(json.dumps(d.get("hooks", {}), sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest(), ""


def check_config(project, files, tracked, pol, rep, home_settings, session_settings):
    c = pol["config"]
    for p in sorted(tracked):
        base = os.path.basename(p)
        if "/fixtures/" in "/" + p or base.endswith((".example", ".sample")):
            continue
        if _match_any(base, c["ignored_must_not_track"]) or _match_any(p, c["ignored_must_not_track"]):
            rep.add("config", "tracked_secret_config", p, "무시해야 할 설정·비밀 후보가 추적 중", action="UNTRACK")
    for d in c["bak_scan_dirs"]:
        ab = os.path.join(project, d) if d else project
        try:
            names = sorted(os.listdir(ab))
        except OSError:
            continue
        for n in names:
            if _match_any(n, c["bak_patterns"]):
                rep.add("config", "config_bak", (d + "/" if d else "") + n, "설정 판 사본(.bak·.before)", action="DELETE")
    if pol["files"].get("project_role", "consumer") != "harness":
        sp = os.path.join(project, c["settings_symlink_for_consumer"])
        if os.path.lexists(sp):
            if not os.path.islink(sp):
                rep.add("config", "settings_not_symlink", c["settings_symlink_for_consumer"],
                        "프로젝트 settings 가 정본 symlink 가 아님(L-752)", action="REPORT")
            elif not any(_under(os.path.realpath(sp), r) for r in _harness_roots(pol)):
                rep.add("config", "settings_not_symlink", c["settings_symlink_for_consumer"], "settings symlink 대상이 정본이 아님",
                        action="REPORT")
    for a, b in c["duplicates"]:
        if os.path.exists(os.path.join(project, a)) and os.path.exists(os.path.join(project, b)):
            rep.add("config", "config_duplicate", b, "같은 역할 파일이 2벌(%s)" % a, sev="warn", action="REPORT")
    for m in c["state_misplaced"]:
        if os.path.exists(os.path.join(project, m)):
            rep.add("config", "state_in_config", m, "실행 산출 상태가 저장소 .claude 직속에 있음", sev="warn", action="MOVE")
    if c.get("hooks_hash_compare"):
        ref = os.path.join(project, ".claude", "settings.json")
        if os.path.isfile(ref):
            ref_sha, _ = _hooks_sha(ref)
            for label, sp in (("홈", home_settings), ("세션", session_settings)):
                if not sp or not os.path.isfile(sp):
                    continue
                sha, err = _hooks_sha(sp)
                if sha is None or sha != ref_sha:
                    rep.add("config", "settings_hooks_drift", sp, "%s settings hooks 블록이 정본과 다름 %s" % (label, err), sev="warn",
                            action="REPORT")


# ---------------------------------------------------------------- 후처리
def apply_grandfather(items, pol):
    today = datetime.date.today().isoformat()
    gf = pol["dirs"].get("grandfathered", [])
    for v in items:
        if v["sev"] != "error":
            continue
        for g in gf:
            if _under(v["path"].split(":")[0], g["path"]) and str(g.get("until", "9999")) >= today:
                v["sev"] = "grand"
                v["msg"] += " (grandfathered %s: %s)" % (g.get("until", ""), g.get("reason", ""))
                break


def _refs(project, path, budget):
    name = os.path.basename(path)
    if len(name) < 3 or time.time() > budget:
        return "?"
    try:
        r = _git(project, "grep", "-I", "-l", "-F", "--", name, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return "?"
    lines = [x for x in r.stdout.decode("utf-8", "replace").splitlines() if x and x != path]
    return str(len(lines))


def plan_migration(project, items, git_ok):
    month = datetime.date.today().strftime("%Y-%m")
    rows = []
    budget = time.time() + 40
    for v in items:
        a = v["action"]
        if not a or a == "REPORT":
            continue
        base = os.path.basename(v["path"].split(":")[0])
        if a == "MOVE":
            dst = ".claude/archive/test/%s/%s" % (month, base) if v["cat"] == "logs" else \
                  ("ref/ (색인 후 원본은 REF_STORE)" if v["rule"] == "root_file_unlisted" else "세션 폴더")
        elif a == "MOVE_OUT":
            dst = "(저장소 밖, 사용자 지정 위치)"
        elif a == "UNTRACK":
            dst = "git rm --cached"
        elif a == "ROTATE":
            dst = v["path"] + ".1"
        elif a == "DECLARE":
            dst = ".claude/layout_policy.json 선언 또는 이동"
        else:
            dst = "-"
        refs = _refs(project, v["path"], budget) if git_ok and a in ("DELETE", "MOVE", "MOVE_OUT", "UNTRACK") else "-"
        rows.append((a, v["path"], dst, v["rule"] + ": " + v["msg"], refs))
    rows.sort(key=lambda r: (r[0], r[1]))
    out = ["# layout_audit --plan-migration project=%s date=%s (dry-run — 실이행 없음, 삭제·이동은 사용자 승인 뒤 따로)" %
           (project, datetime.date.today().isoformat()),
           "action\tsrc\tdst\treason\trefs"]
    out += ["\t".join(r) for r in rows]
    return out


# ---------------------------------------------------------------- 진입
def run(args):
    project = os.path.realpath(args.project)
    if not os.path.isdir(project):
        raise AuditError("프로젝트 폴더가 아니다 " + args.project)
    pol = load_policy(project, args.default_only)
    secs = [s for s in SECTIONS if getattr(args, s)] or list(SECTIONS)
    files, tracked, git_ok = list_files(project)
    rep = Report()
    if "dirs" in secs:
        check_dirs(project, files, pol, rep)
    if "files" in secs:
        check_files(project, files, tracked, pol, rep)
    if "logs" in secs:
        check_logs(project, files, tracked, pol, rep)
    if "config" in secs:
        check_config(project, files, tracked, pol, rep, args.home_settings, args.session_settings)
    if args.scan_secrets:
        scan_secrets(project, pol, rep, args.scan_dir or [])
    items = rep.items
    apply_grandfather(items, pol)

    bl_path = args.baseline if args.baseline else _bp(project, "layout_baseline.json")  # [BP] .harness 우선·.claude 폴백
    if args.baseline is not None:
        keys = sorted(set(key_of(v) for v in items))
        os.makedirs(os.path.dirname(bl_path), exist_ok=True)
        with open(bl_path, "w", encoding="utf-8") as f:
            json.dump({"schema": "layout-baseline/1", "created": datetime.date.today().isoformat(), "keys": keys},
                      f, ensure_ascii=False, indent=1)
            f.write("\n")
        print("baseline 동결 %d건 -> %s" % (len(keys), bl_path))
        return 0
    frozen = set()
    if not args.no_baseline and not args.default_only and os.path.isfile(bl_path):
        frozen = set(_load_json(bl_path).get("keys", []))
    live = []
    nfrozen = 0
    for v in items:
        if key_of(v) in frozen:
            nfrozen += 1
        else:
            live.append(v)

    if args.plan_migration:
        lines = plan_migration(project, items, git_ok)
        text = "\n".join(lines) + "\n"
        sys.stdout.write(text)
        if args.out:
            os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text)
        return 0

    tag = {"error": "E", "warn": "W", "grand": "G"}
    for v in sorted(live, key=lambda x: (x["cat"], x["rule"], x["path"])):
        print("[%s] %s/%s %s — %s" % (tag[v["sev"]], v["cat"], v["rule"], v["path"], v["msg"]))
    ne = sum(1 for v in live if v["sev"] == "error")
    nw = sum(1 for v in live if v["sev"] == "warn")
    ng = sum(1 for v in live if v["sev"] == "grand")
    bad = ne + ((nw + ng) if args.strict else 0)
    rc = 1 if bad else 0
    print("layout_audit: sections=%s errors=%d warns=%d grandfathered=%d frozen=%d strict=%s rc=%d" %
          (",".join(secs), ne, nw, ng, nfrozen, "on" if args.strict else "off", rc))
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser(description="폴더·파일·로그·설정 배치 감사")
    ap.add_argument("--project", required=True)
    for s in SECTIONS:
        ap.add_argument("--" + s, action="store_true")
    ap.add_argument("--check-config", dest="config", action="store_true", help="--config 와 같다(홈·세션 settings 해시 대조 포함)")
    ap.add_argument("--scan-secrets", action="store_true")
    ap.add_argument("--scan-dir", action="append", help="--scan-secrets 가 더 볼 폴더(예: 세션 logs)")
    ap.add_argument("--plan-migration", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--baseline", nargs="?", const="", default=None)
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("--default-only", action="store_true", help="프로젝트 선언·baseline 을 무시하고 기본 정책만 쓴다")
    ap.add_argument("--strict", action="store_true")
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    home = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    ap.add_argument("--home-settings", default=home)
    ap.add_argument("--session-settings", default=os.path.join(cfg, "settings.json") if cfg else None)
    args = ap.parse_args(argv)
    try:
        return run(args)
    except AuditError as e:
        print("layout_audit 실행 실패: %s" % e, file=sys.stderr)
        return 2
    except Exception as e:  # 예상 밖 오류도 rc=2 로 구분한다
        print("layout_audit 실행 실패: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
