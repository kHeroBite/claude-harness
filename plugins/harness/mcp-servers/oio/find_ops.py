"""
find_ops.py — 파일/디렉토리 검색 모듈(외부 find 우선, os.walk 파이썬 폴백)

하네스 정본 전환 B10(D5): 탐색과 stat 은 외부 명령 `find -printf`(+`timeout`)로 하고,
결과 순서·필터·truncated 의미는 기존 os.walk 구현과 같게 파이썬에서 재구성한다.
외부 명령을 쓸 수 없거나(명령 없음·실행 오류·인자에 NUL) OIO_FIND_BACKEND=python 이면
기존 파이썬 구현(_file_find_impl)으로 간다. 응답 스키마는 바뀌지 않는다.
"""
import os
import shutil
import subprocess
import time
import fnmatch
from datetime import datetime
from typing import Optional

import security
from utils import acquire_worker_slot  # Layer 1 전역 worker slot (H-03)

# 마지막 호출이 실제로 쓴 경로("external"·"python") — 시험·진단용(응답 스키마에는 넣지 않는다)
LAST_BACKEND = ""

# find -printf 레코드: 자기 종류·따라간 종류·크기·mtime·깊이·시작점 기준 상대경로(NUL 구분 6필드)
_FIND_FMT = "%y\\0%Y\\0%s\\0%T@\\0%d\\0%P\\0"
_FIND_FIELDS = 6
_TIMEOUT_RCS = (124, 137)


def _backend() -> str:
    v = os.environ.get("OIO_FIND_BACKEND", "external").strip().lower()
    return "python" if v == "python" else "external"


def _mtime_from_find(s: str) -> float:
    """%T@ 문자열을 CPython st_mtime 과 같은 float 로(초 + 나노초×1e-9) 바꾼다."""
    if "." in s:
        sec, frac = s.split(".", 1)
        if sec.lstrip("-").isdigit() and frac.isdigit() and not sec.startswith("-"):
            return int(sec) + int((frac + "000000000")[:9]) * 1e-9
    return float(s)


def run_find(start: str, expr: list, timeout_seconds: float):
    """외부 find 를 실행해 레코드 목록과 상태를 돌려준다.

    반환 (records, status). status 는 "ok"·"timeout"·"unavailable".
    records 항목은 (자기 종류, 따라간 종류, 크기, mtime, 깊이, 상대경로) 이다.
    "unavailable" 이면 호출자는 파이썬 구현으로 돌아간다.
    """
    find_bin = shutil.which("find")
    timeout_bin = shutil.which("timeout")
    if not find_bin:
        return [], "unavailable"
    secs = max(1, int(timeout_seconds + 0.999))
    # -H: 시작 경로가 링크면 따라간다(os.walk·os.scandir 와 같다). '--' 뒤에 시작 경로를 둔다.
    argv = [find_bin, "-H", "--", security.ext_start_arg(start)] + list(expr)
    if timeout_bin:
        argv = [timeout_bin, "--kill-after=2", str(secs)] + argv
    if not security.ext_args_ok(argv):
        return [], "unavailable"
    env = dict(os.environ, LC_ALL="C")
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=secs + 5, env=env)
        out, rc = proc.stdout, proc.returncode
    except subprocess.TimeoutExpired as e:
        out, rc = (e.stdout or b""), 124
    except (OSError, ValueError):
        return [], "unavailable"
    if rc not in (0, 1) and rc not in _TIMEOUT_RCS:
        return [], "unavailable"
    parts = out.split(b"\0")
    n = (len(parts) - 1) // _FIND_FIELDS      # 끝의 불완전 레코드(시간 초과로 잘린 것)는 버린다
    records = []
    try:
        for i in range(n):
            y, yy, size, mt, depth, rel = parts[i * _FIND_FIELDS:(i + 1) * _FIND_FIELDS]
            records.append((y.decode("ascii"), yy.decode("ascii"), int(size),
                            _mtime_from_find(mt.decode("ascii")), int(depth), os.fsdecode(rel)))
    except (ValueError, UnicodeDecodeError):
        return [], "unavailable"
    return records, ("timeout" if rc in _TIMEOUT_RCS else "ok")


def children_map(records) -> dict:
    """상대경로 부모 → 자식 레코드 목록(find 출력 순서 = readdir 순서 유지)."""
    ch = {}
    for rec in records:
        parent, _, name = rec[5].rpartition("/")
        ch.setdefault(parent, []).append((name,) + rec)
    return ch


