#!/usr/bin/env python3
# AI 저장소 구조 개편(BR) — 개발 원본을 src/ 아래로 git mv 하고 저장소 상대경로 표기를 다시 쓰는 정본 저장소 전용 마이그레이션
"""m0002_repo_src_layout (정본 저장소 전용, 계획 conv_179552300797 §5-12).

사용법
  python3 -B m0002_repo_src_layout.py --dry-run --repo <저장소> [--out <json>]
  python3 -B m0002_repo_src_layout.py --apply   --repo <격리 복제본> [--stage move|rewrite|all] [--out <json>]
  python3 -B m0002_repo_src_layout.py --refs    --repo <저장소>          남은 옛 경로 표기 수(REPO_REFS n)

동작
  (1) 매핑표(MAPPING)대로 추적 파일을 git mv 한다(AGENTS.md 는 CLAUDE.md 와 같은 내용이라 추적 삭제).
  (2) 다시 쓰기 범위(REPLACE_SCOPE_*) 안 추적 텍스트 파일에서 저장소 상대경로 표기를 새 경로로 바꾼다.
      - 기본 규칙: 앞 글자가 단어·$·~·}·.·/·- 가 아닌 옛 경로(폴더는 뒤에 '/', 파일은 경계 문자)만.
        실행 경로($HOME/.claude/…·~/.claude/…·<절대경로>/.claude/…)는 앞 글자가 '/' 라 바뀌지 않는다.
      - 변수 규칙: tests/** 에서 그 파일이 REPO|ROOT 를 "$(cd "$HERE/../.." …)" 로 정한 경우에만
        $REPO/<옛 경로>·${ROOT}/<옛 경로> 꼴을 바꾼다.
      - 배치표 2종(deploy_map.json·harness_bundle_manifest.json)은 "src" 키 값과 required·exclude_globs·
        hooks.sources 목록 값을 키 단위로 바꾼다(배포 매핑 항등화: src = "src/" + dst 꼴).
      - 기록 문서(docs/manuals·research·prd·archive, HISTORY, LESSONS)와 자기 참조 도구(REPLACE_EXCLUDE)는 바꾸지 않는다.
      - [C7] 변수 규칙 일반화: tests/**·src/** 에서 자기 폴더 기준 '..' 개수가 파일 깊이와 같은(또는 tests/** 의
        git rev-parse --show-toplevel) 변수는 이름과 무관하게 저장소 루트로 보고 $NAME/<옛 경로> 를 바꾼다. 옮긴 파일의
        그 정의는 '..' 개수를 새 깊이로 맞춘다(root_depth).
      - [C7] 절대경로 규칙: <홈>/Project/AI/<옛 경로> 중 AI 루트 링크가 생기지 않는 것(script/*·MCP-Servers/*·
        .wsl-home/tmux.conf·settings_hooks_*)만 바꾼다. 배포본 치환표에는 같은 결과를 내는 새 경로 줄을 더한다.
      - [C7] .gitignore 앞 슬래시 꼴(/<옛 경로>)을 바꾸고 BR 뒤 배포판 링크·dev 무시 블록을 더한다.
      - [C7] 승격기 보관소·후보 사본·로그(REPLACE_KEEP_PREFIX)와 등록부·핀 대상(실행 때 등록부를 읽는다)은 바꾸지 않는다.
        --refs 는 REPO_REFS·REPO_VAR_REFS·ABS_DANGLING·PINNED_REFS(정보)를 낸다.
      - [C7 D-63] 기본 규칙은 저장소 루트에서 쓰는 파일(tests/**·저장소 문서·AI 저장소 전용 도구 2개)에만 적용하고,
        앞 글자가 역슬래시면 바꾸지 않는다. 루트 변수·루트 깊이 규칙은 src/** 중 시험·저장소 도구에만 적용한다.
        hook·스킬·스크립트 런타임 코드의 '.claude/<x>' 표기(설치 위치·실행 프로젝트·정규식·glob)는 바꾸지 않는다.
      - [C7 BR-fixup2] 조각 경로 규칙: tests/**·src 시험·저장소 도구의 python(.py, .sh 안 python heredoc)에서
        os.path.join(<저장소 루트>, ".claude", "<x>", …) 꼴을 ast 로 찾아 바꾼다(첫 인자가 저장소 루트일 때만 —
        자기 파일 위치 기준 '..' 수 = 파일 폴더 깊이, 또는 셸 루트 변수를 os.environ·sys.argv 로 받은 값).
        --refs 는 REPO_SPLIT_REFS 도 낸다. 런타임 자산은 범위 밖이다(D-63 규칙 유지).
  커밋은 하지 않는다(호출자가 move·rewrite 를 나눠 커밋해 revert 시험을 할 수 있게).

안전
  --apply 는 격리 복제본만 받는다. 정본 AI 저장소(또는 그 worktree)와 git 공통 폴더가 같으면 거부하고,
  복제본 표식(remote.origin.pushurl=DISABLED_NO_PUSH)이 없으면 거부한다(rc=3). --dry-run·--refs 는 읽기만 한다.
  하네스 갱신 엔진의 수신 머신 마이그레이션 계약(--harness-home·--ai-root)으로 불리면 'M0002 SKIP' 만 내고 끝난다.

rc: 0 정상 / 2 실패 / 3 거부 / 64 인자 오류
"""
import argparse
import ast
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys

RC_OK, RC_FAIL, RC_REFUSE, RC_ARGS = 0, 2, 3, 64
PUSH_DISABLED = "DISABLED_NO_PUSH"
H = "src/plugins/harness"
# (1) 경로 매핑표 — 계획 §5-12 (1). settings_hooks_manifest 는 현행 배포 배치(deploy_map dst
#     plugins/harness/settings_hooks_manifest.json)와 같은 이름·위치로 둔다(배포 판 트리 동일 조건, 자율 결정).
MAPPING = [
    [".claude/hooks", H + "/hooks"],
    [".claude/skills", H + "/skills"],
    [".claude/scripts", H + "/scripts"],
    [".claude/agents", H + "/agents"],
    [".claude/commands", H + "/commands"],
    [".claude/config", H + "/config"],
    [".claude/lib", H + "/lib"],
    [".claude/settings_hooks_manifest.json", H + "/settings_hooks_manifest.json"],
    [".claude/settings_hooks_retired.json", H + "/settings_hooks_retired.json"],
    [".claude/settings.json", H + "/project/settings.json"],
    ["CLAUDE.md", H + "/CLAUDE.md"],
    ["AGENTS.md", None],
    ["script/statusline.py", H + "/statusline.py"],
    ["script/cmon_parse.py", H + "/script/cmon_parse.py"],
    ["script/cmon_ui.py", H + "/script/cmon_ui.py"],
    ["script/wt_tabs.ps1", H + "/script/wt_tabs.ps1"],
    ["script/wt_title_watch.py", H + "/script/wt_title_watch.py"],
    ["MCP-Servers/oio-mcp-server", H + "/mcp-servers/oio"],
    ["MCP-Servers/oio-rs", H + "/mcp-servers/oio-rs"],
    ["bin", "src/bin"],
    [".wsl-home/tmux.conf", H + "/tmux/tmux.conf"],
]
# .mcp.json.example 은 옮기지 않는다(자율 결정): 계획 §5-12 (1)은 config/mcp.template.json 이지만 C5 §16 에서
# MCP 정의가 config/mcp.python.json·mcp.rs.json 으로 바뀌었고, config 폴더로 옮기면 배포 판 트리에 파일이 하나 늘어
# "BR 전·후 판 트리 동일" 조건이 깨진다. 제자리에 두고 B14 정리 때 처분을 다시 정한다.
# (2) 다시 쓰기 범위 — 이동 뒤 경로 기준
REPLACE_SCOPE_PREFIX = ("src/", "tests/", "codex-harness/")
REPLACE_SCOPE_FILES = (".claude/rules/docs-map.md", "PROJECT.md", "hooks.md", "plan/index.json", ".gitignore")
# 일반 이름이라 본문 기본 규칙에서 뺀 파일 매핑(다른 프로젝트 파일 표기와 구별 불가) — 배치표 키 단위 규칙만 적용
NO_TEXT_REPLACE = {"CLAUDE.md", "AGENTS.md", ".claude/settings.json", ".mcp.json.example"}
# 옛 경로를 데이터로 담은 자기 참조 도구(이동 뒤 경로) — 바꾸면 도구가 깨진다
REPLACE_EXCLUDE = {
    H + "/scripts/migrations/m0002_repo_src_layout.py",
    "tests/harness_canon/rehearse_br.py",
    "tests/harness_canon/test_repo_layout.sh",
}
# 배치표(이동 뒤 경로) — 키 단위 다시 쓰기
CONFIG_JSON = (H + "/config/deploy_map.json", H + "/scripts/harness_bundle_manifest.json")
CONFIG_LIST_KEYS = ("required", "exclude_globs", "sources")
# [C7 BR-fixup2] AI 저장소 bin(→ src/bin) 실행기 이름 — 기본 규칙이 'bin/<x>' 를 이 이름일 때만 저장소 bin 으로 본다
#   (tests/test_harness_aged.py 의 빌드 출력 픽스처 "bin/old" 등이 C7:BR-rewrite 에서 src/bin 으로 잘못 바뀐 결함 정정).
#   bin 에 실행기를 더하면 이 목록도 고친다(한계: 정적 목록).
BIN_ENTRY_ALT = ("cc|ccc|lcc|lccc|cas|claude-as|cmon|cmon-refresh|co|coc|pdcon|backup\\.sh|conv_backup\\.sh|"
                 "harness-rollback|harness_backup\\.sh|harness_snapshot\\.sh|cc\\.bak\\.\\d+|ccc\\.bak\\.\\d+")
