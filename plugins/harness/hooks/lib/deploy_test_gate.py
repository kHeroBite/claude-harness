#!/usr/bin/env python3
# 배포 시험 게이트 판정 코어 — 설정(HEAD blob)·이번 사이클 변경 경로·QA 마커·probe 재계산으로 DONE·FINISH 전이 통과 여부를 정한다
#
# 부명령
#   plan  --project <루트> --session-dir <SD> --tier <분류> [--value DONE|FINISH]
#         stdout JSON 1줄 {decision: pass|block|pending, reason, next, probes:[{id,status}], log}, rc 는 항상 0.
#         설정이 없는 프로젝트(작업 트리·HEAD 어디에도 .claude/deploy_test_gate.json 없음)·git 저장소 아님은 무로그 pass.
#         설정이 있으면 판정 로그를 <SD>/logs/deploy_test_gate.log 에 1줄 남긴다.
#   probe --project <루트> --session-dir <SD> --probe <id> [--run-key <키>]
#         설정 HEAD 판의 probe 명령을 저장소 루트에서 argv 로 실행하고 마지막 DTG-RESULT 줄을 판정한다.
#         결과는 <SD>/logs/gas_cache/dtg-<키>.res 에 남긴다. rc 0=통과 1=실패 3=판정불가, 사유는 stdout.
#
# 판정 원칙
#   - 에이전트가 쓴 증거 파일은 입력으로 쓰지 않는다. probe 는 hook 이 직접 다시 실행한다(선언은 검증을 이길 수 없다, L-467).
#   - 설정은 작업 트리가 아니라 git HEAD blob 을 읽는다. 작업 트리가 HEAD 와 다르거나 사이클 중 커밋이 설정을 바꿨으면 차단한다.
#   - 이번 사이클 변경 = git status(삭제 또는 ctime·mtime ≥ pst) ∪ 사이클 중 커밋(reflog 기준 커밋..HEAD) ∪ 세션 file_ledger(ts ≥ pst).
#     reflog 시각은 GIT_COMMITTER_DATE 로 위조된다(2026-11-18 실측). 그래서 파일 순서 시각 역행과
#     "pst 이전으로 표시됐는데 커밋 객체 파일 ctime 이 pst 이후" 를 위조로 보고 차단한다. 기준을 못 찾으면 차단한다.
#   - 면제는 사용자가 직접 입력한 /odtgwaiver 로 UserPromptSubmit hook 이 쓴 <SD>/deploy_test_waiver 만 인정한다.
#   - 판정불가·진행 중은 통과가 아니다. 설정이 있는 프로젝트의 내부 오류는 차단이다(fail-closed).
#   - 정규식은 log_line 한 줄(개행 금지, 500자 이내)에 re.search 로 적용한다. 개행을 거부하므로 끝 개행 통과 문제가 없다.
#   - probe 실행 환경은 PATH 를 시스템 폴더로 고정하고 허용 목록 변수만 넘긴다(인터프리터·도구 가로채기 방지).
#
# 캐시: <SD>/logs/gas_cache/ 는 F-GAS-CACHE(PreToolUse_gas_cache_guard.sh)가 에이전트 쓰기를 막는 폴더다.
#   키 = sha256(대화ID·pst·저장소 경로·설정 blob·probe 정의·스크립트 blob·대상 변경 요약) 앞 32자.
#   통과 기록은 24시간 재사용한다. 비통과 기록은 한 번 보고한 뒤 지워 다음 시도에서 다시 실행한다.
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time

SCHEMA = "deploy-test-gate/1"
CFG_REL = ".claude/deploy_test_gate.json"
GIT_T = 10
CACHE_TTL = 86400
RUN_GRACE = 30
SYS_PATH = ["/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"]
INTERPS = ("bash", "python3", "pwsh")
KINDS = ("server_deploy", "client_connect")
ENV_KEEP = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SSH_AUTH_SOCK", "TERM")
ID_RE = re.compile(r"[A-Za-z0-9_.-]+")
TIER_RE = re.compile(r"O[0-5]")
MD5_RE = re.compile(r"[0-9a-fA-F]{32}")
SHA1_RE = re.compile(r"[0-9a-f]{40}")
DIGITS = re.compile(r"[0-9]+")
NEXT_DEPLOY = "개발·QA 서버에 배포하고 probe 가 통과하게 한 뒤 같은 전이를 다시 시도한다(면제는 사용자가 /odtgwaiver <사유> 를 직접 입력해야 한다)"
NEXT_FIX_CFG = "설정 파일을 고쳐 커밋하거나 사용자에게 /odtgwaiver <사유> 직접 입력을 요청한다"
NEXT_RETRY = "통과 아님 — 잠시 뒤 같은 전이를 다시 시도한다"


class Gate(Exception):
    def __init__(self, decision, reason, nxt="", probes=None, log=""):
        Exception.__init__(self, reason)
        self.d = {"decision": decision, "reason": reason, "next": nxt,
                  "probes": probes or [], "log": log or reason}


def _now():
    return int(time.time())


def _read(path, limit=1 << 20):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def _git_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(root, args, timeout=GIT_T):
    try:
        return subprocess.run(["git", "-C", root, "-c", "core.quotepath=off"] + args,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, env=_git_env())
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_ok(root, args, what, timeout=GIT_T):
    p = _git(root, args, timeout)
    if p is None or p.returncode != 0:
        raise Gate("block", "변경 범위 판정 실패(git %s) — 판정불가는 통과가 아니다" % what, NEXT_RETRY)
    return p.stdout


