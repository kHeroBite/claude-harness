#!/usr/bin/env python3
# 정본 settings.json 의 hooks 키만 대상 settings.json 에 반영하는 동기화 스크립트
"""사용법: settings_hooks_sync.py [--check] [--force] [--retire] <canonical> <target>

- canonical 의 hooks 키만 target 에 반영한다 (다른 키는 불변).
- 변경이 있을 때만 tmp+os.replace 로 쓰고, 백업 <대상 파일명>.<대상 절대경로 sha1 8자>.bak-sync-<ts> 를 보관한다 (대상별 최근 3개).
  [TODO-063] 백업은 대상 옆이 아니라 백업 폴더에 둔다. 폴더는 SETTINGS_HOOKS_SYNC_BAKDIR 또는 이 스크립트 실경로 기준
  ../backup/settings_hooks_sync 다(hooks/backup 은 layout 감사 제외·git 무시 대상). 대상 옆 사본이 worktree 에 남아
  layout 감사를 깨던 L-1561 을 막는다.
- 파싱 실패/부재 시 exit 0, 무변경.
- --check: 차이만 출력. 차이 있으면 exit 1, 없으면 exit 0. 대상에만 있는 hook 이 있으면 함께 출력한다.
- [사이클182 L-616] hooks 키를 통째로 덮어쓰므로, 대상에만 있는 hook((이벤트, 스크립트명) 기준)이 있으면
  덮어쓰지 않고 거부한다(exit 3). 그 hook 을 정본에 먼저 넣거나, 삭제가 의도임을 확인한 뒤 --force 로 실행한다.
  같은 스크립트의 옛 명령 형태(예: time_budget 경유 전)는 대상 전용으로 보지 않는다.
- [사이클219 묘비] 정본에서 의도적으로 뺀 hook 은 .claude/settings_hooks_retired.json(또는 환경변수
  SETTINGS_HOOKS_RETIRED)에 {"retired":[{"event","script","since"}]} 로 기록한다. 대상 전용 hook 중 묘비에 있는 것은
  거부 사유에서 제외하고 함께 제거한다. 묘비에 없는 대상 전용은 종전대로 거부한다(L-616 보호 유지).
- [사이클220 --retire] 정본에서 hook 을 뺀 뒤 대상(매니페스트·사본)을 갱신할 때 쓴다. 묘비에 없는 대상 전용 hook 을
  묘비에 {"event","script","since"(오늘)} 로 먼저 등록(중복 없음, tmp+os.replace)한 뒤 갱신하고 exit 0 을 낸다.
  묘비 쓰기에 실패하면 대상은 바꾸지 않고 exit 3 을 낸다.
- [C3 B4 병합 모드] settings_hooks_sync.py --from-manifest <매니페스트> --home <홈> --rewrite <deploy_map> [--check] <대상>
  세 인자가 하나라도 있으면 이 모드다(셋 다 필수). 매니페스트의 hooks(+ statusLine 이 있으면 그것)로 대상 hooks 를 만들고,
  명령 문자열은 deploy_map 의 settings_rewrite([{from_prefix,to_prefix}], {home}·{user_home} 자리표시) 첫 일치 규칙으로 바꾼다.
  settings_preserve(기본 herdr-agent-state.sh) 스크립트 명령은 바꾸지 않고, 대상에만 있는 그 등록은 남긴다(D-015).
  hooks·statusLine 밖 개인 키는 무변경. 바뀔 때만 <홈>/backup/settings/ 에 병합 전 사본(대상별 최근 3개)을 두고 tmp+os.replace 로 쓴다.
  rc 0 완료·무변경, 1 --check 차이, 2 인자·입력 오류, 3 쓰기 실패, 4 토큰 잔존(token_leak). stdout 마지막 줄
  "MERGE <changed|unchanged|diff> hooks=N rewritten=N preserved=N backup=<경로|->", 오류는 stderr "MERGE_ERROR <사유>".
  인자를 주지 않은 기존 CLI 는 출력·동작이 종전과 같다.
- [C4 B5 토큰 렌더(ADR-092 결정 7)] 매니페스트 명령은 `@HARNESS_HOME@/` 토큰을 쓴다. 렌더 규칙은 이 파일 한 곳(render_token)이다.
  전환 표식 <사용자 홈>/.harness/state/cutover 가 있고 <사용자 홈>/.harness/active 가 실재하면 release
  (`@HARNESS_HOME@/` → <사용자 홈>/.harness/), 아니면 legacy(`@HARNESS_HOME@/hooks/` → <사용자 홈>/.claude/hooks/,
  `@HARNESS_HOME@/statusline.py` → <AI 루트>/script/statusline.py)다. 사용자 홈은 $HOME 이다.
  기존 CLI 는 양쪽 hooks 에 토큰이 없으면 바이트 동작이 종전과 같다. 토큰이 있으면 비교 전에 렌더하고, 대상(매니페스트)이
  토큰을 쓰면 쓸 때 다시 토큰으로 바꿔 넣는다. --from-manifest 병합은 deploy_map 규칙으로 바꾼 결과에 `@HARNESS_` 가
  하나라도 남으면 쓰지 않고 rc 4(stderr \"MERGE_ERROR token_leak …\")로 끝낸다. statusLine 은 대상에 있으면 command 만
  바꾸고 나머지 하위 키(refreshInterval 등)는 그대로 두며, 대상에 없을 때만 매니페스트 사전을 넣는다.
"""
import glob
import hashlib
import json
import os
import re
import sys
import time


