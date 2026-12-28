from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urljoin, urlencode, urlparse

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.iris.go.kr/contents/retrieveBsnsAncmBtinSituListView.do"

CSV_FIELDS = [
    "소관부처",
    "전문기관",
    "공고번호",
    "공고명",
    "공고일자",
    "접수기간",
    "사업담당자 연락처",
    "접수 개시 여부",
    "바로 가기 링크",
    "공고상태",
    "공모유형",
    "상세본문요약",
    "수집일시_UTC",
    "source_key",
]


@dataclass(frozen=True)
class Announcement:
    ministry: str
    agency: str
    notice_no: str
    title: str
    notice_date: str
    reception_period: str = ""
    contact: str = ""
    reception_started: str = ""
    link: str = BASE_URL
    status: str = ""
    competition_type: str = ""
    detail_summary: str = ""
    collected_at_utc: str = ""
    source_key: str = ""

    def to_row(self) -> dict[str, str]:
        return {
            "소관부처": self.ministry,
            "전문기관": self.agency,
            "공고번호": self.notice_no,
            "공고명": self.title,
            "공고일자": self.notice_date,
            "접수기간": self.reception_period,
            "사업담당자 연락처": self.contact,
            "접수 개시 여부": self.reception_started,
            "바로 가기 링크": self.link,
            "공고상태": self.status,
            "공모유형": self.competition_type,
            "상세본문요약": self.detail_summary,
            "수집일시_UTC": self.collected_at_utc,
            "source_key": self.source_key,
        }