def _toplevel(project):
    p = _git(project, ["rev-parse", "--show-toplevel"], 3)
    if p is None or p.returncode != 0:
        return None
    t = p.stdout.decode("utf-8", "surrogateescape").strip()
    return os.path.realpath(t) if t else None


def _head_has_cfg(top):
    p = _git(top, ["cat-file", "-e", "HEAD:" + CFG_REL], 3)
    return p is not None and p.returncode == 0


def _int_file(path):
    t = _read(path, 4096)
    if t is None:
        return None
    t = t.strip()
    return int(t) if DIGITS.fullmatch(t) else None


def _conv(sd):
    t = _read(os.path.join(sd, "conv_id"), 4096)
    t = (t or "").strip()
    return t or None


# ── 설정 검증 ──────────────────────────────────────────────────────────
def _bad(msg):
    raise Gate("block", "설정 형식 오류(%s): %s" % (CFG_REL, msg), NEXT_FIX_CFG)


def _is_int(v):
    return type(v) is int


def _rel_ok(p):
    if not isinstance(p, str) or not p or p.startswith("/") or p.startswith("-") or "\\" in p or "\0" in p:
        return False
    return ".." not in p.split("/")


def _glob_ok(p):
    return _rel_ok(p)


def _glob_re(pat):
    out, i, n = [], 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            if pat[i:i + 2] == "**":
                if pat[i + 2:i + 3] == "/":
                    out.append("(?:[^/]*/)*")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out))


def _validate(c):
    if not isinstance(c, dict):
        _bad("최상위가 객체가 아님")
    top_keys = {"schema", "enabled", "applies_tiers", "doc", "rules", "probes", "qa_marker", "waiver"}
    for k in c:
        if k not in top_keys and not str(k).startswith("_"):
            _bad("모르는 필드 " + str(k))
    if c.get("schema") != SCHEMA:
        _bad("schema 는 %s 이어야 함" % SCHEMA)
    if "enabled" in c and not isinstance(c["enabled"], bool):
        _bad("enabled 는 bool")
    if "applies_tiers" in c:
        t = c["applies_tiers"]
        if not isinstance(t, list) or not all(isinstance(x, str) and TIER_RE.fullmatch(x) for x in t):
            _bad("applies_tiers 는 O0~O5 문자열 배열")
    if "doc" in c and not isinstance(c["doc"], str):
        _bad("doc 는 문자열")
    probes = c.get("probes")
    if not isinstance(probes, dict) or not probes:
        _bad("probes 는 1개 이상인 객체")
    pkeys = {"kind", "command", "scripts", "timeout_sec", "log_regex"}
    for pid, p in probes.items():
        if not ID_RE.fullmatch(pid):
            _bad("probe id 형식 " + pid)
        if not isinstance(p, dict):
            _bad("probes.%s 는 객체" % pid)
        for k in p:
            if k not in pkeys and not str(k).startswith("_"):
                _bad("probes.%s 모르는 필드 %s" % (pid, k))
        if p.get("kind") not in KINDS:
            _bad("probes.%s.kind 는 %s" % (pid, "|".join(KINDS)))
        cmd = p.get("command")
        if not isinstance(cmd, list) or len(cmd) < 2 or not all(isinstance(x, str) for x in cmd):
            _bad("probes.%s.command 는 문자열 2개 이상 배열(argv)" % pid)
        if cmd[0] not in INTERPS:
            _bad("probes.%s.command[0] 는 %s 중 하나" % (pid, "·".join(INTERPS)))
        if not _rel_ok(cmd[1]):
            _bad("probes.%s.command[1] 는 저장소 상대경로 스크립트" % pid)
        sc = p.get("scripts")
        if not isinstance(sc, list) or not sc or not all(_rel_ok(x) for x in sc):
            _bad("probes.%s.scripts 는 저장소 상대경로 1개 이상 배열" % pid)
        if cmd[1] not in sc:
            _bad("probes.%s.command[1] 이 scripts 에 없음" % pid)
        if "timeout_sec" in p and not (_is_int(p["timeout_sec"]) and 6 <= p["timeout_sec"] <= 600):
            _bad("probes.%s.timeout_sec 는 6~600 정수" % pid)
        lr = p.get("log_regex")
        if not isinstance(lr, str) or not lr:
            _bad("probes.%s.log_regex 는 비어 있지 않은 문자열" % pid)
        try:
            re.compile(lr)
        except re.error as e:
            _bad("probes.%s.log_regex 컴파일 실패(%s)" % (pid, e))
    rules = c.get("rules")
    if not isinstance(rules, list) or not rules:
        _bad("rules 는 1개 이상인 배열")
    rkeys = {"id", "paths", "exclude", "require", "qa_required"}
    for i, r in enumerate(rules):
        if not isinstance(r, dict):
            _bad("rules[%d] 는 객체" % i)
        for k in r:
            if k not in rkeys and not str(k).startswith("_"):
                _bad("rules[%d] 모르는 필드 %s" % (i, k))
        if not isinstance(r.get("id"), str) or not ID_RE.fullmatch(r["id"]):
            _bad("rules[%d].id 형식" % i)
        ps = r.get("paths")
        if not isinstance(ps, list) or not ps or not all(_glob_ok(x) for x in ps):
            _bad("rules[%d].paths 는 상대 glob 1개 이상 배열" % i)
        ex = r.get("exclude", [])
        if not isinstance(ex, list) or not all(_glob_ok(x) for x in ex):
            _bad("rules[%d].exclude 는 상대 glob 배열" % i)
        rq = r.get("require")
        if not isinstance(rq, list) or not rq or not all(isinstance(x, str) and x in probes for x in rq):
            _bad("rules[%d].require 는 probes 에 있는 id 1개 이상 배열" % i)
        if "qa_required" in r and not isinstance(r["qa_required"], bool):
            _bad("rules[%d].qa_required 는 bool" % i)
    qm = c.get("qa_marker", {})
    if not isinstance(qm, dict):
        _bad("qa_marker 는 객체")
    if "path" in qm and not _rel_ok(qm["path"]):
        _bad("qa_marker.path 는 세션 상대경로(.. 금지)")
    if "block_kinds" in qm:
        bk = qm["block_kinds"]
        if not isinstance(bk, list) or not all(isinstance(x, str) and re.fullmatch(r"[A-Z_]+", x) for x in bk):
            _bad("qa_marker.block_kinds 는 대문자 문자열 배열")
    wv = c.get("waiver", {})
    if not isinstance(wv, dict):
        _bad("waiver 는 객체")
    if "min_reason_len" in wv and not (_is_int(wv["min_reason_len"]) and 1 <= wv["min_reason_len"] <= 1000):
        _bad("waiver.min_reason_len 는 1~1000 정수")
    return c


