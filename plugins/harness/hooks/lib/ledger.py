# 세션별 명부(ledger)를 기록·조회하는 모듈 — <하네스 홈>/ledger/<실행기 ID>.jsonl 에 자기 파일만 덧붙인다
"""세션별 명부(B8, 기준 계획 §5-6).

한 줄 스키마(v=1):
  {"v":1,"ts":"…","event":"start|change|resume|end","sid":"…","cas_id":"…","project":"…",
   "project_path":"…","role":"…","area":"…","agent":"…","pid":0}
  resume 줄은 원래 실행기 ID 를 "orig_lid" 로 덧붙인다(재기동 뒤 작업 폴더를 원래 ID 로 잇기 위해).

쓰기 규칙: 호출자는 자기 실행기 ID 파일에만 덧붙인다(세션 격리). 한 줄은 O_APPEND + flock 아래 한 번의 write 로 쓴다.
읽기 규칙: lookup 은 세션 UUID → 실행기 ID 한 값만 낸다(다른 세션 속성 출력 금지). read 는 사용자 도구(ccc) 전용이다.

CLI
  python3 -B ledger.py append --event E [--home H] [--lid L] [--sid S] [--project P] [--project-path PP]
                              [--role R] [--area A] [--agent G] [--pid N] [--orig-lid X]
  python3 -B ledger.py lookup --sid S [--home H]          → stdout 실행기 ID(없으면 rc=1)
  python3 -B ledger.py read [--home H] [--project P]      → stdout JSON 배열(세션별 마지막 상태, ts 내림차순)
"""
import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime

EVENTS = ("start", "change", "resume", "end")
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
STR_FIELDS = ("sid", "cas_id", "project", "project_path", "role", "area", "agent", "orig_lid")


class LedgerError(ValueError):
    """명부를 안전하게 쓰거나 읽을 수 없을 때."""


def default_home():
    """하네스 밖 호출자(실행기)의 홈 해석. 포인터 파일 → ~/.harness."""
    h = os.environ.get("HOME", "")
    if not h.startswith("/"):
        raise LedgerError("HOME 이 절대경로가 아니다")
    ptr = os.path.join(h, ".config", "claude-harness", "harness_home")
    try:
        with open(ptr, encoding="utf-8") as f:
            v = f.readline().strip()
        if v.startswith("/"):
            return v.rstrip("/") or "/"
    except OSError:
        pass
    return os.path.join(h, ".harness")


def ledger_dir(home):
    if not home or not home.startswith("/"):
        raise LedgerError("하네스 홈은 절대경로여야 한다")
    return os.path.join(home, "ledger")


def _ensure_dir(d):
    if os.path.islink(d):
        raise LedgerError("명부 폴더가 링크다: %s" % d)
    if not os.path.isdir(d):
        old = os.umask(0o077)
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
        finally:
            os.umask(old)
    if os.path.islink(d) or not os.path.isdir(d):
        raise LedgerError("명부 폴더를 만들 수 없다: %s" % d)


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def make_line(event, **fields):
    if event not in EVENTS:
        raise LedgerError("알 수 없는 event: %r" % (event,))
    rec = {"v": 1, "ts": fields.pop("ts", None) or _now_iso(), "event": event}
    for k in STR_FIELDS:
        v = fields.get(k)
        if v is None or v == "":
            if k in ("orig_lid",):
                continue
            v = ""
        v = str(v)
        if "\n" in v or "\r" in v:
            raise LedgerError("줄바꿈이 든 값은 받지 않는다: %s" % k)
        rec[k] = v
    if rec["sid"] and not UUID_RE.fullmatch(rec["sid"]):
        raise LedgerError("sid 가 UUID 꼴이 아니다")
    if rec.get("orig_lid") and not ID_RE.fullmatch(rec["orig_lid"]):
        raise LedgerError("orig_lid 이름이 올바르지 않다")
    try:
        rec["pid"] = int(fields.get("pid") or 0)
    except (TypeError, ValueError):
        rec["pid"] = 0
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"


