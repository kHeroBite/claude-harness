# oia 입력 봉투로 라우팅 후보 집합을 결정적으로 계산하는 순수 엔진(stdout 만, 파일 쓰기 0) — 계획서 §3-2, B3 그림자 운전
"""oia_route — 결정적 route 엔진 (conv_179443793643 B3-T2).

역할
  UPS 가 쓴 입력 봉투(ingress/oia_env_<input_id>.json)와 oia_routes.json 표로 **후보 집합**을 낸다.
  자유 문장의 의도·tier·A/B/C 판정은 LLM(oia 스킬) 몫이다. 이 엔진은 후보와 근거만 낸다.
  모든 하위 명령은 stdout 만 쓰고 세션 파일·로그를 쓰지 않는다(불변식 I2). 판정 영향 0(그림자 운전).

슬래시 3갈래(oia_slash_decision §0)
  exempt = oia 미호출, expand = 대상 고정 확장만, full = 후보 판정 + X1 오인 판정.

CLI (rc: 0 성공 / 1 selftest·check-lanes 불일치 / 3 route 실패 / 64 사용법)
  route --env <봉투.json> | route --stdin
  classify --text '<원문>' [--state S] [--classification C] [--status X] [--auto 0|1]
  sha | lanes | check-lanes [--tsv <경로>] | --selftest
  공통: --routes <경로>
"""
import difflib
import hashlib
import json
import os
import re
import sys
import time

_LIB = os.path.dirname(os.path.abspath(__file__))
ROUTES_PATH = os.path.join(_LIB, "oia_routes.json")
LANES_PATH = os.path.join(_LIB, "oia_slash_lanes.tsv")
LANES_HEADER = "# oia_slash_lanes v1 routes_sha="
ARG_KINDS = ("none", "param", "freetext", "pipeline", "bypass", "self")
CATEGORIES = ("pipeline", "delegate", "util", "recovery", "internal", "bypass", "self")
SPECIAL = ("direct", "queue", "sendmessage", "spawn:oi-fix", "spawn:oi-qa")
ALLOWED_PREFIX = "harness"

# 슬래시 머리: /[접두사:]이름 뒤에 공백·끝이 와야 슬래시다(/home/... 경로는 슬래시가 아님). fullmatch 로 쓴다.
_SLASH_RX = re.compile(r"/(?:(?P<pfx>[A-Za-z0-9_-]+):)?(?P<name>[A-Za-z0-9_-]+)(?:(?P<sep>\s)(?P<rest>.*))?", re.S)
_ID_RX = re.compile(r"[0-9]+-[0-9]+")


class RouteError(Exception):
    pass


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def routes_sha(path=None):
    return hashlib.sha256(_read_bytes(path or ROUTES_PATH)).hexdigest()


def load_routes(path=None):
    data = json.loads(_read_bytes(path or ROUTES_PATH).decode("utf-8"))
    errs = validate_routes(data)
    if errs:
        raise RouteError("routes 스키마 오류: " + "; ".join(errs[:5]))
    return data


