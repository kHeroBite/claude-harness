# 자기 세션 G1 would_block 기록을 새 정책 모듈(oia_g1_policy)로 다시 판정해 정지 전·엄격·완화 비교용 G1 로그를 만드는 읽기 전용 재판정 도구
"""oia_g1_replay.py — 읽기 전용. 자기 세션 기록(logs/oia_ingress_gate.jsonl·oia_proof_*.json·ingress/oia_env_*.json·자기 UUID 트랜스크립트)만 읽는다.
구 게이트 기록(logs/old_gate_block.log)은 판정 근거로 읽지 않는다(순환 방지 — compare 단계에서만 쓴다).
쓰기는 --out(재판정 G1 로그)·--summary-out(요약) 으로 지정한 경로뿐이다. 세션 파일은 고치지 않는다. 다른 세션 파일은 읽지 않는다.

사용: python3 -B oia_g1_replay.py --session-dir D [--transcript F] [--mode strict|relaxed] [--out F|-] [--summary-out F] [--routes F] [--selftest]
  --out 기본 '-' (재판정 로그 JSONL 을 stdout, 요약 JSON 은 stderr). --out 이 파일이면 요약이 stdout.
  strict : 판정불가(턴 진행·호출 시점 상태)를 모두 flag(통과 아님)로 둔다.
  relaxed: 판정불가에 대리값을 쓴다 — 상태는 후보에 queue 가 있으면 활성, 턴은 진행 중으로 본다. 둘 다 상한(낙관)이다.
rc: 0 정상 / 3 읽기 실패 / 64 사용법·세션 밖 입력 거부
"""
import bisect
import datetime
import glob
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.normpath(os.path.join(HERE, "..", "hooks", "lib"))
sys.path.insert(0, LIB)
import oia_g1_policy as P  # noqa: E402

UUID_RX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
ENTRY_SKILLS = {"ok", "oto", "o1", "o2", "o3", "o4", "o5", "okdeep", "okconsult", "okdebate", "oresume"}
MUTATOR_RX = re.compile(r"state_write|state_transition|status_add|state_machine|>\s*\S*/state\b|_reset_idle")
NOTE_UPPER = "relaxed 대리값(상태: queue⇒활성, 턴: 판정불가⇒진행 중)은 상한(낙관)이다."


def _epoch(s):
    if s is None or s == "":
        return None
    if isinstance(s, (int, float)):
        return float(s)
    s = str(s).strip().replace("Z", "+00:00")
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    try:
        d = datetime.datetime.fromisoformat(s)
    except Exception:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d.timestamp()


def _jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.strip()
                if ln:
                    try:
                        out.append(json.loads(ln))
                    except Exception:
                        pass
    except OSError:
        pass
    return out


def _input_t(input_id, env_ts=None):
    m = re.match(r"(\d{15,17})-", str(input_id or ""))
    if m:
        v = int(m.group(1)) / 1e6
        if 1e9 < v < 4e9:
            return v
    return _epoch(env_ts)


def _tok(name):
    name = (name or "").lstrip("/")
    return name[len("harness:"):] if name.startswith("harness:") else name


