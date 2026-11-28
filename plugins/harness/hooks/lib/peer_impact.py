# 변경 파일 목록(stdin)이 다른 프로젝트 세션에 영향을 주는 공용 자산인지 IMPACT/NONE 으로 판정하는 도우미
import re
import sys

# 공용 자산 경로 조각(절대·상대 경로 모두 매칭). hooks/tests 는 시험 자산이라 제외한다.
_IMPACT = [
    re.compile(r"(^|/)\.claude/hooks/(?!tests/)"),
    re.compile(r"(^|/)\.claude/skills/"),
    re.compile(r"(^|/)\.claude/settings[^/]*\.json$"),
    re.compile(r"(^|/)\.claude/scripts/"),
    re.compile(r"(^|/)CLAUDE\.md$"),
    re.compile(r"(^|/)MCP-Servers/oio-mcp-server/"),
]


# 배포 변경 목록 분류(C3 B4). 원본 배치(.claude/hooks 등)와 판 트리 배치(plugins/harness/hooks 등)를
# 모두 받는다. 실행 코드 폴더(hooks·lib·scripts·bin·mcp-servers)나 settings 파일이 바뀌면 IMPACT 다.
_DEPLOY_DIRS = {"hooks", "lib", "scripts", "bin", "mcp-servers"}
_DEPLOY_SETTINGS = re.compile(r"^settings[^/]*\.json$")


def classify_deploy(paths):
    """배포로 바뀌는 경로 목록이 다른 세션 실행에 영향을 주면 'IMPACT', 아니면 'NONE' 을 돌려준다."""
    for raw in paths or []:
        p = str(raw).strip().replace("\\", "/")
        if not p:
            continue
        parts = [x for x in p.split("/") if x and x != "."]
        if not parts:
            continue
        if _DEPLOY_SETTINGS.match(parts[-1]):
            return "IMPACT"
        for i, seg in enumerate(parts[:-1]):
            low = seg.lower()
            # hooks/tests 는 시험 자산이라 기존 판정과 같이 제외한다.
            if low == "hooks" and i + 1 < len(parts) and parts[i + 1] == "tests":
                break
            if low in _DEPLOY_DIRS or low == "mcp-servers" or seg == "MCP-Servers":
                return "IMPACT"
    return "NONE"


def main():
    for line in sys.stdin.read().splitlines():
        p = line.strip().replace("\\", "/")
        if p and any(r.search(p) for r in _IMPACT):
            print("IMPACT")
            return
    print("NONE")


if __name__ == "__main__":
    main()