def _load(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _scripts(hooks):
    """{(이벤트, 스크립트명)} — 명령 문자열의 마지막 .sh/.py 파일명, 없으면 명령 앞 40자"""
    out = set()
    if not isinstance(hooks, dict):
        return out
    for ev, arr in hooks.items():
        for slot in arr if isinstance(arr, list) else []:
            for h in slot.get("hooks", []) if isinstance(slot, dict) else []:
                c = h.get("command", "") if isinstance(h, dict) else ""
                m = re.findall(r"[\w./-]+\.(?:sh|py)", c)
                out.add((ev, m[-1].split("/")[-1] if m else c[:40]))
    return out


def _retired_path():
    """묘비 파일 경로 — SETTINGS_HOOKS_RETIRED 또는 이 스크립트 실경로 기준 ../../settings_hooks_retired.json"""
    return os.environ.get("SETTINGS_HOOKS_RETIRED") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), "settings_hooks_retired.json")


def _retire_add(pairs):
    """[사이클220] (이벤트, 스크립트명) 들을 묘비에 등록한다(이미 있으면 건너뜀). 성공 True"""
    p = _retired_path()
    d = _load(p) if os.path.exists(p) else {"_comment": "정본(~/.claude/settings.json)에서 의도적으로 제거한 hook 목록(묘비).", "retired": []}
    if d is None or not isinstance(d.get("retired", []), list):
        return False
    lst = d.setdefault("retired", [])
    have = {(e.get("event"), e.get("script")) for e in lst if isinstance(e, dict)}
    today = time.strftime("%Y-%m-%d")
    for ev, name in pairs:
        if (ev, name) not in have:
            lst.append({"event": ev, "script": name, "since": today})
            have.add((ev, name))
    rest = {k: v for k, v in d.items() if k != "retired"}
    body = (json.dumps(rest, ensure_ascii=False, indent=2)[:-2].rstrip() + ",\n") if rest else "{\n"
    body += '  "retired": [\n' + ",\n".join(
        "    " + json.dumps(e, ensure_ascii=False) for e in lst) + "\n  ]\n}\n"
    try:
        tmp = "%s.tmp-retire-%d" % (p, os.getpid())
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
        os.replace(tmp, p)
        return True
    except Exception as e:
        print("묘비 등록 실패: %s" % e, file=sys.stderr)
        return False