class Transcript:
    """자기 UUID 트랜스크립트 메인 체인(isSidechain 거짓)만 본다."""

    def __init__(self, path):
        self.ok = False
        self.rows = []          # (ts, msg_id, stop_reason, [tool_use ids])
        self.uses = {}          # tool_use_id -> (ts, name, input)
        self.msg_uses = {}      # msg_id -> [tool_use ids]
        self.results = {}       # tool_use_id -> ts
        self.prompts = []       # 사용자 프롬프트 행 시각
        self.turn_ends = []     # end_turn 행 시각
        if not path or not os.path.isfile(path):
            return
        rows = _jsonl(path)
        self.ok = bool(rows)
        for o in rows:
            if not isinstance(o, dict) or o.get("isSidechain"):
                continue
            t = _epoch(o.get("timestamp"))
            msg = o.get("message")
            if t is None or not isinstance(msg, dict):
                continue
            ty = o.get("type")
            cont = msg.get("content")
            if ty == "assistant":
                mid = msg.get("id")
                ids = []
                if isinstance(cont, list):
                    for c in cont:
                        if isinstance(c, dict) and c.get("type") == "tool_use":
                            ids.append(c.get("id"))
                            self.uses.setdefault(c.get("id"), (t, c.get("name"), c.get("input") if isinstance(c.get("input"), dict) else {}))
                            self.msg_uses.setdefault(mid, [])
                            if c.get("id") not in self.msg_uses[mid]:
                                self.msg_uses[mid].append(c.get("id"))
                self.rows.append((t, mid, msg.get("stop_reason"), ids))
                if msg.get("stop_reason") in ("end_turn", "stop_sequence"):
                    self.turn_ends.append(t)
            elif ty == "user":
                is_res = False
                if isinstance(cont, list):
                    for c in cont:
                        if isinstance(c, dict) and c.get("type") == "tool_result":
                            is_res = True
                            self.results.setdefault(c.get("tool_use_id"), t)
                if not is_res:
                    self.prompts.append(t)
        self.rows.sort(key=lambda r: r[0])
        self.row_ts = [r[0] for r in self.rows]
        self.prompts.sort()
        self.turn_ends.sort()

    def turn_state(self, T):
        """('progress'|'ended'|'undet', 근거). 규칙 (a) 결과 미도착=진행 중, (b) end_turn=종료, (c) 그 밖=판정불가."""
        if not self.ok or T is None or not self.rows:
            return "undet", "no_transcript_or_T"
        i = bisect.bisect_left(self.row_ts, T) - 1
        if i < 0:
            return "undet", "no_prior_assistant"
        ts, mid, stop, _ = self.rows[i]
        ids = self.msg_uses.get(mid) or []
        if stop == "tool_use" or ids:
            pend = [u for u in ids if self.results.get(u) is None or self.results[u] >= T]
            if pend or (stop == "tool_use" and not ids):
                return "progress", "tool_result_pending"
            return "undet", "results_before_T_no_end_turn"
        if stop in ("end_turn", "stop_sequence"):
            k = bisect.bisect_right(self.prompts, ts)
            if k < len(self.prompts) and self.prompts[k] < T:
                return "undet", "prompt_between"
            return "ended", "end_turn"
        return "undet", "stop_reason_" + str(stop)


def build_state_table(tr, envs, sid_dir_envs=None):
    """상태 시점표. 점: (time, value, src). 변이: 값을 못 읽는 상태 변경 호출 시각."""
    pts = []
    for e in envs:
        T = _input_t(e.get("input_id"), e.get("ts"))
        st = e.get("state")
        if T is not None and isinstance(st, str) and st.strip():
            pts.append((T, st.strip().split()[0].upper(), "env"))
    muts = []
    if tr.ok:
        for tid, (t, name, inp) in tr.uses.items():
            if name == "mcp__oio__session_state" and inp.get("key") == "state" and isinstance(inp.get("value"), str) and inp["value"].strip():
                pts.append((t, inp["value"].strip().split()[0].upper(), "session_state"))
            elif name in ("mcp__oio__bash_exec", "Bash") and MUTATOR_RX.search(str(inp.get("command") or inp.get("cmd") or "")):
                muts.append(t)
        ents = []
        for tid, (t, name, inp) in tr.uses.items():
            if name == "Skill":
                tk = _tok(str(inp.get("skill") or ""))
                if tk in ENTRY_SKILLS:
                    ents.append((t, "entry"))
                elif tk == "ofinish":
                    ends = [x for x in tr.turn_ends if x >= t]
                    if ends:
                        pts.append((ends[0], "IDLE", "ofinish"))
        pts.sort(key=lambda p: p[0])
        for t, _ in sorted(ents):
            prev = [p for p in pts if p[0] <= t]
            if not prev or prev[-1][1] == "IDLE":
                pts.append((t, "PLAN", "entry_skill"))
                pts.sort(key=lambda p: p[0])
    pts.sort(key=lambda p: p[0])
    muts.sort()
    return pts, muts


def resolve_state(pts, muts, t):
    """(값|None, 근거). 마지막 점 이후 t 까지 값 못 읽는 상태 변경이 끼면 판정불가."""
    if t is None:
        return None, "no_time"
    times = [p[0] for p in pts]
    i = bisect.bisect_right(times, t) - 1
    if i < 0:
        return None, "no_point"
    p = pts[i]
    j = bisect.bisect_right(muts, p[0])
    if j < len(muts) and muts[j] <= t:
        return None, "unreadable_mutator_after_" + p[2]
    return p[1], p[2]