def _concurrency_limit_error(path: str) -> dict:
    return {
        "success": False,
        "error": "CONCURRENCY_LIMIT",
        "message": "oio worker slot 포화 (OIO_WORKER_MAX 초과) — 잠시 후 재시도",
        "path": path,
    }


def _fs_error(path: str, exc: Exception) -> dict:
    return {
        "success": False,
        "error": "FS_ERROR",
        "message": str(exc),
        "path": path,
    }


def file_find(
    path: str,
    pattern: str = "*",
    file_type: str = "",
    max_depth: int = -1,
    min_size: int = -1,
    max_size: int = -1,
    modified_after: str = "",
    modified_before: str = "",
    exclude: list = None,
    max_results: int = 500,
    timeout_seconds: float = 30.0,
) -> dict:
    """
    파일/디렉토리 검색. os.walk + fnmatch + os.stat 기반.

    반환: dict — items(list), truncated(bool) 포함.
    - outer wrapper: worker slot (timeout=2.0) + catch-all (BrokenPipe/ConnectionReset raise, 기타 FS_ERROR).
    - 본체: walk 루프 outer + dirs inner + files inner 3개 지점에서 deadline 주기 체크 (U-2-4).
    """
    global LAST_BACKEND
    try:
        with acquire_worker_slot(timeout=2.0) as acquired:
            if not acquired:
                return _concurrency_limit_error(path)
            if _backend() == "external":
                res = _file_find_external(
                    path, pattern, file_type, max_depth,
                    min_size, max_size, modified_after, modified_before,
                    exclude, max_results, timeout_seconds,
                )
                if res is not None:
                    LAST_BACKEND = "external"
                    return res
            LAST_BACKEND = "python"
            return _file_find_impl(
                path, pattern, file_type, max_depth,
                min_size, max_size, modified_after, modified_before,
                exclude, max_results, timeout_seconds,
            )
    except (BrokenPipeError, ConnectionResetError):
        raise
    except Exception as e:
        return _fs_error(path, e)


def _file_find_external(
    path: str,
    pattern: str,
    file_type: str,
    max_depth: int,
    min_size: int,
    max_size: int,
    modified_after: str,
    modified_before: str,
    exclude: list,
    max_results: int,
    timeout_seconds: float,
):
    """외부 find 로 탐색하고 os.walk(topdown, followlinks=False) 순서를 재구성한다. 쓸 수 없으면 None."""
    exclude_set = set(exclude or [])
    dt_after: Optional[datetime] = datetime.fromisoformat(modified_after) if modified_after else None
    dt_before: Optional[datetime] = datetime.fromisoformat(modified_before) if modified_before else None

    expr = ["-mindepth", "1"]
    if max_depth >= 0:
        expr += ["-maxdepth", str(max_depth + 1)]   # 깊이 max_depth 의 파일까지 보고된다
    names = []
    for n in sorted(exclude_set):
        if isinstance(n, str) and n and "/" not in n:
            names += ["-name", security.find_glob_escape(n), "-o"]
    if names:   # 제외 폴더는 내려가지 않는다(보고 여부는 아래 재구성에서 이름으로 다시 거른다)
        expr += ["(", "-type", "d", "("] + names[:-1] + [")", "-prune", ")", "-o"]
    expr += ["-printf", _FIND_FMT]
    records, status = run_find(path, expr, timeout_seconds)
    if status == "unavailable":
        return None
    ch = children_map(records)
    results = []
    stack = [("", path, 0)]
    while stack:
        rel, root, depth = stack.pop()
        ents = ch.get(rel, [])
        dirs = [e for e in ents if e[2] == "d"]          # os.walk 는 링크를 따라가 폴더 여부를 본다
        files = [e for e in ents if e[2] != "d"]
        if max_depth >= 0 and depth >= max_depth:
            dirs = []
        else:
            dirs = [e for e in dirs if e[0] not in exclude_set]
        if file_type in ("", "d"):
            for e in dirs:
                if not fnmatch.fnmatch(e[0], pattern):
                    continue
                full_path = os.path.join(root, e[0])
                mt = e[4]
                if e[1] == "l":                            # 폴더를 가리키는 링크 — os.stat(따라감) mtime
                    try:
                        mt = os.stat(full_path).st_mtime
                    except OSError:
                        continue
                mtime = datetime.fromtimestamp(mt)
                if dt_after and mtime < dt_after:
                    continue
                if dt_before and mtime > dt_before:
                    continue
                results.append({
                    "path": full_path,
                    "name": e[0],
                    "type": "d",
                    "size": 0,
                    "modified": mtime.isoformat(),
                })
                if len(results) >= max_results:
                    return {"items": results, "truncated": True}
        for e in files:
            ftype = "l" if e[1] == "l" else "f"
            if file_type and file_type != ftype:
                continue
            if not fnmatch.fnmatch(e[0], pattern):
                continue
            size = e[3]
            mtime = datetime.fromtimestamp(e[4])
            if min_size >= 0 and size < min_size:
                continue
            if max_size >= 0 and size > max_size:
                continue
            if dt_after and mtime < dt_after:
                continue
            if dt_before and mtime > dt_before:
                continue
            results.append({
                "path": os.path.join(root, e[0]),
                "name": e[0],
                "type": ftype,
                "size": size,
                "modified": mtime.isoformat(),
            })
            if len(results) >= max_results:
                return {"items": results, "truncated": True}
        for e in reversed(dirs):
            if e[1] != "l":                                # followlinks=False — 링크 폴더는 내려가지 않는다
                stack.append((e[6], os.path.join(root, e[0]), depth + 1))
    return {"items": results, "truncated": status == "timeout"}


