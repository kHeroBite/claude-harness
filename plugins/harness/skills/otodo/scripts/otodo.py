# 자기 세션 기록만 읽기 전용으로 읽어 진척도·현재 사이클·끝난 단계·남은 작업·새 작업을 보여 주는 otodo 출력기
"""사용법
  python3 -B otodo.py --uuid <세션 UUID>          (UUID 생략 시 PIPELINE_UUID 환경변수)
  python3 -B otodo.py --session-dir <폴더>        (시험용 — 그 폴더 하나만 읽는다)
아무것도 쓰지 않는다. 다른 세션 폴더를 훑지 않는다. 기록이 없으면 '없음' 으로 출력한다.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone

STAGES = ["PLAN", "DEV", "TEST", "DONE", "FINISH"]
UUID_RX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
LIST_MAX = 25


# ── 세션 폴더 결정: CLAUDE_CONFIG_DIR 기준과 $HOME/.claude 기준(자기 UUID 만), 실경로 중복 제거 ──
def session_dirs(uuid, explicit):
    if explicit:
        return [os.path.abspath(explicit)]
    bases = [os.environ.get("CLAUDE_CONFIG_DIR") or "", os.path.expanduser("~/.claude")]
    out, seen = [], set()
    for b in bases:
        if not b:
            continue
        d = os.path.join(b, "session-env", uuid)
        if not os.path.isdir(d):
            continue
        rp = os.path.realpath(d)
        if rp in seen:
            continue
        seen.add(rp)
        out.append(d)
    return out


class Sess:
    """여러 기준 폴더 중 파일이 있는 첫 곳을 읽는다(읽기 전용)."""

    def __init__(self, dirs):
        self.dirs = dirs

    def path(self, *rel):
        for d in self.dirs:
            p = os.path.join(d, *rel)
            if os.path.isfile(p):
                return p
        return None

    def text(self, *rel):
        p = self.path(*rel)
        if not p:
            return None
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return None

    def json(self, *rel):
        t = self.text(*rel)
        if t is None:
            return None
        try:
            return json.loads(t)
        except ValueError:
            return None

    def jsonl(self, *rel):
        t = self.text(*rel)
        rows = []
        for ln in (t or "").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if isinstance(d, dict):
                rows.append(d)
        return rows


def ts_epoch(s):
    """ISO 시각 → epoch. 시간대 없는 값은 checkpoint 기록 관례대로 UTC 로 본다."""
    if not isinstance(s, str) or not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def short(s, n=90):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def bar(pct, width=20):
    k = int(round(pct / 100.0 * width))
    return "█" * k + "░" * (width - k)


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ── 수집 ──
def collect(s):
    r = {}
    r["conv_id"] = (s.text("conv_id") or "").strip() or None
    r["tier"] = (s.text("classification") or "").strip() or None
    st = (s.text("state") or "").strip().split()
    r["state"] = st[0] if st else None
    r["phase_step"] = (s.text("phase_step") or "").strip() or None
    r["status"] = (s.text("status") or "").strip() or None
    r["cpb"] = (s.text("current_phase_batch") or "").strip() or None

    # 체크포인트 — 이번 사이클 시작(마지막 to=PLAN 전이) 이후만
    cps = s.jsonl("checkpoint.jsonl")
    start_i = 0
    for i, c in enumerate(cps):
        if c.get("event") == "STATE_TRANSITION" and "to=PLAN" in str(c.get("detail", "")):
            start_i = i
    r["checkpoints"] = cps[start_i:]
    r["cycle_start"] = ts_epoch(cps[start_i].get("ts")) if cps else None

    # batch — phase_batches.json(plans/ 또는 루트) 우선, 없으면 file_assignment.json. conv_id 가 다르면 옛 사이클로 버린다
    batches, bsrc, bnote = None, None, None
    for rel in (("plans", "phase_batches.json"), ("phase_batches.json",), ("file_assignment.json",)):
        d = s.json(*rel)
        if not isinstance(d, dict) or not isinstance(d.get("batches"), list):
            continue
        if d.get("conv_id") and r["conv_id"] and d["conv_id"] != r["conv_id"]:
            bnote = "%s 은 다른 사이클(%s) 기록이라 쓰지 않음" % (s.path(*rel), d["conv_id"])
            continue
        batches, bsrc = d["batches"], s.path(*rel)
        break
    r["batches"], r["batch_src"], r["batch_note"] = batches, bsrc, bnote

    # goal — acceptance 와 기존 판정 기록(goal_verdict.json, goal sha 일치할 때만)
    g = s.json("goal.json")
    r["goal"] = g if isinstance(g, dict) else None
    r["goal_path"] = s.path("goal.json")
    verdict, vnote, vpath = None, None, None
    for rel in (("logs", "goal_verdict.json"), ("goal_verdict.json",)):
        v = s.json(*rel)
        if not isinstance(v, dict) or not isinstance(v.get("results"), dict):
            continue
        vpath = s.path(*rel)
        if r["goal_path"] and v.get("goal_sha256") and v["goal_sha256"] != sha256(r["goal_path"]):
            vnote = "%s 은 지금 goal.json 과 다른 goal 의 판정이라 쓰지 않음" % vpath
            continue
        verdict = v["results"]
        break
    r["verdict"], r["verdict_note"], r["verdict_path"] = verdict, vnote, vpath

    r["next_action"] = s.json("next_action.json")
    r["next_action_path"] = s.path("next_action.json")
    q = s.text("oi_queue") or ""
    r["queue"] = [ln for ln in q.splitlines() if re.match(r"^\[\d{8}_\d{6}\]", ln)]
    r["queue_path"] = s.path("oi_queue")
    pn = (s.text("oi_pending_next.txt") or "").strip()
    r["pending_next"] = pn or None
    r["pending_next_path"] = s.path("oi_pending_next.txt")
    pq = s.json("post_questions.json")
    items = pq.get("items") if isinstance(pq, dict) else None
    r["post_q"] = [x for x in (items or []) if isinstance(x, dict) and x.get("status") == "pending"]
    r["post_q_path"] = s.path("post_questions.json")
    found = [d for d in s.jsonl("auto_decisions.jsonl") if d.get("phase") == "발견"]
    if r["cycle_start"]:
        cut = [d for d in found if (ts_epoch(d.get("ts")) or 0) >= r["cycle_start"]]
        found = cut
    r["found"] = found
    r["found_path"] = s.path("auto_decisions.jsonl")
    return r


# ── 진척도 축 ──
def axes(r):
    out = []
    st = r["state"]
    if st in STAGES:
        k = STAGES.index(st)
        out.append(("단계", k, len(STAGES), "%s 진행 중 — 앞선 단계 %d/%d 완료" % (st, k, len(STAGES))))
    else:
        out.append(("단계", None, None, "진행 중 사이클 없음(state=%s)" % (st or "기록 없음")))

    b = r["batches"]
    if b:
        total = len(b)
        cpb = r["cpb"]
        if cpb and cpb.upper() == "DONE":
            out.append(("batch", total, total, "전체 %d개 완료(current_phase_batch=DONE)" % total))
        elif cpb and cpb.isdigit():
            n = int(cpb)
            done = max(0, min(total, n - 1))
            out.append(("batch", done, total, "batch %d 진행 중 — %d/%d 완료(current_phase_batch=%s)" % (n, done, total, cpb)))
        else:
            out.append(("batch", None, total, "전체 %d개, 완료 위치 기록 없음(current_phase_batch 없음)" % total))
    else:
        out.append(("batch", None, None, "batch 기록 없음"))

    g = r["goal"]
    acc = (g or {}).get("acceptance") if g else None
    if isinstance(acc, list) and acc:
        if r["verdict"] is not None:
            ok = sum(1 for a in acc if r["verdict"].get(a.get("id")) == "PASS")
            out.append(("goal", ok, len(acc), "acceptance %d/%d 통과(판정 기록 %s)" % (ok, len(acc), r["verdict_path"])))
        else:
            out.append(("goal", None, len(acc), "acceptance %d개, 판정 기록 없음" % len(acc)))
    else:
        out.append(("goal", None, None, "goal 기록 없음"))
    return out


def render(r, dirs):
    L = []
    ax = axes(r)
    used = [(n, d, t) for n, d, t, _ in ax if d is not None and t]
    L.append("📋 otodo — 이 세션 작업 현황 (읽기 전용)")
    L.append("세션 폴더: " + (", ".join(dirs) if dirs else "없음"))
    L.append("")
    if used:
        pct = sum(d / float(t) for _, d, t in used) / len(used) * 100
        L.append("전체 진척도: %s %d%%" % (bar(pct), round(pct)))
    else:
        L.append("전체 진척도: 계산 불가 — 기록이 있는 축 없음")
    for n, d, t, why in ax:
        mark = "%d%%" % round(d / float(t) * 100) if d is not None and t else "제외"
        L.append("  · %s: %s — %s" % (n, mark, why))
    L.append("  ※ 기록 기반 추정치이며 기록이 있는 축만 평균한다. 새 작업이 생기면 분모가 늘어 %가 내려갈 수 있다.")
    for note in (r["batch_note"], r["verdict_note"]):
        if note:
            L.append("  ※ " + note)

    L.append("")
    L.append("① 현재 사이클")
    L.append("  대화 ID: %s" % (r["conv_id"] or "없음"))
    L.append("  tier: %s · state: %s · phase_step: %s · status: %s" % (
        r["tier"] or "없음", r["state"] or "없음", r["phase_step"] or "없음", r["status"] or "없음"))
    bx = [a for a in ax if a[0] == "batch"][0]
    L.append("  batch 위치: %s%s" % (bx[3], (" (출처 %s)" % r["batch_src"]) if r["batch_src"] else ""))

    L.append("")
    L.append("② 끝난 단계 (checkpoint.jsonl, 이번 사이클)")
    cps = r["checkpoints"]
    if not cps:
        L.append("  없음")
    for c in cps[-LIST_MAX:]:
        L.append("  - %s %s %s %s" % (c.get("ts", "?"), c.get("event", "?"), c.get("stage", ""), short(c.get("detail", ""), 70)))
    if len(cps) > LIST_MAX:
        L.append("  … 앞선 %d건 생략" % (len(cps) - LIST_MAX))

    L.append("")
    L.append("③ 남은 작업")
    b = r["batches"] or []
    remain_b = []
    if b and r["cpb"] and r["cpb"].isdigit():
        n = int(r["cpb"])
        remain_b = [x for x in b if isinstance(x, dict) and int(x.get("batch_id", 0) or 0) >= n]
    elif b and not (r["cpb"] and r["cpb"].upper() == "DONE"):
        remain_b = [x for x in b if isinstance(x, dict)]
    L.append("  [batch]%s" % ("" if remain_b else " 없음"))
    for x in remain_b:
        L.append("  - batch %s %s: %s" % (x.get("batch_id", "?"), x.get("code", ""), short(x.get("description", ""), 80)))
    acc = ((r["goal"] or {}).get("acceptance") or []) if r["goal"] else []
    left = [a for a in acc if isinstance(a, dict) and not (r["verdict"] and r["verdict"].get(a.get("id")) == "PASS")]
    tag = "미통과" if r["verdict"] is not None else "미판정"
    L.append("  [goal acceptance %s %d건]%s" % (tag, len(left), "" if left else " 없음"))
    for a in left[:LIST_MAX]:
        v = r["verdict"].get(a.get("id")) if r["verdict"] else None
        L.append("  - %s [%s%s] %s" % (a.get("id", "?"), a.get("status", "?"), ("/" + v) if v else "", short(a.get("desc", ""), 70)))
    if len(left) > LIST_MAX:
        L.append("  … 외 %d건 (전체 %s)" % (len(left) - LIST_MAX, r["goal_path"]))

    L.append("")
    L.append("④ 새 작업·후보 사이클")
    na = r["next_action"]
    if isinstance(na, dict):
        L.append("  [다음 사이클 예약] %s — %s (%s)" % (na.get("slash_command", "?"), short(na.get("task_description", ""), 70), r["next_action_path"]))
    else:
        L.append("  [다음 사이클 예약] 없음")
    if r["queue"]:
        L.append("  [큐잉 입력 %d건] %s" % (len(r["queue"]), r["queue_path"]))
        for ln in r["queue"][-5:]:
            L.append("  - " + short(ln, 80))
    else:
        L.append("  [큐잉 입력] 없음")
    if r["pending_next"]:
        L.append("  [대기 중 다음 요청] %s (%s)" % (short(r["pending_next"].splitlines()[0], 80), r["pending_next_path"]))
    else:
        L.append("  [대기 중 다음 요청] 없음")
    L.append("  [사후 질문 미답 %d건]%s" % (len(r["post_q"]), (" " + r["post_q_path"]) if r["post_q"] else ""))
    for x in r["post_q"][:LIST_MAX]:
        L.append("  - %s %s" % (x.get("id", "?"), short(x.get("title", ""), 70)))
    blk = [a for a in acc if isinstance(a, dict) and a.get("status") in ("blocked", "blocked_by")]
    L.append("  [goal 보류 %d건]" % len(blk) + ("" if blk else " 없음"))
    for a in blk:
        why = a.get("blocked_reason") or ""
        if a.get("blocked_by_id"):
            why = "선행 %s 대기 %s" % (a["blocked_by_id"], why)
        L.append("  - %s [%s] %s — %s" % (a.get("id", "?"), a.get("status"), short(a.get("desc", ""), 50), short(why, 40)))
    f = r["found"]
    L.append("  [자율 발견 %d건]%s" % (len(f), (" " + r["found_path"]) if f else " 없음"))
    for d in f[-LIST_MAX:]:
        L.append("  - %s %s" % (d.get("id", "?"), short(d.get("what", ""), 80)))
    return "\n".join(L)


def main(argv):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--uuid")
    ap.add_argument("--session-dir")
    a = ap.parse_args(argv)
    uuid = a.uuid or os.environ.get("PIPELINE_UUID") or ""
    if not a.session_dir and not UUID_RX.fullmatch(uuid):
        print("📋 otodo — 세션 UUID 를 알 수 없음(--uuid 36자 또는 PIPELINE_UUID 필요). 기록 없음.")
        return 0
    dirs = session_dirs(uuid, a.session_dir)
    if not dirs or not all(os.path.isdir(d) for d in dirs):
        print("📋 otodo — 세션 폴더 없음(%s). 기록 없음." % (a.session_dir or uuid))
        return 0
    print(render(collect(Sess(dirs)), dirs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
