# 판 트리·저장소에서 인터프리터 없이 직접 실행되는 파일을 찾아 실행 비트 누락을 세는 공용 판정 모듈(C7 D-77)
"""exec_bit_scan — 직접 실행 대상의 실행 비트 판정(감사 --repo-refs 와 배포기 verify 가 같이 쓴다).

배경(D-77): 배포기는 git 모드대로 판을 만든다(100644 → 판 -r--r--r--). core.fileMode=false 저장소에서는
작업 사본에만 x 가 남아 있어 BR 전에는 동작했지만, 판 트리로 옮긴 뒤 tmux after-split-window 가 부르는
tmux-main-tiled.sh 가 126 으로 죽어 팀원 pane 생성이 실패했다.

직접 실행 대상(인터프리터 없이 경로를 명령으로 실행하는 곳)만 센다.
  1) settings 매니페스트 hook 명령의 첫 토큰, time_budget.sh 래퍼가 exec 하는 넷째 토큰
  2) tmux.conf 의 run-shell·copy-pipe·#() 가 부르는 스크립트
  3) 플러그인 셸·파이썬 코드에서 명령 위치(줄 처음(들여쓰기 포함)·then·do·else 뒤·; & | ( 뒤·$( ·exec·timeout N·nohup·setsid 뒤)에 놓인 경로.
     바로 앞이 bash·sh·python·source·. 이면 인터프리터 실행이라 세지 않는다.
  4) bin 바로 아래 확장자 없는 명령 파일(PATH 실행). .bak 사본은 뺀다.
보조 폴더(backup·candidates·tests)와 test_* 파일은 호출 지점·대상 모두 뺀다(시험 고정본·보관본).
한계: 저장소 밖 호출자(crontab·사용자 셸 설정)는 보지 않는다. 변수로 조립한 경로는 이름이 하나로 정해질 때만 센다.
"""
import json
import os
import re
import subprocess
import sys

SKIP_DIRS = ("/backup/", "/candidates/", "/tests/")
CMD_EXT = (".sh", ".py")
# [D-85] 줄 처음은 들여쓰기(if·for·함수 본문 안)를 허용하고, then·do·else 바로 뒤의 명령 위치도 센다
SH_RX = re.compile(
    r"""(?:^\s*|[;&|(]\s*|\$\(\s*|\b(?:then|do|else)\s+|\bexec\s+|\btimeout\s+\S+\s+|\bnohup\s+|\bsetsid\s+)["']?"""
    r"""(\$\{?[A-Za-z_]\w*\}?/[\w./-]+\.(?:sh|py)|~/[\w./-]+\.(?:sh|py)|/[\w./-]+\.(?:sh|py))["']?""")
PY_RX = re.compile(
    r"""(?:subprocess\.(?:run|Popen|call|check_call|check_output)\(\s*\[\s*|os\.(?:system|exec\w*|spawn\w*)\(\s*)"""
    r"""["']((?:~|/)[\w./-]+\.(?:sh|py))["']""")
INTERP_RX = re.compile(r"""\b(bash|sh|dash|zsh|python3?|source|\.)\s+(-\S+\s+)*["']?$""")
TMUX_RX = re.compile(
    r"""(?:run-shell(?:\s+-b)?\s+['"]?(?:\\?[A-Z_]+=\S+\s+)*|copy-pipe[\w-]*\s+['"]|#\()(\\?~?/?[^\s'"]+\.(?:sh|py))""")
ANCHORS = (("/hooks/", "hooks"), ("/scripts/", "scripts"))


def _skip(path):
    p = path.replace(os.sep, "/")
    return any(s in p for s in SKIP_DIRS) or os.path.basename(p).startswith("test_")


def _index(plugin_dir):
    """기준 이름 → 경로 목록(보조 폴더 제외)."""
    idx = {}
    for dp, dns, fns in os.walk(plugin_dir):
        dns[:] = [d for d in dns if d not in ("backup", "candidates", "tests", "__pycache__", ".git")]
        for f in fns:
            if f.endswith(CMD_EXT):
                idx.setdefault(f, []).append(os.path.join(dp, f))
    return idx


