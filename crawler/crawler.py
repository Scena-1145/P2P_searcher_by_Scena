#!/usr/bin/env python3
"""P2P Searcher by Scena —— 爬虫 / 嗅探模块

从给定网页中嗅探资源链接（magnet / .torrent / ed2k），合并写出可搜索的 JSON 索引。
仅依赖 Python 标准库，无需安装任何第三方包。

用法:
    python crawler/crawler.py https://example.com/list
    python crawler/crawler.py <url> --out data/index.json --limit 100 --delay 1
    python crawler/crawler.py --selftest
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import re
import sys
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse
from urllib.request import Request, urlopen

try:  # 作为包导入（server.py / tests）
    from . import filetypes
except ImportError:  # 直接 python crawler/crawler.py 运行
    import filetypes  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "data" / "index.json"

USER_AGENT = "Mozilla/5.0 (compatible; P2PSearcherDemo/0.2)"
TIMEOUT = 15

# 链接文字里的大小，例如 "Ubuntu 1.2 GB" / "movie 700 MB"
_SIZE_TEXT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([KMGT]?)i?B", re.IGNORECASE)
# ed2k://|file|name|size|hash|/
_ED2K_RE = re.compile(r"ed2k://\|file\|([^|]+)\|(\d+)\|([0-9a-fA-F]{32})\|/?", re.IGNORECASE)
# <img> 的图片地址（懒加载属性优先于 src）
_IMG_SRC_RE = re.compile(r'<img\b[^>]*?\b(?:data-src|data-original|src)\s*=\s*"([^"]+)"', re.IGNORECASE)

# 单页最多嗅探多少条（防止一个图墙页面把内存吃光）
MAX_ITEMS_PER_PAGE = 300
# 纯站点资源（图标 / 字体 / 脚本样式 / 网页链接），不是用户想下载的「文件」
_SKIP_EXTS = {
    "ico", "svg", "js", "css", "map", "woff", "woff2", "ttf", "eot", "otf",
    "html", "htm", "php", "asp", "aspx", "jsp", "shtml", "cfm",
}

_UNIT_BYTES = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def parse_size_bytes(text: str) -> int:
    """把 '1.2 GB' / '700 MB' 这类文字换算成字节数，解析不出返回 0。"""
    match = _SIZE_TEXT_RE.search(text or "")
    if not match:
        return 0
    value = float(match.group(1))
    unit = match.group(2).upper()
    return int(value * _UNIT_BYTES.get(unit, 1))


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

    # 校验 infohash：40 位十六进制或 32 位 base32，其余（占位符示例等）直接跳过
    if re.fullmatch(r"[0-9a-fA-F]{40}", infohash):
        infohash = infohash.lower()
    elif not re.fullmatch(r"[A-Za-z2-7]{32}", infohash):
        return None

    dn = (params.get("dn") or [""])[0]
    return {"infohash": infohash, "name": dn.strip(), "magnet": href}


def item_key(item: dict) -> str:
    """去重键：优先 hash，其次 link。"""
    return (item.get("hash") or "").lower() or (item.get("link") or "")


def _file_item(url: str, text: str, page_url: str) -> dict | None:
    """普通文件链接（图片 / 压缩包 / 视频 / 文档…）→ 条目；不是已知类型返回 None。"""
    if not url.startswith(("http://", "https://")):
        return None
    fname = unquote(Path(urlparse(url).path).name)
    ext = filetypes.extension_of(fname)
    if not ext or ext in _SKIP_EXTS:
        return None
    category = filetypes.category_of(fname)
    if category == filetypes.OTHER["id"]:
        return None
    return {
        "kind": "file",
        "name": " ".join((text or "").split()) or fname,
        "size": parse_size_bytes(text),
        "hash": "",
        "link": url,
        "source": page_url,
        "ext": ext,
        "category": category,
    }


def extract_items(html: str, page_url: str, max_items: int = MAX_ITEMS_PER_PAGE) -> list[dict]:
    """从页面 HTML 中嗅探资源条目：magnet / .torrent / eD2k + 普通文件链接 + 图片。

    目标是「尽可能多」：除了 P2P 链接，也把页面里能下载的文件（图片 / 压缩包 /
    视频 / 文档 / 镜像 / 软件…）全部列出来（按 filetypes 分类表识别后缀）。
    优先顺序：magnet → torrent → ed2k → 普通文件 → 图片，超过 max_items 就停。
    """
    items: list[dict] = []
    seen: set[str] = set()

    def add(item: dict) -> None:
        if len(items) >= max_items:
            return
        key = item_key(item)
        if not key or key in seen:
            return
        if not item.get("ext"):
            name = item.get("name") or ""
            item["ext"] = filetypes.extension_of(name)
            item["category"] = filetypes.category_of(name)
        seen.add(key)
        items.append(item)

    # 1) <a> 链接：magnet 与 .torrent
    collector = LinkCollector()
    collector.feed(html)
    collector.close()

    for href, text in collector.links:
        parsed = parse_magnet(href)
        if parsed:
            add(
                {
                    "kind": "magnet",
                    "name": parsed["name"] or text or parsed["infohash"],
                    "size": parse_size_bytes(text),
                    "hash": parsed["infohash"],
                    "link": parsed["magnet"],
                    "source": page_url,
                }
            )
            continue

        # .torrent 链接（相对路径解析为绝对地址）
        resolved = urljoin(page_url, href)
        if urlparse(resolved).path.lower().endswith(".torrent"):
            add(
                {
                    "kind": "torrent",
                    "name": text or Path(urlparse(resolved).path).name,
                    "size": parse_size_bytes(text),
                    "hash": "",  # .torrent 的 infohash 需要下载文件解析，demo 暂不展开
                    "link": resolved,
                    "source": page_url,
                }
            )
            continue

        # 普通文件链接（图片 / 压缩包 / 视频 / 文档…）
        file_item = _file_item(resolved, text, page_url)
        if file_item:
            add(file_item)

    # 2) ed2k 可能出现在 onclick / 纯文本里，直接在源码里匹配
    for match in _ED2K_RE.finditer(html):
        name = unquote(match.group(1)).strip()
        size = int(match.group(2))
        ed2k_hash = match.group(3).lower()
        add(
            {
                "kind": "ed2k",
                "name": name,
                "size": size,
                "hash": ed2k_hash,
                "link": match.group(0),
                "source": page_url,
            }
        )

    # 3) 很多页面把磁力链接当纯文本列在正文里（如 <li>磁力链接 magnet:?xt=...&amp;dn=...</li>）
    #    先做 HTML 反转义，再全文扫一遍
    unescaped = html_lib.unescape(html)
    for match in re.finditer(r'magnet:\?[^\s"\'<>]+', unescaped, re.IGNORECASE):
        parsed = parse_magnet(match.group(0))
        if not parsed:
            continue
        add(
            {
                "kind": "magnet",
                "name": parsed["name"] or parsed["infohash"],
                "size": 0,
                "hash": parsed["infohash"],
                "link": parsed["magnet"],
                "source": page_url,
            }
        )

    # 4) <img> 图片（图墙 / 相册页想「像搜索引擎一样」全列出来）
    for match in _IMG_SRC_RE.finditer(html):
        src = html_lib.unescape(match.group(1)).strip()
        if not src or src.startswith("data:"):
            continue
        file_item = _file_item(urljoin(page_url, src), "", page_url)
        if file_item:
            add(file_item)

    return items


def fetch_html(url: str) -> str:
    """抓取网页并按响应头里的 charset 解码。"""
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")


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
    """把新嗅探到的条目合并进索引（按 hash / link 去重），返回新增数量。"""
    existing = {item_key(i) for i in index.get("items", [])}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    added = 0
    for item in new_items:
        key = item_key(item)
        if key and key not in existing:
            item.setdefault("added_at", now)
            index.setdefault("items", []).append(item)
            existing.add(key)
            added += 1
    if source and source not in index.setdefault("sources", []):
        index["sources"].append(source)
    index["generated_at"] = now
    index["count"] = len(index.get("items", []))
    return added


def crawl_urls(
    urls: list[str],
    out: str | Path = DEFAULT_OUT,
    limit: int = 0,
    delay: float = 1.0,
    verbose: bool = True,
) -> dict:
    """抓取一批页面并合并进索引，返回统计信息（供 CLI 与 server.py 共用）。"""
    out_path = Path(out)
    index = load_index(out_path)
    result = {"added": 0, "total": 0, "pages": []}

    for i, url in enumerate(urls):
        page_info = {"url": url, "found": 0, "added": 0, "error": ""}
        try:
            if verbose:
                print(f"[*] 抓取 {url}")
            html = fetch_html(url)
            items = extract_items(html, url)
            if limit > 0:
                items = items[:limit]
            added = merge_index(index, items, url)
            page_info["found"] = len(items)
            page_info["added"] = added
            result["added"] += added
            if verbose:
                print(f"    嗅探 {len(items)} 条，新增 {added} 条")
        except Exception as exc:  # noqa: BLE001 —— 单个页面失败不影响其它页面
            page_info["error"] = str(exc)
            if verbose:
                print(f"[!] 抓取失败 {url}: {exc}", file=sys.stderr)
        result["pages"].append(page_info)
        if delay > 0 and i < len(urls) - 1:
            time.sleep(delay)  # 做文明爬虫：相邻请求留间隔

    out_path.parent.mkdir(parents=True, exist_ok=True)
    index["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    index["count"] = len(index.get("items", []))
    with out_path.open("w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=2)
    result["total"] = len(index.get("items", []))
    if verbose:
        print(f"[+] 索引已保存：{out_path}（共 {result['total']} 条）")
    return result


SELFTEST_HTML = """
<ul>
  <li><a href="magnet:?xt=urn:btih:ABCDEF0123456789ABCDEF0123456789ABCDEF01&dn=Ubuntu%20Demo.iso">Ubuntu Demo.iso 1.2 GB</a></li>
  <li><a href="magnet:?xt=urn:btih:1234567890abcdef1234567890abcdef12345678">Another File 700 MB</a></li>
  <li><a href="/files/demo.torrent">demo.torrent 24 MB</a></li>
  <li><a href="#dl" onclick="return false;">Linux.Demo.mkv</a></li>
  <li style="display:none">ed2k://|file|Linux.Demo.mkv|734003200|0123456789ABCDEF0123456789ABCDEF|/</li>
  <li>磁力链接 magnet:?xt=urn:btih:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA&amp;dn=Plain%20Text.iso</li>
  <li>示例：magnet:?xt=urn:btih:&lt;40位十六进制&gt;&amp;dn=placeholder</li>
  <li><a href="https://example.com/about">About</a></li>
