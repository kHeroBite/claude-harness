#!/usr/bin/env python3
# 단계별 임시 폴더(work/tmp/<단계>[/<팀원>]) 경로를 돌려주고 만들고 비우는 도구
"""stage_tmp.py — path/ensure/check/clean/list. rc 0 정상, 2 사용법·단계·팀원 이름 거부, 3 세션·경로 거부.

--agent NAME 을 주면 work/tmp/<단계>/<NAME> 으로 팀원별 임시 폴더를 쓴다.
list --out PATH 는 순수 JSON 한 덩어리를 원자 저장한다(stdout 은 기존과 같다).
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile

ALLOWED_STAGES = ("plan", "dev", "test", "done")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def die(rc, msg):
    print(msg)
    sys.exit(rc)


def resolve_session(args):
    """세션 폴더 결정. 없으면 rc 3 (만들지 않음)."""
    if args.session:
        sess = os.path.abspath(args.session)
        if not UUID_RE.match(os.path.basename(sess.rstrip("/"))):
            die(3, "REJECT session_not_uuid %s" % sess)
    else:
        uuid = args.uuid or os.environ.get("PIPELINE_UUID", "")
        if not uuid or not UUID_RE.match(uuid):
            die(3, "REJECT session_unknown (--session/--uuid/PIPELINE_UUID 필요)")
        cfg = args.config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
        sess = os.path.join(os.path.abspath(cfg), "session-env", uuid)
        # 세션 폴더가 링크면 실체가 허용 루트(session-env 실폴더·하네스 홈 work/<ID>/env/<UUID>) 안인지
        # harness_paths.session_dir() 로 판정한다. --config-dir 가 환경과 다르면 모듈 기준이 달라 건너뛴다.
        if (os.path.islink(sess) and (not args.config_dir
                                      or os.path.abspath(args.config_dir)
                                      == os.path.abspath(os.environ.get("CLAUDE_CONFIG_DIR") or cfg))):
            hp = _load_harness_paths()
            if hp is not None:
                try:
                    hp.init(uuid=uuid)
                    hp.session_dir(uuid)
                except Exception:
                    die(3, "REJECT session_outside_roots %s" % sess)
    if not os.path.isdir(sess):
        die(3, "REJECT session_missing %s" % sess)
    return sess


def _load_harness_paths():
    """같은 배치의 hooks/lib/harness_paths.py 를 경로로 적재한다(없거나 실패하면 None)."""
    import importlib.util
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "hooks", "lib", "harness_paths.py")
    if not os.path.isfile(p):
        return None
    try:
        spec = importlib.util.spec_from_file_location("_st_harness_paths", p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    except Exception:
        return None


def check_stage(stage):
    if stage not in ALLOWED_STAGES:
        die(2, "REJECT stage=%s 허용 단계: %s" % (stage, ",".join(ALLOWED_STAGES)))


def check_agent(name):
    if name is not None and not NAME_RE.match(name):
        die(2, "REJECT agent_name=%s 허용 형식 %s" % (name, NAME_RE.pattern))


def inside(path, base):
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


def guard(sess, stage, agent=None):
    """work, work/tmp, work/tmp/<단계>[/<팀원>] 이 심링크이거나 세션 밖이면 rc 3."""
    real_sess = os.path.realpath(sess)
    cur = sess
    parts = ("work", "tmp", stage) + ((agent,) if agent else ())
    for part in parts:
        cur = os.path.join(cur, part)
        if os.path.islink(cur) or (os.path.exists(cur) and not inside(os.path.realpath(cur), real_sess)):
            die(3, "REJECT symlink_or_escape %s" % cur)
    return os.path.join(sess, "work", "tmp", stage, *((agent,) if agent else ()))


def count_tree(root):
    """심링크는 1개로 세고 대상 크기는 더하지 않는다."""
    files, size = 0, 0
    for dp, dns, fns in os.walk(root, followlinks=False):
        for n in list(dns):
            p = os.path.join(dp, n)
            if os.path.islink(p):
                files += 1
                size += os.lstat(p).st_size
                dns.remove(n)
        for n in fns:
            files += 1
            try:
                size += os.lstat(os.path.join(dp, n)).st_size
            except OSError:
                pass
    return files, size


def cmd_path(a, sess):
    check_stage(a.stage)
    print(os.path.join(os.path.realpath(sess), "work", "tmp", a.stage, *((a.agent,) if a.agent else ())))
    return 0


def cmd_ensure(a, sess):
    check_stage(a.stage)
    d = guard(sess, a.stage, a.agent)
    os.makedirs(d, mode=0o700, exist_ok=True)
    guard(sess, a.stage, a.agent)
    print(os.path.realpath(d))
    return 0


def cmd_check(a, sess):
    real_sess = os.path.realpath(sess)
    target = os.path.realpath(a.target)
    for st in ALLOWED_STAGES:
        base = os.path.realpath(os.path.join(real_sess, "work", "tmp", st))
        if inside(target, base):
            print("OK %s" % st)
            return 0
    die(3, "REJECT outside %s" % a.target)


def _remove_entries(d):
    """d 안의 항목을 전부 지운다(d 자신은 남긴다). 심링크는 링크만 지운다."""
    for name in os.listdir(d):
        p = os.path.join(d, name)
        if os.path.islink(p) or not os.path.isdir(p):
            os.unlink(p)
        else:
            shutil.rmtree(p)


def cmd_clean(a, sess):
    check_stage(a.stage)
    d = guard(sess, a.stage, a.agent)
    if a.agent:
        # 그 팀원 폴더만 비운다. 다른 팀원 폴더와 단계 폴더는 그대로 둔다.
        f, s = count_tree(d) if os.path.isdir(d) else (0, 0)
        if os.path.isdir(d) and not a.dry_run:
            _remove_entries(d)
        print("%s stage=%s agent=%s %s=%d bytes=%d" % ("DRYRUN" if a.dry_run else "CLEANED", a.stage, a.agent,
                                                      "would_remove" if a.dry_run else "removed", f, s))
        return 0
    if not os.path.isdir(d):
        print("%s stage=%s %s=0%s" % ("DRYRUN" if a.dry_run else "CLEANED", a.stage,
                                       "would_remove" if a.dry_run else "removed",
                                       "" if a.dry_run else " bytes=0"))
        return 0
    files, size = 0, 0
    for name in os.listdir(d):
        p = os.path.join(d, name)
        if os.path.islink(p) or not os.path.isdir(p):
            files += 1
            try:
                size += os.lstat(p).st_size
            except OSError:
                pass
            if not a.dry_run:
                os.unlink(p)
        else:
            f, s = count_tree(p)
            files += f
            size += s
            if not a.dry_run:
                shutil.rmtree(p)
    if a.dry_run:
        print("DRYRUN stage=%s would_remove=%d bytes=%d" % (a.stage, files, size))
    else:
        print("CLEANED stage=%s removed=%d bytes=%d" % (a.stage, files, size))
    return 0


def _write_json_atomic(obj, out):
    """순수 JSON 한 덩어리를 같은 폴더의 임시 파일에 쓴 뒤 교체한다."""
    out = os.path.abspath(out)
    parent = os.path.dirname(out)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".stage_tmp_", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        die(3, "REJECT out_write %s %s" % (out, e))


def cmd_list(a, sess):
    stages, tf, tb = {}, 0, 0
    for st in ALLOWED_STAGES:
        d = guard(sess, st)
        if os.path.isdir(d):
            f, b = count_tree(d)
            ags = sum(1 for n in os.listdir(d)
                      if os.path.isdir(os.path.join(d, n)) and not os.path.islink(os.path.join(d, n)))
            stages[st] = {"exists": True, "files": f, "bytes": b, "agents": ags}
            tf += f
            tb += b
        else:
            stages[st] = {"exists": False, "files": 0, "bytes": 0, "agents": 0}
    obj = {"session": os.path.realpath(sess), "stages": stages, "total": {"files": tf, "bytes": tb}}
    if a.out:
        _write_json_atomic(obj, a.out)
    if a.json:
        print(json.dumps(obj, ensure_ascii=False))
    else:
        for st in ALLOWED_STAGES:
            s = stages[st]
            print("STAGE %s exists=%d files=%d bytes=%d" % (st, 1 if s["exists"] else 0, s["files"], s["bytes"]))
        print("TOTAL files=%d bytes=%d" % (tf, tb))
    return 0


def main():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--session")
    common.add_argument("--uuid")
    common.add_argument("--config-dir", dest="config_dir")
    p = argparse.ArgumentParser(description="단계별 임시 폴더 도구")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("path", "ensure"):
        s = sub.add_parser(name, parents=[common])
        s.add_argument("stage")
        s.add_argument("--agent")
    s = sub.add_parser("check", parents=[common])
    s.add_argument("target")
    s = sub.add_parser("clean", parents=[common])
    s.add_argument("stage")
    s.add_argument("--agent")
    s.add_argument("--dry-run", action="store_true", dest="dry_run")
    s = sub.add_parser("list", parents=[common])
    s.add_argument("--json", action="store_true")
    s.add_argument("--out")
    try:
        a = p.parse_args()
    except SystemExit as e:
        sys.exit(2 if e.code else 0)
    if a.cmd in ("path", "ensure", "clean"):
        check_stage(a.stage)
        check_agent(a.agent)
    sess = resolve_session(a)
    fn = {"path": cmd_path, "ensure": cmd_ensure, "check": cmd_check,
          "clean": cmd_clean, "list": cmd_list}[a.cmd]
    sys.exit(fn(a, sess))


if __name__ == "__main__":
    main()
