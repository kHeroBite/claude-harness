#!/bin/bash
# 새 폴더가 레이아웃 정책 밖일 때 additionalContext 경고만 내는 PreToolUse hook (F-LAYOUT-WARN, 항상 exit 0)
# 판정 대상: mcp__oio__dir_create / file_write(새 부모 폴더가 생길 때) / file_copy·file_move·dir_move 의 대상 / bash_exec 의 mkdir 리터럴 경로
# 정책: 하네스 기본 .claude/config/layout_policy_default.json 위에 프로젝트 .harness/layout_policy.json(없으면 옛 위치 .claude/layout_policy.json, BP 이중 읽기)의 dirs 절을 더한다(리스트 합집합, 값 덮어쓰기)
# 경고: 루트 허용 폴더 밖의 새 최상위 폴더, 금지 이름 패턴(판 사본·회차·팀원 이름 등)의 새 폴더
# 원칙: 차단하지 않는다(항상 exit 0, stdout 은 경고 JSON 또는 비어 있음). 판정 예산 2초. 정책 파일 없음·손상·내부 오류는 fail-open(무경고).
#       같은 경로는 세션당 1회만 경고한다(자기 세션 session-env/<session_id>/layout_warn_seen.txt 에만 기록).
# 시험용 환경변수: LAYOUT_WARN_POLICY_DEFAULT(기본 정책 경로), LAYOUT_WARN_STATE_DIR(1회 표식 폴더)
trap 'exit 0' ERR
LW_HOOK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)"
export LW_HOOK_DIR
INPUT="$(cat 2>/dev/null || true)"
[ -n "$INPUT" ] || exit 0
read -r -d '' _LW_PY <<'LW_PY' || true
import json, os, re, sys, hashlib, shlex, time

T0 = time.time()


def emit(msg):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": msg}}, ensure_ascii=False))


def load_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def find_default():
    c = []
    e = os.environ.get("LAYOUT_WARN_POLICY_DEFAULT")
    if e:
        return e if os.path.isfile(e) else None
    hd = os.environ.get("LW_HOOK_DIR") or ""
    c.append(os.path.join(hd, "..", "config", "layout_policy_default.json"))
    cc = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    c.append(os.path.join(cc, "config", "layout_policy_default.json"))
    for p in c:
        if os.path.isfile(p):
            return p
    return None


def merge_dirs(base, extra):
    out = dict(base)
    for k, v in (extra or {}).items():
        if isinstance(v, list) and isinstance(out.get(k), list):
            out[k] = list(out[k]) + [x for x in v if x not in out[k]]
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            m = dict(out[k])
            m.update(v)
            out[k] = m
        else:
            out[k] = v
    return out


def targets(tool, ti):
    t = []
    if tool.endswith("dir_create"):
        t.append(("dir", ti.get("path")))
    elif tool.endswith("file_write"):
        t.append(("file", ti.get("path")))
    elif tool.endswith("file_copy") or tool.endswith("file_move"):
        t.append(("file", ti.get("destination")))
    elif tool.endswith("dir_move"):
        t.append(("dir", ti.get("destination")))
    elif tool.endswith("bash_exec"):
        cmd = ti.get("command") or ""
        for m in re.finditer(r"(?:^|[;&|\n]\s*)mkdir\s+([^;&|\n]*)", cmd):
            try:
                toks = shlex.split(m.group(1))
            except ValueError:
                continue
            for tok in toks:
                if tok.startswith("-") or re.search(r"[$`*?(){}<>]", tok):
                    continue
                t.append(("dir", tok))
    return [(k, p) for k, p in t if isinstance(p, str) and p]


def judge(kind, path, cwd, dirs):
    p = path if os.path.isabs(path) else os.path.join(cwd, path)
    p = os.path.normpath(p)
    d = os.path.dirname(p) if kind == "file" else p
    parts_missing = []
    cur = d
    while cur and not os.path.exists(cur):
        parts_missing.append(os.path.basename(cur))
        nxt = os.path.dirname(cur)
        if nxt == cur:
            return None
        cur = nxt
    if not parts_missing:
        return None
    parts_missing.reverse()
    root = cur
    while root and not os.path.exists(os.path.join(root, ".git")):
        nxt = os.path.dirname(root)
        if nxt == root:
            return None
        root = nxt
    rel_exist = os.path.relpath(cur, root)
    exist_parts = [] if rel_exist == "." else rel_exist.split(os.sep)
    parts = exist_parts + parts_missing
    k = len(exist_parts)
    rel = "/".join(parts)
    return root, parts, k, rel