def _default_bakdir():
    """[C3 B4] 기본 백업 폴더 — 해석 모듈 backup_dir("settings_hooks_sync")(legacy 는 <hooks>/backup/settings_hooks_sync 동치).
    해석 모듈을 못 쓰면 None 을 돌려 호출자가 종전 식(스크립트 실경로 기준 ../backup/settings_hooks_sync)으로 폴백한다."""
    try:
        here = os.path.dirname(os.path.realpath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import harness_paths
        p = harness_paths.backup_dir("settings_hooks_sync")
        return p if isinstance(p, str) and p.startswith("/") else None
    except Exception:
        return None


def _bak_prefix(target_p):
    """[TODO-063] 대상별 백업 경로 접두사 — <백업 폴더>/<대상 파일명>.<대상 절대경로 sha1 8자>"""
    d = os.environ.get("SETTINGS_HOOKS_SYNC_BAKDIR") or _default_bakdir() or os.path.join(
        os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "backup", "settings_hooks_sync")
    tag = hashlib.sha1(os.path.abspath(target_p).encode("utf-8", "surrogateescape")).hexdigest()[:8]
    return os.path.join(d, "%s.%s" % (os.path.basename(target_p), tag))


def _retired():
    """{(이벤트, 스크립트명)} — 묘비 파일(_retired_path) 기준"""
    d = _load(_retired_path())
    out = set()
    for e in (d or {}).get("retired", []):
        if isinstance(e, dict) and e.get("event") and e.get("script"):
            out.add((e["event"], e["script"]))
    return out


MERGE_FLAGS = ("--from-manifest", "--home", "--rewrite")
DEFAULT_PRESERVE = ("herdr-agent-state.sh",)

# ───────────── [C4 B5] 토큰 렌더(단일 출처) ─────────────
TOKEN = "@HARNESS_HOME@/"
TOKEN_LEAK = "@HARNESS_"


def _user_home():
    return (os.environ.get("HOME") or os.path.expanduser("~")).rstrip("/") or "/"


def _ai_root():
    """legacy statusLine 렌더용 AI 루트 — SETTINGS_SYNC_AI_ROOT → 해석 모듈 ai_root() → 이 스크립트 실경로 기준 ../../.."""
    v = os.environ.get("SETTINGS_SYNC_AI_ROOT")
    if v:
        return v.rstrip("/") or "/"
    try:
        here = os.path.dirname(os.path.realpath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import harness_paths
        r = harness_paths.ai_root()
        if isinstance(r, str) and r.startswith("/"):
            return r.rstrip("/") or "/"
    except Exception:
        pass
    # [C7 BR-fixup3] 해석 모듈 실패 때의 폴백 — 자기 실경로에서 위로 올라가며 .git 과 하네스 개발 원본(src/plugins/harness 또는
    #   옛 .claude/hooks)이 있는 첫 폴더. 고정 4단계는 BR 뒤 개발 원본에서 src/plugins 를 가리켰다. 판 트리 표식(.harness_root)을
    #   만나거나 못 찾으면 예전 값(판 트리 실행 결과 불변).
    d = os.path.dirname(os.path.realpath(__file__))
    while not os.path.exists(os.path.join(d, ".harness_root")):
        if os.path.exists(os.path.join(d, ".git")) and (os.path.isdir(os.path.join(d, "src", "plugins", "harness"))
                                                         or os.path.isdir(os.path.join(d, ".claude", "hooks"))):
            return d
        p = os.path.dirname(d)
        if p == d:
            break
        d = p
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))  # ROOT_DEPTH_OK 예전 값


def harness_mode(user_home=None):
    """'release' — 전환 표식(<홈>/.harness/state/cutover)이 있고 <홈>/.harness/active 가 실재할 때. 그 밖은 'legacy'."""
    h = (user_home or _user_home()).rstrip("/") or "/"
    hh = os.path.join(h, ".harness")
    if os.path.isfile(os.path.join(hh, "state", "cutover")) and os.path.exists(os.path.join(hh, "active")):
        return "release"
    return "legacy"


def render_token(s, user_home=None, mode=None, ai_root=None):
    """문자열 안 `@HARNESS_HOME@/` 토큰을 모드에 맞게 푼다. 토큰이 없거나 문자열이 아니면 그대로 돌려준다."""
    if not isinstance(s, str) or TOKEN not in s:
        return s
    h = (user_home or _user_home()).rstrip("/") or "/"
    m = mode or harness_mode(h)
    if m == "release":
        return s.replace(TOKEN, h + "/.harness/")
    s = s.replace(TOKEN + "hooks/", h + "/.claude/hooks/")
    # 그 밖의 꼬리는 legacy 대응 경로가 없으므로 토큰을 남긴다(병합의 token_leak·실행 점검의 파일 없음으로 드러난다)
    return s.replace(TOKEN + "statusline.py", (ai_root or _ai_root()) + "/script/statusline.py")


