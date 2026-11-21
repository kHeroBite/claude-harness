# MCP 서버 설정의 패키지 참조 고정 여부를 정적으로 판정하는 점검 도구
# 아이디어 출처 ref:ecc@d2ef2680594f:skills/mcp-dependency-review/SKILL.md
# (MIT, Copyright (c) 2026 Affaan Mustafa — 아이디어만 참고하고 판정 규칙은 새로 작성했다)
#
# 사용 python3 -B .claude/scripts/mcp_pin_audit.py --project <루트> [--json]
# 대상 <루트>/.mcp.json, <루트>/.claude/agents/*.md 머리말의 mcpServers, <루트>/.claude/settings*.json 의 mcpServers
# 파싱만 하고 어떤 명령도 실행하지 않는다. 점검 도구이므로 종료 코드는 항상 0 이다.
#
# 판정 의미
#   SAFE   정확 버전(또는 40자 커밋 sha)으로 고정됨
#   HIGH   버전 없음 · latest · 배포 태그(next 등)
#   MEDIUM 범위 지정(^ ~ >= 와일드카드 등)
#   REVIEW git+ 주소(커밋 고정 없음) · 로컬 경로 · 패키지 선택자로 해석 불가
# SAFE 는 직접 참조만 보증한다. 전이 의존성과 레지스트리 변조까지 보증하지 않는다.
import argparse
import glob
import json
import os
import re
import sys

try:
    import yaml  # 에이전트 머리말 해석용
except Exception:  # pragma: no cover - yaml 부재 환경
    yaml = None

# 정확 버전 (v 접두 허용, 사전배포 접미사 허용)
정확버전 = re.compile(r"^v?\d+\.\d+\.\d+([-+][0-9A-Za-z.\-+]*)?$")
# 배포 태그로 흔히 쓰이는 이름
배포태그 = {"latest", "next", "beta", "alpha", "canary", "rc", "dev", "nightly", "stable", "edge", "main", "master"}
범위문자 = re.compile(r"[\^~<>*|]|\bx\b|\bX\b|\s")
커밋40 = re.compile(r"^[0-9a-fA-F]{40}$")

# npx 류 실행기와 uvx 류 실행기
NPX류 = {"npx", "bunx"}
UVX류 = {"uvx"}
# 값을 따로 받는 npx 옵션
NPX_값옵션 = {"-p", "--package", "-c", "--call", "--registry", "--cache", "--userconfig", "-w", "--workspace"}
UVX_값옵션 = {"--from", "--with", "--python", "-p", "--index", "--index-url", "--extra-index-url", "--with-requirements"}


def _결과(서버, 출처, 선택자, 판정, 사유):
    return {"server": 서버, "source": 출처, "selector": 선택자, "result": 판정, "reason": 사유}


def _버전판정(버전):
    """버전 문자열 하나를 SAFE/HIGH/MEDIUM/REVIEW 로 분류한다. (판정, 사유)"""
    if 버전 is None or 버전 == "":
        return "HIGH", "버전이 지정되지 않음"
    if 정확버전.match(버전):
        return "SAFE", "정확 버전으로 고정"
    if 버전.lower() in 배포태그:
        return "HIGH", "배포 태그(%s)는 시간이 지나면 다른 내용을 가리킴" % 버전
    if 범위문자.search(버전) or re.match(r"^v?\d+(\.\d+)?(\.[xX*])?$", 버전):
        return "MEDIUM", "범위 또는 부분 버전(%s)이라 설치 시점마다 달라질 수 있음" % 버전
    return "REVIEW", "버전 형식을 해석할 수 없음(%s)" % 버전


def _npm선택자(spec):
    """npm 패키지 선택자 name[@ver] 를 (이름, 버전|None) 으로 쪼갠다."""
    if spec.startswith("@"):
        몸 = spec[1:]
        if "@" in 몸:
            이름, _, 버전 = 몸.partition("@")
            return "@" + 이름, 버전
        return spec, None
    if "@" in spec:
        이름, _, 버전 = spec.partition("@")
        return 이름, 버전
    return spec, None


def _py선택자(spec):
    """python 패키지 선택자(name==ver, name@ver, name>=ver, name)를 판정한다. (판정, 사유)"""
    m = re.match(r"^([A-Za-z0-9_.\-\[\]]+)\s*(==|===)\s*(\S+)$", spec)
    if m:
        return _버전판정(m.group(3))
    m = re.match(r"^([A-Za-z0-9_.\-\[\]]+)\s*(~=|>=|<=|>|<|!=)\s*(\S+)", spec)
    if m:
        return "MEDIUM", "범위 지정(%s)이라 설치 시점마다 달라질 수 있음" % (m.group(2) + m.group(3))
    if "@" in spec and not spec.startswith("git+"):
        _, _, 버전 = spec.partition("@")
        return _버전판정(버전)
    return "HIGH", "버전이 지정되지 않음"


