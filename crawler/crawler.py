#!/usr/bin/env python3
"""P2P Searcher by Scena —— 爬虫模块（最小版本）

从给定网页中提取 magnet / .torrent 链接，生成可搜索的 JSON 索引。
仅依赖 Python 标准库，无需安装任何第三方包。

用法:
    python crawler/crawler.py https://example.com/page1 https://example.com/page2
    python crawler/crawler.py https://example.com/page --out data/index.json --limit 100
    python crawler/crawler.py --selftest
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse
from urllib.request import Request, urlopen

DEFAULT_OUT = Path(__file__).resolve().parent.parent / "data" / "index.json"
USER_AGENT = "Mozilla/5.0 (compatible; P2PSearcherDemo/0.1)"
TIMEOUT = 15

SIZE_RE = re.compile(r"(\d+(?:\.\d+)?\s*[KMGT]i?B)", re.IGNORECASE)


class LinkCollector(HTMLParser):
    """收集页面里所有 <a href> 链接及其文字。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []  # (href, text)
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        attrs_map = dict(attrs)
        href = attrs_map.get("href")
        if href:
            self._href = href.strip()
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            text = " ".join("".join(self._text).split())
            self.links.append((self._href, text))
            self._href = None
            self._text = []


def parse_magnet(href: str) -> dict | None:
    """解析 magnet 链接，返回 {infohash, name, magnet}；不合法返回 None。"""
    if not href.lower().startswith("magnet:"):
        return None
    query = href.split("?", 1)[1] if "?" in href else ""
    params = parse_qs(query)

    infohash = ""
    for xt in params.get("xt", []):
        if xt.lower().startswith("urn:btih:"):
            infohash = xt.split(":", 2)[2].strip()
            break
    if not infohash:
        return None

    # hex(40) 统一小写；base32(32) 保持原样
    if re.fullmatch(r"[0-9a-fA-F]{40}", infohash):
        infohash = infohash.lower()

    dn = (params.get("dn") or [""])[0]
    return {"infohash": infohash, "name": dn.strip(), "magnet": href}


def extract_items(html: str, page_url: str) -> list[dict]:
    """从页面的 HTML 中提取 magnet / .torrent 条目。"""
    collector = LinkCollector()
    collector.feed(html)
    collector.close()

    items: list[dict] = []
    seen: set[str] = set()

    for href, text in collector.links:
        parsed = parse_magnet(href)
        if parsed:
            key = parsed["infohash"]
            if key in seen:
                continue
            seen.add(key)
            size_match = SIZE_RE.search(text)
            items.append(
                {
                    "kind": "magnet",
                    "infohash": key,
                    "name": parsed["name"] or text or key,
                    "size_text": size_match.group(1) if size_match else "",
                    "magnet": parsed["magnet"],
                    "source": page_url,
                }
            )
            continue

        # .torrent 链接（相对路径解析为绝对地址）
        resolved = urljoin(page_url, href)
        if urlparse(resolved).path.lower().endswith(".torrent"):
            if resolved in seen:
                continue
            seen.add(resolved)
            size_match = SIZE_RE.search(text)
            items.append(
                {
                    "kind": "torrent",
                    "infohash": "",
                    "name": text or Path(urlparse(resolved).path).name,
                    "size_text": size_match.group(1) if size_match else "",
                    "torrent": resolved,
                    "source": page_url,
                }
            )

    return items


def fetch_html(url: str) -> str:
    """抓取网页并按响应头里的 charset 解码。"""
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")


def item_key(item: dict) -> str:
    """索引去重用的键。"""
    return item.get("infohash") or item.get("magnet") or item.get("torrent") or ""


def load_index(path: Path) -> dict:
    """读取已有索引（不存在或损坏时返回空索引）。"""
    empty = {"generated_at": "", "sources": [], "items": []}
    if not path.exists():
        return empty
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return empty
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return empty
    return data