def _file_find_impl(
    path: str,
    pattern: str,
    file_type: str,
    max_depth: int,
    min_size: int,
    max_size: int,
    modified_after: str,
    modified_before: str,
    exclude: list,
    max_results: int,
    timeout_seconds: float,
) -> dict:
    results = []
    exclude = exclude or []
    exclude_set = set(exclude) if exclude else set()
    base_depth = path.rstrip(os.sep).count(os.sep)
    deadline = time.monotonic() + timeout_seconds

    # 날짜 파싱
    dt_after: Optional[datetime] = None
    dt_before: Optional[datetime] = None
    if modified_after:
        dt_after = datetime.fromisoformat(modified_after)
    if modified_before:
        dt_before = datetime.fromisoformat(modified_before)

    truncated = False
    for root, dirs, files in os.walk(path, topdown=True, followlinks=False):
        if time.monotonic() > deadline:
            truncated = True
            break

        # max_depth 적용: 현재 경로 깊이 계산
        current_depth = root.rstrip(os.sep).count(os.sep) - base_depth
        if max_depth >= 0 and current_depth >= max_depth:
            dirs[:] = []
        else:
            # exclude 디렉토리 가지치기
            dirs[:] = [d for d in dirs if d not in exclude_set]

        # 디렉토리 항목 처리
        if file_type in ("", "d"):
            for d in dirs:
                # U-2-4: inner loop 주기 timeout 체크 (대형 디렉토리 block 방지)
                if time.monotonic() > deadline:
                    truncated = True
                    return {"items": results, "truncated": truncated}
                if not fnmatch.fnmatch(d, pattern):
                    continue
                full_path = os.path.join(root, d)
                try:
                    st = os.stat(full_path)
                except OSError:
                    continue
                mtime = datetime.fromtimestamp(st.st_mtime)
                if dt_after and mtime < dt_after:
                    continue
                if dt_before and mtime > dt_before:
                    continue
                results.append({
                    "path": full_path,
                    "name": d,
                    "type": "d",
                    "size": 0,
                    "modified": mtime.isoformat(),
                })
                if len(results) >= max_results:
                    return {"items": results, "truncated": True}

        # 심볼릭링크 + 파일 항목 처리
        entries = files
        if file_type == "l":
            entries = [
                f for f in files
                if os.path.islink(os.path.join(root, f))
            ]
        elif file_type == "f":
            entries = [
                f for f in files
                if not os.path.islink(os.path.join(root, f))
            ]

        for fname in entries:
            # U-2-4: inner loop 주기 timeout 체크 (대형 디렉토리 block 방지)
            if time.monotonic() > deadline:
                truncated = True
                return {"items": results, "truncated": truncated}
            if not fnmatch.fnmatch(fname, pattern):
                continue
            full_path = os.path.join(root, fname)
            try:
                is_link = os.path.islink(full_path)
                st = os.lstat(full_path) if is_link else os.stat(full_path)
            except OSError:
                continue

            ftype = "l" if is_link else "f"
            if file_type and file_type != ftype:
                continue

            size = st.st_size
            mtime = datetime.fromtimestamp(st.st_mtime)

            if min_size >= 0 and size < min_size:
                continue
            if max_size >= 0 and size > max_size:
                continue
            if dt_after and mtime < dt_after:
                continue
            if dt_before and mtime > dt_before:
                continue

            results.append({
                "path": full_path,
                "name": fname,
                "type": ftype,
                "size": size,
                "modified": mtime.isoformat(),
            })
            if len(results) >= max_results:
                return {"items": results, "truncated": True}

    return {"items": results, "truncated": truncated}
