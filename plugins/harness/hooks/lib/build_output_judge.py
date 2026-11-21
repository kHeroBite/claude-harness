# 빌드 명령의 출력 경로가 프로젝트 트리 안 새 이름인지 판정하는 판정 모듈 (PreToolUse_build_output_guard.sh 가 호출)
# 입력: stdin PreToolUse JSON. 출력: deny/경고 JSON 또는 무출력. 어떤 오류도 무출력(fail-open)으로 끝낸다.
# 시험용 env: BOG_MODE(block|warn), CLAUDE_CONFIG_DIR(기록 위치)
import fnmatch
import json
import os
import re
import sys
import time

MAX_DEPTH = 3
MAX_SCRIPT_BYTES = 64 * 1024
DOTNET_SUBS = {"build", "publish", "pack", "test", "run", "msbuild"}
CARGO_SUBS = {"build", "test", "run", "install"}
MSBUILD_KEYS = {
    "outputpath", "outdir", "publishdir", "baseoutputpath",
    "baseintermediateoutputpath", "packageoutputpath",
}
WRAPPERS = {"time", "nohup", "setsid", "nice", "exec", "command", "env", "stdbuf", "ionice"}
PKG_RUNNERS = {"npx", "npm", "pnpm", "yarn", "bunx", "dlx"}
ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
HEREDOC_RE = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?=\n|$)", re.S)
DENY_HINT = (
    "프로젝트 트리 안에 새 이름 빌드 출력 폴더를 만들 수 없다. 진단·시험 출력은 트리 밖 "
    "<설정폴더>/session-env/<세션>/work/build/<이름> 에 두라. 트리 안 새 출력은 다음 빌드의 소스 glob 에 "
    "들어가 재귀 중첩되어 디스크를 채운다. 정말 필요하면 <프로젝트>/.claude/build_output_allow 에 상대 glob 을 등재한다."
)


def strip_heredoc(text):
    def rep(m):
        return m.group(0).split("\n", 1)[0]
    return HEREDOC_RE.sub(rep, text)


def split_segments(text):
    """따옴표 밖의 ; & | 줄바꿈으로 구간을 나눈다. 따옴표 밖 # 주석은 버린다."""
    text = text.replace("\\\n", " ")
    segs, cur = [], []
    q = None
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if q:
            cur.append(c)
            if c == "\\" and q == '"' and i + 1 < n:
                cur.append(text[i + 1])
                i += 2
                continue
            if c == q:
                q = None
            i += 1
            continue
        if c in "'\"":
            q = c
            cur.append(c)
        elif c == "#" and (not cur or cur[-1] in " \t"):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif c in ";\n|":
            segs.append("".join(cur))
            cur = []
        elif c == "&":
            prev = text[i - 1] if i else ""
            nxt = text[i + 1] if i + 1 < n else ""
            if prev in "<>" or nxt == ">":
                cur.append(c)
            else:
                segs.append("".join(cur))
                cur = []
        else:
            cur.append(c)
        i += 1
    segs.append("".join(cur))
    return [s.strip() for s in segs if s.strip()]


def tokenize(seg):
    """공백 분리 + 따옴표 묶음. 역슬래시는 따옴표 안 \\\" 외에는 그대로 둔다(윈도우 경로 보존)."""
    toks, cur = [], []
    has = False
    q = None
    i, n = 0, len(seg)
    while i < n:
        c = seg[i]
        if q:
            if c == "\\" and q == '"' and i + 1 < n and seg[i + 1] == '"':
                cur.append('"')
                i += 2
                continue
            if c == q:
                q = None
            else:
                cur.append(c)
        elif c in "'\"":
            q = c
            has = True
        elif c in " \t":
            if cur or has:
                toks.append("".join(cur))
            cur, has = [], False
        else:
            cur.append(c)
        i += 1
    if cur or has:
        toks.append("".join(cur))
    return toks


def to_posix(val, cwd):
    """경로 문자열을 절대 posix 경로로 바꾼다. 값을 확정할 수 없으면 None."""
    if not val or any(ch in val for ch in ("$", "`", "%")):
        return None
    v = val.strip()
    m = re.match(r"^([A-Za-z]):[\\/]*(.*)$", v)
    if m:
        v = "/mnt/" + m.group(1).lower() + "/" + m.group(2).replace("\\", "/")
    elif "\\" in v and "/" not in v:
        v = v.replace("\\", "/")
    if v.startswith("~"):
        v = os.path.expanduser(v)
    if not v.startswith("/"):
        v = os.path.join(cwd, v)
    return os.path.normpath(v)