</ul>
"""


def selftest() -> int:
    """离线自测：不访问网络，只验证嗅探、解析与去重逻辑。"""
    items = extract_items(SELFTEST_HTML, "https://example.com/list")
    kinds = [i["kind"] for i in items]
    assert kinds == ["magnet", "magnet", "torrent", "ed2k", "magnet"], f"类型不符: {kinds}"

    magnets = [i for i in items if i["kind"] == "magnet"]
    assert magnets[0]["hash"] == "abcdef0123456789abcdef0123456789abcdef01", "infohash 未转小写"
    assert magnets[0]["name"] == "Ubuntu Demo.iso", f"magnet dn 名称解析错误: {magnets[0]['name']}"
    assert magnets[0]["size"] == int(1.2 * 1024**3), f"1.2 GB 换算错误: {magnets[0]['size']}"
    assert magnets[1]["name"] == "Another File 700 MB", "无 dn 时应回退到链接文字"
    assert magnets[1]["size"] == 700 * 1024**2, f"700 MB 换算错误: {magnets[1]['size']}"
    assert magnets[2]["hash"] == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "纯文本 magnet 未提取"
    assert magnets[2]["name"] == "Plain Text.iso", f"纯文本 magnet 的 dn 解码错误: {magnets[2]['name']}"

    torrents = [i for i in items if i["kind"] == "torrent"]
    assert torrents[0]["link"] == "https://example.com/files/demo.torrent", "相对路径未解析为绝对地址"
    assert torrents[0]["size"] == 24 * 1024**2, f"24 MB 换算错误: {torrents[0]['size']}"

    ed2ks = [i for i in items if i["kind"] == "ed2k"]
    assert ed2ks[0]["name"] == "Linux.Demo.mkv"
    assert ed2ks[0]["size"] == 734003200, f"ed2k 大小错误: {ed2ks[0]['size']}"
    assert ed2ks[0]["hash"] == "0123456789abcdef0123456789abcdef", "ed2k hash 未转小写"

    # 去重：同一批再合并一次，不应新增
    index = {"generated_at": "", "sources": [], "items": []}
    first = merge_index(index, items, "https://example.com/list")
    second = merge_index(index, items, "https://example.com/list")
    assert first == 5 and second == 0, f"去重失败: first={first}, second={second}"

    print("[OK] selftest passed")
    print(json.dumps(items, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="P2P Searcher 爬虫：嗅探网页里的 magnet / .torrent / ed2k 链接并写入 JSON 索引"
    )
    parser.add_argument("urls", nargs="*", help="要抓取的网页 URL")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="索引输出路径（默认 data/index.json）")
    parser.add_argument("--limit", type=int, default=0, help="每个页面最多提取多少条（0 = 不限）")
    parser.add_argument("--delay", type=float, default=1.0, help="相邻请求间隔秒数（默认 1s）")
    parser.add_argument("--selftest", action="store_true", help="离线自测嗅探逻辑（不访问网络）")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.selftest:
        return selftest()
    if not args.urls:
        parser.print_help()
        return 1
    crawl_urls(args.urls, out=args.out, limit=args.limit, delay=args.delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
