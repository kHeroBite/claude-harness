# web-fetch 가 실패하거나 본문이 짧을 때 헤드리스 chromium 으로 페이지를 열어 렌더된 본문 텍스트만 내는 웹 읽기 대체 도구(B11)
"""웹 읽기 대체 도구.

사용
    python3 -B .claude/scripts/web_read_fallback.py <URL> [--timeout-ms N] [--settle-ms N] [--min-chars N]
        [--max-chars N] [--json]

동작
    - web-fetch 가 실패했거나 본문이 200자 미만일 때만 쓴다. 이미 설치된 playwright chromium(헤드리스)으로 URL 을 열고
      스크립트가 그린 뒤의 body 텍스트를 공백 정리해 표준출력으로 낸다.
    - 읽기 전용이다. 클릭·입력·키 입력·폼 제출을 하지 않는다.
    - 로그인 폼이나 개인정보 입력 칸이 있으면 본문을 내지 않고 `form_detected`(rc=4)로 끝난다. 판정 범위는 모든 frame
      (iframe 포함)과 각 문서의 open shadow DOM 이다. 열기 직후 1회 판정하고, --settle-ms(기본 800) 동안 기다린 뒤
      다시 판정해 늦게 삽입된 폼도 잡고, 본문을 뽑은 직후 한 번 더 판정한다. 검색창(type=search) 입력은 대상이 아니다.
      closed shadow DOM 과 settle 이후에 삽입되는 폼은 볼 수 없다(한계).
    - 열기를 마친 뒤 주 문서가 다른 문서로 교체되거나(스크립트 이동·새로 고침, performance.timeOrigin 변화로 판별) 판정 중
      실행 문맥이 사라지면 본문을 내지 않고 `load_failed`(rc=2)로 끝난다. 같은 문서 안 이동(history.pushState·replaceState·
      location.hash)은 문서 교체가 아니므로 그대로 읽는다.
    - 브라우저가 없으면 설치를 시도하지 않고 `browser_missing` 과 설치 안내를 내고 끝난다.
    - 허용 스킴은 http·https·file 이다. 대화상자는 자동으로 닫고 내려받기는 받지 않는다.

출력
    성공 시 표준출력에 본문 텍스트(또는 --json 이면 {"url","title","chars","text"}). 오류는 표준오류에 `<코드>: <설명>` 한 줄.

rc 규약
    0 성공(본문 ≥ --min-chars) / 2 load_failed(열기 실패·시간 초과·문서 이동·문맥 소멸) / 3 browser_missing(playwright 또는
    chromium 없음) / 4 form_detected(로그인·개인정보 입력 폼) / 5 short_body(본문 < --min-chars, 본문은 그대로 출력)
    64 인자 오류
"""
import argparse
import json
import os
import re
import sys
import urllib.parse

RC_OK, RC_LOAD, RC_BROWSER, RC_FORM, RC_SHORT, RC_ARGS = 0, 2, 3, 4, 5, 64
INSTALL_HINT = ("설치 안내(자동 설치하지 않음): python3 -m pip install --user playwright 뒤 "
                "python3 -m playwright install chromium 을 사용자가 직접 실행한다")
# 로그인·개인정보 입력으로 보는 칸. 비밀번호 칸은 무조건, 그 밖에는 이름·autocomplete 가 계정·연락처·결제를 가리킬 때다.
# 한 frame 문서와 그 안의 open shadow root 를 따라 내려가며 읽기만 한다(요소 조작 없음).
FORM_JS = r"""() => {
  const sens = /(user|login|account|email|e-mail|mail|id$|^id|phone|tel|card|cc-|otp|ssn|birth|name)/i;
  const skip = ['hidden','submit','button','reset','image','search','checkbox','radio'];
  const hits = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot);
      if (!['INPUT','TEXTAREA','SELECT'].includes(el.tagName)) continue;
      const t = (el.getAttribute('type') || 'text').toLowerCase();
      if (skip.includes(t)) continue;
      const key = [el.getAttribute('name'), el.getAttribute('id'), el.getAttribute('autocomplete'),
                   el.getAttribute('placeholder')].join(' ');
      if (t === 'password' || t === 'email' || t === 'tel' || sens.test(key))
        hits.push(t + ':' + (el.getAttribute('name') || el.getAttribute('id') || '?'));
    }
  };
  walk(document);
  return hits;
}"""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("args_error: %s\n" % message)
        sys.exit(RC_ARGS)


class _Navigated(Exception):
    """열기 뒤 주 문서가 다른 문서로 이동했다."""


def err(code, msg):
    sys.stderr.write("%s: %s\n" % (code, msg))


def normalize(text):
    lines = [re.sub(r"[ \t ]+", " ", l).strip() for l in text.splitlines()]
    out, blank = [], False
    for l in lines:
        if not l:
            if not blank and out:
                out.append("")
            blank = True
            continue
        out.append(l)
        blank = False
    return "\n".join(out).strip()