def _resolve(tok, plugin_dir, bin_dir, idx):
    """호출 토큰 → 플러그인·bin 안의 실제 파일(정해지지 않으면 None)."""
    t = tok.strip("'\"").lstrip("\\")
    if t.startswith("@HARNESS_HOME@/"):
        p = os.path.join(plugin_dir, t[len("@HARNESS_HOME@/"):])
        return p if os.path.isfile(p) else None
    for anchor, sub in ANCHORS:
        k = t.find(anchor)
        if k >= 0:
            p = os.path.join(plugin_dir, sub, t[k + len(anchor):])
            if os.path.isfile(p):
                return p
    k = t.rfind("/bin/")
    if k >= 0 and bin_dir:
        p = os.path.join(bin_dir, t[k + len("/bin/"):])
        if os.path.isfile(p):
            return p
    c = idx.get(os.path.basename(t), [])
    return c[0] if len(c) == 1 else None


def _commands(x):
    if isinstance(x, dict):
        for k, v in x.items():
            if k == "command" and isinstance(v, str):
                yield v
            else:
                yield from _commands(v)
    elif isinstance(x, list):
        for v in x:
            yield from _commands(v)


class ScanError(RuntimeError):
    """[D-85] 판정 입력(매니페스트·tmux 설정·코드 파일)을 읽지 못했다 — 누락 0 이 아니라 판정 불가."""


def sites(plugin_dir, bin_dir=None):
    """직접 실행 대상 {절대경로: [이유, …]}.
    [D-85] 매니페스트·tmux.conf 가 없거나 읽기·해석에 실패하거나 코드 파일을 못 읽으면 ScanError 를 낸다
    (빈값으로 넘기면 그 호출 지점이 통째로 빠져 누락 0 으로 거짓 통과한다 — 호출부가 UNKNOWN 으로 남긴다)."""
    idx = _index(plugin_dir)
    out = {}

    def add(tok, why):
        p = _resolve(tok, plugin_dir, bin_dir, idx)
        if p and not _skip(p):
            out.setdefault(p, []).append(why)

    man = os.path.join(plugin_dir, "settings_hooks_manifest.json")
    try:
        with open(man, encoding="utf-8") as f:
            md = json.load(f)
    except (OSError, ValueError) as e:
        raise ScanError("매니페스트 판독 실패 %s: %s" % (man, e))
    if not isinstance(md, dict):
        raise ScanError("매니페스트 형식 오류(객체 아님) %s" % man)
    for c in _commands(md):
        t = c.split()
        if t and t[0].startswith("@HARNESS_HOME@/"):
            add(t[0], "manifest: " + c[:80])
            if os.path.basename(t[0]) == "time_budget.sh" and len(t) >= 4:
                add(t[3], "time_budget exec: " + c[:80])
    tc = os.path.join(plugin_dir, "tmux", "tmux.conf")
    try:
        with open(tc, encoding="utf-8", errors="replace") as f:
            for i, ln in enumerate(f, 1):
                if ln.lstrip().startswith("#"):
                    continue
                for m in TMUX_RX.finditer(ln):
                    add(m.group(1), "tmux.conf:%d" % i)
    except OSError as e:
        raise ScanError("tmux.conf 판독 실패 %s: %s" % (tc, e))
    for dp, dns, fns in os.walk(plugin_dir):
        dns[:] = [d for d in dns if d not in ("backup", "candidates", "tests", "__pycache__", ".git")]
        for fn in fns:
            if not fn.endswith(CMD_EXT) or fn.startswith("test_"):
                continue
            fp = os.path.join(dp, fn)
            try:
                with open(fp, encoding="utf-8", errors="replace") as f:
                    lines = f.read().split("\n")
            except OSError as e:     # [D-85 자체 발견] 못 읽은 파일의 호출 지점을 빼고 0 으로 세지 않는다
                raise ScanError("코드 파일 판독 실패 %s: %s" % (fp, e))
            in_arr = False      # [D-85] 여러 줄 배열 X=( … ) 안의 원소는 명령 위치가 아니다
            for i, ln in enumerate(lines, 1):
                cont = i > 1 and lines[i - 2].rstrip().endswith("\\")   # 앞 줄 \ 로 이어진 줄의 첫 토큰은 인자다
                if in_arr and ln.lstrip().startswith(")"):
                    in_arr = False
                    continue
                if ln.lstrip().startswith("#"):
                    continue
                # 파이썬은 문자열 튜플·인자에 경로가 흔해 셸 꼴 대신 실행 API 첫 요소만 센다
                for m in (PY_RX if fn.endswith(".py") else SH_RX).finditer(ln):
                    if INTERP_RX.search(ln[:m.start(1)].rstrip("\"'")):
                        continue
                    if (in_arr or cont) and not ln[:m.start(1)].strip(" \t\"'"):
                        continue        # 줄 처음 꼴만 뺀다(같은 줄의 ; && 뒤 명령은 그대로 센다)
                    add(m.group(1), "%s:%d" % (os.path.relpath(fp, plugin_dir), i))
                if not fn.endswith(".py") and re.search(r"=\(\s*$", ln):
                    in_arr = True
    if bin_dir and os.path.isdir(bin_dir):
        for fn in sorted(os.listdir(bin_dir)):
            fp = os.path.join(bin_dir, fn)
            if "." in fn or os.path.islink(fp) or not os.path.isfile(fp):
                continue
            out.setdefault(fp, []).append("bin(PATH 명령)")
    return out


