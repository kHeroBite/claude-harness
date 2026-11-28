# 하네스 정본 전환 B0 측정 결과(audit_all.json)를 고정 기준(criteria.json)으로 판정해 b0_verdict.json 과 j3.json 을 내는 판정 도구
"""하네스 정본 전환 B0 판정 도구.

측정 도구(harness_canon_audit.py)가 모은 값만 읽고, 항목 상태와 B0 합격, J3 판정을 따로 낸다.

- B0 합격(rc): 0 = 합격, 1 = 불합격, 2 = 입력 불량(파일 없음·JSON 아님·필수 구조 없음·인자 오류).
- J3 는 rc 가 아니라 j3.json 의 verdict(CLEAR·TRIGGERED·DEFINITION_MISMATCH·UNDETERMINED)다.
  CLEAR 만 다음 사이클 B2g·B5 착수를 허용한다. B0 합격과 무관하다.
- 관찰 불가(NOT_OBSERVABLE)는 합격이 아니다. 허용 목록(criteria.allowed_not_observable)에 있을 때만 B0 를 막지 않는다.
- STATIC_ONLY·NOT_OBSERVABLE 에 기댄 J3 조건은 CLEAR 가 될 수 없다(UNDETERMINED 로 올린다).
- criteria 선택 키 idiom_scope(예 'unwrapped_exec')가 있으면 조건 ④ 는 항목 4 value.scoped.risky_count 로 판정한다.
  키가 없으면 기존 판정(456 재현·변형별 수)과 같은 결과를 낸다.

사용법:
  python3 -B harness_canon_judge.py --audit <audit_all.json> --criteria <criteria.json> --out <b0_verdict.json>
        [--j3-out <j3.json>] [--fp-pre <fp_pre.json>] [--fp-post <fp_post.json>]
  --j3-out 기본값은 --out 파일 이름의 'b0_verdict' 를 'j3' 로 바꾼 것이다(b0_verdict_otest.json → j3_otest.json).
  --fp-pre 기본값은 audit 와 같은 폴더의 fp_pre.json 이다.
  --fp-post 기본값은 audit 이름 접미('audit_all_otest.json' 이면 '_otest')를 붙인 fp_post<접미>.json 이 있으면 그것,
  없으면 fp_post.json 이다.
"""
import argparse
import datetime
import hashlib
import json
import os
import sys
import tempfile

STATUSES = ("MEASURED", "DOC_CITED", "STATIC_ONLY", "NOT_OBSERVABLE", "UNDETERMINED")
ISO_VALUES = ("RO", "TMPFS", "NOT_BLOCKED")
ISO_KEYS = ("claude_ro", "repo_ro", "tmpcc_ro", "mnt_c")
TIERS = ("L2_PID", "L1_MNT_RO", "L0_FALLBACK")
TIER_RANK = {"L0_FALLBACK": 0, "L1_MNT_RO": 1, "L2_PID": 2}
LEVEL_RANK = {"L0": 0, "L1": 1, "L2": 2}
ITEM_KEYS = tuple(str(i) for i in range(1, 23))
EXTRA_KEYS = ("guard_d", "links_tracked", "state_owners")
FP_KEYS = ("F2", "F3", "F5", "F8")
J3_VERDICTS = ("CLEAR", "TRIGGERED", "DEFINITION_MISMATCH", "UNDETERMINED")
CRITERIA_REQUIRED = ("idiom_threshold", "allowed_not_observable", "loop_gap_ratio")


class InputError(Exception):
    """입력 불량(rc=2)을 나타낸다."""


