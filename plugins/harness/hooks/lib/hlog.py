# hook 공용 jsonl 로그 기록 함수(공통 필드·마스킹·크기 순환·fail-open)
# 사용: python3 hlog.py <session|harness|global> <주체> <ev> <res> [k=v ...]  또는  from hlog import hlog
import fcntl
import hashlib
import json
import os
import re
import sys
import time

RES_OK = ("ok", "warn", "block", "error", "skip")
TOP_KEYS = ("uuid", "role", "agent", "tool")
# 키 이름이 일치하면 값을 버리는 금지 필드
FORBID_KEYS = {"token", "access_token", "refresh_token", "api_key", "password", "secret",
               "authorization", "cookie", "credentials"}
# 원문 대신 sha256 앞 12자와 길이만 남기는 필드
HASH_KEYS = {"prompt", "transcript"}
MAX_BYTES = {"session": 1048576, "global": 1048576, "harness": 5242880}

_EMAIL = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_TOKEN = re.compile(r"(?i)\bBearer\s+\S+|\bsk-[A-Za-z0-9_-]{8,}|\b[A-Fa-f0-9]{32,}\b|[A-Za-z0-9+/_=-]{40,}")
_SAFE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,80}")


def mask_text(s):
    s = _EMAIL.sub(lambda m: m.group(1) + "***@" + m.group(2), s)
    return _TOKEN.sub("***", s)


def _clean(v):
    if isinstance(v, str):
        return mask_text(v)
    if isinstance(v, dict):
        return _clean_map(v)
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    return v


def _clean_map(d):
    out = {}
    for k, v in d.items():
        kl = str(k).lower()
        if kl in FORBID_KEYS:
            continue
        if kl in HASH_KEYS:
            t = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            out[k] = {"sha12": hashlib.sha256(t.encode("utf-8", "replace")).hexdigest()[:12], "len": len(t)}
            continue
        out[k] = _clean(v)
    return out


def _cfg():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


def _harness_paths():
    """같은 lib 폴더의 경로 해석 모듈(harness_paths.py)을 경로로 적재한다(sys.path 를 건드리지 않는다, 1회 캐시)."""
    global _HP_MOD
    if _HP_MOD is None:
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "harness_paths.py")
        spec = importlib.util.spec_from_file_location("_hlog_harness_paths", p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        _HP_MOD = m
    return _HP_MOD


_HP_MOD = None


def log_dir(scope):
    o = os.environ.get("HLOG_DIR")
    if o:
        return o
    if scope == "session":
        u = os.environ.get("PIPELINE_UUID") or os.environ.get("CLAUDE_SESSION_UUID") or ""
        if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", u):
            return None
        return os.path.join(_cfg(), "session-env", u, "logs")
    if scope == "harness":
        # legacy 는 지금처럼 hooks/logs 리터럴, release(판 트리) 일 때만 해석 모듈 값. 해석 실패 시 리터럴(B3, ADR-092).
        d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
        try:
            harness_paths = _harness_paths()
            if harness_paths.mode() == "release":
                d = harness_paths.logs_dir()
        except Exception:
            pass
        return d
    if scope == "global":
        return os.path.join(_cfg(), "logs")
    return None


def _rotate(path, limit):
    try:
        if os.path.getsize(path) < limit:
            return
    except OSError:
        return
    base, ext = os.path.splitext(path)
    p2, p1 = base + ".2" + ext, base + ".1" + ext
    if os.path.exists(p1):
        os.replace(p1, p2)
    os.replace(path, p1)


def hlog(scope, src, ev, res, **fields):
    """jsonl 한 줄을 덧붙인다. 어떤 실패에도 예외를 내지 않고 성공 여부(bool)만 돌려준다."""
    try:
        d = log_dir(scope)
        if not d or not _SAFE_NAME.fullmatch(str(src)):
            return False
        if res not in RES_OK:
            res = "error"
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "src": str(src), "ev": str(ev), "res": res}
        detail = {}
        for k, v in fields.items():
            (rec if k in TOP_KEYS else detail)[k] = v
        if detail:
            rec["detail"] = detail
        rec = _clean_map(rec)
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, str(src) + ".jsonl")
        limit = int(os.environ.get("HLOG_MAX_BYTES") or MAX_BYTES.get(scope, 1048576))
        with open(path + ".lock", "a") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            _rotate(path, limit)
            with open(path, "a", encoding="utf-8", newline="\n") as f:
                f.write(line)
        return True
    except Exception:
        return False


def main(argv):
    try:
        if len(argv) < 5:
            return 0
        f = {}
        for kv in argv[5:]:
            if "=" in kv:
                k, v = kv.split("=", 1)
                f[k] = v
        hlog(argv[1], argv[2], argv[3], argv[4], **f)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