VAR_DEF_RE = re.compile(r'(?m)^\s*(REPO|ROOT)="?\$\(cd "\$HERE/\.\./\.\."')
# ---- [C7] 보강(계획 conv_179576202117 §3-2) ----
# (마) 다시 쓰기·count_refs 공통 제외 — 승격기 보관소(내용 주소 고정본: 이름 = sha256)·후보 사본·승격기 로그.
#      바꾸면 보관소 무결성(sha(store/x) == x)이 깨진다(oreview H1, D-59). 이동 뒤 경로 기준 접두.
REPLACE_KEEP_PREFIX = (H + "/hooks/backup/", H + "/hooks/candidates/", H + "/hooks/logs/")
# (마-2) 승격기 등록부와 거기 핀이 걸린 파일(각 target 의 live·test)도 다시 쓰지 않는다 — 목록은 실행 때 등록부를 읽어 만든다.
GP_REGISTRY_REL = "lib/" + "guard_promote" + ".json"   # hooks 기준
# (나) 절대경로 규칙 — AI 루트 링크가 생기지 않는 옛 경로만(그 밖의 .claude/<x>·CLAUDE.md·bin 은 BR 뒤 링크로 배포판에 풀린다)
ROOT_LINKED = {".claude/hooks", ".claude/skills", ".claude/scripts", ".claude/agents", ".claude/commands", ".claude/config",
               ".claude/lib", ".claude/settings.json", "CLAUDE.md", "AGENTS.md", "bin"}
ABS_ROOT_RX = r"((?:/home/[A-Za-z0-9._-]+|\$\{HOME\}|\$HOME|~)/Project/AI/)"
# [C7 D-63] 기본 규칙 적용 범위 — 저장소 루트 기준으로 쓰는 파일만(base_scope)
BASE_SCOPE_PREFIX = ("tests/",)
# AI 저장소 자체만 다루는 저장소 도구(코드의 '.claude/<x>' 표기가 저장소 상대경로다 — 다른 프로젝트·설치 위치에서 쓰지 않는다)
REPO_TOOL_FILES = {H + "/scripts/harness_canon_audit.py", H + "/scripts/harness_update.py"}
# (다) .gitignore — BR 뒤 AI 원본 루트의 미추적 배포판 링크 11개와 dev/(REPO_DEV_KEEP 이동처)를 무시한다
GITIGNORE_LINK_MARK = "# C7 BR 배포판 링크"
GITIGNORE_LINK_BLOCK = (GITIGNORE_LINK_MARK + "(AI 원본 루트의 미추적 링크·dev — harness_transition step repo 가 만든다)\n"
                        "/.claude/hooks\n/.claude/skills\n/.claude/scripts\n/.claude/agents\n/.claude/commands\n/.claude/config\n"
                        "/.claude/lib\n/.claude/settings.json\n/CLAUDE.md\n/AGENTS.md\n/bin\n/dev/\n")
# (가) 변수 규칙 일반화 — 자기 폴더 변수와 저장소 루트 변수 정의 꼴
_SELF_DIR_RX = re.compile(r'(?m)^\s*(?:export\s+|local\s+|readonly\s+)?([A-Za-z_]\w*)="?\$\((?:cd\s+"?)?\$\(dirname\s+"?'
                          r'(?:\$0|\$\{BASH_SOURCE\[0\]\}|\$\{BASH_SOURCE:-\$0\}|\$\(readlink\s+-f\s+"?(?:\$0|\$\{BASH_SOURCE\[0\]\})"?\))'
                          r'"?\)"?(?:\s*&&\s*pwd(?:\s+-P)?)?\)"?\s*(?:#.*)?$')
_ROOT_DEF_RX = re.compile(r'(?m)^(\s*(?:export\s+|local\s+|readonly\s+)?([A-Za-z_]\w*)="?\$\(cd\s+"?'
                          r'(?:\$\{?([A-Za-z_]\w*)\}?|\$\(dirname\s+"?(?:\$0|\$\{BASH_SOURCE\[0\]\})"?\)))((?:/\.\.)+)(/?"?\s*&&\s*pwd)')
_TOPLEVEL_DEF_RX = re.compile(r'(?m)^\s*(?:export\s+|local\s+|readonly\s+)?([A-Za-z_]\w*)="?\$\(git\s+(?:-C\s+\S+\s+)?rev-parse\s+--show-toplevel')


def git(repo, args, check=True, timeout=600):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", LC_ALL="C.UTF-8")
    p = subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=/dev/null"] + args, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    out = p.stdout.decode("utf-8", "replace")
    if check and p.returncode != 0:
        raise RuntimeError("git %s 실패 rc=%d: %s" % (" ".join(args[:3]), p.returncode,
                                                      p.stderr.decode("utf-8", "replace")[-300:]))
    return p.returncode, out


def tracked(repo, path):
    _, out = git(repo, ["ls-files", "--", path], check=False)
    return [l for l in out.splitlines() if l]


def is_file_map(old):
    return "." in os.path.basename(old)


# ---------------------------------------------------------------- 규칙
def build_rules(mapping=None):
    """기본 규칙 (정규식, 새 문자열, 표지)."""
    rules = []
    for old, new in (mapping or MAPPING):
        if new is None or old in NO_TEXT_REPLACE:
            continue
        tail = r"(?=[\s\"'`)\],:;>|]|$)" if is_file_map(old) else r"(?=/)"
        if old == "bin":   # [C7 BR-fixup2] 'bin/' 은 빌드 출력 픽스처 이름과 겹친다 — AI bin 실행기 이름(또는 폴더 자체)일 때만
            tail = r"(?=/(?:%s)(?![\w.-])|/(?=[\s\"'`)\]]|$))" % BIN_ENTRY_ALT
        # [C7 D-63] 앞 글자가 역슬래시면(정규식 이스케이프 '\.claude') 절대 바꾸지 않는다
        # [C7 BR-fixup2] '<커밋 sha>:<경로>'(git show 등 옛 커밋 안의 경로)는 그 커밋 배치라 바꾸지 않는다
        rules.append((re.compile(r"(?<![\w$~}./\\-])(?<![0-9a-f]{7}:)" + re.escape(old) + tail), new, old))
    return rules