def has_token(obj):
    """dict·list·문자열 어디든 `@HARNESS_` 가 남아 있으면 True."""
    if isinstance(obj, str):
        return TOKEN_LEAK in obj
    if isinstance(obj, dict):
        return any(has_token(v) for v in obj.values())
    if isinstance(obj, list):
        return any(has_token(v) for v in obj)
    return False


def render_settings(obj, user_home=None, mode=None, ai_root=None):
    """settings 류 객체 사본의 모든 command 문자열(hooks·statusLine)을 render_token 으로 푼다. 원본은 바꾸지 않는다."""
    import copy
    h = (user_home or _user_home()).rstrip("/") or "/"
    m = mode or harness_mode(h)
    out = copy.deepcopy(obj)

    def walk(n):
        if isinstance(n, dict):
            for k, v in n.items():
                if k == "command" and isinstance(v, str):
                    n[k] = render_token(v, h, m, ai_root)
                else:
                    walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(out)
    return out


def _tokenize_hooks(hooks, user_home=None, preserve=DEFAULT_PRESERVE):
    """렌더된 hooks 사본을 매니페스트 형식(토큰)으로 되돌린다. 보존 대상 스크립트 명령은 그대로 둔다."""
    import copy
    h = (user_home or _user_home()).rstrip("/") or "/"
    pfx = (h + "/.harness/hooks/", h + "/.claude/hooks/")
    out = copy.deepcopy(hooks)
    for arr in out.values() if isinstance(out, dict) else []:
        for slot in arr if isinstance(arr, list) else []:
            for hk in slot.get("hooks", []) if isinstance(slot, dict) else []:
                c = hk.get("command") if isinstance(hk, dict) else None
                if not isinstance(c, str) or _cmd_script(c) in preserve:
                    continue
                for p in pfx:
                    c = c.replace(p, TOKEN + "hooks/")
                hk["command"] = c
    return out


def _merge_err(msg, rc=2):
    print("MERGE_ERROR %s" % msg, file=sys.stderr)
    return rc


def _expand(s, home):
    """규칙 문자열의 {home}(--home)·{user_home}($HOME) 자리표시를 푼다."""
    return s.replace("{home}", home.rstrip("/")).replace("{user_home}", (os.environ.get("HOME") or "").rstrip("/"))


def _cmd_script(c):
    m = re.findall(r"[\w./-]+\.(?:sh|py)", c or "")
    return m[-1].split("/")[-1] if m else ""


def _rewrite_cmd(c, rules, preserve):
    """첫 일치 규칙 하나로 명령 안 모든 출현을 바꾼다. 보존 대상 스크립트 명령은 바꾸지 않는다. (새 명령, 치환 여부)"""
    if not isinstance(c, str) or _cmd_script(c) in preserve:
        return c, False
    for src, dst in rules:
        if src and src in c:
            return c.replace(src, dst), True
    return c, False


