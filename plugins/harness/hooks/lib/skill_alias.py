# 스킬 이름 정규화 단일 정본(oia·harness: 접두사 → oia, 다른 접두사 거부) — ADR-055, 구 이름 조기 제거 2026-11-13
"""skill_alias — 스킬 이름 정규화 단일 정본 (ADR-055, 계획서 §3-7).

정규화 규칙
  1. 이름 형식은 `이름` 또는 `접두사:이름` 이다. 정규식은 전부 fullmatch 로 판정한다
     (끝 개행·공백이 붙은 값은 통과하지 않는다).
  2. 허용 접두사는 `harness` 하나다. `harness:X` 는 X 로 정규화한다.
     그 밖의 접두사(`foo:oia`, `foo:ok` 등)는 다른 플러그인의 스킬이므로 거부한다.
  3. 정규화한 이름이 oia 이면 `oia` 를 돌려준다. 그 밖의 이름은 접두사만 벗긴 이름을 돌려준다.

구 이름 처리
  구 이름 ointaug 와 oqa 라우터 별칭(args 첫 토큰 --route)은 2026-11-13 사용자 결정으로
  COMPAT_UNTIL(2026-12-12) 전에 조기 제거했다. 이제 둘 다 oia 로 보지 않는다.
  ointaug 는 그냥 `ointaug` 라는 다른 이름이고, oqa 는 args 와 무관하게 `oqa` 다.
  args 인자는 호출 호환을 위해 받지만 판정에 쓰지 않는다.

CLI
  canon <name> [args...]   rc=0 + stdout 정규 이름 / rc=2 거부(stdout 빈값) / rc=64 사용법 오류
  is_oia <name> [args...]  rc=0 oia / rc=1 아님 / rc=2 거부 / rc=64 사용법 오류 (stdout 없음)
  --selftest | selftest    rc=0 PASS / rc=1 FAIL

Python API
  canon(name, args=None) -> str | None
  is_oia(name, args=None) -> bool
"""
import re
import sys

CANON_OIA = "oia"
OIA_NAMES = frozenset({"oia"})  # 접두사 정규화 뒤 oia 로 보는 이름(신 이름 단독)
ALLOWED_PREFIXES = frozenset({"harness"})

_FULL_RX = re.compile(r"(?:(?P<prefix>[A-Za-z0-9][A-Za-z0-9_-]*):)?(?P<name>[A-Za-z0-9][A-Za-z0-9_-]*)")


def strip_prefix(name):
    """접두사를 정규화한 이름을 돌려준다. 형식 위반·허용 밖 접두사면 None."""
    if not isinstance(name, str):
        return None
    m = _FULL_RX.fullmatch(name)
    if not m:
        return None
    prefix = m.group("prefix")
    if prefix is not None and prefix not in ALLOWED_PREFIXES:
        return None
    return m.group("name")


def canon(name, args=None):
    """스킬 이름을 정규 이름으로 바꾼다. 거부 대상이면 None. args 는 판정에 쓰지 않는다."""
    base = strip_prefix(name)
    if base is None:
        return None
    if base in OIA_NAMES:
        return CANON_OIA
    return base


def is_oia(name, args=None):
    return canon(name, args) == CANON_OIA


def _selftest():
    cases = [
        # (name, args, 기대값)
        ("oia", None, "oia"),
        ("harness:oia", None, "oia"),
        ("oia", "아무 인자", "oia"),
        ("ointaug", None, "ointaug"),  # 구 이름은 더 이상 oia 가 아니다
        ("harness:ointaug", None, "ointaug"),
        ("oqa", "--route", "oqa"),  # 라우터 별칭 제거
        ("oqa", "--route 사용자 입력", "oqa"),
        ("oqa", ["--route", "x"], "oqa"),
        ("harness:oqa", "--route", "oqa"),
        ("oqa", None, "oqa"),
        ("ok", None, "ok"),
        ("harness:ok", "x", "ok"),
        ("oUpdate", None, "oUpdate"),
        ("ofinish_x", None, "ofinish_x"),
        ("foo:oia", None, None),
        ("foo:ointaug", None, None),
        ("foo:ok", None, None),
        ("codex:rescue", None, None),
        ("harness:foo:oia", None, None),
        ("oia\n", None, None),  # 끝 개행 통과 금지(fullmatch)
        ("harness:oia\n", None, None),
        (" oia", None, None),
        ("oia ", None, None),
        ("", None, None),
        (":oia", None, None),
        ("harness:", None, None),
        ("OIA", None, "OIA"),  # 대소문자 구분: oia 아님
        ("oiax", None, "oiax"),
        (None, None, None),
    ]
    fails = []
    for name, args, want in cases:
        got = canon(name, args)
        if got != want:
            fails.append(f"canon({name!r}, {args!r}) = {got!r}, 기대 {want!r}")
    if (is_oia("foo:oia") or not is_oia("harness:oia") or is_oia("ointaug")
            or is_oia("harness:ointaug") or is_oia("oqa", "--route") or is_oia("oqa")):
        fails.append("is_oia 판정 불일치")
    total = len(cases) + 1
    if fails:
        for f in fails:
            print(f"FAIL {f}")
        print(f"SELFTEST FAIL {len(fails)}/{total}")
        return 1
    print(f"SELFTEST PASS {total}/{total}")
    return 0


def main(argv):
    if not argv:
        print("사용법: skill_alias.py canon|is_oia <name> [args...] | --selftest", file=sys.stderr)
        return 64
    cmd = argv[0]
    if cmd in ("--selftest", "selftest"):
        return _selftest()
    if cmd in ("canon", "is_oia"):
        if len(argv) < 2:
            print(f"사용법: skill_alias.py {cmd} <name> [args...]", file=sys.stderr)
            return 64
        name = argv[1]
        args = argv[2:] if len(argv) > 2 else None
        result = canon(name, args)
        if result is None:
            return 2
        if cmd == "canon":
            print(result)
            return 0
        return 0 if result == CANON_OIA else 1
    print(f"알 수 없는 명령: {cmd}", file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