def build_var_rules(mapping=None):
    """변수 규칙 — $REPO/·${ROOT}/ 접두(tests/** 에서 저장소 루트로 정의된 파일만)."""
    rules = []
    for old, new in (mapping or MAPPING):
        if new is None:
            continue
        tail = r"(?=[\s\"'`)\],:;>|]|$)" if is_file_map(old) else r"(?=/|[\"'\s]|$)"
        rules.append((re.compile(r"(?<!\\)(\$\{?(?:REPO|ROOT)\}?/)" + re.escape(old) + tail), r"\g<1>" + new, "var:" + old))
    return rules


def in_scope(path):
    return (path.startswith(REPLACE_SCOPE_PREFIX) or path in REPLACE_SCOPE_FILES) and path not in REPLACE_EXCLUDE


def var_scope(path, text):
    return path.startswith("tests/") and bool(VAR_DEF_RE.search(text))


# [C7 BR-fixup4a] 줄 표식 'BR_KEEP: <사유>' — tests/ 아래 파일에서만, 사유가 있을 때만 그 줄을 다시 쓰기·REPO_REFS 에서 뺀다.
#   (시험 픽스처가 옛 배치 문자열을 일부러 쓰는 줄). 자기 신고라 숨기지 않는다: count_detail 이 keep_marked 개수·목록을 따로 낸다.
BR_KEEP_RX = re.compile(r"BR_KEEP:[ \t]*(\S[^\n]*)")


def br_keep_line(pf, line):
    """tests/ 파일의 줄에 사유 있는 'BR_KEEP: <사유>' 가 있으면 그 사유, 아니면 None."""
    if not pf.startswith("tests/"):
        return None
    m = BR_KEEP_RX.search(line)
    return m.group(1).strip() if m and m.group(1).strip() else None


def rewrite_text(text, rules, pf=""):
    hits, lines, by = 0, 0, {}
    out = []
    for line in text.split("\n"):
        nl = line
        if br_keep_line(pf, line):
            out.append(nl)
            continue
        for rx, rep, label in rules:
            nl, n = rx.subn(rep, nl)
            if n:
                hits += n
                by[label] = by.get(label, 0) + n
        if nl != line:
            lines += 1
        out.append(nl)
    return "\n".join(out), hits, lines, by


def _map_value(v, mapping):
    for old, new in mapping:
        if new is None:
            continue
        if v == old:
            return new
        if not is_file_map(old) and v.startswith(old + "/"):
            return new + v[len(old):]
    return v


def rewrite_config_json(text, mapping=None):
    """배치표 키 단위 다시 쓰기. 형식(들여쓰기·한 줄 객체)을 보존하려고 텍스트에서 값만 바꾼다."""
    mapping = mapping or MAPPING
    hits = 0

    def sub_src(m):
        nonlocal hits
        nv = _map_value(m.group(2), mapping)
        if nv != m.group(2):
            hits += 1
        return m.group(1) + nv + '"'
    text = re.sub(r'("src"\s*:\s*")([^"\\]*)"', sub_src, text)
    # 목록 키(required·exclude_globs·sources)는 그 목록 구간 안의 문자열만 바꾼다(같은 문자열의 dst 값은 그대로)
    out, pos = [], 0
    for m in re.finditer(r'"(%s)"\s*:\s*\[' % "|".join(CONFIG_LIST_KEYS), text):
        if m.start() < pos:
            continue
        i, in_s, esc = m.end(), False, False
        while i < len(text):
            ch = text[i]
            if in_s:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_s = False
            elif ch == '"':
                in_s = True
            elif ch == "]":
                break
            i += 1
        span = text[m.end():i]

        def sub_item(sm):
            nonlocal hits
            nv = _map_value(sm.group(1), mapping)
            if nv != sm.group(1):
                hits += 1
            return '"' + nv + '"'
        out.append(text[pos:m.end()])
        out.append(re.sub(r'"((?:[^"\\]|\\.)*)"', sub_item, span))
        pos = i
    out.append(text[pos:])
    res, n2 = _bundle_src_rules("".join(out), mapping)
    return res, hits + n2


def _abs_map(rest, mapping):
    """AI 루트 아래 옛 상대경로 → 새 경로(AI 루트 링크가 생기지 않는 매핑만). 해당 없으면 None."""
    for old, new in mapping:
        if new is None or old in ROOT_LINKED:
            continue
        if rest == old or (not is_file_map(old) and rest.startswith(old + "/")):
            return new + rest[len(old):]
    return None


_BUNDLE_FROM_RX = re.compile(r'^(\s*\{"id": ")([^"]+)(", "from": ")(/home/[^/"]+/Project/AI)(?:/([^"]*))?(".*)$')
_BUNDLE_PFX_RX = re.compile(r'^(\s*\{"prefix": ")(/home/[^/"]+/Project/AI)(?:/([^"]*))?(".*)$')


def _bundle_src_rules(text, mapping):
    """[C7] 배포본 빌드 치환표(harness_bundle_manifest.json 의 rewrite·py_rewrite)에 새 src 경로 줄을 옛 줄 바로 앞에 더한다.
    절대경로 규칙이 원천 표기를 새 경로로 바꿔도 배포본 산출이 BR 전과 같게 하려는 것이다(AI 루트 전체 → current 앞에
    src/plugins/harness → current, 옛 개별 경로 줄마다 같은 to·suffix 의 새 경로 줄). 이미 있으면 더하지 않는다(멱등)."""
    if '"py_rewrite"' not in text or '"rewrite"' not in text:
        return text, 0
    lines = text.split("\n")
    have, out, n = set(lines), [], 0
    for ln in lines:
        ins = None
        m = _BUNDLE_FROM_RX.match(ln)
        if m:
            ai, rest = m.group(4), m.group(5)
            nv = H if rest is None else _abs_map(rest, mapping)
            if nv:
                ins = m.group(1) + m.group(2) + "-src" + m.group(3) + ai + "/" + nv + m.group(6)
        else:
            m = _BUNDLE_PFX_RX.match(ln)
            if m:
                ai, rest = m.group(2), m.group(3)
                nv = H if rest is None else _abs_map(rest, mapping)
                if nv and (rest is not None or '"base": "harness_current"' in m.group(4)):
                    ins = m.group(1) + ai + "/" + nv + m.group(4)
        if ins and ins not in have:
            out.append(ins)
            have.add(ins)
            n += 1
        out.append(ln)
    return "\n".join(out), n


# ---------------------------------------------------------------- [C7] 파일별 규칙(변수 일반화·절대경로·.gitignore·루트 깊이)
def _old_of(pf, mapping=None):
    """이동 뒤 경로 → 옛 경로(옮기지 않는 파일은 그대로)."""
    for old, new in (mapping or MAPPING):
        if new and (pf == new or pf.startswith(new + "/")):
            return old + pf[len(new):]
    return pf


def _depth(path):
    return path.count("/")


