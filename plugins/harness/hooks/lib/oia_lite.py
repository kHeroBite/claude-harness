# oia 혼합형 경량 엔진 — 스위치·전문 적재 표식·입력 봉투를 확인해 경량 증표(oia_lite_invoked)를 원자 기록하고 주입 문구를 stdout 으로 내는 CLI
"""oia_lite — 혼합형(전문 1회 + 경량 주입) 경량 경로 엔진 (conv_179522690292 batch 2, ADR-079).

역할
  UserPromptSubmit.sh 런처가 경량 조건을 만족한 입력에서만 부른다(timeout 1.0).
  성공하면 자기 세션 폴더에 경량 증표를 쓰고, 모델 맥락에 넣을 주입 문구를 stdout 으로 낸다.
  실패는 전부 rc≠0·무출력·무기록이며, 호출자는 그때 현행 전문 모드(Skill('oia') 요구)로 돌아간다.
  stdlib 만 쓴다. `python3 -I -B` 로 실행하므로 oia_route.py 는 파일 경로로 직접 읽는다.

CLI
  oia_lite.py <SD> <input_id> <gen>   rc 0 = 증표 기록 + 주입 문구 출력
  oia_lite.py --check-switch          'hybrid=<true|false> lite_notice=<값>' 출력. 스위치 파일 부재·손상·링크·schema 불일치면 rc 1
  oia_lite.py --full-valid <SD>       전문 적재 표식이 유효하면 rc 0, 아니면 rc 1 (시험·진단용)
  oia_lite.py --lite-valid <SD>       경량 증표가 유효하면 rc 0, 아니면 rc 1 (시험·진단용)

rc (실행 경로): 3 스위치 off·이상 / 4 세션 폴더 없음 / 5 전문 적재 표식 무효 / 6 봉투 없음·불일치 / 7 route 실패
               / 8 증표·출력 쓰기 실패 / 9 그 밖의 예외 / 64 사용법
"""
import importlib.util
import json
import os
import re
import stat
import sys
import time

_LIB = os.path.dirname(os.path.abspath(__file__))
SWITCH_PATH = os.path.join(_LIB, "oia_hybrid.json")
ROUTE_PATH = os.path.join(_LIB, "oia_route.py")
# 판정하는 스크립트 위치 기준 <hooks>/../skills/oia/SKILL.md (hooks 가 링크여도 실제 위치의 부모를 따른다)
SKILL_PATH = os.path.realpath(os.path.join(_LIB, "..", "..", "skills", "oia", "SKILL.md"))
NOTICES = ("system_message", "plain", "none")
SWITCH_MAX = 4096
ENV_MAX = 65536
MARK_FULL = "oia_full_loaded"
MARK_RESET = "oia_ctx_reset"
MARK_LITE = "oia_lite_invoked"
MARK_REQ = "ointaug_required"
_ID_RX = re.compile(r"[0-9]+-[0-9]+")
_GN_RX = re.compile(r"[0-9]+")
H44 = "이 대화에 oia 스킬 본문이 보이지 않으면 Skill('oia') 를 호출한다"


def _lst(path):
    try:
        return os.lstat(path)
    except OSError:
        return None


def _reg(st):
    return st is not None and stat.S_ISREG(st.st_mode)


def read_switch(path=None):
    """스위치 파일 → (정상 여부, hybrid, lite_notice). 부재·링크·4096B 초과·손상·schema 불일치는 (False, False, 'none')."""
    p = path or SWITCH_PATH
    st = _lst(p)
    if not _reg(st) or st.st_size > SWITCH_MAX:
        return False, False, "none"
    try:
        with open(p, "rb") as f:
            d = json.loads(f.read(SWITCH_MAX + 1).decode("utf-8"))
    except Exception:
        return False, False, "none"
    if not isinstance(d, dict) or type(d.get("schema")) is not int or d["schema"] != 1 or type(d.get("hybrid")) is not bool:
        return False, False, "none"
    n = d.get("lite_notice")
    return True, d["hybrid"], (n if isinstance(n, str) and n in NOTICES else "none")


def full_valid(sd, skill_path=None):
    """전문 적재 표식 유효 판정. 일반 파일·비링크 + SKILL.md 가 있고 그보다 새것 + 리셋 표식이 없거나 그보다 엄격히 새것."""
    f = _lst(os.path.join(sd, MARK_FULL))
    if not _reg(f):
        return False
    try:
        k = os.stat(skill_path or SKILL_PATH)
    except OSError:
        return False
    if not f.st_mtime_ns > k.st_mtime_ns:
        return False
    r = _lst(os.path.join(sd, MARK_RESET))
    if r is None:
        return True
    if not _reg(r):
        return False
    return f.st_mtime_ns > r.st_mtime_ns


def lite_valid(sd, skill_path=None):
    """경량 증표 유효 판정. 일반 파일·비링크 + 요구 표식이 없거나 증표보다 새것이 아님 + 전문 적재 표식 유효."""
    lt = _lst(os.path.join(sd, MARK_LITE))
    if not _reg(lt):
        return False
    try:
        q = os.stat(os.path.join(sd, MARK_REQ))
    except OSError:
        q = None
    if q is not None and q.st_mtime_ns > lt.st_mtime_ns:
        return False
    return full_valid(sd, skill_path)


