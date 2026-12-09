import re
import json
import math
import time
import random
import sqlite3
import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
from lxml import html
from utils.i18n import accept_language_header
from utils import temp_p, conf


BASE_URL = "https://hitomi.la/all{category}-{letter}.html"
CATEGORIES = ['tags', 'artists', 'series', 'characters']
LETTERS = [*[chr(i) for i in range(97, 123)], '123']
HEADERS = {
    "accept": "*/*",
    "accept-language": accept_language_header(),
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:137.0) Gecko/20100101 Firefox/137.0",
    "referer": "https://hitomi.la/"
}
count_regex = re.compile(r'\((\d+)\)\s*$')
convention_tag_regex = re.compile(r'c\d+\Z', re.IGNORECASE)
# db 表名（alltags/allartists/...）→ href 前缀（/tag//artist//series//character/）。
# series 不去尾缀 s，与 GUI/tools/hitomi/interface.py 的 category 命名保持一致。
HREF_PREFIX = {"tags": "tag", "artists": "artist", "series": "series", "characters": "character"}


def lstrip(text):
    if text.startswith("all"):
        return text[3:]
    return text


def _iter_category_letter_pairs():
    for category in CATEGORIES:
        for letter in LETTERS:
            yield category, letter


class Db:
    data_tb = """
        CREATE TABLE IF NOT EXISTS `%s` (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL UNIQUE,
            url_key TEXT NOT NULL,
            num INTEGER NOT NULL DEFAULT 1
            );
        """
    language_tb = """
        CREATE TABLE IF NOT EXISTS `language` (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL UNIQUE
            );
    """
    
    @classmethod
    def create_tables(cls, db_p):
        with closing(sqlite3.connect(db_p)) as db_conn:
            cursor = db_conn.cursor()
            for category, letter in _iter_category_letter_pairs():
                table_name = f"all{lstrip(category)}-{letter}"
                cursor.execute(cls.data_tb % table_name)
            cursor.execute(cls.language_tb)
            db_conn.commit()


def _format_proxy(proxy_addr):
    if not proxy_addr:
        return None
    addr = str(proxy_addr).strip()
    if not addr:
        return None
    return addr if "://" in addr else f"http://{addr}"


