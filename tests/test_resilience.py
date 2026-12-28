import pytest

from iris_scraper.scraper import (
    BASE_URL,
    build_page_url,
    is_transient_navigation_error,
    load_list_page,
    safe_content,
    safe_goto,
)

LIST_PAGE_1 = """
전체 2 건 현재 페이지 1/7
접수중
과학기술정보통신부 > 한국연구재단
2026년 한-캐나다 이공계 대학원생 연수프로그램 공모
공고번호 :과학기술정보통신부 공고 제2026-0696호 공고일자 :2026-06-22 공고상태 : 공고접수중 공모유형 :자유공모
"""

LIST_PAGE_2 = """
전체 2 건 현재 페이지 2/7
접수중
산업통상부 > 한국산업기술기획평가원
(수정) 2026년도 제3차 조선해양산업기술개발사업 신규지원 대상과제 공고
공고번호 :산업통상부 공고 제2026-433호 공고일자 :2026-06-15 공고상태 : 공고접수중 공모유형 :지정공모
"""

NAVIGATING_ERROR = Exception(
    "Page.content: Unable to retrieve content because the page is navigating and changing the content."
)


class FakePage:
    def __init__(self, contents=None, goto_errors=None, evaluate_result=None):
        self.url = "about:blank"
        self.contents = list(contents or [])
        self.goto_errors = list(goto_errors or [])
        self.goto_calls = []
        self.wait_calls = []
        self.evaluate_calls = []
        self.content_calls = 0
        self.evaluate_result = evaluate_result

    def goto(self, url, wait_until=None, timeout=None):
        self.goto_calls.append((url, wait_until, timeout))
        if self.goto_errors:
            err = self.goto_errors.pop(0)
            if err:
                raise err
        self.url = url

    def wait_for_load_state(self, state, timeout=None):
        self.wait_calls.append((state, timeout))

    def content(self):
        self.content_calls += 1
        if not self.contents:
            raise AssertionError("no content configured")
        item = self.contents.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def evaluate(self, script, arg=None):
        self.evaluate_calls.append((script, arg))
        return self.evaluate_result


def test_safe_goto_uses_domcontentloaded():
    page = FakePage()
    assert safe_goto(page, "https://example.test/page", retry_delay=0, settle_timeout_ms=100) is True
    assert page.goto_calls == [("https://example.test/page", "domcontentloaded", 60000)]
    # networkidle is only a best-effort settle, never the navigation condition.
    assert page.wait_calls == [("networkidle", 100)]


def test_safe_goto_retries_transient_timeout():
    page = FakePage(goto_errors=[Exception("Page.goto: Timeout 60000ms exceeded."), None])
    assert safe_goto(page, "https://example.test/page", retries=2, retry_delay=0, settle_timeout_ms=0) is True
    assert len(page.goto_calls) == 2


def test_safe_goto_returns_false_after_all_retries():
    page = FakePage(goto_errors=[Exception("Page.goto: Timeout 60000ms exceeded.")] * 2)
    assert safe_goto(page, "https://example.test/page", retries=1, retry_delay=0, settle_timeout_ms=0) is False
    assert len(page.goto_calls) == 2


def test_safe_content_retries_while_navigating():
    page = FakePage(contents=[NAVIGATING_ERROR, NAVIGATING_ERROR, "<html>ok</html>"])
    assert safe_content(page, retries=3, delay=0) == "<html>ok</html>"
    assert page.content_calls == 3
    assert ("domcontentloaded", 10000) in page.wait_calls


def test_safe_content_reraises_non_transient_error_without_retry():
    page = FakePage(contents=[RuntimeError("Target closed")])
    with pytest.raises(RuntimeError):
        safe_content(page, retries=3, delay=0)
    assert page.content_calls == 1


def test_is_transient_navigation_error():
    assert is_transient_navigation_error(NAVIGATING_ERROR) is True
    assert is_transient_navigation_error(Exception("Execution context was destroyed, most likely because of a navigation.")) is True
    assert is_transient_navigation_error(Exception("Page.goto: Timeout 60000ms exceeded.")) is False


def test_load_list_page_uses_page_index_url():
    page = FakePage(contents=[LIST_PAGE_2])
    assert load_list_page(page, 2, delay=0) is True
    assert [c[0] for c in page.goto_calls] == [build_page_url(2)]
    assert page.evaluate_calls == []


def test_load_list_page_falls_back_to_paginator_click():
    # pageIndex=2 URL still shows page 1, so the paginator click must be used.
    page = FakePage(contents=[LIST_PAGE_1, LIST_PAGE_2], evaluate_result={"clicked": True})
    assert load_list_page(page, 2, delay=0) is True
    assert [c[0] for c in page.goto_calls] == [build_page_url(2), BASE_URL]
    assert len(page.evaluate_calls) == 1
    assert page.evaluate_calls[0][1] == 2


def test_load_list_page_returns_false_when_list_stays_empty():
    page = FakePage(contents=["<html><body>empty</body></html>", "<html><body>empty</body></html>"], evaluate_result={"clicked": False})
    assert load_list_page(page, 2, delay=0) is False