def validate_routes(r):
    """표 스키마 검사. 오류 문자열 목록(빈 목록 = 정상)."""
    e = []
    if not isinstance(r, dict) or r.get("schema") != 1:
        return ["schema!=1"]
    if not isinstance(r.get("skeleton"), bool):
        e.append("skeleton 이 bool 이 아님")
    for k in ("builtin", "never_auto", "active_states", "freetext_rules"):
        if not isinstance(r.get(k), list):
            e.append(k + " 목록 없음")
    sc = r.get("state_candidates")
    if not isinstance(sc, dict) or "IDLE" not in sc or "OTHER" not in sc:
        e.append("state_candidates 에 IDLE·OTHER 필요")
    sk = r.get("skills")
    if not isinstance(sk, dict) or not sk:
        return e + ["skills 없음"]
    known = set(sk) | set(SPECIAL)
    for n, s in sk.items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", n):
            e.append("이름 형식 " + n)
        ak = s.get("arg_kind")
        if ak not in ARG_KINDS:
            e.append("%s arg_kind=%r" % (n, ak))
        if s.get("category") not in CATEGORIES:
            e.append("%s category=%r" % (n, s.get("category")))
        if not isinstance(s.get("auto_candidate"), bool):
            e.append("%s auto_candidate 없음" % n)
        g = s.get("param_grammar")
        if ak == "param":
            if not isinstance(g, list) or not g:
                e.append("%s param_grammar 없음" % n)
            else:
                for p in g:
                    if not isinstance(p, str) or "\\d" in p or "(?" in p or "\t" in p:
                        e.append("%s 문법 ERE 비호환 %r" % (n, p))
                        continue
                    try:
                        re.compile(p)
                    except re.error as x:
                        e.append("%s 문법 컴파일 %s" % (n, x))
        elif g is not None:
            e.append("%s param 아닌데 param_grammar" % n)
        if "tier" in s and not re.fullmatch(r"o[1-5]", str(s["tier"])):
            e.append("%s tier=%r" % (n, s["tier"]))
    for st, cands in (sc or {}).items():
        for c in cands:
            if c not in known:
                e.append("state_candidates.%s 미등록 후보 %s" % (st, c))
    for rule in r.get("freetext_rules") or []:
        try:
            re.compile(rule["pattern"], re.I)
        except (KeyError, re.error, TypeError) as x:
            e.append("rule %s 패턴 %s" % (rule.get("id"), x))
            continue
        for c in rule.get("candidates", []):
            if c not in known:
                e.append("rule %s 미등록 후보 %s" % (rule.get("id"), c))
            elif c in (r.get("never_auto") or []):
                e.append("rule %s 자동 금지 후보 %s" % (rule.get("id"), c))
    for a, b in (r.get("direct_map") or {}).items():
        if a not in sk or b not in sk:
            e.append("direct_map %s→%s 미등록" % (a, b))
    for b in r.get("builtin") or []:
        if b in sk:
            e.append("builtin 과 skills 중복 " + b)
    # [ACTIVE-RULE-EXC] 활성 중에도 규칙 후보로 더할 한정 예외 목록. 등록·자동 후보 스킬만, never_auto 금지.
    arc = r.get("active_rule_candidates", [])
    if not isinstance(arc, list):
        e.append("active_rule_candidates 목록 아님")
    else:
        for c in arc:
            s2 = sk.get(c)
            if s2 is None:
                e.append("active_rule_candidates 미등록 후보 %s" % c)
            elif c in (r.get("never_auto") or []):
                e.append("active_rule_candidates 자동 금지 후보 %s" % c)
            elif not s2.get("auto_candidate"):
                e.append("active_rule_candidates 자동 후보 아님 %s" % c)
    # [G1-POLICY] G1 정합 축 정상 진행 인정 목록(선택 키). 이어 하기 스킬은 등록 스킬만, 조회 하위 에이전트 종류는 이름 형식만.
    gp = r.get("g1_policy")
    if gp is not None:
        if not isinstance(gp, dict):
            e.append("g1_policy dict 아님")
        else:
            cs = gp.get("continuation_skills", [])
            if not isinstance(cs, list) or not all(isinstance(x, str) for x in cs):
                e.append("g1_policy.continuation_skills 문자열 목록 아님")
            else:
                for c in cs:
                    if c not in sk:
                        e.append("g1_policy.continuation_skills 미등록 스킬 %s" % c)
            qs = gp.get("query_subagent_types", [])
            if not isinstance(qs, list) or not all(isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9_-]+", x) for x in qs):
                e.append("g1_policy.query_subagent_types 형식 오류")
    # [IDLE-AGENT-MAP] 파이프라인 밖 자유 문장의 에이전트 위임 후보를 다른 후보로 바꾸는 표(선택 키). states 는 state_candidates 키의 문자열 목록,
    #   map 의 키·값은 skills 또는 SPECIAL 에 등록돼야 하고 never_auto 가 아니어야 하며 값은 auto_candidate 여야 한다.
    iam = r.get("idle_agent_map")
    if iam is not None:
        if not isinstance(iam, dict):
            e.append("idle_agent_map dict 아님")
        else:
            ist = iam.get("states")
            if not isinstance(ist, list) or not all(isinstance(x, str) and x in (sc or {}) for x in ist):
                e.append("idle_agent_map.states 가 state_candidates 키 안의 문자열 목록이 아님")
            imp = iam.get("map")
            if not isinstance(imp, dict):
                e.append("idle_agent_map.map dict 아님")
            else:
                na = set(r.get("never_auto") or [])
                for a, b in imp.items():
                    if a not in known or b not in known:
                        e.append("idle_agent_map %s→%s 미등록" % (a, b))
                    if a in na or b in na:
                        e.append("idle_agent_map %s→%s 자동 금지 후보" % (a, b))
                    elif b in sk and not sk[b].get("auto_candidate"):
                        e.append("idle_agent_map %s→%s 값이 자동 후보 아님" % (a, b))
    return e