def _parse_retry_after(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        delta = (retry_at - datetime.now(timezone.utc)).total_seconds()
        return max(0.0, delta)
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _retry_delay(attempt, base_delay, jitter, retry_after=None):
    parsed = _parse_retry_after(retry_after)
    if parsed is not None:
        return parsed
    return base_delay * (2 ** attempt) + random.uniform(0, jitter)


def _is_retryable_status(status_code):
    return status_code == 429 or 500 <= status_code < 600


def _request_with_retry(client, url, max_retries=3, base_delay=2, jitter=1, timeout=10):
    for attempt in range(max_retries + 1):
        try:
            resp = client.get(url, timeout=timeout)
            if _is_retryable_status(resp.status_code):
                if attempt == max_retries:
                    resp.raise_for_status()
                delay = _retry_delay(attempt, base_delay, jitter, resp.headers.get("Retry-After"))
                label = "RATE_LIMIT" if resp.status_code == 429 else f"HTTP_{resp.status_code}"
                print(f"  [{label}] retry {attempt + 1}/{max_retries} after {delay:.1f}s")
                time.sleep(delay)
                continue
            resp.raise_for_status()
            return resp.text
        except httpx.RequestError as e:
            if attempt == max_retries:
                raise
            delay = _retry_delay(attempt, base_delay, jitter)
            print(f"  [RETRY] {attempt + 1}/{max_retries} after {delay:.1f}s - {e}")
            time.sleep(delay)


def _parse_post_item(li, category):
    def _normalize_content(content):
        content = content.strip()
        if category == "tags" and convention_tag_regex.fullmatch(content):
            return content.upper()
        return content
    content = _normalize_content(li.xpath("normalize-space(string(./a))"))
    if not content:
        return None
    count_match = count_regex.search(li.xpath("normalize-space(string(.))"))
    if count_match is None:
        href = li.xpath("./a/@href")
        raise ValueError(f"missing trailing count in hitomi list item: {href[0] if href else content!r}")
    hrefs = li.xpath("./a/@href")
    if not hrefs:
        raise ValueError(f"missing href in hitomi list item: {content!r}")
    # content 是 hitomi 的展示文本，href 才是 nozomi 路径真值；两者语义不同（如
    # "big breasts ♀" ↔ "female:big breasts"），必须分别落库，消费端不做符号反推。
    prefix = f"/{HREF_PREFIX[category]}/"
    href = hrefs[0]
    if not href.startswith(prefix) or not href.endswith("-all.html"):
        raise ValueError(f"unexpected hitomi list item href: {href!r} for {content!r}")
    url_key = href[len(prefix):-len("-all.html")]
    return content, url_key, int(count_match.group(1))


def _parse_posts_page(page_text, category):
    tree = html.fromstring(page_text)
    items = []
    for li in tree.xpath('//ul[@class="posts"]/li'):
        item = _parse_post_item(li, category)
        if item is not None:
            items.append(item)
    return items


def _scrape_one(client, category, letter, timeout=10, max_retries=3):
    url = BASE_URL.format(category=category, letter=letter)
    page_text = _request_with_retry(client, url, max_retries=max_retries, timeout=timeout)
    return _parse_posts_page(page_text, category)


def _save_one(db_conn, table_name, items):
    # The page is authoritative for its letter: rebuild it in page order, or stale num
    # counts and sparse AUTOINCREMENT ids drift away from that order.
    with closing(db_conn.cursor()) as cursor:
        cursor.execute(f"DROP TABLE IF EXISTS `{table_name}`")
        cursor.execute(Db.data_tb % table_name)
        cursor.executemany(
            f"INSERT OR IGNORE INTO `{table_name}` (content,url_key,num) VALUES (?,?,?)", items)
    db_conn.commit()
    print(f"[SUCCESS] {table_name} rewritten {len(items)} rows")


def scrape_and_save(db_p, workers=2, max_retries=3, timeout=10, only_failed=False):
    raw_proxy = (getattr(conf, "proxies", None) or [None])[0]
    proxy = _format_proxy(raw_proxy)
    init_err_f = temp_p.joinpath('hitomi_db_init_err.json')
    tasks = []

    if only_failed and init_err_f.exists():
        with open(init_err_f, 'r', encoding='utf-8') as f:
            tasks = json.load(f)

    if not tasks:
        tasks = [f'{category}-{letter}' for category, letter in _iter_category_letter_pairs()]

    err = []

    # fetch concurrently, write sequentially
    with httpx.Client(http2=True, headers=HEADERS, proxy=proxy) as client:
        def fetch_task(task_key):
            category, letter = task_key.split('-')
            category = lstrip(category)
            items = _scrape_one(client, category, letter, timeout=timeout, max_retries=max_retries)
            return task_key, f"all{category}-{letter}", items

        with closing(sqlite3.connect(db_p, timeout=30)) as db_conn:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(fetch_task, t): t for t in tasks}
                for future in as_completed(futures):
                    task_key = futures[future]
                    try:
                        _, table_name, items = future.result()
                        _save_one(db_conn, table_name, items)
                    except Exception as e:
                        print(f"[ERROR] {task_key} {e}")
                        err.append(task_key)

    with open(init_err_f, 'w', encoding='utf-8') as f:
        json.dump(err, f, ensure_ascii=False, indent=4)

    total = len(tasks)
    ok = total - len(err)
    print(f"\n{'='*40}\n[DONE] {ok}/{total} succeeded, {len(err)} failed")
    if err:
        print(f"[FAILED] {err}")
        print(f"Re-run with --only-failed to retry failed tasks (reads {init_err_f})")
    return len(err) == 0


def main():
    parser = argparse.ArgumentParser(description="Scrape hitomi.la dataset into SQLite")
    parser.add_argument('--workers', type=int, default=2, help='concurrent fetch workers (default: 2)')
    parser.add_argument('--max-retries', type=int, default=3, help='max retries per request (default: 3)')
    parser.add_argument('--timeout', type=int, default=10, help='request timeout in seconds (default: 10)')
    parser.add_argument('--only-failed', action='store_true', help='only retry previously failed tasks')
    args = parser.parse_args()

    db_p = temp_p.joinpath("hitomi.db")
    Db.create_tables(db_p)
    success = scrape_and_save(
        db_p, workers=args.workers, max_retries=args.max_retries,
        timeout=args.timeout, only_failed=args.only_failed,
    )
    exit(0 if success else 1)

if __name__ == "__main__":
    main()