def _src_testish(pf):
    """[C7 D-63] src/** 중 저장소에서만 도는 시험·저장소 도구 — 루트 변수·루트 깊이 규칙을 적용해도 런타임 의미가 없다.
    그 밖의 src/** 실행 코드는 배포 판 트리에서 자기 위치 기준으로 돌기 때문에 '..' 개수·루트 변수 뜻을 바꾸면 안 된다."""
    if not pf.startswith("src/"):
        return False
    return "/tests/" in pf or pf.rsplit("/", 1)[-1].startswith("test_") or pf in REPO_TOOL_FILES


def _root_defs(pf, text, mapping=None):
    """그 파일에서 저장소 루트를 가리키는 변수 정의 [(이름, match|None, 옛 깊이로 정의됐는가)].
    자기 폴더($(dirname "$0") 또는 그 값을 담은 변수)에서 '..' 개수가 파일 깊이와 같으면 루트다(옛·새 배치 어느 쪽 깊이든).
    tests/** 는 git rev-parse --show-toplevel 꼴도 루트로 본다(src/** 의 hook 은 실행 프로젝트 루트라 제외)."""
    if not (pf.startswith("tests/") or _src_testish(pf)):
        return []
    do, dn = _depth(_old_of(pf, mapping)), _depth(pf)
    selfs = set(m.group(1) for m in _SELF_DIR_RX.finditer(text))
    res = []
    for m in _ROOT_DEF_RX.finditer(text):
        base = m.group(3)
        if base is not None and base not in selfs:
            continue
        k = m.group(4).count("..")
        if k in (do, dn):
            res.append((m.group(2), m, k == do and do != dn))
    if pf.startswith("tests/"):
        for m in _TOPLEVEL_DEF_RX.finditer(text):
            res.append((m.group(1), None, False))
    return res


def _fix_root_depth(pf, text, mapping=None):
    """옮긴 파일의 루트 변수 정의 '..' 개수를 새 깊이로 맞춘다(옮기면 같은 개수로는 루트에 닿지 않는다)."""
    do, dn = _depth(_old_of(pf, mapping)), _depth(pf)
    if do == dn or not _src_testish(pf):
        return text, 0
    selfs = set(m.group(1) for m in _SELF_DIR_RX.finditer(text))
    n = 0

    def sub(m):
        nonlocal n
        if (m.group(3) is not None and m.group(3) not in selfs) or m.group(4).count("..") != do:
            return m.group(0)
        n += 1
        return m.group(1) + "/.." * dn + m.group(5)
    return _ROOT_DEF_RX.sub(sub, text), n


def build_name_var_rules(names, mapping=None):
    """변수 규칙(일반화) — 그 파일의 저장소 루트 변수 이름들에 대한 $NAME/<옛 경로>·${NAME}/<옛 경로>."""
    if not names:
        return []
    alt = "|".join(sorted({re.escape(x) for x in names}, key=len, reverse=True))
    rules = []
    for old, new in (mapping or MAPPING):
        if new is None:
            continue
        tail = r"(?=[\s\"'`)\],:;>|]|$)" if is_file_map(old) else r"(?=/|[\"'\s]|$)"
        rules.append((re.compile(r"(?<!\\)(\$\{?(?:%s)\}?/)" % alt + re.escape(old) + tail), r"\g<1>" + new, "var:" + old))
    return rules


def build_selfrel_rules(pf, text, mapping=None):
    """[C7 BR-fixup] 자기 폴더 기준 상대 표기 — $HERE/../<옛 경로>·$(dirname "$0")/../../<옛 경로> 처럼 '..' 개수가 파일의
    옛 깊이(저장소 루트까지)와 같으면 저장소 상대경로다. 새 경로로 바꾸고 '..' 개수를 새 깊이로 맞춘다.
    적용 범위는 _root_defs 와 같다(tests/**, src 시험·저장소 도구)."""
    if not (pf.startswith("tests/") or _src_testish(pf)):
        return []
    do, dn = _depth(_old_of(pf, mapping)), _depth(pf)
    if do == 0:
        return []
    selfs = sorted({m.group(1) for m in _SELF_DIR_RX.finditer(text)}, key=len, reverse=True)
    alts = [r"\$\{?%s\}?" % re.escape(s) for s in selfs] + [r'\$\(dirname\s+"?(?:\$0|\$\{BASH_SOURCE\[0\]\})"?\)']
    base = "(?:" + "|".join(alts) + ")"
    rules = []
    for old, new in (mapping or MAPPING):
        if new is None:
            continue
        tail = r"(?=[\s\"'`)}\],:;>|]|$)" if is_file_map(old) else r"(?=[/\"'\s`)}]|$)"
        rx = re.compile(r"(?<!\\)(" + base + r")" + r"/\.\." * do + "/" + re.escape(old) + tail)
        rules.append((rx, r"\g<1>" + "/.." * dn + "/" + new, "selfrel:" + old))
    return rules


def build_abs_rules(mapping=None):
    """절대경로 규칙 — <홈>/Project/AI/<옛 경로> 중 AI 루트 링크가 생기지 않는 것만 새 경로로."""
    rules = []
    for old, new in (mapping or MAPPING):
        if new is None or old in ROOT_LINKED:
            continue
        tail = r"(?=[\s\"'`)\],:;>|]|$)" if is_file_map(old) else r"(?=/|[\"'\s`)]|$)"
        rules.append((re.compile(r"(?<![\w.\\-])" + ABS_ROOT_RX + re.escape(old) + tail), r"\g<1>" + new, "abs:" + old))
    return rules


def build_gitignore_rules(mapping=None):
    """.gitignore 앞 슬래시 꼴(/<옛 경로>, !/<옛 경로>) — 기본 규칙은 앞 글자가 '/' 라 건너뛴다."""
    rules = []
    for old, new in (mapping or MAPPING):
        if new is None or old in NO_TEXT_REPLACE:
            continue
        tail = r"(?=\s*$)" if is_file_map(old) else r"(?=/|\s*$)"
        rules.append((re.compile(r"(?m)^(!?/)" + re.escape(old) + tail), r"\g<1>" + new, "gitignore:" + old))
    return rules


def _gi_split(text):
    """[C7 BR-fixup] .gitignore 를 (규칙 적용 구간, 링크 무시 블록 이후) 로 나눈다. 링크 블록의 '/.claude/hooks' 등은
    BR 뒤 AI 원본 루트의 배포판 링크 이름이라 다시 쓰면 안 된다(재적용 멱등성)."""
    i = text.find(GITIGNORE_LINK_MARK)
    return (text, "") if i < 0 else (text[:i], text[i:])


# ---- [C7 BR-fixup2] 조각 경로 축 — python os.path.join(<저장소 루트>, ".claude", "scripts", …) 처럼 따옴표로 나뉜 옛 경로 ----
# 기본·변수 규칙은 '.claude/<x>' 한 덩어리 표기만 본다. 조각 꼴은 ast 로 첫 인자가 저장소 루트인지(자기 파일 위치 기준 '..' 수 =
# 파일 폴더 깊이) 판정해 그때만 센다·바꾼다. 임시 HOME·가짜 원본 아래 .claude 픽스처(첫 인자가 루트가 아님)는 건드리지 않는다.
#   조각 열(옛 경로 조각들) → 새 경로 조각들. 긴 열 먼저(".claude","hooks" 가 ".claude" 단독보다 앞 — 단독 매핑은 없지만 순서 고정).
SPLIT_SEQS = sorted(((tuple(o.split("/")), n.split("/")) for o, n in MAPPING if n), key=lambda x: -len(x[0]))
_PY_HEREDOC_RX = re.compile(r"""^(.*?)<<-?\s*(['"]?)([A-Za-z_]\w*)\2\s*$""")   # python 줄이거나 종결자가 PY… 일 때만 본문으로 본다


def split_scope(pf):
    return pf.startswith("tests/") or _src_testish(pf)


