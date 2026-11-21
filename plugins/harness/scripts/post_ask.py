#!/usr/bin/env python3
# 사이클 종료 뒤 사용자 질문·사용자 조치를 1건씩 묻기 위한 세션 질문 큐 CLI
"""사후 질문 큐 CLI (schema post-questions/1).

부명령: add · import-next-action · arm · disarm · next · record · finalize · status · followups
rc 계약: 0 성공 · 2 검증 실패 · 3 파싱 실패 · 4 next 없음 · 5 import 보강 필요 있음
        · 6 next 무장 안 됨 · 10 status 판정 대상 있음
쓰기는 tmp+os.replace, 잠금은 <session>/post_questions.json.lock (fcntl.flock).
깨진 JSON 은 덮어쓰지 않고 rc=3 으로 끝낸다. next_action.json 은 읽기만 한다.
"""
import argparse
import datetime
import fcntl
import json
import os
import re
import sys

SCHEMA = "post-questions/1"
QUEUE_NAME = "post_questions.json"
MARKER_NAME = "post_ask_armed"
HEADER = "사후질문"
LATER = "나중에"
LATER_DESC = "이번엔 미루고 다음 사이클 종료 때 다시 묻습니다"
DONE_LABEL = "완료했다"
DONE_DESC = "조치를 마쳤다고 기록하고, 필요하면 다음 사이클에서 에이전트가 결과를 다시 측정합니다"
REC_TAIL = " (권장)"
CLOSE_LABEL = "여기서 종료"
OTHER_STAGE_LABEL = "다른 단계로 진행"
PROCEED_SUFFIX = "로 이어서 진행"
STAGES = ("/ok", "/o1", "/o2", "/o3", "/o4", "/o5", "/oto")
STAGE_ORDER = ("/oto", "/ok", "/o3", "/o2", "/o4", "/o5", "/o1")
STAGE_DESC = {
    "/oto": "자율주행으로 계획부터 마무리까지 사용자 확인 없이 끝까지 이어서 진행합니다",
    "/ok": "계획 단계가 작업 규모를 직접 판정해 알맞은 단계로 이어서 진행합니다",
    "/o1": "코드 0~2개·20줄 이하의 즉시 처리 단계로 가볍게 이어서 진행합니다",
    "/o2": "코드 1~3개·50줄 이하의 단순 작업 단계로 이어서 진행합니다",
    "/o3": "코드 4개 이상 또는 500줄 이하의 일반 작업 단계로 이어서 진행합니다",
    "/o4": "500줄 이상 또는 아키텍처 변경 규모의 심층 계획 단계로 이어서 진행합니다",
    "/o5": "1500줄 이상 대규모 작업 단계로 토론 계획부터 이어서 진행합니다",
}
WHY_USER = (
    "사용자_결정_필요", "자격증명_필요", "사용자만_아는_값_필요",
    "물리장비_외부인력_필요", "타세션_프로세스_재시작_필요", "운영_반영_허가_필요",
)
SOURCES = ("ofinish", "main", "oto_blocked", "odone_git")
UA_FIELDS = ("action_what", "action_where", "action_command", "verify_how", "if_skipped")
UA_FIELD_KO = {
    "action_what": "무엇을", "action_where": "어디서", "action_command": "명령",
    "verify_how": "확인 방법", "if_skipped": "안 하면",
}
OPEN_STATUSES = ("pending", "asked", "deferred")
BG_MIN, PROG_MIN, DESC_MIN, REASON_MIN, UA_MIN, TITLE_MAX = 80, 40, 20, 20, 10, 40
QUESTION_MAX, OPTIONS_MAX = 600, 4
# 내부 코드명 — 사람이 읽는 서술 필드에만 적용한다(related_paths·action_command 제외).
# re.ASCII 로 한글을 단어 문자에서 빼 "TODO-060을" 같은 붙여쓰기도 잡는다.
CODE_RE = re.compile(
    r"\b(?:TODO|ADR|REQ|RAW|AC|L)-\d+\b|\bF-[A-Z][A-Z0-9-]*\b"
    r"|\b(?:odev|oplan|otest|odone|oqa)-\d+\b|\b[AB]\d+\b",
    re.ASCII,
)
NARRATIVE_FIELDS = ("title", "background", "progress", "question", "recommend_reason",
                    "action_what", "action_where", "verify_how", "if_skipped")


class QueueBroken(Exception):
    """큐 JSON 파싱 실패 — 덮어쓰지 않고 rc=3."""


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def out(line=""):
    sys.stdout.write(line + "\n")


def err(line):
    sys.stderr.write(line + "\n")


# ── 파일 입출력 ─────────────────────────────────────────────