def _norm_args(s):
    return " ".join((s or "").split())


def parse_slash(text):
    """원문 → (slash_name | None, has_args, args_text). harness: 는 벗기고 다른 접두사는 '접두사:이름' 으로 둔다."""
    t = (text or "").strip()
    m = _SLASH_RX.fullmatch(t)
    if not m:
        return None, False, ""
    pfx, name = m.group("pfx"), m.group("name")
    slash = name if (not pfx or pfx == ALLOWED_PREFIX) else "%s:%s" % (pfx, name)
    args = _norm_args(m.group("rest"))
    return slash, bool(args), args


def _state_key(state, routes):
    s = (state or "").strip().upper()
    if s in ("", "IDLE"):
        return "IDLE"
    sc = routes["state_candidates"]
    return s if s in sc else "OTHER"


def _rule_hits(text, routes):
    hits, ids = [], []
    for rule in routes["freetext_rules"]:
        if re.search(rule["pattern"], text or "", re.I):
            ids.append(rule["id"])
            hits.extend(rule["candidates"])
    return hits, ids


def _idle_map(hits, routes, sk_key):
    """[IDLE-AGENT-MAP] 파이프라인 밖(idle_agent_map.states) 자유 문장 규칙 후보 중 위임 스킬을 ok 등으로 바꾼다. 바뀐 {원래: 대체} 를 돌려준다.
    메인이 파이프라인 밖에서 에이전트를 띄우는 길은 F-IDLE-SPAWN(full_task_team_guard)이 막으므로 후보에서도 뺀다."""
    iam = routes.get("idle_agent_map")
    if not isinstance(iam, dict) or sk_key not in (iam.get("states") or []):
        return {}
    m = iam.get("map") or {}
    return {c: m[c] for c in hits if c in m}


def _active_extra(hits, routes, auto_ok):
    """[ACTIVE-RULE-EXC] 파이프라인 활성 중 규칙 후보는 더하지 않는 것이 기본 설계다(활성 중 입력은 A/B/C 처리 후보로만 다룬다).
    예외는 active_rule_candidates 에 적힌 스킬뿐이다. oshutdown 은 OS·PC 종료 직전 작업 저장이라 주로 작업 도중에 필요해 넣었다.
    규칙 일치 + 자동 후보 허용 + 예외 목록 포함을 모두 만족하는 후보만 돌려준다."""
    allow = set(routes.get("active_rule_candidates") or [])
    return [c for c in hits if c in allow and auto_ok(c)]


def _grammar_ok(skill, args):
    return any(re.fullmatch(p, args) for p in skill.get("param_grammar") or [])