def _dotted(n):
    parts = []
    while isinstance(n, ast.Attribute):
        parts.append(n.attr)
        n = n.value
    if isinstance(n, ast.Name):
        parts.append(n.id)
        return ".".join(reversed(parts))
    return None


def _is_file(n):
    return isinstance(n, ast.Name) and n.id == "__file__"


def _lvl(n, cx):
    """식 n 이 가리키는 폴더가 이 파일 폴더에서 몇 단계 위인가(모르면 None). cx: env·roots(셸 루트 변수)·argv·depth."""
    if isinstance(n, ast.Name):
        return cx["env"].get(n.id)
    if isinstance(n, ast.BoolOp) and isinstance(n.op, ast.Or):
        for v in n.values:
            r = _lvl(v, cx)
            if r is not None:
                return r
        return None
    if isinstance(n, ast.Subscript):
        key = n.slice.value if isinstance(n.slice, ast.Constant) else None
        if _dotted(n.value) == "os.environ":
            return cx["depth"] if key in cx["roots"] else None
        if _dotted(n.value) == "sys.argv":
            return cx["depth"] if key in cx["argv"] else None
        return None
    if isinstance(n, ast.Call):
        f = _dotted(n.func)
        a0 = n.args[0] if n.args else None
        if f in ("os.environ.get", "os.getenv") and isinstance(a0, ast.Constant):
            return cx["depth"] if a0.value in cx["roots"] else None
        if f in ("os.path.abspath", "os.path.realpath", "os.path.normpath", "str") and len(n.args) == 1:
            return _lvl(a0, cx)
        if f == "os.path.dirname" and len(n.args) == 1:
            if _is_file(a0) or (isinstance(a0, ast.Call) and _dotted(a0.func) in ("os.path.abspath", "os.path.realpath")
                                and a0.args and _is_file(a0.args[0])):
                return 0
            r = _lvl(a0, cx)
            return None if r is None else r + 1
        if f == "os.path.join" and a0 is not None:
            r = _lvl(a0, cx)
            if r is None:
                return None
            for a in n.args[1:]:
                if not (isinstance(a, ast.Constant) and a.value == ".."):
                    return None
                r += 1
            return r
    return None


def _py_chunks(pf, text):
    """(줄 오프셋, 파이썬 본문, 셸이 넘긴 argv 토큰) — .py 는 파일 전체, .sh 는 python heredoc 본문마다."""
    if pf.endswith(".py"):
        yield 0, text, [], []
        return
    if not pf.endswith(".sh"):
        return
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        m = _PY_HEREDOC_RX.match(lines[i])
        if not m or not (re.search(r"\bpython3?\b", m.group(1)) or m.group(3).startswith("PY")):
            i += 1
            continue
        try:
            toks = shlex.split(m.group(1), comments=False, posix=True)
        except ValueError:
            toks = []
        argv = toks[toks.index("-") + 1:] if "-" in toks else []
        envs = [t.split("=", 1) for t in toks if re.fullmatch(r"[A-Za-z_]\w*=.*", t)]
        end = i + 1
        while end < len(lines) and lines[end].strip() != m.group(3):
            end += 1
        # cat > <파일> <<'PY…' 꼴: 그 파일을 실행하는 뒤 줄의 인자를 argv 로 본다
        cm = re.search(r"\bcat\s+>\s*(\S+)\s*$", m.group(1).strip())
        if cm and not argv:
            fp = cm.group(1)
            for ln in lines[end + 1:]:
                if fp in ln and "cat" not in ln:
                    try:
                        tk = shlex.split(ln.split("#", 1)[0], posix=True)
                    except ValueError:
                        continue
                    fpu = shlex.split(fp)[0] if fp else fp
                    if fpu in tk:
                        argv = tk[tk.index(fpu) + 1:]
                        break
        yield i + 1, "\n".join(lines[i + 1:end]), argv, envs
        i = end + 1


def _shell_roots(pf, text):
    names = {nm for nm, _m, _o in _root_defs(pf, text)}
    if var_scope(pf, text):
        names |= {"REPO", "ROOT"}
    return names


def split_sites(pf, text):
    """조각 경로 위치 [(줄 index, 시작 글자, 끝 글자, 새 조각 문자열)] — 저장소 루트 기준인 것만."""
    if not split_scope(pf):
        return []
    depth = _depth(pf)
    roots = _shell_roots(pf, text)
    lines = text.split("\n")
    out = []
    for off, body, argv, envs in _py_chunks(pf, text):
        try:
            tree = ast.parse(body)
        except (SyntaxError, ValueError):
            continue
        rx_root = lambda tok: (lambda mm: bool(mm) and mm.group(1) in roots)(re.fullmatch(r"\$\{?([A-Za-z_]\w*)\}?", tok))
        av = {k for k, tok in enumerate(argv, 1) if rx_root(tok)}
        croots = set(roots) | {nm for nm, v in envs if rx_root(v)}
        cx = {"env": {}, "roots": croots, "argv": av, "depth": depth}
        for _ in range(2):
            for nd in ast.walk(tree):
                if not isinstance(nd, ast.Assign) or len(nd.targets) != 1:
                    continue
                t, v = nd.targets[0], nd.value
                pairs = [(t, v)]
                if isinstance(t, ast.Tuple) and isinstance(v, ast.Tuple) and len(t.elts) == len(v.elts):
                    pairs = list(zip(t.elts, v.elts))
                for tt, vv in pairs:
                    if isinstance(tt, ast.Name) and tt.id not in cx["env"]:
                        r = _lvl(vv, cx)
                        if r is not None:
                            cx["env"][tt.id] = r
        for nd in ast.walk(tree):
            if not (isinstance(nd, ast.Call) and _dotted(nd.func) == "os.path.join"):
                continue
            args = nd.args
            i = 1
            while i < len(args):
                mid = args[1:i]
                if any(not (isinstance(x, ast.Constant) and x.value == "..") for x in mid):
                    break
                hit = None
                for seq, new in SPLIT_SEQS:
                    cs = args[i:i + len(seq)]
                    if len(cs) == len(seq) and all(isinstance(c, ast.Constant) and c.value == v for c, v in zip(cs, seq)):
                        hit = (cs, new)
                        break
                if hit is None:
                    i += 1
                    continue
                r = _lvl(args[0], cx)
                if r is not None and r + len(mid) == depth:
                    cs, new = hit
                    a, b = cs[0], cs[-1]
                    li, lj = off + a.lineno - 1, off + b.end_lineno - 1
                    if li == lj:
                        lb = lines[li].encode("utf-8")
                        s = len(lb[:a.col_offset].decode("utf-8", "replace"))
                        e = len(lb[:b.end_col_offset].decode("utf-8", "replace"))
                        q = lines[li][s] if lines[li][s] in "\"'" else '"'
                        out.append((li, s, e, (q + ", " + q).join(new).join((q, q))))
                    else:
                        out.append((li, -1, -1, None))   # 여러 줄에 걸친 조각 열 — 세기만 하고 바꾸지 않는다
                break
    return out


def rewrite_split(pf, text):
    """조각 경로를 새 배치 조각으로 바꾼다. 반환 (새 내용, 바꾼 수)."""
    sites = [x for x in split_sites(pf, text) if x[3] is not None]
    if not sites:
        return text, 0
    lines = text.split("\n")
    for li, s, e, rep in sorted(set(sites), key=lambda x: (x[0], x[1]), reverse=True):
        lines[li] = lines[li][:s] + rep + lines[li][e:]
    return "\n".join(lines), len(sites)