def _git판정(spec):
    """git+ 주소를 판정한다. @<40자 sha> 로 끝나면 SAFE."""
    몸 = spec.split("#", 1)[0]
    # URL 의 userinfo(@) 와 구분하기 위해 마지막 '/' 뒤쪽에서만 @ 를 찾는다
    꼬리 = 몸.rsplit("/", 1)[-1]
    if "@" in 꼬리:
        ref = 꼬리.rsplit("@", 1)[1]
        if 커밋40.match(ref):
            return "SAFE", "40자 커밋 sha 로 고정"
        return "REVIEW", "git 참조(%s)가 커밋 sha 가 아님(브랜치·태그는 움직일 수 있음)" % ref
    return "REVIEW", "git 주소에 커밋 고정이 없음(기본 브랜치 최신을 받음)"


def _로컬경로인가(토큰):
    return (
        토큰.startswith(("/", "./", "../", "~"))
        or re.match(r"^[A-Za-z]:[\\/]", 토큰) is not None
        or 토큰.endswith((".py", ".js", ".mjs", ".cjs", ".sh", ".ts"))
    )


def _선택자_분류(스펙, 종류):
    """패키지 스펙 하나를 (판정, 사유) 로 분류한다. 종류는 'npm' 또는 'py'."""
    if 스펙.startswith("git+") or re.match(r"^(github:|git://)", 스펙):
        return _git판정(스펙)
    if _로컬경로인가(스펙):
        return "REVIEW", "로컬 경로 참조라 패키지 고정 대상이 아님"
    if 종류 == "npm":
        _, 버전 = _npm선택자(스펙)
        return _버전판정(버전)
    return _py선택자(스펙)


def _실행기_해석(command, args):
    """(종류, 실행기이름, 남은 args) 를 돌려준다. 패키지 실행기가 아니면 종류가 None."""
    기본 = os.path.basename(str(command)).lower()
    기본 = re.sub(r"\.(exe|cmd)$", "", 기본)
    args = [str(a) for a in (args or [])]
    # node <...>/npx-cli.js ... 꼴 (rea 형태)
    if 기본 in ("node", "nodejs") and args and os.path.basename(args[0]).lower() == "npx-cli.js":
        return "npm", "npx", args[1:]
    if 기본 in NPX류:
        return "npm", 기본, args
    if 기본 == "npm" and args[:1] == ["exec"]:
        return "npm", "npm exec", args[1:]
    if 기본 in ("pnpm", "yarn") and args[:1] == ["dlx"]:
        return "npm", 기본 + " dlx", args[1:]
    if 기본 in UVX류:
        return "py", 기본, args
    if 기본 == "uv" and args[:2] == ["tool", "run"]:
        return "py", "uv tool run", args[2:]
    if 기본 == "uv" and args[:1] == ["run"]:
        return "py", "uv run", args[1:]
    if 기본 == "pipx" and args[:1] == ["run"]:
        return "py", "pipx run", args[1:]
    return None, 기본, args


def 서버_판정(서버, 출처, command, args):
    """MCP 서버 한 개의 command/args 를 판정해 finding dict 를 돌려준다."""
    if not command:
        return _결과(서버, 출처, "", "REVIEW", "command 가 없어 해석 불가(원격 url 등 다른 방식일 수 있음)")
    종류, 실행기, 나머지 = _실행기_해석(command, args)
    if 종류 is None:
        # 패키지 실행기가 아니면 로컬 실행 파일이나 스크립트로 본다
        선택자 = " ".join([str(command)] + [str(a) for a in (args or [])][:1]).strip()
        return _결과(서버, 출처, 선택자, "REVIEW", "패키지 실행기가 아니라 로컬 명령·경로 참조(%s)이므로 고정 대상이 아님" % 실행기)

    값옵션 = NPX_값옵션 if 종류 == "npm" else UVX_값옵션
    패키지 = None
    from_값 = None
    i = 0
    while i < len(나머지):
        a = 나머지[i]
        if a == "--":
            if i + 1 < len(나머지) and 패키지 is None:
                패키지 = 나머지[i + 1]
            break
        if a.startswith("--") and "=" in a:
            키, _, 값 = a.partition("=")
            if 키 in ("--package",) and 패키지 is None and 종류 == "npm":
                패키지 = 값
            if 키 == "--from":
                from_값 = 값
            i += 1
            continue
        if a in 값옵션:
            if i + 1 < len(나머지):
                if a == "--from":
                    from_값 = 나머지[i + 1]
                elif a in ("-p", "--package") and 종류 == "npm" and 패키지 is None:
                    패키지 = 나머지[i + 1]
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        if 패키지 is None and from_값 is None:
            패키지 = a
        elif 패키지 is None:
            패키지 = a
        break
    # uvx --from X <명령> : 고정 대상은 --from 값이다
    대상 = from_값 if from_값 is not None else 패키지
    if 대상 is None:
        return _결과(서버, 출처, "", "REVIEW", "%s 인자에서 패키지 선택자를 찾지 못함" % 실행기)
    판정, 사유 = _선택자_분류(대상, 종류)
    return _결과(서버, 출처, 대상, 판정, 사유)


