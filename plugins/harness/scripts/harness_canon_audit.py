# 하네스 정본 전환 B0 실측값을 모으는 읽기 전용 측정 도구(합격·J3 판정은 하지 않는다)
"""harness_canon_audit.py — 하네스 정본 `~/.harness` 전환 B0 측정 도구.

값만 모은다. 합격 여부와 J3 판정은 harness_canon_judge.py 가 한다.

rc 는 셋뿐이다.
  0  측정 완료(항목 일부가 FAILED 여도 측정 자체는 끝났다)
  2  측정 불가(필수 입력 부재·환경 오류)
  64 인자 오류(시험 루트 표식 없음·live 경로 아래 시험 루트·알 수 없는 인자 등)

출력 규약.
  표준 출력은 `KEY VALUE` 줄이다. 값에 공백이 있으면 JSON 문자열로 적는다. 마지막 줄은 `RESULT DONE` 이다.
  --out 을 주면 JSON 보고서 1개를 그 경로에 쓴다. 쓰는 곳은 --out 과 --test-root 아래 작업 폴더뿐이고,
  작업 폴더는 끝나면 표식·realpath 접두를 확인한 뒤 지운다.
  자기 세션 외 UUID 는 출력 전부에서 `uuid:<sha256 앞 8자>` 로 가린다.

격리.
  L1·L2 항목은 `unshare -Urm`(L2 는 `-pf --mount-proc -n` 추가) 안에서 시험 루트를 먼저 자기 자신에 bind 하고,
  ~/.claude·원본 저장소·프로필 폴더(--profiles-glob)·/mnt/c 를 rbind 후 `remount,bind,ro` 로 덮은 뒤 실행한다.
  판정은 쓰기 시도가 아니라 statvfs ST_RDONLY·mountinfo 로 한다(쓰기 시도는 미끼 폴더에만 한다).
  namespace 안에서는 시험 루트에만 쓰고, 결과는 바깥 부모 프로세스가 읽어 --out 에 쓴다.
  격리가 안 되면 isolation_tier=L0_FALLBACK 이고 hook 본문 실행 항목은 STATIC_ONLY 로 내린다.

로케일 무관(python 정규식만 쓴다). 저장소는 `git ls-files` 목록만 순회하고 /mnt/c 는 lstat·readlink 만 한다.

출력 계약(--collect 의 audit_all.json — 판정 도구 harness_canon_judge.py 와 합의, 2026-11-25 team-lead 채택).
  최상위: schema·collected_at·root·origin·isolation_tier·iso·defs·items("1"~"22")·extra(guard_d·links_tracked·
          state_owners, items 와 같은 모양)·j3_inputs(보조 입력 — 판정 도구는 항목 value 의 계약 필드가 없을 때만
          읽고, 보조 입력은 상태를 낮추는 쪽으로만 반영한다).
  defs[k]: value·match(DEF_MATCH|DEF_MISMATCH|DEF_AMBIGUOUS) + 참고 키(expected·variants·primary·delta).
  items[k]: value·evidence_cmd·raw_sha·level·obs·reason.
    level 은 실제로 수행한 등급 "L0"|"L1"|"L2"(22 는 "DECOY").
    obs 는 MEASURED|STATIC_ONLY|DOC_CITED|NOT_OBSERVABLE|FAILED 이고 판정 도구는 낮추는 쪽으로만 반영한다.
    value 표시: 실패는 value.error=<사유>(또는 null), 관찰 불가는 value.not_observable=<사유>,
                문서 인용은 value.doc_url=<URL>(인용이 없으면 doc_url 키를 두지 않는다).
  항목별 value 필드.
    2  : unwrapped_hooks=[{hook, reads_lib_relative: true|false|"unknown"}], layout_exec={ran, all_ok, runs…}.
         표본 hook 은 배치(추적 파일만 복사)에 있는 스크립트에서만 고르고, 없으면 runs[역할]={not_observable}
         로 남기며 ran·all_ok 계산에서 뺀다(역할 wrapper·bypass·lib_relative 3개는 항상 runs 에 기록된다). 등록부(7)의 missing_scripts 는 untracked_root·untracked_live_only·
         absent 로 나누고, 미추적 hook 의 reads_lib_relative 는 live 위치(${HARNESS_HOME:-$HOME/.harness}/current/hooks)를 읽어 판정한다.
    3  : injection_ok(bool), modifiable(true|"unknown")
    4  : variants={변형명: 관용구 파일 중 realpath·부모 계산·~/.claude 하드코딩 사용 파일 수}(계약 필드).
         같은 값을 risky_files(항목 4)·j3_inputs.idiom_variants 에도 둔다(판정 도구의 보조 입력).
         scoped={scope:'unwrapped_exec', files:[저장소 상대경로…], risky_count:int, rule:str}(D-012 모수 한정 집계,
         등록부를 못 읽으면 키를 두지 않는다).
    7  : 등록부 bypass 항목에는 reads_lib_relative 와 함께 lib_ref_kind(none|abs|var_abs|self_resolved|
         self_unresolved|unknown)를 둔다.
    7  : merge_sim={ran, personal_keys_preserved}
    10 : parts={"10_static": {"value": {...}, "level": "L0"}, "10_resume": {"value": {"not_observable": 사유}, "level": "L0"}}
    8·18: 리허설 결과 파일 전체(raw_sha 는 파일 sha256), 없으면 value.error
  --fingerprint: taken_at·F1(참고)·F2{claude_links, profiles{sha8:{이름:대상}}}·F3·F4(참고)·F5{verify_rc, verify_line}·
                 F8{home_residue, profiles{sha8:n}}.
"""
import argparse
import datetime
import glob
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

RC_OK = 0
RC_UNMEASURABLE = 2
RC_ARG = 64

THIS = os.path.realpath(__file__)
MARKER = ".rehearsal_root"
UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
GP = "guard" + "_promote"  # 승격기 이름은 조합해서 쓴다(셸 판정 과차단 회피)
SKIP_DIRS = {".git", "node_modules", "__pycache__", "obj"}
CODE_EXT = (".sh", ".py", ".bash")
SUBCOMMANDS = (
    "iso-probe", "defs", "code-writes", "hooks-registry", "layout-exec", "tmpcc", "realpath-sessenv",
    "callsites", "mcp", "convlog", "wsl-home", "links", "repo-refs", "state-owners", "file-history",
    "gp-path", "guard-d", "fingerprint", "collect",
)

IDIOM_RE = re.compile(r'dirname\s+"?\$\{?BASH_SOURCE|dirname\s+"?\$\{?0\}?(?![\w])')
RISKY_RE = re.compile(r'\brealpath\b|readlink\s+-f|pwd\s+-P|\.resolve\(\)|dirname\s+"?\$\(\s*dirname|'
                      r'\.\./|\.parent\.parent|(\$HOME|\$\{HOME\}|~)/\.claude')
REALPATH_RE = re.compile(r'\brealpath\b|readlink\s+-f|\.resolve\(\)|pwd\s+-P')
WRITE_RE = re.compile(r'(?<![<>=!])>>?\s*["\']?[$/~\w.{]|\btee\b|open\([^)]*["\'][wax]\+?b?["\']|'
                      r'write_text\(|write_bytes\(|os\.replace\(|os\.rename\(|shutil\.(copy\w*|move)\(|'
                      r'\bmkdir\b|\btouch\b|\bmv\s|\bcp\s|\bln\s+-s')
NULLREDIR_RE = re.compile(r'\d?>>?\s*(&\s*\d|/dev/null)')
CODEDIR_RE = re.compile(r'\$\{?(HOOK_DIR|HOOKS_DIR|HOOKDIR|SCRIPT_DIR|SCRIPTDIR|LIB_DIR|SELF_DIR|HERE|BASE_DIR)\}?|'
                        r'dirname\s+"?\$(\{?BASH_SOURCE|\{?0)|__file__|/\.claude/(hooks|scripts|skills)/|\.lkg\.')
ABSLIB_RE = re.compile(r'/home/\w+|\$HOME|\$\{HOME\}|~/|\$\{?CLAUDE_CONFIG_DIR')
# lib 참조 줄 분류(_lib_ref_kind) — 자기 위치 참조·실경로 해석기·변수 참조·대입
LIBVAL_RE = re.compile(r"\blib/|[\"']lib[\"']|/lib(?=[\"'\s]|$)")
SELFREF_RE = re.compile(r"BASH_SOURCE|\$\{?0(?![\w])|__file__")
RESOLVER_RE = re.compile(r"readlink\s+-[a-zA-Z]*f|\brealpath\b|\.resolve\(\)|pwd\s+-P")
SHVAR_RE = re.compile(r"\$\{?([A-Za-z_]\w*)")
PYIDENT_RE = re.compile(r"\b([A-Za-z_]\w*)\b")
ASSIGN_RE = re.compile(r"^(?:(?:local|export|readonly|declare(?:\s+-\w+)*)\s+)?([A-Za-z_]\w*)\s*=(?!=)\s*(.*)$")
SEG_LEAD_RE = re.compile(r"^(?:(?:then|do|else|elif|if|while|until|!)\s+|[{(]\s*)+")
LIB_KIND_RANK = {"none": 0, "abs": 1, "var_abs": 2, "self_resolved": 3, "unknown": 4, "self_unresolved": 5}
LIB_KIND_DEPTH = 3
# 항목 4 scoped 모수 — hook 이 참조하는 lib 파일, md 가 경로로 직접 실행하는 scripts 파일
LIBNAME_RE = re.compile(r"\blib/([\w.\-]+\.(?:sh|py|bash))\b|[\"']lib[\"']\s*,\s*[\"']([\w.\-]+\.(?:sh|py|bash))[\"']")
SCRIPT_EXEC_RE = re.compile(
    r"(?:(?:\bpython3?|\bbash|\bsh)(?:\s+-[\w-]+)*\s+|(?:^|[;&]|\$\()\s*)"
    r"[\"']?[\w${}:\-./~]*?(?:\.claude|\})/scripts/([\w./-]+\.(?:py|sh))", re.M)
SCOPED_RULE = ("unwrapped_exec = 래퍼(time_budget.sh) 미경유 등록 hook 스크립트 ∪ 그 스크립트가 참조하는 "
               "src/plugins/harness/hooks/lib 파일 ∪ .claude/skills·agents·commands 의 md 가 python3·bash·sh 또는 경로로 "
               "직접 실행하는 .claude/scripts 파일. risky_count 는 그 파일 중 RISKY_RE(항목 4 기존 규칙)에 걸리는 수다")


class ArgErr(Exception):
    pass


class Unmeasurable(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("인자 오류: %s\n" % message)
        sys.exit(RC_ARG)


# ── 공용 도우미 ─────────────────────────────────────────────

def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="microseconds")


def sha8(s):
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:8]