def _parse_cfg(raw):
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        return json.loads(raw.decode("utf-8").replace("\r\n", "\n"))
    except (UnicodeDecodeError, ValueError) as e:
        _bad("JSON 파싱 실패(%s)" % type(e).__name__)


def _min_reason(c):
    try:
        v = c.get("waiver", {}).get("min_reason_len", 10)
        return v if _is_int(v) and 1 <= v <= 1000 else 10
    except AttributeError:
        return 10


# ── 면제 ───────────────────────────────────────────────────────────────
def _waiver(sd, conv, pst, minlen):
    t = _read(os.path.join(sd, "deploy_test_waiver"), 65536)
    if not t or conv is None or pst is None:
        return None
    f = t.split("\n", 1)[0].rstrip("\r").split("\t", 3)
    if len(f) != 4 or not DIGITS.fullmatch(f[0]) or not DIGITS.fullmatch(f[2]):
        return None
    if f[1] != conv or int(f[2]) != pst or int(f[0]) < pst:
        return None
    rs = f[3].strip()
    return rs if len(rs) >= minlen else None


# ── 사이클 기준 커밋 ────────────────────────────────────────────────────
def _reflog(root):
    gp = _git(root, ["rev-parse", "--git-path", "logs/HEAD"], 3)
    if gp is None or gp.returncode != 0:
        return None
    path = gp.stdout.decode("utf-8", "surrogateescape").strip()
    if not os.path.isabs(path):
        path = os.path.join(root, path)
    t = _read(path, 64 << 20)
    if t is None:
        return []
    ents = []
    for ln in t.split("\n"):
        if not ln.strip():
            continue
        head = ln.split("\t", 1)[0]
        m = re.fullmatch(r"([0-9a-f]{40}) ([0-9a-f]{40}) .*? ([0-9]+) [+-][0-9]{4}", head)
        if not m:
            raise Gate("block", "reflog 형식 오류(%s) — 기준 커밋 판정 불가" % root, NEXT_RETRY)
        ents.append((m.group(1), m.group(2), int(m.group(3))))
    return ents


def _objects_dir(root):
    gp = _git(root, ["rev-parse", "--git-path", "objects"], 3)
    if gp is None or gp.returncode != 0:
        return None
    p = gp.stdout.decode("utf-8", "surrogateescape").strip()
    return p if os.path.isabs(p) else os.path.join(root, p)


def _obj_ctime(od, sha):
    # loose 객체 파일의 ctime(없으면 pack 안에 있다는 뜻 — None)
    if od is None:
        return None
    try:
        return os.lstat(os.path.join(od, sha[:2], sha[2:])).st_ctime
    except OSError:
        return None


def _cycle_base(root, pst):
    # 반환 (base, head) — 사이클 중 HEAD 이동이 없으면 base == head. 판정 불가면 Gate(block).
    ents = _reflog(root)
    if ents is None:
        raise Gate("block", "reflog 위치를 읽지 못함(%s) — 기준 커밋 판정 불가" % root, NEXT_RETRY)
    hp = _git(root, ["rev-parse", "HEAD"], 3)
    if hp is None or hp.returncode != 0:
        raise Gate("block", "HEAD 판독 실패(%s)" % root, NEXT_RETRY)
    head = hp.stdout.decode().strip()
    if not ents:
        raise Gate("block", "reflog 가 비어 있어 사이클 시작 커밋을 찾지 못함(%s) — 판정불가는 통과가 아니다" % root, NEXT_RETRY)
    prev = 0
    for _o, _n, ts in ents:
        if ts < prev:
            raise Gate("block", "reflog 시각 역행(%s) — 시각 위장 의심, 사용자 면제 필요" % root, NEXT_FIX_CFG)
        prev = ts
    if ents[-1][2] < pst:
        return ents[-1][1], head
    base = None
    for o, n, ts in ents:
        if ts < pst:
            base = n
        else:
            if base is None:
                base = o if o != "0" * 40 else None
            break
    if base is None:
        raise Gate("block", "사이클 시작 이전 reflog 항목이 없음(%s, 사이클 중 생성된 worktree·저장소) — 기준 커밋 판정 불가" % root, NEXT_FIX_CFG)
    # pst 이전으로 표시된 마지막 몇 항목의 새 커밋이 실제로는 사이클 중 만들어졌는지(loose 객체 ctime) 본다
    pre = [e for e in ents if e[2] < pst][-20:]
    od = _objects_dir(root)
    for _o, n, _ts in pre:
        ct = _obj_ctime(od, n)
        if ct is not None and ct >= pst:
            raise Gate("block", "pst 이전 시각으로 표시된 커밋 %s 의 객체가 사이클 중 생성됨(%s) — 시각 위장 의심, 사용자 면제 필요" % (n[:12], root), NEXT_FIX_CFG)
    return base, head


