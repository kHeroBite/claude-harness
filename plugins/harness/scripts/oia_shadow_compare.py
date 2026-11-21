# 자기 세션의 oia 신·구 판정을 tool_use_id 로 짝지어 T1~T5 와 §5-2 조건 ③ 을 집계하는 읽기 전용 비교 도구
"""oia_shadow_compare.py — 읽기 전용. 자기 세션 폴더만 읽는다(세션 격리).
쓰기는 --record-end 하나뿐이며 자기 세션(<CFG>/session-env/<PIPELINE_UUID|--uuid>)의 logs/oia_observation_end.json 만 쓴다(B5-T5).

사용: python3 -B oia_shadow_compare.py [--uuid U] [--session-dir D] [--transcript F]
        [--intended F.json] [--t1-results F.json] [--g1-log F] [--min-real 30] [--selftest]
        [--record-end [--b5b-start ISO] [--end-reason 문장] [--cond1 PASS|FAIL|UNMEASURED] [--cond2 PASS|FAIL|UNMEASURED]]
B5b 보강(계약 odev-5c_b5_contract.md v1.0a): D3 자동 분류(G1 reason 의 proof_alias_oi), ptr_mode 별 집계,
  결합 충돌(oia_bind.log BIND_CONFLICT gate=G1)·정리(oia_publish.log by=G1) 건수, T3 과차단 후보 ①②③(review_decisions).
rc: 0 충족(PASS) / 1 미해소 불일치·짝 실패·T5 위반 등 FAIL / 2 표본 부족·미측정(FAIL 아님)
    3 읽기 실패(세션 폴더 없음) / 64 사용법·자기 세션 밖 기록 거부
"""
import glob, json, os, re, sys, tempfile, datetime

LABELS = ["원문", "사용자 의도", "기술 타당성", "확장 키워드", "확장 질의", "대상", "조건", "성공기준", "컨텍스트"]
DEFAULT_INTENDED = [
    {"id": "D1", "desc": "R1·R2 순서 교착: 구 거절, 신 통과", "fixture": "tests/R1R2_deadlock"},
    {"id": "D2", "desc": "턴 중 입력 2건 앞 입력 라우팅 요구", "fixture": "tests/mid_turn_two_inputs"},
    {"id": "D3", "desc": "oqa --route 만 부른 활성 입력(차이 없음 확인용)", "fixture": "tests/oqa_route_only"},
]


def _epoch(s):
    if s is None or s == "":
        return None
    if isinstance(s, (int, float)):
        return float(s)
    try:
        return datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    out.append(json.loads(ln))
                except Exception:
                    out.append({"_bad": ln[:80]})
    except OSError:
        pass
    return out


def _pct(vals, p):
    if not vals:
        return None
    v = sorted(vals)
    k = max(0, min(len(v) - 1, int(round(0.95 * (len(v) - 1))) if p == 95 else len(v) - 1))
    return v[k]


def _has_reason(e, tok):
    """G1 로그 reason 은 ';' 로 이어 붙는다(계약 v1.0a). 토큰 단위로 본다."""
    return tok in str(e.get("reason") or "").split(";")


OIA_NAMES = ("oia", "harness:oia")
OINTAUG_NAMES = ("ointaug", "harness:ointaug")
RECOVERY_CATS = ("entry", "recovery_skill", "query", "protocol")


def b5b_extra(sd, g1_entries, envs, att):
    """B5b 보강 집계. 판정을 바꾸지 않고 따로 센다(T3 후보는 T3 status 에 섞지 않는다)."""
    logs = os.path.join(sd, "logs")
    env_state = {str(e.get("input_id")): e.get("state") for e in envs if e.get("input_id")}
    act = ("PLAN", "DEV", "TEST", "DONE")
    # 2) ptr_mode 별 판정
    by_mode = {}
    for e in g1_entries:
        m = e.get("ptr_mode") or "none"
        d = e.get("decision") or "?"
        by_mode.setdefault(m, {}).setdefault(d, 0)
        by_mode[m][d] += 1
    # 1) D3 자동 분류 건수(불일치 여부와 무관한 확인용 총계)
    d3 = [e.get("tool_use_id") for e in g1_entries if _has_reason(e, "proof_alias_oi")]
    # 3) 결합 충돌·정리
    bind_g1, bind_other = 0, 0
    try:
        for ln in open(os.path.join(logs, "oia_bind.log"), encoding="utf-8", errors="replace"):
            if "BIND_CONFLICT" in ln:
                if re.search(r"\bgate=G1\b", ln):
                    bind_g1 += 1
                else:
                    bind_other += 1
    except OSError:
        pass
    clean = {}
    try:
        for ln in open(os.path.join(logs, "oia_publish.log"), encoding="utf-8", errors="replace"):
            if "CLEANUP" in ln and re.search(r"\bby=G1\b", ln):
                a = (re.search(r"\baction=(\S+)", ln) or [None, "?"])[1]
                clean[a] = clean.get(a, 0) + 1
    except OSError:
        pass
    # 4) T3 과차단 후보 ①②③ (review_decisions)
    rej = lambda e: e.get("decision") in ("block", "would_block")
    c1 = [e for e in g1_entries if rej(e) and e.get("cat") == "agent" and _has_reason(e, "agent_not_candidate")
          and env_state.get(str(e.get("input_id"))) == "IDLE"]
    c1_sub = [e for e in c1 if att.get(e.get("tool_use_id"), {}).get("subagent_type")]
    c2_all = [e for e in g1_entries if rej(e) and e.get("cat") == "send" and e.get("axis") == "entry"]
    c2 = [e for e in c2_all if att.get(e.get("tool_use_id"), {}).get("msg_type") == "shutdown_request"]
    c2_unk = [e for e in c2_all if e.get("tool_use_id") not in att]
    # ③ 활성 입력에서 진입 Skill 이 ointaug 계열뿐(oia·oqa --route 없음)인데 증표(proof_oia)로 통과한 실행 시도
    entry_by_in = {}
    for e in g1_entries:
        if e.get("cat") == "entry" and e.get("input_id"):
            entry_by_in.setdefault(str(e["input_id"]), set()).add(str(e.get("skill") or ""))
    c3 = []
    for e in g1_entries:
        ii = str(e.get("input_id") or "")
        if e.get("decision") != "pass" or e.get("cat") in RECOVERY_CATS or env_state.get(ii) not in act:
            continue
        sk = entry_by_in.get(ii, set())
        if _has_reason(e, "proof_oia") and sk and sk <= set(OINTAUG_NAMES):
            c3.append(e)
    ids = lambda L: [x.get("tool_use_id") for x in L][:20]
    return {
        "ptr_mode": by_mode,
        "d3_auto": {"count": len(d3), "ids": d3[:20]},
        "bind_conflict": {"g1": bind_g1, "other_gate": bind_other},
        "cleanup_by_g1": {"total": sum(clean.values()), "by_action": clean},
        "t3_candidates": {
            "c1_idle_agent_no_spawn": {"count": len(c1), "subagent_typed": len(c1_sub), "ids": ids(c1)},
            "c2_shutdown_request_pre_proof": {"count": len(c2), "send_entry_rejects_no_transcript": len(c2_unk), "ids": ids(c2)},
            "c3_active_ointaug_only_pass": {"count": len(c3), "ids": ids(c3),
                                            "note": "구 체계(oi_required)보다 덜 막는 쪽 — 근거 없으면 불일치로 본다(review_decisions ③)"},
            "total": len(c1) + len(c2) + len(c3)},
    }


