#!/usr/bin/env python3
# 수신 머신 하네스 배치(<AI>/.harness 본문 + ~/.harness/venv 호환 링크)를 새 배치(~/.harness 본문 + <AI>/.harness 호환 링크)로 옮기는 post 마이그레이션
"""m0003_receiver_layout (phase=post, 멱등, --undo 로 되돌림).

인자: --harness-home H --ai-root A [--dry-run] [--undo] [--new-home N(시험용, 기본 ~/.harness)]

대상(모두 참일 때만, 아니면 'M0003 SKIP <사유>' 후 rc=0)
  - A 가 정본(배포자) 머신이 아니다(harness_ai_root.is_canon 거짓).
  - 옛 본문 O=<A>/.harness 가 실폴더이고 H 가 O 자신(또는 O 를 가리키는 경로)이다.
  - 새 자리 N(~/.harness)이 없거나, 실폴더라도 안에 O 아래를 가리키는 링크만 있다(옛 venv 호환 링크).
  - O 와 N 의 부모가 같은 장치다(복사 이전은 하지 않는다 — 부분 복사 위험).

동작
  1. 기록 <O>/state/m0003.json(단계 started) — 중간 실패 때 --undo 가 이 기록으로 되돌린다.
  2. N 안의 호환 링크를 지우고(대상 기록) 빈 N 을 지운다.
  3. rename(O, N) — 같은 장치 원자 이동. 이어서 O 자리에 N 을 가리키는 호환 링크를 둔다.
  4. 옛 본문을 가리키던 절대 링크(N 직속·<A>/.claude 직속·<A>/CLAUDE.md·~/.local/bin 직속)를 새 본문으로 바꾼다.
  5. rc 표식 블록(# >>> harness PATH)의 HARNESS_HOME 이 O 면 N 으로 바꾼다(파일별 백업).
     install.json·<A>/.harness_ai_root.json 의 harness_home 이 O 면 N 으로 바꾼다(옛 값 기록).
  6. 기록 단계를 done 으로 바꾼다. 출력은 'M0003 OK moved=… links=… rc=…' 1줄과 단계 줄뿐이다(값·diff 본문 없음).

되돌림(--undo): 기록을 읽어 4·5 를 원래 값으로 되돌리고, O 호환 링크를 지운 뒤 rename(N, O), N 과 호환 링크를 다시 만든다.
레거시 폴더·releases·venv 본문은 지우지 않는다.
"""
import argparse
import datetime as _dt
import json
import os
import shutil
import sys

MIGRATION_ID = "m0003_receiver_layout"
SINCE = "1.5.0"
PHASE = "post"

BLOCK_BEGIN = "# >>> harness PATH"
BLOCK_END = "# <<< harness PATH"
RC_FILES = (".bashrc", ".profile", ".bash_profile")
MARKER_NAME = ".harness_ai_root.json"
REC_NAME = os.path.join("state", "m0003.json")


def _home():
    return os.path.expanduser("~")


def _stamp():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _abs_target(link):
    v = os.readlink(link)
    return v if os.path.isabs(v) else os.path.normpath(os.path.join(os.path.dirname(link), v))


def _under(p, root):
    p, root = os.path.normpath(p), os.path.normpath(root)
    return p == root or p.startswith(root + os.sep)


def _is_canon(ai_root):
    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
        import harness_ai_root
        return bool(harness_ai_root.is_canon(ai_root))
    except Exception:
        # 모듈을 못 읽으면 표식이 없을 때 정본으로 본다(정본 머신 보호 쪽으로 기운다)
        return not os.path.isfile(os.path.join(ai_root, MARKER_NAME))


def _swap_link(path, old_root, new_root, changes):
    """path 가 old_root 아래를 가리키는 절대 링크면 같은 상대 위치의 new_root 로 원자 교체하고 기록한다."""
    if not os.path.islink(path):
        return
    raw = os.readlink(path)
    if not os.path.isabs(raw) or not _under(raw, old_root):
        return
    new_t = os.path.join(new_root, os.path.relpath(raw, old_root)) if raw != old_root else new_root
    tmp = "%s.m0003tmp.%d" % (path, os.getpid())
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(new_t, tmp)
    os.replace(tmp, path)
    changes.append({"path": path, "old": raw, "new": new_t})


def _link_scan_dirs(new_home, ai_root):
    return [new_home, os.path.join(ai_root, ".claude"), os.path.join(_home(), ".local", "bin")]