def merge_index(index: dict, new_items: list[dict], source: str) -> int:
    """把新抓到的条目合并进索引（按 infohash / 链接去重），返回新增数量。"""
    existing = {item_key(i) for i in index["items"]}
    added = 0
    for item in new_items:
        key = item_key(item)
        if key and key not in existing:
            index["items"].append(item)
            existing.add(key)
            added += 1
    if source and source not in index.get("sources", []):
        index.setdefault("sources", []).append(source)
    index["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return added


def run(args: argparse.Namespace) -> int:
    out = Path(args.out)
    index = load_index(out)

    for url in args.urls:
        try:
            print(f"[*] 抓取 {url}")
            html = fetch_html(url)
            items = extract_items(html, url)
            if args.limit > 0:
                items = items[: args.limit]
            added = merge_index(index, items, url)
            print(f"    提取 {len(items)} 条，新增 {added} 条")
            if args.delay > 0:
                time.sleep(args.delay)  # 做文明爬虫：相邻请求留间隔
        except Exception as exc:  # noqa: BLE001 —— 单个页面失败不影响其它页面
            print(f"[!] 抓取失败 {url}: {exc}", file=sys.stderr)

    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=2)
    print(f"[+] 索引已保存：{out}（共 {len(index['items'])} 条）")
    return 0


SELFTEST_HTML = """
<ul>
  <li><a href="magnet:?xt=urn:btih:ABCDEF0123456789ABCDEF0123456789ABCDEF01&dn=Ubuntu%20Demo.iso">Ubuntu Demo.iso 1.2 GB</a></li>
  <li><a href="magnet:?xt=urn:btih:1234567890abcdef1234567890abcdef12345678">Another File 700 MB</a></li>
  <li><a href="/files/demo.torrent">demo.torrent 24 MB</a></li>
  <li><a href="https://example.com/about">About</a></li>
</ul>
"""


def selftest() -> int:
    """离线自测：不访问网络，只验证解析与去重逻辑。"""
    items = extract_items(SELFTEST_HTML, "https://example.com/list")
    assert len(items) == 3, f"期望 3 条，实际 {len(items)} 条: {items}"

    magnets = [i for i in items if i["kind"] == "magnet"]
    assert len(magnets) == 2, "应提取到 2 个 magnet"
    assert magnets[0]["infohash"] == "abcdef0123456789abcdef0123456789abcdef01", "infohash 未转小写"
    assert magnets[0]["name"] == "Ubuntu Demo.iso", f"magnet dn 名称解析错误: {magnets[0]['name']}"
    assert magnets[0]["size_text"] == "1.2 GB", f"大小解析错误: {magnets[0]['size_text']}"
    assert magnets[1]["name"] == "Another File 700 MB", "无 dn 时应回退到链接文字"

    torrents = [i for i in items if i["kind"] == "torrent"]
    assert len(torrents) == 1, "应提取到 1 个 .torrent"
    assert torrents[0]["torrent"] == "https://example.com/files/demo.torrent", "相对路径未解析为绝对地址"

    # 去重：同一批再合并一次，不应新增
    index = {"generated_at": "", "sources": [], "items": []}
    first = merge_index(index, items, "https://example.com/list")
    second = merge_index(index, items, "https://example.com/list")
    assert first == 3 and second == 0, f"去重失败: first={first}, second={second}"

    print("[OK] selftest passed")
    print(json.dumps(items, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="P2P Searcher 爬虫：提取网页里的 magnet / .torrent 链接并写入 JSON 索引"
    )
    parser.add_argument("urls", nargs="*", help="要抓取的网页 URL")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="索引输出路径（默认 data/index.json）")
    parser.add_argument("--limit", type=int, default=0, help="每个页面最多提取多少条（0 = 不限）")
    parser.add_argument("--delay", type=float, default=1.0, help="相邻请求间隔秒数（默认 1s）")
    parser.add_argument("--selftest", action="store_true", help="离线自测解析器（不访问网络）")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.selftest:
        return selftest()
    if not args.urls:
        parser.print_help()
        return 1
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