def _merge_main(argv):
    """[C3 B4] 매니페스트 → 대상 settings 방향 병합. hooks(+ 매니페스트에 있으면 statusLine)만 만들고 나머지 키는 보존한다."""
    import copy
    opts = {}
    rest = []
    check = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in MERGE_FLAGS:
            if i + 1 >= len(argv):
                return _merge_err("%s 값 없음" % a)
            opts[a] = argv[i + 1]
            i += 2
            continue
        if a == "--check":
            check = True
        else:
            rest.append(a)
        i += 1
    if len(opts) != 3 or len(rest) != 1:
        print("usage: settings_hooks_sync.py --from-manifest <매니페스트> --home <홈> --rewrite <deploy_map> [--check] <대상 settings>",
              file=sys.stderr)
        return 2
    man_p, home, map_p, target_p = opts["--from-manifest"], opts["--home"], opts["--rewrite"], rest[0]
    if not home.startswith("/"):
        return _merge_err("--home 은 절대경로여야 한다: %s" % home)
    man, dmap, target = _load(man_p), _load(map_p), _load(target_p)
    if man is None or not isinstance(man.get("hooks"), dict):
        return _merge_err("매니페스트를 읽지 못했거나 hooks 가 없다: %s" % man_p)
    if dmap is None:
        return _merge_err("deploy_map 을 읽지 못했다: %s" % map_p)
    if target is None:
        return _merge_err("대상 settings 를 읽지 못했다: %s" % target_p)
    raw_rules = dmap.get("settings_rewrite")
    if not isinstance(raw_rules, list) or not all(
            isinstance(r, dict) and isinstance(r.get("from_prefix"), str) and r.get("from_prefix")
            and isinstance(r.get("to_prefix"), str) for r in raw_rules):
        return _merge_err("settings_rewrite 형식 오류: %s" % map_p)
    rules = [(_expand(r["from_prefix"], home), _expand(r["to_prefix"], home)) for r in raw_rules]
    pres = dmap.get("settings_preserve", list(DEFAULT_PRESERVE))
    if not isinstance(pres, list) or not all(isinstance(x, str) for x in pres):
        return _merge_err("settings_preserve 형식 오류: %s" % map_p)
    preserve = set(pres)

    hooks = copy.deepcopy(man["hooks"])
    n_reg = n_rw = 0
    have_pres = set()
    for ev, arr in hooks.items():
        for slot in arr if isinstance(arr, list) else []:
            for h in slot.get("hooks", []) if isinstance(slot, dict) else []:
                if isinstance(h, dict) and "command" in h:
                    n_reg += 1
                    h["command"], did = _rewrite_cmd(h["command"], rules, preserve)
                    n_rw += did
                    if _cmd_script(h["command"]) in preserve:
                        have_pres.add((ev, h["command"]))
    # 대상에만 있는 보존 대상 등록(herdr 등, D-015)은 그대로 남긴다
    n_pres = len(have_pres)
    tgt_hooks = target.get("hooks") if isinstance(target.get("hooks"), dict) else {}
    for ev, arr in tgt_hooks.items():
        for slot in arr if isinstance(arr, list) else []:
            if not isinstance(slot, dict):
                continue
            keep = [h for h in slot.get("hooks", []) if isinstance(h, dict)
                    and _cmd_script(h.get("command", "")) in preserve and (ev, h.get("command")) not in have_pres]
            if keep:
                ns = copy.deepcopy(slot)
                ns["hooks"] = copy.deepcopy(keep)
                hooks.setdefault(ev, []).append(ns)
                for h in keep:
                    have_pres.add((ev, h.get("command")))
                n_reg += len(keep)
                n_pres += len(keep)

    new = dict(target)
    new["hooks"] = hooks
    if isinstance(man.get("statusLine"), dict):
        msl = copy.deepcopy(man["statusLine"])
        if "command" in msl:
            msl["command"], did = _rewrite_cmd(msl["command"], rules, preserve)
            n_rw += did
        tsl = target.get("statusLine")
        if isinstance(tsl, dict) and "command" in msl:
            # [C4 재검토 N-1] 대상 statusLine 의 command 만 바꾸고 하위 키(refreshInterval 등)는 그대로 둔다
            sl = copy.deepcopy(tsl)
            sl["command"] = msl["command"]
        else:
            sl = msl
        new["statusLine"] = sl
    # [C4 검토 B-7] 규칙으로 바꾼 뒤에도 토큰이 남으면(규칙 누락·옛 deploy_map) 쓰지 않는다
    if has_token(new.get("hooks")) or has_token(new.get("statusLine")):
        return _merge_err("token_leak 병합 결과에 %s 가 남음 — deploy_map settings_rewrite 에 토큰 규칙이 필요하다: %s"
                          % (TOKEN_LEAK, map_p), 4)
    tail = "hooks=%d rewritten=%d preserved=%d" % (n_reg, n_rw, n_pres)
    if new == target:
        print("MERGE unchanged %s backup=-" % tail)
        return 0
    if check:
        print("MERGE diff %s backup=-" % tail)
        return 1
    bdir = os.path.join(home, "backup", "settings")
    tag = hashlib.sha1(os.path.abspath(target_p).encode("utf-8", "surrogateescape")).hexdigest()[:8]
    prefix = os.path.join(bdir, "%s.%s" % (os.path.basename(target_p), tag))
    bak = "%s.bak-merge-%s" % (prefix, time.strftime("%Y%m%d-%H%M%S"))
    tmp = "%s.tmp-merge-%d" % (target_p, os.getpid())
    try:
        os.makedirs(bdir, mode=0o700, exist_ok=True)
        os.chmod(bdir, 0o700)
        with open(target_p, "rb") as f:
            raw = f.read()
        with open(bak, "wb") as f:
            f.write(raw)
        st = os.stat(target_p)
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(new, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp, st.st_mode & 0o7777)
        os.replace(tmp, target_p)
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return _merge_err("쓰기 실패(대상 무변경): %s" % e, 3)
    for old in sorted(glob.glob(glob.escape(prefix) + ".bak-merge-*"))[:-3]:
        try:
            os.remove(old)
        except OSError:
            pass
    print("MERGE changed %s backup=%s" % (tail, bak))
    return 0


