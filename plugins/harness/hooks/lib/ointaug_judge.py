# oia 확장 블록 라벨 판정 공유 lib — Stop F-INTAUG-4 와 PreToolUse F-INTAUG-5 가 같은 규칙을 쓴다
#
# 배경 (2026-11-11 conv_179437747610 항목 (4)): Stop_ointaug_output_guard.sh 의 PY_SRC judge() 와
#   ointaug_output_first.py 의 judge() 가 같은 규칙을 사본으로 들고 있었다. 이 파일이 단일 정본이다.
#   두 사본의 차이는 인자로 받는다.
#     - tail_bytes: transcript 끝에서 읽을 바이트 수 (Stop 16MB = STOP_TAIL_BYTES, PreToolUse 4MB = FIRST_TAIL_BYTES)
#     - use_last_message: Stop 입력의 last_assistant_message 를 대조 텍스트에 더할지 (Stop 만 True)
#     - log: 진단 로그 콜백 (Stop 은 NO_TRANSCRIPT·PARSE_FAIL 을 남긴다. None 이면 남기지 않는다)
# 반환: ('pass', 코드, 서명|None) 또는 ('block', 서명, 누락 라벨 목록).
#   서명이 None 인 통과 코드는 no_transcript·no_call·parse_fail 셋뿐이다(호출 블록을 특정하기 전 단계).
# 판정 결과는 옛 두 사본과 같아야 한다. 시험: .claude/hooks/tests/test_ointaug_judge.sh (기준 커밋 bd43d7e1 차등).
# 한계: PreToolUse 시점에는 같은 턴의 텍스트 줄이 transcript 에 아직 없을 수 있다(RACE, 같은 날 실측).
#   이 lib 는 읽은 내용만 판정하며 기록 지연을 보정하지 않는다. 지연 대응은 호출자 몫이다.
# 2026-11-21 D2 (conv_179522690292 batch 1): 값 필수 라벨의 같은 줄 값이 비어도, 바로 다음 줄이 라벨 줄보다
#   깊게 들여쓴 목록 항목(다른 라벨 줄 아님)이면 값 있음으로 본다(예 `- 조건:` 다음 줄 `  - a`).
# 2026-11-21 혼합형 (conv_179522690292 batch 2, ADR-079): judge_lite() 추가 — Skill(oia) 호출 없이 처리하는 경량 턴 판정.
#   judge()·missing_labels() 는 바꾸지 않았다(전문 모드 출력은 종전과 바이트 동일해야 한다).
import collections
import json
import os
import re

STOP_TAIL_BYTES = 16 * 1024 * 1024
FIRST_TAIL_BYTES = 4 * 1024 * 1024
TAIL_LINES = 3000
_ALIAS = None  # [OIA-DUAL] skill_alias.py 모듈 캐시(None=미로딩, False=로딩 실패)

# (표시 이름, 라벨 정규식, 같은 줄 값 필수)
LABELS = [
    ("원문", r"원문", True),
    ("사용자 의도", r"사용자[ \t]*의도", True),
    ("기술 타당성", r"기술[ \t]*타당성", True),
    ("확장 키워드", r"확장[ \t]*키워드", True),
    ("확장 질의", r"확장[ \t]*질의", False),
    ("대상", r"대상", True),
    ("조건", r"조건", True),
    ("성공기준", r"성공[ \t]*기준", True),
    ("컨텍스트", r"컨텍스트", True),
]
NOTIF = ("<teammate-message", "<task-notification", "<cross-session-message",
         "Another Claude session sent a message", "[Request interrupted")
