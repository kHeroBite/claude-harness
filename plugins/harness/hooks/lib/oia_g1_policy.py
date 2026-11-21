# G1 정합 축 최초 진입 판정과 턴 중 1회 유예 판정을 담은 순수 함수 모듈(부수 효과 없음, 파일 쓰기 없음)
"""G1(oia_ingress_g1.py)·재판정 도구(oia_g1_replay.py)·goal 판정 스크립트가 같은 함수를 쓴다.

- load_policy(routes_path) -> {continuation_skills:set, query_subagent_types:set, active_states:set}
  oia_routes.json 의 g1_policy·active_states 를 읽는다. 파일·키 부재·오류면 두 집합은 빈 set(새 통과 경로가 모두 꺼지는 보수 쪽),
  active_states 는 표 값이 없으면 기본 {PLAN,DEV,TEST,DONE,FINISH}.
- grace_eligible(midturn_val, required_val) -> bool
  둘 다 문자열이고 앞뒤 공백을 지운 값이 비어 있지 않고 같을 때만 True(구 게이트 INTAUG3-MIDTURN 과 같은 조건).
- judge_first(cat, skill, cands, state, tool_input, sid, policy) -> (verdict 'pass'|'flag', reason)
  skill: entry_first | queue_continue | not_candidate
  agent: spawn_candidate | query_subagent | pipeline_spawn | agent_not_candidate
"""
import json
import re

DEFAULT_ACTIVE = frozenset({"PLAN", "DEV", "TEST", "DONE", "FINISH"})
ROLE_RX = re.compile(r"(oplan_review|oplan|odev|otest|odone|obuild)(-[A-Za-z0-9]+)*")
UUID_LINE_RX = re.compile(r"^[ \t]*PIPELINE_UUID=([0-9a-f-]{36})[ \t]*$", re.M)
SID_RX = re.compile(r"[0-9a-f-]{36}")
SUBTYPE_RX = re.compile(r"[A-Za-z0-9_-]+")


def _empty():
    return {"continuation_skills": set(), "query_subagent_types": set(), "active_states": set(DEFAULT_ACTIVE)}


def load_policy(routes_path):
    pol = _empty()
    try:
        with open(routes_path, encoding="utf-8") as f:
            r = json.load(f)
    except Exception:
        return pol
    if not isinstance(r, dict):
        return pol
    act = r.get("active_states")
    if isinstance(act, list) and act and all(isinstance(x, str) and x for x in act):
        pol["active_states"] = set(act)
    g = r.get("g1_policy")
    if not isinstance(g, dict):
        return pol
    cs = g.get("continuation_skills")
    if isinstance(cs, list):
        pol["continuation_skills"] = {x for x in cs if isinstance(x, str) and SUBTYPE_RX.fullmatch(x)}
    qs = g.get("query_subagent_types")
    if isinstance(qs, list):
        pol["query_subagent_types"] = {x for x in qs if isinstance(x, str) and SUBTYPE_RX.fullmatch(x)}
    return pol


def grace_eligible(midturn_val, required_val):
    if not isinstance(midturn_val, str) or not isinstance(required_val, str):
        return False
    a, b = midturn_val.strip(), required_val.strip()
    return bool(a) and a == b


def _tok(name):
    name = (name or "").lstrip("/")
    return name[len("harness:"):] if name.startswith("harness:") else name


def _own_uuid(prompt, sid):
    """prompt 의 PIPELINE_UUID= 줄(줄 전체 일치)이 1개 이상이고 모두 sid 와 같을 때만 True."""
    if not isinstance(prompt, str) or not isinstance(sid, str) or not SID_RX.fullmatch(sid):
        return False
    vals = UUID_LINE_RX.findall(prompt)
    return bool(vals) and all(v == sid for v in vals)


def _role(name):
    return isinstance(name, str) and ROLE_RX.fullmatch(name) is not None


def judge_first(cat, skill, cands, state, tool_input, sid, policy):
    cands = [str(c) for c in (cands or [])]
    pol = policy if isinstance(policy, dict) else _empty()
    ti = tool_input if isinstance(tool_input, dict) else {}
    st = state.strip() if isinstance(state, str) else ""
    active = bool(st) and st in (pol.get("active_states") or set())
    queued = "queue" in cands
    if cat == "skill":
        tok = _tok(skill)
        if tok and tok in cands:
            return "pass", "entry_first"
        if queued and active and tok in (pol.get("continuation_skills") or set()):
            return "pass", "queue_continue"
        return "flag", "not_candidate"
    if cat == "agent":
        if any(c.startswith("spawn:") for c in cands):
            return "pass", "spawn_candidate"
        stype = ti.get("subagent_type")
        if isinstance(stype, str) and stype in (pol.get("query_subagent_types") or set()):
            return "pass", "query_subagent"
        if queued and active and _own_uuid(ti.get("prompt"), sid) and _role(ti.get("name")):
            return "pass", "pipeline_spawn"
        return "flag", "agent_not_candidate"
    return "flag", "unknown_cat"