def find_root(path):
    p = path
    while p and not os.path.exists(p):
        np_ = os.path.dirname(p)
        if np_ == p:
            return None
        p = np_
    q = p
    while True:
        if os.path.exists(os.path.join(q, ".git")):
            return q
        nq = os.path.dirname(q)
        if nq == q:
            return None
        q = nq


def allowed(root, path):
    f = os.path.join(root, ".claude", "build_output_allow")
    try:
        with open(f, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return False
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    for ln in lines:
        g = ln.strip()
        if not g or g.startswith("#"):
            continue
        base = g.rstrip("*/")
        if fnmatch.fnmatch(rel, g) or rel == base or (base and rel.startswith(base + "/")):
            return True
    return False


def opt_value(toks, i, names):
    """toks[i] 가 names 옵션이면 (값, 소비 개수), 아니면 None."""
    t = toks[i]
    for nm in names:
        if t == nm:
            return (toks[i + 1], 2) if i + 1 < len(toks) else (None, 1)
        if t.startswith(nm + "=") and nm.startswith("--"):
            return t[len(nm) + 1:], 1
    return None


def msbuild_props(token, outs):
    m = re.match(r"^(?:-p|/p|-property|--property):(.*)$", token, re.I)
    if m:
        for part in m.group(1).split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip().lower() in MSBUILD_KEYS:
                    outs.append(v)


def scan_build(toks, env):
    """빌드 명령 한 구간에서 출력 경로 값 목록을 뽑는다."""
    outs = []
    exe = os.path.basename(toks[0]).lower()
    if exe.endswith(".exe"):
        exe = exe[:-4]
    rest = toks[1:]
    if exe == "dotnet":
        if not rest or rest[0] not in DOTNET_SUBS:
            return outs
        opts = rest[1:]
        i = 0
        while i < len(opts):
            if opts[i] == "--":
                break
            r = opt_value(opts, i, ["-o", "--output"])
            if r:
                outs.append(r[0])
                i += r[1]
                continue
            msbuild_props(opts[i], outs)
            i += 1
    elif exe == "msbuild":
        for t in rest:
            msbuild_props(t, outs)
    elif exe == "cargo":
        if rest and rest[0].startswith("+"):
            rest = rest[1:]
        if not rest or rest[0] not in CARGO_SUBS:
            return outs
        opts = rest[1:]
        i = 0
        while i < len(opts):
            if opts[i] == "--":
                break
            r = opt_value(opts, i, ["--target-dir", "--out-dir", "--artifact-dir"])
            if r:
                outs.append(r[0])
                i += r[1]
                continue
            i += 1
        if env.get("CARGO_TARGET_DIR"):
            outs.append(env["CARGO_TARGET_DIR"])
    elif exe in ("vite", "tsc", "webpack"):
        names = {"vite": ["--outDir", "--out-dir"], "tsc": ["--outDir"], "webpack": ["--output-path", "-o"]}[exe]
        i = 0
        while i < len(rest):
            r = opt_value(rest, i, names)
            if r:
                outs.append(r[0])
                i += r[1]
                continue
            i += 1
    return outs


class Judge:
    def __init__(self):
        self.env = {}
        self.findings = []  # (값, cwd)

    def run_text(self, text, cwd, depth, in_script=False):
        text = strip_heredoc(text)
        for seg in split_segments(text):
            cwd = self.run_seg(seg, cwd, depth, in_script)
        return cwd

    def run_seg(self, seg, cwd, depth, in_script):
        toks = tokenize(seg.lstrip("({ "))
        local_env = {}
        while toks:
            t = toks[0]
            if ASSIGN_RE.match(t):
                k, v = t.split("=", 1)
                local_env[k] = v
                toks = toks[1:]
            elif os.path.basename(t) in WRAPPERS:
                toks = toks[1:]
                while toks and toks[0].startswith("-"):
                    toks = toks[1:]
            elif os.path.basename(t) == "timeout":
                toks = toks[1:]
                while toks and toks[0].startswith("-"):
                    toks = toks[1:]
                toks = toks[1:]
            elif os.path.basename(t) in PKG_RUNNERS:
                toks = toks[1:]
                if toks and toks[0] in ("exec", "dlx", "x"):
                    toks = toks[1:]
                elif toks and toks[0] in ("run", "run-script"):
                    # 패키지 스크립트 실행: 스크립트 본문은 해석하지 않고 넘긴 출력 옵션만 본다
                    for k in range(len(toks)):
                        r = opt_value(toks, k, ["--outDir", "--out-dir", "--output-path"])
                        if r:
                            self.findings.append((r[0], cwd))
                    return cwd
            else:
                break
        if not toks:
            self.env.update(local_env)
            return cwd
        if toks[0] == "export":
            for t in toks[1:]:
                if ASSIGN_RE.match(t):
                    k, v = t.split("=", 1)
                    self.env[k] = v
            return cwd
        exe = os.path.basename(toks[0]).lower()
        if exe.endswith(".exe"):
            exe = exe[:-4]
        if exe in ("cd", "pushd", "set-location", "chdir"):
            args = [t for t in toks[1:] if t not in ("--", "-") and t.lower() != "/d"]
            if args:
                np_ = to_posix(args[0], cwd)
                if np_:
                    cwd = np_
            return cwd
        if depth < MAX_DEPTH:
            if exe == "cmd":
                for i, t in enumerate(toks[1:], 1):
                    if t.lower() in ("/c", "/k", "/s"):
                        j = i + 1
                        while j < len(toks) and toks[j].lower() in ("/c", "/k", "/s"):
                            j += 1
                        self.run_text(" ".join(toks[j:]), cwd, depth + 1, in_script)
                        return cwd
            if exe in ("powershell", "pwsh"):
                for i, t in enumerate(toks[1:], 1):
                    if t.lower() in ("-command", "-c", "-cmd"):
                        self.run_text(" ".join(toks[i + 1:]), cwd, depth + 1, in_script)
                        return cwd
            if exe in ("bash", "sh", "zsh", "dash"):
                for i, t in enumerate(toks[1:], 1):
                    if re.match(r"^-[a-zA-Z]*c$", t):
                        if i + 1 < len(toks):
                            self.run_text(toks[i + 1], cwd, depth + 1, in_script)
                        return cwd
        if not in_script:
            script = None
            if exe in ("bash", "sh", "zsh", "dash"):
                for t in toks[1:]:
                    if not t.startswith("-"):
                        script = t
                        break
            elif toks[0].endswith(".sh"):
                script = toks[0]
            if script and script.endswith(".sh"):
                sp = to_posix(script, cwd)
                if sp:
                    try:
                        if os.path.isfile(sp) and os.path.getsize(sp) <= MAX_SCRIPT_BYTES:
                            with open(sp, encoding="utf-8", errors="ignore") as fh:
                                body = fh.read()
                            self.run_text(body, cwd, depth + 1, True)
                    except OSError:
                        pass
                return cwd
        env = dict(self.env)
        env.update(local_env)
        for v in scan_build(toks, env):
            self.findings.append((v, cwd))
        return cwd


def cfg_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def record(session_id, path, root):
    if not session_id or not re.match(r"^[A-Za-z0-9_.-]+$", session_id):
        return
    d = os.path.join(cfg_dir(), "session-env", session_id)
    try:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "build_outputs.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "path": path, "root": root}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main():
    data = json.loads(sys.stdin.read() or "{}")
    ti = data.get("tool_input") or {}
    cmd = ti.get("command") or ti.get("cmd") or ""
    if not isinstance(cmd, str) or not cmd:
        return
    cwd0 = ti.get("working_dir") or ti.get("workdir") or ti.get("cwd") or data.get("cwd") or os.getcwd()
    cwd0 = os.path.normpath(cwd0)
    j = Judge()
    j.run_text(cmd, cwd0, 0)
    mode = os.environ.get("BOG_MODE", "block").lower()
    deny, warns, rec = [], [], []
    for val, cwd in j.findings:
        p = to_posix(val, cwd) if val is not None else None
        if p is None:
            warns.append("빌드 출력 경로 값(%s)을 확정할 수 없어 판정하지 못했다. 트리 안 새 이름이 아닌지 직접 확인하라." % val)
            continue
        if "/session-env/" in p + "/":
            continue
        root = find_root(p)
        if not root:
            continue
        if allowed(root, p):
            rec.append((p, root))
            continue
        if os.path.exists(p):
            warns.append("빌드 출력 경로 %s 는 프로젝트 트리(%s) 안의 기존 경로다. 새 이름 폴더를 만들지 말고 재사용하라." % (p, root))
        elif mode == "warn":
            warns.append("빌드 출력 경로 %s 는 프로젝트 트리(%s) 안의 새 이름이다(경고 모드). %s" % (p, root, DENY_HINT))
            rec.append((p, root))
        else:
            deny.append("새 출력 경로 %s (트리 %s)" % (p, root))
    if not deny:
        for p, root in rec:
            record(data.get("session_id"), p, root)
    if deny:
        msg = "[빌드 출력 가드] " + "; ".join(deny) + ". " + DENY_HINT
        if warns:
            msg += " / " + " ".join(warns)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": msg}}, ensure_ascii=False))
    elif warns:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "[빌드 출력 가드] " + " ".join(warns)}}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