def sha256_file(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def load_json(path, label):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise InputError("%s 파일 없음" % label)
    except (OSError, ValueError) as exc:
        raise InputError("%s 읽기 실패(%s)" % (label, exc.__class__.__name__))


def write_json(path, data):
    """임시 파일에 쓴 뒤 교체해 반쯤 쓴 판정 파일이 남지 않게 한다."""
    folder = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".judge_", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------------------------------------------------------------- 항목 상태
STATUS_RANK = {"UNDETERMINED": 0, "NOT_OBSERVABLE": 1, "STATIC_ONLY": 2, "DOC_CITED": 3, "MEASURED": 4}
OBS_MAP = {"FAILED": "UNDETERMINED", "NOT_OBSERVABLE": "NOT_OBSERVABLE", "STATIC_ONLY": "STATIC_ONLY"}


def judge_entry(key, entry, crit, tier, parent=None):
    """항목 1개(또는 항목 10 의 부분 1개)의 상태와 사유를 낸다.

    측정 도구의 자기 관측 표기(obs)는 상태를 낮추는 쪽으로만 반영한다(올리지 않는다).
    """
    st, why = _judge_entry(key, entry, crit, tier, parent)
    obs = entry.get("obs") if isinstance(entry, dict) else None
    low = OBS_MAP.get(obs)
    if low and STATUS_RANK[low] < STATUS_RANK[st]:
        return low, "측정 도구 obs=%s 반영(%s)" % (obs, str(entry.get("reason") or "")[:120])
    return st, why


def _judge_entry(key, entry, crit, tier, parent=None):
    """parent 는 부분 판정 때 근거 명령·원자료 sha 를 물려줄 상위 항목이다."""
    if not isinstance(entry, dict):
        return "UNDETERMINED", "항목 없음 또는 형식 불량"
    value = entry.get("value")
    if value is None:
        return "UNDETERMINED", "value 없음(측정 실패)"
    if isinstance(value, dict):
        if value.get("error"):
            return "UNDETERMINED", "측정 오류 %s" % str(value.get("error"))[:120]
        if key == "3" and value.get("injection_ok") is False:
            return "UNDETERMINED", "ensure_link 주입 실패(대상 속성 아님)"
    # 근거 명령·원자료 sha 는 상태와 무관하게 모든 항목에 있어야 한다(B0 합격 조건)
    src = entry if parent is None else {
        "evidence_cmd": entry.get("evidence_cmd") or parent.get("evidence_cmd"),
        "raw_sha": entry.get("raw_sha") or parent.get("raw_sha"),
    }
    if not src.get("evidence_cmd") or not src.get("raw_sha"):
        return "UNDETERMINED", "근거 명령 또는 원자료 sha 없음"
    if isinstance(value, dict):
        if value.get("not_observable"):
            return "NOT_OBSERVABLE", "관찰 불가 사유 %s" % str(value.get("not_observable"))[:120]
        if value.get("doc_url"):
            return "DOC_CITED", "문서 인용 %s" % str(value.get("doc_url"))[:200]
    expected = (crit.get("item_exec_level") or {}).get(key)
    if expected:
        level = entry.get("level")
        if level is None and parent is not None:
            level = parent.get("level")
        if level not in LEVEL_RANK:
            return "UNDETERMINED", "level 값 불량(%r)" % (level,)
        eff = LEVEL_RANK[level]
        base_key = key.split("_", 1)[0]
        if base_key not in (crit.get("fallback_ok_items") or []):
            eff = min(eff, TIER_RANK[tier])
        if eff < LEVEL_RANK.get(expected, 0):
            return "STATIC_ONLY", "실행형 항목이 %s 미만으로 강등(수행 %s, 격리 %s)" % (expected, level, tier)
    return "MEASURED", "근거 명령·원자료 sha 있음"


def _part_from_obs(ps, entry):
    """측정 도구가 parts 를 상태 문자열로 낸 형식(entry.parts={"10_static":"STATIC_ONLY",...})을 하위 항목으로 바꾼다.

    문자열은 상태를 올리지 못한다. 값 없는 MEASURED·FAILED·알 수 없는 문자열은 UNDETERMINED 다.
    """
    if isinstance(ps, dict):
        return ps
    if ps == "NOT_OBSERVABLE":
        return {"value": {"not_observable": "측정 도구 표기 NOT_OBSERVABLE"}}
    if ps == "STATIC_ONLY":
        return {"value": {"static": True}, "obs": "STATIC_ONLY"}
    # 문자열 MEASURED 는 값이 없으므로 실측 근거가 아니다 → UNDETERMINED(상태를 올리지 않는다)
    return {"value": None}


def judge_item10(entry, crit, tier):
    if not isinstance(entry, dict):
        return "UNDETERMINED", "항목 없음 또는 형식 불량", {}
    value = entry.get("value")
    parts_in = value.get("parts") if isinstance(value, dict) else None
    if not isinstance(parts_in, dict) and isinstance(entry.get("parts"), dict):
        parts_in = {pk: _part_from_obs(ps, entry) for pk, ps in entry["parts"].items()}
    if not isinstance(parts_in, dict) or not all(p in parts_in for p in ("10_static", "10_resume")):
        return "UNDETERMINED", "parts(10_static·10_resume) 없음", {}
    if not entry.get("evidence_cmd") or not entry.get("raw_sha"):
        return "UNDETERMINED", "근거 명령 또는 원자료 sha 없음", {}
    parts = {}
    reasons = []
    for pk in ("10_static", "10_resume"):
        st, why = judge_entry(pk, parts_in[pk], crit, tier, parent=entry)
        # 측정 도구가 entry.parts 에 따로 적은 상태 문자열은 낮추는 쪽으로만 반영한다
        ep = entry.get("parts") if isinstance(entry.get("parts"), dict) else {}
        low = OBS_MAP.get(ep.get(pk)) if isinstance(ep.get(pk), str) else None
        if low and STATUS_RANK[low] < STATUS_RANK[st]:
            st, why = low, "측정 도구 parts 표기 %s 반영" % ep.get(pk)
        parts[pk] = st
        reasons.append("%s=%s(%s)" % (pk, st, why))
    overall = min(parts.values(), key=STATUS_RANK.get)
    return overall, "; ".join(reasons), parts


def loop_window_note(entry, crit):
    """⑧ 의 관측 간격 ≤ 창 × 비율 여부(참고 정보, 합격 조건 아님)."""
    value = entry.get("value") if isinstance(entry, dict) else None
    ratio = float(crit.get("loop_gap_ratio", 0.25))
    out = {}
    if not isinstance(value, dict):
        return out
    for mode in ("none", "quiesce"):
        m = value.get(mode)
        if not isinstance(m, dict):
            continue
        gap, win = m.get("max_gap_us"), m.get("window_us")
        if isinstance(gap, (int, float)) and isinstance(win, (int, float)) and win > 0:
            out[mode] = "OBSERVED" if gap <= win * ratio else "UNOBSERVED"
        else:
            out[mode] = "UNKNOWN"
    return out


# ---------------------------------------------------------------- 지문
def judge_live(fp_pre_path, fp_post_path):
    detail = {"fp_pre": os.path.basename(fp_pre_path), "fp_post": os.path.basename(fp_post_path)}
    try:
        pre = load_json(fp_pre_path, "fp_pre")
        post = load_json(fp_post_path, "fp_post")
    except InputError as exc:
        detail["reason"] = str(exc)
        return False, detail
    if not isinstance(pre, dict) or not isinstance(post, dict):
        detail["reason"] = "지문 파일 형식 불량"
        return False, detail
    diff = [k for k in FP_KEYS if k not in pre or k not in post or pre.get(k) != post.get(k)]
    detail["diff_keys"] = diff
    no_profiles = [k for k in ("F2", "F8")
                   if not (isinstance(pre.get(k), dict) and isinstance(pre[k].get("profiles"), dict)
                           and len(pre[k]["profiles"]) >= 1)]
    detail["profiles_missing"] = no_profiles
    ok = not diff and not no_profiles
    if not ok:
        detail["reason"] = "판정 지문 불일치 또는 profiles 누락"
    return ok, detail


# ---------------------------------------------------------------- J3
def cap_static(state, item_status, basis):
    """STATIC_ONLY·NOT_OBSERVABLE 등 실측이 아닌 입력은 CLEAR 로 치지 않는다."""
    if state == "CLEAR" and item_status != "MEASURED":
        return "UNDETERMINED", basis + " / 입력 상태 %s 라 CLEAR 불가" % item_status
    return state, basis


def val(audit, key):
    entry = (audit.get("items") or {}).get(key)
    value = entry.get("value") if isinstance(entry, dict) else None
    return value if isinstance(value, dict) else {}


def j3_in(audit, name):
    """측정 도구 최상위 j3_inputs 값(채택 계약 필드가 없을 때만 쓰는 보조 입력)."""
    ji = audit.get("j3_inputs")
    return ji.get(name) if isinstance(ji, dict) else None


def token_state(tok, clear, trig, label):
    """보조 입력 토큰을 상태로 바꾼다. 문자열만으로는 CLEAR 를 내지 않는다(TRIGGERED·UNDETERMINED 만).

    j3_inputs 는 측정 도구 계약상 참고용이라, 구조화 필드 없이 문자열 하나로 B2g·B5 게이트를 열면 안 된다.
    """
    t = str(tok).upper() if tok is not None else None
    if t in clear:
        return "UNDETERMINED", "%s=%s(j3_inputs 문자열만으로는 CLEAR 불가 — 구조화 필드 필요)" % (label, tok)
    if t in trig:
        return "TRIGGERED", "%s=%s(j3_inputs)" % (label, tok)
    return "UNDETERMINED", "%s=%r(j3_inputs, 결론 없음)" % (label, tok)


def j3_cond_2a(audit, items):
    hooks = val(audit, "2").get("unwrapped_hooks")
    tok = j3_in(audit, "lib_relative_bypass")
    if tok is None:
        tok = val(audit, "2").get("lib_relative_bypass")
    if not isinstance(hooks, list) and tok is not None:
        state, basis = token_state(tok, ("FALSE",), ("TRUE",), "lib_relative_bypass")
    elif not isinstance(hooks, list):
        state, basis = "UNDETERMINED", "unwrapped_hooks 없음"
    else:
        flags = [h.get("reads_lib_relative") if isinstance(h, dict) else "unknown" for h in hooks]
        n_true = sum(1 for f in flags if f is True)
        n_unk = sum(1 for f in flags if f is not True and f is not False)
        if n_true:
            state = "TRIGGERED"
        elif n_unk:
            state = "UNDETERMINED"
        else:
            state = "CLEAR"
        basis = "미경유 hook %d개 중 lib 상대 읽기 true %d·unknown %d" % (len(flags), n_true, n_unk)
    return cap_static(state, items["2"]["status"], basis)


def j3_cond_2b(audit, items):
    le = val(audit, "2").get("layout_exec")
    tok = j3_in(audit, "wrapper_realpath_exec")
    if tok is None and isinstance(le, dict):
        tok = le.get("wrapper_realpath_exec")
    if not (isinstance(le, dict) and "ran" in le) and tok is not None:
        state, basis = token_state(tok, ("OK",), ("FAIL",), "wrapper_realpath_exec")
    elif not isinstance(le, dict) or le.get("ran") is not True:
        state, basis = "UNDETERMINED", "래퍼 실경로 실행 시험 미실행"
    elif not isinstance(le.get("runs"), dict):
        # all_ok 폴백은 두지 않는다 — 래퍼 run 결과가 없으면 래퍼 실행 근거가 아니다
        state, basis = "UNDETERMINED", "layout_exec.runs 없음(래퍼 run 결과 없음)"
    elif not isinstance(le["runs"].get("wrapper"), dict):
        # runs 가 있는데 래퍼 표본이 없으면 다른 run 이 다 성공해도(all_ok) 래퍼 실행 근거가 아니다
        state, basis = "UNDETERMINED", "래퍼 표본 없음(runs 에 wrapper 없음)"
    else:
        # 조건은 '래퍼 실경로 실행 불가' 다 — 다른 run(미경유 hook 등) 실패와 섞지 않고 래퍼 run 만 본다
        w = le["runs"]["wrapper"]
        if w.get("not_observable"):
            state, basis = "UNDETERMINED", "래퍼 run 관찰 불가(%s)" % str(w.get("not_observable"))[:120]
        elif w.get("lib_missing") is True:
            # rc=0 이어도 lib 를 못 찾았으면 실경로 실행 실패 증상이다(측정 도구도 FAIL 로 본다)
            state, basis = "TRIGGERED", "래퍼 run lib 미발견(rc=%r)" % (w.get("rc"),)
        elif (w.get("rc") == 0 and not w.get("timed_out") and w.get("via_current") is not False
              and w.get("lib_missing") is False):
            state, basis = "CLEAR", "current 경유 래퍼 run rc=0"
        elif isinstance(w.get("rc"), int) and w.get("rc") != 0:
            state, basis = "TRIGGERED", "current 경유 래퍼 run rc=%s" % w.get("rc")
        else:
            state, basis = "UNDETERMINED", "래퍼 run 결과 불명(rc=%r, timed_out=%r)" % (w.get("rc"), w.get("timed_out"))
    return cap_static(state, items["2"]["status"], basis)


def j3_cond_3(audit, items):
    v = val(audit, "3")
    tok = j3_in(audit, "ensure_link")
    if tok is None:
        tok = v.get("verdict")
    if v.get("injection_ok") is not True:
        state, basis = "UNDETERMINED", "ensure_link 함수 경계 추출·주입 실패 또는 미확인"
    elif "modifiable" not in v and tok is not None:
        state, basis = token_state(tok, ("MODIFIABLE",), ("NOT_MODIFIABLE",), "ensure_link")
    elif v.get("modifiable") is True:
        state, basis = "CLEAR", "소스 판독 결론 수정 가능"
    elif v.get("modifiable") is False:
        state, basis = "TRIGGERED", "소스 판독 결론 수정 불가(링크 대상 고정)"
    else:
        state, basis = "UNDETERMINED", "소스 판독 결론 없음(modifiable=%r)" % (v.get("modifiable"),)
    return cap_static(state, items["3"]["status"], basis)


IDIOM_SCOPES = ("unwrapped_exec",)


def j3_cond_4_scoped(audit, items, crit, scope):
    """criteria.idiom_scope 가 있을 때 조건 ④ 를 항목 4 value.scoped 집계로 판정한다(D-012·ADR-091).

    모수를 래퍼 미경유 실행 경로로 한정한 risky_count 만 문턱과 비교한다. 456 재현 정의는 쓰지 않는다.
    구조화 정수 필드로만 CLEAR·TRIGGERED 가 되고, 부재·비정수·범위 불일치는 UNDETERMINED 다.
    """
    thr = crit["idiom_threshold"]
    if scope not in IDIOM_SCOPES:
        state, basis = "UNDETERMINED", "criteria.idiom_scope=%r 는 지원 범위(%s) 밖" % (scope, "·".join(IDIOM_SCOPES))
        return cap_static(state, items["4"]["status"], basis)
    sc = val(audit, "4").get("scoped")
    rc = sc.get("risky_count") if isinstance(sc, dict) else None
    if not isinstance(sc, dict):
        state, basis = "UNDETERMINED", "항목 4 value.scoped 없음(idiom_scope=%s)" % scope
    elif sc.get("scope") != scope:
        state, basis = "UNDETERMINED", "scoped.scope=%r 가 criteria.idiom_scope=%s 와 다름" % (sc.get("scope"), scope)
    elif not isinstance(rc, int) or isinstance(rc, bool) or rc < 0:
        state, basis = "UNDETERMINED", "scoped.risky_count 비정수 또는 음수(%r)" % (rc,)
    else:
        state = "TRIGGERED" if rc > thr else "CLEAR"
        basis = "문턱 %s, scoped(%s) risky_count %d" % (thr, scope, rc)
    return cap_static(state, items["4"]["status"], basis)


def j3_cond_4(audit, items, crit):
    if "idiom_scope" in crit:
        # 선택 키 — 키가 없으면 아래 기존 판정을 그대로 쓴다(하위 호환)
        return j3_cond_4_scoped(audit, items, crit, crit["idiom_scope"])
    thr = crit["idiom_threshold"]
    d456 = (audit.get("defs") or {}).get("456")
    m456 = d456.get("match") if isinstance(d456, dict) else None
    variants = val(audit, "4").get("variants")
    if not isinstance(variants, dict):
        # 보조 입력은 항목 4 value.risky_files(150 정의 부분집합 변형별 수)만 쓴다.
        # j3_inputs(참고용)만으로는 CLEAR 근거가 되지 않으므로 idiom_variants 는 읽지 않는다.
        variants = val(audit, "4").get("risky_files")
    idef = j3_in(audit, "idiom_def")
    if m456 == "DEF_MATCH" and idef is not None and idef != "DEF_MATCH":
        m456 = idef
    if m456 != "DEF_MATCH":
        state, basis = "DEFINITION_MISMATCH", "456 재현 %s(DEF_MATCH 아님)" % (m456,)
    elif not isinstance(variants, dict) or not variants or not all(
            isinstance(n, (int, float)) and not isinstance(n, bool) for n in variants.values()):
        state, basis = "UNDETERMINED", "150 정의 변형별 수 없음"
    else:
        over = sorted(k for k, n in variants.items() if n > thr)
        under = sorted(k for k, n in variants.items() if n <= thr)
        if over and under:
            state = "DEFINITION_MISMATCH"
        elif over:
            state = "TRIGGERED"
        else:
            state = "CLEAR"
        basis = "문턱 %s, 변형별 %s" % (thr, json.dumps(variants, ensure_ascii=False, sort_keys=True))
    return cap_static(state, items["4"]["status"], basis)


def j3_cond_7(audit, items):
    ms = val(audit, "7").get("merge_sim")
    tok = j3_in(audit, "sync_personal_keys")
    if tok is None:
        ss = val(audit, "7").get("sync_sim")
        tok = ss.get("verdict") if isinstance(ss, dict) else None
    if not isinstance(ms, dict) and tok is not None:
        state, basis = token_state(tok, ("OK",), ("FAIL",), "sync_personal_keys")
    elif not isinstance(ms, dict) or ms.get("ran") is not True:
        state, basis = "UNDETERMINED", "settings 병합 모의 미실행"
    elif ms.get("personal_keys_preserved") is True:
        state, basis = "CLEAR", "병합 모의에서 개인 키 보존 확인"
    elif ms.get("personal_keys_preserved") is False:
        state, basis = "TRIGGERED", "병합 모의에서 개인 키 유실"
    else:
        state, basis = "UNDETERMINED", "personal_keys_preserved 값 불량"
    return cap_static(state, items["7"]["status"], basis)


def judge_j3(audit, items, crit):
    conds = [
        ("2a_unwrapped_hook_lib_relative", j3_cond_2a(audit, items)),
        ("2b_wrapper_realpath_exec", j3_cond_2b(audit, items)),
        ("3_ensure_link_unmodifiable", j3_cond_3(audit, items)),
        ("4_idiom_over_threshold", j3_cond_4(audit, items, crit)),
        ("7_merge_personal_keys", j3_cond_7(audit, items)),
    ]
    reasons = [{"cond": c, "state": s, "basis": b} for c, (s, b) in conds]
    states = [r["state"] for r in reasons]
    for v in ("TRIGGERED", "DEFINITION_MISMATCH", "UNDETERMINED"):
        if v in states:
            return v, reasons
    return "CLEAR", reasons


# ---------------------------------------------------------------- 본체
def default_j3_out(out):
    base = os.path.basename(out)
    name = base.replace("b0_verdict", "j3", 1) if "b0_verdict" in base else "j3_" + base
    return os.path.join(os.path.dirname(out), name)


def default_fp(audit_path):
    folder = os.path.dirname(os.path.abspath(audit_path))
    stem = os.path.splitext(os.path.basename(audit_path))[0]
    suffix = stem[len("audit_all"):] if stem.startswith("audit_all") else ""
    post = os.path.join(folder, "fp_post%s.json" % suffix)
    if not os.path.isfile(post):
        post = os.path.join(folder, "fp_post.json")
    return os.path.join(folder, "fp_pre.json"), post


def judge(audit, crit, fp_pre, fp_post):
    if not isinstance(audit, dict) or not isinstance(audit.get("items"), dict):
        raise InputError("audit 에 items 사전 없음")
    if not isinstance(crit, dict) or not all(k in crit for k in CRITERIA_REQUIRED):
        raise InputError("criteria 필수 키(%s) 없음" % "·".join(CRITERIA_REQUIRED))
    failures = []

    # 격리 등급 — ~/.claude 나 프로필 폴더를 못 막았으면 L0_FALLBACK 으로 내린다
    tier_rep = audit.get("isolation_tier")
    iso_in = audit.get("iso") if isinstance(audit.get("iso"), dict) else {}
    iso = {}
    for k in ISO_KEYS:
        v = iso_in.get(k)
        if v not in ISO_VALUES:
            failures.append("iso.%s 값 불량(%r) → NOT_BLOCKED 로 간주" % (k, v))
            v = "NOT_BLOCKED"
        iso[k] = v
    tier = tier_rep if tier_rep in TIERS else "L0_FALLBACK"
    if tier_rep not in TIERS:
        failures.append("isolation_tier 없음 또는 불량(%r)" % (tier_rep,))
    if "NOT_BLOCKED" in (iso["claude_ro"], iso["tmpcc_ro"]) and tier != "L0_FALLBACK":
        failures.append("claude_ro·tmpcc_ro 미차단인데 %s 보고 → L0_FALLBACK 으로 강등" % tier)
        tier = "L0_FALLBACK"

    allowed_no = set(str(x) for x in crit.get("allowed_not_observable") or [])
    allowed_doc = set(str(x) for x in crit.get("allowed_doc_cited") or [])

    items = {}
    for key in ITEM_KEYS:
        entry = audit["items"].get(key)
        e = entry if isinstance(entry, dict) else {}
        out = {"evidence_cmd": e.get("evidence_cmd"), "raw_sha": e.get("raw_sha"), "level": e.get("level")}
        if key == "10":
            st, why, parts = judge_item10(entry, crit, tier)
            out["parts"] = parts
        else:
            st, why = judge_entry(key, entry, crit, tier)
        if key == "8":
            out["loop_window"] = loop_window_note(entry, crit)
        out["status"], out["reason"] = st, why
        items[key] = out
        if st == "UNDETERMINED":
            failures.append("항목 %s UNDETERMINED(%s)" % (key, why))
        elif st == "NOT_OBSERVABLE":
            if key == "10":
                p = out.get("parts") or {}
                if not ("10_resume" in allowed_no and p.get("10_resume") == "NOT_OBSERVABLE"
                        and p.get("10_static") in ("MEASURED", "STATIC_ONLY")):
                    failures.append("항목 10 NOT_OBSERVABLE 이 허용 범위(10_resume 만) 밖")
            elif key not in allowed_no:
                failures.append("항목 %s NOT_OBSERVABLE 은 허용 목록 밖" % key)
        elif st == "DOC_CITED" and key not in allowed_doc:
            failures.append("항목 %s DOC_CITED 는 허용 목록 밖" % key)

    extra_in = audit.get("extra") if isinstance(audit.get("extra"), dict) else {}
    extra = {}
    for key in EXTRA_KEYS:
        entry = extra_in.get(key)
        e = entry if isinstance(entry, dict) else {}
        st, why = judge_entry(key, entry, crit, tier)
        extra[key] = {"status": st, "reason": why, "evidence_cmd": e.get("evidence_cmd"), "raw_sha": e.get("raw_sha")}
        if st == "UNDETERMINED":
            failures.append("extra.%s UNDETERMINED(%s)" % (key, why))
        elif st in ("NOT_OBSERVABLE", "DOC_CITED"):
            failures.append("extra.%s %s 은 허용 목록 밖" % (key, st))

    live_ok, live_detail = judge_live(fp_pre, fp_post)
    if not live_ok:
        failures.append("live 무영향 지문 불일치(%s)" % live_detail.get("reason", ""))
    if not audit.get("collected_at"):
        failures.append("collected_at 없음")

    verdict_j3, reasons = judge_j3(audit, items, crit)
    b0 = {
        "b0_pass": not failures,
        "failures": failures,
        "isolation_tier": tier,
        "isolation_tier_reported": tier_rep,
        "iso": iso,
        "items": items,
        "extra": extra,
        "live_unchanged": live_ok,
        "live_detail": live_detail,
        "defs": audit.get("defs"),
        "collected_at": audit.get("collected_at"),
        "judged_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }
    j3 = {"verdict": verdict_j3, "reasons": reasons, "isolation_tier": tier,
          "note": "J3 는 B0 합격과 별개다. CLEAR 만 B2g·B5 착수를 허용한다."}
    return b0, j3


def main(argv=None):
    ap = argparse.ArgumentParser(description="하네스 정본 전환 B0 판정 도구")
    ap.add_argument("--audit", required=True)
    ap.add_argument("--criteria", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--j3-out")
    ap.add_argument("--fp-pre")
    ap.add_argument("--fp-post")
    args = ap.parse_args(argv)
    try:
        audit = load_json(args.audit, "audit")
        crit = load_json(args.criteria, "criteria")
        dpre, dpost = default_fp(args.audit)
        b0, j3 = judge(audit, crit, args.fp_pre or dpre, args.fp_post or dpost)
        b0["audit_sha"] = sha256_file(args.audit)
        b0["criteria_sha"] = sha256_file(args.criteria)
        j3["audit_sha"] = b0["audit_sha"]
        j3_out = args.j3_out or default_j3_out(args.out)
        write_json(args.out, b0)
        write_json(j3_out, j3)
    except InputError as exc:
        print(json.dumps({"rc": 2, "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps({"rc": 0 if b0["b0_pass"] else 1, "b0_pass": b0["b0_pass"],
                      "j3": j3["verdict"], "failures": len(b0["failures"])}, ensure_ascii=False))
    return 0 if b0["b0_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