def _rewrite_rc(old_home, new_home, backups):
    """rc 표식 블록 안 export HARNESS_HOME="O" 줄만 N 으로 바꾼다. 반환 바꾼 파일 수."""
    n = 0
    stamp = _stamp()
    for name in RC_FILES:
        path = os.path.join(_home(), name)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.read().splitlines(keepends=True)
        inside, changed = False, False
        for i, line in enumerate(lines):
            s = line.rstrip("\r\n")
            if s == BLOCK_BEGIN:
                inside = True
                continue
            if s == BLOCK_END:
                inside = False
                continue
            if inside and s.strip() in ('export HARNESS_HOME="%s"' % old_home, "export HARNESS_HOME=%s" % old_home):
                nl = line[len(s):]
                lines[i] = 'export HARNESS_HOME="%s"%s' % (new_home, nl)
                changed = True
        if not changed:
            continue
        bak = "%s.harness-bak.m0003.%s" % (path, stamp)
        shutil.copy2(path, bak)
        st = os.stat(path)
        tmp = path + ".m0003_tmp"
        with open(tmp, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write("".join(lines))
        os.chmod(tmp, st.st_mode & 0o7777)
        os.replace(tmp, path)
        backups[path] = bak
        n += 1
    return n


def _swap_json_field(path, key, old, new, fields):
    d = _load_json(path)
    if d.get(key) and os.path.normpath(d[key]) == os.path.normpath(old):
        d[key] = new
        _save_json(path, d)
        fields.append({"path": path, "key": key, "old": old})


def plan(h, a, new_home):
    """(대상 여부, 사유, 옛 본문, 호환 링크 목록)."""
    old = os.path.join(a, ".harness")
    if _is_canon(a):
        return False, "정본 머신", old, []
    if os.path.islink(old) or not os.path.isdir(old):
        return False, "옛 본문 없음(이미 새 배치이거나 미설치)", old, []
    if os.path.realpath(h) != os.path.realpath(old):
        return False, "harness-home 이 옛 본문이 아님", old, []
    compat = []
    if os.path.lexists(new_home):
        if os.path.islink(new_home) or not os.path.isdir(new_home):
            return False, "새 자리가 폴더가 아님", old, []
        # 새 자리 트리는 폴더와 옛 본문을 가리키는 링크(예: venv/oio 호환 링크)로만 이뤄져야 한다
        for dp, dns, fns in os.walk(new_home):
            for n in sorted(dns + fns):
                p = os.path.join(dp, n)
                rel = os.path.relpath(p, new_home)
                if os.path.islink(p):
                    if not _under(_abs_target(p), old):
                        return False, "새 자리에 옛 본문 밖을 가리키는 링크 있음(%s)" % rel, old, []
                    compat.append({"name": rel, "target": os.readlink(p)})
                elif not os.path.isdir(p):
                    return False, "새 자리에 호환 링크 밖 항목 있음(%s)" % rel, old, []
            dns[:] = [d for d in dns if not os.path.islink(os.path.join(dp, d))]
    parent = os.path.dirname(os.path.abspath(new_home))
    if not os.path.isdir(parent) or os.stat(parent).st_dev != os.stat(old).st_dev:
        return False, "다른 장치(복사 이전 안 함)", old, []
    return True, "", old, compat


def run(h, a, new_home, dry_run=False):
    h, a, new_home = os.path.abspath(h), os.path.abspath(a), os.path.abspath(new_home)
    ok, why, old, compat = plan(h, a, new_home)
    if not ok:
        print("M0003 SKIP %s" % why)
        return 0
    if dry_run:
        print("M0003 PLAN move=%s→%s compat=%d" % (old, new_home, len(compat)))
        print("M0003 DRY-RUN")
        return 0
    rec_path = os.path.join(old, REC_NAME)
    rec = {"id": MIGRATION_ID, "stage": "started", "old_home": old, "new_home": new_home, "ai_root": a,
           "had_new_dir": os.path.isdir(new_home), "compat": compat, "links": [], "rc_backups": {}, "fields": [],
           "state_dir_created": not os.path.isdir(os.path.join(old, "state")), "at": _stamp()}
    _save_json(rec_path, rec)
    try:
        for c in compat:
            os.unlink(os.path.join(new_home, c["name"]))
        if rec["had_new_dir"]:
            for dp, _dns, _fns in sorted(os.walk(new_home, topdown=False), key=lambda t: -len(t[0])):
                os.rmdir(dp)  # 빈 폴더만 지운다(다른 항목이 생겼으면 실패 → 되돌림)
        os.rename(old, new_home)
        rec["stage"] = "moved"
        rec_path = os.path.join(new_home, REC_NAME)
        _save_json(rec_path, rec)
        os.symlink(new_home, old)
        rec["stage"] = "linked"
        _save_json(rec_path, rec)
        for d in _link_scan_dirs(new_home, a):
            try:
                names = sorted(os.listdir(d))
            except OSError:
                continue
            for n in names:
                _swap_link(os.path.join(d, n), old, new_home, rec["links"])
        _swap_link(os.path.join(a, "CLAUDE.md"), old, new_home, rec["links"])
        _save_json(rec_path, rec)
        rcn = _rewrite_rc(old, new_home, rec["rc_backups"])
        _swap_json_field(os.path.join(new_home, "install.json"), "harness_home", old, new_home, rec["fields"])
        _swap_json_field(os.path.join(a, MARKER_NAME), "harness_home", old, new_home, rec["fields"])
        rec["stage"] = "done"
        _save_json(rec_path, rec)
    except Exception as e:  # noqa: BLE001 — 중간 실패는 되돌리고 rc=1
        print("M0003 FAIL %s: %s" % (type(e).__name__, e), file=sys.stderr)
        undo(h, a, new_home)
        return 1
    print("M0003 STEP compat_removed=%d links=%d rc_files=%d fields=%d"
          % (len(compat), len(rec["links"]), rcn, len(rec["fields"])))
    print("M0003 OK moved=%s→%s" % (old, new_home))
    return 0


def _find_record(h, a, new_home):
    for base in (new_home, os.path.realpath(h), os.path.join(a, ".harness")):
        p = os.path.join(base, REC_NAME)
        if os.path.isfile(p):
            return p, _load_json(p)
    return None, {}


def undo(h, a, new_home):
    h, a, new_home = os.path.abspath(h), os.path.abspath(a), os.path.abspath(new_home)
    rec_path, rec = _find_record(h, a, new_home)
    if not rec or rec.get("id") != MIGRATION_ID:
        print("M0003 UNDO 기록 없음(되돌릴 것 없음)")
        return 0
    old, new_home = rec["old_home"], rec["new_home"]
    # 필드·rc·링크는 본문을 되돌려 옮기기 전에(기록된 경로가 아직 유효할 때) 되돌린다
    for f in reversed(rec.get("fields") or []):
        d = _load_json(f["path"])
        if d.get(f["key"]):
            d[f["key"]] = f["old"]
            _save_json(f["path"], d)
    for path, bak in sorted((rec.get("rc_backups") or {}).items()):
        if os.path.isfile(bak):
            shutil.copy2(bak, path)
            print("UNDO RC %s restored" % path)
    for c in reversed(rec.get("links") or []):
        p = c["path"]
        if os.path.islink(p) and os.readlink(p) == c["new"]:
            tmp = "%s.m0003tmp.%d" % (p, os.getpid())
            if os.path.lexists(tmp):
                os.unlink(tmp)
            os.symlink(c["old"], tmp)
            os.replace(tmp, p)
    stage = rec.get("stage")
    if stage in ("linked", "done") and os.path.islink(old) and os.path.realpath(old) == os.path.realpath(new_home):
        os.unlink(old)
    if stage in ("moved", "linked", "done") and not os.path.lexists(old) and os.path.isdir(new_home):
        os.rename(new_home, old)
    if rec.get("had_new_dir") or rec.get("compat"):
        os.makedirs(new_home, exist_ok=True)
        for c in rec.get("compat") or []:
            p = os.path.join(new_home, c["name"])
            if not os.path.lexists(p):
                os.makedirs(os.path.dirname(p), exist_ok=True)
                os.symlink(c["target"], p)
    rp = os.path.join(old, REC_NAME)
    if os.path.isfile(rp):
        os.unlink(rp)
        if rec.get("state_dir_created"):
            try:
                os.rmdir(os.path.dirname(rp))
            except OSError:
                pass
    print("M0003 UNDO restored=%s" % old)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=MIGRATION_ID)
    ap.add_argument("--harness-home", required=True)
    ap.add_argument("--ai-root", required=True)
    ap.add_argument("--new-home", default=None, help="시험용 새 자리(기본 ~/.harness)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--undo", action="store_true")
    a = ap.parse_args(argv)
    new_home = a.new_home or os.path.join(_home(), ".harness")
    if a.undo:
        return undo(a.harness_home, a.ai_root, new_home)
    return run(a.harness_home, a.ai_root, new_home, a.dry_run)


if __name__ == "__main__":
    sys.exit(main())