def main(argv):
    if any(a in MERGE_FLAGS for a in argv):
        return _merge_main(argv)
    check = "--check" in argv
    force = "--force" in argv
    retire = "--retire" in argv
    args = [a for a in argv if a not in ("--check", "--force", "--retire")]
    if len(args) != 2:
        print("usage: settings_hooks_sync.py [--check] [--force] [--retire] <canonical> <target>", file=sys.stderr)
        return 0
    canon_p, target_p = args
    canon = _load(canon_p)
    target = _load(target_p)
    if canon is None or target is None or "hooks" not in canon:
        return 0
    # [C4 B5] 토큰이 한쪽이라도 있으면 같은 렌더(render_settings)로 풀어 비교한다. 토큰이 없으면 종전 경로 그대로다.
    tgt_tok = has_token(target.get("hooks"))
    if tgt_tok or has_token(canon["hooks"]):
        canon = render_settings(canon)
        if tgt_tok:
            target_cmp = render_settings(target)
            if target_cmp.get("hooks") == canon["hooks"]:
                return 0
            target = dict(target, hooks=target_cmp.get("hooks"))
    if target.get("hooks") == canon["hooks"]:
        return 0
    all_extra = _scripts(target.get("hooks")) - _scripts(canon["hooks"])
    tomb = sorted(all_extra & _retired())
    extra = sorted(all_extra - set(tomb))
    if check:
        print("hooks 차이 있음: %s <- %s" % (target_p, canon_p))
        for ev, name in extra:
            print("  대상에만 있는 hook: %s %s" % (ev, name))
        for ev, name in tomb:
            print("  묘비 항목(동기화 시 제거): %s %s" % (ev, name))
        return 1
    if extra and retire and not force:
        if not _retire_add(extra):
            print("hooks 동기화 거부: 묘비 등록 실패로 대상을 바꾸지 않았다(%s)" % _retired_path(), file=sys.stderr)
            return 3
        print("묘비 등록 %d건: %s" % (len(extra), ", ".join("%s %s" % x for x in extra)))
        tomb, extra = sorted(set(tomb) | set(extra)), []
    if extra and not force:
        print("hooks 동기화 거부: %s 에만 있는 hook %d건 — 덮어쓰면 지워진다. 정본에 먼저 넣거나, 삭제 의도를 확인한 뒤 --force 로 실행하라."
              % (target_p, len(extra)), file=sys.stderr)
        for ev, name in extra:
            print("  %s %s" % (ev, name), file=sys.stderr)
        return 3
    new = dict(target)
    # [C4 B5] 대상이 토큰 형식(매니페스트)이면 토큰으로 되돌려 쓴다(리터럴 경로가 매니페스트에 새지 않게)
    new["hooks"] = _tokenize_hooks(canon["hooks"]) if tgt_tok else canon["hooks"]
    try:
        ts = time.strftime("%Y%m%d-%H%M%S")
        prefix = _bak_prefix(target_p)
        bak = "%s.bak-sync-%s" % (prefix, ts)
        with open(target_p, "rb") as f:
            raw = f.read()
        os.makedirs(os.path.dirname(bak), exist_ok=True)
        with open(bak, "wb") as f:
            f.write(raw)
        tmp = "%s.tmp-sync-%d" % (target_p, os.getpid())
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(new, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, target_p)
        for old in sorted(glob.glob(glob.escape(prefix) + ".bak-sync-*"))[:-3]:
            try:
                os.remove(old)
            except OSError:
                pass
        print("hooks 동기화 완료: %s%s" % (target_p, " (--force: 대상 전용 %d건 제거)" % len(extra) if extra else "") + (" (묘비 %d건 제거)" % len(tomb) if tomb else ""))
    except Exception as e:
        print("hooks 동기화 실패(무시): %s" % e, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