def _load_route():
    spec = importlib.util.spec_from_file_location("oia_route", ROUTE_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_text(iid, state, lane, cands, slash, x1_reason):
    """모델 맥락에 넣는 주입 문구. 9라벨 블록은 모델이 응답 text 로 직접 쓴다(F-INTAUG-4 가 대조)."""
    out = [
        "🧭 [oia 경량] 입력 %s · state %s · lane %s · 후보 %s" % (iid, state, lane, ", ".join(cands)),
        "이번 입력은 Skill('oia') 호출 없이 처리한다(규칙은 이 세션에서 이미 불러온 oia 스킬 그대로). " + H44 + ". "
        "첫 출력은 아래 블록이며 응답 text 로 쓴다(thinking·도구 입력 안은 출력이 아니다). "
        "라벨은 줄 맨 앞 `라벨:` 꼴, 값은 같은 줄에 쓴다.",
        "📌 [oia 확장]",
        "원문: {사용자 원문 전체}",
        "사용자 의도: {최종 목표 1줄}",
        "기술 타당성: {가능/불가능/부분가능} — {근거 1줄}",
        "확장 키워드: {쉼표 나열}",
        "확장 질의:",
        "{구체적인 요청 최소 3줄}",
        "- 대상: {대상 파일/컴포넌트}",
        "- 조건: {조건/제약}",
        "- 성공기준: {완료 판정}",
        "- 컨텍스트: {관련 맥락}",
        "🧭 [라우팅] 결정: {위 후보 중 하나} — {근거 1줄}",
        "후보 밖 스킬 금지. 자율 진입이면 \"🤖 [자율진입] …\" 통지 뒤 호출한다.",
    ]
    if lane == "expand" and slash:
        out.append("대상 스킬 고정: %s" % slash)
    elif lane == "exempt" and slash:
        out.append("정형 인자 슬래시다. 블록을 낸 뒤 입력한 /%s 를 그대로 실행한다." % slash)
    if x1_reason:
        out.append("오인 의심(X1): %s — 가장 보수적인 해석으로 진행하고 근거 1줄을 낸다." % x1_reason)
    return "\n".join(out)


def _put_marker(sd, iid, gen, lane):
    path = os.path.join(sd, MARK_LITE)
    tmp = os.path.join(sd, ".%s.tmp.%d" % (MARK_LITE, os.getpid()))
    body = "input_id=%s\ngen=%s\nlane=%s\nmode=lite\nts=%d\n" % (iid, gen, lane, int(time.time()))
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def _drop_marker(sd):
    try:
        os.unlink(os.path.join(sd, MARK_LITE))
    except OSError:
        pass


def run(sd, iid, gen):
    ok, hybrid, _notice = read_switch()
    if not (ok and hybrid):
        return 3
    if not _ID_RX.fullmatch(iid) or not _GN_RX.fullmatch(gen):
        return 64
    if not os.path.isdir(sd):
        return 4
    if not full_valid(sd):
        return 5
    env_p = os.path.join(sd, "ingress", "oia_env_%s.json" % iid)
    st = _lst(env_p)
    if not _reg(st) or st.st_size > ENV_MAX:
        return 6
    try:
        with open(env_p, "rb") as f:
            env = json.loads(f.read().decode("utf-8"))
    except Exception:
        return 6
    if not isinstance(env, dict) or env.get("kind") != "real" or str(env.get("input_id")) != iid or str(env.get("gen")) != gen:
        return 6
    res = _load_route().route(env)
    lane = res.get("lane")
    if res.get("route_ok") is not True or lane not in ("full", "expand", "exempt"):
        return 7
    slash = res.get("slash_name")
    slash = str(slash) if slash else ""
    cands = [str(c) for c in (res.get("candidates") or []) if c]
    if lane == "exempt":
        if not slash:
            return 7
        cands = [slash]
    if not cands:
        return 7
    state = str(env.get("state") or "") or "IDLE"
    text = build_text(iid, state, lane, cands, slash, str(res.get("x1_reason") or "") if res.get("x1") else "")
    if not _put_marker(sd, iid, gen, lane):
        return 8
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except Exception:
        _drop_marker(sd)
        return 8
    return 0


def main(argv):
    if len(argv) == 1 and argv[0] == "--check-switch":
        ok, hybrid, notice = read_switch()
        sys.stdout.write("hybrid=%s lite_notice=%s\n" % ("true" if hybrid else "false", notice))
        return 0 if ok else 1
    if len(argv) == 2 and argv[0] in ("--full-valid", "--lite-valid"):
        fn = full_valid if argv[0] == "--full-valid" else lite_valid
        return 0 if fn(argv[1]) else 1
    if len(argv) == 3 and not argv[0].startswith("-"):
        sd, iid, gen = argv
        try:
            return run(sd, iid, gen)
        except Exception:
            _drop_marker(sd)
            return 9
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
