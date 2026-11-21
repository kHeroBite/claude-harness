# G1(PreToolUse_oia_ingress_gate.sh) 판정 본문 — hook 이 모듈로 import 해 실행하는 python(판 4, 판 3 본문 글자 그대로 + 지연 import 3곳)
import json, os, re, sys, time
T0 = time.monotonic()
E = os.environ.get
MODE = E("G1_MODE", "warn") if E("G1_MODE") in ("warn", "block") else "warn"
PRIOR = E("G1_PRIOR", "off") if E("G1_PRIOR") in ("off", "warn", "block") else "off"
ARGERR = E("G1_ARGERR", "") or None
CHAIN = E("G1_CHAIN", "0") == "1"
LIBS = [p for p in E("G1_LIBS", "").split("\n") if p]


def _float_env(name, dflt):
    try:
        return float(E(name, "") or dflt)
    except ValueError:
        return dflt


RETRY_SLEEP = _float_env("OIA_G1_PRIOR_RETRY_SLEEP", 0.3)
STALE_S = _float_env("OIA_G1_UPDATING_STALE_S", 5.0)
LOCK_WAIT = _float_env("OIA_G1_LOCK_WAIT", 0.5)
ID_RX, GN_RX = re.compile(r"[0-9]+-[0-9]+"), re.compile(r"[0-9]+")
TU_RX, SID_RX = re.compile(r"[A-Za-z0-9_-]{1,128}"), re.compile(r"[0-9a-f-]{36}")
DATE_RX = re.compile(r"date(?:[ \t]+[^;&|`$()<>\r\n]*)?")
QUERY_TOOLS = {"Read", "Grep", "Glob", "LS", "ToolSearch", "ListAgents", "AskUserQuestion", "TodoWrite", "TaskStop",
               "TaskList", "TaskGet", "WebSearch", "WebFetch", "mcp__oio__file_read", "mcp__oio__find",
               "mcp__oio__list_dir", "mcp__oio__get_cwd", "mcp__oio__file_info", "mcp__oio__lock_status",
               "mcp__mysql__query", "mcp__mysql__list_tables", "mcp__mysql__get_schema", "mcp__mysql__explain_query"}
RECOVERY_SKILLS = {"oinit", "oresume", "ofinish"}
PROTOCOL_TYPES = {"shutdown_response", "plan_approval_response"}
RECOVERY_CATS = ("entry", "recovery_skill", "query", "protocol")
_MODS = {}


def load_lib(name):
    if name in _MODS:
        return _MODS[name]
    mod = None
    for d in LIBS:
        if os.path.isfile(os.path.join(d, name + ".py")):
            if d not in sys.path:
                sys.path.insert(0, d)
            try:
                mod = __import__(name)
            except Exception:
                mod = None
            break
    _MODS[name] = mod
    return mod