def _first_line(e):
    s = str(e).strip()
    return s.splitlines()[0] if s else e.__class__.__name__


def read(url, timeout_ms, settle_ms):
    """(rc, payload). payload 는 성공 시 dict, 실패 시 오류 설명."""
    try:
        from playwright.sync_api import sync_playwright, Error as PwError
    except ImportError:
        return RC_BROWSER, "playwright 파이썬 패키지가 없다. " + INSTALL_HINT
    with sync_playwright() as p:
        exe = p.chromium.executable_path
        if not exe or not os.path.exists(exe):
            return RC_BROWSER, "chromium 실행 파일이 없다(%s). %s" % (exe, INSTALL_HINT)
        try:
            browser = p.chromium.launch(headless=True)
        except PwError as e:
            if "Executable doesn't exist" in str(e) or "playwright install" in str(e):
                return RC_BROWSER, "chromium 실행 파일이 없다. " + INSTALL_HINT
            return RC_LOAD, "브라우저 기동 실패: %s" % _first_line(e)
        try:
            ctx = browser.new_context(accept_downloads=False, java_script_enabled=True)
            page = ctx.new_page()
            page.on("dialog", lambda d: d.dismiss())
            try:
                page.goto(url, wait_until="load", timeout=timeout_ms)
            except PwError as e:
                return RC_LOAD, "페이지 열기 실패: %s" % _first_line(e)
            # 문서 교체 판별 기준. 같은 문서 안 이동(history.pushState·replaceState·location.hash)은 timeOrigin 이 그대로다.
            origin = {"t": None}

            def same_document():
                t = page.main_frame.evaluate("() => performance.timeOrigin")
                if origin["t"] is None:
                    origin["t"] = t
                if t != origin["t"]:
                    raise _Navigated()

            def check():
                """문서 교체 여부와 모든 frame 의 폼 판정. 교체면 _Navigated, 문맥 소멸이면 PwError 를 올린다."""
                same_document()
                hits = []
                for fr in list(page.frames):
                    if fr.is_detached():
                        continue
                    hits += ["%s%s" % ("" if fr == page.main_frame else "frame:", h) for h in fr.evaluate(FORM_JS)]
                same_document()
                return hits

            try:
                same_document()
                try:
                    page.wait_for_load_state("networkidle", timeout=min(5000, timeout_ms))
                except PwError:
                    pass
                hits = check()
                if not hits and settle_ms > 0:
                    page.wait_for_timeout(settle_ms)
                    hits = check()
                if not hits:
                    body = page.query_selector("body")
                    text = normalize(body.inner_text() if body else "")
                    title = page.title()
                    final_url = page.url
                    hits = check()
                if hits:
                    return RC_FORM, "로그인·개인정보 입력 칸 %d개(%s) — 입력하지 않고 중단한다" % (
                        len(hits), ", ".join(hits[:5]))
            except _Navigated:
                return RC_LOAD, "읽는 도중 주 문서가 다른 문서로 교체됐다(스크립트 이동·새로 고침) — 본문을 내지 않는다"
            except PwError as e:
                return RC_LOAD, "판정 중 페이지 문맥이 사라졌다: %s" % _first_line(e)
            return RC_OK, {"url": final_url, "title": title, "text": text}
        finally:
            try:
                browser.close()
            except PwError:
                pass


def main(argv=None):
    ap = _Parser(description="헤드리스 chromium 본문 읽기(웹 읽기 대체)")
    ap.add_argument("url")
    ap.add_argument("--timeout-ms", type=int, default=30000)
    ap.add_argument("--settle-ms", type=int, default=800)
    ap.add_argument("--min-chars", type=int, default=200)
    ap.add_argument("--max-chars", type=int, default=200000)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    scheme = urllib.parse.urlsplit(a.url).scheme.lower()
    if scheme not in ("http", "https", "file"):
        err("args_error", "허용 스킴은 http·https·file 이다: %r" % a.url)
        return RC_ARGS
    if a.timeout_ms < 1000 or a.settle_ms < 0 or a.min_chars < 0 or a.max_chars < 1:
        err("args_error", "timeout-ms≥1000, settle-ms≥0, min-chars≥0, max-chars≥1")
        return RC_ARGS
    rc, res = read(a.url, a.timeout_ms, a.settle_ms)
    if rc != RC_OK:
        err({RC_BROWSER: "browser_missing", RC_FORM: "form_detected", RC_LOAD: "load_failed"}.get(rc, "error"), res)
        return rc
    text = res["text"][:a.max_chars]
    if a.json:
        sys.stdout.write(json.dumps({"url": res["url"], "title": res["title"], "chars": len(text), "text": text},
                                    ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(text + "\n")
    if len(text) < a.min_chars:
        err("short_body", "본문 %d자 < %d자" % (len(text), a.min_chars))
        return RC_SHORT
    return RC_OK


if __name__ == "__main__":
    sys.exit(main())
