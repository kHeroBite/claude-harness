# 하네스 active 판 표식 commit 과 AI 원본 HEAD 를 비교해 미배포 차이를 1줄로 알리는 점검기(C4-65)
"""하네스 미배포 차이 점검기.

`<하네스 홈>/active/.harness_root` 표식의 commit 과 AI 원본 저장소 HEAD 가 다르면
`📦 [하네스 미배포] active=<sha12> AI=<sha12> 차이 N커밋 — 배포 필요` 1줄을 낸다.
같으면, 또는 active·표식·AI 원본이 없으면 아무것도 내지 않는다.
전체 실행은 1초 상한이며, 어떤 실패든 출력 없이 rc=0 으로 끝난다(SessionStart·ofinish 가 부른다).

하네스 홈: --home, 없으면 `~/.harness`(렌더 모드 settings_hooks_sync.harness_mode·claude-as 와 같은 고정 경로).
AI 원본: --ai-root, 없으면 포인터 `<홈>/state/ai_root`·`~/.config/claude-harness/ai_root` 첫 줄,
없으면 이 파일이 `<루트>/.claude/scripts/` 아래에 있을 때 그 루트.
이 문구는 settings 드리프트 경고와 다른 '미배포 차이' 다(드리프트는 settings_session_sync 가 따로 알린다).
--brief 는 같은 판정으로 `active=<sha12> AI=<sha12>` 만 낸다(settings_session_sync 의 문구 선택용, 판정 단일 출처).
"""
import json
import os
import re
import signal
import subprocess
import sys
import time

LIMIT_SEC = 1.0
SHA_RE = re.compile(r"[0-9a-f]{7,40}")


class _Timeout(Exception):
    pass


def _alarm(_sig, _frm):
    raise _Timeout()


def _first_line(path):
    try:
        with open(path, encoding="utf-8") as f:
            v = f.readline().strip()
    except OSError:
        return None
    if not v.startswith("/"):
        return None
    return v.rstrip("/") or "/"


def _home(arg):
    if arg:
        return arg if arg.startswith("/") else None
    h = os.environ.get("HOME", "")
    if not h.startswith("/"):
        return None
    return os.path.join(h, ".harness")


def _ai_root(arg, home):
    if arg:
        return arg if arg.startswith("/") else None
    cands = [os.path.join(home, "state", "ai_root")]
    h = os.environ.get("HOME", "")
    if h.startswith("/"):
        cands.append(os.path.join(h, ".config", "claude-harness", "ai_root"))
    for p in cands:
        v = _first_line(p)
        if v:
            return v
    here = os.path.dirname(os.path.realpath(__file__))
    tail = os.sep + os.path.join(".claude", "scripts")
    if here.endswith(tail):
        return here[: -len(tail)] or "/"
    return None


def _git(root, args, deadline):
    left = deadline - time.monotonic()
    if left <= 0.05:
        return None
    r = subprocess.run(["git", "-C", root] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, timeout=left, check=False)
    if r.returncode != 0:
        return None
    return r.stdout.decode("utf-8", "replace").strip()


def _parse(argv):
    o = {"--home": None, "--ai-root": None, "--brief": False}
    i = 0
    while i < len(argv):
        if argv[i] == "--brief":
            o["--brief"] = True
            i += 1
        elif argv[i] in o and i + 1 < len(argv):
            o[argv[i]] = argv[i + 1]
            i += 2
        else:
            i += 1
    return o


def check(argv):
    """미배포 차이 문구 1줄 또는 None."""
    deadline = time.monotonic() + LIMIT_SEC - 0.1
    o = _parse(argv)
    home = _home(o["--home"])
    if not home:
        return None
    active = os.path.join(home, "active")
    if not os.path.isdir(active):
        return None
    try:
        with open(os.path.join(active, ".harness_root"), encoding="utf-8") as f:
            marker = json.load(f)
    except (OSError, ValueError):
        return None
    a_sha = str((marker or {}).get("commit") or "").lower() if isinstance(marker, dict) else ""
    if not SHA_RE.fullmatch(a_sha):
        return None
    root = _ai_root(o["--ai-root"], home)
    if not root or not os.path.exists(os.path.join(root, ".git")):
        return None
    head = (_git(root, ["rev-parse", "HEAD"], deadline) or "").lower()
    if not SHA_RE.fullmatch(head):
        return None
    if head.startswith(a_sha) or a_sha.startswith(head):
        return None
    if o["--brief"]:
        return "active=%s AI=%s" % (a_sha[:12], head[:12])
    n = _git(root, ["rev-list", "--count", "%s..%s" % (a_sha, head)], deadline)
    n = n if n and n.isdigit() else "?"
    return "📦 [하네스 미배포] active=%s AI=%s 차이 %s커밋 — 배포 필요" % (a_sha[:12], head[:12], n)


def main(argv):
    try:
        signal.signal(signal.SIGALRM, _alarm)
        signal.setitimer(signal.ITIMER_REAL, LIMIT_SEC)
        msg = check(argv)
        signal.setitimer(signal.ITIMER_REAL, 0)
        if msg:
            sys.stdout.write(msg + "\n")
            sys.stdout.flush()
    except BaseException:  # noqa: BLE001 — 어떤 실패도 조용히 끝낸다(hook 출력 오염 금지)
        pass
    return 0


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    finally:
        os._exit(0)