def _lane_for(name, has_args, args, routes, active):
    """슬래시 이름 → (lane, arg_kind, 근거). 표에 없으면 arg_kind=None."""
    if name in routes["builtin"]:
        return "exempt", None, "Claude Code 내장 명령(방어적 면제)"
    sk = routes["skills"].get(name)
    if sk is None:
        if ":" in name:
            return ("expand" if has_args else "exempt"), None, "다른 플러그인 스킬(대상 고정)"
        return ("full" if has_args else "exempt"), None, "표에 없는 슬래시 이름(미존재·오타 의심)"
    ak = sk["arg_kind"]
    if not has_args:
        return "exempt", ak, "인자 없는 슬래시(P1)"
    if ak == "bypass":
        return "exempt", ak, "o시리즈 비상구(P5)"
    if ak == "pipeline":
        if active:
            return "full", ak, "파이프라인 활성 중 새 파이프라인 진입 — 대상 고정, 시점만 판정(f2)"
        return "expand", ak, "파이프라인 진입 + 자유 문장 — 대상 고정(P2)"
    if ak == "freetext":
        return "expand", ak, "자유 문장 인자 — 대상 고정(P2)"
    if ak == "param":
        if _grammar_ok(sk, args):
            return "exempt", ak, "정형 파라미터 문법 일치(P3)"
        return "full", ak, "정형 파라미터 문법 불일치 — 오인 의심(P4)"
    if ak == "none":
        return "full", ak, "인자를 받지 않는 스킬에 문장이 붙음 — 오인 신호"
    return "full", ak, "oia 자체 + 인자(d3)"


def _uniq_sorted(xs):
    return sorted(set(xs))


def _base_result(env, routes, sha):
    return {
        "schema": 1, "route_ok": True, "error": None,
        "input_id": env.get("input_id"), "gen": env.get("gen"), "kind": env.get("kind"),
        "state": env.get("state") or "", "lane": "none", "slash_name": None, "has_args": False,
        "arg_kind": None, "entry_fixed": None, "candidates": [], "x1": False, "x1_reason": None,
        "near": [], "reasons": [], "routes_sha": sha, "skeleton": bool(routes.get("skeleton")),
        "elapsed_ms": 0.0,
    }