def count_split(repo, files=None):
    """남은 조각 경로 수와 위치 — tests/**·src 시험·저장소 도구 전부(자기 참조 도구 제외 목록도 센다: 로더 코드는 데이터가 아니다)."""
    if files is None:
        files = [f for f in _scope_files(repo) if split_scope(f) and not f.startswith(REPLACE_KEEP_PREFIX)]
    n, where = 0, {}
    for f in files:
        text = _read(repo, f)
        if text is None:
            continue
        k = len(split_sites(f, text))
        if k:
            n += k
            where[f] = k
    return n, where


# ---- [C7 BR-fixup3] 루트 깊이 축 — src/** 런타임 python 이 자기 위치에서 고정 '..'·dirname 개수로 저장소 루트를 셈 ----
# 옮긴 파일에서 그 개수가 옛 위치의 폴더 깊이(= 옛 배치의 저장소 루트)와 같으면 BR 뒤 <루트>/src/plugins 같은 엉뚱한 곳을 가리킨다
# (harness_transition REPO = HERE/../.. 가 BR live verify 를 깨뜨린 D-71). 고정 깊이 대신 표식 탐색으로 고치고, 판 트리 실행 때 결과를
# 지키려고 남긴 폴백 식은 같은 줄에 'ROOT_DEPTH_OK' 를 적어 센에서 뺀다. 런타임 파일을 다시 쓰지는 않는다(세기만, D-63 유지).
ROOT_DEPTH_OK = "ROOT_DEPTH_OK"
# 깊이가 옛 저장소 루트와 같지만 뜻이 저장소 루트가 아닌 식(런타임 파일을 고치지 않고 이유를 남긴다)
ROOT_DEPTH_ACCEPT = {
    H + "/hooks/lib/gas_cache_script_scan.py": "git rev-parse 의 시작 폴더 — 저장소 안 아무 폴더면 결과가 같다",
}


def root_depth_sites(pf, text):
    """[(줄 번호, 식 깊이)] — 옮긴 src 런타임 python 에서 깊이 = 옛 폴더 깊이 ≠ 새 폴더 깊이인 고정 깊이 식."""
    if not (pf.startswith("src/") and pf.endswith(".py")) or _src_testish(pf) or pf in ROOT_DEPTH_ACCEPT:
        return []
    do, dn = _depth(_old_of(pf)), _depth(pf)
    if do == dn:
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    lines = text.split("\n")
    cx = {"env": {}, "roots": set(), "argv": set(), "depth": -1}
    # 여러 번 대입되는 이름(위로 올라가는 탐색 루프의 d = p 등)은 깊이가 고정이 아니라 셈에서 뺀다
    cnt = {}
    for nd in ast.walk(tree):
        if isinstance(nd, ast.Assign):
            for t in nd.targets:
                if isinstance(t, ast.Name):
                    cnt[t.id] = cnt.get(t.id, 0) + 1
    for _ in range(2):
        for nd in ast.walk(tree):
            if isinstance(nd, ast.Assign) and len(nd.targets) == 1 and isinstance(nd.targets[0], ast.Name) \
                    and cnt.get(nd.targets[0].id) == 1 and nd.targets[0].id not in cx["env"]:
                r = _lvl(nd.value, cx)
                if r is not None:
                    cx["env"][nd.targets[0].id] = r
    out = []
    for nd in ast.walk(tree):
        if not isinstance(nd, ast.Call) or _dotted(nd.func) not in ("os.path.dirname", "os.path.join"):
            continue
        if _lvl(nd, cx) != do:
            continue
        span = lines[nd.lineno - 1:(nd.end_lineno or nd.lineno)]
        if any(ROOT_DEPTH_OK in ln for ln in span):
            continue
        out.append((nd.lineno, do))
    return sorted(set(out))


# [C7 BR-fixup4a, D-74] 셸 실행기 꼴 — src/** 런타임 셸 스크립트가 자기 위치(변수·$(dirname …)) 기준 '..' 로 옛 '.claude/' 를 찾음
#   (src/bin/claude-as 의 "${self}/../.claude/${rel}" 이 BR 뒤 src/.claude/ 를 가리킨 결함). python 축(ast)이 못 보는 꼴이다.
#   판 트리 실행 때 결과를 지키려고 남긴 옛 후보는 같은 줄에 'ROOT_DEPTH_OK' 를 적어 센에서 뺀다. 세기만 하고 다시 쓰지 않는다.
SHELL_SELFREL_RX = re.compile(r"(?:\$\{?[A-Za-z_]\w*\}?|\$\(\s*dirname\b[^)]*\))\"?(?:/\.\.)+/\.claude/")


def shell_selfrel_sites(pf, text):
    """[(줄 번호, 0)] — src 런타임 셸(비 python) 파일의 자기 위치 기준 '../.claude/' 표기."""
    if not pf.startswith("src/") or pf.endswith(".py") or _src_testish(pf):
        return []
    out = []
    for i, ln in enumerate(text.split("\n"), 1):
        if ROOT_DEPTH_OK in ln:
            continue
        if SHELL_SELFREL_RX.search(ln):
            out.append((i, 0))
    return out


def count_root_depth(repo, files=None):
    if files is None:
        files = [f for f in _scope_files(repo) if f.startswith("src/") and not f.startswith(REPLACE_KEEP_PREFIX)]
    n, where = 0, {}
    for f in files:
        text = _read(repo, f)
        if text is None:
            continue
        if not f.endswith(".py"):   # [C7 BR-fixup4a, D-74] 셸 꼴
            k = len(shell_selfrel_sites(f, text))
            if k:
                n += k
                where[f] = k
            continue
        k = len(root_depth_sites(f, text))
        if k:
            n += k
            where[f] = k
    return n, where


def base_scope(pf):
    """[C7 D-63] 기본 규칙(앞 글자 조건만 보는 상대경로 표기)을 적용하는 파일 — 저장소 루트에서 쓰는 것만.
    tests/**(저장소 루트 기준으로 도는 시험)와 저장소 문서(REPLACE_SCOPE_FILES). src/**·codex-harness/** 는 hook·스킬·스크립트
    런타임 자산이라 '.claude/hooks/…' 표기가 설치 위치·실행 프로젝트·정규식을 뜻한다(56cc4296 이 write_guard F-DIS-1 정규식
    '/\\.claude/hooks/DISABLE_' 를 깨뜨린 원인). 그쪽은 저장소 루트 변수·저장소 절대경로·루트 깊이·배치표 규칙만 적용한다."""
    return pf.startswith(BASE_SCOPE_PREFIX) or pf in REPLACE_SCOPE_FILES or pf in REPO_TOOL_FILES


# [C7 BR-fixup4a, D-74] 고정 커밋 sha 를 담은 변수 — 'NAME=<16진 7~40자>' 로 한 번 정의된 이름. 그 뒤 '$NAME:<경로>'·'${NAME}:<경로>'
#   (git show "$BASE_SHA:.claude/hooks/…")는 옛 커밋 안의 경로라 바꾸지 않는다(BR-rewrite 9c9998a1 이 test_settings_merge·
#   test_manifest_token 의 기준 커밋 경로를 src/ 로 바꿔 시험이 깨진 결함). HEAD·기본값이 HEAD 인 변수는 대상이 아니다.
_SHA_VAR_DEF_RX = re.compile(r"(?m)^\s*(?:export\s+|readonly\s+|local\s+)?([A-Za-z_]\w*)=[\"']?([0-9a-f]{7,40})[\"']?(?=\s|;|#|$)")


def sha_var_names(text):
    return sorted({m.group(1) for m in _SHA_VAR_DEF_RX.finditer(text)})


