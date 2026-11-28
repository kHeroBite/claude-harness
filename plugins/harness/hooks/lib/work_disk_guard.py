#!/usr/bin/env python3
# 세션 work 용량 notice 와 /mnt/c 여유를 판정해 경고·팀원 spawn 차단 JSON 을 내는 lib (F-WORK-DISK-GUARD, 항상 exit 0·fail-open)
"""입력: PreToolUse JSON(stdin). 출력: additionalContext 경고 JSON, 차단 시 permissionDecision=deny JSON, 아니면 빈 출력.

규칙
- /mnt/c 여유 < WARN(기본 15GB) 이면 Agent·빌드 명령에 경고, 일반 bash 는 10분 1회만 경고한다.
- /mnt/c 여유 < BLOCK(기본 10GB) 이고 Agent + team_name(팀원 spawn)이면 차단한다. 이름 없는 서브에이전트·빌드 명령은 경고만 한다.
- 자기 세션 logs/work_budget.json 이 30분 이내이고 level 이 warn·over 이면 notice 를 낸다(warn 30분·over 10분 스로틀, Agent 는 항상).
- 같은 세션(PIPELINE_UUID 일치) 빌드 프로세스가 3개 이상이면 빌드 명령에 경고만 한다.
- 측정 실패·예외는 통과. 다른 세션 폴더는 읽지 않고, 쓰기는 자기 세션 logs/ 의 wdg_last·wdg_budget_seen 뿐이다.
"""
import json
import os
import re
import shutil
import sys
import time

GIB = 1024 ** 3
DEFAULT_WARN_GB = 15.0
DEFAULT_BLOCK_GB = 10.0
BUDGET_MAX_AGE = 1800
THROTTLE = {"warn": 1800, "over": 600}
BUILD_CONCURRENT = 3
BUILD_RE = re.compile(r"cargo\s+(build|test|run|check|clippy)|dotnet\s+(build|publish|test)|npm\s+(ci|install|run\s+build)|gradle|msbuild")
UUID_RE = re.compile(r"[0-9a-fA-F-]{36}")


def fenv(name, default):
    try:
        v = float(os.environ.get(name, ""))
        return v if v > 0 else default
    except ValueError:
        return default


def emit(msg):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": msg}}, ensure_ascii=False))


def deny(msg):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": msg}}, ensure_ascii=False))


def free_bytes():
    inj = os.environ.get("WDG_FREE_GB")
    if inj:
        try:
            return float(inj) * GIB
        except ValueError:
            return None
    try:
        return float(shutil.disk_usage(os.environ.get("WDG_DISK_PATH") or "/mnt/c").free)
    except OSError:
        return None


def session_dirs(sid):
    """후보 세션 폴더 목록. HOME 쪽을 먼저, CLAUDE_CONFIG_DIR 가 다른 폴더면 그 쪽을 더한다(형식 검증은 그대로)."""
    e = os.environ.get("WDG_SESSION_DIR")
    if e:
        return [e]
    if not (sid and UUID_RE.fullmatch(sid)):
        return []
    home = os.path.join(os.path.expanduser("~"), ".claude")
    bases = [home]
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    if cfg and os.path.realpath(cfg) != os.path.realpath(home):
        bases.append(cfg)
    return [os.path.join(b, "session-env", sid) for b in bases]


def session_dir(sid):
    """work_budget.json 이 있는 후보 중 가장 최근 것의 세션 폴더. 둘 다 없으면 HOME 쪽(스로틀 파일도 거기에 쓴다)."""
    cands = session_dirs(sid)
    if not cands:
        return None
    best, best_m = None, -1.0
    for c in cands:
        try:
            m = os.stat(os.path.join(c, "logs", "work_budget.json")).st_mtime
        except OSError:
            continue
        if m > best_m:
            best, best_m = c, m
    return best or cands[0]


def count_builds(sid):
    root = os.environ.get("WDG_PROC_ROOT") or "/proc"
    want = ("PIPELINE_UUID=" + sid).encode()
    n = 0
    try:
        pids = [x for x in os.listdir(root) if x.isdigit()]
    except OSError:
        return 0
    for pid in pids:
        try:
            with open(os.path.join(root, pid, "environ"), "rb") as f:
                env = f.read(262144).split(b"\0")
            if want not in env:
                continue
            with open(os.path.join(root, pid, "cmdline"), "rb") as f:
                cmd = f.read(65536).replace(b"\0", b" ").decode("utf-8", "replace")
            if BUILD_RE.search(cmd):
                n += 1
        except OSError:
            continue
    return n