def clean_text(value: str) -> str:
    value = value or ""
    value = value.replace("\u00a0", " ")
    value = value.replace("？", "-").replace("–", "-").replace("—", "-")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def make_key(notice_no: str, title: str, notice_date: str) -> str:
    raw = "|".join([clean_text(notice_no), clean_text(title), clean_text(notice_date)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def build_page_url(page: int) -> str:
    if page <= 1:
        return BASE_URL
    return BASE_URL + "?" + urlencode({"pageIndex": page})


def html_to_lines(html: str) -> list[str]:
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    lines = [clean_text(x) for x in soup.get_text("\n").splitlines()]
    return [x for x in lines if x]


def extract_total_pages(html: str) -> int:
    text = "\n".join(html_to_lines(html))
    m = re.search(r"현재\s*페이지\s*\d+\s*/\s*(\d+)", text)
    if m:
        return max(1, int(m.group(1)))
    m = re.search(r"전체\s*[\d,]+\s*건.*?현재\s*페이지\s*\d+\s*/\s*(\d+)", text)
    if m:
        return max(1, int(m.group(1)))
    return 1


def parse_list_records(html: str, page_url: str = BASE_URL) -> list[Announcement]:
    lines = html_to_lines(html)
    text = "\n".join(lines)
    collected_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    records: list[Announcement] = []

    pattern = re.compile(
        r"(?P<ministry>[^\n<>]{2,60}?)\s*>\s*(?P<agency>[^\n<>]{2,100}?)\n+"
        r"(?P<title>(?:(?!\n\s*공고번호\s*:).)+?)\n+"
        r"공고번호\s*:\s*(?P<notice_no>.*?)\s*공고일자\s*:\s*"
        r"(?P<notice_date>\d{4}-\d{2}-\d{2})\s*공고상태\s*:\s*"
        r"(?P<status>.*?)\s*공모유형\s*:\s*(?P<competition_type>[^\n]+)",
        re.DOTALL,
    )
    bad_prefixes = ("관련부처", "전문기관 홈페이지", "IRIS", "Home", "사업정보", "R&D정보", "소관부처 전체선택", "전문기관 전체선택")

    for m in pattern.finditer(text):
        ministry = clean_text(m.group("ministry"))
        agency = clean_text(m.group("agency"))
        title = clean_text(m.group("title"))
        notice_no = clean_text(m.group("notice_no"))
        notice_date = clean_text(m.group("notice_date"))
        status = clean_text(m.group("status"))
        competition_type = clean_text(m.group("competition_type"))
        if any(ministry.startswith(x) for x in bad_prefixes):
            continue
        if "전체선택" in ministry or "전체선택" in agency:
            continue
        if not notice_no or not title or not notice_date:
            continue
        if len(title) > 350:
            continue
        records.append(
            Announcement(
                ministry=ministry,
                agency=agency,
                notice_no=notice_no,
                title=title,
                notice_date=notice_date,
                reception_started="Y" if "접수중" in status else "N",
                link=page_url,
                status=status,
                competition_type=competition_type,
                collected_at_utc=collected_at,
                source_key=make_key(notice_no, title, notice_date),
            )
        )

    deduped: list[Announcement] = []
    seen: set[str] = set()
    for record in records:
        if record.source_key in seen:
            continue
        seen.add(record.source_key)
        deduped.append(record)
    return deduped


def first_match(patterns: list[str], text: str) -> str:
    for pat in patterns:
        m = re.search(pat, text, flags=re.I | re.M)
        if m:
            return clean_text(m.group(1))
    return ""


def parse_detail_fields(html: str) -> dict[str, str]:
    lines = html_to_lines(html)
    text = "\n".join(lines)
    joined = clean_text(" ".join(lines))

    period = first_match([
        r"접수\s*기간\s*[:：]?\s*([^\n]{6,120})",
        r"신청\s*기간\s*[:：]?\s*([^\n]{6,120})",
        r"연구개발계획서\s*접수기간\s*[:：]?\s*([^\n]{6,120})",
        r"공고\s*및\s*접수기간\s*[:：]?\s*([^\n]{6,120})",
    ], text)
    if not period:
        m = re.search(r"(20\d{2}[.\-/년]\s*\d{1,2}[.\-/월]\s*\d{1,2}[^\n]{0,80}?(?:까지|마감|18:00|17:00))", text)
        if m:
            period = clean_text(m.group(1))

    phones = sorted(set(re.findall(r"(?:0\d{1,2}-\d{3,4}-\d{4}|\d{4}-\d{4})", joined)))
    emails = sorted(set(re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", joined)))
    contact = "; ".join(phones + emails)

    # Keep a compact searchable detail text, excluding global menus as much as possible.
    useful = []
    keywords = ("접수", "신청", "담당", "문의", "연락", "공고", "기간", "주관", "전문기관")
    for line in lines:
        if any(k in line for k in keywords):
            if len(line) <= 220 and line not in useful:
                useful.append(line)
    summary = " | ".join(useful[:12])
    return {"period": period, "contact": contact, "summary": summary}



def normalize_iris_detail_link(raw: str, base_url: str = BASE_URL) -> str:
    """Return canonical IRIS detail URL only when non-empty ancmId exists."""
    raw = clean_text(raw)
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    absolute = urljoin("https://www.iris.go.kr", raw)
    parsed = urlparse(absolute)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    ancm_id = clean_text((qs.get("ancmId") or qs.get("ancm_id") or [""])[0])
    ancm_prg = clean_text((qs.get("ancmPrg") or qs.get("ancm_prg") or [""])[0])
    if not re.fullmatch(r"\d{3,}", ancm_id):
        return ""
    return "https://www.iris.go.kr/contents/retrieveBsnsAncmView.do?" + urlencode({"ancmId": ancm_id, "ancmPrg": ancm_prg or "ancmIng"})


def extract_iris_ancm_params(text: str) -> tuple[str, str]:
    text = text or ""
    url_pat = r"(?:https?://www\.iris\.go\.kr)?/contents/retrieveBsnsAncmView\.do\?[^\s'\"<>]+"
    for m in re.finditer(url_pat, text):
        parsed = urlparse(urljoin("https://www.iris.go.kr", m.group(0)))
        qs = parse_qs(parsed.query, keep_blank_values=True)
        ancm_id = clean_text((qs.get("ancmId") or qs.get("ancm_id") or [""])[0])
        ancm_prg = clean_text((qs.get("ancmPrg") or qs.get("ancm_prg") or [""])[0])
        if re.fullmatch(r"\d{3,}", ancm_id):
            return ancm_id, ancm_prg or "ancmIng"
    id_patterns = [
        r"name\s*=\s*['\"]ancmId['\"][^>]{0,300}?value\s*=\s*['\"]?(\d{3,})",
        r"value\s*=\s*['\"]?(\d{3,})['\"]?[^>]{0,300}?name\s*=\s*['\"]ancmId['\"]",
        r"id\s*=\s*['\"]ancmId['\"][^>]{0,300}?value\s*=\s*['\"]?(\d{3,})",
        r"value\s*=\s*['\"]?(\d{3,})['\"]?[^>]{0,300}?id\s*=\s*['\"]ancmId['\"]",
        r"ancmId\s*[:=]\s*['\"]?(\d{3,})",
        r"ancm_id\s*[:=]\s*['\"]?(\d{3,})",
        r"['\"]ancmId['\"]\s*[,=:]\s*['\"]?(\d{3,})",
    ]
    prg_patterns = [
        r"name\s*=\s*['\"]ancmPrg['\"][^>]{0,300}?value\s*=\s*['\"]?([A-Za-z0-9_\-]+)",
        r"value\s*=\s*['\"]?([A-Za-z0-9_\-]+)['\"]?[^>]{0,300}?name\s*=\s*['\"]ancmPrg['\"]",
        r"id\s*=\s*['\"]ancmPrg['\"][^>]{0,300}?value\s*=\s*['\"]?([A-Za-z0-9_\-]+)",
        r"value\s*=\s*['\"]?([A-Za-z0-9_\-]+)['\"]?[^>]{0,300}?id\s*=\s*['\"]ancmPrg['\"]",
        r"ancmPrg\s*[:=]\s*['\"]?([A-Za-z0-9_\-]+)",
        r"ancm_prg\s*[:=]\s*['\"]?([A-Za-z0-9_\-]+)",
        r"['\"]ancmPrg['\"]\s*[,=:]\s*['\"]?([A-Za-z0-9_\-]+)",
    ]
    ancm_id = ""
    ancm_prg = ""
    for pat in id_patterns:
        m = re.search(pat, text, flags=re.I | re.S)
        if m:
            ancm_id = clean_text(m.group(1))
            break
    for pat in prg_patterns:
        m = re.search(pat, text, flags=re.I | re.S)
        if m:
            ancm_prg = clean_text(m.group(1))
            break
    if re.fullmatch(r"\d{3,}", ancm_id):
        return ancm_id, ancm_prg or "ancmIng"
    for m in re.finditer(r"\(([^()]{0,500})\)", text):
        args = re.findall(r"['\"]([^'\"]+)['\"]", m.group(1))
        id_arg = next((a for a in args if re.fullmatch(r"\d{3,}", a)), "")
        prg_arg = next((a for a in args if re.fullmatch(r"ancm[A-Za-z0-9_\-]*", a)), "")
        if id_arg:
            return id_arg, prg_arg or "ancmIng"
    return "", ""


def build_iris_detail_link_from_text(text: str) -> str:
    ancm_id, ancm_prg = extract_iris_ancm_params(text)
    if not ancm_id:
        return ""
    return normalize_iris_detail_link("/contents/retrieveBsnsAncmView.do?" + urlencode({"ancmId": ancm_id, "ancmPrg": ancm_prg or "ancmIng"}))


def extract_detail_link_from_html(html: str, current_url: str = "") -> str:
    return build_iris_detail_link_from_text("\n".join([current_url or "", html or ""]))


def fetch_html(url: str, timeout: int = 30) -> str:
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": "https://www.iris.go.kr/",
    }
    response = requests.get(url, headers=headers, timeout=timeout)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or response.encoding
    return response.text


def read_existing_keys(csv_path: Path) -> set[str]:
    if not csv_path.exists() or csv_path.stat().st_size == 0:
        return set()
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        keys: set[str] = set()
        for row in reader:
            key = row.get("source_key") or make_key(row.get("공고번호", ""), row.get("공고명", ""), row.get("공고일자", ""))
            if key:
                keys.add(key)
        return keys


def append_csv(csv_path: Path, records: Iterable[Announcement]) -> int:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    existing = read_existing_keys(csv_path)
    new_rows: list[dict[str, str]] = []
    for record in records:
        if record.source_key in existing:
            continue
        new_rows.append(record.to_row())
        existing.add(record.source_key)
    file_exists = csv_path.exists() and csv_path.stat().st_size > 0
    with csv_path.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if not file_exists:
            writer.writeheader()
        writer.writerows(new_rows)
    return len(new_rows)


def merge_records(base: Announcement, detail_html: str, link: str) -> Announcement:
    fields = parse_detail_fields(detail_html)
    return replace(
        base,
        reception_period=fields["period"],
        contact=fields["contact"],
        detail_summary=fields["summary"],
        link=link or base.link,
    )


def scrape_static_all(max_pages: int, debug_dir: Path) -> tuple[list[Announcement], int]:
    first_html = fetch_html(BASE_URL)
    debug_dir.mkdir(parents=True, exist_ok=True)
    (debug_dir / "debug_iris_static_page1.html").write_text(first_html, encoding="utf-8")
    total_pages = extract_total_pages(first_html)
    if max_pages and max_pages > 0:
        total_pages = min(total_pages, max_pages)
    records = parse_list_records(first_html, BASE_URL)
    print(f"[info] static page=1 parsed={len(records)} total_pages={total_pages}")
    for page_no in range(2, total_pages + 1):
        url = build_page_url(page_no)
        html = fetch_html(url)
        (debug_dir / f"debug_iris_static_page{page_no}.html").write_text(html, encoding="utf-8")
        page_records = parse_list_records(html, url)
        print(f"[info] static page={page_no} parsed={len(page_records)} url={url}")
        records.extend(page_records)
    return dedupe(records), total_pages


def dedupe(records: Iterable[Announcement]) -> list[Announcement]:
    out: list[Announcement] = []
    seen: set[str] = set()
    for record in records:
        if record.source_key in seen:
            continue
        seen.add(record.source_key)
        out.append(record)
    return out


def click_title_js() -> str:
    return r'''
    (title) => {
      const norm = s => (s || '').replace(/\s+/g, ' ').trim();
      const target = norm(title);
      const nodes = Array.from(document.querySelectorAll('a, button, [onclick], li, div, span, p'));
      let best = null;
      for (const node of nodes) {
        const text = norm(node.innerText || node.textContent || '');
        if (!text || !text.includes(target)) continue;
        if (!best || text.length < norm(best.innerText || best.textContent || '').length) best = node;
      }
      if (!best) return {clicked:false, reason:'title_not_found'};
      const clickable = best.closest('a, button, [onclick], li[onclick], div[onclick]') || best;
      clickable.scrollIntoView({block:'center', inline:'center'});
      clickable.click();
      const parent = clickable.closest('li, tr, div') || clickable.parentElement;
      const collect = (el) => el ? {tag: el.tagName, text: norm(el.innerText || el.textContent || '').slice(0,300), href: el.href || el.getAttribute('href') || '', onclick: el.getAttribute('onclick') || '', outerHTML: (el.outerHTML || '').slice(0,2500), dataset: Object.assign({}, el.dataset || {})} : {};
      return {clicked:true, metadata:{best:collect(best), clickable:collect(clickable), parent:collect(parent), forms:Array.from(document.querySelectorAll('input[type=hidden], input[name*=ancm], input[id*=ancm]')).map(collect).slice(0,80)}};
    }
    '''


def click_page_js() -> str:
    return r'''
    (pageNo) => {
      const want = String(pageNo);
      const candidates = Array.from(document.querySelectorAll('a, button, [onclick], span'));
      for (const el of candidates) {
        const text = (el.innerText || el.textContent || '').replace(/\s+/g, '').trim();
        const label = (el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
        if (text === want || label === want || label.includes(want + '페이지')) {
          const clickable = el.closest('a, button, [onclick]') || el;
          clickable.scrollIntoView({block:'center', inline:'center'});
          clickable.click();
          return {clicked:true, text, label};
        }
      }
      return {clicked:false, reason:'page_button_not_found'};
    }
    '''



def click_link_share_js() -> str:
    return r"""
    () => {
      const norm = s => (s || '').replace(/\s+/g, ' ').trim();
      const nodes = Array.from(document.querySelectorAll('a, button, [onclick], span, div, input'));
      let target = null;
      for (const node of nodes) {
        const text = norm(node.innerText || node.textContent || node.value || node.getAttribute('title') || node.getAttribute('aria-label') || '');
        if (text.includes('링크공유') || text.includes('링크 공유') || text.includes('URL복사') || text.includes('URL 복사')) {
          target = node.closest('a, button, [onclick]') || node;
          break;
        }
      }
      if (!target) return {clicked:false, reason:'share_button_not_found'};
      target.scrollIntoView({block:'center', inline:'center'});
      target.click();
      return {clicked:true, text:norm(target.innerText || target.textContent || target.value || '').slice(0, 100)};
    }
    """


def find_url_in_text(text: str) -> str:
    return build_iris_detail_link_from_text(text or "")


# Playwright raises generic Error instances whose message says the document was swapped
# mid-read. Those are transient: wait for the new document and retry the read.
NAVIGATION_ERROR_HINTS = (
    "unable to retrieve content",
    "page is navigating",
    "execution context was destroyed",
    "most likely because of a navigation",
    "frame was detached",
    "cannot find context with specified id",
)


def is_transient_navigation_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return any(hint in message for hint in NAVIGATION_ERROR_HINTS)


def safe_goto(
    page,
    url: str,
    timeout: int = 60000,
    retries: int = 2,
    retry_delay: float = 2.0,
    settle_timeout_ms: int = 5000,
) -> bool:
    """Navigate with `domcontentloaded` and retry transient failures.

    `networkidle` is only waited for as a short best-effort settle because long-lived
    connections on the IRIS page can keep the network busy forever. Returns True when a
    navigation succeeded, False after all attempts failed.
    """
    attempts = max(1, retries + 1)
    last_exc: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            if settle_timeout_ms > 0:
                try:
                    page.wait_for_load_state("networkidle", timeout=settle_timeout_ms)
                except Exception:
                    pass
            return True
        except Exception as exc:
            last_exc = exc
            print(f"[warn] goto attempt {attempt}/{attempts} failed url={url}: {exc}")
            if attempt < attempts:
                time.sleep(retry_delay * attempt)
    print(f"[warn] goto failed url={url}: {last_exc}")
    return False


def safe_content(page, retries: int = 4, delay: float = 0.5) -> str:
    """Read `page.content()`, waiting and retrying while the page is mid-navigation."""
    last_exc: BaseException | None = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            return page.content()
        except Exception as exc:
            last_exc = exc
            if not is_transient_navigation_error(exc):
                raise
            print(f"[warn] content attempt {attempt}/{retries} failed: {exc}")
            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            time.sleep(delay * attempt)
    raise last_exc


def wait_for_load_state_quiet(page, state: str = "domcontentloaded", timeout_ms: int = 15000) -> None:
    """Wait for a load state without letting a timeout abort the scrape."""
    try:
        page.wait_for_load_state(state, timeout=timeout_ms)
    except Exception:
        pass


def load_list_page(page, page_no: int, delay: float = 0.5) -> bool:
    """Open list page `page_no` via pageIndex URL, falling back to a paginator click.

    Returns True when the page shows parseable list records.
    """
    target_url = build_page_url(page_no)
    html_after_url = ""
    if safe_goto(page, target_url):
        try:
            html_after_url = safe_content(page)
        except Exception as exc:
            print(f"[warn] list content failed page={page_no} url={target_url}: {exc}")
        recs_after_url = parse_list_records(html_after_url, page.url) if html_after_url else []
        still_first = "현재 페이지 1/" in "\n".join(html_to_lines(html_after_url)) if html_after_url else False
        # If pageIndex URL did not move the list, try clicking the numbered paginator.
        if recs_after_url and not (page_no > 1 and still_first):
            return True

    if not safe_goto(page, BASE_URL):
        return False
    try:
        result = page.evaluate(click_page_js(), page_no)
        print(f"[info] pagination click page={page_no} result={json.dumps(result, ensure_ascii=False)}")
    except Exception as exc:
        print(f"[warn] pagination click failed page={page_no}: {exc}")
        return False
    wait_for_load_state_quiet(page, "domcontentloaded", 15000)
    wait_for_load_state_quiet(page, "networkidle", 15000)
    time.sleep(delay)
    try:
        final_html = safe_content(page)
    except Exception as exc:
        print(f"[warn] list content failed after pagination click page={page_no}: {exc}")
        return False
    return bool(parse_list_records(final_html, page.url))


def scrape_playwright_full(max_pages: int, debug_dir: Path, headless: bool = True) -> list[Announcement]:
    from playwright.sync_api import sync_playwright

    debug_dir.mkdir(parents=True, exist_ok=True)
    detailed: list[Announcement] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(
            locale="ko-KR",
            timezone_id="Asia/Seoul",
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
        )
        page = context.new_page()
        if not safe_goto(page, BASE_URL):
            context.close()
            browser.close()
            raise RuntimeError(f"unable to load IRIS list page: {BASE_URL}")
        first_html = safe_content(page)
        total_pages = extract_total_pages(first_html)
        if max_pages and max_pages > 0:
            total_pages = min(total_pages, max_pages)
        print(f"[info] playwright total_pages={total_pages}")

        for page_no in range(1, total_pages + 1):
            if page_no > 1 and not load_list_page(page, page_no):
                print(f"[warn] skipping list page={page_no}: could not load list")
                continue

            try:
                list_html = safe_content(page)
            except Exception as exc:
                print(f"[warn] skipping list page={page_no}: content failed: {exc}")
                continue
            (debug_dir / f"debug_iris_list_page{page_no}.html").write_text(list_html, encoding="utf-8")
            list_records = parse_list_records(list_html, page.url)
            print(f"[info] list page={page_no} records={len(list_records)} url={page.url}")
            if not list_records:
                print(f"[warn] no records parsed on page={page_no}; skipping")
                continue

            consecutive_list_failures = 0
            for idx, record in enumerate(list_records, start=1):
                pre_click_link = ""
                try:
                    # Reopen list page before every click, because detail pages can mutate history/state.
                    if not load_list_page(page, page_no):
                        consecutive_list_failures += 1
                        print(f"[warn] list reopen failed page={page_no} item={idx}; keeping list-level record title={record.title[:60]}")
                        detailed.append(record)
                        if consecutive_list_failures >= 3:
                            remaining = list_records[idx:]
                            print(f"[warn] list reopen failed {consecutive_list_failures} times on page={page_no}; keeping remaining {len(remaining)} list records without detail")
                            detailed.extend(remaining)
                            break
                        continue
                    consecutive_list_failures = 0

                    before_url = page.url
                    click_result = page.evaluate(click_title_js(), record.title)
                    click_json = json.dumps(click_result, ensure_ascii=False)
                    pre_click_link = build_iris_detail_link_from_text(click_json)
                    print(f"[info] detail click page={page_no} item={idx} clicked={click_result.get('clicked')} pre_link={pre_click_link or '-'} title={record.title[:60]}")
                    if not click_result.get("clicked"):
                        detailed.append(record)
                        continue
                    wait_for_load_state_quiet(page, "domcontentloaded", 15000)
                    wait_for_load_state_quiet(page, "networkidle", 15000)
                    time.sleep(0.6)
                    detail_html = safe_content(page)
                    detail_url = page.url
                    # If content did not change meaningfully, still save debug and keep list fields.
                    (debug_dir / f"debug_iris_detail_p{page_no}_i{idx}.html").write_text(detail_html, encoding="utf-8")
                    share_link = pre_click_link or extract_detail_link_from_html(detail_html, detail_url)
                    if not share_link:
                        try:
                            share_result = page.evaluate(click_link_share_js())
                            print(f"[info] link share page={page_no} item={idx} result={json.dumps(share_result, ensure_ascii=False)}")
                            time.sleep(0.4)
                            share_html = safe_content(page)
                            share_text = page.locator("body").inner_text(timeout=3000)
                            (debug_dir / f"debug_iris_share_p{page_no}_i{idx}.html").write_text(share_html, encoding="utf-8")
                            share_link = find_url_in_text(share_text) or extract_detail_link_from_html(share_html, detail_url)
                        except Exception as exc:
                            print(f"[warn] link share extraction failed page={page_no} item={idx}: {exc}")
                    final_link = share_link
                    if not final_link:
                        print(f"[warn] no valid ancmId found page={page_no} item={idx}; leaving link blank instead of writing malformed URL")
                    if detail_url == before_url and record.title in "\n".join(html_to_lines(detail_html)) and len(parse_list_records(detail_html, detail_url)) >= len(list_records):
                        detailed.append(replace(record, link=final_link))
                    else:
                        detailed.append(merge_records(record, detail_html, final_link))
                except Exception as exc:
                    print(f"[warn] detail scrape failed page={page_no} item={idx} title={record.title[:60]}: {exc}")
                    detailed.append(replace(record, link=pre_click_link) if pre_click_link else record)

        context.close()
        browser.close()
    return dedupe(detailed)


def scrape(max_pages: int, details: bool, debug_dir: Path) -> list[Announcement]:
    if details:
        return scrape_playwright_full(max_pages=max_pages, debug_dir=debug_dir)
    records, _ = scrape_static_all(max_pages=max_pages, debug_dir=debug_dir)
    return records


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scrape IRIS R&D announcements into CSV.")
    parser.add_argument("--csv", default="data/iris_announcements.csv", help="CSV output path")
    parser.add_argument("--max-pages", type=int, default=0, help="0 means auto-detect all pages")
    parser.add_argument("--debug-dir", default=".", help="Directory for debug HTML files")
    parser.add_argument("--details", action="store_true", help="Visit every list page and click every announcement detail")
    args = parser.parse_args(argv)

    try:
        records = scrape(args.max_pages, args.details, Path(args.debug_dir))
    except Exception as exc:
        print(f"[fatal] scrape failed: {exc}", file=sys.stderr)
        return 1

    csv_path = Path(args.csv)
    appended = append_csv(csv_path, records)
    size = csv_path.stat().st_size if csv_path.exists() else 0
    with_detail = sum(1 for r in records if r.reception_period or r.contact or r.detail_summary)
    print(f"[result] scraped={len(records)} with_detail={with_detail} appended={appended} csv={csv_path} csv_size={size}")

    if len(records) == 0:
        print("[fatal] 0 records scraped. Open uploaded iris-debug-html artifact.", file=sys.stderr)
        return 2
    if args.details and with_detail == 0:
        print("[fatal] detail mode ran, but no detail fields were captured. Open debug detail HTML artifacts.", file=sys.stderr)
        return 3
    return 0