def _guard_sha_vars(rules, names):
    """각 규칙 앞에 '$NAME:'·'${NAME}:' 고정 폭 부정 후방 탐색을 붙인 규칙 묶음."""
    if not names:
        return rules
    pre = "".join(r"(?<!\$%s:)(?<!\$\{%s\}:)" % (re.escape(n), re.escape(n)) for n in names)
    return [(re.compile(pre + rx.pattern, rx.flags), rep, label) for rx, rep, label in rules]


def file_rules(pf, text, mapping=None):
    """(기본+.gitignore 규칙, 변수 규칙, 절대경로 규칙) — 파일 하나에 적용할 규칙 묶음(단일 출처)."""
    base = (build_rules(mapping) if base_scope(pf) else []) + (build_gitignore_rules(mapping) if pf == ".gitignore" else [])
    names = {nm for nm, _m, _o in _root_defs(pf, text, mapping)}
    if var_scope(pf, text):
        names |= {"REPO", "ROOT"}
    sv = sha_var_names(text)
    return (_guard_sha_vars(base, sv),
            _guard_sha_vars(build_name_var_rules(names, mapping) + build_selfrel_rules(pf, text, mapping), sv),
            _guard_sha_vars(build_abs_rules(mapping), sv))


def rewrite_one(pf, text, mapping=None):
    """파일 하나 다시 쓰기(이동 뒤 경로 pf 기준). 반환 (새 내용, hits, 바뀐 줄 수, 규칙별 hits). rehearse_br 도 이 함수를 쓴다."""
    mapping = mapping or MAPPING
    if pf in CONFIG_JSON:     # 배치표는 키 단위 규칙만(dst·lint 값은 배포 산출 경로라 바꾸면 안 된다)
        new, ch = rewrite_config_json(text, mapping)
        return new, ch, (1 if ch else 0), ({"config_json": ch} if ch else {})
    base, var, ab = file_rules(pf, text, mapping)
    text2, nfix = _fix_root_depth(pf, text, mapping)
    gi_tail = ""
    if pf == ".gitignore":
        text2, gi_tail = _gi_split(text2)
    new, h, lc, by = rewrite_text(text2, base + var + ab, pf)
    new, ns = rewrite_split(pf, new)   # [C7 BR-fixup2] 조각 경로
    if ns:
        h, lc = h + ns, lc + ns
        by["split"] = ns
    new += gi_tail
    if nfix:
        h, lc = h + nfix, lc + nfix
        by["root_depth"] = nfix
    if pf == ".gitignore" and GITIGNORE_LINK_MARK not in new:
        new = new + ("" if new.endswith("\n") or not new else "\n") + "\n" + GITIGNORE_LINK_BLOCK
        h, lc = h + 1, lc + 1
        by["gitignore_links"] = 1
    return new, h, lc, by


def pinned_files(repo):
    """승격기 등록부와 핀 대상(live·test) — 이동 뒤 경로 집합. 등록부가 있는데 못 읽으면 실패(조용히 빈 집합 금지)."""
    for hk in (H + "/hooks", ".claude/hooks"):
        p = os.path.join(repo, hk, GP_REGISTRY_REL)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as fh:
                reg = json.load(fh)
        except (OSError, ValueError) as e:
            raise RuntimeError("승격기 등록부 판독 실패 %s: %s" % (p, e))
        out = {H + "/hooks/" + GP_REGISTRY_REL}
        for tv in (reg.get("targets") or {}).values():
            if isinstance(tv, dict):
                for k in ("live", "test"):
                    if tv.get(k):
                        out.add(H + "/hooks/" + tv[k])
        return out
    return set()


def keep_kind(pf, pinned):
    if pf.startswith(REPLACE_KEEP_PREFIX):
        return "keep_prefix"
    if pf in pinned:
        return "pinned"
    return None


# ---------------------------------------------------------------- 단계
def plan_moves(repo, mapping=None):
    res = []
    for old, new in (mapping or MAPPING):
        files = tracked(repo, old)
        st = "missing" if not files else ("remove" if new is None else
                                          ("target_exists" if tracked(repo, new) else "move"))
        res.append({"old": old, "new": new, "status": st, "files": len(files)})
    return res


def apply_moves(repo, mapping=None):
    status = []
    for item in plan_moves(repo, mapping):
        old, new = item["old"], item["new"]
        if item["status"] == "remove":
            git(repo, ["rm", "-q", "-r", "--", old])
            item["status"] = "removed"
        elif item["status"] == "move":
            os.makedirs(os.path.join(repo, os.path.dirname(new)), exist_ok=True)
            git(repo, ["mv", "--", old, new])
            item["status"] = "moved" if not tracked(repo, old) else "partial"
        status.append(item)
    return status


def _scope_files(repo):
    _, out = git(repo, ["ls-files", "-z"])
    return [f for f in out.split("\0") if f]


def _read(repo, f):
    p = os.path.join(repo, f)
    if os.path.islink(p) or not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="utf-8", newline="") as fh:
            return fh.read()
    except (UnicodeDecodeError, OSError):
        return None


def apply_rewrites(repo, dry_run=False, mapping=None):
    changed, hits, lines, by_rule, by_scope, skipped, cfg_hits = [], 0, 0, {}, {}, 0, 0
    kept, pinned_refs = {"keep_prefix": 0, "pinned": 0}, 0
    pinned = pinned_files(repo)
    # 범위 판정은 이동 뒤 경로로 한다(이동 전 dry-run 도 같은 결과를 내게)
    files = [(f, _map_value(f, mapping or MAPPING)) for f in _scope_files(repo)]
    files = [(f, pf) for f, pf in files if in_scope(pf)]
    for f, pf in files:
        kk = keep_kind(pf, pinned)
        if kk:                    # [C7] 보관소·후보·로그·등록부·핀 대상은 바꾸지 않는다(바이트 보존)
            kept[kk] += 1
            if kk == "pinned":
                t0 = _read(repo, f)
                if t0 is not None:
                    pinned_refs += rewrite_one(pf, t0, mapping)[1]
            continue
        text = _read(repo, f)
        if text is None:
            skipped += 1
            continue
        new, h, lc, by = rewrite_one(pf, text, mapping)
        if pf in CONFIG_JSON:
            cfg_hits += h
        if new != text:
            if not dry_run:
                with open(os.path.join(repo, f), "w", encoding="utf-8", newline="") as w:
                    w.write(new)
            changed.append(f)
            hits += h
            lines += lc
            for k, v in by.items():
                by_rule[k] = by_rule.get(k, 0) + v
            sc = pf.split("/", 1)[0] + "/" if pf.startswith(REPLACE_SCOPE_PREFIX) else pf
            by_scope[sc] = by_scope.get(sc, 0) + 1
    return {"files": len(changed), "lines": lines, "hits": hits, "scanned": len(files), "config_hits": cfg_hits,
            "skipped_binary": skipped, "by_scope": by_scope, "by_rule": by_rule, "sample": changed[:20],
            "kept": kept, "pinned_refs": pinned_refs,
            "list_sha": hashlib.sha256("\n".join(changed).encode()).hexdigest()}