def stat_mode(path):
    """파일 시스템 권한 기준 실행 가능 여부(판 트리용)."""
    try:
        return bool(os.stat(path).st_mode & 0o111)
    except OSError:
        return False


def git_mode_fn(repo):
    """git 색인 모드 기준 실행 가능 여부(저장소용 — core.fileMode=false 라 작업 사본 x 는 믿지 않는다)."""
    r = subprocess.run(["git", "-C", repo, "ls-files", "-s"], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:   # 비git 트리를 '전부 누락'으로 세지 않는다 — 호출부가 UNKNOWN 으로 남긴다
        raise RuntimeError("git ls-files -s rc=%d" % r.returncode)
    modes = {}
    for ln in r.stdout.splitlines():
        try:
            meta, p = ln.split("\t", 1)
        except ValueError:
            continue
        modes[os.path.abspath(os.path.join(repo, p))] = meta.split()[0]   # 링크(120000)가 대상 모드를 덮지 않게 실경로로 풀지 않는다
    return lambda path: modes.get(os.path.abspath(path)) == "100755"


def missing(plugin_dir, bin_dir=None, mode_of=stat_mode):
    """실행 비트가 없는 직접 실행 대상 [(경로, [이유…])]."""
    return [(p, w) for p, w in sorted(sites(plugin_dir, bin_dir).items()) if not mode_of(p)]


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="직접 실행 대상의 실행 비트 누락을 센다")
    ap.add_argument("--plugin", required=True, help="플러그인 폴더(판: <판>/plugins/harness, 저장소: src/plugins/harness)")
    ap.add_argument("--bin", default=None, help="bin 폴더(판: <판>/bin, 저장소: src/bin)")
    ap.add_argument("--git", default=None, help="저장소 루트 — 주면 git 색인 모드로 판정")
    a = ap.parse_args(argv)
    fn = git_mode_fn(a.git) if a.git else stat_mode
    allp = sites(a.plugin, a.bin)
    miss = [(p, allp[p]) for p in sorted(allp) if not fn(p)]
    base = os.path.dirname(os.path.dirname(os.path.abspath(a.plugin)))
    for p, w in miss:
        print("EXEC_BIT_MISS %s %s" % (os.path.relpath(p, base), " | ".join(w[:2])))
    print("EXEC_SITES %d" % len(allp))
    print("EXEC_BIT_MISSING %d" % len(miss))
    return 1 if miss else 0


if __name__ == "__main__":
    sys.exit(main())