def route(env, routes=None, routes_sha_value=None):
    """봉투 dict → 결과 dict. 파일을 쓰지 않는다."""
    t0 = time.monotonic()
    if routes is None:
        routes = load_routes()
    if routes_sha_value is None:
        routes_sha_value = routes_sha()
    if not isinstance(env, dict):
        raise RouteError("봉투가 객체가 아님")
    res = _base_result(env, routes, routes_sha_value)
    if env.get("kind") != "real":
        res["reasons"].append("kind=%s — 봉투는 real 만 판정한다" % env.get("kind"))
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 3)
        return res
    head = env.get("prompt_head") or ""
    sk_key = _state_key(env.get("state"), routes)
    active = sk_key in routes["active_states"]
    slash, has_args, args = parse_slash(head)
    if slash is None and env.get("slash_name"):
        # prompt_head 가 잘렸어도 봉투 필드를 신뢰한다(이름만, 인자 텍스트는 head 에서)
        slash, has_args = env["slash_name"], bool(env.get("has_args"))
    res["slash_name"], res["has_args"] = slash, has_args
    never = set(routes["never_auto"])

    def auto_ok(c):
        if c in SPECIAL:
            return True
        s = routes["skills"].get(c)
        return bool(s) and s.get("auto_candidate") and c not in never

    if slash is None:
        hits, ids = _rule_hits(head, routes)
        mapped = {} if active else _idle_map(hits, routes, sk_key)
        hits = [mapped.get(c, c) for c in hits]
        res["lane"] = "full"
        extra = _active_extra(hits, routes, auto_ok) if active else []
        res["candidates"] = _uniq_sorted(list(routes["state_candidates"][sk_key]) +
                                         ([c for c in hits if auto_ok(c)] if not active else extra))
        res["reasons"].append("자유 문장 — 상태 %s 기본 후보%s" % (sk_key, "(파이프라인 활성: A/B/C 처리 후보만)" if active else ""))
        if ids:
            res["reasons"].append("규칙 일치: " + ",".join(ids) + ("" if not active else " (활성 중이라 후보에 더하지 않음)"))
        if extra:
            res["reasons"].append("활성 중 예외 후보(active_rule_candidates): " + ",".join(_uniq_sorted(extra)))
        if mapped:
            res["reasons"].append("idle_agent_map 적용: " + ",".join("%s→%s" % kv for kv in sorted(mapped.items())))
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 3)
        return res

    lane, ak, why = _lane_for(slash, has_args, args, routes, active)
    res["lane"], res["arg_kind"] = lane, ak
    res["reasons"].append(why)
    known = slash in routes["skills"] or ":" in slash or slash in routes["builtin"]
    if lane == "exempt":
        pass
    elif lane == "expand":
        res["entry_fixed"] = slash
        res["candidates"] = [slash]
        if routes["skills"].get(slash, {}).get("hint_tier"):
            res["reasons"].append("hint_tier 산출 허용(/ok 만)")
        if slash in routes.get("direct_map", {}):
            res["reasons"].append("자동 라우팅이면 %s 경유가 정식 진입(슬래시 명시라 재판정 없음)" % routes["direct_map"][slash])
        if slash == "oqa":
            res["reasons"].append("oqa 수동 상주 모드 고정 — --route 로 바꾸지 않는다")
    else:  # full
        hits, ids = _rule_hits(args, routes)
        mapped = {} if active else _idle_map(hits, routes, sk_key)
        auto_hits = [mapped.get(c, c) for c in hits if auto_ok(c)]
        if ak == "self":
            res["candidates"] = _uniq_sorted(list(routes["state_candidates"][sk_key]) +
                                             (_active_extra(hits, routes, auto_ok) if active else auto_hits))
            res["reasons"].append("oia 자기 호출 — 뒤 문장을 자유 문장으로 판정")
        elif ak == "pipeline":  # f2: 활성 중 새 파이프라인
            res["entry_fixed"] = slash
            res["candidates"] = _uniq_sorted([slash, "queue"])
        elif not known:
            near = difflib.get_close_matches(slash, sorted(routes["skills"]), n=3, cutoff=0.6)
            res["near"] = near
            res["x1"] = True
            res["x1_reason"] = "표에 없는 슬래시 /%s — 근접 이름 %s" % (slash, ",".join(near) or "없음")
            res["candidates"] = _uniq_sorted(near + auto_hits + ["direct"])
        else:
            sk = routes["skills"][slash]
            change_ids = {"change", "debug", "improve"}
            if ak == "param" and sk.get("freetext_ok") and not (set(ids) & change_ids):
                res["reasons"].append("자유 텍스트 인자를 공식으로 받는 스킬 — X1 불성립")
                res["entry_fixed"] = slash
                res["candidates"] = [slash]
            else:
                res["x1"] = True
                res["x1_reason"] = "/%s 은 %s, 뒤 문장은 자유 문장(%s)" % (slash, ak, ",".join(ids) or "의도 미분류")
                res["candidates"] = _uniq_sorted([slash] + auto_hits)
                res["reasons"].append("X1 보수 해석 후보 = 명명 스킬 + 규칙 일치 후보")
    res["elapsed_ms"] = round((time.monotonic() - t0) * 1000, 3)
    return res


def render_lanes_tsv(routes, sha):
    """oia_slash_lanes.tsv 파생본. UPS 런처(batch 6)가 bash read·[[ =~ ]] 로만 읽는다."""
    rows = []
    for n in sorted(set(routes["skills"]) | set(routes["builtin"])):
        if n in routes["builtin"]:
            rows.append("%s\texempt\texempt\t-" % n)
            continue
        s = routes["skills"][n]
        ak = s["arg_kind"]
        if ak == "bypass":
            la = "exempt"
        elif ak in ("pipeline", "freetext"):
            la = "expand"
        elif ak == "param":
            la = "param"
        else:
            la = "full"
        g = "^(" + "|".join(s["param_grammar"]) + ")$" if ak == "param" else "-"
        rows.append("%s\texempt\t%s\t%s" % (n, la, g))
    return LANES_HEADER + sha + " — oia_routes.json 파생본(직접 편집 금지, oia_route.py lanes 로 생성)\n" + "\n".join(rows) + "\n"