def _commit_paths(root, base, head):
    if base == head:
        return set()
    out = _git_ok(root, ["diff", "--name-only", "-z", "--no-renames", base, head], "diff")
    return {x.decode("utf-8", "surrogateescape") for x in out.split(b"\0") if x}


def _status_paths(root, pst):
    out = _git_ok(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"], "status")
    res, ns = set(), pst * 1000000000
    for ent in out.split(b"\0"):
        if len(ent) < 4:
            continue
        xy, rel = ent[:2], ent[3:].decode("utf-8", "surrogateescape")
        if b"D" in xy:
            res.add(rel)
            continue
        try:
            st = os.lstat(os.path.join(root, rel))
        except OSError:
            res.add(rel)
            continue
        if max(st.st_mtime_ns, st.st_ctime_ns) >= ns:
            res.add(rel)
    return res


def _roots(top, sd):
    roots = [top]
    try:
        with open(os.path.join(sd, "worktrees.json"), encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError):
        j = {}
    if isinstance(j, dict):
        for v in j.values():
            if not isinstance(v, dict):
                continue
            w, m = v.get("worktree"), v.get("main_root")
            if isinstance(w, str) and isinstance(m, str) and os.path.realpath(m) == top:
                w = os.path.realpath(w)
                if w not in roots and os.path.isdir(w):
                    roots.append(w)
    return roots


def _ledger_paths(sd, roots, pst):
    res = set()
    for name in ("ledger.1.jsonl", "ledger.jsonl"):
        t = _read(os.path.join(sd, "file_ledger", name), 16 << 20)
        if not t:
            continue
        for ln in t.split("\n"):
            ln = ln.strip()
            if not ln:
                continue
            try:
                e = json.loads(ln)
                ts = float(e.get("ts"))
                p = e.get("path")
            except (ValueError, TypeError, AttributeError):
                continue
            if not isinstance(p, str) or ts < pst:
                continue
            p = os.path.normpath(p)
            for r in roots:
                if p.startswith(r + "/"):
                    res.add((r, p[len(r) + 1:]))
    return res


def _changes(top, sd, pst):
    # 반환: (변경 (root, rel) 집합, top 의 사이클 커밋 경로 집합)
    pairs, top_commits = set(), set()
    roots = _roots(top, sd)
    for r in roots:
        base, head = _cycle_base(r, pst)
        cp = _commit_paths(r, base, head)
        if r == top:
            top_commits = cp
        for x in cp:
            pairs.add((r, x))
        for x in _status_paths(r, pst):
            pairs.add((r, x))
    pairs |= _ledger_paths(sd, roots, pst)
    return pairs, top_commits


# ── 대상 판정 ──────────────────────────────────────────────────────────
def _match(cfg, pairs):
    matched, probes, qa = set(), [], False
    for r in cfg["rules"]:
        inc = [_glob_re(p) for p in r["paths"]]
        exc = [_glob_re(p) for p in r.get("exclude", [])]
        hit = False
        for root, rel in pairs:
            if any(g.fullmatch(rel) for g in inc) and not any(g.fullmatch(rel) for g in exc):
                matched.add((root, rel))
                hit = True
        if hit:
            for p in r["require"]:
                if p not in probes:
                    probes.append(p)
            if r.get("qa_required", True):
                qa = True
    return matched, probes, qa


def _qa_kind(sd, cfg, pst):
    qm = cfg.get("qa_marker", {})
    p = os.path.join(sd, qm.get("path", "evidence/qa_test_done"))
    try:
        st = os.stat(p)
    except OSError:
        return "NOT_RUN", "QA 마커 없음"
    first = ((_read(p, 8192) or "").split("\n", 1)[0]).strip()
    if not first:
        return "NOT_RUN", "QA 마커가 비어 있음"
    if max(st.st_mtime, st.st_ctime) < pst:
        return "NOT_RUN", "QA 마커가 이전 사이클 것"
    tok = first.split()[0].upper()
    if tok not in ("PASS", "PARTIAL", "SKIPPED", "FAIL", "NOT_RUN"):
        return "NOT_RUN", "QA 마커 첫 줄 형식 오류"
    return tok, "QA 마커 " + tok


def _summary(matched):
    acc = []
    for root, rel in sorted(matched):
        fp = os.path.join(root, rel)
        try:
            st = os.lstat(fp)
        except OSError:
            acc.append("%s\t%s\tdeleted" % (root, rel))
            continue
        if not os.path.isfile(fp) or st.st_size > (64 << 20):
            acc.append("%s\t%s\t%d:%d" % (root, rel, st.st_size, st.st_mtime_ns))
            continue
        h = hashlib.sha256()
        try:
            with open(fp, "rb") as f:
                for b in iter(lambda: f.read(1 << 20), b""):
                    h.update(b)
            acc.append("%s\t%s\t%s" % (root, rel, h.hexdigest()))
        except OSError:
            acc.append("%s\t%s\tunreadable" % (root, rel))
    return hashlib.sha256("\n".join(acc).encode("utf-8", "surrogateescape")).hexdigest()


def _scripts(top, pdef, pairs):
    # 반환: (blob sha 목록, 실패 사유 또는 None)
    sc = pdef["scripts"]
    p = _git(top, ["ls-tree", "-z", "HEAD", "--"] + sc)
    if p is None or p.returncode != 0:
        return None, "probe 스크립트 판독 실패(git ls-tree)"
    tracked = {}
    for ent in p.stdout.split(b"\0"):
        if b"\t" not in ent:
            continue
        meta, path = ent.split(b"\t", 1)
        parts = meta.split()
        if len(parts) == 3 and parts[1] == b"blob":
            tracked[path.decode("utf-8", "surrogateescape")] = parts[2].decode()
    shas = []
    for s in sc:
        if s not in tracked:
            return None, "probe 스크립트 %s 가 git 추적 파일이 아님(HEAD 에 없음)" % s
        fp = os.path.join(top, s)
        if not os.path.isfile(fp) or os.path.islink(fp):
            return None, "probe 스크립트 %s 가 작업 트리에 일반 파일로 없음" % s
        hp = _git(top, ["hash-object", "--", s])
        if hp is None or hp.returncode != 0:
            return None, "probe 스크립트 %s 해시 실패" % s
        if hp.stdout.decode().strip() != tracked[s]:
            return None, "probe 스크립트 %s 가 HEAD 와 다름(수정됨)" % s
        if any(rel == s for _r, rel in pairs):
            return None, "probe 스크립트 %s 가 이번 사이클에 바뀜" % s
        shas.append(tracked[s])
    return shas, None


def _key(ctx, pid, shas):
    pdef = ctx["cfg"]["probes"][pid]
    blob = json.dumps(["dtg-v1", ctx["top"], ctx["conv"] or "", ctx["pst"], ctx["cfg_sha"], pid,
                       json.dumps(pdef, sort_keys=True, ensure_ascii=False), shas, ctx["summary"]],
                      ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8", "surrogateescape")).hexdigest()[:32]


# ── 공통 분석 ──────────────────────────────────────────────────────────
def _analyze(project, sd, st):
    if not project or not os.path.isdir(project):
        return None
    top = _toplevel(project)
    if top is None:
        return None
    head_has = _head_has_cfg(top)
    wt = os.path.join(top, CFG_REL)
    wt_has = os.path.lexists(wt)
    if not head_has and not wt_has:
        return {"top": top, "none": True}
    st["cfg_found"] = True
    if not sd or not os.path.isdir(sd):
        raise Gate("block", "세션 폴더가 없음 — 판정불가", NEXT_RETRY)
    pst = _int_file(os.path.join(sd, "pipeline_start_time"))
    if pst is None:
        raise Gate("block", "파이프라인 시작 시각을 읽지 못함 — 판정불가는 통과가 아니다", NEXT_RETRY)
    conv = _conv(sd)
    ctx = {"top": top, "pst": pst, "conv": conv, "sd": sd}
    raw = None
    if head_has:
        p = _git(top, ["cat-file", "blob", "HEAD:" + CFG_REL])
        if p is None or p.returncode != 0:
            raise Gate("block", "설정 HEAD 판을 읽지 못함", NEXT_RETRY)
        raw = p.stdout
    lenient = {}
    if raw is not None:
        try:
            lenient = json.loads(raw.lstrip(b"\xef\xbb\xbf").decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            lenient = {}
    ctx["waiver"] = _waiver(sd, conv, pst, _min_reason(lenient if isinstance(lenient, dict) else {}))
    ctx["head_has"], ctx["wt_has"], ctx["raw"] = head_has, wt_has, raw
    return ctx


def _integrity(ctx):
    top = ctx["top"]
    if not ctx["head_has"]:
        raise Gate("block", "설정이 작업 트리에만 있고 커밋되지 않음(%s) — 설정은 HEAD 판만 인정" % CFG_REL, NEXT_FIX_CFG)
    sp = _git(top, ["rev-parse", "HEAD:" + CFG_REL], 3)
    if sp is None or sp.returncode != 0:
        raise Gate("block", "설정 blob 판독 실패", NEXT_RETRY)
    ctx["cfg_sha"] = sp.stdout.decode().strip()
    if ctx["wt_has"]:
        hp = _git(top, ["hash-object", "--", CFG_REL], 3)
        if hp is None or hp.returncode != 0 or hp.stdout.decode().strip() != ctx["cfg_sha"]:
            raise Gate("block", "작업 트리 설정(%s)이 HEAD 와 다름 — 설정 변경은 사용자 면제가 필요" % CFG_REL, NEXT_FIX_CFG)
    ctx["cfg"] = _validate(_parse_cfg(ctx["raw"]))


def _deleted_cfg_check(top, sd):
    # 설정이 없는 프로젝트: 사이클 중 커밋으로 설정을 지웠는지만 본다(판정 불가면 무변경 통과)
    pst = _int_file(os.path.join(sd, "pipeline_start_time")) if sd else None
    if pst is None:
        return
    try:
        base, head = _cycle_base(top, pst)
    except Gate:
        return
    if base == head:
        return
    p = _git(top, ["cat-file", "-e", base + ":" + CFG_REL], 3)
    if p is not None and p.returncode == 0:
        raise Gate("block", "사이클 중 커밋으로 설정(%s)이 지워짐 — 사용자 면제가 필요" % CFG_REL, NEXT_FIX_CFG)


# ── plan ───────────────────────────────────────────────────────────────
def _cache_dir(sd):
    return os.path.join(sd, "logs", "gas_cache")


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _write_atomic(path, text):
    tmp = "%s.tmp%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _launch(ctx, pid, key):
    cd = _cache_dir(ctx["sd"])
    os.makedirs(cd, exist_ok=True)
    lf = open(os.path.join(cd, "dtg-%s.log" % key), "wb")
    try:
        p = subprocess.Popen([sys.executable, "-B", os.path.abspath(__file__), "probe",
                              "--project", ctx["top"], "--session-dir", ctx["sd"], "--probe", pid,
                              "--run-key", key],
                             stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
                             start_new_session=True, close_fds=True, env=_git_env())
    finally:
        lf.close()
    run = os.path.join(cd, "dtg-%s.run" % key)
    _write_atomic(run, "%d %d\n" % (p.pid, _now()))
    if os.path.exists(os.path.join(cd, "dtg-%s.res" % key)):
        try:
            os.unlink(run)
        except OSError:
            pass


def _probe_state(ctx, pid, key):
    # 반환 (status, 사유) — status: pass|fail|undet|running|pending
    cd = _cache_dir(ctx["sd"])
    res = os.path.join(cd, "dtg-%s.res" % key)
    t = _read(res, 65536)
    if t is not None:
        try:
            j = json.loads(t)
            rc, ep, why = j.get("rc"), j.get("epoch"), str(j.get("reason", ""))[:400]
        except (ValueError, AttributeError):
            rc, ep, why = None, None, ""
        fresh = _is_int(ep) and 0 <= _now() - ep <= CACHE_TTL
        if rc == 0 and fresh:
            return "pass", "probe 통과(기록)"
        try:
            os.unlink(res)
        except OSError:
            pass
        if rc == 1 and fresh:
            return "fail", why or "probe 실패"
        if rc == 3 and fresh:
            return "undet", why or "probe 판정불가"
    tmo = ctx["cfg"]["probes"][pid].get("timeout_sec", 120)
    run = os.path.join(cd, "dtg-%s.run" % key)
    rt = _read(run, 256)
    if rt:
        f = rt.split()
        if len(f) == 2 and DIGITS.fullmatch(f[0]) and DIGITS.fullmatch(f[1]):
            if _alive(int(f[0])) and _now() - int(f[1]) <= tmo + RUN_GRACE:
                return "running", "probe 실행 중(제한 %d초)" % tmo
    _launch(ctx, pid, key)
    return "pending", "probe 를 백그라운드로 시작함(제한 %d초)" % tmo


def _plan(o, st):
    project, sd = o.get("project"), o.get("session-dir")
    tier = (o.get("tier") or "").strip().upper()
    ctx = _analyze(project, sd, st)
    if ctx is None:
        return {"decision": "pass", "reason": "git 저장소가 아니거나 프로젝트 없음 — 게이트 무동작", "next": "", "probes": [], "log": ""}
    if ctx.get("none"):
        _deleted_cfg_check(ctx["top"], sd)
        return {"decision": "pass", "reason": "배포 시험 설정 없음 — 게이트 무동작", "next": "", "probes": [], "log": ""}
    if ctx["waiver"]:
        return {"decision": "pass", "reason": "사용자 면제(/odtgwaiver)로 통과: " + ctx["waiver"], "next": "",
                "probes": [], "log": "waiver reason=" + ctx["waiver"]}
    _integrity(ctx)
    cfg = ctx["cfg"]
    doc = (" (문서: %s)" % cfg["doc"]) if cfg.get("doc") else ""
    # 사이클 중 설정 변경 검사는 enabled·분류 판정보다 먼저 한다(커밋으로 enabled=false 를 만드는 우회 차단)
    pairs, top_commits = _changes(ctx["top"], sd, ctx["pst"])
    if CFG_REL in top_commits:
        raise Gate("block", "사이클 중 커밋이 설정(%s)을 바꿈 — 설정 변경은 사용자 면제가 필요" % CFG_REL, NEXT_FIX_CFG)
    if cfg.get("enabled", True) is False:
        return {"decision": "pass", "reason": "설정 enabled=false — 게이트 무동작", "next": "", "probes": [], "log": "disabled"}
    tiers = cfg.get("applies_tiers", ["O1", "O2", "O3", "O4", "O5"])
    if TIER_RE.fullmatch(tier) and tier not in tiers:
        return {"decision": "pass", "reason": "분류 %s 는 적용 대상 아님" % tier, "next": "", "probes": [], "log": "tier_out " + tier}
    matched, probes, qa = _match(cfg, pairs)
    if not matched:
        return {"decision": "pass", "reason": "이번 사이클 변경이 배포 시험 대상 경로에 걸리지 않음", "next": "",
                "probes": [], "log": "no_target changed=%d" % len(pairs)}
    names = ", ".join(sorted({rel for _r, rel in matched})[:5])
    if qa:
        kind, why = _qa_kind(sd, cfg, ctx["pst"])
        bk = cfg.get("qa_marker", {}).get("block_kinds", ["SKIPPED", "NOT_RUN"])
        if kind == "FAIL" or kind in bk:
            raise Gate("block", "배포 시험 대상 변경(%s)이 있는데 %s(%s) — QA 시험이 필요%s" % (names, why, kind, doc),
                       "QA 시험을 실행해 PASS 마커를 남기거나 사용자에게 /odtgwaiver <사유> 직접 입력을 요청한다")
    ctx["summary"] = _summary(matched)
    plist, fails, pend = [], [], []
    for pid in probes:
        shas, err = _scripts(ctx["top"], cfg["probes"][pid], pairs)
        if err:
            plist.append({"id": pid, "status": "fail"})
            fails.append("%s: %s" % (pid, err))
            continue
        s, why = _probe_state(ctx, pid, _key(ctx, pid, shas))
        plist.append({"id": pid, "status": s})
        if s in ("fail", "undet"):
            fails.append("%s: %s" % (pid, why))
        elif s != "pass":
            pend.append("%s: %s" % (pid, why))
    if fails:
        raise Gate("block", "배포 시험 대상 변경(%s) — probe 미통과: %s%s" % (names, " / ".join(fails), doc),
                   NEXT_DEPLOY, plist)
    if pend:
        raise Gate("pending", "배포 시험 probe 진행 중: %s" % " / ".join(pend), NEXT_RETRY, plist)
    return {"decision": "pass", "reason": "배포 시험 probe 전부 통과(%s)" % ", ".join(probes), "next": "",
            "probes": plist, "log": "probes_pass " + ",".join(probes)}


def _log(sd, value, d):
    try:
        lg = os.path.join(sd, "logs")
        if not os.path.isdir(sd):
            return
        os.makedirs(lg, exist_ok=True)
        line = "%s value=%s decision=%s reason=%s\n" % (
            time.strftime("%Y-%m-%dT%H:%M:%S%z"), value, d["decision"],
            (d.get("reason") or "").replace("\n", " ")[:600])
        with open(os.path.join(lg, "deploy_test_gate.log"), "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def cmd_plan(o):
    st = {"cfg_found": False}
    try:
        d = _plan(o, st)
    except Gate as g:
        d = g.d
    except Exception as e:  # 설정이 있으면 fail-closed, 판정 전이면 무변경
        if st["cfg_found"]:
            d = {"decision": "block", "reason": "배포 시험 게이트 내부 오류(%s) — 통과 아님" % type(e).__name__,
                 "next": NEXT_RETRY, "probes": [], "log": "internal_error"}
        else:
            d = {"decision": "pass", "reason": "", "next": "", "probes": [], "log": ""}
    if st["cfg_found"] and o.get("session-dir"):
        _log(o["session-dir"], (o.get("value") or "DONE").upper(), d)
    sys.stdout.write(json.dumps(d, ensure_ascii=False) + "\n")
    return 0


# ── probe ──────────────────────────────────────────────────────────────
def _interp(name):
    for d in SYS_PATH:
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _probe_env(ctx, pid):
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    env["PATH"] = ":".join(SYS_PATH)
    env.update({"DTG_PROJECT": ctx["top"], "DTG_PROBE": pid, "DTG_PST": str(ctx["pst"]),
                "DTG_SESSION_DIR": ctx["sd"]})
    return env


def _judge(out, rc, pid, pdef, pst, top):
    if rc != 0:
        return 1, "probe 스크립트 rc=%d" % rc
    lines = [l for l in out.splitlines() if l.strip()]
    if not lines:
        return 3, "probe 출력 없음"
    last = lines[-1].strip()
    if not last.startswith("DTG-RESULT "):
        return 3, "마지막 줄이 DTG-RESULT 가 아님"
    try:
        j = json.loads(last[len("DTG-RESULT "):])
    except ValueError:
        return 3, "DTG-RESULT JSON 오류"
    if not isinstance(j, dict):
        return 3, "DTG-RESULT 가 객체가 아님"
    if j.get("probe") != pid:
        return 3, "DTG-RESULT probe 이름 불일치(%r)" % (j.get("probe"),)
    ll = j.get("log_line")
    if not isinstance(ll, str) or not ll or len(ll) > 500 or "\n" in ll or "\r" in ll:
        return 3, "log_line 형식 오류(문자열 한 줄, 500자 이내)"

    def num(k):
        v = j.get(k)
        return v if _is_int(v) else None

    def md5(k):
        v = j.get(k)
        return v.lower() if isinstance(v, str) and MD5_RE.fullmatch(v) else None

    fails = []
    log_at = num("log_at")
    if log_at is None:
        return 3, "log_at 은 epoch 정수여야 함"
    if pdef["kind"] == "server_deploy":
        ml, mr = md5("md5_local"), md5("md5_remote")
        ba, da = num("built_at"), num("deployed_at")
        if ml is None or mr is None:
            return 3, "md5_local·md5_remote 는 32자 16진이어야 함"
        if ba is None or da is None:
            return 3, "built_at·deployed_at 은 epoch 정수여야 함"
        if ml != mr:
            fails.append("md5 불일치(로컬 %s ≠ 원격 %s)" % (ml[:8], mr[:8]))
        if ba < pst:
            fails.append("built_at(%d) < 사이클 시작(%d) — 이번 사이클 빌드가 아님" % (ba, pst))
        if da < pst:
            fails.append("deployed_at(%d) < 사이클 시작(%d) — 이번 사이클 배포가 아님" % (da, pst))
        if da < ba:
            fails.append("deployed_at(%d) < built_at(%d)" % (da, ba))
        if log_at < da:
            fails.append("log_at(%d) < deployed_at(%d) — 배포 뒤 로그가 아님" % (log_at, da))
    else:
        has_l, has_r = "md5_local" in j, "md5_remote" in j
        if has_l != has_r:
            return 3, "client md5_local·md5_remote 는 둘 다 있거나 둘 다 없어야 함"
        if has_l:
            ml, mr = md5("md5_local"), md5("md5_remote")
            if ml is None or mr is None:
                return 3, "client md5 는 32자 16진이어야 함"
            if ml != mr:
                fails.append("클라 md5 불일치(%s ≠ %s)" % (ml[:8], mr[:8]))
        if log_at < pst:
            fails.append("log_at(%d) < 사이클 시작(%d) — 이번 사이클 접속 로그가 아님" % (log_at, pst))
    if not re.search(pdef["log_regex"], ll):
        fails.append("log_line 이 log_regex 에 맞지 않음")
    if "commit" in j:
        c = j["commit"]
        if not isinstance(c, str) or not SHA1_RE.fullmatch(c):
            return 3, "commit 은 40자 16진(소문자)이어야 함"
        hp = _git(top, ["rev-parse", "HEAD"], 3)
        h = hp.stdout.decode().strip() if hp is not None and hp.returncode == 0 else ""
        if c != h:
            fails.append("commit(%s) ≠ 저장소 HEAD(%s)" % (c[:12], h[:12]))
    if "drift" in j:
        dr = j["drift"]
        if not isinstance(dr, str):
            return 3, "drift 는 문자열이어야 함"
        if dr.strip():
            fails.append("drift 있음: %s" % dr.strip()[:200])
    if fails:
        return 1, "; ".join(fails)
    return 0, "probe 통과"


def _run_probe(ctx, pid, pdef):
    interp = _interp(pdef["command"][0])
    if interp is None:
        return 3, "인터프리터 %s 를 시스템 폴더에서 찾지 못함" % pdef["command"][0]
    tmo = pdef.get("timeout_sec", 120)
    try:
        p = subprocess.Popen([interp] + pdef["command"][1:], cwd=ctx["top"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=_probe_env(ctx, pid), start_new_session=True)
    except OSError as e:
        return 3, "probe 실행 실패(%s)" % type(e).__name__
    try:
        out, _ = p.communicate(timeout=tmo)
    except subprocess.TimeoutExpired:
        if p.pid > 1:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            p.communicate(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            pass
        return 3, "probe 시간 초과(timeout_sec=%d) — 판정불가" % tmo
    return _judge(out.decode("utf-8", "replace"), p.returncode, pid, pdef, ctx["pst"], ctx["top"])


def cmd_probe(o):
    project, sd, pid, run_key = o.get("project"), o.get("session-dir"), o.get("probe"), o.get("run-key")
    st = {"cfg_found": False}
    key, rc, why = None, 3, ""
    try:
        ctx = _analyze(project, sd, st)
        if ctx is None or ctx.get("none"):
            print("판정불가: 배포 시험 설정 없음")
            return 3
        _integrity(ctx)
        cfg = ctx["cfg"]
        if pid not in cfg["probes"]:
            print("판정불가: 설정에 probe %s 가 없음" % pid)
            return 3
        pairs, _tc = _changes(ctx["top"], sd, ctx["pst"])
        matched, _p, _q = _match(cfg, pairs)
        ctx["summary"] = _summary(matched)
        shas, err = _scripts(ctx["top"], cfg["probes"][pid], pairs)
        if err:
            rc, why = 3, err
            shas = []
        key = _key(ctx, pid, shas)
        if not err:
            rc, why = _run_probe(ctx, pid, cfg["probes"][pid])
    except Gate as g:
        rc, why = 3, g.d["reason"]
    except Exception as e:
        rc, why = 3, "probe 내부 오류(%s)" % type(e).__name__
    if key and sd and os.path.isdir(sd):
        cd = _cache_dir(sd)
        try:
            os.makedirs(cd, exist_ok=True)
            _write_atomic(os.path.join(cd, "dtg-%s.res" % key),
                          json.dumps({"rc": rc, "epoch": _now(), "reason": why, "probe": pid, "key": key},
                                     ensure_ascii=False) + "\n")
        except OSError:
            pass
    if sd and os.path.isdir(sd):
        for k in {run_key, key}:
            if k and re.fullmatch(r"[0-9a-f]{32}", k):
                try:
                    os.unlink(os.path.join(_cache_dir(sd), "dtg-%s.run" % k))
                except OSError:
                    pass
    print(("통과: " if rc == 0 else "실패: " if rc == 1 else "판정불가: ") + why)
    return rc


def _parse(argv):
    if not argv:
        raise ValueError("부명령 없음")
    o, i = {}, 1
    while i < len(argv):
        k = argv[i]
        if not k.startswith("--") or i + 1 >= len(argv):
            raise ValueError(k)
        o[k[2:]] = argv[i + 1]
        i += 2
    return argv[0], o


def main(argv):
    try:
        cmd, o = _parse(argv)
    except ValueError as e:
        if argv and argv[0] == "plan":
            sys.stdout.write(json.dumps({"decision": "block", "reason": "배포 시험 게이트 인자 오류(%s)" % e,
                                         "next": NEXT_RETRY, "probes": [], "log": "bad_args"},
                                        ensure_ascii=False) + "\n")
            return 0
        sys.stderr.write("사용: deploy_test_gate.py plan|probe --project <루트> --session-dir <SD> ...\n")
        return 2
    if cmd == "plan":
        if not o.get("project") or not o.get("session-dir"):
            sys.stdout.write(json.dumps({"decision": "block", "reason": "배포 시험 게이트 인자 누락(--project·--session-dir)",
                                         "next": NEXT_RETRY, "probes": [], "log": "bad_args"},
                                        ensure_ascii=False) + "\n")
            return 0
        return cmd_plan(o)
    if cmd == "probe":
        if not o.get("project") or not o.get("session-dir") or not o.get("probe"):
            sys.stderr.write("사용: deploy_test_gate.py probe --project <루트> --session-dir <SD> --probe <id>\n")
            return 3
        return cmd_probe(o)
    sys.stderr.write("모르는 부명령: %s\n" % cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