def read_budget(sdir, now):
    p = os.path.join(sdir, "logs", "work_budget.json")
    try:
        if now - os.stat(p).st_mtime > BUDGET_MAX_AGE:
            return None
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("level") not in ("warn", "over"):
        return None
    return d


def budget_message(d):
    lv = "상한 초과" if d.get("level") == "over" else "경고"
    notice = d.get("notice")
    if isinstance(notice, list) and notice:
        body = " ".join(str(x) for x in notice[:3])
    else:
        body = "세션 work 용량 수준이 %s 입니다." % lv
    return "⚠️ [work 용량 %s] %s 정리하려면 `python3 -B .claude/scripts/harness_cleanup.py --scope budget --uuid <세션UUID> --apply` 를 실행하십시오." % (lv, body)


def budget_due(sdir, level, is_agent, now):
    """Agent 는 항상, 그 밖에는 level 이 바뀌었거나 스로틀 시간이 지났을 때만 낸다. 낸 시각을 기록한다."""
    p = os.path.join(sdir, "logs", "wdg_budget_seen")
    due = True
    if not is_agent:
        try:
            with open(p, encoding="utf-8") as f:
                prev = json.load(f)
            if prev.get("level") == level and now - float(prev.get("ts", 0)) < THROTTLE.get(level, 1800):
                due = False
        except (OSError, ValueError, TypeError):
            due = True
    if due:
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"level": level, "ts": now}, f)
        except OSError:
            pass
    return due


def touch_last(sdir):
    p = os.path.join(sdir, "logs", "wdg_last")
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8"):
            pass
        os.utime(p, None)
    except OSError:
        pass


def main():
    data = json.load(sys.stdin)
    tool = str(data.get("tool_name") or "")
    ti = data.get("tool_input") or {}
    if not isinstance(ti, dict):
        ti = {}
    is_agent = tool in ("Agent", "Task")
    is_bash = tool == "Bash" or tool.endswith("bash_exec")
    if not (is_agent or is_bash):
        return
    cmd = str(ti.get("command") or ti.get("cmd") or "") if is_bash else ""
    is_build = bool(is_bash and BUILD_RE.search(cmd))
    sid = str(data.get("session_id") or "")
    sdir = session_dir(sid)
    warn_gb = fenv("WDG_WARN_GB", DEFAULT_WARN_GB)
    block_gb = fenv("WDG_BLOCK_GB", DEFAULT_BLOCK_GB)
    now = time.time()
    free = free_bytes()
    if free is not None and free < block_gb * GIB and is_agent and ti.get("team_name"):
        deny("🚫 [디스크 여유 부족] /mnt/c 여유가 %.1fGB 로 기준 %gGB 미만이라 팀원 spawn 을 차단했습니다. "
             "여유가 %gGB 이상으로 회복되면 자동으로 풀립니다. 정리 방법: "
             "(1) `/pdisk` 로 Windows 디스크 정리 후보를 확인해 허락한 항목을 지운다. "
             "(2) `python3 -B .claude/scripts/harness_cleanup.py --scope budget --uuid <세션UUID> --apply` 로 세션 work 의 끝난 팀원·재생성 폴더를 정리한다. "
             "이름 없는 서브에이전트와 빌드 명령은 차단하지 않습니다."
             % (free / GIB, block_gb, block_gb))
        return
    msgs = []
    plain_bash = is_bash and not is_build
    if free is not None and free < warn_gb * GIB:
        msgs.append("⚠️ [디스크 여유] /mnt/c 여유가 %.1fGB 로 경고 기준 %gGB 미만입니다. %gGB 미만이 되면 팀원 spawn 이 차단됩니다. "
                    "`/pdisk` 또는 harness_cleanup --scope budget 으로 정리하십시오." % (free / GIB, warn_gb, block_gb))
    if sdir:
        b = read_budget(sdir, now)
        if b and budget_due(sdir, b["level"], is_agent, now):
            msgs.append(budget_message(b))
        if is_build and sid and count_builds(sid) >= BUILD_CONCURRENT:
            msgs.append("⚠️ [동시 빌드] 이 세션의 빌드 프로세스가 %d개 이상 돌고 있습니다. 한 번에 하나씩 순서대로 빌드하면 디스크·부하를 줄일 수 있습니다(경고만)." % BUILD_CONCURRENT)
        if plain_bash:
            touch_last(sdir)
    if msgs:
        emit("\n".join(msgs))


try:
    main()
except Exception:
    pass
sys.exit(0)