def replay(sd, transcript, mode, routes, sid):
    """재판정. 반환: (새 줄 목록, 요약). logs/old_gate_block.log 는 읽지 않는다."""
    logs = os.path.join(sd, "logs")
    L = _jsonl(os.path.join(logs, "oia_ingress_gate.jsonl"))
    pol = P.load_policy(routes)
    envs = []
    for p in glob.glob(os.path.join(sd, "ingress", "oia_env_*.json")):
        try:
            envs.append(json.load(open(p, encoding="utf-8")))
        except Exception:
            pass
    env_by = {str(e.get("input_id")): e for e in envs}
    cands_of = {}
    for p in glob.glob(os.path.join(sd, "oia_proof_*.json")):
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        iid = str(d.get("input_id") or "")
        c = d.get("entry_candidates")
        if iid and isinstance(c, list):
            cands_of.setdefault(iid, [])
            for x in c:
                if x not in cands_of[iid]:
                    cands_of[iid].append(str(x))
    tr = Transcript(transcript)
    pts, muts = build_state_table(tr, envs)
    strict = mode == "strict"
    chain = {}
    S = {"mode": mode, "lines": len(L), "policy_loaded": bool(pol["continuation_skills"] or pol["query_subagent_types"]),
         "restored_state_n": 0, "undet_state_n": 0, "restored_turn_n": 0, "undet_turn_n": 0, "undet_input_n": 0,
         "grace_granted": 0, "grace_refused": 0, "grace_undet_granted": 0, "converted": {}, "aux_named": {},
         "note": NOTE_UPPER, "transcript_ok": tr.ok}
    out = []
    for e in L:
        o = dict(e)
        iid = str(e.get("input_id") or "")
        o["_orig"] = {"decision": e.get("decision"), "reason": e.get("reason"), "axis": e.get("axis")}
        if not iid or e.get("decision") != "would_block" and not (e.get("cat") == "skill" and e.get("decision") == "pass"):
            out.append(o)
            continue
        c = chain.setdefault(iid, {"used": False, "warned": False, "np_seen": False})
        if e.get("cat") == "skill" and e.get("decision") == "pass":
            if "entry_first" in str(e.get("reason") or ""):
                c["used"] = True
            out.append(o)
            continue
        rs = str(e.get("reason") or "")
        extra = [x for x in rs.split(";")[1:] if x]
        tline = _epoch(e.get("ts"))
        if e.get("axis") == "entry" and rs.split(";")[0] == "no_proof":
            if c["np_seen"]:
                out.append(o)
                continue
            c["np_seen"] = True
            T = _input_t(iid, (env_by.get(iid) or {}).get("ts"))
            v, why = tr.turn_state(T)
            grant = False
            if v == "progress":
                S["restored_turn_n"] += 1
                grant = True
            elif v == "ended":
                S["restored_turn_n"] += 1
            else:
                S["undet_turn_n"] += 1
                if not strict:
                    grant = True
                    S["grace_undet_granted"] += 1
            if grant:
                o["decision"], o["axis"], o["reason"] = "pass", None, "no_proof;midturn_grace"
                S["grace_granted"] += 1
            else:
                S["grace_refused"] += 1
            o["replay"] = {"turn": v, "why": why}
            out.append(o)
            continue
        if e.get("axis") == "consistency" and e.get("cat") in ("skill", "agent"):
            if c["used"]:
                o["decision"], o["axis"] = "pass", None
                o["reason"] = "proof_oia;" + ("chain_warned" if c["warned"] else "chain")
                S["converted"][o["reason"]] = S["converted"].get(o["reason"], 0) + 1
                out.append(o)
                continue
            cands = cands_of.get(iid, [])
            rec_state = e.get("state") if isinstance(e.get("state"), str) and e.get("state") else None
            if rec_state:
                st, src = rec_state.split()[0].upper(), "rec"
            else:
                st, src = resolve_state(pts, muts, tline)
            if st is None:
                S["undet_state_n"] += 1
                st_use = "PLAN" if (not strict and "queue" in cands) else ""
            else:
                S["restored_state_n"] += 1
                st_use = st
            tu = tr.uses.get(e.get("tool_use_id"))
            ti = tu[2] if tu else {}
            if e.get("cat") == "agent" and not tu:
                S["undet_input_n"] += 1
            verdict, why = P.judge_first(e["cat"], e.get("skill") or "", cands, st_use, ti, sid, pol)
            if verdict == "flag" and e["cat"] == "agent" and ti and "queue" in cands and st_use in pol["active_states"] \
                    and P._own_uuid(ti.get("prompt"), sid) and not P._role(ti.get("name")):
                nm = str(ti.get("name") or "(name 없음)")
                S["aux_named"][nm] = S["aux_named"].get(nm, 0) + 1
            o["replay"] = {"state": st, "state_src": src, "state_used": st_use, "cands": cands}
            if verdict == "pass":
                o["decision"], o["axis"] = "pass", None
                o["reason"] = "proof_oia;" + why
                S["converted"][why] = S["converted"].get(why, 0) + 1
                if e["cat"] == "skill":
                    c["used"] = True
            else:
                o["reason"] = ";".join([why] + extra)
                c["used"] = True
                c["warned"] = True
        out.append(o)
    S.update(summarize(L, out))
    return out, S


