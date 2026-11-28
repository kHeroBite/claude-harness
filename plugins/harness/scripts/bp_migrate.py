# 프로젝트 하네스 파일 6종을 옛 위치(.claude/)에서 새 위치(.harness/)로 옮기는 BP 이동 도구(dry-run 기본, 옛 위치는 지우지 않음)
"""사용법
  python3 -B bp_migrate.py --project <루트> [--apply] [--json]

대상(BP 6종, canon_root.BP_KINDS 와 같은 표):
  docs_gate.json · layout_baseline.json · layout_policy.json · settings_changelog.md (파일)
  evidence · locks (폴더)

동작:
  - 기본은 dry-run 이다. 아무것도 쓰지 않고 종류별 상태와 할 일만 출력한다.
  - --apply 일 때만 옛 위치 → 새 위치로 복사한다. 옛 위치는 지우지 않는다(읽는 쪽이 새 위치 우선·옛 위치 폴백이라
    복사 뒤 바로 새 위치가 쓰이고, 옛 위치는 롤백 근거로 남는다).
  - 새 위치에 이미 있고 내용이 다르면 CONFLICT 로 보고하고 건너뛴다(덮어쓰지 않음).
  - 심볼릭링크는 따라가지 않고 링크 자체를 같은 대상으로 다시 만든다.

상태:
  ABSENT   두 위치 모두 없음      → 할 일 없음
  OLD_ONLY 옛 위치에만 있음       → MOVE(복사)
  NEW_ONLY 새 위치에만 있음       → 할 일 없음(이미 이동)
  SAME     두 위치 내용 같음      → 할 일 없음
  CONFLICT 두 위치 내용 다름      → 건너뜀(사람 확인)
  BADTYPE  종류(파일/폴더)가 다름 → 건너뜀

출력 끝줄: `KINDS=6 MOVE=<n> CONFLICT=<n> DONE=<n> MODE=dry-run|apply`
rc: 0 정상 / 1 CONFLICT·BADTYPE·복사 실패 있음 / 2 인자 오류
"""
import argparse
import filecmp
import json
import os
import shutil
import sys

# canon_root.BP_KINDS 와 같은 표(시험 test_bp_dual_read.sh 가 두 표의 일치를 검사한다)
BP_KINDS = {
    "docs_gate": ("docs_gate.json", "file"),
    "layout_baseline": ("layout_baseline.json", "file"),
    "layout_policy": ("layout_policy.json", "file"),
    "settings_changelog": ("settings_changelog.md", "file"),
    "evidence": ("evidence", "dir"),
    "locks": ("locks", "dir"),
}


def _종류(p):
    if os.path.islink(p):
        return "link"
    if os.path.isdir(p):
        return "dir"
    if os.path.isfile(p):
        return "file"
    return None


def _같은가(a, b, 종류):
    ka, kb = _종류(a), _종류(b)
    if ka != kb:
        return False
    if ka == "link":
        return os.readlink(a) == os.readlink(b)
    if ka == "file":
        return filecmp.cmp(a, b, shallow=False)
    cmp = filecmp.dircmp(a, b)
    return _폴더_같음(cmp)


def _폴더_같음(cmp):
    if cmp.left_only or cmp.right_only or cmp.funny_files:
        return False
    _, 다름, 오류 = filecmp.cmpfiles(cmp.left, cmp.right, cmp.common_files, shallow=False)
    if 다름 or 오류:
        return False
    return all(_폴더_같음(s) for s in cmp.subdirs.values())


def 판정(root):
    결과 = []
    for kind, (이름, 종류) in BP_KINDS.items():
        old = os.path.join(root, ".claude", 이름)
        new = os.path.join(root, ".harness", 이름)
        ko, kn = _종류(old), _종류(new)
        if ko is None and kn is None:
            상태 = "ABSENT"
        elif kn is None:
            상태 = "OLD_ONLY" if ko in (종류, "link") else "BADTYPE"
        elif ko is None:
            상태 = "NEW_ONLY"
        elif ko != kn:
            상태 = "BADTYPE"
        else:
            상태 = "SAME" if _같은가(old, new, 종류) else "CONFLICT"
        결과.append({"kind": kind, "type": 종류, "state": 상태, "old": old, "new": new,
                   "action": "MOVE" if 상태 == "OLD_ONLY" else ("SKIP" if 상태 in ("CONFLICT", "BADTYPE") else "NONE")})
    return 결과


def _복사(old, new):
    os.makedirs(os.path.dirname(new), exist_ok=True)
    if os.path.islink(old):
        os.symlink(os.readlink(old), new)
    elif os.path.isdir(old):
        shutil.copytree(old, new, symlinks=True)
    else:
        shutil.copy2(old, new)


def _제외_루트(root):
    home = os.path.realpath(os.path.expanduser("~"))
    d = home
    while True:
        if root == d:
            return True
        부모 = os.path.dirname(d)
        if 부모 == d:
            return False
        d = 부모


def main(argv=None):
    ap = argparse.ArgumentParser(description="BP 프로젝트 하네스 파일 6종을 .claude → .harness 로 옮긴다(dry-run 기본)")
    ap.add_argument("--project", required=True, help="프로젝트 루트 절대경로")
    ap.add_argument("--apply", action="store_true", help="실제 복사(옛 위치는 지우지 않음)")
    ap.add_argument("--json", action="store_true", help="JSON 한 줄로 출력")
    a = ap.parse_args(argv)
    root = os.path.realpath(os.path.expanduser(a.project))
    if not os.path.isdir(root):
        sys.stderr.write("프로젝트 루트가 폴더가 아니다: %s\n" % root)
        return 2
    if _제외_루트(root):
        sys.stderr.write("홈 폴더와 그 조상은 프로젝트 루트로 받지 않는다: %s\n" % root)
        return 2
    목록 = 판정(root)
    완료 = 0
    실패 = 0
    for it in 목록:
        it["result"] = ""
        if a.apply and it["action"] == "MOVE":
            try:
                _복사(it["old"], it["new"])
                it["result"] = "COPIED"
                완료 += 1
            except OSError as e:
                it["result"] = "ERR %s" % (e.strerror or e)
                실패 += 1
    move = sum(1 for x in 목록 if x["action"] == "MOVE")
    conflict = sum(1 for x in 목록 if x["action"] == "SKIP")
    mode = "apply" if a.apply else "dry-run"
    if a.json:
        print(json.dumps({"project": root, "mode": mode, "kinds": 목록, "move": move, "conflict": conflict,
                          "done": 완료, "errors": 실패}, ensure_ascii=False))
    else:
        for it in 목록:
            print("KIND\t%s\t%s\t%s\t%s\t%s%s" % (it["kind"], it["state"], it["action"], it["old"], it["new"],
                                                  ("\t" + it["result"]) if it["result"] else ""))
        print("KINDS=%d MOVE=%d CONFLICT=%d DONE=%d MODE=%s" % (len(목록), move, conflict, 완료, mode))
    return 1 if (conflict or 실패) else 0


if __name__ == "__main__":
    sys.exit(main())
