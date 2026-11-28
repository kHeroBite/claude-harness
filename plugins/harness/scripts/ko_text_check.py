# 한국어 첫 줄 주석(header)과 콜론 종결 문장(colon-end)을 로케일 무관하게 검사하는 공용 CLI
"""사용: python3 -B ko_text_check.py header|colon-end <파일...>

header    : 첫 줄이 '# ' 로 시작하고 한글 음절(U+AC00~U+D7A3)을 1자 이상 포함하면 통과.
            첫 줄이 shebang('#!')이면 둘째 줄이 같은 조건을 만족해야 통과(CLAUDE.md '첫 줄 또는 디렉티브 직후').
colon-end : ``` 펜스 밖에서 '한글...한글:' 로 끝나는 줄을 FAIL <경로>:<행> 으로 출력한다.
rc        : 0=전부 통과, 1=하나라도 실패, 2=읽기 불가·UTF-8 디코드 실패·사용법 오류(1과 섞이면 2).
셸 문자 클래스(grep '[가-힣]')는 로케일에 따라 rc=2 가 되므로 이 도구의 python 정규식을 쓴다.
"""
import re
import sys

HANGUL = re.compile("[가-힣]")
COLON_END = re.compile("^[가-힣][^`]*[가-힣]:$")


def read_text(path):
    # BOM 은 첫 줄 판정에 섞이지 않도록 utf-8-sig 로 연다
    with open(path, encoding="utf-8-sig", newline="") as f:
        return f.read()


def check_header(path, text):
    if not text:
        return "빈 파일"
    lines = text.split("\n", 2)
    first = lines[0].rstrip("\r")
    # CLAUDE.md 신규 파일 헤더 규칙: 첫 줄 또는 디렉티브(shebang) 직후. shebang 이면 둘째 줄을 헤더로 본다.
    if first.startswith("#!"):
        if len(lines) < 2:
            return "shebang 뒤 헤더 줄 없음"
        first = lines[1].rstrip("\r")
        if first.startswith("#!"):
            return "shebang 뒤 둘째 줄도 shebang"
        if not first.startswith("# "):
            return "shebang 뒤 둘째 줄이 '# ' 주석이 아님"
        if not HANGUL.search(first):
            return "shebang 뒤 둘째 줄 주석에 한글 없음"
        return None
    if not first.startswith("# "):
        return "첫 줄이 '# ' 주석이 아님"
    if not HANGUL.search(first):
        return "첫 줄 주석에 한글 없음"
    return None


def check_colon_end(path, text):
    bad = []
    fence = False
    for no, raw in enumerate(text.split("\n"), 1):
        line = raw.rstrip("\r")
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if not fence and COLON_END.match(line):
            bad.append(no)
    return bad


def main(argv):
    if len(argv) < 3 or argv[1] not in ("header", "colon-end"):
        print("사용: ko_text_check.py header|colon-end <파일...>")
        return 2
    mode = argv[1]
    fail = undet = False
    for path in argv[2:]:
        try:
            text = read_text(path)
        except (OSError, UnicodeDecodeError) as e:
            print("UNDET %s: %s" % (path, e.__class__.__name__))
            undet = True
            continue
        if mode == "header":
            why = check_header(path, text)
            if why:
                print("FAIL %s: %s" % (path, why))
                fail = True
        else:
            for no in check_colon_end(path, text):
                print("FAIL %s:%d" % (path, no))
                fail = True
    return 2 if undet else (1 if fail else 0)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="backslashreplace")
    except AttributeError:
        pass
    sys.exit(main(sys.argv))