def env_from_text(text, state="IDLE", classification="", status="", auto=False):
    slash, has_args, _ = parse_slash(text)
    return {"schema": 1, "input_id": "0-0", "gen": 0, "ts": "", "kind": "real",
            "prompt_head": (text or "")[:200], "slash_name": slash, "has_args": has_args,
            "state": state, "classification": classification, "status": status, "auto": bool(auto),
            "mid_turn": False, "resume_hint": None, "legacy_hints": [], "prompt_id": None}


# ── selftest ────────────────────────────────────────────────────────────────
_CASES = [
    # (원문, 상태, 기대 lane, 기대 후보 포함, 기대 후보 미포함, x1)
    ("/oss 3", "IDLE", "exempt", [], ["oss"], False),
    ("/oss @2", "IDLE", "exempt", [], [], False),
    ("/orole front", "IDLE", "exempt", [], [], False),
    ("/oagent --clear", "IDLE", "exempt", [], [], False),
    ("/oretro 7d", "IDLE", "exempt", [], [], False),
    ("/oss 재연결 기능 추가", "IDLE", "full", ["oss", "ok"], [], True),
    ("/orole 이거 고쳐", "IDLE", "full", ["orole", "ok"], [], True),
    ("/oUpload 지금 배포해", "IDLE", "full", ["oUpload"], [], True),
    ("/oss 이 화면 왜 깨져", "IDLE", "full", ["oss"], ["ok"], False),
    ("/ok 로그인 기능 추가", "IDLE", "expand", ["ok"], ["o3"], False),
    ("/o3 결제 화면 수정", "IDLE", "expand", ["o3"], ["ok"], False),
    ("/okdebate 구조 개편", "IDLE", "expand", ["okdebate"], [], False),
    ("/oopus 설계 검토", "IDLE", "expand", ["oopus"], [], False),
    ("/ohaiku 요약해", "IDLE", "expand", ["ohaiku"], [], False),
    ("/oqa 왜 이래?", "IDLE", "expand", ["oqa"], ["direct"], False),
    ("/okk 기능 추가", "IDLE", "full", ["ok"], [], True),
    ("/okk", "IDLE", "exempt", [], [], False),
    ("/harness:ok 기능 추가", "IDLE", "expand", ["ok"], [], False),
    ("/harness:oss 3", "IDLE", "exempt", [], [], False),
    ("/harness:ox 이거 고쳐", "IDLE", "exempt", [], [], False),
    ("/ox 이거 고쳐", "DEV", "exempt", [], [], False),
    ("/codex:rescue 원인 찾아", "IDLE", "expand", ["codex:rescue"], [], False),
    ("/model sonnet", "IDLE", "exempt", [], [], False),
    ("/compact 요약 지시", "DEV", "exempt", [], [], False),
    ("/o3 다음 작업", "DEV", "full", ["o3", "queue"], ["ok"], False),
    ("/oss 3", "DEV", "exempt", [], [], False),
    ("/oopus 이거 봐줘", "DEV", "expand", ["oopus"], [], False),
    ("/oia 이거 정리해", "IDLE", "full", ["direct", "ok", "oimprove"], [], False),
    ("/oia", "IDLE", "exempt", [], [], False),
    ("/ok", "IDLE", "exempt", [], [], False),
    ("로그인 버그 고쳐줘", "IDLE", "full", ["ok", "o3", "direct"], ["ogrill", "oqa", "odebug"], False),
    ("로그인 오류 원인을 디버깅해줘", "IDLE", "full", ["ok"], ["odebug"], False),
    ("소넷으로 분석해줘", "IDLE", "full", ["ok"], ["osonnet"], False),
    ("소넷으로 분석해줘", "EARLY_TERM", "full", ["ok"], ["osonnet"], False),
    ("소넷으로 분석해줘", "DEV", "full", ["direct", "queue"], ["osonnet"], False),
    ("/osonnet 분석해줘", "IDLE", "expand", ["osonnet"], ["ok"], False),
    ("새 프로젝트 기본 환경 구축해줘", "IDLE", "full", ["ocopy"], [], False),
    ("보안 감사 해줘", "IDLE", "full", ["ocso"], [], False),
    ("모듈 리팩토링 정리해줘", "IDLE", "full", ["oimprove"], [], False),
    ("토론으로 계획 세워줘", "IDLE", "full", ["okdebate"], ["oplan_debate"], False),
    ("심층 설계로 해줘", "IDLE", "full", ["okdeep"], ["oplan_deep"], False),
    ("완성될 때까지 반복해", "IDLE", "full", ["oroof"], [], False),
    ("이거 왜 이래?", "DEV", "full", ["direct", "sendmessage", "queue", "spawn:oi-fix", "spawn:oi-qa"], ["ok"], False),
    ("다음 거 해", "FINISH", "full", ["direct", "queue"], ["ok"], False),
    ((os.path.expanduser("~") + '/x.md 봐줘'), "IDLE", "full", ["direct"], ["home"], False),
]


