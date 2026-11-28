#!/usr/bin/env python3
# 이번 사이클 변경 파일 대비 HISTORY/DATABASE/PROJECT 문서 반영 여부를 판정하는 문서 갱신 게이트 코어
"""PreToolUse_docs_update_gate.sh 가 호출하는 판정 코어.

사용: docs_gate.py check --session-dir <D> --cwd <C> --phase finish|idle
출력: stdout 한 줄 JSON {"decision":"pass|warn|block","messages":[...],"code":[...],"schema":[...],"structural":[...]}
종료 코드: 항상 0 (판정 불가는 pass + 경고 — fail-open)

판정 규칙 (계획서 §3.2~§3.6):
  - 변경 집합 = git diff --name-status -M <base> (커밋분+미커밋분) ∪ 사이클 시작 이후 생긴 미추적 파일
  - base = rollback_hash(HEAD 조상일 때) → 사이클 시작 시각 이전 마지막 커밋 → 없으면 판정 불가
  - 코드 변경 ∧ HISTORY 미반영 → mode_history(기본 block)
  - 스키마 변경 ∧ DATABASE 미반영 → mode_database(기본 warn)
  - 파일 신설·삭제·이동 ∧ PROJECT 미반영 → mode_project(기본 warn)
  - plan root(<루트>/<canon.plan_root|plan>) 폴더와 그 index.json 이 모두 있을 때만 PLAN 판정(lib/canon_root.py plan_active,
    canon_root 가 없거나 실패하면 종전대로 폴더만 본다. plan_root 절대경로·'..' 는 거부해 PLAN 판정을 건너뛴다)
    (mode_plan, 기본 tier = finish(O3~O5) 차단·idle(O1/O2) 경고):
      (1) 이번 사이클 계획서 plans/oplan_*.md 의 `## 정본 참조` → `- 반영 예정:` 에 적힌 경로가 변경 집합에 없음 → 경로별 위반
      (2) 반영 예정 줄이 없는데 코드·구조 변경이 있고 plan root 하위 변경 0 → 위반
      `반영 예정: 해당 없음(사유)` 은 정상 경로(위반 아님, 사유 10자 이상일 때만 — 미달은 줄 없음과 동일). 사유 키 `PLAN:`.
  - 사유 파일 session-env/<UUID>/docs_update_waiver 의 `KEY: 사유`(10자+, 사이클 시작 이후 mtime)는 해당 위반 해제
  - 사이클 시작 시각 < enforce_after_epoch 이면 block 을 warn 으로 강등
"""
import fnmatch
import json
import posixpath
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(HERE, "docs_gate_config.json")

기본_설정 = {
    "mode_history": "block",
    "mode_database": "warn",
    "mode_project": "warn",
    "mode_plan": "tier",
    "enforce_after_epoch": 0,
}
기본_정본 = {"plan_root": "plan", "test_root": "test", "tools_root": "tools"}
사유_키 = ("HISTORY", "DATABASE", "PROJECT", "PLAN")

기본_무시_glob = [
    "**/logs/**", "**/__pycache__/**", "**/__pycache__", "*.pyc", "**/bin/**", "**/obj/**",
    "**/node_modules/**", ".claude/hooks/candidates/**", ".claude/hooks/backup/**",
    "**/_tmp*/**", "INFRA.md",
]
코드_확장자 = {
    ".cs", ".py", ".sh", ".ps1", ".ts", ".tsx", ".js", ".jsx", ".java", ".kt", ".go",
    ".rs", ".c", ".cpp", ".h", ".sql", ".xaml", ".razor", ".vue", ".css", ".html",
    ".csproj", ".sln",
}
기본_스키마_glob = ["*.sql", "**/migrations/**", "**/Migrations/**", "**/*Migration*"]
기본_문서 = {"history": "HISTORY.md", "database": "DATABASE.md", "project": "PROJECT.md"}
GIT_TIMEOUT = 3
사유_최소_길이 = 10
목록_표시_상한 = 10


def glob_일치(경로, 패턴):
    """fnmatch 기반 glob 판정. '**/' 접두는 루트 직속도 포함한다."""
    if fnmatch.fnmatch(경로, 패턴):
        return True
    if 패턴.startswith("**/") and fnmatch.fnmatch(경로, 패턴[3:]):
        return True
    return False


def 아무거나_일치(경로, 패턴들):
    return any(glob_일치(경로, p) for p in 패턴들)