def summarize(before, after):
    def cnt(rows):
        wb = [r for r in rows if r.get("decision") == "would_block"]
        d = {}
        for r in wb:
            k = "%s|%s|%s" % (r.get("cat"), r.get("axis"), str(r.get("reason")).split(";")[0])
            d[k] = d.get(k, 0) + 1
        return {"would_block": len(wb), "by_reason": d}
    return {"before": cnt(before), "after": cnt(after)}


def write_log(path, rows):
    txt = "".join(json.dumps({k: v for k, v in r.items() if k != "_orig"}, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
    if path == "-":
        sys.stdout.write(txt)
    else:
        with open(path, "w", encoding="utf-8") as f:
            f.write(txt)


def _find_transcript(uuid, cfg=None):
    for c_ in [x for x in (cfg, os.environ.get("CLAUDE_CONFIG_DIR"), os.path.expanduser("~/.claude")) if x]:
        c = glob.glob(os.path.join(c_, "projects", "*", uuid + ".jsonl"))  # 자기 UUID 이름만
        if c:
            return c[0]
    return None


def main(argv):
    if "--selftest" in argv:
        return _selftest()
    a = {"--session-dir": None, "--transcript": None, "--mode": "strict", "--out": "-", "--summary-out": None, "--routes": None, "--uuid": None}
    i = 0
    while i < len(argv):
        if argv[i] in a and i + 1 < len(argv):
            a[argv[i]] = argv[i + 1]
            i += 2
        else:
            print(json.dumps({"error": "usage", "arg": argv[i]}), file=sys.stderr)
            return 64
    if a["--mode"] not in ("strict", "relaxed"):
        print(json.dumps({"error": "usage", "arg": "--mode"}), file=sys.stderr)
        return 64
    uuid = a["--uuid"] or os.environ.get("PIPELINE_UUID")
    sd = a["--session-dir"]
    if not sd:
        if not uuid:
            print(json.dumps({"error": "uuid 없음"}), file=sys.stderr)
            return 64
        cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
        sd = os.path.join(cfg, "session-env", uuid)
    sd = os.path.normpath(sd)
    base = os.path.basename(sd)
    sid = base if UUID_RX.fullmatch(base) else (uuid or "")
    if not os.path.isdir(sd):
        print(json.dumps({"error": "세션 폴더 없음", "session_dir": sd}, ensure_ascii=False), file=sys.stderr)
        return 3
    tp = a["--transcript"]
    if not tp and UUID_RX.fullmatch(sid or ""):
        t_cfg = os.path.dirname(os.path.dirname(sd)) if os.path.basename(os.path.dirname(sd)) == "session-env" else None
        tp = _find_transcript(sid, t_cfg)
    if tp and os.path.basename(tp) != sid + ".jsonl":
        print(json.dumps({"error": "다른 세션 트랜스크립트 거부", "transcript": os.path.basename(tp)}, ensure_ascii=False), file=sys.stderr)
        return 64
    routes = a["--routes"] or os.path.join(LIB, "oia_routes.json")
    rows, S = replay(sd, tp, a["--mode"], routes, sid)
    S["session_dir"] = sd
    if a["--out"] != "-" and os.path.realpath(a["--out"]).startswith(os.path.realpath(sd) + os.sep + "logs"):
        print(json.dumps({"error": "세션 logs 덮어쓰기 거부"}), file=sys.stderr)
        return 64
    write_log(a["--out"], rows)
    s = json.dumps(S, ensure_ascii=False, indent=1, sort_keys=True)
    if a["--summary-out"]:
        with open(a["--summary-out"], "w", encoding="utf-8") as f:
            f.write(s + "\n")
    print(s, file=sys.stderr if a["--out"] == "-" else sys.stdout)
    return 0


def _selftest():
    sid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    td = tempfile.mkdtemp(prefix="g1replay_")
    sd = os.path.join(td, "session-env", sid)
    os.makedirs(os.path.join(sd, "logs"))
    os.makedirs(os.path.join(sd, "ingress"))
    base = 1795000000.0
    iso = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    iid = lambda k: "%d-%d" % (int((base + k * 1000) * 1e6), 1000 + k)
    rows, gl, n = [], [], [0]

    def env(k, state):
        json.dump({"input_id": iid(k), "ts": iso(base + k * 1000), "kind": "real", "state": state}, open(os.path.join(sd, "ingress", "oia_env_%s.json" % iid(k)), "w"))

    def proof(k, cands):
        json.dump({"input_id": iid(k), "entry_candidates": cands}, open(os.path.join(sd, "oia_proof_%s.json" % iid(k)), "w"))

    def asst(t, mid, blocks, stop="tool_use"):
        rows.append({"type": "assistant", "timestamp": iso(t), "isSidechain": False,
                     "message": {"id": mid, "stop_reason": stop, "content": blocks}})

    def result(t, tid):
        rows.append({"type": "user", "timestamp": iso(t), "isSidechain": False,
                     "message": {"content": [{"type": "tool_result", "tool_use_id": tid}]}})

    def use(tid, name, inp):
        return {"type": "tool_use", "id": tid, "name": name, "input": inp}

    def g1(k, off, cat, axis, reason, tool, skill=None, tid=None):
        n[0] += 1
        tid = tid or "toolu_%03d" % n[0]
        gl.append({"cat": cat, "axis": axis, "decision": "would_block", "gate": "G1", "input_id": iid(k), "mode": "warn",
                   "reason": reason, "skill": skill, "tool": tool, "tool_use_id": tid, "ts": iso(base + k * 1000 + off)})
        return tid

    own = "PIPELINE_UUID=" + sid
    # k=1 IDLE 진짜 위반 + 연쇄: 첫 줄만 would_block, 나머지 chain_warned
    env(1, "IDLE"); proof(1, ["direct", "o3"])
    t1 = g1(1, 5, "agent", "consistency", "agent_not_candidate", "Agent")
    t2 = g1(1, 6, "skill", "consistency", "not_candidate", "Skill", "ok")
    t3 = g1(1, 7, "agent", "consistency", "agent_not_candidate", "Agent")
    for tid in (t1, t3):
        asst(base + 1005, "m" + tid, [use(tid, "Agent", {"subagent_type": "general-purpose", "name": "x", "prompt": "do"})])
    # k=2 PLAN queue + 자기 UUID + 역할 이름 → pipeline_spawn, 보조 팀원 이름은 flag + 따로 집계
    env(2, "PLAN"); proof(2, ["oto", "queue"])
    t4 = g1(2, 5, "agent", "consistency", "agent_not_candidate", "Agent")
    asst(base + 2005, "m4", [use(t4, "Agent", {"subagent_type": "general-purpose", "name": "odev-3", "prompt": own + "\nbody"})])
    env(3, "PLAN"); proof(3, ["oto", "queue"])
    t5 = g1(3, 5, "agent", "consistency", "agent_not_candidate", "Agent")
    asst(base + 3005, "m5", [use(t5, "Agent", {"subagent_type": "general-purpose", "name": "odebug-1", "prompt": own})])
    # k=4 web-fetch 조회
    env(4, "IDLE"); proof(4, ["direct"])
    t6 = g1(4, 5, "agent", "consistency", "agent_not_candidate", "Agent")
    asst(base + 4005, "m6", [use(t6, "Agent", {"subagent_type": "web-fetch", "prompt": "u"})])
    # k=5 턴 진행 중(도구 결과 미도착) → 유예 1회
    asst(base + 4990, "m7", [use("toolu_run5", "mcp__oio__bash_exec", {"command": "sleep 1"})])
    result(base + 5100, "toolu_run5")
    env(5, "IDLE")
    g1(5, 5, "exec", "entry", "no_proof", "mcp__oio__bash_exec")
    g1(5, 6, "exec", "entry", "no_proof", "mcp__oio__bash_exec")
    # k=6 턴 종료(end_turn)
    asst(base + 5990, "m8", [{"type": "text", "text": "done"}], "end_turn")
    env(6, "IDLE")
    g1(6, 5, "exec", "entry", "no_proof", "mcp__oio__bash_exec")
    # k=7 판정불가(트랜스크립트에 직전 assistant 없음처럼 — 결과가 T 이전에 모두 도착, end_turn 아님)
    asst(base + 6980, "m9", [use("toolu_x7", "mcp__oio__file_read", {"file_path": "/x"})])
    result(base + 6990, "toolu_x7")
    env(7, "IDLE")
    g1(7, 5, "exec", "entry", "no_proof", "mcp__oio__bash_exec")
    # k=8 session_state 호출로 상태 복원: 봉투 IDLE 인데 PLAN 으로 바뀐 뒤 queue 입력의 spawn
    env(8, "IDLE"); proof(8, ["direct", "queue"])
    asst(base + 8002, "m10", [use("toolu_ss", "mcp__oio__session_state", {"key": "state", "value": "PLAN " + sid})])
    t8 = g1(8, 5, "agent", "consistency", "agent_not_candidate", "Agent")
    asst(base + 8004, "m11", [use(t8, "Agent", {"name": "otest-2", "prompt": own})])
    # k=9 값 못 읽는 상태 변경 bash → 상태 판정불가(엄격 flag, 완화는 queue⇒활성 대리)
    env(9, "IDLE"); proof(9, ["direct", "queue"])
    asst(base + 9002, "m12", [use("toolu_mu", "mcp__oio__bash_exec", {"command": "bash -c 'state_transition x PLAN'"})])
    t9 = g1(9, 5, "agent", "consistency", "agent_not_candidate", "Agent")
    asst(base + 9004, "m13", [use(t9, "Agent", {"name": "odone-1", "prompt": own})])
    open(os.path.join(sd, "logs", "oia_ingress_gate.jsonl"), "w").write("".join(json.dumps(g, ensure_ascii=False) + "\n" for g in gl))
    tp = os.path.join(td, sid + ".jsonl")
    open(tp, "w").write("".join(json.dumps(r) + "\n" for r in rows))
    routes = os.path.join(td, "routes.json")
    json.dump({"active_states": ["PLAN", "DEV", "TEST", "DONE", "FINISH"],
               "g1_policy": {"continuation_skills": ["ok_pipeline"], "query_subagent_types": ["web-fetch"]}}, open(routes, "w"))
    res = {}
    for m in ("strict", "relaxed"):
        res[m] = replay(sd, tp, m, routes, sid)
    ok = []
    chk = lambda name, c: ok.append((name, bool(c)))

    def dec(m, tid):
        return [r for r in res[m][0] if r["tool_use_id"] == tid][0]

    def decs(m, k):
        return [r["decision"] for r in res[m][0] if r["input_id"] == iid(k)]

    chk("cascade 제거: IDLE 위반 3줄 → would_block 1·pass 2(chain_warned)", decs("strict", 1) == ["would_block", "pass", "pass"] and dec("strict", t3)["reason"].endswith("chain_warned"))
    chk("진짜 위반 유지: IDLE 첫 위반은 agent_not_candidate/not_candidate 로 남음", dec("strict", t1)["reason"] == "agent_not_candidate")
    chk("queue 통과: PLAN·queue·자기 UUID·역할 이름 → pipeline_spawn", dec("strict", t4)["decision"] == "pass" and dec("strict", t4)["reason"].endswith("pipeline_spawn"))
    chk("보조 팀원 이름(odebug-1)은 flag 유지 + 따로 집계(RR-2)", dec("strict", t5)["decision"] == "would_block" and res["strict"][1]["aux_named"] == {"odebug-1": 1})
    chk("조회 하위 에이전트 web-fetch → query_subagent", dec("strict", t6)["decision"] == "pass" and dec("strict", t6)["reason"].endswith("query_subagent"))
    chk("유예 1회: 턴 진행 중 입력의 첫 no_proof 만 통과, 둘째는 would_block", decs("strict", 5) == ["pass", "would_block"])
    chk("턴 종료(end_turn) 입력은 유예 없음(엄격·완화 동일)", decs("strict", 6) == ["would_block"] and decs("relaxed", 6) == ["would_block"])
    chk("턴 판정불가: 엄격은 flag, 완화는 통과이고 undet_turn_n 에 센다", decs("strict", 7) == ["would_block"] and decs("relaxed", 7) == ["pass"] and res["strict"][1]["undet_turn_n"] == 1)
    chk("상태 복원: session_state 전이(PLAN) 뒤 queue 입력 spawn → 통과", dec("strict", t8)["decision"] == "pass" and dec("strict", t8)["replay"]["state_src"] == "session_state")
    chk("상태 판정불가: 값을 못 읽는 상태 변경 bash 뒤 — 엄격 flag·완화 통과(상한), undet_state_n 집계", dec("strict", t9)["decision"] == "would_block" and dec("relaxed", t9)["decision"] == "pass" and res["strict"][1]["undet_state_n"] >= 1)
    # 구 게이트 로그를 바꿔도 결과가 같다(순환 없음)
    a1 = json.dumps(res["strict"][0], sort_keys=True)
    open(os.path.join(sd, "logs", "old_gate_block.log"), "w").write("2026-11-12T00:00:00+0900 gate=F-INTAUG-3 kind=pend tool=Bash tool_use_id=%s input_id=%s skill=-\n" % (t1, iid(1)))
    a2 = json.dumps(replay(sd, tp, "strict", routes, sid)[0], sort_keys=True)
    open(os.path.join(sd, "logs", "old_gate_block.log"), "w").write("")
    a3 = json.dumps(replay(sd, tp, "strict", routes, sid)[0], sort_keys=True)
    chk("구 게이트 로그(old_gate_block.log)를 바꿔도 결과 동일", a1 == a2 == a3)
    # 정책 표 키가 없으면 새 통과 경로가 꺼진다(보수)
    empty = os.path.join(td, "empty.json")
    json.dump({}, open(empty, "w"))
    r0, s0 = replay(sd, tp, "strict", empty, sid)
    chk("정책 표 g1_policy 없으면 pipeline_spawn·query_subagent 통과가 꺼진다", s0["policy_loaded"] is False and [r for r in r0 if r["tool_use_id"] == t6][0]["decision"] == "would_block")
    # CLI: 세션 논리 격리 — 다른 UUID 트랜스크립트 이름 거부
    other = os.path.join(td, "11111111-2222-4333-8444-555555555555.jsonl")
    open(other, "w").write("")
    import io, contextlib
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        rc = main(["--session-dir", sd, "--transcript", other, "--out", os.path.join(td, "o.jsonl")])
    chk("다른 세션 트랜스크립트는 rc 64 로 거부", rc == 64)
    # 쓰기: --out 만 생성, 세션 파일 무변경
    before = {p: os.stat(p).st_mtime_ns for p in glob.glob(os.path.join(sd, "**", "*"), recursive=True) if os.path.isfile(p)}
    outp = os.path.join(td, "o.jsonl")
    with contextlib.redirect_stdout(io.StringIO()):
        rc2 = main(["--session-dir", sd, "--transcript", tp, "--mode", "relaxed", "--out", outp])
    after = {p: os.stat(p).st_mtime_ns for p in glob.glob(os.path.join(sd, "**", "*"), recursive=True) if os.path.isfile(p)}
    chk("--out 만 쓰고 세션 파일은 무변경, 재판정 로그 줄 수 = 원 줄 수", rc2 == 0 and before == after and len(_jsonl(outp)) == len(gl))
    bad = [nm for nm, c in ok if not c]
    for nm, c in ok:
        print(("PASS " if c else "FAIL ") + nm)
    print("PASS n=%d" % len(ok) if not bad else "FAIL %s" % bad)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