NOT_PROMPT = ("Base directory for this skill", "Stop hook feedback", "<system-reminder>")
OX = re.compile(r"^(?:/(?:[A-Za-z0-9_-]+:)?ox(?:\s|$)|<command-name>/?(?:[A-Za-z0-9_-]+:)?ox</command-name>)")
# 인자 없는 슬래시 명령: 평문 /이름 한 토큰, 또는 command-name 뒤 command-args 가 비었거나 없는 형식. 비어 있지 않은 command-args 는 real.
BARE_NAME = r"(?:[A-Za-z0-9_-]+:)?[A-Za-z0-9_-][A-Za-z0-9_:-]*"
BARE = re.compile(
    r"/" + BARE_NAME
    + r"|(?:<command-message>[^<]*</command-message>\s*)?<command-name>/?" + BARE_NAME + r"</command-name>"
    + r"(?:\s*<command-message>[^<]*</command-message>)?(?:\s*<command-args>\s*</command-args>)?")
_LABEL_RX = [
    (name, re.compile(r"^[ \t>*\-•·]*(?:\*\*|__)?" + rx + r"(?:\*\*|__)?[ \t]*[:：][ \t]*(?:\*\*|__)?[ \t]*(.*)$", re.M), need)
    for name, rx, need in LABELS
]


_NEST_ITEM_RX = re.compile(r"^([ \t]+)(?:[-*•·]|\d+[.)])[ \t]+\S")
_INDENT_RX = re.compile(r"[ \t]*")


def _nested_value(text, m):
    """D2: 같은 줄 값이 빈 라벨 m 의 바로 다음 줄이 라벨 줄보다 깊게 들여쓴 목록 항목이고 다른 라벨 줄이 아니면 참."""
    end = m.end()
    if text[end:end + 1] != "\n":
        return False
    nxt = text[end + 1:].split("\n", 1)[0].rstrip("\r")
    n = _NEST_ITEM_RX.match(nxt)
    if not n:
        return False
    head = _INDENT_RX.match(text, m.start()).group(0)
    if len(n.group(1).expandtabs(4)) <= len(head.expandtabs(4)):
        return False
    return not any(p.match(nxt) for _, p, _ in _LABEL_RX)


def missing_labels(text):
    """필수 라벨 중 줄 맨 앞 `라벨:` 꼴(값 필수 라벨은 같은 줄 값 또는 다음 줄 들여쓴 목록 값까지)이 없는 표시 이름 목록."""
    out = []
    for name, pat, need in _LABEL_RX:
        if not any((not need) or m.group(1).strip() or _nested_value(text, m) for m in pat.finditer(text)):
            out.append(name)
    return out


