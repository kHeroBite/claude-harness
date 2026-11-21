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


def main():
    for line in sys.stdin.read().splitlines():
        p = line.strip().replace("\\", "/")
        if p and any(r.search(p) for r in _IMPACT):
            print("IMPACT")
            return
    print("NONE")


if __name__ == "__main__":
    main()