def count_detail(repo, mapping=None, files=None):
    """남은 옛 경로 표기 수 — repo_refs(기본+변수, 종전 REPO_REFS)·var_refs(변수 규칙과 루트 깊이 미정정)·
    abs_dangling(절대경로 규칙)·pinned_refs(다시 쓰기에서 뺀 등록부·핀 대상 안, 정보). 범위·제외는 다시 쓰기와 같다."""
    res = {"repo_refs": 0, "var_refs": 0, "abs_dangling": 0, "pinned_refs": 0, "where": {}, "where_var": {}, "where_abs": {},
           "keep_marked": 0, "where_keep": []}
    pinned = pinned_files(repo)
    if files is None:
        files = [x for x in _scope_files(repo) if in_scope(x)]
    for f in files:
        kk = keep_kind(f, pinned)
        if kk == "keep_prefix":
            continue
        text = _read(repo, f)
        if text is None:
            continue
        if kk == "pinned":
            res["pinned_refs"] += rewrite_one(f, text, mapping)[1]
            continue
        nb = nv = na = 0
        if f in CONFIG_JSON:
            nb = rewrite_config_json(text, mapping)[1]
        else:
            base, var, ab = file_rules(f, text, mapping)
            if f == ".gitignore":
                text = _gi_split(text)[0]
            # [C7 BR-fixup4a] 'BR_KEEP: <사유>' 줄은 세지 않되 개수·목록을 따로 낸다(그 줄에 옛 표기가 실제로 있을 때만)
            if f.startswith("tests/") and "BR_KEEP" in text:
                kept = []
                for i, ln in enumerate(text.split("\n"), 1):
                    why = br_keep_line(f, ln)
                    if why and any(rx.search(ln) for rx, _r, _l in base + var + ab):
                        kept.append(i)
                        res["where_keep"].append("%s:%d %s" % (f, i, why[:80]))
                res["keep_marked"] += len(kept)
                if kept:
                    text = "\n".join("" if i in kept else ln for i, ln in enumerate(text.split("\n"), 1))
            nb = sum(len(rx.findall(text)) for rx, _r, _l in base)
            nv = sum(len(rx.findall(text)) for rx, _r, _l in var) + _fix_root_depth(f, text, mapping)[1]
            na = sum(len(rx.findall(text)) for rx, _r, _l in ab)
        if nb + nv:
            res["repo_refs"] += nb + nv
            res["where"][f] = nb + nv
        if nv:
            res["var_refs"] += nv
            res["where_var"][f] = nv
        if na:
            res["abs_dangling"] += na
            res["where_abs"][f] = na
    return res


def count_refs(repo, mapping=None, files=None):
    """남은 옛 저장소 경로 표기 수(기본 규칙 + 해당 파일의 변수 규칙). 범위·제외는 다시 쓰기와 같다."""
    d = count_detail(repo, mapping, files)
    return d["repo_refs"], d["where"]


# ---------------------------------------------------------------- 안전
def _common_dir(path):
    rc, out = git(path, ["rev-parse", "--path-format=absolute", "--git-common-dir"], check=False, timeout=60)
    return os.path.realpath(out.strip()) if rc == 0 and out.strip() else None


def canon_roots():
    """정본 AI 저장소 후보(환경 M0002_CANON_AI 우선, 없으면 harness_ai_root.resolve())."""
    roots = []
    env = os.environ.get("M0002_CANON_AI")
    if env:
        roots.append(env)
    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import harness_ai_root as _air  # 같은 scripts 폴더 모듈
        r = _air.resolve()
        if r:
            roots.append(r)
    except Exception:
        pass
    return [r for r in roots if r]


def refuse_reason(repo):
    """--apply 거부 사유(None 이면 허용)."""
    cd = _common_dir(repo)
    if not cd:
        return "git 저장소가 아니다: %s" % repo
    for r in canon_roots():
        if os.path.isdir(r) and _common_dir(r) == cd:
            return "정본 저장소(또는 그 worktree)다: %s — 격리 복제본에서만 적용한다" % r
    rc, out = git(repo, ["config", "--local", "--get", "remote.origin.pushurl"], check=False, timeout=60)
    if out.strip() != PUSH_DISABLED:
        return "복제본 표식(remote.origin.pushurl=%s) 없음" % PUSH_DISABLED
    return None


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if "--harness-home" in argv or "--ai-root" in argv:
        print("M0002 SKIP 정본 저장소 전용 마이그레이션(수신 머신 대상 아님)")
        return RC_OK
    ap = argparse.ArgumentParser(description="저장소 구조 개편(BR) 마이그레이션")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--apply", action="store_true")
    g.add_argument("--refs", action="store_true")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--stage", choices=("move", "rewrite", "all"), default="all")
    ap.add_argument("--out")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        return RC_ARGS
    repo = os.path.realpath(a.repo)
    if not _common_dir(repo):
        print("M0002 FAIL git 저장소가 아니다: %s" % repo, file=sys.stderr)
        return RC_ARGS
    res = {"tool": "m0002_repo_src_layout", "repo": repo}
    try:
        if a.refs:
            d = count_detail(repo)
            res.update(repo_refs=d["repo_refs"], where=dict(sorted(d["where"].items())[:50]), var_refs=d["var_refs"],
                       abs_dangling=d["abs_dangling"], pinned_refs=d["pinned_refs"],
                       where_var=dict(sorted(d["where_var"].items())[:50]), where_abs=dict(sorted(d["where_abs"].items())[:50]))
            print("REPO_REFS %d" % d["repo_refs"])
            print("REPO_VAR_REFS %d" % d["var_refs"])
            print("ABS_DANGLING %d" % d["abs_dangling"])
            print("PINNED_REFS %d" % d["pinned_refs"])
            res.update(keep_marked=d["keep_marked"], where_keep=d["where_keep"])
            print("KEEP_MARKED %d" % d["keep_marked"])   # [C7 BR-fixup4a] 'BR_KEEP: <사유>' 로 뺀 줄 — 숨기지 않는다
            for k in d["where_keep"]:
                print("KEEP %s" % k)
            ns, wsp = count_split(repo)
            res.update(split_refs=ns, where_split=dict(sorted(wsp.items())[:50]))
            print("REPO_SPLIT_REFS %d" % ns)
            nd, wrd = count_root_depth(repo)
            res.update(root_depth_refs=nd, where_root_depth=dict(sorted(wrd.items())[:50]))
            print("ROOT_DEPTH_REFS %d" % nd)
        elif a.dry_run:
            res["moves"] = plan_moves(repo)
            res["rewrite"] = apply_rewrites(repo, dry_run=True)
            print("M0002 DRYRUN moves=%d rewrite_files=%d hits=%d" % (
                sum(1 for m in res["moves"] if m["status"] in ("move", "remove")), res["rewrite"]["files"],
                res["rewrite"]["hits"]))
        else:
            why = refuse_reason(repo)
            if why:
                print("M0002 REFUSE %s" % why, file=sys.stderr)
                return RC_REFUSE
            if a.stage in ("move", "all"):
                res["moves"] = apply_moves(repo)
                # [D-86] 옮기지 못한 묶음(새 자리에 이미 추적 파일·일부만 옮김)이 있으면 BR 미완이다 — 다시 쓰기 전에 실패로 멈춘다
                bad = [m for m in res["moves"] if m["status"] in ("target_exists", "partial")]
                if bad:
                    res["incomplete"] = bad
                    print("M0002 FAIL 이동 미완 %d건(다시 쓰기 안 함): %s" % (len(bad), ", ".join(
                        "%s→%s(%s)" % (m["old"], m["new"], m["status"]) for m in bad)), file=sys.stderr)
                    _dump_out(a.out, res)
                    return RC_FAIL
            if a.stage in ("rewrite", "all"):
                res["rewrite"] = apply_rewrites(repo)
            print("M0002 APPLY stage=%s moved=%d rewrite_files=%s hits=%s" % (
                a.stage, sum(1 for m in res.get("moves", []) if m["status"] in ("moved", "removed")),
                res.get("rewrite", {}).get("files", "-"), res.get("rewrite", {}).get("hits", "-")))
    except (RuntimeError, OSError) as e:
        print("M0002 FAIL %s" % e, file=sys.stderr)
        return RC_FAIL
    _dump_out(a.out, res)
    return RC_OK


def _dump_out(out, res):
    if out:
        tmp = out + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
        os.replace(tmp, out)


if __name__ == "__main__":
    sys.exit(main())