def read_tail(path, tail_bytes=FIRST_TAIL_BYTES, tail_lines=TAIL_LINES):
    """transcript 끝 tail_bytes 안의 줄(바이트) 중 마지막 tail_lines 개. api-request-blob 줄은 뺀다."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if size > tail_bytes:
            f.seek(size - tail_bytes)
            f.readline()
        return list(collections.deque(
            (ln for ln in f if not ln.startswith(b'{"type":"api-request-blob"')), maxlen=tail_lines))


def kind(e):
    if not isinstance(e, dict) or e.get("isSidechain"):
        return "skip"
    t = e.get("type")
    if t == "system" and e.get("subtype") == "compact_boundary":
        return "compact"
    if t == "user" and e.get("isCompactSummary"):
        return "compact"
    if t == "attachment" or isinstance(e.get("attachment"), dict):
        a = e.get("attachment") or {}
        if a.get("type") == "queued_command" and a.get("commandMode", "prompt") == "prompt":
            return "queued"
        return "skip"
    if t in ("assistant", "user"):
        return t
    return "skip"


def blocks(e):
    c = (e.get("message") or {}).get("content")
    if isinstance(c, str):
        return [{"type": "text", "text": c}]
    return [b for b in c if isinstance(b, dict)] if isinstance(c, list) else []


def prompt_text(e):
    """user 항목이 입력이면 본문을, 도구 결과·스킬 본문·메타면 None 을 준다."""
    if e.get("isMeta"):
        return None
    bs = blocks(e)
    if any(b.get("type") == "tool_result" for b in bs):
        return None
    t = "\n".join(b.get("text", "") for b in bs if b.get("type") == "text").strip()
    if not t or t.startswith(NOT_PROMPT):
        return None
    return t


def classify(t):
    if t.startswith(NOTIF):
        return "notif"
    if OX.match(t):
        return "ox"
    return "bare" if BARE.fullmatch(t) else "real"


def _oia_name_ok(raw):
    """[OIA-DUAL] oia 이름을 같은 폴더 skill_alias.py(정본)로 판정한다. 접두사 없음·harness: 만 참. 로딩 실패 시 리터럴 폴백."""
    global _ALIAS
    if _ALIAS is None:
        try:
            import importlib.util
            p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skill_alias.py")
            spec = importlib.util.spec_from_file_location("_oia_skill_alias", p)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            _ALIAS = m
        except Exception:
            _ALIAS = False
    if _ALIAS:
        try:
            return _ALIAS.strip_prefix(raw) == "oia"
        except Exception:
            pass
    return raw in ("oia", "harness:oia")


def is_call(b):
    if b.get("type") != "tool_use" or b.get("name") != "Skill":
        return False
    i = b.get("input") or {}
    raw = str(i.get("skill") or i.get("skill_name") or "").lstrip("/")
    base = raw.rsplit(":", 1)[-1]
    # oia(접두사 없음·harness: 만, foo: 거부) 호출만 판정 대상이다(2026-11-13 구 이름 ointaug 수용 제거).
    return base == "oia" and _oia_name_ok(raw)


def judge(data, tail_bytes, use_last_message, log=None):
    """마지막 Skill(oia) 호출 1건을 판정한다.

    반환: ('pass', 코드, 서명|None) 또는 ('block', 서명, 누락 목록).
    코드: no_transcript·no_call·parse_fail(서명 None) / compact·turn_over·notif·ox·bare·no_opening·complete(서명 있음).
    """
    def _log(msg):
        if log is not None:
            log(msg)

    tp = data.get("transcript_path") or ""
    tp = os.path.expanduser(tp) if isinstance(tp, str) else ""
    if not tp or not os.path.isfile(tp):
        _log("NO_TRANSCRIPT")
        return ("pass", "no_transcript", None)
    lines = read_tail(tp, tail_bytes)
    parsed, bad_after, call_idx, call_block_i = [None] * len(lines), 0, None, None
    for i in range(len(lines) - 1, -1, -1):
        try:
            parsed[i] = json.loads(lines[i])
        except ValueError:
            bad_after += 1
            continue
        if kind(parsed[i]) == "assistant":
            hit = [n for n, b in enumerate(blocks(parsed[i])) if is_call(b)]
            if hit:
                call_idx, call_block_i = i, hit[-1]
                break
    if call_idx is None:
        if bad_after and bad_after == len(lines):
            _log("PARSE_FAIL all_lines=%d" % bad_after)
        return ("pass", "no_call", None)
    if bad_after:
        _log("PARSE_FAIL after_call=%d" % bad_after)
        return ("pass", "parse_fail", None)

    call_blocks = blocks(parsed[call_idx])
    sig = str(call_blocks[call_block_i].get("id") or "line:%d" % call_idx)
    texts = [b.get("text", "") for b in call_blocks[call_block_i + 1:] if b.get("type") == "text"]
    for e in parsed[call_idx + 1:]:
        k = kind(e)
        if k == "compact":
            return ("pass", "compact", sig)
        if k == "user" and prompt_text(e) is not None:
            return ("pass", "turn_over", sig)
        if k == "assistant":
            texts += [b.get("text", "") for b in blocks(e) if b.get("type") == "text"]

    # 호출이 어떤 입력에 대한 것인지 뒤로 걸어 찾는다. 그 사이 어시스턴트 텍스트(호출 앞 형식 블록)도 화면에 있으므로 모은다(L-1461).
    before = [b.get("text", "") for b in call_blocks[:call_block_i] if b.get("type") == "text"]
    opened = None
    for j in range(call_idx - 1, -1, -1):
        try:
            e = json.loads(lines[j])
        except ValueError:
            continue
        k = kind(e)
        if k == "compact":
            return ("pass", "compact", sig)
        if k == "assistant":
            before = [b.get("text", "") for b in blocks(e) if b.get("type") == "text"] + before
            continue
        if k == "queued":
            t = str(e["attachment"].get("prompt") or "").strip()
            c = classify(t) if t else "notif"
            if c in ("ox", "bare"):
                return ("pass", c, sig)
            if c == "real":
                opened = "real"
                break
        elif k == "user":
            t = prompt_text(e)
            if t is None:
                continue
            c = classify(t)
            if c != "real":
                return ("pass", c, sig)
            opened = "real"
            break
    if opened is None:
        return ("pass", "no_opening", sig)

    if use_last_message:
        last = data.get("last_assistant_message")
        if isinstance(last, str):
            texts.append(last)
    miss = missing_labels("\n".join(before + texts))
    return ("pass", "complete", sig) if not miss else ("block", sig, miss)


def judge_lite(data, tail_bytes, use_last_message, lite_id, log=None):
    """경량 턴(입력 hook 이 증표를 쓰고 Skill(oia) 호출 없이 처리하는 입력)을 판정한다.

    transcript 끝에서 거꾸로 걸으며 어시스턴트 텍스트를 모으고, 이번 턴을 연 입력(첫 real 입력)에서 멈춘다.
    걷는 중 Skill(oia) 호출을 만나면 전문 턴이므로 judge() 결과를 그대로 돌려준다.
    반환 형식은 judge() 와 같다. 차단·통과 서명은 줄 번호가 아니라 'lite:<lite_id>' 로 고정한다.
    코드: no_transcript·parse_fail(서명 None) / compact·notif·ox·bare·no_opening·complete(서명 있음).
    """
    def _log(msg):
        if log is not None:
            log(msg)

    sig = "lite:%s" % (lite_id or "-")
    tp = data.get("transcript_path") or ""
    tp = os.path.expanduser(tp) if isinstance(tp, str) else ""
    if not tp or not os.path.isfile(tp):
        _log("NO_TRANSCRIPT")
        return ("pass", "no_transcript", None)
    lines = read_tail(tp, tail_bytes)
    texts, opened = [], None
    for i in range(len(lines) - 1, -1, -1):
        try:
            e = json.loads(lines[i])
        except ValueError:
            # judge() 와 같은 방향: 읽지 못한 줄이 판정 범위에 있으면 막지 않는다
            _log("PARSE_FAIL lite_line=%d" % i)
            return ("pass", "parse_fail", None)
        k = kind(e)
        if k == "compact":
            return ("pass", "compact", sig)
        if k == "assistant":
            bs = blocks(e)
            if any(is_call(b) for b in bs):
                return judge(data, tail_bytes, use_last_message, log=log)
            texts = [b.get("text", "") for b in bs if b.get("type") == "text"] + texts
            continue
        if k == "queued":
            t = str(e["attachment"].get("prompt") or "").strip()
            c = classify(t) if t else "notif"
            if c in ("ox", "bare"):
                return ("pass", c, sig)
            if c == "real":
                opened = "real"
                break
        elif k == "user":
            t = prompt_text(e)
            if t is None:
                continue
            c = classify(t)
            if c != "real":
                return ("pass", c, sig)
            opened = "real"
            break
    if opened is None:
        return ("pass", "no_opening", sig)

    if use_last_message:
        last = data.get("last_assistant_message")
        if isinstance(last, str):
            texts.append(last)
    miss = missing_labels("\n".join(texts))
    return ("pass", "complete", sig) if not miss else ("block", sig, miss)
