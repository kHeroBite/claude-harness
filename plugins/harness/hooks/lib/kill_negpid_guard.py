# 음수 pid 인자를 가진 kill 명령(procps 4.0.4 오파싱으로 전 세션 사망 위험)을 판정하는 PreToolUse 가드 코어
#
# 배경: 이 머신 procps 4.0.4 의 kill 은 "-1" 로 시작하는 음수 pid 의 첫 글자만 읽어 모든 프로세스 대상이 된다.
#   안전 형식은 신호를 -s 로 주고 "--" 뒤에 -<pgid> 를 두는 것이다.
# 인터페이스: judge(cmd) -> (차단 여부, 사유). 순수 함수이며 신호를 보내지 않는다. 명령 문자열만 텍스트로 판정한다.
# main(): stdin JSON(tool_input.command 또는 cmd)을 읽어 차단이면 deny JSON 을 stdout 에 낸다. 항상 rc=0, 내부 예외는 fail-open.
# 한계(정직 표기): 변수·치환·base64 로 만든 pid, xargs 의 stdin 입력, 파이썬 등 직접 시스템콜 호출은 정적으로 판정하지 못한다.
import json
import os
import re
import sys

MAX_DEPTH = 3
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
HEREDOC_SHELLS = SHELLS | {"source", "."}
KEYWORDS = {"{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "time", "coproc"}
WRAPPERS = {"command", "builtin", "exec", "nohup", "setsid", "sudo", "nice", "timeout", "stdbuf",
            "xargs", "env", "ionice", "doas"}
OPT_ARGS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U"},
    "doas": {"-u", "-C"},
    "nice": {"-n"},
    "ionice": {"-c", "-n", "-p"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "xargs": {"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a"},
    "env": {"-u", "-C", "-S"},
    "stdbuf": {"-i", "-o", "-e"},
}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIR_ONLY = re.compile(r"^\d*(?:>>?|<|&>>?|>&|<&|<<<|<>)$")
_REDIR_ATTACHED = re.compile(r"^\d*(?:>>?|<|&>>?|>&|<&|<<<|<>)")
_NUM_SIG = re.compile(r"^-\d+$")
_NEG_START = re.compile(r"^-(?:\d|\$|`)")
_LIST_OPTS = {"-l", "-L", "--list", "-t", "--table"}

# 파싱 실패 때 쓰는 거친 폴백 정규식(따옴표 불일치 등)
_FB_PAIR = re.compile(r"\bkill\s+(?:-[A-Za-z0-9]+\s+|-[sn]\s+\S+\s+)-[\d$]")
_FB_SOLO = re.compile(r"\bkill\s+-\d+\s*(?:$|[;&|\n)])")


class _LexError(Exception):
    pass


def _match_paren(s, i):
    """s[i] 가 '(' 일 때 짝이 되는 ')' 의 위치를 따옴표를 건너뛰며 찾는다. 없으면 -1."""
    depth = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                return -1
            i = j + 1
            continue
        if c == '"':
            j = i + 1
            while j < n and s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            i = j + 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _lex(s):
    """명령 문자열을 세그먼트 목록과 치환 내부 문자열 목록으로 나눈다. 따옴표 불일치면 _LexError."""
    segs = []
    subs = []
    seg = {"w": [], "hd": []}
    cur = []
    has = False
    pending = []
    i = 0
    n = len(s)

    def end_word():
        nonlocal cur, has
        if has:
            seg["w"].append("".join(cur))
        cur = []
        has = False

    def end_seg():
        nonlocal seg
        end_word()
        if seg["w"] or seg["hd"]:
            segs.append(seg)
        seg = {"w": [], "hd": []}

    while i < n:
        c = s[i]
        if c == "\\":
            if i + 1 < n and s[i + 1] == "\n":
                i += 2
                continue
            if i + 1 < n:
                cur.append(s[i + 1])
                has = True
            i += 2
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise _LexError("single")
            cur.append(s[i + 1:j])
            has = True
            i = j + 1
            continue
        if c == '"':
            has = True
            i += 1
            while True:
                if i >= n:
                    raise _LexError("double")
                d = s[i]
                if d == '"':
                    i += 1
                    break
                if d == "\\" and i + 1 < n:
                    cur.append(s[i + 1])
                    i += 2
                    continue
                if d == "$" and s.startswith("$(", i):
                    j = _match_paren(s, i + 1)
                    if j < 0:
                        raise _LexError("subst")
                    subs.append(s[i + 2:j])
                    cur.append(s[i:j + 1])
                    i = j + 1
                    continue
                if d == "`":
                    j = s.find("`", i + 1)
                    if j < 0:
                        raise _LexError("tick")
                    subs.append(s[i + 1:j])
                    cur.append(s[i:j + 1])
                    i = j + 1
                    continue
                cur.append(d)
                i += 1
            continue
        if c == "$" and s.startswith("$(", i):
            j = _match_paren(s, i + 1)
            if j < 0:
                raise _LexError("subst")
            subs.append(s[i + 2:j])
            cur.append(s[i:j + 1])
            has = True
            i = j + 1
            continue
        if c == "$" and s.startswith("${", i):
            j = s.find("}", i + 2)
            if j < 0:
                cur.append(c)
                has = True
                i += 1
                continue
            cur.append(s[i:j + 1])
            has = True
            i = j + 1
            continue
        if c == "`":
            j = s.find("`", i + 1)
            if j < 0:
                raise _LexError("tick")
            subs.append(s[i + 1:j])
            cur.append(s[i:j + 1])
            has = True
            i = j + 1
            continue
        if c == "#" and not has:
            j = s.find("\n", i)
            i = n if j < 0 else j
            continue
        if c in " \t":
            end_word()
            i += 1
            continue
        if c == "<" and s.startswith("<<", i) and not s.startswith("<<<", i):
            end_word()
            i += 2
            strip = False
            if i < n and s[i] == "-":
                strip = True
                i += 1
            while i < n and s[i] in " \t":
                i += 1
            delim = []
            while i < n and s[i] not in " \t\n;&|()<>":
                if s[i] in "'\"\\":
                    i += 1
                    continue
                delim.append(s[i])
                i += 1
            pending.append(("".join(delim), strip, seg))
            continue
        if c == "\n":
            end_seg()
            i += 1
            for delim, strip, owner in pending:
                body = []
                while i < n:
                    j = s.find("\n", i)
                    line = s[i:] if j < 0 else s[i:j]
                    i = n if j < 0 else j + 1
                    cmp = line.lstrip("\t") if strip else line
                    if cmp == delim:
                        break
                    body.append(line)
                owner["hd"].append("\n".join(body))
                if owner not in segs and (owner["w"] or owner["hd"]):
                    segs.append(owner)
            pending = []
            continue
        if c == "&":
            prev = s[i - 1] if i > 0 else ""
            nxt = s[i + 1] if i + 1 < n else ""
            if prev in "<>" or nxt == ">":
                cur.append(c)
                has = True
                i += 1
                continue
            end_seg()
            i += 1
            continue
        if c in ";|()":
            end_seg()
            i += 1
            continue
        cur.append(c)
        has = True
        i += 1
    end_seg()
    for _delim, _strip, owner in pending:
        if owner not in segs and (owner["w"] or owner["hd"]):
            segs.append(owner)
    return segs, subs


def _strip_prefix(words):
    """환경 대입·리다이렉션·셸 키워드 접두를 벗긴다."""
    k = 0
    n = len(words)
    while k < n:
        w = words[k]
        if w in KEYWORDS or _ASSIGN.match(w):
            k += 1
            continue
        if _REDIR_ONLY.match(w):
            k += 2
            continue
        if _REDIR_ATTACHED.match(w):
            k += 1
            continue
        break
    return words[k:]


def _unwrap(head, words):
    """래퍼(sudo·env·timeout 등)의 옵션과 필수 인자를 건너뛴 나머지 단어를 돌려준다. 판정 불가 형태면 None."""
    rest = words[1:]
    takes = OPT_ARGS.get(head, set())
    while rest:
        w = rest[0]
        if w == "--":
            rest = rest[1:]
            break
        if head == "env" and _ASSIGN.match(w):
            rest = rest[1:]
            continue
        if w.startswith("-") and w != "-":
            if head == "command" and w in ("-v", "-V"):
                return None
            rest = rest[2:] if w in takes else rest[1:]
            continue
        break
    if head == "timeout" and rest:
        rest = rest[1:]
    return rest


def _kill_rule(args, stdin_pids=False):
    """kill 인자를 procps 의미대로 해석해 차단 사유 또는 None 을 돌려준다. stdin_pids 면 pid 가 표준입력으로 온다(xargs)."""
    if "--" in args:
        pre = args[:args.index("--")]
        post = args[args.index("--") + 1:]
    else:
        pre, post = args, []
    if any(a in _LIST_OPTS for a in pre):
        return None
    targets = list(post)
    k = 0
    first_num = None
    if pre:
        a0 = pre[0]
        if a0 in ("-s", "-n", "--signal"):
            k = 2
        elif a0.startswith("-") and not a0.startswith("--"):
            k = 1
            if _NUM_SIG.match(a0):
                first_num = a0
        elif a0.startswith("--signal="):
            k = 1
    for a in pre[k:]:
        if _NEG_START.match(a):
            return "음수 pid 를 '--' 없이 전달함(R1)"
        targets.append(a)
    if first_num is not None and not pre[k:] and not post and not stdin_pids:
        return "신호 번호만 단독으로 전달함(R2)"
    for t in targets:
        if t in ("0", "1", "-1", "-0"):
            return "대상이 0·1·-1 로 자기 프로세스 그룹·init·전체에 해당함(R3)"
    return None


def _analyze(words, depth):
    """한 세그먼트를 분석해 (사유 또는 None, 재귀 판정할 문자열 목록, 실제 명령 이름)을 돌려준다."""
    nested = []
    head = ""
    via_xargs = False
    for _ in range(10):
        words = _strip_prefix(words)
        if not words:
            return None, nested, ""
        head = os.path.basename(words[0])
        if head in WRAPPERS:
            if head == "xargs":
                via_xargs = True
            words = _unwrap(head, words)
            if words is None:
                return None, nested, ""
            continue
        break
    if head == "find":
        for idx, w in enumerate(words):
            if w in ("-exec", "-execdir", "-ok", "-okdir"):
                sub = []
                for x in words[idx + 1:]:
                    if x in (";", "+"):
                        break
                    sub.append(x)
                r, nn, _h = _analyze(sub, depth)
                if r:
                    return r, nested, head
                nested.extend(nn)
        return None, nested, head
    if head in SHELLS or head == "su":
        for idx, w in enumerate(words[1:], 1):
            if (w == "-c" or re.match(r"^-[A-Za-z]*c[A-Za-z]*$", w)) and idx + 1 < len(words):
                nested.append(words[idx + 1])
                break
        return None, nested, head
    if head == "eval":
        nested.append(" ".join(words[1:]))
        return None, nested, head
    if head == "kill":
        return _kill_rule(words[1:], via_xargs), nested, head
    return None, nested, head


def _fallback(cmd):
    if "--" in cmd:
        return False, ""
    if _FB_PAIR.search(cmd) or _FB_SOLO.search(cmd):
        return True, "따옴표 파싱 실패 후 거친 판정으로 음수 pid 의심 형식을 감지함"
    return False, ""


def judge(cmd, depth=0):
    """명령 문자열이 음수 pid kill 형식이면 (True, 사유), 아니면 (False, '')."""
    if not isinstance(cmd, str) or "kill" not in cmd:
        return False, ""
    try:
        segs, subs = _lex(cmd)
    except _LexError:
        return _fallback(cmd)
    nested = list(subs)
    for seg in segs:
        reason, nn, head = _analyze(seg["w"], depth)
        if reason:
            return True, reason
        nested.extend(nn)
        if seg["hd"] and head in HEREDOC_SHELLS:
            nested.extend(seg["hd"])
    if depth + 1 > MAX_DEPTH:
        return False, ""
    for sub in nested:
        blocked, why = judge(sub, depth + 1)
        if blocked:
            return True, why
    return False, ""


MESSAGE = (
    "음수 pid kill 차단 — 이 머신의 procps 4.0.4 kill 은 '-1' 로 시작하는 음수 pid 의 첫 글자만 읽어 "
    "kill(-1)(전체 프로세스 대상, 전 세션 사망)로 처리한다. 사유: {why}. "
    "안전 형식은 신호를 -s 로 주고 '--' 뒤에 대상을 두는 것이다. 예: kill -s KILL -- -<pgid>. "
    "pid 를 직접 다루는 코드는 pid<=1 거부를 코드에서 책임진다. 참고 메모리: procps_kill_negative_pid."
)


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
        ti = data.get("tool_input") or {}
        cmd = ti.get("command") or ti.get("cmd") or ""
        blocked, why = judge(cmd)
    except Exception as exc:  # fail-open: 판정 내부 오류는 통과시키고 흔적만 남긴다
        try:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            logdir = os.path.join(root, "logs")
            try:
                d = os.path.dirname(os.path.abspath(__file__))
                if d not in sys.path:
                    sys.path.insert(0, d)
                import harness_paths
                if harness_paths.mode() == "release":
                    logdir = harness_paths.logs_dir()
            except Exception:
                pass
            if os.path.isdir(logdir):
                with open(os.path.join(logdir, "kill_negpid_guard.log"), "a", encoding="utf-8") as f:
                    f.write("internal_error %s\n" % type(exc).__name__)
        except Exception:
            pass
        return 0
    if blocked:
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": MESSAGE.format(why=why)}}
        sys.stdout.write(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