def atomic_write(path, text):
    # tempfile 모듈은 기동 비용이 커서 pid 꼬리 임시 파일 + O_EXCL 로 대신한다(잠금 안에서만 호출).
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".{os.path.basename(path)}.tmp.{os.getpid()}")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def empty_queue():
    return {"schema": SCHEMA, "meta": {"wrapup_skips": [], "closures": [], "import_needs": []},
            "items": []}


def load_queue(sd):
    p = os.path.join(sd, QUEUE_NAME)
    if not os.path.exists(p):
        return empty_queue(), False
    try:
        with open(p, encoding="utf-8") as f:
            q = json.load(f)
    except (ValueError, OSError) as e:
        raise QueueBroken(str(e))
    if not isinstance(q, dict) or not isinstance(q.get("items", []), list):
        raise QueueBroken("최상위 형식이 객체·items 목록이 아님")
    q.setdefault("schema", SCHEMA)
    q.setdefault("items", [])
    meta = q.setdefault("meta", {})
    for k in ("wrapup_skips", "closures", "import_needs"):
        meta.setdefault(k, [])
    return q, True


def save_queue(sd, q):
    atomic_write(os.path.join(sd, QUEUE_NAME), json.dumps(q, ensure_ascii=False, indent=1) + "\n")


def read_conv(sd, given=None):
    if given:
        return given
    try:
        with open(os.path.join(sd, "conv_id"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def read_marker(sd):
    """무장 표식 → (arm_id, conv, at) 또는 None."""
    try:
        with open(os.path.join(sd, MARKER_NAME), encoding="utf-8") as f:
            line = f.readline().rstrip("\n")
    except OSError:
        return None
    parts = line.split("\t")
    if not parts or not parts[0].strip():
        return None
    while len(parts) < 3:
        parts.append("")
    return parts[0].strip(), parts[1], parts[2]


def write_marker(sd, arm_id, conv):
    atomic_write(os.path.join(sd, MARKER_NAME), f"{arm_id}\t{conv}\t{now_iso()}\n")


def remove_marker(sd):
    try:
        os.unlink(os.path.join(sd, MARKER_NAME))
        return True
    except FileNotFoundError:
        return False


def cur_arm(sd):
    m = read_marker(sd)
    return m[0] if m else None


class Lock:
    def __init__(self, sd):
        self.path = os.path.join(sd, QUEUE_NAME + ".lock")
        self.f = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.f = open(self.path, "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


# ── 판정 보조 ─────────────────────────────────────────────

def strip_rec(label):
    label = (label or "").strip()
    if label.endswith(REC_TAIL.strip()):
        label = label[: -len(REC_TAIL.strip())].rstrip()
    return label


def next_id(q):
    n = 0
    for it in q["items"]:
        m = re.fullmatch(r"Q(\d+)", str(it.get("id", "")))
        if m:
            n = max(n, int(m.group(1)))
    return f"Q{n + 1}"


def find_item(q, qid):
    for it in q["items"]:
        if it.get("id") == qid:
            return it
    return None


def bare_codes(text):
    """괄호 풀이 없이 단독으로 쓴 코드명 토큰 목록."""
    found = []
    if not text:
        return found
    for m in CODE_RE.finditer(text):
        rest = text[m.end():].lstrip(" \t")
        if rest.startswith("(") or rest.startswith("（"):
            continue
        found.append(m.group(0))
    return found


def check_item(it):
    """자족성 검사 — 위반 목록(빈 목록이면 통과)."""
    v = []
    kind = it.get("kind")
    title = it.get("title") or ""
    if not title.strip():
        v.append("title 비어 있음")
    elif len(title) > TITLE_MAX:
        v.append(f"title {len(title)}자 > {TITLE_MAX}자")
    if len(it.get("background") or "") < BG_MIN:
        v.append(f"background {len(it.get('background') or '')}자 < {BG_MIN}자")
    if len(it.get("progress") or "") < PROG_MIN:
        v.append(f"progress {len(it.get('progress') or '')}자 < {PROG_MIN}자")
    if not (it.get("question") or "").strip():
        v.append("question 비어 있음")
    if it.get("why_user") not in WHY_USER:
        v.append(f"why_user 열거 밖: {it.get('why_user')}")
    paths = it.get("related_paths") or []
    if not paths:
        v.append("related_paths 1개 이상 필요")
    for p in paths:
        if not str(p).startswith("/"):
            v.append(f"related_paths 상대경로: {p}")
    if len(it.get("recommend_reason") or "") < REASON_MIN:
        v.append(f"recommend_reason {len(it.get('recommend_reason') or '')}자 < {REASON_MIN}자")
    opts = it.get("options") or []
    labels = [o.get("label", "") for o in opts]
    if kind == "decision":
        if not 2 <= len(opts) <= 3:
            v.append(f"decision 선택지 {len(opts)}개 (2~3개 필요)")
        if LATER in labels:
            v.append("'나중에' 라벨은 직접 지정 금지(자동으로 붙음)")
        if it.get("recommended") not in labels:
            v.append(f"recommended '{it.get('recommended')}' 가 선택지에 없음")
    elif kind == "user_action":
        if it.get("recommended") != DONE_LABEL:
            v.append("user_action recommended 는 '완료했다' 고정")
        for k in UA_FIELDS:
            if len(it.get(k) or "") < UA_MIN:
                v.append(f"{k} {len(it.get(k) or '')}자 < {UA_MIN}자")
    elif kind in ("wrapup", "wrapup_stage"):
        if not opts:
            v.append("마무리 선택지 없음")
        if it.get("recommended") not in labels:
            v.append(f"recommended '{it.get('recommended')}' 가 선택지에 없음")
    else:
        v.append(f"kind 열거 밖: {kind}")
    if len(set(labels)) != len(labels):
        v.append("선택지 라벨 중복")
    for o in opts:
        if len(o.get("description") or "") < DESC_MIN:
            v.append(f"선택지 '{o.get('label')}' description < {DESC_MIN}자")
        if REC_TAIL.strip() in (o.get("label") or ""):
            v.append("선택지 라벨에 '(권장)' 직접 표기 금지")
    for f in NARRATIVE_FIELDS:
        for tok in bare_codes(it.get(f) or ""):
            v.append(f"코드명 {tok} 단독 사용({f}) — 바로 뒤에 괄호 풀이 필요")
    for o in opts:
        for tok in bare_codes(o.get("description") or ""):
            v.append(f"코드명 {tok} 단독 사용(options.description) — 바로 뒤에 괄호 풀이 필요")
    return v


def deps_ok(q, it):
    for d in it.get("depends_on") or []:
        dep = find_item(q, d)
        if dep is None or dep.get("status") not in ("answered", "done"):
            return False
    return True


def is_askable(it, arm):
    st = it.get("status")
    if it.get("kind") in ("wrapup", "wrapup_stage"):
        return it.get("wrapup_arm") == arm and st in ("pending", "asked")
    if st in ("pending", "asked"):
        return True
    if st == "deferred":
        return it.get("deferred_arm") != arm
    return False


def askable_list(q, arm, include_wrapup=True):
    res = []
    for it in q["items"]:
        if not is_askable(it, arm) or not deps_ok(q, it):
            continue
        if not include_wrapup and it.get("kind") in ("wrapup", "wrapup_stage"):
            continue
        res.append(it)
    return res


def ordered_askable(q, arm):
    normal = askable_list(q, arm, include_wrapup=False)
    if normal:
        return normal
    return askable_list(q, arm, include_wrapup=True)


def arm_answered(q, arm):
    return [it for it in q["items"]
            if it.get("kind") in ("decision", "user_action") and it.get("answered_arm") == arm
            and it.get("status") in ("answered", "done", "deferred")]


def pending_followups(q):
    return [it for it in q["items"]
            if it.get("status") in ("answered", "done") and it.get("followup") == "agent"
            and not it.get("followup_done")]


def finalize_pending(q, arm):
    if arm is None:
        return False
    meta = q["meta"]
    if any(it.get("kind") == "wrapup" and it.get("wrapup_arm") == arm for it in q["items"]):
        return False
    if any(c.get("arm") == arm for c in meta["closures"]):
        return False
    if any(s.get("arm") == arm for s in meta["wrapup_skips"]):
        return False
    if askable_list(q, arm) or meta["import_needs"]:
        return False
    return True


def new_item(q, **kw):
    it = {
        "id": next_id(q), "kind": None, "title": "", "background": "", "progress": "",
        "question": "", "why_user": None, "options": [], "recommended": None,
        "recommend_reason": "", "related_paths": [],
        "action_what": None, "action_where": None, "action_command": None,
        "verify_how": None, "if_skipped": None, "depends_on": [],
        "source": "main", "source_ref": None, "status": "pending", "answer": None, "note": None,
        "followup": "none", "followup_desc": None, "followup_done": False,
        "created_at": now_iso(), "asked_at": None, "answered_at": None,
        "answered_conv": None, "answered_arm": None, "deferred_arm": None, "wrapup_arm": None,
    }
    it.update(kw)
    return it


def find_dup(q, it):
    for o in q["items"]:
        if o.get("status") not in OPEN_STATUSES:
            continue
        if o.get("kind") in ("wrapup", "wrapup_stage"):
            continue
        if it.get("source_ref") and o.get("source") == it.get("source") \
                and o.get("source_ref") == it.get("source_ref"):
            return o
        if o.get("title") == it.get("title"):
            return o
    return None


def resolve_need(q, it):
    if it.get("source") != "oto_blocked" or not it.get("source_ref"):
        return False
    needs = q["meta"]["import_needs"]
    keep = [n for n in needs if n.get("source_ref") != it["source_ref"]]
    if len(keep) != len(needs):
        q["meta"]["import_needs"] = keep
        return True
    return False


# ── next 출력 조립 ─────────────────────────────────────────

def sentences(text, n):
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    return " ".join(p for p in parts[:n] if p)


def preview_md(it, opt_desc):
    lines = ["## 이 선택의 결과", opt_desc or "-", "", "## 배경", it.get("background") or "-", "",
             "## 지금까지 경과", it.get("progress") or "-", "", "## 관련 파일"]
    lines += [f"- {p}" for p in it.get("related_paths") or []] or ["-"]
    if it.get("kind") == "user_action":
        lines += ["", "## 해야 할 일"]
        for k in UA_FIELDS:
            lines.append(f"- {UA_FIELD_KO[k]}: {it.get(k) or '-'}")
    return "\n".join(lines)


def build_question(it):
    head = f"[사후질문 {it['id']}] {it.get('title', '')}"
    rec = strip_rec(it.get("recommended") or "")
    tail = f"\n\n요청: {it.get('question', '')}\n\n권장: {rec} — {it.get('recommend_reason', '')}"
    bg = sentences(it.get("background"), 3)
    text = f"{head}\n\n배경: {bg}{tail}"
    if len(text) > QUESTION_MAX:
        room = QUESTION_MAX - len(head) - len(tail) - len("\n\n배경: ") - 1
        if room >= 20:
            text = f"{head}\n\n배경: {bg[:room]}…{tail}"
        else:
            text = text[: QUESTION_MAX - 1] + "…"
    return text[:QUESTION_MAX]


def build_options(it):
    kind = it.get("kind")
    rec = it.get("recommended")
    if kind == "user_action":
        base = [{"label": DONE_LABEL, "description": DONE_DESC}]
    else:
        base = [dict(o) for o in it.get("options") or []]
    first = [o for o in base if o["label"] == rec]
    rest = [o for o in base if o["label"] != rec]
    opts = first + rest
    if kind in ("decision", "user_action"):
        opts.append({"label": LATER, "description": LATER_DESC})
    opts = opts[:OPTIONS_MAX]
    res = []
    for o in opts:
        label = o["label"] + (REC_TAIL if o["label"] == rec else "")
        res.append({"label": label, "description": o["description"],
                    "preview": preview_md(it, o["description"])})
    return res


# ── 부명령 ────────────────────────────────────────────────

def cmd_arm(a, sd):
    conv = read_conv(sd, a.conv)
    with Lock(sd):
        q, exists = load_queue(sd)
        if not exists:
            save_queue(sd, q)
        m = read_marker(sd)
        if m and m[1] == conv:
            out(f"ARMED {m[0]}")
            return 0
        arm_id = "ARM-" + datetime.datetime.now().strftime("%Y%m%d%H%M%S") + "-" + os.urandom(2).hex()
        write_marker(sd, arm_id, conv)
        if m:
            out(f"REARMED {m[0]} -> {arm_id} (conv 변경)")
        out(f"ARMED {arm_id}")
    return 0


def cmd_disarm(a, sd):
    reason = (a.reason or "").strip()
    if len(reason) < 10:
        err("[사후질문 큐] disarm 은 --reason 10자 이상이 필요합니다")
        return 2
    with Lock(sd):
        m = read_marker(sd)
        removed = remove_marker(sd)
        logp = os.path.join(sd, "evidence", "post_ask_disarm.log")
        os.makedirs(os.path.dirname(logp), exist_ok=True)
        with open(logp, "a", encoding="utf-8") as f:
            f.write(f"{now_iso()}\t{m[0] if m else '-'}\t{'DISARMED' if removed else 'NOT_ARMED'}"
                    f"\t{reason.replace(chr(9), ' ').replace(chr(10), ' ')}\n")
    out("DISARMED" if removed else "NOT_ARMED")
    return 0


def item_from_args(a):
    opts = []
    for raw in a.option or []:
        if "::" not in raw:
            return None, [f"--option 형식 오류(라벨::설명): {raw}"]
        lab, desc = raw.split("::", 1)
        opts.append({"label": lab.strip(), "description": desc.strip()})
    deps = [d.strip() for d in (a.depends_on or "").split(",") if d.strip()]
    rec = a.recommended
    if a.kind == "user_action" and not rec:
        rec = DONE_LABEL
    kw = dict(kind=a.kind, title=a.title or "", background=a.background or "",
              progress=a.progress or "", question=a.question or "", why_user=a.why_user,
              options=opts, recommended=rec, recommend_reason=a.recommend_reason or "",
              related_paths=list(a.related_path or []), depends_on=deps,
              source=a.source or "main", source_ref=a.source_ref,
              followup=a.followup or "none", followup_desc=a.followup_desc)
    if a.kind == "user_action":
        for k in UA_FIELDS:
            kw[k] = getattr(a, k)
    return kw, []


def cmd_add(a, sd):
    if a.kind not in ("decision", "user_action"):
        err("[사후질문 큐] add 의 --kind 는 decision 또는 user_action 만 허용합니다")
        return 2
    if a.source and a.source not in SOURCES:
        err(f"[사후질문 큐] --source 열거 밖: {a.source}")
        return 2
    if a.followup == "agent" and not (a.followup_desc or "").strip():
        err("[사후질문 큐] --followup agent 는 --followup-desc 가 필요합니다")
        return 2
    kw, errs = item_from_args(a)
    if errs:
        for e in errs:
            err("VIOLATION " + e)
        return 2
    with Lock(sd):
        q, _ = load_queue(sd)
        it = new_item(q, **kw)
        for d in it["depends_on"]:
            if find_item(q, d) is None:
                err(f"VIOLATION depends_on 없는 id: {d}")
                return 2
        v = check_item(it)
        if v:
            for e in v:
                err("VIOLATION " + e)
            out(f"REJECTED 위반 {len(v)}건")
            return 2
        dup = find_dup(q, it)
        if dup:
            out(f"DUP {dup['id']}")
            return 0
        q["items"].append(it)
        resolved = resolve_need(q, it)
        save_queue(sd, q)
    out(f"ADDED {it['id']}")
    if resolved:
        out(f"NEEDS_RESOLVED {it['source_ref']}")
    return 0


def _lst_text(v):
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    if v is None:
        return ""
    return str(v)


def map_blocked(el):
    reason = el.get("blocked_reason") or ""
    why = reason if reason in WHY_USER else "사용자_결정_필요"
    desc = el.get("desc") or ""
    bg = f"{desc}. 막힌 이유: {reason.replace('_', ' ')}. 근거: {_lst_text(el.get('blocked_evidence'))}."
    prereq = _lst_text(el.get("prereq_done"))
    prog = f"선행 작업 완료 상태: {prereq}." if prereq else ""
    ua = el.get("user_action") or ""
    paths = el.get("related_paths") or []
    if isinstance(paths, str):
        paths = [paths]
    return dict(
        kind="user_action", title=(desc[:TITLE_MAX] if desc else f"사용자 조치 {el.get('id')}"),
        background=bg, progress=prog, question=ua, why_user=why, options=[],
        recommended=DONE_LABEL,
        recommend_reason="조치를 마쳐야 다음 사이클에서 에이전트가 막힌 측정을 다시 진행할 수 있습니다",
        related_paths=list(paths), action_what=ua, action_where=el.get("action_where"),
        action_command=el.get("action_command"), verify_how=el.get("verify_how"),
        if_skipped=el.get("if_skipped"), source="oto_blocked", source_ref=el.get("id"),
        followup="agent", followup_desc="/oto 이어받기 재측정",
    )


def cmd_import(a, sd):
    path = a.file or os.path.join(sd, "next_action.json")
    if not os.path.exists(path):
        out("IMPORTED 0 NEEDS 0")
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            na = json.load(f)
    except (ValueError, OSError) as e:
        err(f"[사후질문 큐] next_action 파싱 실패: {e}")
        return 3
    if not isinstance(na, dict) or na.get("handoff_kind") != "blocked_only":
        out(f"SKIP handoff_kind={na.get('handoff_kind') if isinstance(na, dict) else '?'}")
        out("IMPORTED 0 NEEDS 0")
        return 0
    els = na.get("blocked_carryover") or []
    imported, needs = 0, 0
    with Lock(sd):
        q, _ = load_queue(sd)
        for el in els:
            if not isinstance(el, dict) or not el.get("id"):
                continue
            ref = el["id"]
            if any(o.get("source") == "oto_blocked" and o.get("source_ref") == ref
                   for o in q["items"]):
                q["meta"]["import_needs"] = [n for n in q["meta"]["import_needs"]
                                             if n.get("source_ref") != ref]
                continue
            it = new_item(q, **map_blocked(el))
            v = check_item(it)
            if v:
                needs += 1
                miss = []
                for e in v:
                    m = re.match(r"(\w+) \d+자 <", e)
                    if e.startswith("코드명 "):
                        miss.append(e.split(" 단독")[0])
                    elif m:
                        miss.append(m.group(1))
                    else:
                        miss.append(e)
                miss = list(dict.fromkeys(miss))
                out(f"NEEDS {ref}: {', '.join(miss)}")
                lst = q["meta"]["import_needs"]
                ent = {"source_ref": ref, "missing": miss, "at": now_iso()}
                for i, n in enumerate(lst):
                    if n.get("source_ref") == ref:
                        lst[i] = ent
                        break
                else:
                    lst.append(ent)
                continue
            q["items"].append(it)
            imported += 1
            out(f"ADDED {it['id']} ({ref})")
        save_queue(sd, q)
    out(f"IMPORTED {imported} NEEDS {needs}")
    return 5 if needs else 0


def cmd_next(a, sd):
    with Lock(sd):
        arm = cur_arm(sd)
        if arm is None:
            out("[사후질문 큐] 무장 안 됨")
            return 6
        q, _ = load_queue(sd)
        lst = ordered_askable(q, arm)
        if not lst:
            out("[사후질문 큐] 남은 질문 없음")
            return 4
        asked = [it for it in lst if it.get("status") == "asked"]
        it = asked[0] if asked else lst[0]
        if it.get("status") != "asked":
            it["status"] = "asked"
            it["asked_at"] = now_iso()
            save_queue(sd, q)
        remain = len(askable_list(q, arm))
    payload = {"questions": [{"header": HEADER, "question": build_question(it),
                              "options": build_options(it), "multiSelect": False}]}
    out(f"[사후질문 큐] 다음 1건: {it['id']} (남은 {remain}건)")
    out(json.dumps(payload, ensure_ascii=False))
    return 0


def _close(q, sd, arm, conv, decision, stage):
    q["meta"]["closures"].append({"arm": arm, "conv": conv, "at": now_iso(),
                                  "decision": decision, "stage": stage})
    save_queue(sd, q)
    remove_marker(sd)


def stage_candidates(sd, exclude):
    auto = os.path.exists(os.path.join(sd, "auto"))
    cands = [s for s in STAGE_ORDER if (s != "/oto" or auto) and s != exclude]
    return cands[:OPTIONS_MAX]


def cmd_record(a, sd):
    conv = read_conv(sd)
    with Lock(sd):
        q, _ = load_queue(sd)
        it = find_item(q, a.id)
        if it is None:
            err(f"[사후질문 큐] 없는 id: {a.id}")
            return 2
        if it.get("status") != "asked":
            err(f"[사후질문 큐] {a.id} 는 asked 상태가 아님(status={it.get('status')})")
            return 2
        arm = cur_arm(sd)
        ans = strip_rec(a.answer)
        kind = it.get("kind")
        labels = [o.get("label") for o in it.get("options") or []]
        it["answer"] = ans
        it["answered_at"] = now_iso()
        it["answered_conv"] = conv
        it["answered_arm"] = arm
        if a.note:
            it["note"] = a.note
        extra = []
        if kind == "decision":
            if ans == LATER:
                it["status"], it["deferred_arm"] = "deferred", arm
            else:
                it["status"] = "answered"
                if ans not in labels:
                    it["note"] = it.get("note") or ans
        elif kind == "user_action":
            if ans == DONE_LABEL:
                it["status"] = "done"
            elif ans == LATER:
                it["status"], it["deferred_arm"] = "deferred", arm
            else:
                it["status"] = "answered"
                it["note"] = it.get("note") or ans
        elif kind in ("wrapup", "wrapup_stage"):
            it["status"] = "answered"
            stage = None
            if kind == "wrapup" and ans.endswith(PROCEED_SUFFIX):
                stage = ans[: -len(PROCEED_SUFFIX)].strip()
            elif kind == "wrapup_stage":
                cand = ans[: -len(PROCEED_SUFFIX)].strip() if ans.endswith(PROCEED_SUFFIX) else ans
                stage = cand if cand in STAGES else None
            if stage in STAGES:
                out(f"RECORDED {it['id']} status={it['status']}")
                _close(q, sd, arm, conv, "PROCEED", stage)
                out(f"PROCEED {stage}")
                return 0
            if kind == "wrapup" and ans == CLOSE_LABEL:
                out(f"RECORDED {it['id']} status={it['status']}")
                _close(q, sd, arm, conv, "CLOSE", None)
                out("CLOSE 정상 종료")
                return 0
            if kind == "wrapup" and ans == OTHER_STAGE_LABEL:
                rec_stage = None
                r = it.get("recommended") or ""
                if r.endswith(PROCEED_SUFFIX):
                    rec_stage = r[: -len(PROCEED_SUFFIX)].strip()
                cands = stage_candidates(sd, rec_stage)
                st = new_item(
                    q, kind="wrapup_stage", title="이어서 진행할 단계 선택",
                    background=it.get("background"), progress=it.get("progress"),
                    question="이어서 진행할 단계를 골라 주세요. 목록에 없으면 직접 입력해도 됩니다.",
                    why_user="사용자_결정_필요",
                    options=[{"label": s, "description": STAGE_DESC[s]} for s in cands],
                    recommended=cands[0],
                    recommend_reason="남은 후보 중 앞 순서의 단계를 먼저 보여 드립니다(직접 입력도 가능)",
                    related_paths=list(it.get("related_paths") or []), source=it.get("source"),
                    wrapup_arm=arm)
                q["items"].append(st)
                save_queue(sd, q)
                out(f"RECORDED {it['id']} status={it['status']}")
                out(f"STAGE_ASK {st['id']}")
                return 0
            it["note"] = it.get("note") or ans
            out(f"RECORDED {it['id']} status={it['status']}")
            _close(q, sd, arm, conv, "CLOSE", None)
            out("CLOSE 자유 답")
            return 0
        save_queue(sd, q)
        out(f"RECORDED {it['id']} status={it['status']}")
        if it.get("followup") == "agent" and it["status"] in ("answered", "done"):
            extra.append(f"FOLLOWUP {it['id']}: {it.get('followup_desc') or ''}")
    for e in extra:
        out(e)
    return 0


def cmd_finalize(a, sd):
    conv = read_conv(sd)
    with Lock(sd):
        arm = cur_arm(sd)
        if arm is None:
            err("[사후질문 큐] 무장 안 됨 — finalize 불가")
            return 2
        q, _ = load_queue(sd)
        normal = askable_list(q, arm, include_wrapup=False)
        if normal:
            err("[사후질문 큐] 아직 물을 항목이 남음: " + " ".join(i["id"] for i in normal))
            return 2
        if q["meta"]["import_needs"]:
            err("[사후질문 큐] 보강 필요 남음: "
                + " ".join(str(n.get("source_ref")) for n in q["meta"]["import_needs"]))
            return 2
        for it in q["items"]:
            if it.get("kind") == "wrapup" and it.get("wrapup_arm") == arm:
                out(f"DUP {it['id']}")
                return 0
        answered = arm_answered(q, arm)
        if not answered:
            reason = (a.skip_reason or "").strip() or "이번 사이클 답 0건"
            q["meta"]["wrapup_skips"].append({"arm": arm, "conv": conv, "at": now_iso(),
                                              "reason": reason})
            save_queue(sd, q)
            remove_marker(sd)
            out("SKIP 이번 사이클 답 0건")
            return 0
        fups = pending_followups(q)
        if fups and not a.suggest:
            err("[사후질문 큐] 후속 작업이 있어 --suggest <단계> 와 --reason 이 필요합니다")
            return 2
        if a.suggest:
            if a.suggest not in STAGES:
                err(f"[사후질문 큐] --suggest 허용 밖: {a.suggest} (허용 {' '.join(STAGES)})")
                return 2
            if len((a.reason or "").strip()) < REASON_MIN:
                err(f"[사후질문 큐] --reason {REASON_MIN}자 이상 필요")
                return 2
            proceed = a.suggest + PROCEED_SUFFIX
            opts = [{"label": proceed, "description": f"권장 단계 {a.suggest} 로 남은 후속 작업을 이어서 진행합니다"},
                    {"label": OTHER_STAGE_LABEL, "description": "권장 단계 대신 다른 단계를 골라 이어서 진행합니다"},
                    {"label": CLOSE_LABEL, "description": "후속 작업은 남겨 두고 이번 사이클을 여기서 마칩니다"}]
            rec, reason = proceed, a.reason.strip()
        else:
            opts = [{"label": CLOSE_LABEL, "description": "남은 후속 작업이 없으므로 이번 사이클을 여기서 정상 종료합니다"},
                    {"label": OTHER_STAGE_LABEL, "description": "종료하지 않고 원하는 단계를 골라 새 작업을 이어서 진행합니다"}]
            rec = CLOSE_LABEL
            reason = (a.reason or "").strip() or "이번 사이클에 남은 후속 작업이 0건이라 이어서 할 일이 없습니다"
        st_ko = {"answered": "답함", "done": "완료", "deferred": "보류"}
        summ = "; ".join(f"{i['id']} {i.get('title')} → {i.get('answer')}(상태: {st_ko.get(i['status'])})"
                         for i in answered)
        n_done = sum(1 for i in answered if i.get("kind") == "user_action" and i["status"] == "done")
        n_def = sum(1 for i in answered if i["status"] == "deferred")
        bg = (f"이번 사이클 종료 뒤 사후 질문 {len(answered)}건을 물었고 그 결과는 다음과 같습니다. {summ}. "
              f"이 답들을 바탕으로 이어서 다른 작업 단계로 진행할지, 여기서 마칠지 마지막으로 확인합니다.")
        fl = "; ".join(f"{i['id']} {i.get('followup_desc')}" for i in fups) or "없음"
        prog = (f"사용자 조치 완료 {n_done}건, 보류 {n_def}건입니다. 남은 후속 작업: {fl}. "
                f"권장: {strip_rec(rec)} — {reason}")
        paths = []
        for i in answered:
            for p in i.get("related_paths") or []:
                if p not in paths:
                    paths.append(p)
        qpath = os.path.abspath(os.path.join(sd, QUEUE_NAME))
        if qpath not in paths:
            paths.append(qpath)
        it = new_item(q, kind="wrapup", title="사후 질문 마무리 — 이어서 진행할지 확인",
                      background=bg, progress=prog,
                      question="지금까지의 답과 사용자 조치 결과를 바탕으로 이어서 진행할지, 다른 단계로 진행할지, 여기서 마칠지 정해 주세요.",
                      why_user="사용자_결정_필요", options=opts, recommended=rec,
                      recommend_reason=reason, related_paths=paths, source="ofinish",
                      wrapup_arm=arm)
        v = check_item(it)
        if v:
            for e in v:
                err("VIOLATION " + e)
            return 2
        q["items"].append(it)
        save_queue(sd, q)
    out(f"ADDED {it['id']}")
    return 0


def cmd_status(a, sd):
    with Lock(sd):
        q, _ = load_queue(sd)
        arm = cur_arm(sd)
    ask = [i["id"] for i in askable_list(q, arm)] if arm else []
    needs = [str(n.get("source_ref")) for n in q["meta"]["import_needs"]]
    fp = finalize_pending(q, arm)
    rc = 10 if arm and (ask or needs or fp) else 0
    if a.json:
        out(json.dumps({"armed": arm, "askable": ask, "import_needs": needs,
                        "finalize_pending": fp, "rc": rc}, ensure_ascii=False))
        return rc
    out(f"ARMED {arm}" if arm else "UNARMED")
    if ask:
        out("ASKABLE " + " ".join(ask))
    if needs:
        out("IMPORT_NEEDS " + " ".join(needs))
    if fp:
        out("FINALIZE_PENDING")
    return rc


def cmd_followups(a, sd):
    with Lock(sd):
        q, _ = load_queue(sd)
        fups = pending_followups(q)
        for i in fups:
            out(f"FOLLOWUP {i['id']}: {i.get('followup_desc') or ''}")
            if a.consume:
                i["followup_done"] = True
        if a.consume and fups:
            save_queue(sd, q)
    out(f"FOLLOWUPS {len(fups)}")
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="post_ask.py", description="사후 질문 큐 CLI")
    p.add_argument("--session", required=True, help="세션 디렉터리")
    sub = p.add_subparsers(dest="cmd", required=True)
    ad = sub.add_parser("add")
    ad.add_argument("--kind", required=True)
    for f in ("title", "background", "progress", "question", "recommended"):
        ad.add_argument("--" + f)
    ad.add_argument("--why-user", dest="why_user")
    ad.add_argument("--recommend-reason", dest="recommend_reason")
    ad.add_argument("--related-path", dest="related_path", action="append")
    ad.add_argument("--option", action="append")
    for f in UA_FIELDS:
        ad.add_argument("--" + f.replace("_", "-"), dest=f)
    ad.add_argument("--depends-on", dest="depends_on")
    ad.add_argument("--source")
    ad.add_argument("--source-ref", dest="source_ref")
    ad.add_argument("--followup", choices=("none", "agent"))
    ad.add_argument("--followup-desc", dest="followup_desc")
    im = sub.add_parser("import-next-action")
    im.add_argument("--file")
    ar = sub.add_parser("arm")
    ar.add_argument("--conv")
    da = sub.add_parser("disarm")
    da.add_argument("--reason")
    sub.add_parser("next")
    rc = sub.add_parser("record")
    rc.add_argument("--id", required=True)
    rc.add_argument("--answer", required=True)
    rc.add_argument("--note")
    fi = sub.add_parser("finalize")
    fi.add_argument("--suggest")
    fi.add_argument("--reason")
    fi.add_argument("--skip-reason", dest="skip_reason")
    stp = sub.add_parser("status")
    stp.add_argument("--json", action="store_true")
    fu = sub.add_parser("followups")
    fu.add_argument("--consume", action="store_true")
    return p


HANDLERS = {"add": cmd_add, "import-next-action": cmd_import, "arm": cmd_arm,
            "disarm": cmd_disarm, "next": cmd_next, "record": cmd_record,
            "finalize": cmd_finalize, "status": cmd_status, "followups": cmd_followups}


def main(argv=None):
    p = build_parser()
    try:
        a = p.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    sd = os.path.abspath(a.session)
    if not os.path.isdir(sd):
        err(f"[사후질문 큐] 세션 디렉터리 없음: {sd}")
        return 2
    try:
        return HANDLERS[a.cmd](a, sd)
    except QueueBroken as e:
        err(f"[사후질문 큐] 큐 파일 파싱 실패 — 덮어쓰지 않음: {e}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