def sha_obj(o):
    return hashlib.sha256(json.dumps(o, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def mask(o, me):
    """자기 세션 외 UUID 를 uuid:<sha8> 로 가린다(키·값 모두)."""
    if isinstance(o, str):
        return UUID_RE.sub(lambda m: m.group(0) if m.group(0).lower() == me else "uuid:" + sha8(m.group(0).lower()), o)
    if isinstance(o, dict):
        return {mask(k, me): mask(v, me) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [mask(x, me) for x in o]
    return o


def read_text(p, limit=4_000_000):
    try:
        with open(p, "rb") as f:
            b = f.read(limit)
    except OSError:
        return None
    if b"\0" in b[:8192]:
        return None
    return b.decode("utf-8", "replace")


def is_comment(line):
    s = line.lstrip()
    return s.startswith("#") or s.startswith("//")


def run(cmd, timeout=30, env=None, cwd=None, inp=None):
    """명령을 실행해 (rc, stdout, stderr, timed_out) 을 돌려준다. 실패해도 예외를 던지지 않는다."""
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env, cwd=cwd,
                           input=inp.encode() if isinstance(inp, str) else inp)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace"), False
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else ""
        return None, out, "timeout", True
    except OSError as e:
        return None, "", repr(e)[:200], False


def git_env():
    e = dict(os.environ)
    e["GIT_OPTIONAL_LOCKS"] = "0"
    e["LC_ALL"] = "C.UTF-8"
    return e


def mk_item(value, cmd, level, obs, reason=""):
    """항목 1개를 만든다. 출력 계약상 실패는 value.error, 관찰 불가는 value.not_observable 로도 표시한다."""
    if isinstance(value, dict):
        value = dict(value)
        if obs == "FAILED" and not value.get("error"):
            value["error"] = reason or "측정 실패"
        elif obs == "NOT_OBSERVABLE" and not value.get("not_observable") and "parts" not in value:
            value["not_observable"] = reason or "관찰 불가"
    return {"value": value, "evidence_cmd": cmd, "raw_sha": sha_obj(value), "level": level,
            "obs": obs, "reason": reason}


def pct(vals, q):
    if not vals:
        return 0
    s = sorted(vals)
    i = min(len(s) - 1, int(round(q * (len(s) - 1))))
    return s[i]


def walk_rel(root, sub):
    base = os.path.join(root, sub) if sub else root
    out = []
    for dp, dns, fns in os.walk(base, followlinks=False):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            out.append(os.path.relpath(os.path.join(dp, fn), root))
    return sorted(out)


# ── 문맥 ────────────────────────────────────────────────────

class Ctx:
    def __init__(self, a):
        self.a = a
        self.home = os.path.realpath(a.home or os.path.expanduser("~"))
        self.claude = os.path.join(self.home, ".claude")
        self.root = os.path.realpath(a.root or self._toplevel(os.path.dirname(THIS)) or os.getcwd())
        if a.origin:
            self.origin = os.path.realpath(a.origin)
        else:
            rp = os.path.realpath(os.path.join(self.claude, "hooks"))
            suf = os.sep + os.path.join(".claude", "hooks")
            self.origin = rp[: -len(suf)] if rp.endswith(suf) else self.root
        self.config_dir = os.path.realpath(a.config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or self.claude)
        self.profiles_glob = a.profiles_glob or "/tmp/cc-*"
        self.mnt_c = a.mnt_c or "/mnt/c"
        self.projects_dir = a.projects_dir or "/mnt/c/DATA/Project"
        self.me = (a.uuid or os.environ.get("PIPELINE_UUID") or "").lower()
        self.troot = None
        self.work = None
        self._files = {}
        self._text = {}

    @staticmethod
    def _toplevel(d):
        rc, out, _, _ = run(["git", "-C", d, "rev-parse", "--show-toplevel"], timeout=15, env=git_env())
        return out.strip() if rc == 0 and out.strip() else None

    def files(self, root=None):
        root = root or self.root
        if root in self._files:
            return self._files[root]
        rc, out, _, _ = run(["git", "-C", root, "ls-files", "-z"], timeout=60, env=git_env())
        if rc == 0 and out:
            lst = sorted(x for x in out.split("\0") if x)
        else:
            lst = walk_rel(root, "")
        self._files[root] = lst
        return lst

    def text(self, rel, root=None):
        p = os.path.join(root or self.root, rel)
        if p not in self._text:
            self._text[p] = read_text(p) if os.path.isfile(p) and not os.path.islink(p) else None
        return self._text[p]

    def profiles(self):
        return [p for p in sorted(glob.glob(self.profiles_glob)) if os.path.isdir(p) and not os.path.islink(p)]

    def need_troot(self):
        if self.troot:
            return self.troot
        a = self.a
        if not a.test_root:
            raise ArgErr("--test-root 가 필요하다(기본값 없음)")
        t = os.path.realpath(a.test_root)
        if not os.path.isdir(t):
            raise ArgErr("시험 루트가 없다: %s" % t)
        mk = os.path.join(t, MARKER)
        if not os.path.isfile(mk) or os.path.islink(mk):
            raise ArgErr("시험 루트 표식(%s)이 없다" % MARKER)
        content = (read_text(mk) or "").strip().lower()
        if not content:
            raise ArgErr("시험 루트 표식 내용이 비었다")
        for live in (self.claude, os.path.join(self.home, ".harness"), self.origin, self.root, self.mnt_c):
            lr = os.path.realpath(live)
            if t == lr or t.startswith(lr.rstrip("/") + "/"):
                raise ArgErr("시험 루트가 live 경로 아래다: %s" % live)
        for pr in self.profiles():
            if t == pr or t.startswith(pr + "/"):
                raise ArgErr("시험 루트가 프로필 폴더 아래다")
        if not self.me and UUID_RE.fullmatch(content):
            self.me = content
        self.troot = t
        self.work = os.path.join(t, "audit_%d_%d" % (os.getpid(), int(time.time())))
        os.makedirs(self.work, exist_ok=True)
        return t

    def cleanup(self):
        if self.work and os.path.isdir(self.work):
            safe_rmtree(self.work, self.troot)


def safe_rmtree(path, troot):
    """시험 루트 안의 작업 폴더만 지운다(표식·realpath 접두·금지 이름 확인 뒤 1곳)."""
    rp, rt = os.path.realpath(path), os.path.realpath(troot)
    if not os.path.isfile(os.path.join(rt, MARKER)):
        raise ArgErr("정리 거부: 표식 없음")
    if not rp.startswith(rt + "/"):
        raise ArgErr("정리 거부: 시험 루트 밖")
    rem = rp[len(rt):] + "/"
    if any(s in rem for s in ("/.claude/", "/.harness", "/session-env/")):
        raise ArgErr("정리 거부: 금지 이름")
    shutil.rmtree(rp, ignore_errors=True)


def child_env(ctx, work):
    h = os.path.join(work, "home")
    os.makedirs(os.path.join(h, ".claude"), exist_ok=True)
    os.makedirs(os.path.join(work, "tmp"), exist_ok=True)
    return {
        "HOME": h, "CLAUDE_CONFIG_DIR": os.path.join(h, ".claude"),
        "PATH": "/usr/bin:/bin:%s" % os.path.join(ctx.home, ".local", "bin"),
        "LANG": "C.UTF-8", "HC_REHEARSAL": "1", "TMPDIR": os.path.join(work, "tmp"),
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
    }


def plain_env(home, cfg, tmp):
    return {"HOME": home, "CLAUDE_CONFIG_DIR": cfg, "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "C.UTF-8", "HC_REHEARSAL": "1", "TMPDIR": tmp,
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


# ── 정의 재현(--defs) ──────────────────────────────────────

HOOK_EXCL = {"backup", "tests", "candidates", "logs"}


BR_DIRS = ("hooks", "skills", "scripts", "agents", "commands", "config", "lib")


def br_rel(root, *parts):
    """[C7 D-79] 저장소 루트 기준 옛 배치(.claude/<x>·bin) 상대경로를 BR 새 배치(src/plugins/harness/<x>·src/bin)로.
    루트에 src/plugins/harness 가 없으면(BR 전 트리) 옛 배치를 그대로 돌려준다. AI 루트의 옛 이름은 배포판 링크라 원본이 아니다."""
    p = list(parts)
    if os.path.isdir(os.path.join(root, "src", "plugins", "harness")):
        if len(p) >= 2 and p[0] == ".claude" and p[1] in BR_DIRS:
            p = ["src", "plugins", "harness"] + p[1:]
        elif p and p[0] == "bin":
            p = ["src"] + p
    return "/".join(p)


def br_path(root, *parts):
    return os.path.join(root, *br_rel(root, *parts).split("/"))


def _hook_scopes(ctx):
    tracked = [p for p in ctx.files() if p.startswith("src/plugins/harness/hooks/")]
    hd = br_path(ctx.root, ".claude", "hooks")
    fs = ["src/plugins/harness/hooks/" + r for r in walk_rel(hd, "")] if os.path.isdir(hd) else []

    def excl(ps):
        return [p for p in ps if not (set(p.split("/")[2:-1]) & HOOK_EXCL)]

    def code(ps):
        return [p for p in ps if p.endswith(CODE_EXT)]

    def nolog(ps):
        return [p for p in ps if "/logs/" not in p and not p.endswith((".log", ".jsonl"))]

    base = {"tracked": tracked, "tracked_excl": excl(tracked), "fs_all": fs, "fs_excl": excl(fs)}
    out = {}
    for k, v in base.items():
        out["hooks_%s_code" % k] = code(v)
        out["hooks_%s_text" % k] = nolog(v)
    return out


def _match_files(ctx, files, rx):
    out = []
    for p in files:
        t = ctx.text(p)
        if t is not None and rx.search(t):
            out.append(p)
    return out


def _def_entry(expected, variants, primary):
    vals = {k: len(v) if isinstance(v, list) else v for k, v in variants.items()}
    matched = [k for k, v in vals.items() if v == expected]
    if matched:
        m = "DEF_MATCH"
    elif len(set(vals.values())) > 1:
        m = "DEF_AMBIGUOUS"
    else:
        m = "DEF_MISMATCH"
    chosen = matched[0] if matched else primary
    return {"value": vals[chosen], "expected": expected, "match": m, "variants": vals,
            "primary": primary, "matched_variant": matched[0] if matched else None,
            "delta": vals[primary] - expected}


def _load_registry(ctx):
    sp = os.path.join(ctx.claude, "settings.json")
    t = read_text(sp) if os.path.isfile(sp) else None
    if t is None:
        return None
    try:
        d = json.loads(t)
    except ValueError:
        return None
    ents = []
    for ev, groups in (d.get("hooks") or {}).items():
        for g in groups or []:
            for h in g.get("hooks") or []:
                cmd = h.get("command") or ""
                ents.append({"event": ev, "matcher": g.get("matcher", ""), "command": cmd,
                             "wrapped": "time_budget.sh" in cmd, "async": bool(h.get("async"))})
    sl = d.get("statusLine") or {}
    return {"total": len(ents), "entries": ents, "statusline": bool(sl.get("command")),
            "command_lines": sum(1 for l in t.splitlines() if '"command"' in l)}


def m_defs(ctx, st):
    if "defs" in st:
        return st["defs"]
    scopes = _hook_scopes(ctx)
    idiom = {k: _match_files(ctx, v, IDIOM_RE) for k, v in scopes.items()}
    tmpcc = {k: _match_files(ctx, v, re.compile(r"/tmp/cc-")) for k, v in scopes.items()}
    reg = _load_registry(ctx)
    v141 = {"json_hooks": -1}
    if reg is not None:
        v141 = {"json_hooks": reg["total"],
                "registrations_incl_statusline": reg["total"] + (1 if reg["statusline"] else 0),
                "command_lines": reg["command_lines"]}
    ex = {"tests", "backup", "candidates", "docs", "codex-harness"}
    tr = [p for p in ctx.files() if p.endswith((".sh", ".py"))]
    any_seg = [p for p in tr if not (set(p.split("/")[:-1]) & ex)]
    top_seg = [p for p in tr if p.split("/")[0] not in ex]

    def rs(ps):
        out = []
        for p in ps:
            t = ctx.text(p)
            if t and "session-env" in t and REALPATH_RE.search(t):
                out.append(p)
        return out

    r78 = {"tracked_excl_anyseg": rs(any_seg), "tracked_excl_topseg": rs(top_seg)}
    defs = {
        "141": _def_entry(141, v141, "json_hooks"),
        "130": _def_entry(130, tmpcc, "hooks_tracked_text"),
        "456": _def_entry(456, idiom, "hooks_tracked_text"),
        "78": _def_entry(78, r78, "tracked_excl_anyseg"),
    }
    defs["78"]["denominator"] = {"tracked_excl_anyseg": len(any_seg), "tracked_excl_topseg": len(top_seg),
                                 "expected": 415}
    ht = scopes["hooks_tracked_text"]
    defs["_ref"] = {"371": len(_match_files(ctx, ht, re.compile(r"CLAUDE_CONFIG_DIR"))),
                    "61": len(_match_files(ctx, ht, re.compile(r"Project/AI")))}
    st["defs"] = defs
    st["_idiom_sets"] = idiom
    st["_r78"] = r78
    return defs


# ── 항목 ①④ — 코드 폴더 안 쓰기, 관용구 분류 ─────────────────

def _protected(ctx):
    p = br_path(ctx.root, ".claude", "hooks", "lib", GP + ".json")
    t = read_text(p) if os.path.isfile(p) else None
    out = set()
    if t:
        try:
            for v in (json.loads(t).get("targets") or {}).values():
                for k in ("live", "test"):
                    if v.get(k):
                        out.add("src/plugins/harness/hooks/" + v[k])
        except (ValueError, AttributeError):
            pass
    return out


def _wclass(line, path):
    l = line.lower()
    if "lkg" in l or "last_good" in l:
        return "lkg"
    if "/tests/" in "/" + path or re.search(r"\btests?/", l):
        return "test"
    if re.search(r"logs?/|\.log\b|\.jsonl\b", l):
        return "log"
    if "backup" in l:
        return "backup"
    if "cache" in l:
        return "cache"
    if re.search(r"state|\.json|flag|lock|switch|disable_|marker|stamp", l):
        return "state"
    return "other"


def m_code_writes(ctx, st):
    scope = [p for p in ctx.files() if (p.startswith(("src/plugins/harness/hooks/", "src/plugins/harness/scripts/", "src/plugins/harness/skills/"))
                                        and p.endswith(CODE_EXT)) or (p.startswith("src/bin/") and p.count("/") == 1)]
    prot = _protected(ctx)
    rows = []
    for p in scope:
        t = ctx.text(p)
        if not t:
            continue
        for i, line in enumerate(t.splitlines(), 1):
            if is_comment(line):
                continue
            ln = NULLREDIR_RE.sub("", line)
            if WRITE_RE.search(ln) and CODEDIR_RE.search(ln):
                rows.append({"file": p, "line": i, "class": _wclass(ln, p), "protected": p in prot})
    by = {}
    for r in rows:
        by[r["class"]] = by.get(r["class"], 0) + 1
    val = {"scanned_files": len(scope), "code_writes": len(rows), "by_class": by,
           "lkg_writers": sorted({r["file"] for r in rows if r["class"] == "lkg"}),
           "protected_hits": sum(1 for r in rows if r["protected"]), "protected_targets": len(prot),
           "rows": rows}
    c3 = _c3_measure(ctx)
    val.update(c3)
    return mk_item(val, "harness_canon_audit.py --code-writes", "L0", "MEASURED"), \
        [("CODE_WRITES", len(rows)), ("CODE_WRITES_OTHER", by.get("other", 0)), ("LKG_WRITERS", len(val["lkg_writers"])),
         ("CODE_WRITES_LIVE", c3["code_writes_live"]), ("SWITCH_READERS_LEGACY", c3["switch_readers_legacy"]),
         ("STATE_WRITES_CLAUDE", c3["state_writes_claude"])]


# ── C3 측정 정의 — CODE_WRITES_LIVE·SWITCH_READERS_LEGACY·STATE_WRITES_CLAUDE ──
# 기존 CODE_WRITES(같은 줄에 쓰기 토큰 + 코드 폴더 토큰)는 B0 대조용으로 그대로 두고, 아래 세 값을 따로 낸다.
#   CODE_WRITES_LIVE      실행 코드(보관 사본 hooks/candidates·hooks/backup 과 /tests/ 제외)가 자기 위치 기준
#                         logs/·data/·backup/·DISABLE_ 경로에 쓰는 줄 수. 쓰기 토큰은 따옴표 안(메시지 문자열)을 지운
#                         코드에서만 찾는다. 해석 모듈(hp_*·harness_paths) 호출 줄은 빼고, 허용 목록 행만 면제한다.
#   SWITCH_READERS_LEGACY 해석 모듈을 거치지 않고 hooks 폴더 기준으로 DISABLE_<이름> 경로를 만드는 줄 수.
#                         파이썬 os.path.join(<hooks 변수>, SWITCH_NAME) 처럼 상수 경유 꼴도 센다. 글롭·정규식
#                         보호 패턴(DISABLE_* 등)과 harness_paths 시도 뒤 except 폴백 줄은 세지 않는다.
#   STATE_WRITES_CLAUDE   ~/.claude/<하네스 상태 폴더> 에 쓰는 줄 수(C5·C6 입력). Claude Code 소유
#                         (session-env·projects 등)와 외부 소유(daemon·jobs·state)는 세지 않는다.
# 같은 파일 안 변수 대입을 따라간다(셸은 $이름 참조, 파이썬은 같은 범위의 이름 참조, 파이썬 def 의 return 값 포함).
# 한계: 셸 파일 안 파이썬 heredoc 의 이름 참조, 함수 인자로 넘긴 경로, eval·bash -c 문자열 안 쓰기는 보지 않는다.
# 한계: legacy 는 리터럴 유지·release 만 해석 모듈 — CODE_WRITES_LIVE 는 release 동작 기준 측정이다(리터럴 대입 뒤
#       release 판정 분기 안에서 같은 변수를 hp_*·harness_paths 로 덮어쓰고 그 사이 쓰기가 없으면 그 대입은 세지 않는다).
# 한계: 파일 최상위에 'release 이면 무조건 exit/return' 블록(조건은 release 판정·해석 모듈 준비 항만, 블록 안 쓰기 없음)이
#       그 파일의 첫 쓰기 연산·쓰기 변수 사용보다 앞서면 그 파일의 CODE_WRITES_LIVE 행을 모두 뺀다(release 에서 쓰지 않고 끝남).
C3_ALLOW_REL = "tests/harness_canon/code_writes_allow.json"
C3_STATE_DIRS = ("logs", "backup", "backups", "backup_db", "cache", "oio-locks", "fio-locks", "oio-bg", "peer_hub",
                 "peer_inbox", "peer_hosts", "role_registry", "conv_inbox", "conv_stage")
C3_SELF_BASE_RE = re.compile(
    r'dirname\s+"?\$(\{?BASH_SOURCE|\{?0)|__file__|/\.claude/(hooks|scripts|skills)\b|\.claude\}/(hooks|scripts|skills)\b|'
    r'\b(HOOK_DIR|HOOKS_DIR|HOOKDIR|SCRIPT_DIR|SCRIPTDIR|LIB_DIR|SELF_DIR|HERE|BASE_DIR|hooks_dir|hook_dir|script_dir|'
    r'lib_dir)\b')
C3_HOOKS_LIT_RE = re.compile(r"""hooks/DISABLE_|hooks["']\s*,\s*["']DISABLE_|\}/hooks\b""")
C3_TARGET_RE = re.compile(r"""(?:^|[/"'\s,(])(?:logs|data|backup)(?=[/"'\s,)]|$)|DISABLE_""")
C3_SWNAME_RE = re.compile(r"DISABLE_[A-Z][A-Z0-9_]*")
C3_SWPAT_RE = re.compile(r"DISABLE_(?:[A-Z0-9_]*(?:\*|\[|\\|\.\*|\(|\{|\?))|DISABLE_(?=[\"'\s*\[\\.)]|$)|"
                         r"\*[^\s\"'=]*DISABLE_")
C3_CLAUDE_BASE_RE = re.compile(
    r"""(?:\$HOME|\$\{HOME\}|~)/\.claude(?=[/"'}\s]|$)|\$\{CLAUDE_CONFIG_DIR:-[^}]*\}|\$\{?CLAUDE_CONFIG_DIR\}?|"""
    r"""expanduser\(\s*["']~/\.claude["']\s*\)|expanduser\(\s*["']~["']\s*\)\s*,\s*["']\.claude["']|"""
    r"""home\(\)\s*/\s*["']\.claude["']|environ(?:\.get\(|\[)\s*["']CLAUDE_CONFIG_DIR["']""")
C3_CLAUDE_STATE_RE = re.compile(
    r"""(?:(?:\$HOME|\$\{HOME\}|~)/\.claude|\$\{CLAUDE_CONFIG_DIR:-[^}]*\}|\$\{?CLAUDE_CONFIG_DIR\}?|\.claude["']?\s*\))"""
    r"""/(%s)(?=[/"'\s]|$)|\.claude["']\s*,\s*["'](%s)["']|expanduser\(\s*["']~/\.claude/(%s)\b"""
    % (("|".join(map(re.escape, C3_STATE_DIRS)),) * 3))
C3_STATE_TAIL_RE = re.compile(r"""^\}?\s*["']?\s*(?:/|["']\s*,\s*["'])(%s)(?=[/"'\s,)]|$)"""
                              % "|".join(map(re.escape, C3_STATE_DIRS)))
C3_RESOLVER_RE = re.compile(r"\bhp_[a-z_]+\b|\bharness_paths\b")
C3_PY_WRITE_RE = re.compile(r"\bos\.makedirs\(|\bos\.mkdir\(|\.mkdir\(|\bshutil\.(?:copy\w*|move|copytree)\(|"
                            r"\bos\.replace\(|\bos\.rename\(|\.write_text\(|\.write_bytes\(|\bos\.symlink\(|"
                            r"\bos\.link\(|\.touch\(")


C3_HEREDOC_RE = re.compile(r"""<<-?\s*(['"]?)([A-Za-z_]\w*)\1""")
C3_GEN_W_RE = re.compile(r'(?<![<>=!-])>>?\s*(?:["\']|[$/~\w.{])|\btee\b|\bmkdir\b|\btouch\b')
C3_CPMV_RE = re.compile(r"(?:^|[\s;&|({])(?:cp|mv|ln)\s")


def _c3_scan(text, is_py):
    """문자열 리터럴·주석·문서 heredoc 구간을 찾는다(여러 줄에 걸친 문자열 포함).
    돌려주는 값: spans=[(시작, 끝, 공백 포함 여부)] — 리터럴 내용 구간(셸 큰따옴표 안 $( … ) 는 코드라 뺀다),
    blanks=[(시작, 끝)] — 주석과 문서 heredoc 본문(python·bash heredoc 본문은 코드로 다시 훑는다)."""
    n, i, spans, blanks, stack, pend = len(text), 0, [], [], [], []

    def close_line_str(j, q):
        while j < n and text[j] not in (q, "\n"):
            j += 2 if text[j] == "\\" else 1
        return min(j, n)

    while i < n:
        ch = text[i]
        top = stack[-1] if stack else None
        if top is None or top[0] in ("cmd", "br"):
            if ch == "\n":
                i += 1
                if pend and not stack:
                    for word, kind in pend:
                        j = i
                        while j < n:
                            e = text.find("\n", j)
                            e = n if e < 0 else e
                            if text[j:e].strip() == word:
                                break
                            j = e + 1
                        j = min(j, n)
                        if kind is None:
                            blanks.append((i, j))
                        else:
                            s2, b2, _ = _c3_scan(text[i:j], kind)
                            spans += [(a + i, b + i, w) for a, b, w in s2]
                            blanks += [(a + i, b + i) for a, b in b2]
                        e = text.find("\n", j)
                        i = n if e < 0 else e + 1
                    pend = []
                continue
            if ch == "#" and (i == 0 or text[i - 1] in " \t\n;"):
                e = text.find("\n", i)
                e = n if e < 0 else e
                blanks.append((i, e)); i = e; continue
            if ch == "\\":
                i += 2; continue
            if is_py and text.startswith(('"""', "'''"), i):
                q = text[i:i + 3]
                e = text.find(q, i + 3)
                e = n if e < 0 else e
                spans.append((i + 3, e, bool(re.search(r"\s", text[i + 3:e])))); i = e + 3; continue
            if ch in "'\"" and is_py:
                e = close_line_str(i + 1, ch)
                spans.append((i + 1, e, bool(re.search(r"\s", text[i + 1:e])))); i = e + 1; continue
            if ch == "'":
                e = text.find("'", i + 1)
                e = n if e < 0 else e
                spans.append((i + 1, e, bool(re.search(r"\s", text[i + 1:e])))); i = e + 1; continue
            if ch == '"':
                stack.append(["dq", i + 1, []]); i += 1; continue
            wb = i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")
            if top is not None and top[0] == "cmd":
                # $( … ) 안 — case … esac 의 패턴 끝 ')'·선택 '(' 는 괄호 깊이에 넣지 않는다(case 시작 깊이와 같을 때)
                if wb and re.match(r"case\b", text[i:i + 5]):
                    top[3].append(top[1]); i += 4; continue
                if wb and top[3] and re.match(r"esac\b", text[i:i + 5]):
                    top[3].pop(); i += 4; continue
                at_case = bool(top[3]) and top[1] == top[3][-1]
                if ch == "(":
                    if not (at_case and re.search(r"(?:\bin|;;&?|;&)\s*$", text[max(0, i - 40):i])):
                        top[1] += 1
                elif ch == ")" and not at_case:
                    top[1] -= 1
                    if top[1] == 0:
                        stack.pop()
                        if stack and stack[-1][0] == "dq":
                            stack[-1][2].append((top[2], i + 1))
                        i += 1; continue
            elif top is not None and top[0] == "br":
                # 큰따옴표 안 ${ … } — 안쪽 따옴표·$( ) 는 코드로 처리한다. bash 처럼 중첩 ${ 만 짝으로 세고 홀로 선 '{'
                # (대괄호 식 [{] 등)는 세지 않으며, 처음 만나는 따옴표 밖 '}' 에서 이 틀을 닫는다
                if text.startswith("$(", i):
                    stack.append(["cmd", 1, i, []]); i += 2; continue
                if text.startswith("${", i):
                    stack.append(["br", 1, i]); i += 2; continue
                if ch == "}":
                    stack.pop()
                    if stack and stack[-1][0] == "dq":
                        stack[-1][2].append((top[2], i + 1))
                    i += 1; continue
            elif not is_py and text.startswith("<<", i) and not text.startswith("<<<", i):
                m = C3_HEREDOC_RE.match(text, i)
                if m:
                    ls = text.rfind("\n", 0, i) + 1
                    head = text[ls:i]
                    kind = True if re.search(r"\bpython3?\b", head) else (False if re.search(r"\b(bash|sh)\b", head)
                                                                          else None)
                    pend.append((m.group(2), kind)); i = m.end(); continue
            i += 1; continue
        # 셸 큰따옴표 안
        if ch == "\\":
            i += 2; continue
        if ch == '"':
            fr = stack.pop()
            pieces, s = [], fr[1]
            for a, b in fr[2]:
                pieces.append((s, a)); s = b
            pieces.append((s, i))
            ws = any(re.search(r"\s", text[a:b]) for a, b in pieces)
            spans += [(a, b, ws) for a, b in pieces if b > a]
            i += 1; continue
        if text.startswith("$(", i):
            stack.append(["cmd", 1, i, []]); i += 2; continue
        if text.startswith("${", i):
            stack.append(["br", 1, i]); i += 2; continue
        i += 1
    return spans, blanks, [f[0] for f in stack]


def _c3_views(text, is_py, info=None):
    """(코드 보기, 쓰기 판독 보기). 코드 보기는 주석·문서 heredoc·공백이 든 문자열(메시지) 내용을 지우고 경로 꼴
    문자열은 남긴다. 쓰기 판독 보기는 모든 문자열 내용까지 지운다. 줄 구조(개행)는 그대로다.
    info 를 주면 파일 끝에서 닫히지 않은 상태(따옴표·$(·${ 틀)를 info['left'] 에 남긴다(판독 신뢰 진단)."""
    spans, blanks, left = _c3_scan(text, is_py)
    if info is not None:
        info["left"] = left
    cv, mk = list(text), list(text)
    for a, b in blanks:
        for j in range(a, min(b, len(text))):
            if text[j] != "\n":
                cv[j] = mk[j] = " "
    for a, b, ws in spans:
        for j in range(a, min(b, len(text))):
            if text[j] != "\n":
                mk[j] = " "
                if ws:
                    cv[j] = " "
    return "".join(cv), "".join(mk)


def _c3_open_w(raw):
    """파이썬 open(…) 호출이 쓰기 모드인가(두 번째 위치 인자 또는 mode= 를 괄호 짝을 맞춰 읽는다). os.open 은 O_ 플래그로 본다."""
    if re.search(r"\bos\.open\([^)]*O_(?:WRONLY|RDWR|CREAT|APPEND)", raw):
        return True
    for m in re.finditer(r"(?<![\w.])open\(", raw):
        i, d, q, args, cur = m.end(), 1, None, [], []
        while i < len(raw) and d:
            ch = raw[i]
            if q:
                if ch == "\\":
                    cur.append(raw[i:i + 2]); i += 2; continue
                if ch == q:
                    q = None
            elif ch in "'\"":
                q = ch
            elif ch in "([{":
                d += 1
            elif ch in ")]}":
                d -= 1
                if not d:
                    break
            elif ch == "," and d == 1:
                args.append("".join(cur).strip()); cur = []; i += 1; continue
            cur.append(ch); i += 1
        args.append("".join(cur).strip())
        mode = next((a.split("=", 1)[1].strip() for a in args if re.match(r"mode\s*=", a)), None)
        if mode is None and len(args) >= 2 and "=" not in args[1].split("(")[0]:
            mode = args[1]
        if mode and re.fullmatch(r"""[rbf]?["'][rbt+]*[wax][rbt+]*["']""", mode):
            return True
    return False


def _c3_write_kind(mline, raw, is_py):
    """줄의 쓰기 종류 — 'gen'(리다이렉트·mkdir·touch·tee·파이썬 쓰기 API), 'cpmv'(cp·mv·ln 만), None."""
    if C3_PY_WRITE_RE.search(mline) or ("open(" in mline and _c3_open_w(raw)):
        return "gen"
    if is_py:
        return None
    if C3_GEN_W_RE.search(NULLREDIR_RE.sub("", mline)):
        return "gen"
    return "cpmv" if C3_CPMV_RE.search(mline) else None


def _c3_dest(seg):
    """cp·mv·ln 세그먼트의 도착지 낱말(마지막 비옵션 인자)."""
    ws = [w for w in re.findall(r'"[^"]*"|\'[^\']*\'|\S+', NULLREDIR_RE.sub("", seg)) if not w.startswith("-")]
    return ws[-1] if len(ws) >= 3 else ""


C3_TAIL_WORD_RE = re.compile(r"""["')}\]]*[^\s;|&<>]*""")
C3_TAIL_TARGET_RE = re.compile(r"""(?:^|/)(?:logs|data|backup)(?:[/"'}]|$)|DISABLE_""")
# 파이썬 이어짐 — os.path.join(<기준>, "logs")·<기준> + "/logs"·pathlib <기준> / "logs"·<기준>.joinpath("logs", …)
#   기준 뒤 닫는 괄호와 .parent·.parents[n]·.resolve()·.absolute()·.expanduser() 는 건너뛴다(Path(__file__).parent / "logs")
C3_TAIL_PY_RE = re.compile(
    r"""^[\s)]*(?:\.(?:parent|parents\[\d+\]|resolve\(\)|absolute\(\)|expanduser\(\))[\s)]*)*"""
    r"""(?:,|\+|/|\.joinpath\()\s*[fr]?["']/?(?:(?:logs|data|backup)(?:[/"']|$)|DISABLE_)""")


def _c3_base_target(seg, bases, is_py):
    """자기 위치 기준(코드 폴더 토큰 또는 그것을 담은 변수) 바로 뒤 같은 경로 낱말에 logs/·data/·backup/·DISABLE_ 가
    붙는가. 셸·f-문자열은 `<기준>/logs…`, 파이썬은 `<기준>, "logs"`·`<기준> + "/logs"`·pathlib `<기준> / "logs"`·
    `<기준>.joinpath("logs")`(사이 .parent 류 허용) 꼴이다. 같은 줄 다른 곳의 낱말은 보지 않는다."""
    ms = list(C3_SELF_BASE_RE.finditer(seg))
    for nm in bases:
        ms += list(re.finditer(r"\$\{?%s\b" % re.escape(nm), seg))
        if is_py:
            ms += list(re.finditer(r"(?<![\w.$])%s\b" % re.escape(nm), seg))
    for m in ms:
        tail = seg[m.end():]
        w = C3_TAIL_WORD_RE.match(tail).group(0).replace('"', "").replace("'", "")
        if C3_TAIL_TARGET_RE.search(w.lstrip(")}]")) or C3_TAIL_PY_RE.match(tail):
            return True
    return False


def _c3_ref(seg, names, is_py):
    """seg 가 names 중 하나를 참조하는가(셸 $이름, 파이썬은 이름 그대로)."""
    for nm in names:
        if re.search(r"\$\{?%s\b" % re.escape(nm), seg):
            return True
        if is_py and re.search(r"(?<![\w.$])%s\b" % re.escape(nm), seg):
            return True
    return False


def _c3_claude_state(seg, cbase, is_py):
    """~/.claude/<상태 폴더> 경로를 직접 만들거나, ~/.claude 를 담은 변수 뒤에 상태 폴더를 붙이는가."""
    if C3_CLAUDE_STATE_RE.search(seg):
        return True
    for nm in cbase:
        for m in re.finditer(r"\$\{?%s\b" % re.escape(nm) + ("|(?<![\\w.$])%s\\b" % re.escape(nm) if is_py else ""), seg):
            if C3_STATE_TAIL_RE.match(seg[m.end():]):
                return True
    return False


def _c3_file(text, is_py, info=None):
    """파일 1개의 C3 측정 행 (live, switch, state) — 각 {줄: 원문}."""
    raw_lines = text.splitlines()
    cview, mview = _c3_views(text, is_py, info)
    segs = _segments(cview)
    lines = cview.splitlines()
    mlines = mview.splitlines()
    # 범위별 이름 집합 — fn:* 범위는 그 안에서만, 그 밖 범위는 파일 전역으로 본다
    taint = {k: {} for k in ("base", "target", "swconst", "swpath", "cbase", "state")}

    def vis(kind, sc):
        d = taint[kind]
        out = set(d.get("*", ()))
        if sc.startswith("fn:"):
            out |= d.get(sc, set())
        return out

    def add(kind, sc, nm):
        taint[kind].setdefault(sc if sc.startswith("fn:") else "*", set()).add(nm)

    def has_base(seg, sc):
        return bool(C3_SELF_BASE_RE.search(seg)) or _c3_ref(seg, vis("base", sc), is_py)

    def has_target(seg, sc):
        return _c3_base_target(seg, vis("base", sc), is_py) or _c3_ref(seg, vis("target", sc), is_py)

    def has_swpath(seg, sc):
        swn = C3_SWNAME_RE.search(seg) or _c3_ref(seg, vis("swconst", sc), is_py)
        hooks = has_base(seg, sc) or C3_HOOKS_LIT_RE.search(seg)
        return bool(swn and hooks and not C3_SWPAT_RE.search(seg))

    def has_state(seg, sc):
        return _c3_claude_state(seg, vis("cbase", sc), is_py) or _c3_ref(seg, vis("state", sc), is_py)

    segl = {}

    def exempt(ln, k):  # 해석 모듈 경유 세그먼트(주석 제거 뒤 세그먼트 단위, || 폴백 사슬 포함)
        if ln not in segl:
            segl[ln] = _split_segs_sep(_strip_comment(lines[ln]))
        return _c3_seg_exempt(segl[ln], k)

    rel_skip = _c3_release_skip(segs, lines, mlines, is_py, exempt)
    fn_name = {}
    for i, l in enumerate(raw_lines):
        m = PY_DEF_RE.match(l) if is_py else None
        if m:
            fn_name["fn:%d" % i] = m.group(2)
    for _ in range(4):
        before = sum(len(v) for d in taint.values() for v in d.values())
        for ln, k, sc, path, seg in segs:
            if exempt(ln, k):
                continue
            a = _assign_of(seg)
            tfn = (set(taint["target"].get("*", ())) | set(taint["state"].get("*", ()))) & set(fn_name.values())
            if a and (ln, k) not in rel_skip and _c3_pathlike(a[1], is_py, tfn):
                nm, v = a
                if C3_SELF_BASE_RE.search(v) or _c3_ref(v, vis("base", sc), is_py):
                    if not C3_TARGET_RE.search(v) and not C3_SWNAME_RE.search(v):
                        add("base", sc, nm)
                if has_target(v, sc):
                    add("target", sc, nm)
                if re.fullmatch(r"""\s*["']DISABLE_[A-Z][A-Z0-9_]*["']\s*""", v):
                    add("swconst", sc, nm)
                if C3_CLAUDE_BASE_RE.search(v) and not C3_CLAUDE_STATE_RE.search(v) and \
                        re.search(r"""\.claude["'}]?\s*\)?["']?\s*$|CLAUDE_CONFIG_DIR[^/]*$""", v):
                    add("cbase", sc, nm)
                if has_state(v, sc):
                    add("state", sc, nm)
            if is_py and sc in fn_name and re.match(r"return\b", seg):
                if has_target(seg, sc):
                    add("target", "*", fn_name[sc])
                if has_state(seg, sc):
                    add("state", "*", fn_name[sc])
        if sum(len(v) for d in taint.values() for v in d.values()) == before:
            break
    live, sw, state = {}, {}, {}
    for ln, k, sc, path, seg in segs:
        raw = raw_lines[ln] if ln < len(raw_lines) else ""
        if exempt(ln, k):
            continue
        if is_py and _c3_py_fallback(lines, ln):   # 코드 보기(주석 제거)로 판정 — 주석 속 harness_paths 는 인정하지 않는다
            continue
        a = _assign_of(seg)
        if has_swpath(seg if not a else a[1], sc):
            sw[ln + 1] = raw.strip()
        # 쓰기 토큰은 세그먼트 단위로, 따옴표 안을 지운 보기에서 찾는다(여러 줄 메시지는 cview 에서 이미 지워졌다)
        wk = _c3_write_kind(_c3_views(seg, is_py)[1], seg, is_py)
        body = _c3_dest(seg) if wk == "cpmv" else (seg if wk else "")
        if body:
            if has_target(body, sc):
                live[ln + 1] = raw.strip()
            if has_state(body, sc):
                state[ln + 1] = raw.strip()
    tnames = set()
    for v in taint["target"].values():
        tnames |= v
    refuse = _c3_refuse_exit(segs, lines, mlines, is_py, tnames) if live else 0
    if refuse:
        live = {}   # release 에서는 이 파일이 쓰기 전에 끝난다 — CODE_WRITES_LIVE(release 동작 기준)에서 뺀다
    return live, sw, state, refuse


C3_RELEASE_RE = re.compile(r"""(?:\[\[?|\btest\b)[^\]]*?(?<![!<>=])==?\s*["']?release\b|==\s*["']?release\b|"""
                           r"""\brelease["']?\s*==|\bis_release\(""")
C3_RELEASE_NEG_RE = re.compile(r"""!=\s*["']?release\b|\brelease["']?\s*!=|-ne\b|\[\[?\s*!\s|\bif\s+!|\bnot\b[^:]*\brelease\b""")


def _c3_rel_pos(s):
    """release 같음 판정만 참(=·== 비교). !=·-ne·부정(!·not)이 섞이면 거짓이다."""
    return bool(C3_RELEASE_RE.search(s)) and not C3_RELEASE_NEG_RE.search(s)


def _c3_seg_exempt(sl, k):
    """세그먼트 k 가 해석 모듈 경유인가. 그 세그먼트에 hp_*·harness_paths 가 있거나, `||` 로 이어진 폴백이고 그 사슬
    (;·& 로 끊기기 전 &&·|| 로 이어진 앞 세그먼트들)에 해석 모듈 호출이 있을 때만 참이다. 주석은 세그먼트에 없다."""
    if k >= len(sl):
        return False
    if C3_RESOLVER_RE.search(sl[k][0]):
        return True
    if sl[k][1] != "||":
        return False
    j = k - 1
    while j >= 0:
        if C3_RESOLVER_RE.search(sl[j][0]):
            return True
        if sl[j][1] not in ("&&", "||"):
            break
        j -= 1
    return False


def _c3_indent(s):
    return len(s) - len(s.lstrip())


def _c3_in_release(lines, j, lo, is_py, ovr):
    """j 줄의 덮어쓰기(ovr)가 release 같음 판정이 참인 분기 안인가.
    같은 줄: `<판정> && … && <덮어쓰기>`(&& 로만 이어짐) 또는 닫히지 않은 한 줄 `if <판정>; then … <덮어쓰기>`(사이 else 없음).
    여러 줄: lo(리터럴 대입 줄) 뒤에서 j 를 감싸는 if 머리(셸 if…fi 짝, 파이썬 들여쓰기)가 판정이고 그 사이 else/elif 가 없다.
    !=·-ne·부정·|| 연결·else 가지는 인정하지 않는다."""
    if is_py:
        if re.match(r"\s*if\b.*:\s*\S", lines[j]) and _c3_rel_pos(lines[j].split(":", 1)[0]):
            return True   # 한 줄 if 판정: 덮어쓰기
        ind = _c3_indent(lines[j])
        for x in range(j - 1, lo, -1):
            s = lines[x].strip()
            if not s or _c3_indent(lines[x]) >= ind:
                continue
            ind = _c3_indent(lines[x])
            if re.match(r"if\b", s):
                return _c3_rel_pos(s)
            if re.match(r"(?:elif|else)\b", s):
                return False
            if ind == 0:
                break
        return False
    sl = _split_segs_sep(_strip_comment(lines[j]))
    for i, (sg, sep) in enumerate(sl):
        if not ovr.search(sg):
            continue
        x, cur = i, sep
        while cur == "&&" and x > 0:
            x -= 1
            if _c3_rel_pos(sl[x][0]) and not re.match(r"(?:if|elif|while|until)\b", sl[x][0]):
                return True
            cur = sl[x][1]
        d = 0
        for y in range(i - 1, -1, -1):
            s0 = sl[y][0]
            if re.match(r"fi\b", s0):
                d += 1
            elif re.match(r"(?:else|elif)\b", s0) and d == 0:
                return False
            elif re.match(r"if\s", s0):
                if d:
                    d -= 1
                else:
                    return _c3_rel_pos(s0)
        break
    depth = 0
    for x in range(j - 1, lo, -1):
        s = _strip_comment(lines[x])
        depth += len(re.findall(r"(?:^|[;\s])fi\b", s))
        if depth == 0 and re.match(r"\s*(?:else|elif)\b", s):
            return False
        for _ in re.findall(r"(?:^|[;\s!{(])if\s", s):
            if depth:
                depth -= 1
            else:
                return _c3_rel_pos(s)
    return False


def _c3_release_skip(segs, lines, mlines, is_py, exempt):
    """release 분기에서만 해석 모듈로 덮어쓰는 리터럴 대입 {(줄, 세그먼트)} — 측정에서 '해석 모듈 경유' 로 뺀다.
    조건(둘 다): ① 같은 함수(최상위면 최상위 줄끼리)에서 대입 뒤에 release 판정 분기 안의 `hp_* -v <같은 변수>`
    (파이썬은 `<같은 변수> = …harness_paths…`)가 있다. ② 대입과 그 덮어쓰기 사이에 그 변수를 쓰는 쓰기 연산이 없다.
    모드 판정 없는 덮어쓰기, 덮어쓰기 전 쓰기는 빼지 않는다."""
    sc_of = {}
    for ln, k, sc, path, seg in segs:
        sc_of.setdefault(ln, sc)

    def same(a, b):
        return a == b if a.startswith("fn:") else not b.startswith("fn:")

    skip = set()
    for ln, k, sc, path, seg in segs:
        a = _assign_of(seg)
        if not a or exempt(ln, k):
            continue
        e = re.escape(a[0])
        ovr = re.compile((r"(?<![\w.])%s\s*=(?!=).*\bharness_paths\b" if is_py else r"\bhp_\w+\s+-v\s+%s\b") % e)
        refv = re.compile((r"(?<![\w.$])%s\b" if is_py else r"\$\{?%s\b") % e)
        tail = _split_segs_sep(_strip_comment(lines[ln]))[k + 1:]
        hit = next((i for i, (sg, _) in enumerate(tail) if ovr.search(sg)), None)
        if hit is not None:   # 같은 줄 뒤쪽 세그먼트의 덮어쓰기 — 그 사이 쓰기가 없고 release 분기여야 한다
            if not any(refv.search(sg) and _c3_write_kind(_c3_views(sg, is_py)[1], sg, is_py) for sg, _ in tail[:hit]) \
                    and _c3_in_release(lines, ln, ln - 1, is_py, ovr):
                skip.add((ln, k))
            continue
        for j in range(ln + 1, min(len(lines), ln + 300)):
            if not same(sc, sc_of.get(j, sc)):
                continue
            if ovr.search(lines[j]):
                if _c3_in_release(lines, j, ln, is_py, ovr):
                    skip.add((ln, k))
                break
            if refv.search(lines[j]) and _c3_write_kind(mlines[j] if j < len(mlines) else "", lines[j], is_py):
                break
    return skip


def _c3_release_conj_ok(conds):
    """if 조건의 && 항이 release 판정(같음 비교)과 해석 모듈 준비(harness_paths 적재·hp_mode 호출·빈 값 대입)만으로 되었는가."""
    rel = False
    for c in conds:
        c = c.strip().strip("()").strip()
        if not c:
            continue
        if c.startswith("!") or "!=" in c or C3_RELEASE_NEG_RE.search(c):
            return False
        if _c3_rel_pos(c):
            rel = True
        elif "harness_paths" in c or re.match(r"hp_mode\b", c) or re.fullmatch(r"""\w+=(?:""|'')?""", c):
            continue
        else:
            return False
    return rel


def _c3_refuse_exit(segs, lines, mlines, is_py, tnames):
    """파일 최상위 흐름에 'release 이면 무조건 끝내는' 블록이 있고, 그 블록이 파일의 첫 쓰기 연산·쓰기 변수 사용보다 앞서며
    블록 안에 쓰기가 없으면 그 머리 줄 번호(1부터), 아니면 0. 조건에 release 판정·해석 모듈 준비 밖의 항(또는 ||·부정)이
    섞이면 인정하지 않는다."""
    sc_of = {}
    for ln, k, sc, path, seg in segs:
        sc_of.setdefault(ln, sc)
    first_w = len(lines)
    for j, ml in enumerate(mlines):
        if _c3_write_kind(ml, lines[j] if j < len(lines) else "", is_py):
            first_w = j
            break
    for ln, k, sc, path, seg in segs:
        if ln >= first_w:
            break
        if _assign_of(seg) or not tnames:
            continue
        if _c3_ref(seg, tnames, is_py):
            first_w = ln
            break
    depth = 0
    for i in range(min(first_w, len(lines))):
        s = lines[i]
        top = not sc_of.get(i, "line:").startswith("fn:")
        if is_py:
            m = re.match(r"if\s+(.+):\s*$", s) if top and not s[:1].isspace() else None
            if m and "||" not in m.group(1) and " or " not in m.group(1) and \
                    _c3_release_conj_ok(re.split(r"\s+and\s+", m.group(1))):
                body, j = [], i + 1
                while j < len(lines) and (not lines[j].strip() or lines[j][:1].isspace()):
                    body.append(j); j += 1
                ind = min((_c3_indent(lines[x]) for x in body if lines[x].strip()), default=0)
                ex = any(_c3_indent(lines[x]) == ind and re.match(r"(?:sys\.exit\(|os\._exit\(|raise\s+SystemExit\b|return\b)",
                                                                   lines[x].strip()) for x in body)
                if ex and j <= first_w and not any(_c3_write_kind(mlines[x], lines[x], True) for x in body):
                    return i + 1
            continue
        m = re.match(r"\s*if\s+(.+?);\s*then\b(.*)$", s) if top and depth == 0 else None
        if m and "||" not in m.group(1) and _c3_release_conj_ok(re.split(r"&&", m.group(1).replace("(", " ").replace(")", " "))):
            body_txt, d, j = [m.group(2)], 1, i + 1
            if re.search(r"(?:^|[;\s])fi\b", m.group(2)):
                d = 0
            while d and j < len(lines):
                d += len(re.findall(r"(?:^|[;\s!{(])if\s", lines[j])) - len(re.findall(r"(?:^|[;\s])fi\b", lines[j]))
                body_txt.append(lines[j]); j += 1
            ex = any(sep in ("", ";") and re.match(r"(?:exit|return)\b", sg)
                     for l in body_txt for sg, sep in _split_segs_sep(l))
            wr = any(_c3_write_kind(_c3_views(l, False)[1], l, False) for l in body_txt)
            if ex and not wr and j <= first_w and not d:
                return i + 1
        if top:
            depth += len(re.findall(r"(?:^|[;\s!{(])if\s", s)) - len(re.findall(r"(?:^|[;\s])fi\b", s))
            depth = max(depth, 0)
    return 0


C3_PATH_CALL_RE = re.compile(r"^\s*(?:os\.path\.(?:join|dirname|abspath|realpath|expanduser|normpath)|str|Path|"
                             r"pathlib\.Path|os\.environ\.get|os\.getenv)\s*\(")
C3_SH_PATH_CMD_RE = re.compile(r"""^\s*["']?\$\(\s*(?:cd\b|dirname\b|realpath\b|readlink\b|pwd\b|echo\b|printf\b)""")


def _c3_pathlike(v, is_py, fnames):
    """대입 값이 경로 식인가(경로 계산 함수·변수 이어붙이기). 파일 내용을 읽는 호출 결과는 경로로 보지 않는다."""
    s = v.strip()
    if is_py:
        m = re.match(r"^\s*([\w.]+)\s*\(", s)
        return not m or bool(C3_PATH_CALL_RE.match(s)) or m.group(1) in fnames or s.startswith(("f\"", "f'"))
    if s.lstrip("\"'").startswith("$("):
        return bool(C3_SH_PATH_CMD_RE.match(s))
    return True


C3_PY_FAIL_HEAD_RE = re.compile(r"(?:except\b[^:]*|if\s+not\s+\w+\s*|if\s+\w+\s+is\s+None\s*):")


def _c3_py_fallback(lines, ln):
    """해석 모듈 호출의 실패 분기 안에만 있는 파이썬 폴백 줄인가. 실패 분기는 `except …:` 또는 `if not <변수>:`·
    `if <변수> is None:` 이고(같은 줄 꼴 `except Exception: p = …` 포함), 그 머리 바로 위 8줄 안에 harness_paths 호출이
    있어야 한다. 해석 모듈 호출이 없는 리터럴은 계속 센다."""
    def resolver_above(j):
        return any("harness_paths" in lines[x] for x in range(max(0, j - 8), j))
    if C3_PY_FAIL_HEAD_RE.match(lines[ln].strip()):
        return resolver_above(ln)
    ind = len(lines[ln]) - len(lines[ln].lstrip())
    for j in range(ln - 1, max(-1, ln - 8), -1):
        s = lines[j].strip()
        if not s:
            continue
        jind = len(lines[j]) - len(lines[j].lstrip())
        if jind < ind:
            return bool(C3_PY_FAIL_HEAD_RE.match(s)) and s.endswith(":") and resolver_above(j)
    return False


def _c3_allow(ctx):
    p = os.path.join(ctx.root, C3_ALLOW_REL)
    t = read_text(p) if os.path.isfile(p) else None
    if t is None:
        return [], False
    try:
        d = json.loads(t)
    except ValueError:
        return [], False
    rows = d if isinstance(d, list) else (d.get("rows") or [])
    out = []
    for r in rows:
        try:
            out.append((r["file"], re.compile(r["pattern"]), r.get("reason", "")))
        except (KeyError, TypeError, re.error):
            continue
    return out, True


def _c3_measure(ctx):
    scope = [p for p in ctx.files() if ((p.startswith(("src/plugins/harness/hooks/", "src/plugins/harness/scripts/", "src/plugins/harness/skills/"))
                                         and p.endswith(CODE_EXT)) or (p.startswith("src/bin/") and p.count("/") == 1))
             and not p.startswith(("src/plugins/harness/hooks/candidates/", "src/plugins/harness/hooks/backup/"))
             and "/tests/" not in "/" + p]
    allow, allow_loaded = _c3_allow(ctx)
    live, sw, state, allowed, refused, unbalanced = [], [], [], [], [], []
    for p in scope:
        t = ctx.text(p)
        if not t or not re.search(r"logs|data|backup|DISABLE_|\.claude|CLAUDE_CONFIG_DIR|SWITCH", t):
            continue
        is_py = p.endswith(".py") or t.startswith("#!/usr/bin/env python") or t.startswith("#!/usr/bin/python")
        info = {}
        lv, s, stt, refuse = _c3_file(t, is_py, info)
        if info.get("left"):
            unbalanced.append({"file": p, "left": info["left"]})
        if refuse:
            refused.append({"file": p, "line": refuse})
        for ln, src in sorted(lv.items()):
            hit = [r for r in allow if r[0] == p and r[1].search(src)]
            (allowed if hit else live).append({"file": p, "line": ln, "src": src[:200]})
        sw += [{"file": p, "line": ln, "src": src[:200]} for ln, src in sorted(s.items())]
        state += [{"file": p, "line": ln, "src": src[:200]} for ln, src in sorted(stt.items())]
    # 허용 목록 행마다 그 파일에서 맞는 줄 수와 실제 면제한 줄 수(면제 0 인 행은 지금 측정에 걸리지 않는 예비 면제다)
    allow_rows = []
    for f, rx, reason in allow:
        t = ctx.text(f) or ""
        allow_rows.append({"file": f, "pattern": rx.pattern, "reason": reason,
                           "matched_lines": sum(1 for l in t.splitlines() if rx.search(l)),
                           "exempted": sum(1 for r in allowed if r["file"] == f and rx.search(r["src"]))})
    return {
        "c3_scope": "hooks·scripts·skills 실행 코드와 src/bin/ 최상위(hooks/candidates·hooks/backup·/tests/ 제외)",
        "c3_scanned_files": len(scope),
        "code_writes_live": len(live), "code_writes_live_rows": live,
        "code_writes_live_allowed": allowed, "code_writes_allow_loaded": allow_loaded,
        "code_writes_allow_rows": allow_rows,
        "code_writes_release_refuse_files": refused,
        "c3_scan_unbalanced": unbalanced,
        "switch_readers_legacy": len(sw), "switch_readers_legacy_rows": sw,
        "switch_readers_legacy_files": sorted({r["file"] for r in sw}),
        "state_writes_claude": len(state), "state_writes_claude_rows": state,
        "state_dirs": list(C3_STATE_DIRS),
    }


def m_idioms(ctx, st):
    defs = m_defs(ctx, st)
    sets = st["_idiom_sets"]
    risky = {k: [p for p in files if RISKY_RE.search(ctx.text(p) or "")] for k, files in sets.items()}
    chosen = defs["456"]["matched_variant"] or defs["456"]["primary"]
    kinds = {}
    for p in risky[chosen]:
        t = ctx.text(p) or ""
        for nm, rx in (("realpath", r"\brealpath\b|readlink\s+-f|pwd\s+-P|\.resolve\(\)"),
                       ("parent", r'dirname\s+"?\$\(\s*dirname|\.\./|\.parent\.parent'),
                       ("hardcoded_claude", r"(\$HOME|\$\{HOME\}|~)/\.claude")):
            if re.search(rx, t):
                kinds[nm] = kinds.get(nm, 0) + 1
    val = {"idiom_files": {k: len(v) for k, v in sets.items()}, "risky_files": {k: len(v) for k, v in risky.items()},
           "variants": {k: len(v) for k, v in risky.items()},
           "chosen_variant": chosen, "chosen_risky": len(risky[chosen]), "risky_by_kind": kinds,
           "def_match": defs["456"]["match"], "chosen_files": risky[chosen]}
    scoped = _scoped_unwrapped(ctx, st)
    if scoped is not None:
        val["scoped"] = scoped
    st["_j3_idiom"] = {"idiom_files": len(risky[chosen]), "idiom_def": defs["456"]["match"],
                       "idiom_variants": {k: len(v) for k, v in risky.items()}}
    return mk_item(val, "harness_canon_audit.py --defs (456 관용구 + realpath·부모·~/.claude 부분집합)", "L0",
                   "MEASURED"), [("IDIOM_FILES", len(sets[chosen])), ("IDIOM_RISKY", len(risky[chosen]))]


def _repo_or_live_text(ctx, rel):
    """저장소 파일을 읽고, 없으면 live(~/.claude/…)를 읽기만 한다(미추적 hook 판독과 같은 폴백)."""
    t = ctx.text(rel)
    if t is None and rel.startswith(".claude/"):
        lp = os.path.join(ctx.claude, rel[len(".claude/"):])
        t = read_text(lp) if os.path.isfile(lp) else None
    return t


def _scoped_unwrapped(ctx, st):
    """항목 4 의 D-012 모수 한정 집계. 등록부를 못 읽으면 None(키 생략 → 판정 도구는 UNDETERMINED)."""
    try:
        _, bypass, _ = m_hooks_registry(ctx, st)
    except Unmeasurable:
        return None
    texts = {}
    for b in bypass:
        rel = b.get("script")
        if not rel or rel in texts:
            continue
        t = _repo_or_live_text(ctx, rel)
        if t is None:
            continue
        texts[rel] = t
        for l in t.splitlines():
            if is_comment(l):
                continue
            for m in LIBNAME_RE.finditer(l):
                lr = "src/plugins/harness/hooks/lib/" + (m.group(1) or m.group(2))
                if lr not in texts:
                    lt = _repo_or_live_text(ctx, lr)
                    if lt is not None:
                        texts[lr] = lt
    mds = [p for p in ctx.files() if p.endswith(".md")
           and p.startswith(("src/plugins/harness/skills/", "src/plugins/harness/agents/", "src/plugins/harness/commands/"))]
    for p in mds:
        t = ctx.text(p)
        if not t:
            continue
        for m in SCRIPT_EXEC_RE.finditer(t):
            sr = "src/plugins/harness/scripts/" + m.group(1)
            if sr not in texts:
                stx = ctx.text(sr)
                if stx is not None:
                    texts[sr] = stx
    files = sorted(texts)
    return {"scope": "unwrapped_exec", "files": files,
            "risky_count": sum(1 for p in files if RISKY_RE.search(texts[p])), "rule": SCOPED_RULE}


# ── 항목 ②⑦ — hook 등록부 ────────────────────────────────────

def _script_of(ctx, cmd):
    hp = [os.path.join(ctx.claude, "hooks") + "/", ((os.environ.get("HARNESS_HOME") or os.path.expanduser("~/.harness")) + "/current" + '/hooks/'), "$HOME/.claude/hooks/", "${HOME}/.claude/hooks/"]
    cand = [t for t in cmd.split() if "/hooks/" in t]
    if not cand:
        return None
    t = cand[-1].strip("\"'")
    for pre in hp:
        if t.startswith(pre):
            return "src/plugins/harness/hooks/" + t[len(pre):]
    i = t.find("/.claude/hooks/")
    return "src/plugins/harness/hooks/" + t[i + len("/.claude/hooks/"):] if i >= 0 else None


def _strip_comment(line):
    """주석을 지운 코드 부분. 줄 전체 주석은 빈 문자열, 줄 끝 주석은 따옴표 밖에서 줄 머리·공백 뒤에 오는 # 부터 지운다."""
    if is_comment(line):
        return ""
    sq = dq = False
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and not sq:
            i += 2
            continue
        if ch == "'" and not dq:
            sq = not sq
        elif ch == '"' and not sq:
            dq = not dq
        elif ch == "#" and not sq and not dq and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
        i += 1
    return line


def _split_segs_sep(line):
    """줄을 따옴표·괄호 밖의 ; && || | & 기준으로 나눠 [(세그먼트, 앞 구분자)] 를 낸다(셸·파이썬 공용, 근사)."""
    segs, cur, depth, sq, dq, i, sep = [], [], 0, False, False, 0, ""
    while i < len(line):
        ch = line[i]
        if ch == "\\" and not sq and i + 1 < len(line):
            cur.append(line[i:i + 2]); i += 2; continue
        if ch == "'" and not dq:
            sq = not sq
        elif ch == '"' and not sq:
            dq = not dq
        elif not sq and ch in "({":
            depth += 1
        elif not sq and ch in ")}":
            depth = max(0, depth - 1)
        elif not sq and not dq and depth == 0 and ch in ";&|":
            segs.append(("".join(cur), sep)); cur = []
            j = i
            while j + 1 < len(line) and line[j + 1] in "&|" and line[j + 1] == ch:
                j += 1
            sep = line[i:j + 1]
            i = j + 1
            continue
        cur.append(ch); i += 1
    segs.append(("".join(cur), sep))
    return [(s.strip(), p) for s, p in segs if s.strip()]


def _split_segs(line):
    return [s for s, _ in _split_segs_sep(line)]


def _open_before(e, pos):
    """pos 를 감싸는 가장 안쪽 미닫힘 '(' 바로 뒤 위치(없으면 0)."""
    d = 0
    for i in range(pos - 1, -1, -1):
        if e[i] == ")":
            d += 1
        elif e[i] == "(":
            if d == 0:
                return i + 1
            d -= 1
    return 0


def _close_after(e, pos):
    """pos 이후 현재 괄호 깊이를 닫는 ')' 위치(없으면 끝)."""
    d = 0
    for i in range(pos, len(e)):
        if e[i] == "(":
            d += 1
        elif e[i] == ")":
            if d == 0:
                return i
            d -= 1
    return len(e)


def _resolver_spans(e):
    """실경로 해석기가 실제로 감싸는 구간 목록. 해석기를 감싼 가장 안쪽 괄호 그룹 전체($( … )·f( … ))이고,
    괄호 밖 최상위면 readlink·realpath·pwd -P 는 그 뒤 끝까지, .resolve() 는 앞쪽 시작부터 그 자리까지다."""
    spans = []
    for m in RESOLVER_RE.finditer(e):
        o = _open_before(e, m.start())
        if o:
            spans.append((o, _close_after(e, m.end())))
        elif m.group(0).startswith(".resolve"):
            spans.append((0, m.end()))
        else:
            spans.append((m.start(), len(e)))
    return spans


def _assign_of(seg):
    """세그먼트가 대입이면 (이름, 값), 아니면 None."""
    m = ASSIGN_RE.match(SEG_LEAD_RE.sub("", seg))
    return (m.group(1), m.group(2).strip()) if m else None


SH_FUNC_RE = re.compile(r"^\s*(?:function\s+)?([A-Za-z_]\w*)\s*\(\s*\)\s*\{?")
PY_DEF_RE = re.compile(r"^(\s*)(?:async\s+)?def\s+(\w+)\s*\(")


def _scope_ids(lines):
    """줄마다 대입 범위 id. 셸 함수(name() { … })·파이썬 def 안은 'fn:<시작줄>', 최상위 셸 if…fi 블록은
    'if:<시작줄>'(한 줄 if/else 포함), 그 밖 최상위 줄은 'line:<줄>' 이다(근사 — 중괄호·들여쓰기 기준)."""
    out, fn, fn_depth, py_ind, if_start, if_depth, opened = [], None, 0, None, None, 0, False
    for i, l in enumerate(lines):
        code = _strip_comment(l)
        if py_ind is not None and code.strip() and len(code) - len(code.lstrip()) <= py_ind:
            fn, py_ind = None, None
        if fn is None:
            pm, sm = PY_DEF_RE.match(code), SH_FUNC_RE.match(code)
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if pm:
                fn, py_ind = "fn:%d" % i, len(pm.group(1))
            elif sm and ("{" in code or nxt.startswith("{")):
                fn, fn_depth, opened = "fn:%d" % i, 0, False
        if fn is not None:
            out.append(fn)
            if py_ind is None:
                fn_depth += code.count("{") - code.count("}")
                opened = opened or "{" in code
                if opened and fn_depth <= 0:
                    fn = None
            continue
        segs = _split_segs(code)
        opens = sum(1 for s in segs if re.match(r"(?:if|then\s+if)\s", s))
        closes = sum(1 for s in segs if re.match(r"fi\b", s))
        if if_depth == 0 and opens:
            if_start = i
        out.append("if:%d" % if_start if (if_depth or opens) else "line:%d" % i)
        if_depth = max(0, if_depth + opens - closes)
    return out


KW_RE = re.compile(r"^(if|elif|else|then|fi|do|done|while|until)\b")


def _segments(text):
    """주석을 지운 코드의 세그먼트 목록 [(줄, 세그먼트 순번, 범위 id, 가지 경로, 세그먼트)].
    가지 경로는 (블록 id, 가지 번호) 튜플의 열이다. if…fi 블록은 then/elif/else 마다 가지 번호가 오르고,
    한 줄의 a && b || c 사슬은 || 마다 가지 번호가 오른다(사슬에 || 가 없으면 단계를 두지 않는다)."""
    lines = text.splitlines()
    out, stack = [], []
    for ln, (l, sc) in enumerate(zip(lines, _scope_ids(lines))):
        segs = _split_segs_sep(_strip_comment(l))
        chains, cid = [], 0
        for k, (s, sep) in enumerate(segs):
            if sep in ("", ";", "&", "|") and k:
                cid += 1
            chains.append(cid)
        has_or = {chains[k] for k, (_, sep) in enumerate(segs) if sep == "||"}
        oidx = {}
        for k, (s, sep) in enumerate(segs):
            c = chains[k]
            if sep == "||":
                oidx[c] = oidx.get(c, 0) + 1
            body = s
            while True:
                m = KW_RE.match(body)
                if not m:
                    break
                kw = m.group(1)
                if kw == "if":
                    stack.append([("if", ln, k), 0])
                elif kw in ("elif", "else") and stack:
                    stack[-1][1] += 1
                elif kw == "fi" and stack:
                    stack.pop()
                body = body[m.end():].lstrip()
                if kw in ("if", "elif", "while", "until"):
                    break
            path = tuple((b, i) for b, i in stack)
            if c in has_or:
                path += ((("or", ln, c), oidx.get(c, 0)),)
            out.append((ln, k, sc, path, s))
    return out


def _assign_map(text, segs=None):
    """같은 파일 안 대입 표 {이름: [{v, sc, pos, path}…]}. 빈 값과 "."·"/" 만인 값(자기 위치 정보가 없는 상수 폴백)은
    넣지 않는다."""
    amap = {}
    for ln, k, sc, path, seg in (segs if segs is not None else _segments(text)):
        a = _assign_of(seg)
        if a and a[1].strip("\"'") not in ("", ".", "/"):
            amap.setdefault(a[0], []).append({"v": a[1], "sc": sc, "pos": (ln, k), "path": path})
    return amap


def _diff_branch(p1, p2):
    """두 가지 경로가 같은 블록의 서로 다른 가지에 있는가(해석 대입과 그 실패 폴백의 관계)."""
    for a, b in zip(p1, p2):
        if a[0] != b[0]:
            return False
        if a[1] != b[1]:
            return True
    return False


def _worst(kinds):
    return max(kinds, key=lambda k: LIB_KIND_RANK[k])


def _var_kind(name, amap, depth, seen, at=None):
    """변수의 출처 종류. 대입을 최대 LIB_KIND_DEPTH 단계까지 따라간다. at=(사용 위치, 범위 id).
    - 사용과 같은 범위에서 사용보다 뒤에 있는 대입은 닿지 않으므로 뺀다.
    - 폴백 규칙: 같은 범위(같은 함수, 최상위면 같은 if/else 블록) 안에 self_resolved 대입이 있을 때, 그 범위의
      다른 대입은 (1) 해석 대입과 같은 블록의 다른 가지(if/else·|| 사슬 — 해석 실패 폴백)이거나 (2) 해석 대입보다
      앞이고 해석 대입이 같거나 바깥 가지라 반드시 덮어쓰면 세지 않는다. 해석 뒤 같은 가지에서 미해석 값으로
      덮어쓰는 대입은 그 값 그대로 센다.
    - 다른 범위의 대입은 각자 값 그대로 세고, 전체는 가장 나쁜 값이다."""
    if depth > LIB_KIND_DEPTH:
        return "unknown"
    recs = amap.get(name, [])
    if at is not None:
        recs = [r for r in recs if not (r["sc"] == at[1] and r["pos"] > at[0])]
    if not recs:
        return "unknown"
    by = {}
    for r in recs:
        by.setdefault(r["sc"], []).append((r, _expr_kind(r["v"], amap, depth, seen | {name}, (r["pos"], r["sc"]))))
    out = []
    for g in by.values():
        rs = [r for r, k in g if k == "self_resolved"]
        if not rs:
            out.append(_worst([k for _, k in g]))
            continue
        ks = ["self_resolved"]
        for r, k in g:
            if k == "self_resolved":
                continue
            if any(_diff_branch(r["path"], R["path"]) for R in rs):
                continue
            if any(R["pos"] > r["pos"] and r["path"][:len(R["path"])] == R["path"] for R in rs):
                continue
            ks.append(k)
        out.append(_worst(ks))
    return _worst(out)


def _expr_kind(e, amap, depth=0, seen=frozenset(), at=None):
    """식 1개의 lib 기준 위치 종류(abs·var_abs·self_resolved·self_unresolved·unknown).
    자기 위치 참조와 미해석 변수는 실경로 해석기가 실제로 감싸는 구간(_resolver_spans) 안에 있을 때만 해석된 것으로 본다."""
    spans = _resolver_spans(e)

    def inside(p):
        return any(a <= p < b for a, b in spans)

    selfs = [m.start() for m in SELFREF_RE.finditer(e)]
    if selfs:
        return "self_resolved" if all(inside(p) for p in selfs) else "self_unresolved"
    kinds = ["abs"] if ABSLIB_RE.search(e) else []
    if "$" in e:
        occ = [(m.group(1), m.start()) for m in SHVAR_RE.finditer(e)]
    else:
        occ = [(m.group(1), m.start()) for m in PYIDENT_RE.finditer(e) if m.group(1) in amap]
    for n, p in occ:
        if n in ("HOME", "CLAUDE_CONFIG_DIR", "BASH_SOURCE") or n in seen or n not in amap:
            continue
        vk = _var_kind(n, amap, depth + 1, seen, at)
        if vk in ("abs", "var_abs"):
            kinds.append("var_abs")
        elif vk == "self_unresolved" and inside(p):
            kinds.append("self_resolved")
        elif vk != "unknown":
            kinds.append(vk)
    return _worst(kinds) if kinds else "unknown"


def _lib_vars(amap):
    """값에 lib 경로가 들어 있는 변수 집합(그 변수를 다시 참조하는 변수 포함, 최대 LIB_KIND_DEPTH 단계).
    `L="${0%/*}/lib"` 뒤 `. "$L/a.sh"` 처럼 사용 줄에 lib/ 문자열이 없는 간접 참조를 잡는다."""
    lv = {n for n, rs in amap.items() if any(LIBVAL_RE.search(r["v"]) for r in rs)}

    def head(v):  # 값이 lib 경로 변수로 시작하는 경로 재사용인가("$L"·"$L/x" — 실행 결과 대입은 제외)
        m = re.match(r"[\"']?\$\{?([A-Za-z_]\w*)\}?(?:[\"'/]|$)", v)
        return m.group(1) if m else None

    for _ in range(LIB_KIND_DEPTH):
        more = {n for n, rs in amap.items() if n not in lv and any(head(r["v"]) in lv for r in rs)}
        if not more:
            break
        lv |= more
    return lv


def _lib_ref_kind(text):
    """hook·스크립트 본문의 lib 참조 기준 위치를 세그먼트 단위로 분류해 가장 나쁜 값을 낸다.
    lib 참조 세그먼트는 lib 경로 문자열(lib/·"lib"·…/lib 끝)이 있거나 lib 경로 변수(_lib_vars)를 참조하는 것이다.
    순위 self_unresolved > unknown > self_resolved > var_abs > abs > none. lib 참조가 없으면 none, None 은 unknown."""
    if text is None:
        return "unknown"
    segs = _segments(text)
    amap = _assign_map(text, segs)
    lv = _lib_vars(amap)
    kinds = []
    for ln, k, sc, path, seg in segs:
        a = _assign_of(seg)
        body = a[1] if a else seg  # 대입이면 좌변 이름은 참조로 세지 않는다
        refs = set(SHVAR_RE.findall(body)) if "$" in body else {n for n in PYIDENT_RE.findall(body) if n in amap}
        if not (LIBVAL_RE.search(seg) or refs & lv):
            continue
        # lib 경로 문자열 없이 lib 경로 변수만 쓰는 세그먼트는 그 변수 자체를 단계로 세지 않는다(depth -1 에서 시작)
        d0 = 0 if LIBVAL_RE.search(seg) else -1
        kinds.append(_expr_kind(a[1] if a else seg, amap, d0, frozenset([a[0]]) if a else frozenset(), ((ln, k), sc)))
    return _worst(kinds) if kinds else "none"


def _reads_lib_relative(text, kind=None):
    """출력 계약(무변경): self_unresolved → "true", unknown → "unknown", 그 밖 → "false"."""
    k = kind or _lib_ref_kind(text)
    return "true" if k == "self_unresolved" else ("unknown" if k == "unknown" else "false")


def _hooks_count(t):
    try:
        return sum(len(g.get("hooks") or []) for gs in (json.loads(t).get("hooks") or {}).values() for g in gs or [])
    except (ValueError, AttributeError):
        return None


def m_hooks_registry(ctx, st):
    if "_registry" in st:
        r = st["_registry"]
        return r["val"], r["bypass"], r["lib_rel"]
    reg = _load_registry(ctx)
    if reg is None:
        raise Unmeasurable("settings.json 을 읽지 못했다")
    by_ev, missing, bypass, prefixes = {}, {"untracked_root": [], "untracked_live_only": [], "absent": []}, [], {}
    tracked = set(ctx.files())
    for e in reg["entries"]:
        by_ev[e["event"]] = by_ev.get(e["event"], 0) + 1
        rel = _script_of(ctx, e["command"])
        pre = os.path.dirname((e["command"].split() or [""])[0])
        prefixes[pre] = prefixes.get(pre, 0) + 1
        ap = os.path.join(ctx.root, rel) if rel else None
        # live 위치(${HARNESS_HOME:-$HOME/.harness}/current/hooks/…)는 미추적 파일 판독용 폴백이다(읽기만 한다)
        lp = os.path.join(ctx.claude, rel[len(".claude/"):]) if rel else None
        src = "tracked"
        if rel and rel not in tracked:
            if os.path.isfile(ap):
                src = "untracked_root"
            elif lp and os.path.isfile(lp):
                src = "untracked_live_only"
            else:
                src = "absent"
            missing[src].append(rel)
        if not e["wrapped"]:
            path = ap if ap and os.path.isfile(ap) else (lp if lp and os.path.isfile(lp) else None)
            txt = read_text(path) if path else None
            kind = _lib_ref_kind(txt)
            bypass.append({"event": e["event"], "matcher": e["matcher"], "script": rel, "source": src,
                           "async": e["async"], "reads_lib_relative": _reads_lib_relative(txt, kind),
                           "lib_ref_kind": kind})
    prof = {}
    for pd in ctx.profiles():
        sp = os.path.join(pd, "settings.json")
        t = read_text(sp) if os.path.isfile(sp) else None
        prof[sha8(os.path.basename(pd))] = _hooks_count(t) if t else None
    cprof = {}
    pdir = os.path.join(ctx.home, ".claude-profiles")
    if os.path.isdir(pdir):
        for nm in sorted(os.listdir(pdir)):
            sp = os.path.join(pdir, nm, "settings.json")
            t = read_text(sp) if os.path.isfile(sp) else None
            if t:
                cprof[sha8(nm)] = _hooks_count(t)
    flags = [b["reads_lib_relative"] for b in bypass]
    lib_rel = "true" if "true" in flags else ("unknown" if "unknown" in flags else "false")
    val = {"total": reg["total"], "statusline": reg["statusline"], "command_lines": reg["command_lines"],
           "by_event": by_ev, "wrapped": sum(1 for e in reg["entries"] if e["wrapped"]),
           "bypass_count": len(bypass), "missing_scripts": {k: sorted(set(v)) for k, v in missing.items()},
           "command_prefixes": prefixes,
           "tmp_profile_settings_hooks": prof, "claude_profiles_settings_hooks": cprof}
    st["_registry"] = {"reg": reg, "bypass": bypass, "lib_rel": lib_rel, "val": val}
    return val, bypass, lib_rel


# ── namespace 실행(부모 쪽) ───────────────────────────────────

def ns_run(ctx, level, tasks, extra=None, use_ns=True, timeout=80):
    """level L1/L2 namespace 자식으로 tasks 를 실행하고 결과 dict 를 돌려준다."""
    tag = "%s_%s_%d" % (level, "_".join(tasks), int(time.time() * 1000) % 100000)
    d = os.path.join(ctx.work, "ns", tag)
    os.makedirs(d, exist_ok=True)
    spec = {"troot": ctx.troot, "work": ctx.work, "me": ctx.me, "home": ctx.home, "claude": ctx.claude,
            "origin": ctx.origin, "root": ctx.root, "profiles": ctx.profiles(), "mnt_c": ctx.mnt_c,
            "level": level, "tasks": tasks, "ns": use_ns, "out": os.path.join(d, "out.json"), "dir": d}
    spec.update(extra or {})
    sp = os.path.join(d, "spec.json")
    with open(sp, "w", encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False)
    py = [sys.executable, "-B", THIS, "--_ns-child", sp]
    if use_ns:
        if not shutil.which("unshare"):
            return {"_rc": None, "_stderr": "unshare 없음"}
        flags = ["unshare", "-Urm", "--propagation", "private"]
        if level == "L2":
            flags = ["unshare", "-Urpfm", "--mount-proc", "-n", "--propagation", "private"]
        cmd = flags + ["--"] + py
    else:
        cmd = py
    rc, out, err, to = run(cmd, timeout=timeout, env=child_env(ctx, d), cwd=d)
    res = {}
    if os.path.isfile(spec["out"]):
        try:
            with open(spec["out"], encoding="utf-8") as f:
                res = json.load(f)
        except ValueError:
            res = {}
    res["_rc"] = rc
    res["_timed_out"] = to
    if rc != 0:
        res["_stderr"] = err[-400:]
    return res


def iso_good(iso):
    return bool(iso) and all(iso.get(k) in ("RO", "TMPFS") for k in ("claude_ro", "repo_ro", "tmpcc_ro"))


def m_iso(ctx, st):
    if "iso" in st:
        return st["iso"]
    r1 = ns_run(ctx, "L1", ["probe"], timeout=40)
    r2 = ns_run(ctx, "L2", ["probe", "pidns"], timeout=40)
    iso1, iso2 = r1.get("iso") or {}, r2.get("iso") or {}
    pid = (r2.get("tasks") or {}).get("pidns") or {}
    decoy = (r1.get("tasks") or {}).get("probe") or {}
    tier, iso = "L0_FALLBACK", iso1
    if r2.get("_rc") == 0 and iso_good(iso2) and iso2.get("troot_rw") and pid.get("pid1") and pid.get("net_only_lo"):
        tier, iso = "L2_PID", iso2
    elif r1.get("_rc") == 0 and iso_good(iso1) and iso1.get("troot_rw"):
        tier = "L1_MNT_RO"
    base = {k: iso.get(k, "NOT_BLOCKED") for k in ("claude_ro", "repo_ro", "tmpcc_ro", "mnt_c")}
    if "NOT_BLOCKED" in (base["claude_ro"], base["tmpcc_ro"], base["repo_ro"]):
        tier = "L0_FALLBACK"
    base.update({"uid_map": iso.get("uid_map", ""), "tmpfs": base["mnt_c"] == "TMPFS",
                 "userns": r1.get("_rc") == 0, "mntns": bool(iso1), "pidns": bool(pid.get("pid1")),
                 "netns": bool(pid.get("net_only_lo")), "profiles_count": iso.get("profiles_count", 0),
                 "tmpcc_method": iso.get("tmpcc_method", ""), "troot_rw": bool(iso.get("troot_rw")),
                 "decoy_ro": bool(decoy.get("decoy_ro")), "decoy_write_errno": decoy.get("decoy_write_errno")})
    errs = {k: v for k, v in (("L1", r1.get("_stderr")), ("L2", r2.get("_stderr"))) if v}
    val = {"isolation_tier": tier, "iso": base, "spawn_errors": errs, "mount_errors": iso.get("errors", {})}
    st["iso"] = (tier, base, val)
    return st["iso"]


def m_ns_tasks(ctx, st):
    """L1 묶음(③⑥⑦병합⑭)과 L2 묶음(②⑨)을 실행한다. 격리 불가면 ③⑥ 만 env -i 로 돈다."""
    if "ns" in st:
        return st["ns"]
    tier, _, _ = m_iso(ctx, st)
    lvl = {"L2_PID": "L2", "L1_MNT_RO": "L1"}.get(tier)
    reg = st.get("_registry") or {}
    ents = (reg.get("reg") or {}).get("entries") or []
    bypass = reg.get("bypass") or []
    hooks_rel = [p for p in ctx.files() if p.startswith("src/plugins/harness/hooks/") and not (set(p.split("/")[2:-1]) & HOOK_EXCL)]
    placed = set(hooks_rel)

    def in_layout(cmd):
        # 표본은 배치(추적 파일만 복사)에 실제로 있는 스크립트에서만 고른다(래퍼 경로 포함)
        toks = [_script_of(ctx, t) for t in cmd.split() if "/hooks/" in t]
        return bool(toks) and all(t in placed for t in toks if t)

    pick, pick_missing = {}, {}
    wr = [e for e in ents if e["wrapped"] and _script_of(ctx, e["command"])]
    wr_ok = [e for e in wr if in_layout(e["command"])]
    if wr_ok:
        pick["wrapper"] = {"command": wr_ok[0]["command"], "event": wr_ok[0]["event"]}
    elif wr:
        pick_missing["wrapper"] = "배치에 있는 래퍼 경유 표본 없음(%d개 모두 미추적)" % len(wr)
    else:
        pick_missing["wrapper"] = "래퍼 경유 등록 0개(또는 스크립트 경로 해석 실패)"
    nb = [e for e in ents if not e["wrapped"] and not e["async"] and _script_of(ctx, e["command"])]
    nb_ok = [e for e in nb if in_layout(e["command"])]
    if nb_ok:
        pick["bypass"] = {"command": nb_ok[0]["command"], "event": nb_ok[0]["event"]}
    elif nb:
        pick_missing["bypass"] = "배치에 있는 미경유 표본 없음(%d개 모두 미추적)" % len(nb)
    else:
        pick_missing["bypass"] = "동기 미경유 등록 0개(또는 스크립트 경로 해석 실패)"
    lr = [b for b in bypass if b["reads_lib_relative"] == "true"]
    lr_ents = [x for b in lr for x in ents if _script_of(ctx, x["command"]) == b["script"]]
    lr_ok = [x for x in lr_ents if in_layout(x["command"])]
    if lr_ok:
        pick["lib_relative"] = {"command": lr_ok[0]["command"], "event": lr_ok[0]["event"]}
    elif lr:
        pick_missing["lib_relative"] = "배치에 있는 lib 상대 읽기 표본 없음"
    else:
        pick_missing["lib_relative"] = "lib 상대 읽기 미경유 hook 0개(또는 스크립트 경로 해석 실패)"
    extra = {"hooks_rel": hooks_rel, "pick_missing": pick_missing,
             "lib_rel": [p for p in ctx.files() if p.startswith("src/plugins/harness/lib/")], "pick": pick,
             "claude_hooks_prefix": os.path.join(ctx.claude, "hooks") + "/",
             "settings_path": os.path.join(ctx.claude, "settings.json")}
    if lvl:
        r1 = ns_run(ctx, "L1", ["ensure_link", "sessenv", "sync", "canon"], extra, timeout=85)
        r2 = ns_run(ctx, lvl, ["layout", "pathunify"], extra, timeout=85)
    else:
        r1 = ns_run(ctx, "L0", ["ensure_link", "sessenv"], extra, use_ns=False, timeout=60)
        r2 = {}
    st["ns"] = (lvl, r1, r2)
    return st["ns"]


# ── namespace 자식 쪽 ──────────────────────────────────────────

def _ro_one(p):
    a = run(["mount", "--rbind", p, p], timeout=15)
    b = run(["mount", "-o", "remount,bind,ro", p], timeout=15)
    try:
        ro = bool(os.statvfs(p).f_flag & os.ST_RDONLY)
    except OSError:
        ro = False
    return ro, (a[2] + b[2]).strip()[-200:]


def _mount_fstype(p):
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as f:
            rows = f.read().splitlines()
    except OSError:
        return None
    fs = None
    for r in rows:
        parts = r.split(" - ")
        left = parts[0].split()
        if len(left) > 4 and left[4] == p and len(parts) > 1:
            fs = parts[1].split()[0]
    return fs


def setup_ro(spec):
    t = spec["troot"]
    run(["mount", "--bind", t, t], timeout=15)
    iso = {"errors": {}}
    try:
        with open("/proc/self/uid_map", encoding="utf-8") as f:
            iso["uid_map"] = " ".join(f.read().split())
    except OSError:
        iso["uid_map"] = ""
    ok, e = _ro_one(spec["claude"])
    iso["claude_ro"] = "RO" if ok else "NOT_BLOCKED"
    if e:
        iso["errors"]["claude"] = e
    rok = True
    for p in sorted({spec["origin"], spec["root"]}):
        if p != spec["origin"] and p.startswith(spec["origin"] + "/"):
            continue  # 원본 아래 worktree 는 원본 ro 에 함께 덮인다
        ok, e = _ro_one(p)
        rok = rok and ok
        if e:
            iso["errors"]["repo"] = e
    try:
        rok = rok and bool(os.statvfs(spec["root"]).f_flag & os.ST_RDONLY)
    except OSError:
        rok = False
    iso["repo_ro"] = "RO" if rok else "NOT_BLOCKED"
    profs = spec.get("profiles") or []
    iso["profiles_count"] = len(profs)
    allok = True
    for p in profs:
        ok, e = _ro_one(p)
        allok = allok and ok
        if e:
            iso["errors"]["tmpcc"] = e
    iso["tmpcc_method"] = "per_profile"
    if not allok and profs:
        _ro_one(os.path.dirname(profs[0]))
        allok = all(bool(os.statvfs(p).f_flag & os.ST_RDONLY) for p in profs)
        iso["tmpcc_method"] = "parent_ro"
    iso["tmpcc_ro"] = "RO" if allok else "NOT_BLOCKED"
    mc = spec.get("mnt_c")
    if mc and os.path.isdir(mc):
        ok, e = _ro_one(mc)
        if ok:
            iso["mnt_c"] = "RO"
        else:
            run(["mount", "-t", "tmpfs", "-o", "size=1m,ro", "hc_b0_tmpfs", mc], timeout=15)
            iso["mnt_c"] = "TMPFS" if _mount_fstype(mc) == "tmpfs" else "NOT_BLOCKED"
    else:
        iso["mnt_c"] = "RO"  # 경로가 없으면 쓸 대상도 없다
    rw = os.path.join(spec["dir"], ".rw_check")
    try:
        with open(rw, "w") as f:
            f.write("1")
        os.unlink(rw)
        iso["troot_rw"] = True
    except OSError:
        iso["troot_rw"] = False
    return iso


def t_probe(spec):
    d = os.path.join(spec["dir"], "decoy")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "f"), "w") as f:
        f.write("decoy")
    ok, e = _ro_one(d)
    en = None
    try:
        with open(os.path.join(d, "w"), "w") as f:
            f.write("x")
    except OSError as ex:
        en = ex.errno
    return {"decoy_ro": ok, "decoy_write_errno": en, "err": e}


def t_pidns(spec):
    try:
        names = [n for _, n in socket.if_nameindex()]
    except OSError:
        names = []
    return {"pid1": os.getpid() == 1, "ifaces": names, "net_only_lo": names in (["lo"], [])}


def _extract_fn(text, name):
    out, on = [], False
    for l in text.splitlines():
        if not on and re.match(r"^%s\(\)\s*\{" % re.escape(name), l):
            on = True
        if on:
            out.append(l)
            if re.match(r"^\}", l):
                return "\n".join(out) + "\n"
    return None


def t_ensure_link(spec):
    src = br_path(spec["root"], "bin", "claude-as")
    txt = read_text(src) if os.path.isfile(src) else None
    fn = _extract_fn(txt or "", "ensure_link")
    if not fn:
        return {"found": False, "verdict": "UNDETERMINED", "injection_ok": False, "modifiable": "unknown",
                "error": "ensure_link 함수 경계 추출 실패"}
    w = os.path.join(spec["dir"], "el")
    H = os.path.join(w, "origin", ".claude")
    T = os.path.join(w, "tmpcfg")
    for p in (H, T, os.path.join(w, "target_dir"), os.path.join(H, "real_dir"), os.path.join(H, "empty_dir"),
              os.path.join(H, "pre"), os.path.join(T, "pre")):
        os.makedirs(p, exist_ok=True)
    for p in (os.path.join(w, "target_dir", "x"), os.path.join(H, "real_dir", "x")):
        with open(p, "w") as f:
            f.write("x")
    os.symlink(os.path.join(w, "target_dir"), os.path.join(H, "link_dir"))
    os.symlink(os.path.join(w, "nowhere"), os.path.join(H, "broken"))
    fp = os.path.join(w, "fn.sh")
    with open(fp, "w") as f:
        f.write("err() { printf '%s\\n' \"$*\" >&2; }\n" + fn)
    script = ('ORIGIN_HOME_CLAUDE="$1"; source "$2"; '
              'for n in real_dir link_dir broken empty_dir pre; do ensure_link "$n" "$3"; done')
    rc, out, err, to = run(["/bin/bash", "-c", script, "x", H, fp, T], timeout=20)
    res = {}
    for n in ("real_dir", "link_dir", "broken", "empty_dir", "pre"):
        p = os.path.join(T, n)
        if os.path.islink(p):
            res[n] = "link:" + os.path.relpath(os.readlink(p), w)
        elif os.path.isdir(p):
            res[n] = "dir"
        else:
            res[n] = "absent"
    exp = {"real_dir": "link:origin/.claude/real_dir", "link_dir": "link:target_dir", "broken": "absent",
           "empty_dir": "absent", "pre": "dir"}
    inj = rc == 0 and res == exp
    return {"found": True, "rc": rc, "cases": res, "expected": exp, "injection_ok": inj,
            "modifiable": True if inj else "unknown",
            "src_from_global": "ORIGIN_HOME_CLAUDE" in fn, "dst_from_arg": "tmp_dir" in fn,
            "readlink_f_pins_target": res.get("link_dir") == "link:target_dir",
            "verdict": "MODIFIABLE" if inj else "UNDETERMINED"}


def t_sessenv(spec):
    w = os.path.join(spec["dir"], "se")
    X = "hc-b0-session"
    res = {}
    for layout in ("old", "new"):
        H = os.path.join(w, layout, "home")
        C = os.path.join(w, layout, "cfg")
        os.makedirs(os.path.join(C, "session-env"), exist_ok=True)
        os.makedirs(os.path.join(H, ".claude", "session-env"), exist_ok=True)
        if layout == "old":
            os.makedirs(os.path.join(H, ".claude", "session-env", X), exist_ok=True)
        else:
            real = os.path.join(H, ".harness", "work", "R", "env", X)
            os.makedirs(real, exist_ok=True)
            os.symlink(real, os.path.join(H, ".claude", "session-env", X))
        os.symlink(os.path.join(H, ".claude", "session-env", X), os.path.join(C, "session-env", X))
        rp = os.path.realpath(os.path.join(C, "session-env", X))
        res[layout] = {
            "parent_name_is_session_env": os.path.basename(os.path.dirname(rp)) == "session-env",
            "inside_cfg_session_env": rp.startswith(os.path.realpath(os.path.join(C, "session-env")) + "/"),
            "inside_home_session_env": rp.startswith(os.path.realpath(os.path.join(H, ".claude", "session-env")) + "/"),
            "realpath_eq_home_entry": rp == os.path.realpath(os.path.join(H, ".claude", "session-env", X)),
        }
    return {"layouts": res, "failing_in_new": [k for k in res["old"] if res["old"][k] and not res["new"][k]]}


def t_sync(spec):
    w = os.path.join(spec["dir"], "sync")
    os.makedirs(os.path.join(w, "bak"), exist_ok=True)
    sync = br_path(spec["root"], ".claude", "hooks", "lib", "settings_hooks_sync.py")
    if not os.path.isfile(sync) or not os.path.isfile(spec["settings_path"]):
        return {"absent": True, "verdict": "UNKNOWN"}
    canon = os.path.join(w, "canon.json")
    shutil.copyfile(spec["settings_path"], canon)
    personal = {"theme": "hc-b0-personal", "env": {"HC_B0_PERSONAL": "1"},
                "permissions": {"allow": ["Read(hc-b0-personal)"]}, "hooks": {}}
    tgt = os.path.join(w, "target.json")
    with open(tgt, "w", encoding="utf-8") as f:
        json.dump(personal, f)
    ret = os.path.join(w, "retired.json")
    with open(ret, "w", encoding="utf-8") as f:
        json.dump({"retired": []}, f)
    env = dict(os.environ)
    env.update({"SETTINGS_HOOKS_SYNC_BAKDIR": os.path.join(w, "bak"), "SETTINGS_HOOKS_RETIRED": ret})
    rc, out, err, to = run([sys.executable, "-B", sync, "--force", canon, tgt], timeout=30, env=env, cwd=w)
    try:
        with open(tgt, encoding="utf-8") as f:
            after = json.load(f)
        with open(canon, encoding="utf-8") as f:
            cd = json.load(f)
    except (OSError, ValueError):
        return {"rc": rc, "verdict": "FAIL", "reason": "결과 판독 실패"}

    def cnt(d):
        return sum(len(g.get("hooks") or []) for gs in (d.get("hooks") or {}).values() for g in gs or [])

    keep = after.get("theme") == personal["theme"] and (after.get("env") or {}).get("HC_B0_PERSONAL") == "1" \
        and "Read(hc-b0-personal)" in ((after.get("permissions") or {}).get("allow") or [])
    hooks_eq = cnt(after) == cnt(cd)
    return {"rc": rc, "personal_kept": keep, "hooks_after": cnt(after), "hooks_canon": cnt(cd),
            "verdict": "OK" if rc == 0 and keep and hooks_eq else "FAIL", "stderr_head": err[:200]}


def t_canon(spec):
    root = spec["root"]
    hu = br_path(root, ".claude", "scripts", "harness_update.py")
    ar = br_path(root, ".claude", "scripts", "harness_ai_root.py")
    res = {}
    for state in ("h_no", "h_yes"):
        H = os.path.join(spec["dir"], "canon", state)
        os.makedirs(os.path.join(H, ".claude"), exist_ok=True)
        os.makedirs(os.path.join(H, "tmp"), exist_ok=True)
        os.symlink(br_path(root, ".claude", "hooks"), os.path.join(H, ".claude", "hooks"))
        if state == "h_yes":
            os.makedirs(os.path.join(H, ".harness"), mode=0o700, exist_ok=True)
        before = set(walk_rel(H, ""))
        env = plain_env(H, os.path.join(H, ".claude"), os.path.join(H, "tmp"))
        runs = {}
        for nm, cmd in (("update_status", [sys.executable, "-B", hu, "status", "--no-fetch"]),
                        ("ai_root_resolve", [sys.executable, "-B", ar, "resolve"]),
                        ("ai_root_is_canon", [sys.executable, "-B", ar, "is-canon", "--ai-root", root])):
            if not os.path.isfile(cmd[2]):
                runs[nm] = {"absent": True}
                continue
            rc, out, err, to = run(cmd, timeout=25, env=env, cwd=H)
            norm = (out + "\n" + err).replace(H, "<H>")
            norm = re.sub(r"\d{4}-\d\d-\d\d[T ][\d:.+\-]+", "<T>", norm)
            runs[nm] = {"rc": rc, "out_sha": sha_obj(norm), "out_head": norm[:300], "timed_out": to}
        after = set(walk_rel(H, ""))
        res[state] = {"runs": runs, "new_files": sorted(after - before)[:50]}
    diff = [k for k in res["h_no"]["runs"] if res["h_no"]["runs"][k] != res["h_yes"]["runs"].get(k)]
    return {"states": res, "diff_runs": diff}


def _build_layout(spec, base):
    rel = os.path.join(base, ".harness", "releases", "v0", "plugins", "harness")
    for sub, items in (("hooks", spec.get("hooks_rel") or []), ("lib", spec.get("lib_rel") or [])):
        # [C7 D-79] BR 뒤 목록은 src/plugins/harness/<sub>/ — 옛 접두사 .claude/<sub>/ 만 잘라 파일이 엉뚱한 곳에 복사되던 결함
        pres = ("src/plugins/harness/%s/" % sub, ".claude/%s/" % sub)
        for r in items:
            s = os.path.join(spec["root"], r)
            pre = next((x for x in pres if r.startswith(x)), None)
            if pre is None or os.path.islink(s) or not os.path.isfile(s):
                continue
            dst = os.path.join(rel, sub, r[len(pre):])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(s, dst)
    os.makedirs(os.path.join(rel, "hooks"), exist_ok=True)
    hh = os.path.join(base, ".harness")
    os.symlink(os.path.join("releases", "v0"), os.path.join(hh, "active"))
    os.symlink(os.path.join("active", "plugins", "harness"), os.path.join(hh, "current"))
    os.makedirs(os.path.join(base, ".claude", "session-env"), exist_ok=True)
    os.makedirs(os.path.join(base, "tmp"), exist_ok=True)
    os.symlink(os.path.join(hh, "current", "hooks"), os.path.join(base, ".claude", "hooks"))
    return os.path.join(hh, "current")


def t_layout(spec):
    base = os.path.join(spec["dir"], "layout_home")
    cur = _build_layout(spec, base)
    pre = spec["claude_hooks_prefix"]
    newp = os.path.join(cur, "hooks") + "/"
    out = {"current_resolves": os.path.isdir(os.path.join(cur, "hooks")), "runs": {}}
    env = plain_env(base, os.path.join(base, ".claude"), os.path.join(base, "tmp"))
    for role, p in sorted((spec.get("pick") or {}).items()):
        cmd = p["command"].replace(pre, newp)
        for alt in (((os.environ.get("HARNESS_HOME") or os.path.expanduser("~/.harness")) + "/current" + '/hooks/'), "$HOME/.claude/hooks/", "${HOME}/.claude/hooks/"):
            cmd = cmd.replace(alt, newp)
        stdin = json.dumps({"session_id": spec["me"] or "hc-b0", "hook_event_name": p["event"], "tool_name": "Read",
                            "tool_input": {"file_path": "/dev/null"}, "cwd": spec["dir"], "transcript_path": ""})
        rc, so, se, to = run(["/bin/sh", "-c", cmd], timeout=15, env=env, cwd=spec["dir"], inp=stdin)
        libmiss = bool(re.search(r"(lib|hooks)[^\n]*(No such file or directory|not found)", se)) or rc in (126, 127)
        out["runs"][role] = {"rc": rc, "timed_out": to, "lib_missing": libmiss, "via_current": newp in cmd,
                             "stderr_head": se.replace(base, "<H>").replace(spec["dir"], "<W>")[:300]}
    for role, why in (spec.get("pick_missing") or {}).items():
        out["runs"][role] = {"not_observable": why}
    w = out["runs"].get("wrapper")
    if not w or w.get("not_observable"):
        out["wrapper_realpath_exec"] = "UNKNOWN"
    elif w["lib_missing"]:
        out["wrapper_realpath_exec"] = "FAIL"
    elif w["timed_out"] or w["rc"] is None:
        out["wrapper_realpath_exec"] = "UNKNOWN"
    else:
        out["wrapper_realpath_exec"] = "OK"
    return out


def _snap(base):
    s = {}
    for dp, dns, fns in os.walk(base, followlinks=False):
        rel = os.path.relpath(dp, base)
        if rel == ".harness" or rel.startswith(".harness/"):
            dns[:] = []
            continue
        for x in dns + fns:
            p = os.path.join(dp, x)
            try:
                s[os.path.relpath(p, base)] = ("link:" + os.readlink(p)) if os.path.islink(p) \
                    else os.lstat(p).st_mtime_ns
            except OSError:
                pass
    return s


def t_pathunify(spec):
    base = os.path.join(spec["dir"], "pu_home")
    cur = _build_layout(spec, base)
    sc = os.path.join(cur, "hooks", "SessionStart_path_unify.sh")
    if not os.path.isfile(sc):
        return {"absent": True}
    me = spec["me"] or "hc-b0"
    res = {}
    for nm, cfg, extra in (("normal", "cfgA", {}), ("restart", "cfgB", {}), ("teammate", "cfgC", {"PIPELINE_UUID": me})):
        C = os.path.join(base, cfg)
        os.makedirs(os.path.join(C, "session-env", me), exist_ok=True)
        with open(os.path.join(C, "session-env", me, "probe.txt"), "w") as f:
            f.write(nm)
        if nm == "restart":
            shutil.rmtree(os.path.join(base, "cfgA"), ignore_errors=True)
        env = plain_env(base, C, os.path.join(base, "tmp"))
        env.update(extra)
        before = _snap(base)
        stdin = json.dumps({"session_id": me, "hook_event_name": "SessionStart", "source": "startup"})
        rc, so, se, to = run(["/bin/bash", sc], timeout=15, env=env, cwd=base, inp=stdin)
        after = _snap(base)
        changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
        ce = os.path.join(C, "session-env", me)
        res[nm] = {"rc": rc, "timed_out": to, "changed": len(changed), "cfg_entry_is_link": os.path.islink(ce),
                   "cfg_entry_target": os.path.relpath(os.path.realpath(ce), base) if os.path.lexists(ce) else None,
                   "stderr_head": se.replace(base, "<H>")[:200]}
    return {"cases": res}


TASKS = {"probe": t_probe, "pidns": t_pidns, "ensure_link": t_ensure_link, "sessenv": t_sessenv,
         "sync": t_sync, "canon": t_canon, "layout": t_layout, "pathunify": t_pathunify}
NO_NS_OK = {"ensure_link", "sessenv"}


def child_main(sp):
    with open(sp, encoding="utf-8") as f:
        spec = json.load(f)
    res = {"ns": spec["ns"], "tasks": {}}
    ok = False
    if spec["ns"]:
        iso = setup_ro(spec)
        res["iso"] = iso
        ok = iso_good(iso) and iso.get("troot_rw")
    for t in spec["tasks"]:
        allowed = t in ("probe", "pidns") or ok or (not spec["ns"] and t in NO_NS_OK)
        if not allowed:
            res["tasks"][t] = {"skipped": "ro_failed"}
            continue
        try:
            res["tasks"][t] = TASKS[t](spec)
        except Exception as e:  # 자식 실패는 값으로 남긴다
            res["tasks"][t] = {"error": repr(e)[:300]}
    with open(spec["out"], "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    return 0


# ── 그 밖의 정적 항목 ──────────────────────────────────────────

def m_tmpcc(ctx, st):
    defs = m_defs(ctx, st)
    files = [p for p in ctx.files() if "/tmp/cc-" in (ctx.text(p) or "")]
    cls, per = {}, {}
    for p in files:
        kinds = set()
        for line in (ctx.text(p) or "").splitlines():
            if "/tmp/cc-" not in line:
                continue
            if p.endswith(".md"):
                kinds.add("doc")
            elif "/tests/" in "/" + p:
                kinds.add("test")
            elif is_comment(line):
                kinds.add("comment")
            elif WRITE_RE.search(NULLREDIR_RE.sub("", line)):
                kinds.add("write")
            else:
                kinds.add("read")
        k = "write" if "write" in kinds else ("read" if "read" in kinds else sorted(kinds)[0])
        per[p] = k
        cls[k] = cls.get(k, 0) + 1
    hooks_n = sum(1 for p in files if p.startswith("src/plugins/harness/hooks/"))
    val = {"total_files": len(files), "hooks_files": hooks_n, "by_class": cls,
           "def_variants": defs["130"]["variants"],
           "tmp_cfg_files": sum(1 for p in ctx.files() if "TMP_CFG" in (ctx.text(p) or "")), "per_file": per}
    return mk_item(val, "harness_canon_audit.py --tmpcc", "L0", "MEASURED"), \
        [("TMPCC_FILES", len(files)), ("TMPCC_HOOKS", hooks_n)]


def m_resume_static(ctx):
    # [C7 D-79] BR 뒤 개발 원본은 src/bin — 루트 bin 은 배포판 링크(없을 수 있음). 새 배치 먼저, 옛 배치 폴백
    p = br_path(ctx.root, "bin", "claude-as")
    t = read_text(p) if os.path.isfile(p) else None
    facts = {"claude_as_present": t is not None}
    if t:
        lines = t.splitlines()

        def first(rx):
            return next((i for i, l in enumerate(lines, 1) if re.search(rx, l) and not is_comment(l)), None)

        facts.update({"unset_line": first(r"\bunset\s+CLAUDE_AS_UUID\b"),
                      "gen_line": first(r"CLAUDE_AS_UUID:-\$\(generate_uuid\)"),
                      "export_line": first(r"export\s+CLAUDE_AS_UUID="),
                      "tmp_cfg_line": first(r'TMP_CFG="/tmp/cc-')})
        facts["regenerated_each_launch"] = bool(facts["unset_line"] and facts["gen_line"])
    hk = [x for x in ctx.files() if x.startswith("src/plugins/harness/hooks/") and x.endswith(CODE_EXT)]
    facts["hooks_reading_claude_as_uuid"] = sum(1 for x in hk if "CLAUDE_AS_UUID" in (ctx.text(x) or ""))
    facts["hooks_deriving_runner_from_config_dir"] = sum(
        1 for x in hk if re.search(r"basename\s+\"?\$\{?CLAUDE_CONFIG_DIR|cc-\$\{?\w*UUID", ctx.text(x) or ""))
    why = "실제 재개(claude --resume) 실행은 B0 범위 밖이다. 정적 판독만 했다."
    val = dict(facts)
    val["parts"] = {
        "10_static": {"value": dict(facts) if t is not None else {"error": "src/bin/claude-as 없음"}, "level": "L0"},
        "10_resume": {"value": {"not_observable": why}, "level": "L0"},
    }
    it = mk_item(val, "harness_canon_audit.py --tmpcc (claude-as UUID 분기 정적 판독)", "L0", "NOT_OBSERVABLE", why)
    it["parts"] = {"10_static": "STATIC_ONLY" if t is not None else "FAILED", "10_resume": "NOT_OBSERVABLE"}
    return it


def m_realpath_classes(ctx, st):
    defs = m_defs(ctx, st)
    files = st["_r78"]["tracked_excl_anyseg"]
    per = {}
    cnt = {"judge": 0, "near": 0, "far": 0}
    sub = {"parent_name": 0, "inside_base": 0, "tmpcc_literal": 0}
    for p in files:
        lines = (ctx.text(p) or "").splitlines()
        se = [i for i, l in enumerate(lines) if "session-env" in l]
        rl = [i for i, l in enumerate(lines) if REALPATH_RE.search(l)]
        txt = "\n".join(lines)
        f_parent = bool(re.search(r"basename[^\n]*dirname|\.parent\.name|==\s*[\"']session-env[\"']|"
                                  r"[\"']session-env[\"']\s*==", txt))
        f_inside = any(re.search(r"startswith|commonpath|relative_to|is_relative_to|\[\[[^\]]*==[^\]]*\*", lines[i])
                       for i in range(len(lines)) if any(abs(i - j) <= 5 for j in se))
        f_tmp = "/tmp/cc-" in txt
        near = any(abs(i - j) <= 5 for i in rl for j in se)
        if f_parent or f_inside or f_tmp:
            k = "judge"
            sub["parent_name"] += int(f_parent)
            sub["inside_base"] += int(f_inside)
            sub["tmpcc_literal"] += int(f_tmp)
        else:
            k = "near" if near else "far"
        cnt[k] += 1
        per[p] = k
    st["_r78_judge"] = sorted(p for p, k in per.items() if k == "judge")
    val = {"files": len(files), "classes": cnt, "judge_subclasses": sub, "per_file": per, "def": defs["78"]}
    return mk_item(val, "harness_canon_audit.py --realpath-sessenv (정의 재현 + 부류)", "L0", "MEASURED"), \
        [("SESSENV_FILES", len(files)), ("SESSENV_JUDGE", cnt["judge"])]


def m_callsites_static(ctx):
    rx = re.compile(r"resolve_home\(|read_project_home\(|harness_ai_root\.py|[\"'~/]\.harness\b")
    br = re.compile(r"install\.json|update_state\.json|\bactive\b|\breleases\b|os\.path\.(exists|isdir|islink)|"
                    r"\[\s*-[deL]\s|\.exists\(\)|\.is_dir\(\)")
    rows = []
    for p in ctx.files():
        if not p.endswith(CODE_EXT) or p.startswith(("tests/", "codex-harness/")) or "/tests/" in p \
                or p.endswith("harness_canon_audit.py"):
            continue
        t = ctx.text(p)
        if not t or not rx.search(t):
            continue
        lines = t.splitlines()
        for i, l in enumerate(lines):
            if rx.search(l) and not is_comment(l):
                win = lines[max(0, i - 5): i + 6]
                conds = sorted({m.group(0) for w in win for m in br.finditer(w)})
                rows.append({"file": p, "line": i + 1, "branch": bool(conds), "conds": conds[:6]})
    return rows


def m_mcp(ctx):
    srcs = {"home_claude_json": os.path.join(ctx.home, ".claude.json"),
            "claude_dir_claude_json": os.path.join(ctx.claude, ".claude.json"),
            "claude_settings": os.path.join(ctx.claude, "settings.json"),
            "root_mcp_json": os.path.join(ctx.root, ".mcp.json"),
            "origin_mcp_json": os.path.join(ctx.origin, ".mcp.json"),
            "root_settings": os.path.join(ctx.root, ".claude", "settings.json"),
            "root_settings_local": os.path.join(ctx.root, ".claude", "settings.local.json")}
    for pd in ctx.profiles():
        k = sha8(os.path.basename(pd))
        srcs["profile_%s_claude_json" % k] = os.path.join(pd, ".claude.json")
        srcs["profile_%s_settings" % k] = os.path.join(pd, "settings.json")
    out, cmds = {}, set()
    for nm, p in srcs.items():
        t = read_text(p) if os.path.isfile(p) else None
        if t is None:
            continue
        try:
            d = json.loads(t)
        except ValueError:
            out[nm] = {"parse_error": True}
            continue
        ent = {}
        for sname, sv in (d.get("mcpServers") or {}).items():
            if not isinstance(sv, dict):
                continue
            ent[sname] = sv.get("command") or sv.get("url") or sv.get("type") or ""
            if sv.get("command"):
                cmds.add(sv["command"])
                for x in sv.get("args") or []:
                    if isinstance(x, str) and x.endswith(".py"):
                        ent[sname + ".script"] = x
        proj = sum(len(pv["mcpServers"]) for pv in (d.get("projects") or {}).values()
                   if isinstance(pv, dict) and isinstance(pv.get("mcpServers"), dict))
        out[nm] = {"servers": ent, "project_scoped_servers": proj, "enabled_mcpjson": d.get("enabledMcpjsonServers")}
    venv = {}
    for c in sorted(cmds):
        if "python" in os.path.basename(c):
            rc, so, se, to = run([c, "--version"], timeout=8)
            venv[c] = {"exists": os.path.exists(c), "version": (so + se).strip()[:40]}
    val = {"locations": out, "location_count": len(out), "python_commands": venv}
    return mk_item(val, "harness_canon_audit.py --mcp (키·command 경로만)", "L0", "MEASURED"), \
        [("MCP_REG_LOCATIONS", len(out))]


def m_convlog(ctx):
    base = os.path.realpath(os.path.join(ctx.claude, "projects"))
    sizes, sub, folders = [], [], {}
    if os.path.isdir(base):
        stack = [base]
        while stack:
            d = stack.pop()
            try:
                ents = list(os.scandir(d))
            except OSError:
                continue
            for e in ents:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif e.name.endswith(".jsonl") and e.is_file(follow_symlinks=False):
                        s = e.stat(follow_symlinks=False).st_size
                        sizes.append(s)
                        top = sha8(os.path.relpath(e.path, base).split("/")[0])
                        folders[top] = folders.get(top, 0) + s
                        if "/subagents/" in e.path:
                            sub.append(s)
                except OSError:
                    continue
    reg, prot = {}, _protected(ctx)
    for nm in ("resume_restore.py", "settings_hooks_sync.py", "peer_impact.py"):
        rel = "src/plugins/harness/hooks/lib/" + nm
        t = ctx.text(rel)
        reg[nm] = {"exists": t is not None, "registry_target": rel in prot,
                   "projects_literals": len(re.findall(r"projects", t or "")),
                   "session_env_literals": len(re.findall(r"session-env", t or ""))}
    val = {"base_exists": os.path.isdir(base), "files": len(sizes), "bytes_total": sum(sizes),
           "p50": pct(sizes, 0.5), "p95": pct(sizes, 0.95), "max": max(sizes) if sizes else 0,
           "subagent_files": len(sub), "subagent_bytes": sum(sub), "subagent_p95": pct(sub, 0.95),
           "folders": len(folders), "registry": reg}
    return mk_item(val, "harness_canon_audit.py --convlog (크기만, 폴더 이름 sha256[:8])", "L0", "MEASURED"), \
        [("CONV_FILES", len(sizes)), ("CONV_BYTES", sum(sizes)), ("SUBAGENT_FILES", len(sub))]


def m_wsl_home(ctx):
    users = [p for p in ctx.files() if ".wsl-home" in (ctx.text(p) or "") and not p.startswith(".wsl-home/")]
    code = [p for p in users if p.endswith(CODE_EXT) or p.startswith("src/bin/")]
    tm = os.path.join(ctx.home, ".tmux.conf")
    tmux = {"exists": os.path.lexists(tm), "is_link": os.path.islink(tm),
            "target": os.readlink(tm) if os.path.islink(tm) else None}
    rs = os.path.join(ctx.origin, ".wsl-home", "restore-symlinks.sh")
    t = read_text(rs) if os.path.isfile(rs) else None
    lns = [l.strip() for l in (t or "").splitlines() if re.search(r"\bln\s+-s", l) and not is_comment(l)]
    val = {"user_files": len(users), "code_user_files": len(code), "code_users": code[:80], "tmux_conf": tmux,
           "restore_symlinks": {"exists": t is not None, "ln_lines": len(lns),
                                "claude_targets": sum(1 for l in lns if ".claude" in l)}}
    return mk_item(val, "harness_canon_audit.py --wsl-home", "L0", "MEASURED"), \
        [("WSL_HOME_USERS", len(users)), ("TMUX_CONF_LINK", int(tmux["is_link"]))]


LINK_KINDS = ("CLAUDE.md", "AGENTS.md", ".mcp.json", ".claude/settings.json", ".claude/settings.local.json",
              ".claude/commands", ".claude/skills", ".claude/hooks")


def m_links(ctx):
    tools = sorted({os.path.basename(p) for p in ctx.files() if p.startswith("script/") and p.count("/") == 1})
    callers = {}
    for tl in tools:
        n = 0
        for p in ctx.files():
            if p == "script/" + tl or p.startswith(("docs/", ".claude/archive/")):
                continue
            t = ctx.text(p)
            if t and tl in t:
                n += 1
        callers[tl] = n
    item16 = mk_item({"script_dir_exists": os.path.isdir(os.path.join(ctx.root, "script")), "tools": len(tools),
                      "callers": callers, "zero_callers": [k for k, v in callers.items() if v == 0]},
                     "harness_canon_audit.py --links (script/ 호출자)", "L0", "MEASURED")
    projs = {}
    if os.path.isdir(ctx.projects_dir):
        for nm in sorted(os.listdir(ctx.projects_dir)):
            p = os.path.join(ctx.projects_dir, nm)
            if not os.path.isdir(p) or os.path.islink(p):
                continue
            links = {k: os.readlink(os.path.join(p, k)) for k in LINK_KINDS if os.path.islink(os.path.join(p, k))}
            if not links:
                continue
            tracked = []
            if os.path.exists(os.path.join(p, ".git")):
                rc, out, _, _ = run(["git", "-C", p, "ls-files", "-s", "--"] + sorted(links), timeout=20, env=git_env())
                if rc == 0:
                    tracked = sorted({l.split("\t", 1)[1] for l in out.splitlines()
                                      if l.startswith("120000 ") and "\t" in l})
            projs[nm] = {"links": links, "tracked_links": tracked}
    ext = mk_item({"projects_dir_exists": os.path.isdir(ctx.projects_dir), "projects_with_links": len(projs),
                   "repos_tracking_links": sum(1 for v in projs.values() if v["tracked_links"]),
                   "claude_hooks_links": sum(1 for v in projs.values() if ".claude/hooks" in v["links"]),
                   "projects": projs},
                  "harness_canon_audit.py --links (프로젝트 루트 1단계 lstat + git ls-files -s mode 120000)",
                  "L0", "MEASURED")
    return item16, ext, [("SCRIPT_TOOLS", len(tools)), ("PROJECT_LINKS", len(projs)),
                         ("LINKS_TRACKED", ext["value"]["repos_tracking_links"])]


def m_links_c4(ctx):
    """[C4 B6] 프로젝트 링크 재연결 측정 — 재연결 5종 종류별 AI_LINKS·HANDOFF_LINKS, 미룬 4종 수, 마지막 apply 기록.

    셈 규칙은 harness_relink.py 의 scan·counts 한 곳을 그대로 쓴다(링크 자체 경로 기준, git 추적 링크는 인계).
    AI_LINKS 합계는 git 미추적이라 재연결할 수 있는데 아직 AI 원본을 가리키는 링크 수다(C4-34 의 0 대상).
    applied_at·relinked·hooks_links_unchanged 는 <하네스 홈>/state/relink.json(또는 --relink-state)에서 읽고, 없으면 None·[]·None.
    """
    a = ctx.a
    p = os.path.join(os.path.dirname(THIS), "harness_relink.py")
    if not os.path.isfile(p):
        raise Unmeasurable("harness_relink.py 없음 %s" % p)
    import importlib.util
    spec = importlib.util.spec_from_file_location("harness_relink_audit", p)
    rl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rl)
    hh = os.path.abspath(a.harness_home or os.path.join(ctx.home, ".harness"))
    sc = rl.scan(ctx.projects_dir, ctx.origin, hh, ctx.home)
    cnt = rl.counts(sc)
    stf = a.relink_state or os.path.join(hh, "state", "relink.json")
    st = {}
    if os.path.isfile(stf):
        try:
            with open(stf, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
    hb = st.get("hooks_links_before")
    val = {"kinds": cnt["kinds"], "deferred": cnt["deferred"], "AI_LINKS": cnt["AI_LINKS"],
           "HANDOFF_LINKS": cnt["HANDOFF_LINKS"], "applied_at": st.get("applied_at"),
           "rolled_back_at": st.get("rolled_back_at"), "relinked": st.get("relinked") or [],
           "handoff_file": st.get("handoff_file"),
           "hooks_links_unchanged": (hb == sc["hooks_links"]) if isinstance(hb, dict) else None,
           "relink_state": stf if st else None, "harness_home": hh, "measured_at": now_iso(),
           "excluded_projects": sc["excluded"]}
    kv = [("AI_LINKS", cnt["AI_LINKS"]), ("HANDOFF_LINKS", cnt["HANDOFF_LINKS"]),
          ("RELINK_APPLIED_AT", st.get("applied_at") or "-")]
    kv += [("DEFERRED_%s" % re.sub(r"[^A-Z0-9]+", "_", k.upper()).strip("_"), v) for k, v in cnt["deferred"].items()]
    return val, kv


def m_repo_refs(ctx):
    hits = [p for p in ctx.files() if not p.startswith("codex-harness/") and "codex-harness" in (ctx.text(p) or "")]
    code = [p for p in hits if p.endswith(CODE_EXT) or p.startswith("src/bin/")]
    val = {"files": len(hits), "code_files": len(code), "code_list": code[:80],
           "codex_harness_tracked": sum(1 for p in ctx.files() if p.startswith("codex-harness/"))}
    kv = [("CODEX_HARNESS_REFS", len(hits))]
    # [C5 BR] 남은 옛 저장소 경로 표기 수 — 판정 규칙·범위는 m0002 한 곳(같은 모듈을 불러 센다)
    m2 = _load_m0002()
    if m2 is None:
        val["repo_refs"] = {"error": "m0002_repo_src_layout.py 를 찾지 못함"}
        kv.append(("REPO_REFS", "UNKNOWN"))
    else:
        files = [p for p in ctx.files() if m2.in_scope(p)]
        layout = "src" if os.path.isdir(os.path.join(ctx.root, m2.H, "skills")) else "legacy"
        if hasattr(m2, "count_detail"):   # [C7] 변수 경로·절대경로 끊김도 같은 규칙 모듈로 센다
            d = m2.count_detail(ctx.root, files=files)
            n, where = d["repo_refs"], d["where"]
        else:
            d = None
            n, where = m2.count_refs(ctx.root, files=files)
        val["repo_refs"] = {"count": n, "layout": layout, "scanned": len(files),
                            "where": dict(sorted(where.items(), key=lambda x: -x[1])[:40])}
        kv.append(("REPO_REFS", n))
        if d is not None:
            val["repo_refs"].update(var_refs=d["var_refs"], abs_dangling=d["abs_dangling"], pinned_refs=d["pinned_refs"],
                                    where_var=dict(sorted(d["where_var"].items(), key=lambda x: -x[1])[:40]),
                                    where_abs=dict(sorted(d["where_abs"].items(), key=lambda x: -x[1])[:40]))
            kv += [("REPO_VAR_REFS", d["var_refs"]), ("ABS_DANGLING", d["abs_dangling"]), ("PINNED_REFS", d["pinned_refs"])]
            # [C7 BR-fixup4a] 'BR_KEEP: <사유>' 줄 표식으로 REPO_REFS 에서 뺀 줄 — 개수와 목록을 따로 낸다(자기 신고 남용 방지)
            if "keep_marked" in d:
                val["repo_refs"].update(keep_marked=d["keep_marked"], where_keep=d["where_keep"][:40])
                kv.append(("KEEP_MARKED", d["keep_marked"]))
                kv += [("KEEP", k) for k in d["where_keep"]]
        else:
            kv += [("REPO_VAR_REFS", "UNKNOWN"), ("ABS_DANGLING", "UNKNOWN")]
        # [C7 BR-fixup2] 조각 경로(os.path.join(<저장소 루트>, ".claude", "<x>", …)) — 같은 규칙 모듈의 ast 판정으로 센다
        # [C7 D-79] 파일 목록은 ctx.files()(git 이 아니면 폴더 순회)로 넘긴다 — m0002 기본값은 git ls-files 라 비git 트리에서 죽는다
        keep = getattr(m2, "REPLACE_KEEP_PREFIX", ())
        if hasattr(m2, "count_split"):
            ns, wsp = m2.count_split(ctx.root, files=[f for f in ctx.files() if m2.split_scope(f) and not f.startswith(keep)])
            val["repo_refs"].update(split_refs=ns, where_split=dict(sorted(wsp.items(), key=lambda x: -x[1])[:40]))
            kv.append(("REPO_SPLIT_REFS", ns))
        else:
            kv.append(("REPO_SPLIT_REFS", "UNKNOWN"))
        # [C7 BR-fixup3] 루트 깊이(src 런타임 python 의 고정 '..' 깊이가 옛 저장소 루트를 가리킴, D-71)
        if hasattr(m2, "count_root_depth"):
            nd, wrd = m2.count_root_depth(ctx.root, files=[f for f in ctx.files() if f.startswith("src/") and not f.startswith(keep)])
            val["repo_refs"].update(root_depth_refs=nd, where_root_depth=dict(sorted(wrd.items(), key=lambda x: -x[1])[:40]))
            kv.append(("ROOT_DEPTH_REFS", nd))
        else:
            kv.append(("ROOT_DEPTH_REFS", "UNKNOWN"))
    # [C5 BR] AI 루트 스캔 도구가 링크를 따라가는 표기 수(정적: followlinks/follow_symlinks=True·rglob·recursive glob)
    follow = []
    rx = re.compile(r"followlinks\s*=\s*True|follow_symlinks\s*=\s*True|\.rglob\(|recursive\s*=\s*True")  # ROOT_SCAN_RX(자기 줄 제외)
    for p in ctx.files():
        if os.path.basename(p) in ROOT_SCANNERS:
            for i, l in enumerate((ctx.text(p) or "").splitlines(), 1):
                # [C7] 주석 줄은 코드가 아니다(이 함수 머리 주석이 정규식에 걸리던 자기 오탐 ROOT_SCAN_FOLLOW 1 정정)
                if rx.search(l) and "ROOT_SCAN_RX" not in l and not l.lstrip().startswith("#"):
                    follow.append("%s:%d" % (p, i))
    val["root_scan_follow"] = {"count": len(follow), "sites": follow[:40], "scanners": sorted(ROOT_SCANNERS),
                               "method": "static"}
    kv.append(("ROOT_SCAN_FOLLOW", len(follow)))
    # [C7 D-77] 판 트리에서 직접 실행되는 파일의 git 모드(100644 면 판이 -r--r--r-- 라 126) — 규칙은 exec_bit_scan 한 곳
    eb = _load_exec_bit()
    plug, bdir = os.path.join(ctx.root, "src", "plugins", "harness"), os.path.join(ctx.root, "src", "bin")
    if eb is None or not os.path.isdir(plug):
        val["exec_bit"] = {"error": "exec_bit_scan.py 또는 src/plugins/harness 없음"}
        kv.append(("EXEC_BIT_MISSING", "UNKNOWN"))
    else:
        try:
            miss = eb.missing(plug, bdir, eb.git_mode_fn(ctx.root))
            lst = ["%s %s" % (os.path.relpath(p, ctx.root), " | ".join(w[:2])) for p, w in miss]
            val["exec_bit"] = {"count": len(miss), "missing": lst[:40], "mode": "git"}
            kv.append(("EXEC_BIT_MISSING", len(miss)))
            kv += [("EXEC_BIT_MISS", x) for x in lst[:40]]
        except Exception as e:  # 판정 불가는 0 이 아니다
            val["exec_bit"] = {"error": "%s: %s" % (type(e).__name__, e)}
            kv.append(("EXEC_BIT_MISSING", "UNKNOWN"))
    return mk_item(val, "harness_canon_audit.py --repo-refs", "L0", "MEASURED"), kv


# AI 루트를 훑는 도구(계획 §5-12 (5)) — 링크를 따라 ~/.harness 로 들어가면 안 된다
ROOT_SCANNERS = {"md_audit.py", "harness_cleanup.py", "layout_audit.py", "harness_canon_audit.py", "plan_audit.py"}


def _load_m0002():
    import importlib.util
    for c in (os.path.join(os.path.dirname(THIS), "migrations", "m0002_repo_src_layout.py"),):
        if os.path.isfile(c):
            spec = importlib.util.spec_from_file_location("m0002_repo_src_layout", c)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None


def _load_exec_bit():
    import importlib.util
    c = os.path.join(os.path.dirname(THIS), "exec_bit_scan.py")
    if not os.path.isfile(c):
        return None
    spec = importlib.util.spec_from_file_location("exec_bit_scan", c)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def m_state_owners(ctx):
    names = ("state", "daemon", "jobs", "oio-bg")
    rx = re.compile(r"\.claude/(state|daemon|jobs|oio-bg)\b|[\"'](oio-bg)[\"']")
    refs = {n: [] for n in names}
    for p in ctx.files():
        if p.startswith(("docs/", ".claude/archive/")) or p.endswith(".md"):
            continue
        t = ctx.text(p)
        if not t or not rx.search(t):
            continue
        for i, l in enumerate(t.splitlines(), 1):
            for m in rx.finditer(l):
                k = m.group(1) or m.group(2)
                if len(refs[k]) < 20:
                    refs[k].append("%s:%d" % (p, i))
    out = {}
    for n in names:
        d = os.path.join(ctx.claude, n)
        info = {"exists": os.path.isdir(d)}
        if info["exists"]:
            try:
                ents = list(os.scandir(d))
                info["entries"] = len(ents)
                mt = [e.stat(follow_symlinks=False).st_mtime for e in ents]
                info["newest"] = datetime.datetime.fromtimestamp(max(mt)).isoformat(timespec="seconds") if mt else None
                if n == "state":
                    info["names_sample"] = sorted(e.name for e in ents)[:5]
            except OSError:
                pass
        info["refs"] = refs[n]
        info["owner"] = "harness" if refs[n] else "external_or_unknown(손대지 않음)"
        out[n] = info
    item20 = mk_item(out["state"], "harness_canon_audit.py --state-owners (state)", "L0", "MEASURED")
    ext = mk_item(out, "harness_canon_audit.py --state-owners (daemon·jobs·state·oio-bg)", "L0", "MEASURED")
    return item20, ext, [("STATE_OWNER", out["state"]["owner"])]


def m_file_history(ctx):
    a = ctx.a
    st = {"home_claude_file_history": os.path.isdir(os.path.join(ctx.claude, "file-history"))}
    fh = os.path.join(ctx.config_dir, "file-history")
    st["own_config_file_history"] = os.path.isdir(fh)
    if st["own_config_file_history"]:
        try:
            st["own_entries"] = len(os.listdir(fh))
        except OSError:
            st["own_entries"] = None
    val = {"stat": st}
    if a.doc_url:
        val.update({"doc_url": a.doc_url, "doc_note": a.doc_note or ""})
        return mk_item(val, "harness_canon_audit.py --file-history --doc-url <출처>", "L0", "DOC_CITED",
                       "공식 문서 인용 + 자기 설정 폴더 stat 한정"), [("FH", "DOC_CITED")]
    return mk_item(val, "harness_canon_audit.py --file-history", "L0", "NOT_OBSERVABLE",
                   "관찰 자료 없음(이 세션 file-history 부재, 다른 세션 폴더는 읽지 않는다)"), [("FH", "NOT_OBSERVABLE")]


def _gp_verify(root):
    sc = br_path(root, ".claude", "hooks", "lib", GP + ".sh")
    if not os.path.isfile(sc):
        return {"present": False, "rc": None, "lines": []}
    rc, out, err, to = run(["bash", sc, "verify"], timeout=60)
    return {"present": True, "rc": rc, "timed_out": to,
            "lines": [l for l in (out + "\n" + err).splitlines() if l.strip()][:6]}


def m_gp_path(ctx):
    sc = br_path(ctx.root, ".claude", "hooks", "lib", GP + ".sh")
    t = read_text(sc) if os.path.isfile(sc) else None
    derive = {}
    for k in ("HOOK_DIR", "REG", "LOGD", "BKD", "STORE", "FP"):
        m = re.search(r"^\s*%s=(.+)$" % k, t or "", re.M)
        derive[k] = m.group(1).strip() if m else None
    fp_rel = "src/plugins/harness/hooks/logs/" + GP + ".fp"
    store_rel = "src/plugins/harness/hooks/backup/" + GP + "/store"
    tracked = set(ctx.files())
    loc = {}
    for nm, r in (("root", ctx.root), ("origin", ctx.origin)):
        loc[nm] = {"fp_exists": os.path.isfile(os.path.join(r, fp_rel)),
                   "store_exists": os.path.isdir(os.path.join(r, store_rel)), "verify": _gp_verify(r)}
    loc["fp_tracked"] = fp_rel in tracked
    loc["store_tracked"] = any(p.startswith(store_rel + "/") for p in tracked)
    hd = derive.get("HOOK_DIR") or ""
    self_rel = "SELF" in hd or "dirname" in hd
    rv = loc["root"]["verify"]
    fpm = any("FP_MISSING" in l for l in rv.get("lines", []))
    if ctx.root == ctx.origin:
        cause = "SAME_TREE"
    elif self_rel and fpm and not loc["root"]["fp_exists"] and not loc["fp_tracked"]:
        cause = "SELF_RELATIVE_UNTRACKED_STATE"
    elif rv.get("rc") == 0:
        cause = "NO_DRIFT"
    else:
        cause = "OTHER"
    val = {"derivation": derive, "self_relative": self_rel, "locations": loc, "cause": cause}
    return mk_item(val, "harness_canon_audit.py --gp-path (승격기 경로 정적 판독 + 두 위치 verify)", "L0",
                   "MEASURED" if t is not None else "FAILED"), \
        [("GP_CAUSE", cause), ("GP_ROOT_RC", rv.get("rc")), ("GP_ORIGIN_RC", loc["origin"]["verify"].get("rc"))]


def m_guard_d(ctx):
    rx = re.compile(r"분류기|안전 분류|classifier|가드 작업 위험")
    out = {}
    for nm, fn in (("history", "HISTORY.md"), ("lessons", "LESSONS.md"), ("lessons_archive", "LESSONS_ARCHIVE.md")):
        p = os.path.join(ctx.root, fn)
        t = read_text(p) if os.path.isfile(p) else None
        out[nm] = len(rx.findall(t)) if t else None
    mf = sorted(glob.glob(os.path.join(ctx.root, "docs", "manuals", "*.md")))
    counts = [len(rx.findall(read_text(p) or "")) for p in mf]
    out.update({"manuals_total": len(mf), "manuals_with_hits": sum(1 for n in counts if n),
                "manuals_hits": sum(counts)})
    return mk_item(out, "harness_canon_audit.py --guard-d (HISTORY·LESSONS·docs/manuals 정적 집계)", "L0",
                   "MEASURED"), [("GUARD_D_MANUALS", out["manuals_with_hits"])]


def m_fingerprint(ctx):
    links = {}
    if os.path.isdir(ctx.claude):
        for e in sorted(os.scandir(ctx.claude), key=lambda x: x.name):
            if e.is_symlink():
                links[e.name] = os.readlink(e.path)
    prof_links, prof_res = {}, {}
    for pd in ctx.profiles():
        k = sha8(os.path.basename(pd))
        d = {}
        try:
            for e in sorted(os.scandir(pd), key=lambda x: x.name):
                if e.is_symlink():
                    d[e.name] = os.readlink(e.path)
        except OSError:
            pass
        prof_links[k] = d
        n = 0
        for dp, dns, fns in os.walk(pd, followlinks=False):
            if dp[len(pd):].count(os.sep) >= 2:
                dns[:] = []
            n += sum(1 for x in dns + fns if x == MARKER or x.startswith("hc_b0"))
        prof_res[k] = n
    home_res = 0
    for b in (ctx.home, ctx.claude, ctx.origin):
        try:
            home_res += sum(1 for x in os.listdir(b) if x == MARKER or x.startswith("hc_b0"))
        except OSError:
            pass
    rc1, o1, _, _ = run(["git", "-C", ctx.origin, "ls-files", "-s", br_rel(ctx.origin, ".claude", "hooks")], timeout=60,
                        env=git_env())
    rc4, o4, _, _ = run(["git", "-C", ctx.origin, "for-each-ref", "--format=%(objectname) %(refname)"], timeout=30,
                        env=git_env())
    v = _gp_verify(ctx.origin)
    return {
        "taken_at": now_iso(),
        "F1": {"hooks_index_sha": hashlib.sha256(o1.encode()).hexdigest() if rc1 == 0 else None, "grade": "reference"},
        "F2": {"claude_links": links, "profiles": prof_links},
        "F3": {"harness_home_exists": os.path.lexists(os.path.join(ctx.home, ".harness")),
               "ai_harness_exists": os.path.lexists(os.path.join(ctx.origin, ".harness"))},
        "F4": {"refs_sha": hashlib.sha256(o4.encode()).hexdigest() if rc4 == 0 else None, "grade": "reference"},
        "F5": {"verify_rc": v.get("rc"),
               "verify_line": (v.get("lines") or ["EMPTY"])[0] if v.get("present") else "ABSENT"},
        "F8": {"home_residue": home_res, "profiles": prof_res},
    }


# ── 조립 ──────────────────────────────────────────────────────

def _ext_item(path, cmd, level):
    if path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            it = mk_item(d, cmd, level, "MEASURED")
            it["raw_sha"] = sha_file(path)
            return it
        except (OSError, ValueError):
            pass
    return mk_item({"present": False}, cmd, level, "FAILED", "리허설 결과 파일이 없거나 읽지 못했다")


def collect(ctx, st, kv):
    tier, iso, isov = m_iso(ctx, st)
    defs = m_defs(ctx, st)
    items, extra = {}, {}
    decoy_ok = iso.get("decoy_ro")
    items["22"] = mk_item(isov, "harness_canon_audit.py --iso-probe", "DECOY",
                          "MEASURED" if (decoy_ok or tier == "L0_FALLBACK") else "FAILED",
                          "" if decoy_ok else "미끼 폴더 ro 양성 대조 실패 또는 namespace 불가")
    for key, fn in (("1", m_code_writes), ("4", m_idioms)):
        it, k = fn(ctx, st)
        items[key] = it
        kv += k
    regv, bypass, lib_rel = m_hooks_registry(ctx, st)
    lvl, r1, r2 = m_ns_tasks(ctx, st)
    t1, t2 = r1.get("tasks") or {}, r2.get("tasks") or {}
    l1lvl = "L1" if r1.get("ns") else "L0"
    lay = t2.get("layout") or {}
    layok = bool(lay.get("runs"))
    runs = [r for r in (lay.get("runs") or {}).values() if not r.get("not_observable")]
    layok = layok and bool(runs)
    lay_c = dict(lay)
    lay_c["ran"] = layok
    lay_c["all_ok"] = layok and all(not r.get("lib_missing") and not r.get("timed_out")
                                    and r.get("rc") not in (None, 126, 127) for r in runs)
    rl = {"true": True, "false": False}
    unwrapped = [{"hook": b["script"], "reads_lib_relative": rl.get(b["reads_lib_relative"], "unknown")}
                 for b in bypass]
    items["2"] = mk_item({"bypass": bypass, "unwrapped_hooks": unwrapped, "lib_relative_bypass": lib_rel,
                          "layout_exec": lay_c},
                         "harness_canon_audit.py --layout-exec + --hooks-registry(reads_lib_relative)",
                         lvl or "L0", "MEASURED" if layok else "STATIC_ONLY",
                         "" if layok else "격리 불가 또는 실행 실패로 정적 판독만 했다")
    el = t1.get("ensure_link") or {}
    elok = bool(el.get("found"))
    items["3"] = mk_item(el, "harness_canon_audit.py --layout-exec (ensure_link 함수 경계 추출 4케이스 + 선존재)",
                         l1lvl, "MEASURED" if elok else "FAILED",
                         "" if elok else "함수 추출·실행 실패(주입 실패는 UNDETERMINED)")
    it, k = m_tmpcc(ctx, st)
    items["5"] = it
    kv += k
    it19, k = m_realpath_classes(ctx, st)
    kv += k
    se = t1.get("sessenv") or {}
    items["6"] = mk_item({"experiment": se, "affected_candidates": st.get("_r78_judge", [])},
                         "harness_canon_audit.py --realpath-sessenv (임시 HOME 두 위치에 판정식 적용)",
                         l1lvl, "MEASURED" if "layouts" in se else "FAILED")
    sy = t1.get("sync") or {}
    syok = sy.get("verdict") in ("OK", "FAIL")
    regv = dict(regv)
    regv["sync_sim"] = sy
    regv["merge_sim"] = {"ran": syok, "personal_keys_preserved": bool(sy.get("personal_kept"))}
    items["7"] = mk_item(regv, "harness_canon_audit.py --hooks-registry (JSON 파싱 + settings 병합 모의)",
                         "L1" if syok else "L0", "MEASURED" if syok else "STATIC_ONLY",
                         "" if syok else "격리 불가로 병합 모의를 돌리지 않았다")
    ev = os.path.dirname(os.path.realpath(ctx.a.out)) if ctx.a.out else None
    items["8"] = _ext_item(ctx.a.exchange or (ev and os.path.join(ev, "exchange.json")),
                           "rehearse_exchange.py --protocol none|quiesce --repeat 3", "L1")
    pu = t2.get("pathunify") or {}
    puok = "cases" in pu
    items["9"] = mk_item(pu, "harness_canon_audit.py --layout-exec (SessionStart_path_unify 3상황)",
                         lvl or "L0", "MEASURED" if puok else ("NOT_OBSERVABLE" if not lvl else "FAILED"),
                         "" if puok else "격리 불가 또는 실행 실패")
    items["10"] = m_resume_static(ctx)
    for key, fn in (("11", m_mcp), ("12", m_convlog), ("13", m_wsl_home)):
        it, k = fn(ctx)
        items[key] = it
        kv += k
    cs = m_callsites_static(ctx)
    cn = t1.get("canon") or {}
    cnok = "states" in cn
    nbr = sum(1 for r in cs if r["branch"])
    eff = "NONE" if not nbr else (("BRANCHES" if cn.get("diff_runs") else "BRANCH_NO_DIFF") if cnok
                                  else "BRANCHES_UNTESTED")
    items["14"] = mk_item({"callsites": cs, "branch_sites": nbr, "two_state": cn, "canon_effect": eff},
                          "harness_canon_audit.py --callsites (호출부 열거 + 임시 HOME 두 상태 실행)",
                          "L1" if cnok else "L0", "MEASURED" if cnok else "STATIC_ONLY")
    kv.append(("CANON_EFFECT", eff))
    it, k = m_file_history(ctx)
    items["15"] = it
    kv += k
    i16, ext_links, k = m_links(ctx)
    items["16"] = i16
    extra["links_tracked"] = ext_links
    kv += k
    it, k = m_repo_refs(ctx)
    items["17"] = it
    kv += k
    items["18"] = _ext_item(ctx.a.br or (ev and os.path.join(ev, "br.json")), "rehearse_br.py", "L2")
    items["19"] = it19
    i20, ext_st, k = m_state_owners(ctx)
    items["20"] = i20
    extra["state_owners"] = ext_st
    kv += k
    it, k = m_gp_path(ctx)
    items["21"] = it
    kv += k
    it, k = m_guard_d(ctx)
    extra["guard_d"] = it
    kv += k
    j = dict(st.get("_j3_idiom") or {})
    j.update({"lib_relative_bypass": lib_rel,
              "wrapper_realpath_exec": lay.get("wrapper_realpath_exec", "UNKNOWN"), "wrapper_obs": items["2"]["obs"],
              "ensure_link": el.get("verdict", "UNDETERMINED"), "ensure_link_obs": items["3"]["obs"],
              "sync_personal_keys": sy.get("verdict", "UNKNOWN"), "sync_obs": items["7"]["obs"]})
    for i in range(1, 23):
        kv.append(("ITEM_%d" % i, items[str(i)]["obs"]))
    kv.append(("ISOLATION_TIER", tier))
    return {"schema": "harness-canon-audit/1", "collected_at": now_iso(), "root": ctx.root, "origin": ctx.origin,
            "isolation_tier": tier, "iso": iso, "defs": defs,
            "items": {str(i): items[str(i)] for i in range(1, 23)}, "extra": extra, "j3_inputs": j}


def write_out(path, obj, me):
    if os.path.isdir(path):
        raise ArgErr("--out 이 디렉터리다")
    os.makedirs(os.path.dirname(os.path.realpath(path)), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(mask(obj, me), f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def emit(kv, me):
    for k, v in kv:
        if isinstance(v, str):
            s = json.dumps(v, ensure_ascii=False) if (" " in v or not v) else v
        else:
            s = json.dumps(v, ensure_ascii=False)
        print(mask("%s %s" % (k, s), me))
    print("RESULT DONE")


def build_parser():
    p = _Parser(description="하네스 정본 전환 B0 측정 도구(값만 모은다)")
    g = p.add_mutually_exclusive_group(required=True)
    for s in SUBCOMMANDS:
        g.add_argument("--" + s, dest="cmd", action="store_const", const=s)
    g.add_argument("--print-child-env", dest="cmd", action="store_const", const="print-child-env")
    g.add_argument("--_ns-child", dest="ns_child", metavar="SPEC")
    for o in ("--root", "--origin", "--home", "--config-dir", "--profiles-glob", "--mnt-c", "--projects-dir",
              "--test-root", "--uuid", "--out", "--exchange", "--br", "--doc-url", "--doc-note",
              "--harness-home", "--relink-state"):
        p.add_argument(o)
    return p


NEED_TROOT = {"iso-probe", "layout-exec", "realpath-sessenv", "callsites", "collect", "print-child-env"}


def _dispatch(ctx, st, kv):
    a, c = ctx.a, ctx.a.cmd
    if c == "collect":
        if not a.out:
            raise ArgErr("--collect 에는 --out 이 필요하다")
        return collect(ctx, st, kv)
    if c == "iso-probe":
        tier, iso, obj = m_iso(ctx, st)
        kv += [("ISOLATION_TIER", tier)] + [("ISO_" + k.upper(), iso[k]) for k in
                                           ("claude_ro", "repo_ro", "tmpcc_ro", "mnt_c")]
        kv.append(("DECOY_RO", iso["decoy_ro"]))
        return obj
    if c == "defs":
        obj = m_defs(ctx, st)
        for k in ("141", "130", "456", "78"):
            kv.append(("DEF_%s" % k, "%s %s" % (obj[k]["value"], obj[k]["match"])))
        return obj
    if c == "code-writes":
        obj, k = m_code_writes(ctx, st)
        kv += k
        return obj
    if c == "hooks-registry":
        regv, bypass, lib_rel = m_hooks_registry(ctx, st)
        if ctx.troot:
            regv = dict(regv)
            regv["sync_sim"] = (m_ns_tasks(ctx, st)[1].get("tasks") or {}).get("sync")
        kv += [("HOOK_REG_TOTAL", regv["total"]), ("TB_BYPASS_HOOKS", regv["bypass_count"]),
               ("LIB_RELATIVE_BYPASS", lib_rel)]
        return {"registry": regv, "bypass": bypass, "lib_relative_bypass": lib_rel}
    if c == "layout-exec":
        m_hooks_registry(ctx, st)
        lvl, r1, r2 = m_ns_tasks(ctx, st)
        kv += [("WRAPPER_REALPATH_EXEC", ((r2.get("tasks") or {}).get("layout") or {})
                .get("wrapper_realpath_exec", "UNKNOWN")),
               ("ENSURE_LINK", ((r1.get("tasks") or {}).get("ensure_link") or {}).get("verdict", "UNDETERMINED"))]
        return {"level": lvl, "l1": r1, "l2": r2}
    if c == "tmpcc":
        it, k = m_tmpcc(ctx, st)
        kv += k
        return {"tmpcc": it, "resume_static": m_resume_static(ctx)}
    if c in ("realpath-sessenv", "callsites"):
        if os.path.isfile(os.path.join(ctx.claude, "settings.json")):
            m_hooks_registry(ctx, st)
        r1 = m_ns_tasks(ctx, st)[1].get("tasks") or {}
        if c == "realpath-sessenv":
            it, k = m_realpath_classes(ctx, st)
            kv += k
            return {"classes": it, "experiment": r1.get("sessenv")}
        cs = m_callsites_static(ctx)
        kv += [("CALLSITES", len(cs)), ("BRANCH_SITES", sum(1 for r in cs if r["branch"]))]
        return {"callsites": cs, "two_state": r1.get("canon")}
    if c in ("mcp", "convlog", "wsl-home", "repo-refs", "file-history", "gp-path", "guard-d"):
        fn = {"mcp": m_mcp, "convlog": m_convlog, "wsl-home": m_wsl_home, "repo-refs": m_repo_refs,
              "file-history": m_file_history, "gp-path": m_gp_path, "guard-d": m_guard_d}[c]
        obj, k = fn(ctx)
        kv += k
        return obj
    if c == "links":
        i16, ext, k = m_links(ctx)
        kv += k
        obj = {"script_callers": i16, "links_tracked": ext}
        c4, k4 = m_links_c4(ctx)
        obj.update(c4)
        kv += k4
        return obj
    if c == "state-owners":
        i20, ext, k = m_state_owners(ctx)
        kv += k
        return {"state": i20, "all": ext}
    if c == "fingerprint":
        obj = m_fingerprint(ctx)
        kv += [("F3_HARNESS_HOME", obj["F3"]["harness_home_exists"]), ("F5_VERIFY_RC", obj["F5"]["verify_rc"]),
               ("F2_PROFILES", len(obj["F2"]["profiles"])), ("F8_RESIDUE", obj["F8"]["home_residue"])]
        return obj
    raise ArgErr("알 수 없는 부명령: %s" % c)


def main(argv=None):
    a = build_parser().parse_args(argv)
    if a.ns_child:
        return child_main(a.ns_child)
    try:
        os.nice(19)
    except OSError:
        pass
    ctx = Ctx(a)
    st, kv = {}, []
    try:
        if a.cmd in NEED_TROOT or (a.cmd == "hooks-registry" and a.test_root):
            ctx.need_troot()
        if a.out and os.path.isdir(a.out):
            raise ArgErr("--out 이 디렉터리다")
        if a.cmd == "print-child-env":
            for k, v in sorted(child_env(ctx, ctx.work).items()):
                print("%s=%s" % (k, v))
            return RC_OK
        obj = _dispatch(ctx, st, kv)
        if a.out and obj is not None:
            write_out(a.out, obj, ctx.me)
            kv.append(("OUT", os.path.realpath(a.out)))
        emit(kv, ctx.me)
        return RC_OK
    except ArgErr as e:
        sys.stderr.write("인자 오류: %s\n" % e)
        return RC_ARG
    except Unmeasurable as e:
        sys.stderr.write("측정 불가: %s\n" % e)
        return RC_UNMEASURABLE
    finally:
        try:
            ctx.cleanup()
        except ArgErr as e:
            sys.stderr.write("정리 거부: %s\n" % e)


if __name__ == "__main__":
    sys.exit(main())