def git(root, *args):
    """git 명령 실행. 실패·시간 초과 시 None.

    [D-24 2026-11-26] 이 모듈의 git 호출(status·diff·ls-files·log·rev-parse 등)은 전부 읽기 전용이다.
    --no-optional-locks 와 GIT_OPTIONAL_LOCKS=0 으로 색인 갱신용 index.lock 을 잡지 않게 해, 시간 초과로 죽어도 lock 이 남지 않는다.
    [d93 2026-11-28] D-93: 단 작업 트리 git diff 는 선택 잠금 끔과 무관하게 index.lock 을 잡는다(git 2.43 실측). 그래서 시간 초과는
    SIGTERM 먼저 보내 git 이 lock 을 지우게 하고 2초 뒤에만 SIGKILL 한다. 바깥 timeout 은 예비다.
    """
    try:
        r = subprocess.run(
            ["timeout", "-k", "2", str(GIT_TIMEOUT), "git", "--no-optional-locks", "-C", root, "-c", "core.quotepath=false"]
            + list(args),
            capture_output=True, timeout=GIT_TIMEOUT + 5, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.decode("utf-8", "replace")


def 설정_로드(경고):
    설정 = dict(기본_설정)
    경로 = os.environ.get("DOCS_GATE_CONFIG") or DEFAULT_CONFIG_PATH
    try:
        with open(경로, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            for k in 기본_설정:
                if k in d:
                    설정[k] = d[k]
    except FileNotFoundError:
        경고.append("게이트 설정 파일이 없어 기본값으로 판정합니다: " + 경로)
    except (OSError, ValueError) as e:
        경고.append("게이트 설정 파일 파싱 실패 — 기본값으로 판정합니다: %s (%s)" % (경로, e))
    for k in ("mode_history", "mode_database", "mode_project"):
        if 설정[k] not in ("block", "warn", "off"):
            설정[k] = 기본_설정[k]
    # mode_plan 은 tier(finish=O3~O5 차단, idle=O1/O2 경고)도 허용한다
    if 설정["mode_plan"] not in ("block", "warn", "off", "tier"):
        설정["mode_plan"] = 기본_설정["mode_plan"]
    try:
        설정["enforce_after_epoch"] = int(설정["enforce_after_epoch"])
    except (TypeError, ValueError):
        설정["enforce_after_epoch"] = 0
    return 설정


def 프로젝트_설정_로드(root, 경고):
    """<루트>/.harness/docs_gate.json(새 위치, BP) → 없으면 <루트>/.claude/docs_gate.json(옛 위치) — 배열은 기본값에 추가, enabled:false 면 전체 통과."""
    p = {"enabled": True, "code_globs": [], "schema_globs": [], "ignore_globs": [], "docs": dict(기본_문서),
         "canon": dict(기본_정본)}
    경로 = os.path.join(root, ".harness", "docs_gate.json")  # [D14-MONOREPO·BP 2026-11-26] 새 위치 우선
    if not os.path.isfile(경로):
        경로 = os.path.join(root, ".claude", "docs_gate.json")  # 옛 위치 폴백(이중 읽기)
    if not os.path.isfile(경로):
        return p
    try:
        with open(경로, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError("객체가 아님")
    except (OSError, ValueError) as e:
        경고.append("프로젝트 설정 %s 파싱 실패 — 덮어쓰기를 무시합니다 (%s)" % (os.path.relpath(경로, root), e))
        return p
    if d.get("enabled") is False:
        p["enabled"] = False
    for k in ("code_globs", "schema_globs", "ignore_globs"):
        v = d.get(k)
        if isinstance(v, list):
            p[k] = [str(x) for x in v if isinstance(x, str)]
    docs = d.get("docs")
    if isinstance(docs, dict):
        for k in 기본_문서:
            if isinstance(docs.get(k), str) and docs[k].strip():
                p["docs"][k] = docs[k].strip()
    canon = d.get("canon")
    if isinstance(canon, dict):
        for k in 기본_정본:
            v = canon.get(k)
            if isinstance(v, str) and v.strip() and not os.path.isabs(v.strip()) and ".." not in v.split("/"):
                p["canon"][k] = v.strip().strip("/")
    return p


def 사이클_시작_시각(session_dir):
    for 이름 in ("pipeline_start_time", os.path.join("evidence", "pipeline_start_time")):
        f = os.path.join(session_dir, 이름)
        if not os.path.isfile(f):
            continue
        try:
            with open(f, encoding="utf-8") as fh:
                c = fh.readline().strip()
            if c.isdigit():
                return int(c)
            return int(os.stat(f).st_mtime)
        except OSError:
            continue
    return None


def 기준_커밋(root, session_dir, pst):
    rh = os.path.join(session_dir, "rollback_hash")
    if os.path.isfile(rh):
        try:
            with open(rh, encoding="utf-8") as fh:
                h = fh.readline().strip()
        except OSError:
            h = ""
        if h and git(root, "cat-file", "-e", h + "^{commit}") is not None \
                and git(root, "merge-base", "--is-ancestor", h, "HEAD") is not None:
            return h, "rollback_hash"
    out = git(root, "rev-list", "-1", "--before=@%d" % pst, "HEAD")
    if out and out.strip():
        return out.strip(), "time"
    return None, ""


def 변경_집합(root, base, pst, 끝=None, 미추적=True):
    """[(상태문자, 경로)] — R 은 새 경로, 미추적은 A. 끝(커밋)을 주면 base..끝 커밋분만, 미추적=False 면 미추적 생략."""
    out = git(root, "diff", "--name-status", "-z", "-M", base, *([끝] if 끝 else []))
    if out is None:
        return None
    toks = out.split("\0")
    결과 = []
    i = 0
    while i < len(toks):
        st = toks[i]
        if not st:
            i += 1
            continue
        c = st[0]
        if c in ("R", "C"):
            if i + 2 >= len(toks):
                break
            결과.append((c, toks[i + 2]))
            i += 3
        else:
            if i + 1 >= len(toks):
                break
            결과.append((c, toks[i + 1]))
            i += 2
    unt = git(root, "ls-files", "-o", "--exclude-standard", "-z") if 미추적 else None
    if unt:
        for p in unt.split("\0"):
            if not p:
                continue
            try:
                if os.stat(os.path.join(root, p)).st_mtime >= pst:
                    결과.append(("A", p))
            except OSError:
                continue
    return 결과


def _자기_장부_경로(session_dir, pst):
    """[F-DOCS-WT 2026-11-19] 자기 세션 장부(file_ledger/ledger.1.jsonl·ledger.jsonl)의 이번 사이클(ts >= pst) 기록 경로 realpath 집합.

    읽는 규칙은 file_ledger.load_entries 와 같다(빈 줄·손상 줄·path 비문자열·ts 비숫자는 건너뛴다). 절대경로만 센다.
    장부가 없으면 빈 집합이고, 그러면 worktree 소유 증명이 실패해 종전(원본 단독) 판정이 된다.
    """
    결과 = set()
    if not session_dir:
        return 결과
    for 이름 in ("ledger.1.jsonl", "ledger.jsonl"):
        try:
            with open(os.path.join(session_dir, "file_ledger", 이름), encoding="utf-8", errors="replace") as fh:
                for 줄 in fh:
                    줄 = 줄.strip()
                    if not 줄:
                        continue
                    try:
                        e = json.loads(줄)
                    except ValueError:
                        continue
                    if not isinstance(e, dict) or not isinstance(e.get("path"), str) or not e["path"].startswith("/"):
                        continue
                    try:
                        ts = float(e.get("ts"))
                    except (TypeError, ValueError):
                        continue
                    if ts < pst:
                        continue
                    결과.add(os.path.realpath(e["path"]))
        except OSError:
            continue
    return 결과


def _하위인가(경로, 폴더):
    return 경로 == 폴더 or 경로.startswith(폴더 + os.sep)


def _worktree_거부_사유(w, root_main, 장부):
    """[F-DOCS-WT] 후보 worktree w(realpath)를 판정 저장소로 채택해도 되는가. None=채택, 아니면 거부 사유 토큰.

    4중 검증: toplevel 일치 · git-common-dir 이 원본과 같음 · 원본 worktree list 등록 · 자기 장부에 그 하위 쓰기 기록.
    원본 자신(self)과 없는 경로(missing)도 거부한다.
    """
    if not os.path.isdir(w):
        return "missing"
    top = git(w, "rev-parse", "--show-toplevel")
    if not top or os.path.realpath(top.strip()) != w:
        return "toplevel"
    공통 = [git(d, "rev-parse", "--path-format=absolute", "--git-common-dir") for d in (w, root_main)]
    if not all(공통) or os.path.realpath(공통[0].strip()) != os.path.realpath(공통[1].strip()):
        return "common_dir"
    등록 = set()
    for 줄 in (git(root_main, "worktree", "list", "--porcelain") or "").splitlines():
        if 줄.startswith("worktree "):
            등록.add(os.path.realpath(줄[len("worktree "):]))
    if w not in 등록:
        return "unregistered"
    if w == os.path.realpath(root_main):
        return "self"
    if not any(_하위인가(p, w) for p in 장부):
        return "no_ledger"
    return None


def _세션_worktree_선택(session_dir, root_main, 장부):
    """[F-DOCS-WT] 세션 worktrees.json 에서 main_root 가 원본과 같은 항목을 4중 검증해 통과한 첫 worktree(realpath)를 돌려준다.

    없거나 모두 거부되면 None(종전 원본 단독 판정 — 더 엄격한 쪽). 거부마다 WT_REJECT, 끝에 ROOT_SELECT 1줄을 남긴다.
    """
    rm = os.path.realpath(root_main)
    f = os.path.join(session_dir, "worktrees.json") if session_dir else ""
    if not f or not os.path.isfile(f):
        로그(session_dir, "ROOT_SELECT main=%s wt=- reason=no_worktrees_json" % rm)
        return None
    try:
        with open(f, encoding="utf-8") as fh:
            j = json.load(fh)
    except (OSError, ValueError):
        로그(session_dir, "WT_REJECT parse wt=-")
        로그(session_dir, "ROOT_SELECT main=%s wt=- reason=parse" % rm)
        return None
    후보 = []
    if isinstance(j, dict):
        for v in j.values():
            if not isinstance(v, dict):
                continue
            w, m = v.get("worktree"), v.get("main_root")
            if isinstance(w, str) and isinstance(m, str) and w.startswith("/") and os.path.realpath(m) == rm:
                w = os.path.realpath(w)
                if w not in 후보:
                    후보.append(w)
    사유 = "no_entry"
    for w in 후보:
        사유 = _worktree_거부_사유(w, rm, 장부)
        if 사유 is None:
            로그(session_dir, "ROOT_SELECT main=%s wt=%s reason=verified" % (rm, w))
            return w
        로그(session_dir, "WT_REJECT %s wt=%s" % (사유, w))
    로그(session_dir, "ROOT_SELECT main=%s wt=- reason=%s" % (rm, 사유))
    return None


def _원본_추가분(root_main, session_dir, pst, 장부):
    """[F-DOCS-WT] worktree 채택 시 원본에서 더할 변경. 실패하면 None(호출자가 종전 원본 단독 판정으로 되돌린다).

    - 원본 미커밋분 전부(git diff HEAD + 사이클 시작 이후 미추적). 장부와 무관하다 — 셸·codex 처럼 장부에 남지 않는 수정도 잡는다.
    - 원본 커밋분(base_main..HEAD) 중 자기 장부 이번 사이클 경로와 realpath 가 일치하는 것만. 다른 세션 커밋은 빠진다.
    """
    미커밋 = 변경_집합(root_main, "HEAD", pst)
    if 미커밋 is None:
        return None
    base_main, _출처 = 기준_커밋(root_main, session_dir, pst)
    if not base_main:
        return None
    커밋분 = 변경_집합(root_main, base_main, pst, 끝="HEAD", 미추적=False)
    if 커밋분 is None:
        return None
    rm = os.path.realpath(root_main)
    대조 = [(st, p) for st, p in 커밋분 if os.path.realpath(os.path.join(rm, p)) in 장부]
    로그(session_dir, "MAIN_UNCOMMITTED n=%d" % len(미커밋))
    로그(session_dir, "LEDGER_MAIN n=%d" % len(대조))
    return 미커밋 + 대조


def _경로_합집합(*목록들):
    """[(상태, 경로)] 목록들을 경로 기준으로 합친다(먼저 나온 상태 유지)."""
    본, 결과 = set(), []
    for 목록 in 목록들:
        for st, p in 목록:
            if p in 본:
                continue
            본.add(p)
            결과.append((st, p))
    return 결과


def _하위_프로젝트(cwd, top):
    """[D14-MONOREPO 2026-11-26] 모노레포 하위 프로젝트의 저장소 루트 기준 상대경로. 저장소 루트가 프로젝트면 "".

    cwd 에서 저장소 루트(top) 직전까지 올라가며 자체 .claude/ 폴더 또는 .harness/docs_gate.json 을 가진
    가장 가까운 폴더를 고른다(하위 프로젝트 이름 규칙과 같은 기준). cwd 가 top 밖이거나 실패하면 ""(종전 동작).
    """
    try:
        t = os.path.realpath(top)
        d = os.path.realpath(cwd)
    except (OSError, ValueError):
        return ""
    if d != t and not d.startswith(t + os.sep):
        return ""
    while d != t and d.startswith(t + os.sep):
        if os.path.isdir(os.path.join(d, ".claude")) or os.path.isfile(os.path.join(d, ".harness", "docs_gate.json")):
            return os.path.relpath(d, t).replace(os.sep, "/")
        d = os.path.dirname(d)
    return ""


def _프로젝트_기준_경로(변경, sub):
    """[D14-MONOREPO] 저장소 루트 기준 변경 경로를 하위 프로젝트 기준으로 바꾼다.

    프로젝트 안은 접두를 떼고(plan/x.md), 프로젝트 밖은 '../' 꼴 상대경로가 되어 프로젝트 문서·정본 경로와 겹치지 않는다
    (밖의 코드 변경도 코드 변경으로 계속 센다 — 종전보다 느슨해지지 않음).
    """
    if not sub:
        return 변경
    pre = sub + "/"
    return [(st, p[len(pre):] if p.startswith(pre) else posixpath.relpath(p, sub)) for st, p in 변경]


def 분류(변경, 프로젝트):
    무시 = 기본_무시_glob + 프로젝트["ignore_globs"]
    스키마_glob = 기본_스키마_glob + 프로젝트["schema_globs"]
    문서_경로 = set(프로젝트["docs"].values())
    code, schema, structural, 전체 = [], [], [], set()
    for st, p in 변경:
        전체.add(p)
        if 아무거나_일치(p, 무시):
            continue
        if p in 문서_경로:
            continue
        if 아무거나_일치(p, 프로젝트["code_globs"]) or os.path.splitext(p)[1].lower() in 코드_확장자:
            is_doc = False
            code.append(p)
        else:
            is_doc = p.lower().endswith(".md")
        if 아무거나_일치(p, 스키마_glob):
            schema.append(p)
        if st in ("A", "D", "R") and not is_doc:
            structural.append(p)
    return code, schema, structural, 전체


def 사유_로드(session_dir, pst, 경고):
    f = os.path.join(session_dir, "docs_update_waiver")
    if not os.path.isfile(f):
        return {}
    try:
        if os.stat(f).st_mtime < pst:
            경고.append("사유 파일 docs_update_waiver 가 이번 사이클 시작 이전 것이라 무시합니다(이전 사이클 사유 재사용 금지).")
            return {}
        with open(f, encoding="utf-8", errors="replace") as fh:
            줄들 = fh.read().splitlines()
    except OSError:
        return {}
    사유 = {}
    무효 = 0
    for 줄 in 줄들:
        if ":" not in 줄:
            if 줄.strip():
                무효 += 1
            continue
        k, v = 줄.split(":", 1)
        k = k.strip().upper()
        v = v.strip()
        if k in 사유_키 and len(v) >= 사유_최소_길이:
            사유[k] = v
        else:
            무효 += 1
    if 무효:
        경고.append("사유 파일 형식 무효 줄 %d개(키는 %s, 사유 %d자 이상)." % (무효, "/".join(사유_키), 사유_최소_길이))
    return 사유


def _정본참조_모듈():
    """같은 lib 의 plan_ref_gate 를 지연 import 한다. 실패하면 None(자체 파서로 대체)."""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import plan_ref_gate as m
        if callable(getattr(m, "최신_계획서", None)) and callable(getattr(m, "정본참조_파싱", None)):
            return m
    except Exception:  # import 실패는 자체 파서로 대체(fail-open)
        pass
    return None


def _canon_root_모듈():
    """같은 lib 의 canon_root(공용 루트·정본 해석기)를 지연 import 한다. 심볼릭 링크로 실행되면 실제 위치도 본다.
    실패하면 None(종전 폴백 — plan root 폴더만으로 판정)."""
    for d in (HERE, os.path.dirname(os.path.realpath(__file__))):
        if not os.path.isfile(os.path.join(d, "canon_root.py")):
            continue
        try:
            if d not in sys.path:
                sys.path.insert(0, d)
            import canon_root as m
            if callable(getattr(m, "resolve", None)):
                return m
        except Exception:  # import 실패는 종전 폴백(fail-open)
            pass
        return None
    return None


def 이번_계획서(session_dir, pst):
    """이번 사이클(mtime ≥ 시작 시각) 계획서 경로. oplan_<conv_id>.md 우선, review 제외. 없으면 None."""
    m = _정본참조_모듈()
    f = None
    if m is not None:
        try:
            f = m.최신_계획서(session_dir)
        except Exception:
            f = None
    if f is None:
        d = os.path.join(session_dir, "plans")
        cid = ""
        try:
            with open(os.path.join(session_dir, "conv_id"), encoding="utf-8") as fh:
                cid = fh.readline().strip()
        except OSError:
            pass
        if cid and "/" not in cid and os.path.isfile(os.path.join(d, "oplan_%s.md" % cid)):
            f = os.path.join(d, "oplan_%s.md" % cid)
        else:
            try:
                후보 = [os.path.join(d, n) for n in os.listdir(d)
                      if n.startswith("oplan_") and n.endswith(".md") and "review" not in n.lower()]
            except OSError:
                후보 = []
            최신_시각 = -1
            for c in 후보:
                try:
                    t = os.stat(c).st_mtime
                except OSError:
                    continue
                if t > 최신_시각:
                    f, 최신_시각 = c, t
    if not f:
        return None
    try:
        if os.stat(f).st_mtime < pst:
            return None
    except OSError:
        return None
    return f


def _경로_정규화(p):
    p = p.strip()
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


해당없음_사유_최소 = 10


def 해당없음_사유(값):
    """`해당 없음(사유)` 값에서 사유를 뽑는다. 사유가 10자 미만이면 None(해당 없음 미인정 = 줄 없음과 동일).

    공용 plan_ref_gate.해당없음_사유 가 있으면 그것을 쓰고, 없으면 같은 규칙(‘해당 없음’ 1회 제거 →
    앞뒤 괄호·대시·콜론·구두점·공백 제거 → 10자 이상)으로 직접 판정한다.
    """
    m = _정본참조_모듈()
    f = getattr(m, "해당없음_사유", None) if m is not None else None
    if callable(f):
        try:
            return f(값)
        except Exception:
            pass  # 공용 함수 예외 → 아래 같은 규칙
    if not isinstance(값, str):
        return None
    v = 값.replace("해당없음", "해당 없음")
    if "해당 없음" not in v:
        return None
    s = v.replace("해당 없음", "", 1).strip().strip("()（）[]-—–:：,.· ").strip()
    return s if len(s) >= 해당없음_사유_최소 else None


def _문서경로형(토큰):
    """자체 폴백 파서용 — plan_ref_gate._문서경로 와 같은 규칙(명령 토큰 제외)."""
    if not 토큰 or any(c.isspace() for c in 토큰) or 토큰.startswith("-"):
        return False
    if "://" in 토큰:  # URL 은 문서 경로가 아니다
        return False
    if any(c in 토큰 for c in "<>{}*?$"):  # 자리표시·글로브·변수 토큰(예: work/tmp/<단계>)은 문서 경로가 아니다
        return False
    if 토큰.startswith("/") and "/" not in 토큰[1:] and "." not in 토큰[1:]:
        return False  # '/oUpload' 같은 슬래시 명령
    if "/" in 토큰:
        return True
    _앞, 점, 확장 = 토큰.rpartition(".")
    # 확장자에 영문자가 1개 이상 있어야 한다('python3.12'·'v1.3.7' 제외)
    return bool(점) and 확장.isalnum() and 1 <= len(확장) <= 8 and any(c.isalpha() for c in 확장)


def 반영_예정_추출(계획서):
    """`## 정본 참조` 절의 `- 반영 예정:` 줄을 해석한다.

    반환: None(줄 없음) | ("none", 원문)(해당 없음) | ("paths", [경로…])
    """
    if not 계획서:
        return None
    try:
        with open(계획서, encoding="utf-8", errors="replace") as fh:
            본문 = fh.read()
    except OSError:
        return None
    m = _정본참조_모듈()
    if m is not None:
        try:
            d = m.정본참조_파싱(본문)
            if d is None:
                return None
            경로 = [_경로_정규화(p) for p in (d.get("반영예정") or []) if isinstance(p, str) and p.strip()]
            경로 = [p for p in 경로 if p and " " not in p]
            if 경로:
                return ("paths", 경로)
            if d.get("반영예정_해당없음") and 해당없음_사유(d["반영예정_해당없음"]):
                return ("none", 해당없음_사유(d["반영예정_해당없음"]))
            return None
        except Exception:
            pass  # 공용 파서 예외 → 자체 파서
    줄들 = 본문.splitlines()
    절_안 = False
    for 줄 in 줄들:
        s = 줄.strip()
        if s.startswith("## "):
            절_안 = s[3:].strip().startswith("정본 참조")
            continue
        if not 절_안:
            continue
        본문 = s.lstrip("-* ").strip()
        if not 본문.startswith("반영 예정"):
            continue
        값 = 본문[len("반영 예정"):].lstrip(" :：").strip()
        경로 = []
        # 값이 '해당 없음' 으로 시작하면 뒤따르는 백틱은 사유이지 경로가 아니다(공용 파서와 같은 규칙)
        조각 = [] if 값.replace("해당없음", "해당 없음").startswith("해당 없음") else 값.split("`")
        for i in range(1, len(조각), 2):
            p = 조각[i].strip()
            while p.startswith("./"):
                p = p[2:]
            if p and " " not in p and _문서경로형(p):
                경로.append(p.rstrip("/"))
        if 경로:
            return ("paths", 경로)
        if 해당없음_사유(값):
            return ("none", 해당없음_사유(값))
        return None
    return None


def _외부_경로_갱신됨(root, e, pst, session_dir):
    """[F-DOCS-EXT 2026-11-14] '반영 예정' 의 외부 경로(cwd 저장소 밖 절대경로)가 이번 사이클에 갱신됐는가.

    인정 조건(전부 충족): 원문이 '/' 로 시작하는 절대경로 · 경로 구간에 '..' 없음 · 원문 경로가 root 밖 · 실존하는 일반 파일 ·
    realpath 가 cwd 저장소(root) 밖 · 그 파일이 속한 git 저장소가 있고 toplevel·공통 git 디렉터리가 root 와 다름 ·
    그 저장소의 추적 파일 · 작업트리 변경이 있거나 사이클 시작(pst) 이후 커밋이 그 파일을 건드림.
    상대경로·'..' 탈출·디렉터리·저장소 밖 파일·미추적 파일·이전 사이클 갱신은 종전대로 누락이다.
    """
    if not isinstance(e, str) or not e.startswith("/") or ".." in e.split("/"):
        return False
    rr = os.path.realpath(root)
    for 기준 in {rr, os.path.normpath(root)}:
        ap = os.path.normpath(e)
        if ap == 기준 or ap.startswith(기준 + os.sep):
            return False  # 저장소 안 원문 경로(심볼릭 링크로 외부를 가리켜도)는 외부 경로가 아니다
    rp = os.path.realpath(e)
    if not os.path.isfile(rp):
        return False
    if rp == rr or rp.startswith(rr + os.sep):
        return False  # 같은 저장소 안은 기존 상대경로 대조 몫이다(이 함수 범위 밖)
    top = git(os.path.dirname(rp), "rev-parse", "--show-toplevel")
    if not top or not top.strip():
        return False
    et = os.path.realpath(top.strip())
    if et == rr:
        return False
    공통 = [git(d, "rev-parse", "--path-format=absolute", "--git-common-dir") for d in (rr, et)]
    if not all(공통) or os.path.realpath(공통[0].strip()) == os.path.realpath(공통[1].strip()):
        return False  # 같은 저장소의 다른 worktree 는 외부 저장소가 아니다
    rel = os.path.relpath(rp, et)
    if rel.startswith(".."):
        return False
    if git(et, "ls-files", "--error-unmatch", "--", rel) is None:
        return False
    갱신 = bool((git(et, "status", "--porcelain", "--", rel) or "").strip()) or \
        bool((git(et, "log", "-1", "--format=%H", "--since=@%d" % pst, "--", rel) or "").strip())
    if 갱신:
        로그(session_dir, "PLAN_EXTERNAL_ACCEPTED path=%s repo=%s" % (rp, et))
    return 갱신


def 실효_모드(모드, phase):
    if 모드 == "tier":
        return "block" if phase == "finish" else "warn"
    return 모드


def 로그(session_dir, 문장):
    if not session_dir or not os.path.isdir(session_dir):
        return
    try:
        d = os.path.join(session_dir, "logs")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "docs_gate.log"), "a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), 문장))
    except OSError:
        pass


def 줄임(목록):
    s = ", ".join(목록[:목록_표시_상한])
    if len(목록) > 목록_표시_상한:
        s += " 외 %d개" % (len(목록) - 목록_표시_상한)
    return s


def 판정(session_dir, cwd, phase):
    경고 = []
    결과 = {"decision": "pass", "messages": 경고, "code": [], "schema": [], "structural": []}

    def 통과(사유코드, 문장=None):
        if 문장:
            경고.append(문장)
        로그(session_dir, "PASS phase=%s %s" % (phase, 사유코드))
        결과["decision"] = "warn" if 문장 else "pass"
        return 결과

    설정 = 설정_로드(경고)
    top = git(cwd, "rev-parse", "--show-toplevel") if os.path.isdir(cwd) else None
    if not top:
        return 통과("NO_GIT")
    root = top.strip()
    sub = _하위_프로젝트(cwd, root)  # [D14-MONOREPO] 모노레포 하위 프로젝트(저장소 루트가 프로젝트면 "")
    프로젝트 = 프로젝트_설정_로드(os.path.join(root, sub) if sub else root, 경고)
    if not 프로젝트["enabled"]:
        return 통과("DISABLED_BY_PROJECT")
    pst = 사이클_시작_시각(session_dir)
    if pst is None:
        return 통과("NO_PST", "[docs_gate] 사이클 시작 시각 파일이 없어 문서 갱신 판정을 건너뜁니다.")
    # [F-DOCS-WT 2026-11-19] 세션 worktree 는 4중 검증을 통과할 때만 판정 저장소로 쓰고,
    # 원본은 미커밋분 전부 + 커밋분 중 자기 장부 대조분을 더한다. 어느 단계든 실패하면 종전(원본 단독) 판정이다.
    root_main = root
    장부 = _자기_장부_경로(session_dir, pst)
    root_wt = _세션_worktree_선택(session_dir, root_main, 장부)
    원본_추가 = []
    if root_wt:
        원본_추가 = _원본_추가분(root_main, session_dir, pst, 장부)
        if 원본_추가 is None:
            로그(session_dir, "WT_REJECT main_diff_fail wt=%s" % root_wt)
            root_wt, 원본_추가 = None, []
        else:
            root = root_wt
    base, base_src = 기준_커밋(root, session_dir, pst)
    if not base:
        return 통과("NO_BASE", "[docs_gate] 사이클 기준 커밋을 찾지 못해 문서 갱신 판정을 건너뜁니다.")
    변경 = 변경_집합(root, base, pst)
    if 변경 is None:
        return 통과("GIT_DIFF_FAIL", "[docs_gate] git diff 실패로 문서 갱신 판정을 건너뜁니다.")
    if 원본_추가:
        변경 = _경로_합집합(변경, 원본_추가)
    proj = os.path.join(root, sub) if sub else root  # [D14-MONOREPO] 문서·정본 기준 폴더(worktree 채택 시 그 안의 같은 하위 폴더)
    if sub:
        변경 = _프로젝트_기준_경로(변경, sub)
        로그(session_dir, "PROJECT_ROOT sub=%s proj=%s" % (sub, proj))
    code, schema, structural, 전체 = 분류(변경, 프로젝트)
    결과.update(code=code, schema=schema, structural=structural)

    점검 = [
        ("HISTORY", "history", code, "코드", 설정["mode_history"]),
        ("DATABASE", "database", schema, "스키마", 설정["mode_database"]),
        ("PROJECT", "project", structural, "파일 신설·삭제·이동", 설정["mode_project"]),
    ]
    사유 = None
    위반 = []
    for 키, 문서키, 대상, 이름, 모드 in 점검:
        if not 대상 or 모드 == "off":
            continue
        문서 = 프로젝트["docs"][문서키]
        if not os.path.isfile(os.path.join(proj, 문서)):
            continue
        if 문서 in 전체:
            continue
        if 사유 is None:
            사유 = 사유_로드(session_dir, pst, 경고)
        if 키 in 사유:
            로그(session_dir, "WAIVED %s %s" % (키, 사유[키]))
            경고.append("[docs_gate] %s 미반영을 사유 파일로 인정했습니다: %s" % (문서, 사유[키]))
            continue
        위반.append((키, 문서, 대상, 이름, 모드, None))

    # PLAN: plan root 정본 갱신 누락 (plan root 가 있을 때만)
    plan_root = 프로젝트["canon"]["plan_root"]
    plan_모드 = 실효_모드(설정["mode_plan"], phase)
    # [K6 TODO-004] 시작 조건 = canon_root.plan_active(plan root 폴더 AND index.json). 해석기 없음·실패는 종전(폴더만)
    plan_시작 = os.path.isdir(os.path.join(proj, plan_root))
    cr = _canon_root_모듈() if plan_모드 != "off" else None
    if cr is not None:
        try:
            해석 = cr.resolve(proj)
            if 해석.get("plan_root_invalid"):
                경고.append("[docs_gate] canon.plan_root 설정(%s)을 거부했습니다(절대경로·'..') — PLAN 판정을 건너뜁니다."
                          % 해석.get("plan_root"))
            plan_시작 = bool(해석.get("plan_active"))
            로그(session_dir, "CANON_ROOT plan_active=%s invalid=%s" % (plan_시작, bool(해석.get("plan_root_invalid"))))
        except Exception as e:  # 해석 실패는 종전 폴백
            로그(session_dir, "CANON_ROOT_FAIL %r" % (e,))
    if plan_모드 != "off" and plan_시작:
        plan_변경 = [p for p in 전체 if p == plan_root or p.startswith(plan_root + "/")]
        계획서 = 이번_계획서(session_dir, pst)
        예정 = 반영_예정_추출(계획서)
        plan_위반 = None
        if 예정 and 예정[0] == "none":
            로그(session_dir, "PLAN_NONE_DECLARED 사유=%s 계획서=%s" % (예정[1], 계획서))
        if 예정 and 예정[0] == "paths":
            # [F-DOCS-EXT 2026-11-14] 외부 저장소 정본 절대경로는 좁은 조건(_외부_경로_갱신됨)에서만 갱신으로 인정한다
            누락 = [e for e in 예정[1] if not any(p == e or p.startswith(e + "/") for p in 전체)
                    and not _외부_경로_갱신됨(root, e, pst, session_dir)]
            if 누락:
                plan_위반 = (누락, "[docs_gate] 계획서 `반영 예정` 문서 %d개(%s)가 이번 사이클에 갱신되지 않았습니다(<표시>). 계획서: %s"
                            % (len(누락), 줄임(누락), 계획서))
        elif 예정 is None and (code or structural) and not plan_변경:
            대상 = sorted(set(code + structural))
            plan_위반 = (대상, "[docs_gate] 코드·구조 변경 %d개(%s)가 있는데 계획서에 `반영 예정` 이 없고 %s/ 정본도 갱신되지 않았습니다(<표시>)."
                        % (len(대상), 줄임(대상), plan_root))
        if plan_위반:
            if 사유 is None:
                사유 = 사유_로드(session_dir, pst, 경고)
            if "PLAN" in 사유:
                로그(session_dir, "WAIVED PLAN %s" % 사유["PLAN"])
                경고.append("[docs_gate] %s/ 정본 미반영을 사유 파일로 인정했습니다: %s" % (plan_root, 사유["PLAN"]))
            else:
                위반.append(("PLAN", plan_root + "/", plan_위반[0], "정본", plan_모드, plan_위반[1]))

    강등 = pst < 설정["enforce_after_epoch"]
    차단 = False
    차단_키 = []
    for 키, 문서, 대상, 이름, 모드, 문장 in 위반:
        실효 = "warn" if (모드 == "block" and 강등) else 모드
        if 실효 == "block":
            차단 = True
            차단_키.append(키)
        표시 = "차단" if 실효 == "block" else "경고"
        if 문장:
            경고.append(문장.replace("<표시>", 표시))
        else:
            경고.append("[docs_gate] %s 변경 %d개(%s)가 있는데 %s 이(가) 이번 사이클에 반영되지 않았습니다(%s)."
                      % (이름, len(대상), 줄임(대상), 문서, 표시))
        로그(session_dir, "VIOLATION phase=%s key=%s mode=%s effective=%s n=%d base=%s(%s)"
             % (phase, 키, 모드, 실효, len(대상), base[:10], base_src))
    if 위반 and 강등 and any(v[4] == "block" for v in 위반):
        경고.append("[docs_gate] 이 사이클은 게이트 적용 시각 이전에 시작해 차단을 경고로 강등했습니다.")
    if 차단:
        waiver = os.path.join(session_dir, "docs_update_waiver")
        if [k for k in 차단_키 if k != "PLAN"]:
            경고.append("해소: odone_docs 로 해당 문서를 갱신하거나, 의도적 생략이면 %s 에 `HISTORY: 사유`(10자 이상) 형식으로 적은 뒤 다시 전이하세요. 우회 금지."
                      % waiver)
        if "PLAN" in 차단_키:
            경고.append("해소(PLAN): odone_docs 로 계획서 `반영 예정` 문서(또는 %s/ 하위 정본·index.json)를 갱신하거나, "
                      "갱신이 불필요하면 계획서 `## 정본 참조` 에 `- 반영 예정: 해당 없음(사유)` 를 적거나 %s 에 "
                      "`PLAN: 사유`(10자 이상) 한 줄을 적은 뒤 다시 전이하세요. 우회 금지." % (plan_root, waiver))
        결과["decision"] = "block"
    elif 위반 or 경고:
        결과["decision"] = "warn"
    else:
        결과["decision"] = "pass"
    로그(session_dir, "RESULT phase=%s decision=%s code=%d schema=%d structural=%d"
         % (phase, 결과["decision"], len(code), len(schema), len(structural)))
    return 결과


def main(argv):
    인자 = {"--session-dir": "", "--cwd": "", "--phase": "finish"}
    if not argv or argv[0] != "check":
        print(json.dumps({"decision": "pass", "messages": ["사용법: docs_gate.py check --session-dir D --cwd C --phase finish|idle"]}, ensure_ascii=False))
        return 0
    i = 1
    while i < len(argv):
        if argv[i] in 인자 and i + 1 < len(argv):
            인자[argv[i]] = argv[i + 1]
            i += 2
        else:
            i += 1
    try:
        결과 = 판정(인자["--session-dir"], 인자["--cwd"] or os.getcwd(), 인자["--phase"])
    except Exception as e:  # 판정 불가는 fail-open
        결과 = {"decision": "warn", "messages": ["[docs_gate] 판정 중 예외로 통과시킵니다: %r" % (e,)],
              "code": [], "schema": [], "structural": []}
        로그(인자["--session-dir"], "EXCEPTION %r" % (e,))
    print(json.dumps(결과, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