def record_end(sd, r, b5b_start=None, end_reason=None, cond1="UNMEASURED", cond2="UNMEASURED"):
    """관찰 종료 기록(B5-T5). sd/logs/oia_observation_end.json 하나만 원자 교체로 쓴다."""
    logs = os.path.join(sd, "logs")
    if not os.path.isdir(logs):
        return None
    c3 = r.get("cond3", {}).get("status", "UNMEASURED")
    conds = {"cond1_synthetic": cond1, "cond2_headless": cond2, "cond3_live": c3}
    f5 = "대체 성립(--prior-block=block 가능)" if all(v == "PASS" for v in conds.values()) else "불성립 — F-INTAUG-5 현행 경고 유지"
    T = {k: v.get("status") for k, v in r.get("T", {}).items()}
    now = datetime.datetime.now().astimezone()
    st = _epoch(b5b_start) if b5b_start else None
    out = {
        "kind": "oia_observation_end", "ts": now.isoformat(timespec="seconds"), "session_dir": sd,
        "b5b_start": b5b_start, "observed_hours": round((now.timestamp() - st) / 3600, 3) if st else None,
        "end_reason": end_reason or "미기재",
        "samples": r.get("denominators"), "pairing": {k: r.get("pairing", {}).get(k) for k in ("attempts", "paired", "missing_new", "duplicates", "retries")},
        "T": T, "T1_T5_all_pass": all(v == "PASS" for v in T.values()),
        "sec5_2": dict(conds, f_intaug5=f5, cond3_detail=r.get("cond3")),
        "b5b": r.get("b5b"), "verdict": r.get("verdict"),
    }
    dst = os.path.join(logs, "oia_observation_end.json")
    fd, tmp = tempfile.mkstemp(dir=logs, prefix=".oia_observation_end.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, dst)
    return dst


def parse_old_gate(path):
    """구 게이트 차단 로그(계약 B2: <ISO> gate= kind= tool= tool_use_id= input_id= skill=). 차단만 기록된다."""
    blocks, dup, nolink = {}, 0, 0
    try:
        for ln in open(path, encoding="utf-8", errors="replace"):
            m = re.search(r"tool_use_id=(\S+)", ln)
            if not m:
                continue
            tid = m.group(1)
            if tid == "-":
                nolink += 1
                continue
            if tid in blocks:
                dup += 1
            blocks[tid] = {"ts": _epoch(ln.split(" ", 1)[0]), "gate": (re.search(r"gate=(\S+)", ln) or [None, None])[1]}
    except OSError:
        pass
    return blocks, dup, nolink


def collect_transcript(path):
    """트랜스크립트에서 tool_use 시도 목록을 독립 수집한다."""
    att, res, order = {}, {}, []
    for o in _jsonl(path):
        msg = o.get("message") if isinstance(o, dict) else None
        if not isinstance(msg, dict) or not isinstance(msg.get("content"), list):
            continue
        texts = " ".join(c.get("text", "") for c in msg["content"] if isinstance(c, dict) and c.get("type") == "text")
        for c in msg["content"]:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "tool_use":
                tid = c.get("id")
                h = json.dumps(c.get("input"), sort_keys=True, ensure_ascii=False)[:300]
                inp = c.get("input") if isinstance(c.get("input"), dict) else {}
                mt = inp.get("message")
                if tid in att:
                    att[tid]["dup"] += 1
                else:
                    att[tid] = {"name": c.get("name"), "hash": h, "ts": _epoch(o.get("timestamp")),
                                "same_msg_text": texts, "dup": 0,
                                "subagent_type": inp.get("subagent_type"),
                                "msg_type": mt.get("type") if isinstance(mt, dict) else None}
                    order.append(tid)
            elif c.get("type") == "tool_result":
                res[c.get("tool_use_id")] = bool(c.get("is_error"))
    return att, res, order


def parse_old_log(path):
    """구 게이트 로그(ointaug_output_first.log 꼴: ISO KIND sig=<tool_use_id> tool=...)."""
    old = {}
    dup = 0
    try:
        for ln in open(path, encoding="utf-8", errors="replace"):
            m = re.search(r"\b(WARN|QUIET|BLOCK|PASS)\b\s+sig=(\S+)", ln)
            if not m:
                continue
            tid = m.group(2)
            if tid in old:
                dup += 1
            ts = _epoch(ln.split(" ", 1)[0])
            old[tid] = {"kind": m.group(1), "would_block": m.group(1) in ("WARN", "BLOCK"), "ts": ts,
                        "tool": (re.search(r"tool=(\S+)", ln) or [None, None])[1]}
    except OSError:
        pass
    return old, dup


def analyze(sd, transcript=None, intended=None, t1=None, g1_log=None, min_real=30, tools_root=None):
    r = {"session_dir": sd, "notes": []}
    if not os.path.isdir(sd):
        return None
    logs = os.path.join(sd, "logs")
    # ---- 신(그림자) 판정 수집: 세션 그림자 로그 + 증표 + G1 로그
    new, new_dup, bad_ids, seen_src, stale_ids = {}, 0, set(), set(), set()
    entries = [dict(e, _src="shadow") for e in _jsonl(os.path.join(logs, "oia_shadow_self.jsonl"))]
    for p in sorted(glob.glob(os.path.join(sd, "oia_proof_*.json"))):
        try:
            entries.append(dict(json.load(open(p, encoding="utf-8")), _src="proof"))
        except Exception:
            r["notes"].append("증표 파싱 실패: " + os.path.basename(p))
    g1_path = g1_log or os.path.join(logs, "oia_ingress_gate.jsonl")
    g1_entries = [dict(e, _src="g1") for e in _jsonl(g1_path)]
    for e in g1_entries:
        if isinstance(e.get("ts"), str):
            e["ts"] = _epoch(e["ts"])
        d_ = e.get("decision")
        if d_ in ("block", "would_block", "pass"):
            e["would_block"] = d_ != "pass" and e.get("axis") != "prior"
        if d_ == "error":
            e["route_ok"] = False
    entries += g1_entries
    for e in entries:
        tid = e.get("tool_use_id")
        if not tid:
            continue
        if (e.get("_src"), tid) in seen_src:
            new_dup += 1
        seen_src.add((e.get("_src"), tid))
        if e.get("mode") == "stale" and (e.get("err") or "") == "" and e.get("_src") != "g1":
            # 기록기(PostToolUse_Skill_ointaug_format.sh)는 stale 봉투면 라우팅을 계산하지 않는다(route_ok 초기값 False 그대로) → 예외가 아니다
            stale_ids.add(tid)
        elif e.get("route_ok") is False or (e.get("err") or "") != "":
            bad_ids.add(tid)
        new[tid] = e
    # ---- 구 판정
    old5, old5_dup = parse_old_log(os.path.join(logs, "ointaug_output_first.log"))  # F-INTAUG-5 경고기(조건 ③ 전용)
    oldg, oldg_dup, oldg_nolink = parse_old_gate(os.path.join(logs, "old_gate_block.log"))
    old = {t: {"kind": "BLOCK", "would_block": True, "ts": v["ts"], "tool": None} for t, v in oldg.items()}
    old_dup = oldg_dup
    # ---- 시도 목록(독립)
    att, res, order = ({}, {}, [])
    if transcript and os.path.isfile(transcript):
        att, res, order = collect_transcript(transcript)
    else:
        r["notes"].append("트랜스크립트 없음: 독립 시도 목록 미수집")
    # ---- 봉투 분모
    envs = []
    for p in glob.glob(os.path.join(sd, "ingress", "oia_env_*.json")):
        try:
            envs.append(json.load(open(p, encoding="utf-8")))
        except Exception:
            pass
    real = [e for e in envs if e.get("kind") == "real"]
    idle = [e for e in real if e.get("state") == "IDLE"]
    active = [e for e in real if e.get("state") in ("PLAN", "DEV", "TEST", "DONE")]
    ex_events = [x for x in _jsonl(os.path.join(logs, "oia_exempt_events.jsonl")) if x.get("class")]
    ex_by = {}
    for x in ex_events:
        ex_by[x["class"]] = ex_by.get(x["class"], 0) + 1
    ts_all = [e for e in (_epoch(x.get("ts")) for x in envs) if e] + \
             [x.get("ts") for x in entries if isinstance(x.get("ts"), (int, float))]
    span_h = round((max(ts_all) - min(ts_all)) / 3600, 3) if len(ts_all) >= 2 else 0.0
    r["denominators"] = {"real_envelopes": len(real), "idle": len(idle), "active": len(active),
                         "exempt_events": len(ex_events), "exempt_by_class": ex_by, "span_hours": span_h}
    # ---- 짝 집계(불일치와 별도)
    # 그림자 운전 시작(신 로그 최초 ts) 이전의 구 로그는 짝 대상이 아니다(별도 표기)
    t0 = min([n["ts"] for n in new.values() if isinstance(n.get("ts"), (int, float))] or [None]) if new else None
    pre_old = 0
    if t0:
        for t in [t for t, v in old.items() if v["ts"] is not None and v["ts"] < t0 - 5 and t not in new]:
            del old[t]; pre_old += 1
    ids_new, ids_old = set(new), set(old)
    missing_new = sorted(ids_old - ids_new)   # 구만 있고 신 누락
    missing_old = []  # 구 게이트(old_gate_block.log)는 차단만 기록한다 → 구 pass 는 로그가 없어 '구 누락'을 셀 수 없다
    retries = 0
    seen = {}
    for tid in order:
        a = att[tid]
        k = (a["name"], a["hash"])
        if k in seen and res.get(seen[k]):
            retries += 1
        seen[k] = tid
    uncovered = [t for t in order if t not in ids_new and t not in ids_old] if att else []
    r["pairing"] = {"attempts": len(order), "new_logged": len(ids_new), "old_logged": len(ids_old),
                    "paired": len(ids_new & ids_old), "missing_new": len(missing_new), "missing_old": len(missing_old),
                    "duplicates": new_dup + old_dup, "old5_repeat_sigs": old5_dup, "old_gate_unlinked_lines": oldg_nolink, "pre_shadow_old_excluded": pre_old,
                    "retries": retries, "uncovered_attempts": len(uncovered),
                    "missing_new_ids": missing_new[:20], "missing_old_ids": missing_old[:20]}
    pair_fail = len(missing_new) + len(missing_old) + r["pairing"]["duplicates"]
    # ---- 불일치 + 의도된 차이 대조
    intended = intended if intended is not None else DEFAULT_INTENDED
    ok_intended = {}
    for it in intended:
        fx = it.get("fixture", "")
        base = tools_root or os.getcwd()
        if fx and (os.path.exists(fx) or os.path.exists(os.path.join(base, fx))):
            ok_intended[it["id"]] = it
    mism, undecided, intended_hits = [], 0, []
    cls_map = {}
    for c in _jsonl(os.path.join(logs, "oia_mismatch_classes.jsonl")):  # 분류표(선택): tool_use_id·intended_diff
        if c.get("tool_use_id") and c.get("intended_diff"):
            cls_map[c["tool_use_id"]] = c["intended_diff"]
    for tid in sorted(ids_new):
        n = new[tid]
        if "would_block" not in n:
            undecided += 1
            continue
        nd = n["would_block"]
        od = tid in ids_old  # 구 게이트는 차단만 기록 → 있으면 block, 없으면 pass
        if nd != od:
            did = n.get("intended_diff") or cls_map.get(tid)
            if not did and _has_reason(n, "proof_alias_oi"):   # B5b: oqa --route 별칭 증표 → D3 자동 분류(분류표 불필요)
                intended_hits.append({"tool_use_id": tid, "id": "D3", "auto": True, "fixture_present": "D3" in ok_intended})
                continue
            if did and did in ok_intended:
                intended_hits.append({"tool_use_id": tid, "id": did})
            else:
                mism.append({"tool_use_id": tid, "new": nd, "old": od, "intended_diff": did,
                             "fixture_ok": bool(did and did in ok_intended)})
    by_reason, by_axis = {}, {}
    for m_ in mism:   # 사유별 집계: G1 reason 토큰(';' 구분)·axis 별 건수. 판정은 바꾸지 않는다
        n_ = new.get(m_["tool_use_id"], {})
        for tok in (str(n_.get("reason") or "").split(";") if n_.get("reason") else ["(reason 없음)"]):
            by_reason[tok] = by_reason.get(tok, 0) + 1
        ax = str(n_.get("axis") or "(axis 없음)")
        by_axis[ax] = by_axis.get(ax, 0) + 1
    r["mismatch"] = {"unresolved": len(mism), "intended_applied": intended_hits, "undecided_pairs": undecided,
                     "by_reason": by_reason, "by_axis": by_axis,
                     "intended_list": [{"id": i["id"], "fixture_present": i["id"] in ok_intended} for i in intended],
                     "items": mism[:20]}
    # ---- T1
    if t1 and os.path.isfile(t1):
        try:
            d = json.load(open(t1, encoding="utf-8"))
            T1 = {"status": "PASS" if d.get("fail", 1) == 0 and d.get("pass", 0) > 0 else "FAIL", "detail": d}
        except Exception:
            T1 = {"status": "UNMEASURED", "detail": "t1 결과 파싱 실패"}
    else:
        T1 = {"status": "UNMEASURED", "detail": "시험 결과 파일(--t1-results) 없음"}
    # ---- T2
    d = r["denominators"]
    short = []
    if d["real_envelopes"] < min_real: short.append("real %d<%d" % (d["real_envelopes"], min_real))
    if d["idle"] < 10: short.append("IDLE %d<10" % d["idle"])
    if d["active"] < 10: short.append("활성 %d<10" % d["active"])
    if d["exempt_events"] < 5: short.append("면제 %d<5" % d["exempt_events"])
    if d["span_hours"] < 2: short.append("기간 %.2fh<2h" % d["span_hours"])
    if mism or pair_fail:
        T2 = {"status": "FAIL", "unresolved_mismatch": len(mism), "pair_failures": pair_fail, "shortfalls": short}
    elif short:
        T2 = {"status": "INSUFFICIENT", "shortfalls": short, "unresolved_mismatch": 0, "pair_failures": 0}
    else:
        T2 = {"status": "PASS", "shortfalls": [], "unresolved_mismatch": 0, "pair_failures": 0}
    # ---- T3 과차단: 신 would_block 이면서 정상 행동(구도 안 막음·의도 차이 아님)
    wb = [t for t, n in new.items() if n.get("would_block") is True]
    over = [t for t in wb if t not in old and t not in {h["tool_use_id"] for h in intended_hits}]
    has_g1_decision = any("would_block" in n for n in new.values())
    T3 = {"status": "UNMEASURED" if not has_g1_decision else ("FAIL" if over else "PASS"),
          "would_block_events": len(wb), "overblock": len(over),
          "detail": "신 판정 would_block 필드 없음(G1 warn 로그 필요)" if not has_g1_decision else ""}
    # ---- T4 지연
    tot = [float(n["total_ms"]) for n in new.values() if isinstance(n.get("total_ms"), (int, float))]
    rt = [float(n["route_ms"]) for n in new.values() if isinstance(n.get("route_ms"), (int, float))]
    neg = len([x for x in tot + rt if x < 0])
    tot = [x for x in tot if x >= 0]; rt = [x for x in rt if x >= 0]
    p_tot, p_rt = _pct(tot, 95), _pct(rt, 95)
    t4_over = (p_rt is not None and p_rt > 300) or (p_tot is not None and p_tot > 2000)
    T4 = {"status": "FAIL" if t4_over else ("INSUFFICIENT" if min(len(tot), len(rt)) < 30 else "PASS"),
          "route_p95_ms": p_rt, "total_p95_ms": p_tot, "n_route": len(rt), "n_total": len(tot),
          "negative_excluded": neg, "launcher_p95_ms": None,
          "detail": "UPS 전체·런처 구간은 ups_timing.log 가 정본(이 도구는 그림자 로그 구간만)"}
    # ---- T5 route 예외
    bad = sorted(bad_ids)
    T5 = {"status": "FAIL" if bad else ("PASS" if new else "UNMEASURED"), "route_errors": len(bad), "n": len(new),
          "stale_skipped": len(stale_ids - bad_ids), "ids": bad[:20]}
    # ---- §5-2 조건 ③: 구 판정이 WARN 인 첫 실행 도구 호출의 같은 메시지 블록 텍스트 기록 비율
    ev5 = {t for t, v in old5.items() if v["would_block"]}
    ev5 |= {t for t, n in new.items() if n.get("axis") == "prior" and n.get("decision") == "would_block"}
    ev = [(t, None) for t in sorted(ev5)]
    withb = 0
    for t, _ in ev:
        txt = att.get(t, {}).get("same_msg_text", "")
        if all(l in txt for l in LABELS):
            withb += 1
    c3_status = "INSUFFICIENT" if len(ev) < 3 else ("PASS" if withb == len(ev) else "FAIL")
    C3 = {"status": c3_status, "events": len(ev), "with_block_same_message": withb,
          "ratio": "%d/%d" % (withb, len(ev)), "required": "3건 이상 & 전부",
          "detail": "구 경고기 WARN 사건을 트랜스크립트 같은 메시지 텍스트와 독립 대조(근사값)"}
    r["b5b"] = b5b_extra(sd, g1_entries, envs, att)
    T3["candidates_total"] = r["b5b"]["t3_candidates"]["total"]   # ①②③ 은 T3 status 와 별도 집계(B5c 전 재판정 대상)
    r["T"] = {"T1": T1, "T2": T2, "T3": T3, "T4": T4, "T5": T5}
    r["cond3"] = C3
    sts = [x["status"] for x in r["T"].values()]
    if "FAIL" in sts:
        r["verdict"], r["rc"] = "FAIL", 1
    elif all(s == "PASS" for s in sts):
        r["verdict"], r["rc"] = "PASS", 0
    else:
        r["verdict"], r["rc"] = "INSUFFICIENT", 2
    return r


def _selftest():
    td = tempfile.mkdtemp(prefix="oia_cmp_")
    sd = os.path.join(td, "sd"); os.makedirs(os.path.join(sd, "logs")); os.makedirs(os.path.join(sd, "ingress"))
    def w(p, s): open(os.path.join(sd, p), "w", encoding="utf-8").write(s)
    block = "\n".join("%s: x" % l for l in LABELS)
    tr = []
    for i, (blk) in enumerate([False, True, False]):
        tr.append(json.dumps({"timestamp": "2026-11-12T00:0%d:00Z" % i, "message": {"content": [
            {"type": "text", "text": block if blk else "hi"},
            {"type": "tool_use", "id": "toolu_%d" % i, "name": "SendMessage", "input": {"a": 1}}]}}))
    tr.append(json.dumps({"message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_0", "is_error": True}]}}))
    tr.append(json.dumps({"message": {"content": [{"type": "tool_use", "id": "toolu_9", "name": "SendMessage", "input": {"a": 1}}]}}))
    tp = os.path.join(td, "t.jsonl"); open(tp, "w").write("\n".join(tr))
    w("logs/ointaug_output_first.log",
      "2026-11-12T10:00:00+0900 WARN sig=toolu_0 tool=SendMessage missing=a\n"
      "2026-11-12T10:00:01+0900 QUIET sig=toolu_1 tool=SendMessage missing=\n"
      "2026-11-12T10:00:02+0900 WARN sig=toolu_2 tool=SendMessage missing=a\n")
    w("logs/old_gate_block.log",
      "2026-11-12T10:00:00+0900 gate=F-INTAUG-1 kind=entry tool=Bash tool_use_id=toolu_0 input_id=1-1 skill=-\n"
      "2026-11-12T10:00:03+0900 gate=F-INTAUG-1 kind=entry tool=Bash tool_use_id=toolu_old input_id=1-1 skill=-\n")
    w("logs/oia_shadow_self.jsonl",
      json.dumps({"tool_use_id": "toolu_0", "would_block": True, "route_ok": True, "route_ms": 40, "total_ms": 41, "err": ""}) + "\n" +
      json.dumps({"tool_use_id": "toolu_1", "would_block": True, "route_ok": True, "route_ms": 50, "total_ms": 51, "err": ""}) + "\n" +
      json.dumps({"tool_use_id": "toolu_2", "would_block": True, "route_ok": False, "err": "x"}) + "\n" +
      json.dumps({"tool_use_id": "toolu_2", "would_block": True, "route_ok": True}) + "\n")
    w("logs/oia_ingress_gate.jsonl",
      json.dumps({"ts": "2026-11-12T10:00:05+0900", "gate": "G1", "tool_use_id": "toolu_g", "decision": "block", "axis": "entry"}) + "\n" +
      json.dumps({"ts": "2026-11-12T10:00:06+0900", "gate": "G1", "tool_use_id": "toolu_p", "decision": "would_block", "axis": "prior"}) + "\n" +
      json.dumps({"ts": "2026-11-12T10:00:07+0900", "gate": "G1", "tool_use_id": "toolu_e", "decision": "error", "axis": None}) + "\n")
    w("logs/oia_exempt_events.jsonl", json.dumps({"ts": "2026-11-12T12:00:00+0900", "class": "notif"}) + "\n")
    w("ingress/oia_env_1-1.json", json.dumps({"kind": "real", "state": "IDLE", "ts": "2026-11-12T12:00:00+0900"}))
    w("ingress/oia_env_2-1.json", json.dumps({"kind": "real", "state": "DEV", "ts": "2026-11-12T12:30:00+0900"}))
    r = analyze(sd, tp, intended=[{"id": "D1", "fixture": tp}, {"id": "D2", "fixture": "/nonexistent/x"}])
    ok = []
    def chk(n, c): ok.append((n, bool(c)))
    chk("분모 real=2 idle=1 active=1", (r["denominators"]["real_envelopes"], r["denominators"]["idle"], r["denominators"]["active"]) == (2, 1, 1))
    chk("짝 누락(구만 있음) 1 = toolu_old", r["pairing"]["missing_new"] == 1 and r["pairing"]["missing_new_ids"] == ["toolu_old"])
    chk("중복 1(toolu_2 신 로그 2회)", r["pairing"]["duplicates"] == 1)
    chk("재시도 1(오류 뒤 같은 입력 toolu_9)", r["pairing"]["retries"] == 1)
    chk("불일치 3(toolu_1·toolu_2 신 True·구 pass, toolu_g 신 block·구 pass)", r["mismatch"]["unresolved"] == 3)
    chk("의도 목록 fixture 유무 반영", [i["fixture_present"] for i in r["mismatch"]["intended_list"]] == [True, False])
    chk("T2 FAIL(별도 집계 값 노출)", r["T"]["T2"]["status"] == "FAIL" and r["T"]["T2"]["pair_failures"] == 2)
    chk("T5 route 예외 2(toolu_2 route_ok false + G1 error)", r["T"]["T5"]["route_errors"] == 2 and r["T"]["T5"]["status"] == "FAIL")
    chk("조건③ 사건 3(구 WARN 2 + G1 prior would_block 1)·블록 동반 0", r["cond3"]["events"] == 3 and r["cond3"]["with_block_same_message"] == 0)
    chk("G1 prior would_block 은 entry 불일치에서 제외", all(i["tool_use_id"] != "toolu_p" for i in r["mismatch"]["items"]))
    chk("G1 error decision 은 T5 에 집계", "toolu_e" in " ".join(r["T"]["T5"].get("ids", [])))
    chk("T1 미측정", r["T"]["T1"]["status"] == "UNMEASURED")
    chk("verdict FAIL rc=1", r["verdict"] == "FAIL" and r["rc"] == 1)
    r2 = analyze(sd, None); chk("트랜스크립트 없어도 동작", r2 is not None and "트랜스크립트 없음" in " ".join(r2["notes"]))
    chk("없는 세션 폴더 None", analyze(os.path.join(td, "nope")) is None)
    # ---- B5b 보강 케이스(별도 세션 폴더)
    sb = os.path.join(td, "sb"); os.makedirs(os.path.join(sb, "logs")); os.makedirs(os.path.join(sb, "ingress"))
    def wb(p, s): open(os.path.join(sb, p), "w", encoding="utf-8").write(s)
    wb("ingress/oia_env_10-1.json", json.dumps({"kind": "real", "state": "IDLE", "input_id": "10-1", "ts": "2026-11-12T12:00:00+0900"}))
    wb("ingress/oia_env_20-1.json", json.dumps({"kind": "real", "state": "DEV", "input_id": "20-1", "ts": "2026-11-12T12:10:00+0900"}))
    wb("ingress/oia_env_30-1.json", json.dumps({"kind": "real", "state": "DEV", "input_id": "30-1", "ts": "2026-11-12T12:20:00+0900"}))
    G = lambda **k: json.dumps(dict({"gate": "G1", "ts": "2026-11-12T12:00:01+0900"}, **k))
    wb("logs/oia_ingress_gate.jsonl", "\n".join([
        G(tool_use_id="b_ag", tool="Agent", cat="agent", decision="would_block", axis="consistency", reason="proof_oia;agent_not_candidate", ptr_mode="ptr", input_id="10-1"),
        G(tool_use_id="b_sd", tool="SendMessage", cat="send", decision="would_block", axis="entry", reason="pending", ptr_mode="ptr", input_id="10-1"),
        G(tool_use_id="b_sd2", tool="SendMessage", cat="send", decision="would_block", axis="entry", reason="pending", ptr_mode="ptr", input_id="10-1"),
        G(tool_use_id="b_e1", tool="Skill", cat="entry", skill="ointaug", decision="pass", reason="recovery", ptr_mode="ptr", input_id="20-1"),
        G(tool_use_id="b_x1", tool="mcp__oio__bash_exec", cat="exec", decision="pass", reason="proof_oia", ptr_mode="ptr", input_id="20-1"),
        G(tool_use_id="b_e2", tool="Skill", cat="entry", skill="oqa", decision="pass", reason="recovery", ptr_mode="ptr", input_id="30-1"),
        G(tool_use_id="b_x2", tool="mcp__oio__bash_exec", cat="exec", decision="pass", reason="proof_alias_oi", ptr_mode="ptr", input_id="30-1"),
        G(tool_use_id="b_lg", tool="Bash", cat="exec", decision="would_block", axis="entry", reason="legacy_pend_ointaug", ptr_mode="legacy", input_id="L1"),
        G(tool_use_id="b_nr", tool="Bash", cat="exec", decision="pass", reason="no_requirement", ptr_mode="none", input_id=None)]) + "\n")
    wb("logs/old_gate_block.log", "2026-11-12T12:00:01+0900 gate=oi_route_guard kind=pend_oi tool=Bash tool_use_id=b_x2 input_id=30-1 skill=-\n")
    wb("logs/oia_bind.log", "2026-11-12T12:00:01+0900 BIND_CONFLICT gate=G1 tool_use_id=t old=1-1/1 new=2-1/2 skill=oia\n"
                           "2026-11-12T12:00:02+0900 BIND_CONFLICT tool_use_id=t2 old=1-1/1 new=2-1/2\n")
    wb("logs/oia_publish.log", "2026-11-12T12:00:03+0900 CLEANUP kind=updating owner_id=9-1 owner_gen=3 action=discard by=G1\n"
                              "2026-11-12T12:00:04+0900 CLEANUP kind=lockfail input_id=8-1 gen=4 action=publish_fail by=G1\n"
                              "2026-11-12T12:00:05+0900 CLEANUP kind=updating owner_id=7-1 owner_gen=2 action=complete\n")
    tb = os.path.join(td, "tb.jsonl"); open(tb, "w").write("\n".join([
        json.dumps({"message": {"content": [{"type": "tool_use", "id": "b_ag", "name": "Agent", "input": {"subagent_type": "web-fetch", "prompt": "p"}}]}}),
        json.dumps({"message": {"content": [{"type": "tool_use", "id": "b_sd", "name": "SendMessage", "input": {"to": "x", "message": {"type": "shutdown_request"}}}]}})]))
    rb = analyze(sb, tb); B = rb["b5b"]; T3c = B["t3_candidates"]
    chk("B5b D3 자동 분류: proof_alias_oi 불일치(구 차단·신 통과)는 미해소 아님", rb["mismatch"]["unresolved"] == 0 or all(i["tool_use_id"] != "b_x2" for i in rb["mismatch"]["items"]))
    chk("B5b D3 자동 분류: intended_applied 에 D3 auto", any(h.get("id") == "D3" and h.get("auto") and h["tool_use_id"] == "b_x2" for h in rb["mismatch"]["intended_applied"]))
    chk("B5b D3 총계 1", B["d3_auto"]["count"] == 1)
    chk("B5b ptr_mode 별 집계(ptr 7·legacy 1·none 1)", sum(B["ptr_mode"]["ptr"].values()) == 7 and B["ptr_mode"]["legacy"] == {"would_block": 1} and B["ptr_mode"]["none"] == {"pass": 1})
    chk("B5b 결합 충돌 gate=G1 1·다른 게이트 1 분리", B["bind_conflict"] == {"g1": 1, "other_gate": 1})
    chk("B5b 정리 by=G1 2(discard·publish_fail), by 없는 줄 제외", B["cleanup_by_g1"]["total"] == 2 and B["cleanup_by_g1"]["by_action"] == {"discard": 1, "publish_fail": 1})
    chk("B5b T3 ① IDLE spawn 후보 없는 Agent 1·subagent_type 동반 1", T3c["c1_idle_agent_no_spawn"]["count"] == 1 and T3c["c1_idle_agent_no_spawn"]["subagent_typed"] == 1)
    chk("B5b T3 ② 증표 전 shutdown_request 1(트랜스크립트 대조)·미대조 send 거절 1", T3c["c2_shutdown_request_pre_proof"]["count"] == 1 and T3c["c2_shutdown_request_pre_proof"]["send_entry_rejects_no_transcript"] == 1)
    chk("B5b T3 ③ 활성 ointaug 단독 증표 통과 1(oqa 별칭 입력은 제외)", T3c["c3_active_ointaug_only_pass"]["count"] == 1 and T3c["c3_active_ointaug_only_pass"]["ids"] == ["b_x1"])
    chk("B5b T3 후보 총계 3 이 T3 에 별도 노출", T3c["total"] == 3 and rb["T"]["T3"]["candidates_total"] == 3)
    chk("G6 사유별 집계: by_reason 에 agent_not_candidate·by_axis 에 consistency", rb["mismatch"]["by_reason"].get("agent_not_candidate", 0) >= 1 and rb["mismatch"]["by_axis"].get("consistency", 0) >= 1)
    # G6 F1: stale 봉투(err 빈값)는 T5 route 예외가 아니고 stale_skipped 로 센다. stale 인데 err 가 있으면 예외로 센다
    sc = os.path.join(td, "sc"); os.makedirs(os.path.join(sc, "logs"))
    open(os.path.join(sc, "logs", "oia_shadow_self.jsonl"), "w", encoding="utf-8").write(
        json.dumps({"tool_use_id": "s_ok", "mode": "stale", "route_ok": False, "err": "", "route_ms": None}) + "\n" +
        json.dumps({"tool_use_id": "s_err", "mode": "stale", "route_ok": False, "err": "boom"}) + "\n" +
        json.dumps({"tool_use_id": "s_bad", "mode": "ok", "route_ok": False, "err": ""}) + "\n")
    rc_ = analyze(sc, None)["T"]["T5"]
    chk("G6 stale 봉투(err 빈값)는 T5 ids 에서 빠지고 stale_skipped=1", "s_ok" not in rc_["ids"] and rc_["stale_skipped"] == 1)
    chk("G6 stale 이라도 err 있거나 mode 가 stale 아니면 route 예외로 센다", rc_["ids"] == ["s_bad", "s_err"] and rc_["route_errors"] == 2)
    # G6 F2: 트랜스크립트 자동 탐색은 설정 폴더(session-env 의 부모) 아래 projects/*/<UUID>.jsonl 의 자기 UUID 이름만
    u_ = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"; cfgd = os.path.join(td, "cfg2")
    os.makedirs(os.path.join(cfgd, "projects", "p1")); os.makedirs(os.path.join(cfgd, "session-env", u_, "logs"))
    open(os.path.join(cfgd, "projects", "p1", u_ + ".jsonl"), "w").write("")
    open(os.path.join(cfgd, "projects", "p1", "other.jsonl"), "w").write("")
    chk("G6 트랜스크립트 자동 탐색: 자기 UUID 이름만 찾고 없으면 None", _find_transcript(u_, cfgd) == os.path.join(cfgd, "projects", "p1", u_ + ".jsonl") and _find_transcript("nouuid", cfgd) is None)
    # --record-end: 자기 세션 logs 에만 원자 교체로 쓴다
    dst = record_end(sb, rb, b5b_start="2026-11-12T12:00:00+0900", end_reason="selftest", cond1="PASS", cond2="UNMEASURED")
    od = json.load(open(dst, encoding="utf-8")) if dst else {}
    chk("record-end 파일 = <sd>/logs/oia_observation_end.json·임시 파일 잔재 없음", dst == os.path.join(sb, "logs", "oia_observation_end.json") and not glob.glob(os.path.join(sb, "logs", ".oia_observation_end.*")))
    chk("record-end 필드(표본·관찰 시간·T1~T5·§5-2 ①②③·F-INTAUG-5 판정)", all(k in od for k in ("samples", "observed_hours", "T", "sec5_2")) and set(od["T"]) == {"T1", "T2", "T3", "T4", "T5"}
        and od["sec5_2"]["cond2_headless"] == "UNMEASURED" and "유지" in od["sec5_2"]["f_intaug5"])
    os.environ["PIPELINE_UUID"] = "11111111-2222-4333-8444-555555555555"; os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(td, "cfg")
    import io, contextlib
    m0 = os.stat(dst).st_mtime_ns
    with contextlib.redirect_stdout(io.StringIO()):
        rc_other = main(["--session-dir", sb, "--record-end"])
    chk("record-end 는 자기 세션 밖 --session-dir 이면 거부(rc 64)·파일 무변경", rc_other == 64 and os.stat(dst).st_mtime_ns == m0)
    with contextlib.redirect_stdout(io.StringIO()):
        rc_ro = main(["--session-dir", sb])
    chk("record-end 없으면 쓰기 0(파일 mtime 불변)", rc_ro in (0, 1, 2) and os.stat(dst).st_mtime_ns == m0)
    own = os.path.join(td, "cfg", "session-env", os.environ["PIPELINE_UUID"]); os.makedirs(os.path.join(own, "logs"))
    with contextlib.redirect_stdout(io.StringIO()):
        rc_own = main(["--record-end", "--end-reason", "selftest 자기 세션", "--cond2", "UNMEASURED"])
    chk("record-end 자기 세션(PIPELINE_UUID)이면 기록", os.path.isfile(os.path.join(own, "logs", "oia_observation_end.json")) and rc_own in (0, 1, 2))
    with contextlib.redirect_stdout(io.StringIO()):
        rc_bad = main(["--record-end", "--cond1", "MAYBE"])
    chk("record-end cond 값 검증(PASS|FAIL|UNMEASURED 외 rc 64)", rc_bad == 64)
    bad = [n for n, c in ok if not c]
    for n, c in ok: print(("PASS " if c else "FAIL ") + n)
    print("PASS n=%d" % len(ok) if not bad else "FAIL %s" % bad)
    return 0 if not bad else 1