def _서버맵_점검(맵, 출처):
    결과 = []
    if not isinstance(맵, dict):
        return 결과
    for 이름, 설정 in 맵.items():
        if not isinstance(설정, dict):
            결과.append(_결과(str(이름), 출처, "", "REVIEW", "서버 설정이 객체가 아니라 해석 불가"))
            continue
        if "url" in 설정 and not 설정.get("command"):
            결과.append(_결과(str(이름), 출처, str(설정.get("url")), "REVIEW", "원격 url 서버라 패키지 고정 대상이 아님"))
            continue
        결과.append(서버_판정(str(이름), 출처, 설정.get("command"), 설정.get("args")))
    return 결과


def _json점검(경로, 출처):
    try:
        with open(경로, encoding="utf-8") as f:
            데이터 = json.load(f)
    except Exception as e:
        return [_결과("(파일)", 출처, "", "REVIEW", "JSON 해석 실패(%s)" % type(e).__name__)]
    if not isinstance(데이터, dict):
        return []
    return _서버맵_점검(데이터.get("mcpServers"), 출처)


def _머리말_추출(본문):
    """마크다운 맨 앞 --- ... --- 블록 텍스트를 돌려준다. 없으면 None."""
    줄들 = 본문.splitlines()
    if not 줄들 or 줄들[0].strip() != "---":
        return None
    for j in range(1, len(줄들)):
        if 줄들[j].strip() == "---":
            return "\n".join(줄들[1:j])
    return None


def _에이전트_점검(경로, 출처):
    try:
        with open(경로, encoding="utf-8") as f:
            본문 = f.read()
    except Exception as e:
        return [_결과("(파일)", 출처, "", "REVIEW", "읽기 실패(%s)" % type(e).__name__)]
    머리말 = _머리말_추출(본문)
    if not 머리말 or "mcpServers" not in 머리말:
        return []
    if yaml is None:
        return [_결과("(파일)", 출처, "", "REVIEW", "yaml 모듈이 없어 머리말 해석 불가")]
    try:
        데이터 = yaml.safe_load(머리말)
    except Exception as e:
        return [_결과("(파일)", 출처, "", "REVIEW", "머리말 YAML 해석 실패(%s)" % type(e).__name__)]
    블록 = (데이터 or {}).get("mcpServers") if isinstance(데이터, dict) else None
    결과 = []
    if isinstance(블록, dict):
        결과 += _서버맵_점검(블록, 출처)
    elif isinstance(블록, list):
        for 항목 in 블록:
            if isinstance(항목, dict):
                결과 += _서버맵_점검(항목, 출처)
            # 문자열 항목은 이미 정의된 서버 이름 참조라 고정 대상이 아니다
    return 결과


def 프로젝트_점검(루트):
    """프로젝트 루트의 모든 대상 파일을 점검해 finding 목록을 돌려준다."""
    결과 = []
    mcp = os.path.join(루트, ".mcp.json")
    if os.path.isfile(mcp):
        결과 += _json점검(mcp, ".mcp.json")
    for 경로 in sorted(glob.glob(os.path.join(루트, ".claude", "agents", "*.md"))):
        결과 += _에이전트_점검(경로, os.path.relpath(경로, 루트))
    for 경로 in sorted(glob.glob(os.path.join(루트, ".claude", "settings*.json"))):
        결과 += _json점검(경로, os.path.relpath(경로, 루트))
    return 결과


def main(argv=None):
    p = argparse.ArgumentParser(description="MCP 서버 설정의 패키지 참조 고정 여부 점검(실행 없이 파싱만)")
    p.add_argument("--project", required=True, help="점검할 프로젝트 루트")
    p.add_argument("--json", action="store_true", help="json 으로 출력")
    a = p.parse_args(argv)
    findings = 프로젝트_점검(a.project)
    if a.json:
        print(json.dumps({"findings": findings}, ensure_ascii=False, indent=2))
    else:
        for f in findings:
            print("[%s] %s (%s) %s — %s" % (f["result"], f["server"], f["source"], f["selector"], f["reason"]))
        건수 = {}
        for f in findings:
            건수[f["result"]] = 건수.get(f["result"], 0) + 1
        print("요약 " + " ".join("%s=%d" % (k, 건수[k]) for k in sorted(건수)) if findings else "요약 점검 대상 없음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