def append(event, home=None, lid=None, **fields):
    """자기 명부 파일에 1줄 덧붙이고 경로를 돌려준다. lid 는 자기 실행기 ID."""
    home = home or default_home()
    if not lid or not ID_RE.fullmatch(lid):
        raise LedgerError("실행기 ID 가 올바르지 않다: %r" % (lid,))
    fields.setdefault("cas_id", lid)
    line = make_line(event, **fields).encode("utf-8")
    d = ledger_dir(home)
    _ensure_dir(d)
    path = os.path.join(d, lid + ".jsonl")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            n = 0
            while n < len(line):
                n += os.write(fd, line[n:])
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
    return path


def _iter_files(home):
    d = ledger_dir(home)
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return
    for n in names:
        if not n.endswith(".jsonl") or not ID_RE.fullmatch(n[:-6]):
            continue
        p = os.path.join(d, n)
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        yield n[:-6], p


def _iter_lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("v") == 1:
                    yield rec
    except OSError:
        return


def lookup(sid, home=None):
    """세션 UUID → 실행기 ID. resume 줄의 orig_lid 를 먼저 쓴다(재기동 뒤에도 원래 작업 폴더)."""
    if not sid or not UUID_RE.fullmatch(sid):
        return None
    home = home or default_home()
    first = None
    for lid, p in _iter_files(home):
        for rec in _iter_lines(p):
            if rec.get("sid") != sid:
                continue
            o = rec.get("orig_lid")
            if o and ID_RE.fullmatch(str(o)):
                return str(o)
            if first is None:
                first = lid
    return first


def read_all(home=None, project=None):
    """세션별 마지막 상태(사용자 도구용). project 를 주면 그 프로젝트 이름만."""
    home = home or default_home()
    by_sid = {}
    for lid, p in _iter_files(home):
        for seq, rec in enumerate(_iter_lines(p)):
            sid = rec.get("sid") or ""
            if sid:
                by_sid.setdefault(sid, []).append((str(rec.get("ts", "")), lid, seq, rec))
    rows = []
    for sid, recs in by_sid.items():
        recs.sort(key=lambda t: (t[0], t[1], t[2]))
        row = {}
        for _ts, lid, _seq, rec in recs:
            for k, v in rec.items():
                if v not in ("", None) or k not in row:
                    row[k] = v
            row["ts"] = rec.get("ts", "")
            row["event"] = rec.get("event", "")
            if "lid" not in row:
                row["lid"] = str(rec.get("orig_lid") or lid)
        rows.append(row)
    if project:
        rows = [r for r in rows if r.get("project") == project]
    rows.sort(key=lambda r: str(r.get("ts", "")), reverse=True)
    return rows


def _main(argv):
    if not argv:
        sys.stderr.write(__doc__)
        return 2
    cmd, rest = argv[0], argv[1:]
    opts = {}
    i = 0
    while i < len(rest):
        a = rest[i]
        if not a.startswith("--") or i + 1 >= len(rest):
            sys.stderr.write("ledger: 인자 오류 %s\n" % a)
            return 2
        opts[a[2:].replace("-", "_")] = rest[i + 1]
        i += 2
    home = opts.pop("home", None) or None
    try:
        if cmd == "append":
            ev = opts.pop("event", "")
            lid = opts.pop("lid", None)
            path = append(ev, home=home, lid=lid, **opts)
            print(path)
            return 0
        if cmd == "lookup":
            v = lookup(opts.get("sid", ""), home=home)
            if not v:
                return 1
            print(v)
            return 0
        if cmd == "read":
            t0 = time.monotonic()
            rows = read_all(home=home, project=opts.get("project"))
            sys.stdout.write(json.dumps(rows, ensure_ascii=False) + "\n")
            if opts.get("timing") == "1":
                sys.stderr.write("LEDGER_READ_MS=%d\n" % int((time.monotonic() - t0) * 1000))
            return 0
    except (LedgerError, OSError) as e:
        sys.stderr.write("ledger: %s\n" % e)
        return 1
    sys.stderr.write("ledger: 알 수 없는 명령 %s\n" % cmd)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