def _selftest(routes_path=None, tsv_path=None):
    fails, n = [], 0
    try:
        raw = _read_bytes(routes_path or ROUTES_PATH)
        r = json.loads(raw.decode("utf-8"))
    except Exception as x:  # noqa: BLE001
        print("FAIL routes 읽기 %s" % x)
        return 1
    errs = validate_routes(r)
    n += 1
    if errs:
        fails.append("스키마: " + "; ".join(errs))
    sha = hashlib.sha256(raw).hexdigest()
    # 실존 스킬 전수 등재(AC-S2) — 저장소 skills 디렉터리 기준
    sk_dir = os.path.normpath(os.path.join(_LIB, "..", "..", "skills"))
    if os.path.isdir(sk_dir):
        n += 1
        real = sorted(d for d in os.listdir(sk_dir) if os.path.isfile(os.path.join(sk_dir, d, "SKILL.md")))
        miss = [d for d in real if d not in r.get("skills", {})]
        if miss:
            fails.append("skills 누락: " + ",".join(miss))
    if errs:
        print("FAIL " + " | ".join(fails))
        return 1
    # 전 상태 조합 × 대표 꼴(자유문장·인자없는 슬래시·인자 있는 각 arg_kind) 예외 0·결과 형식
    states = ["", "IDLE", "PLAN", "DEV", "TEST", "DONE", "FINISH", "EARLY_TERM", "WEIRD"]
    samples = ["아무 요청", "/ok", "/ok x", "/oss 3", "/oss 기능 추가", "/ocopy 경로", "/ox x", "/oia x",
               "/zzz x", "/foo:bar x", "/model x", "/oqa 질문"]
    keys = set(_base_result({}, r, sha))
    for st in states:
        for kind in ("real", "notif"):
            for s in samples:
                n += 1
                env = env_from_text(s, state=st)
                env["kind"] = kind
                try:
                    out = route(env, r, sha)
                except Exception as x:  # noqa: BLE001
                    fails.append("예외 %s/%s/%s: %s" % (st, kind, s, x))
                    continue
                if set(out) != keys:
                    fails.append("키 불일치 %s" % s)
                if out["candidates"] != sorted(set(out["candidates"])):
                    fails.append("후보 정렬 %s" % s)
                if kind != "real" and (out["lane"] != "none" or out["candidates"]):
                    fails.append("비real 판정 %s" % s)
                if set(out["candidates"]) & (set(r["never_auto"]) - {"oqa"}) and out["lane"] != "expand":
                    fails.append("자동 금지 후보 노출 %s/%s %s" % (st, s, out["candidates"]))
    for text, st, lane, inc, exc, x1 in _CASES:
        n += 1
        out = route(env_from_text(text, state=st), r, sha)
        bad = []
        if out["lane"] != lane:
            bad.append("lane=%s" % out["lane"])
        if any(c not in out["candidates"] for c in inc):
            bad.append("후보 누락 %s" % [c for c in inc if c not in out["candidates"]])
        if any(c in out["candidates"] for c in exc):
            bad.append("후보 과잉 %s" % [c for c in exc if c in out["candidates"]])
        if out["x1"] != x1:
            bad.append("x1=%s" % out["x1"])
        if bad:
            fails.append("%r@%s: %s" % (text, st, ",".join(bad)))
    # 파생 lanes 파일 drift(AC-S4)
    n += 1
    want = render_lanes_tsv(r, sha)
    tp = tsv_path or LANES_PATH
    try:
        have = _read_bytes(tp).decode("utf-8")
    except OSError:
        have = None
    if have != want:
        fails.append("lanes drift(%s) — `oia_route.py lanes` 결과로 다시 만들 것" % tp)
    # 쓰기 0(I2): route 반복 실행 전후 lib·세션 디렉터리 목록 불변은 시험 스크립트가 검사한다.
    #   여기서는 모듈이 쓰기 API 를 쓰지 않는지만 본다.
    n += 1
    src = _read_bytes(os.path.abspath(__file__)).decode("utf-8")
    banned = ("os." + "replace(", "os." + "rename(", "os." + "remove(", "os." + "unlink(", "shu" + "til.")
    if re.search(r"open\([^)]*['\"][wax]b?['\"]", src) or any(b in src for b in banned):
        fails.append("쓰기 API 존재")
    if fails:
        print("FAIL n=%d fail=%d" % (n, len(fails)))
        for f in fails:
            print("  - " + f)
        return 1
    print("PASS n=%d" % n)
    return 0