def kv(path):
    """key=value 줄 파일 → (dict, 중복 key 집합). 없거나 못 읽으면 (None, set())."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except Exception:
        return None, set()
    d, dup = {}, set()
    for ln in lines:
        if "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        if k in d:
            dup.add(k)
        d[k] = v
    return d, dup


def mtime_ns(path):
    try:
        return os.stat(path).st_mtime_ns
    except Exception:
        return None


def mt9(path):
    n = mtime_ns(path)
    return "" if n is None else "%d.%09d" % (n // 1000000000, n % 1000000000)


def put(path, text):
    tmp = "%s/.%s.tmp.%d" % (os.path.dirname(path), os.path.basename(path), os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        return False


def create_only(path, text):
    """임시 파일 → os.link 로 대상 이름을 처음 한 번만 만든다. 결과 'created'|'exists'|'error'."""
    tmp = "%s/.%s.tmp.%d" % (os.path.dirname(path), os.path.basename(path), os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            os.link(tmp, path)
            return "created"
        except FileExistsError:
            return "exists"
    except Exception:
        return "error"
    finally:
        try:
            os.unlink(tmp)
        except Exception:
            pass


def rm(path):
    try:
        os.unlink(path)
    except Exception:
        pass


def now_us():
    return str(time.time_ns() // 1000)


def epoch_of(input_id):
    return int(input_id.split("-", 1)[0])


raw = sys.stdin.buffer.read()
try:
    data = json.loads(raw.decode("utf-8", "replace"))
except Exception:
    sys.exit(0)
if not isinstance(data, dict):
    sys.exit(0)
SID = str(data.get("session_id") or "").strip()
if not SID_RX.fullmatch(SID):
    sys.exit(0)
BASE = E("CLAUDE_CONFIG_DIR") or os.path.join(E("HOME", ""), ".claude")
SD = os.path.join(BASE, "session-env", SID)
if not os.path.isfile(os.path.join(SD, "state")):
    sys.exit(0)
LOGD = os.path.join(SD, "logs")


def app(name, line):
    try:
        os.makedirs(LOGD, exist_ok=True)
        with open(os.path.join(LOGD, name), "a", encoding="utf-8") as f:
            f.write(line if line.endswith("\n") else line + "\n")
    except Exception:
        pass


def iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


# 팀원 면제(§3-11). in-process 서브에이전트는 agent_id 가 실린다(조용히 통과). 부모 체인만 팀원이면 엇갈림 1줄.
if data.get("agent_id"):
    sys.exit(0)
if CHAIN:
    app("oia_ingress_gate.jsonl", json.dumps({"ts": iso(), "gate": "G1", "decision": "pass", "reason": "ID_AUX chain_agent pipeline_uuid=empty",
                                              "tool": str(data.get("tool_name") or ""), "tool_use_id": str(data.get("tool_use_id") or "")},
                                             ensure_ascii=False, sort_keys=True))
    sys.exit(0)

TOOL = str(data.get("tool_name") or "")
TI = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
TUID = str(data.get("tool_use_id") or "")
REC = {"ts": iso(), "gate": "G1", "mode": MODE, "prior_mode": PRIOR, "arg_error": ARGERR, "tool": TOOL, "tool_use_id": TUID,
       "cat": None, "skill": None, "ptr_mode": "none", "input_id": None, "gen": None, "decision": "pass", "axis": None,
       "reason": None, "reject_n": 0, "prev_msg_id": None, "elapsed_ms": None, "state": None, "grace": "none"}


def state_now():
    """[G1-CONT] 호출 시점 SD/state 첫 토큰(없거나 못 읽으면 None). REC state 필드."""
    try:
        with open(os.path.join(SD, "state"), encoding="utf-8") as f:
            return (f.readline().split() or [None])[0]
    except Exception:
        return None


REC["state"] = state_now()


def strip_prefix(name):
    SA = load_lib("skill_alias")  # 지연 import — Skill 도구일 때만 불린다(load_lib 가 캐시)
    if SA is not None:
        try:
            return SA.strip_prefix(name)
        except Exception:
            pass
    m = re.fullmatch(r"(?:([A-Za-z0-9][A-Za-z0-9_-]*):)?([A-Za-z0-9][A-Za-z0-9_-]*)", name or "")
    if not m or (m.group(1) is not None and m.group(1) != "harness"):
        return None
    return m.group(2)


def is_entry(name, args):
    SA = load_lib("skill_alias")
    if SA is not None:
        try:
            return SA.canon(name, args) == "oia"
        except Exception:
            pass
    # 폴백도 skill_alias 와 같이 oia 단독이다(2026-11-13 구 이름 ointaug·oqa 라우터 별칭 수용 제거)
    return strip_prefix(name) == "oia"


def cand_token(name):
    """후보 대조용 이름 — harness: 만 벗기고 다른 플러그인 접두사는 원문 유지(B3 계약 §1)."""
    name = (name or "").lstrip("/")
    return name[len("harness:"):] if name.startswith("harness:") else name


def classify():
    if TOOL == "Skill":
        name = str(TI.get("skill") or TI.get("skill_name") or "")
        REC["skill"] = name
        args = TI.get("args")
        if is_entry(name, args):
            return "entry"
        if strip_prefix(name) in RECOVERY_SKILLS:
            return "recovery_skill"
        return "skill"
    if TOOL == "SendMessage":
        m = TI.get("message")
        if isinstance(m, dict) and m.get("type") in PROTOCOL_TYPES:
            return "protocol"
        return "send"
    if TOOL in ("Agent", "Task"):
        return "agent"
    if TOOL in QUERY_TOOLS or TOOL.startswith("mcp__context7__"):
        return "query"
    if TOOL in ("Bash", "mcp__oio__bash_exec"):
        cmd = TI.get("command") if isinstance(TI.get("command"), str) else TI.get("cmd")
        if isinstance(cmd, str) and DATE_RX.fullmatch(cmd.strip()):
            return "query"
    if TOOL in ("mcp__oio__file_write", "mcp__oio__session_state"):
        s = json.dumps(TI, ensure_ascii=False, separators=(",", ":"))
        if "/agent_keep/" in s or '"key":"agent_keep' in s:
            return "query"
    return "exec"


def read_ptr():
    d, dup = kv(os.path.join(SD, "oia_gen_ptr"))
    if d is None or "input_id" in dup or "gen" in dup:
        return None
    ii, gn = d.get("input_id", ""), d.get("gen", "")
    if ID_RX.fullmatch(ii) and GN_RX.fullmatch(gn):
        return ii, gn
    return None


def prev_msg_id():
    tp = data.get("transcript_path")
    if not isinstance(tp, str) or not os.path.isfile(os.path.expanduser(tp)):
        return None
    try:
        p = os.path.expanduser(tp)
        size = os.path.getsize(p)
        with open(p, "rb") as f:
            if size > 262144:
                f.seek(size - 262144)
                f.readline()
            lines = f.read().splitlines()
        for ln in reversed(lines):
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("type") == "assistant" and not e.get("isSidechain"):
                mid = (e.get("message") or {}).get("id")
                return str(mid) if mid else None
    except Exception:
        return None
    return None


# ── 동기 상태 정리(block 모드·잠금 안, B3 계약 §4 규칙과 같다. 추가07) ──
def compute_oi():
    st = ""
    try:
        with open(os.path.join(SD, "state"), encoding="utf-8") as f:
            st = (f.readline().split() or [""])[0]
    except Exception:
        pass
    cls = ""
    try:
        with open(os.path.join(SD, "classification"), encoding="utf-8") as f:
            cls = f.readline().strip()
    except Exception:
        pass
    if st in ("PLAN", "DEV"):
        return 0 if (st == "PLAN" and cls == "OK") else 1
    if st in ("TEST", "DONE"):
        return 1
    if st in ("IDLE", "", "FINISH", "EARLY_TERM"):
        return 0
    return 1


def cleanup():
    lockp = os.path.join(SD, ".oia_lock")
    try:
        fd = os.open(lockp, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    except Exception:
        return False
    try:
        t_end = time.monotonic() + LOCK_WAIT
        while True:
            try:
                import fcntl  # 지연 import(판 4) — 잠금을 잡을 때만
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= t_end:
                    app("oia_publish.log", "%s CLEANUP by=G1 action=lock_timeout" % iso())
                    return False
                time.sleep(0.05)
        ig = os.path.join(SD, "ingress")
        up = os.path.join(SD, "oia_updating")
        maxg = 0
        if os.path.isfile(up):
            u, _ = kv(up)
            oid, ogn = (u or {}).get("input_id", ""), (u or {}).get("gen", "")
            if ID_RX.fullmatch(oid) and GN_RX.fullmatch(ogn):
                ok = True
                envp = os.path.join(ig, "oia_env_%s.json" % oid)
                if os.path.isfile(envp):
                    try:
                        with open(envp, encoding="utf-8") as f:
                            ok = ('"gen":%s,' % ogn) in f.read()
                    except Exception:
                        ok = False
                else:
                    fl, _ = kv(os.path.join(ig, "oia_env_%s.fail" % oid))
                    ok = fl is not None and fl.get("gen") == ogn
                er, _ = kv(os.path.join(SD, "entry_required"))
                ok = ok and er is not None and er.get("input_id") == oid and er.get("gen") == ogn
                du, _ = kv(os.path.join(SD, "oia_duty_%s" % oid))
                ok = ok and du is not None and du.get("gen") == ogn
                u2, _ = kv(up)
                if u2 is None or u2.get("gen") != ogn:
                    app("oia_publish.log", "%s CLEANUP kind=updating owner_id=%s owner_gen=%s action=skip by=G1" % (iso(), oid, ogn))
                elif ok:
                    if put(os.path.join(SD, "oia_gen_ptr"), "input_id=%s\ngen=%s\nts=%s\n" % (oid, ogn, now_us())):
                        rm(up)
                    app("oia_publish.log", "%s CLEANUP kind=updating owner_id=%s owner_gen=%s action=complete by=G1" % (iso(), oid, ogn))
                else:
                    put(os.path.join(ig, "oia_env_%s.fail" % oid),
                        "input_id=%s\ngen=%s\npublished=1\nreason=partial\nts=%s\n" % (oid, ogn, now_us()))
                    rm(envp)
                    rm(up)
                    app("oia_publish.log", "%s CLEANUP kind=updating owner_id=%s owner_gen=%s action=discard by=G1" % (iso(), oid, ogn))
                maxg = int(ogn)
            else:
                rm(up)
                app("oia_publish.log", "%s CLEANUP kind=updating owner_id=%s owner_gen=%s action=discard reason=malformed by=G1"
                    % (iso(), oid or "-", ogn or "-"))
        ptr = read_ptr()
        pid = ptr[0] if ptr else ""
        pg = max(int(ptr[1]) if ptr else 0, maxg)
        ids = []
        try:
            names = os.listdir(ig)
        except Exception:
            names = []
        for n in names:
            if not (n.startswith("oia_env_") and n.endswith(".fail")):
                continue
            fl, _ = kv(os.path.join(ig, n))
            if fl is None or fl.get("published") != "0":
                continue
            ii = fl.get("input_id", "")
            if ID_RX.fullmatch(ii):
                ids.append(ii)
        ids.sort(key=epoch_of)
        last = None
        for ii in ids:
            if not pid or epoch_of(ii) > epoch_of(pid):
                pg += 1
                put(os.path.join(ig, "oia_env_%s.fail" % ii),
                    "input_id=%s\ngen=%d\npublished=1\nreason=lock_timeout\nts=%s\n" % (ii, pg, now_us()))
                put(os.path.join(SD, "oia_gen_ptr"), "input_id=%s\ngen=%d\nts=%s\n" % (ii, pg, now_us()))
                pid, last = ii, (ii, pg)
                app("oia_publish.log", "%s CLEANUP kind=lockfail input_id=%s gen=%d action=publish_fail by=G1" % (iso(), ii, pg))
            else:
                put(os.path.join(ig, "oia_env_%s.fail" % ii),
                    "input_id=%s\ngen=\npublished=1\nreason=lock_timeout_superseded\nts=%s\n" % (ii, now_us()))
                app("oia_publish.log", "%s CLEANUP kind=lockfail input_id=%s gen=- action=superseded by=G1" % (iso(), ii))
        if last is not None:
            # 실패 상태 세대 게시 — 요구 표식도 같은 잠금 안에서 그 입력으로 맞춘다(포인터는 뒤 입력·구 요구는 앞 입력인 혼합 상태 방지)
            oi = compute_oi()
            ts = time.time()
            put(os.path.join(SD, "ointaug_required"), "%.6f" % ts)
            if oi:
                put(os.path.join(SD, "oi_required"), "%.6f" % ts)
            else:
                rm(os.path.join(SD, "oi_required"))
            put(os.path.join(SD, "entry_required"), "input_id=%s\ngen=%d\nkind=real\noi=%d\n" % (last[0], last[1], oi))
            app("oia_publish.log", "%s CLEANUP kind=lockfail input_id=%s gen=%d action=require_sync by=G1" % (iso(), last[0], last[1]))
        return True
    finally:
        try:
            os.close(fd)
        except Exception:
            pass


def sync_state(ptr):
    """('updating'|'unpub_fail'|None, 정리 필요 여부)."""
    up = os.path.join(SD, "oia_updating")
    if os.path.isfile(up):
        n = mtime_ns(up)
        age = (time.time_ns() - n) / 1e9 if n is not None else 0.0
        return "updating", age > STALE_S
    ig = os.path.join(SD, "ingress")
    try:
        names = os.listdir(ig)
    except Exception:
        return None, False
    pe = epoch_of(ptr[0]) if ptr else -1
    for n in names:
        if not (n.startswith("oia_env_") and n.endswith(".fail")):
            continue
        fl, _ = kv(os.path.join(ig, n))
        if fl is None or fl.get("published") != "0":
            continue
        ii = fl.get("input_id", "")
        if ID_RX.fullmatch(ii) and epoch_of(ii) > pe:
            return "unpub_fail", True
    return None, False


def lite_mtime():
    """[OIA-HYBRID] 경량 증표 oia_lite_invoked 가 유효하면 그 mtime(ns), 아니면 0. 게이트 bash 판정(lite_valid)과 같은 뜻이다.
    일반 파일·비링크 AND ointaug_required 가 그보다 새것이 아님 AND oia_full_loaded 유효
    (일반 파일·비링크, SKILL.md 보다 새것 — 본문 없으면 무효, oia_ctx_reset 이 있으면 그보다 엄격히 새것)."""
    import stat as _st  # 지연 import

    def _reg(p):
        try:
            s = os.lstat(p)
        except Exception:
            return None
        return s if _st.S_ISREG(s.st_mode) else None

    lt, fl = _reg(os.path.join(SD, "oia_lite_invoked")), _reg(os.path.join(SD, "oia_full_loaded"))
    if lt is None or fl is None:
        return 0
    req = mtime_ns(os.path.join(SD, "ointaug_required"))
    if req is not None and req > lt.st_mtime_ns:
        return 0
    try:
        here = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))  # bash 쪽 `cd <폴더> && pwd -P` 와 같은 기준
    except Exception:
        here = LIBS[0] if LIBS else ""
    try:
        sk = os.stat(os.path.realpath(os.path.join(here, "..", "..", "skills", "oia", "SKILL.md")))
    except Exception:
        return 0
    if not (_st.S_ISREG(sk.st_mode) and fl.st_mtime_ns > sk.st_mtime_ns):
        return 0
    rp = os.path.join(SD, "oia_ctx_reset")
    if os.path.lexists(rp):
        rs = _reg(rp)
        if rs is None or not fl.st_mtime_ns > rs.st_mtime_ns:
            return 0
    return lt.st_mtime_ns


def proof_ok(ptr):
    """현재 포인터 입력의 증표 인정 여부와 사유."""
    ii, gn = ptr
    why = "no_proof"
    d, dup = kv(os.path.join(SD, "oia_invoked"))
    if d is not None:
        if dup & {"input_id", "gen", "legacy"}:
            why = "invalid_proof"  # 신 증표 손상 — 무효(구 폴백은 실패 상태 입력일 때만, §3-9)
        elif d.get("input_id") == ii and d.get("gen") == gn and d.get("legacy") == "0":
            return True, "proof_oia"
    try:
        with open(os.path.join(SD, "oi_invoked"), encoding="utf-8") as f:
            if ("input_id=%s" % ii) in f.read().split():
                return True, "proof_alias_oi"
    except Exception:
        pass
    # [OIA-HYBRID] 경량 증표 — 이 입력의 것(input_id·gen 일치, mode=lite)이고 lite 유효일 때만 인정한다
    lk, ldup = kv(os.path.join(SD, "oia_lite_invoked"))
    if (lk is not None and not (ldup & {"input_id", "gen", "mode"}) and lk.get("input_id") == ii and lk.get("gen") == gn
            and lk.get("mode") == "lite" and lite_mtime()):
        return True, "proof_lite"
    ig = os.path.join(SD, "ingress")
    if os.path.isfile(os.path.join(ig, "oia_env_%s.fail" % ii)) and not os.path.isfile(os.path.join(ig, "oia_env_%s.json" % ii)):
        req = mtime_ns(os.path.join(SD, "ointaug_required"))
        prf = max(mtime_ns(os.path.join(SD, "ointaug_invoked")) or 0, mtime_ns(os.path.join(SD, "oia_invoked")) or 0)
        if req is None or prf >= req:
            return True, "proof_fail_legacy"
    return False, why


def legacy_pending(cat):
    req = mtime_ns(os.path.join(SD, "ointaug_required"))
    prf = max(mtime_ns(os.path.join(SD, "ointaug_invoked")) or 0, mtime_ns(os.path.join(SD, "oia_invoked")) or 0,
              lite_mtime())  # [OIA-HYBRID] 경량 증표(유효할 때만 0 아님)
    key = "L%d" % req if req is not None else "Lnone"
    if req is not None and prf < req:
        return True, key, "legacy_pend_ointaug"
    oreq = mtime_ns(os.path.join(SD, "oi_required"))
    oprf = mtime_ns(os.path.join(SD, "oi_invoked")) or 0
    if oreq is not None and oprf < oreq:
        return True, key, "legacy_pend_oi"
    return False, key, None


def routes_sha_now():
    for d in LIBS:
        p = os.path.join(d, "oia_routes.json")
        if os.path.isfile(p):
            try:
                with open(p, "rb") as f:
                    import hashlib  # 지연 import(판 4)
                    return hashlib.sha256(f.read()).hexdigest()
            except Exception:
                return ""
    return ""


def load_cands(ptr):
    ii, gn = ptr
    try:
        with open(os.path.join(SD, "oia_proof_%s.json" % ii), encoding="utf-8") as f:
            pr = json.load(f)
    except Exception:
        return None, None
    if not isinstance(pr, dict) or pr.get("input_id") != ii or pr.get("gen") != int(gn) or pr.get("route_ok") is not True:
        return None, None
    c = pr.get("entry_candidates")
    if not isinstance(c, list):
        return None, None
    return [str(x) for x in c], str(pr.get("routes_sha") or "")


def bump_reject(key):
    p = os.path.join(SD, "oia_reject_%s" % re.sub(r"[^A-Za-z0-9_-]", "", key or "none"))
    n = 0
    try:
        with open(p, encoding="utf-8") as f:
            n = int((f.readline() or "0").strip() or 0)
    except Exception:
        n = 0
    n += 1
    put(p, "%d\n" % n)
    return n


MSG = {
    "bind": "Skill('{skill}') 결합 충돌 — 실행 전에 새 사용자 입력이 게시돼 이 호출이 어느 입력의 것인지 정할 수 없다.\n조치: 같은 Skill('{skill}') 를 다시 호출하라(새 tool_use_id 로 새 결합이 생긴다).",
    "updating": "새 사용자 입력을 게시하는 중이다(oia_updating). 게시가 끝나기 전에는 복구 동작만 허용한다.\n조치: 잠시 뒤 Skill('oia') 를 호출하라.",
    "unpub_fail": "게시되지 않은 입력 실패 상태(.fail)가 세대 포인터보다 새롭다. 정리 전에는 복구 동작만 허용한다.\n조치: Skill('oia') 를 호출하거나 새 사용자 입력을 보내라.",
    "entry": "사용자 입력(입력번호 {iid})을 아직 Skill('oia') 로 처리하지 않았다. 입구 호출 전 실행 도구는 거절된다.\n조치: Skill('oia') 를 먼저 호출하라. 증표는 Skill 실행 직후 hook 이 쓰며 표식을 직접 쓰는 것으로는 풀리지 않는다.",
    "consistency": "{what} 는 이 입력의 라우팅 후보({cands})에 없다(최초 진입 정합).\n조치: Skill('oia') 의 라우팅 결정 후보 중 하나로 진입하라.",
    "prior": "Skill('oia') 뒤 확장 블록(9라벨) 텍스트가 아직 기록되지 않았다(블록 선행 축). 누락 라벨: {miss}.\n조치: 확장 블록 전체를 응답 텍스트로 먼저 출력한 뒤 다시 호출하라.",
}


def finish(axis, strength, reason, key, **fmt):
    # 거절 사유로 덮어써도 routes sha 표류 표시는 남긴다(계약 §3-5)
    prior = REC.get("reason") or ""
    REC["axis"], REC["reason"] = axis, reason + (";routes_sha_drift=1" if "routes_sha_drift=1" in prior else "")
    REC["decision"] = "block" if strength == "block" else "would_block"
    REC["reject_n"] = bump_reject(key)
    REC["prev_msg_id"] = prev_msg_id()
    fmt.setdefault("skill", REC.get("skill") or "")
    fmt.setdefault("iid", REC.get("input_id") or "-")
    if REC["decision"] == "block":
        lines = ["⛔ [F-OIA-G1] %s — %s" % (axis, TOOL)]
        try:
            lines.append(MSG[axis].format(**fmt))
        except Exception:
            lines.append(MSG.get(axis, ""))
        if REC["reject_n"] >= 2:
            lines.append("탈출구: 같은 입력에서 %d회 거절됐다. 일반 실행 도구는 계속 거절되며 Skill('oia')·복구 스킬(oinit·oresume·ofinish)·조회·AskUserQuestion·shutdown 응답만 허용된다."
                         % REC["reject_n"])
        lines.append("허용 중: Skill('oia')·복구 스킬·조회 도구·date·AskUserQuestion·shutdown 응답. 비상구: /ox 또는 새 사용자 입력.")
        sys.stderr.write("\n".join(lines) + "\n")
    done(2 if REC["decision"] == "block" else 0)


def done(rc=0):
    REC["elapsed_ms"] = round((time.monotonic() - T0) * 1000.0, 3)
    app("oia_ingress_gate.jsonl", json.dumps(REC, ensure_ascii=False, sort_keys=True))
    sys.exit(rc)


# ── [G1-CONT] 정합 축 정상 진행 인정·턴 중 1회 유예(판정 함수는 lib/oia_g1_policy.py) ──
def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return None


def grace_try(ptr):
    """턴 중 도착 입력의 첫 실행 도구 1회 유예. ointaug_midturn == ointaug_required 이고 oia_reject_grace_<id> 를 처음 만들 때만 True.
    모듈 적재 실패·판정 오류면 False(유예 없음 = 종전 동작)."""
    P = load_lib("oia_g1_policy")
    if P is None:
        return False
    try:
        if not P.grace_eligible(read_text(os.path.join(SD, "ointaug_midturn")), read_text(os.path.join(SD, "ointaug_required"))):
            return False
    except Exception:
        return False
    gp = os.path.join(SD, "oia_reject_grace_%s" % ptr[0])
    r = create_only(gp, "input_id=%s\ngen=%s\ntool_use_id=%s\nts=%s\n" % (ptr[0], ptr[1], TUID, now_us()))
    if r == "created":
        return True
    if r == "exists":
        REC["grace"] = "used"
    return False


def routes_path():
    for d in LIBS:
        p = os.path.join(d, "oia_routes.json")
        if os.path.isfile(p):
            return p
    return ""


def first_judge(cat, cands):
    """정합 축 최초 진입 판정 — lib/oia_g1_policy.judge_first. 모듈 적재·실행 실패면 종전 인라인 판정(폴백)."""
    P = load_lib("oia_g1_policy")
    if P is not None:
        try:
            pol = P.load_policy(routes_path())
            v, why = P.judge_first(cat, REC.get("skill") or "", cands, REC.get("state") or "", TI, SID, pol)
            if v in ("pass", "flag") and isinstance(why, str) and why:
                return v, why
        except Exception:
            pass
    if cat == "skill":
        return ("pass", "entry_first") if cand_token(REC.get("skill") or "") in cands else ("flag", "not_candidate")
    return ("pass", "spawn_candidate") if any(c.startswith("spawn:") for c in cands) else ("flag", "agent_not_candidate")


def main():
    cat = classify()
    REC["cat"] = cat
    ptr = read_ptr()
    # 1) 결합(Skill 전부) — Skill_gate 와 같은 내용 형식, create-only(추가01·추가09)
    if TOOL == "Skill" and TU_RX.fullmatch(TUID):
        bf = os.path.join(SD, "oia_bind_%s" % TUID)
        if ptr:
            body = "input_id=%s\ngen=%s\nlegacy=0\ntool_use_id=%s\n" % (ptr[0], ptr[1], TUID)
        else:
            er, _ = kv(os.path.join(SD, "entry_required"))
            body = "input_id=%s\ngen=\nlegacy=1\nreq_mtime=%s\noi_req_mtime=%s\nbase_mtime=%s\ntool_use_id=%s\n" % (
                (er or {}).get("input_id", ""), mt9(os.path.join(SD, "ointaug_required")), mt9(os.path.join(SD, "oi_required")),
                mt9(os.path.join(SD, "last_prompt_epoch")), TUID)
        r = create_only(bf, body)
        if r == "exists" and ptr:
            old, _ = kv(bf)
            o_ii, o_gn = (old or {}).get("input_id", ""), (old or {}).get("gen", "")
            if (o_ii, o_gn) != (ptr[0], ptr[1]):
                app("oia_bind.log", "%s BIND_CONFLICT gate=G1 tool_use_id=%s old=%s/%s new=%s/%s skill=%s"
                    % (iso(), TUID, o_ii, o_gn, ptr[0], ptr[1], REC.get("skill") or ""))
                REC["ptr_mode"], REC["input_id"], REC["gen"] = "ptr", ptr[0], int(ptr[1])
                finish("bind", MODE, "bind_conflict", ptr[0])
        elif r == "created" and hash(TUID) % 32 == 0:
            cut = time.time() - 86400
            try:
                for n in os.listdir(SD):
                    if n.startswith("oia_bind_"):
                        p = os.path.join(SD, n)
                        if os.stat(p).st_mtime < cut:
                            rm(p)
            except Exception:
                pass
    # 2) 복구 동작은 항상 통과
    if cat in RECOVERY_CATS:
        REC["ptr_mode"] = "ptr" if ptr else "legacy"
        if ptr:
            REC["input_id"], REC["gen"] = ptr[0], int(ptr[1])
        REC["reason"] = "recovery"
        done(0)
    # 3) 동기 상태(갱신 표식·미게시 .fail)
    sk, need_clean = sync_state(ptr)
    if sk and need_clean and MODE == "block":
        if cleanup():
            ptr = read_ptr()
            sk, need_clean = sync_state(ptr)
    if sk:
        REC["ptr_mode"] = "ptr" if ptr else "legacy"
        if ptr:
            REC["input_id"], REC["gen"] = ptr[0], int(ptr[1])
        finish(sk, MODE, "stale" if need_clean else "fresh", ptr[0] if ptr else "sync")
    # 4) 입구 축
    erp = os.path.join(SD, "entry_required")
    er, er_dup = kv(erp)
    if er is None:
        REC["ptr_mode"] = "none"
        REC["reason"] = "no_requirement"
        done(0)
    if ptr and not (er_dup & {"input_id", "gen"}) and er.get("input_id") == ptr[0] and er.get("gen") == ptr[1]:
        REC["ptr_mode"], REC["input_id"], REC["gen"] = "ptr", ptr[0], int(ptr[1])
        ok, why = proof_ok(ptr)
        if not ok:
            # [G1-CONT] 턴 중 입력 1회 유예(구 게이트 INTAUG3-MIDTURN 과 같은 조건). no_proof 에만, 입력당 1회
            if why == "no_proof" and grace_try(ptr):
                REC["reason"], REC["grace"] = "no_proof;midturn_grace", "granted"
                done(0)
            finish("entry", MODE, why, ptr[0], iid=ptr[0])
        REC["reason"] = why
    else:
        REC["ptr_mode"] = "legacy"
        pend, key, why = legacy_pending(cat)
        if pend:
            finish("entry", MODE, why, key, iid=(er.get("input_id") or "-"))
        REC["reason"] = "legacy_ok;no_candidates"
        done(0)
    ii = ptr[0]
    # 5) 정합 축(최초 진입 스킬만, §3-8)
    if cat in ("skill", "agent"):
        used = os.path.isfile(os.path.join(SD, "oia_entry_used_%s" % ii))
        cands, psha = load_cands(ptr)
        if cands is None:
            REC["reason"] = (REC["reason"] or "") + ";route_failopen"
            if cat == "skill" and not used:
                create_only(os.path.join(SD, "oia_entry_used_%s" % ii),
                            "input_id=%s\ngen=%s\nskill=%s\ntool_use_id=%s\nts=%s\nfailopen=1\n" % (ii, ptr[1], REC.get("skill") or "", TUID, now_us()))
        else:
            cur = routes_sha_now()
            if cur and psha and cur != psha:
                REC["reason"] = (REC["reason"] or "") + ";routes_sha_drift=1"
            usedp = os.path.join(SD, "oia_entry_used_%s" % ii)
            if used:
                # [G1-CONT] warn 첫 위반 뒤 체인(warned=1)은 정상 체인과 구분해 ;chain_warned 로 남긴다
                du, _ = kv(usedp)
                REC["reason"] = (REC["reason"] or "") + (";chain_warned" if (du or {}).get("warned") == "1" else ";chain")
            else:
                verdict, why = first_judge(cat, cands)
                if verdict != "pass":
                    # [G1-CONT] warn 모드만 첫 위반 뒤 체인 표식(warned=1)을 남겨 같은 입력의 뒤 호출을 다시 세지 않는다. block 은 표식 없음(종전)
                    if MODE == "warn":
                        create_only(usedp, "input_id=%s\ngen=%s\nskill=%s\ntool_use_id=%s\nts=%s\nwarned=1\n"
                                    % (ii, ptr[1], REC.get("skill") or "", TUID, now_us()))
                    if cat == "skill":
                        finish("consistency", MODE, why, ii, what="Skill('%s')" % (REC.get("skill") or ""), cands=", ".join(cands) or "-")
                    finish("consistency", MODE, why, ii, what="Agent(spawn)", cands=", ".join(cands) or "-")
                if cat == "skill":
                    create_only(usedp, "input_id=%s\ngen=%s\nskill=%s\ntool_use_id=%s\nts=%s\n" % (ii, ptr[1], REC.get("skill") or "", TUID, now_us()))
                REC["reason"] = (REC["reason"] or "") + ";" + why
    # 6) 블록 선행 축(N01·추가03)
    if PRIOR != "off":
        okp = os.path.join(SD, "oia_block_ok_%s" % ii)
        if os.path.isfile(okp):
            REC["reason"] = (REC["reason"] or "") + ";block_ok"
        else:
            J = load_lib("ointaug_judge")
            if J is None:
                REC["reason"] = (REC["reason"] or "") + ";no_judge"
            else:
                v = J.judge(data, J.FIRST_TAIL_BYTES, False)
                for _ in range(2):
                    if v[0] != "block":
                        break
                    time.sleep(RETRY_SLEEP)
                    v = J.judge(data, J.FIRST_TAIL_BYTES, False)
                if v[0] == "block":
                    finish("prior", PRIOR, "block_missing", ii, miss=", ".join(v[2]))
                if v[1] == "complete":
                    put(okp, "input_id=%s\ngen=%s\nsig=%s\nts=%s\n" % (ii, ptr[1], v[2] or "", now_us()))
                    REC["reason"] = (REC["reason"] or "") + ";block_complete"
                else:
                    REC["reason"] = (REC["reason"] or "") + ";judge_%s" % v[1]
    done(0)


try:
    main()
except SystemExit:
    raise
except Exception as ex:
    REC["decision"], REC["reason"] = "error", "%s: %s" % (type(ex).__name__, str(ex)[:200])
    REC["elapsed_ms"] = round((time.monotonic() - T0) * 1000.0, 3)
    app("oia_ingress_gate.jsonl", json.dumps(REC, ensure_ascii=False, sort_keys=True))
    sys.exit(0)