def main():
    d = json.loads(sys.stdin.read() or "{}")
    tool = d.get("tool_name") or ""
    ti = d.get("tool_input") or {}
    cwd = d.get("cwd") or ti.get("working_dir") or os.getcwd()
    tg = targets(tool, ti)
    if not tg:
        return
    dp = find_default()
    if not dp:
        return
    base = load_json(dp).get("dirs")
    if not isinstance(base, dict):
        return
    seen_dir = os.environ.get("LAYOUT_WARN_STATE_DIR")
    if not seen_dir:
        cc = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
        sid = re.sub(r"[^A-Za-z0-9._-]", "", str(d.get("session_id") or "nosession")) or "nosession"
        seen_dir = os.path.join(cc, "session-env", sid)
    seen_file = os.path.join(seen_dir, "layout_warn_seen.txt")
    try:
        with open(seen_file, encoding="utf-8") as f:
            seen = set(x.strip() for x in f)
    except OSError:
        seen = set()
    msgs = []
    for kind, path in tg:
        if time.time() - T0 > 1.5:
            break
        r = judge(kind, path, cwd, base)
        if not r:
            continue
        root, parts, k, rel = r
        dirs = base
        pp = os.path.join(root, ".harness", "layout_policy.json")  # [BP] 새 위치 우선
        if not os.path.isfile(pp):
            pp = os.path.join(root, ".claude", "layout_policy.json")  # 옛 위치 폴백(이중 읽기)
        if os.path.isfile(pp):
            try:
                dirs = merge_dirs(base, load_json(pp).get("dirs"))
            except (OSError, ValueError, AttributeError):
                dirs = base
        key = hashlib.sha1((root + "|" + rel).encode("utf-8")).hexdigest()
        if key in seen:
            continue
        skips = list(dirs.get("skip_prefixes") or []) + list(dirs.get("grandfathered") or [])
        if any(rel == s.rstrip("/") or rel.startswith(s.rstrip("/") + "/") for s in skips):
            continue
        if any(x in (dirs.get("skip_names") or []) for x in parts):
            continue
        in_source = False
        for sr in dirs.get("source_roots") or []:
            sp = sr.get("path") if isinstance(sr, dict) else sr
            if isinstance(sp, str) and sp and (rel == sp.strip("/") or rel.startswith(sp.strip("/") + "/")):
                in_source = True
        reasons = []
        if k == 0 and not in_source:
            allowed = list(dirs.get("root_dirs") or []) + list(dirs.get("root_dirs_extra") or []) + list(dirs.get("tool_dirs") or [])
            if parts[0] not in allowed:
                reasons.append("루트 허용 폴더 밖의 새 최상위 폴더 `" + parts[0] + "`")
        for part in parts[k:]:
            hit = None
            for rx in dirs.get("forbidden_name_regexes") or []:
                try:
                    if re.search(rx, part):
                        hit = rx
                        break
                except re.error:
                    continue
            if hit:
                reasons.append("금지 이름 패턴 `" + hit + "` 에 걸리는 새 폴더 `" + part + "`")
        if reasons:
            seen.add(key)
            msgs.append((key, rel, reasons))
    if not msgs:
        return
    try:
        os.makedirs(seen_dir, exist_ok=True)
        with open(seen_file, "a", encoding="utf-8") as f:
            for key, _, _ in msgs:
                f.write(key + "\n")
    except OSError:
        pass
    lines = ["⚠️ [layout 정책 경고] 새 폴더가 레이아웃 정책 밖입니다. 차단하지 않고 알리기만 합니다(경로당 세션 1회)."]
    for _, rel, reasons in msgs:
        lines.append("- `" + rel + "` — " + "; ".join(reasons))
    lines.append("의도한 위치면 프로젝트 .harness/layout_policy.json(옛 위치 .claude/layout_policy.json) 의 dirs 절(root_dirs_extra·tool_dirs·source_roots)에 선언하세요. 기본 정책은 .claude/config/layout_policy_default.json 입니다.")
    emit("\n".join(lines))


try:
    main()
except Exception:
    pass
LW_PY
printf '%s' "$INPUT" | timeout 2 python3 -I -B -c "$_LW_PY" 2>/dev/null || true
exit 0