def _find_transcript(uuid, cfg=None):
    cfgs = [x for x in (cfg, os.environ.get("CLAUDE_CONFIG_DIR"), os.path.expanduser("~/.claude")) if x]
    for c_ in cfgs:
        c = glob.glob(os.path.join(c_, "projects", "*", uuid + ".jsonl"))  # 자기 UUID 이름만
        if c:
            return c[0]
    return None


def main(argv):
    a = {"--uuid": None, "--session-dir": None, "--transcript": None, "--intended": None,
         "--t1-results": None, "--g1-log": None, "--min-real": "30",
         "--b5b-start": None, "--end-reason": None, "--cond1": "UNMEASURED", "--cond2": "UNMEASURED"}
    i = 0
    if "--selftest" in argv:
        return _selftest()
    rec = "--record-end" in argv
    argv = [x for x in argv if x != "--record-end"]
    while i < len(argv):
        if argv[i] in a and i + 1 < len(argv):
            a[argv[i]] = argv[i + 1]; i += 2
        else:
            print(json.dumps({"error": "usage", "arg": argv[i]})); return 64
    uuid = a["--uuid"] or os.environ.get("PIPELINE_UUID")
    sd = a["--session-dir"]
    if not sd:
        if not uuid:
            print(json.dumps({"error": "uuid 없음(--uuid 또는 PIPELINE_UUID)"})); return 64
        cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
        sd = os.path.join(cfg, "session-env", uuid)
    t_uuid, t_cfg = uuid, None
    if sd and not t_uuid:   # --session-dir 만 준 경우: 세션 폴더 이름(UUID)·그 상위 session-env 의 부모를 설정 폴더로 쓴다
        b_ = os.path.basename(os.path.normpath(sd))
        if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", b_):
            t_uuid = b_
            if os.path.basename(os.path.dirname(os.path.normpath(sd))) == "session-env":
                t_cfg = os.path.dirname(os.path.dirname(os.path.normpath(sd)))
    tp = a["--transcript"] or (t_uuid and _find_transcript(t_uuid, t_cfg))
    intended = None
    if a["--intended"]:
        try:
            intended = json.load(open(a["--intended"], encoding="utf-8"))
        except Exception:
            print(json.dumps({"error": "intended 읽기 실패"})); return 3
    if rec:  # 쓰기는 자기 세션(<CFG>/session-env/<uuid>)일 때만 — 다른 세션·임의 폴더 거부(세션 격리 §(a))
        cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
        own = os.path.realpath(os.path.join(cfg, "session-env", uuid)) if uuid else None
        if not own or os.path.realpath(sd) != own:
            print(json.dumps({"error": "record-end 는 자기 세션만", "session_dir": sd, "own": own}, ensure_ascii=False)); return 64
        for k in ("--cond1", "--cond2"):
            if a[k] not in ("PASS", "FAIL", "UNMEASURED"):
                print(json.dumps({"error": "usage", "arg": k, "value": a[k]}, ensure_ascii=False)); return 64
    r = analyze(sd, tp, intended, a["--t1-results"], a["--g1-log"], int(a["--min-real"]))
    if r is None:
        print(json.dumps({"error": "세션 폴더 없음", "session_dir": sd}, ensure_ascii=False)); return 3
    if rec:
        r["observation_end_file"] = record_end(sd, r, a["--b5b-start"], a["--end-reason"], a["--cond1"], a["--cond2"])
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return r["rc"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