def _opt(argv, name, default=None):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
        raise SystemExit(64)
    return default


def _emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")


def _fail_result(msg, sha=None):
    r = {"schema": 1, "route_ok": False, "error": msg, "input_id": None, "gen": None, "kind": None,
         "state": "", "lane": "none", "slash_name": None, "has_args": False, "arg_kind": None,
         "entry_fixed": None, "candidates": [], "x1": False, "x1_reason": None, "near": [],
         "reasons": [], "routes_sha": sha, "skeleton": False, "elapsed_ms": 0.0}
    return r


def main(argv):
    if not argv:
        sys.stderr.write(__doc__)
        return 64
    rp = _opt(argv, "--routes")
    cmd = argv[0]
    if cmd == "--selftest":
        return _selftest(rp, _opt(argv, "--tsv"))
    try:
        sha = routes_sha(rp)
    except OSError as x:
        if cmd == "route" or cmd == "classify":
            _emit(_fail_result("routes 읽기 실패: %s" % x))
        return 3
    if cmd == "sha":
        print(sha)
        return 0
    try:
        routes = load_routes(rp)
    except (RouteError, ValueError) as x:
        if cmd in ("route", "classify"):
            _emit(_fail_result(str(x), sha))
        return 3
    if cmd == "lanes":
        sys.stdout.write(render_lanes_tsv(routes, sha))
        return 0
    if cmd == "check-lanes":
        tp = _opt(argv, "--tsv", LANES_PATH)
        try:
            have = _read_bytes(tp).decode("utf-8")
        except OSError:
            return 3
        return 0 if have == render_lanes_tsv(routes, sha) else 1
    if cmd == "route":
        try:
            if "--stdin" in argv:
                env = json.loads(sys.stdin.read())
            else:
                ep = _opt(argv, "--env")
                if not ep:
                    return 64
                env = json.loads(_read_bytes(ep).decode("utf-8"))
            if not isinstance(env, dict):
                raise RouteError("봉투가 객체가 아님")
            if env.get("input_id") is not None and not _ID_RX.fullmatch(str(env.get("input_id"))):
                raise RouteError("input_id 형식 오류")
            _emit(route(env, routes, sha))
            return 0
        except (OSError, ValueError, RouteError, TypeError, KeyError) as x:
            _emit(_fail_result("봉투 오류: %s" % x, sha))
            return 3
    if cmd == "classify":
        text = _opt(argv, "--text")
        if text is None:
            return 64
        env = env_from_text(text, state=_opt(argv, "--state", "IDLE"),
                            classification=_opt(argv, "--classification", ""),
                            status=_opt(argv, "--status", ""), auto=_opt(argv, "--auto", "0") == "1")
        _emit(route(env, routes, sha))
        return 0
    sys.stderr.write(__doc__)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
