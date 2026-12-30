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
# 单页最多嗅探多少条（防止一个图墙页面把内存吃光）
MAX_ITEMS_PER_PAGE = 300
# <img> 页靐图（懒加载属性优先于 src）+ 尺寸，小于 MIN_IMG_SIDE 的当小图标丢掉
_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_IMG_URL_RE = re.compile(
    r'\bdata-src\s*=\s*"([^"]+)"|\bdata-original\s*=\s*"([^"]+)"|\bsrc\s*=\s*"([^"]+)"', re.IGNORECASE
)
_IMG_W_RE = re.compile(r'\bwidth\s*=\s*"?(\d+)', re.IGNORECASE)
_IMG_H_RE = re.compile(r'\bheight\s*=\s*"?(\d+)', re.IGNORECASE)
MIN_IMG_SIDE = 100
# 这些主机上基本都是站点 widget / 图标图，不是页面内容图
_NOISE_HOST_RE = re.compile(r"static|bdimg\.com|iknow|bdurl|gstatic|alicdn", re.IGNORECASE)
# 纯站点资源（图标 / 字体 / 脚本样式 / 网页链接），不是用户想下载的「文件」
_SKIP_EXTS = {
    "ico", "svg", "js", "css", "map", "woff", "woff2", "ttf", "eot", "otf",
    "html", "htm", "php", "asp", "aspx", "jsp", "shtml", "cfm",
}
# 站点杂项路径 / 文件名（静态资源、广告位、占位图…）不算资源
_NOISE_URL_RE = re.compile(r"/(?:static|assets?|skin|templates?|themes?|vendor|dist|common|public)/", re.I)
_NOISE_NAME_RE = re.compile(
    r"(?:^|[/_\-.])(?:logo|icon|favicon|avatar|sprite|banner|thumb\w*|qrcode|pixel|spacer|"
    r"blank|loading|placeholder|btn|button|bg|rss|feed|sitemap)(?:[/_\-.0-9]|$)",
    re.I,
)
# 链接文字一看就不是资源的（营业执照 / 备案 / 二维码…），主要防站点页脚/侧栏图
_NOISE_TEXT_RE = re.compile(r"营业执照|许可证|备案|二维码|公众号|微信|免责声明|使用协议|隐私政策|营业执照")
# 页面后缀：不是下载文件
_PAGE_EXTS = (".html", ".htm", ".shtml")

# ===== 网盘分享链接（中文资源站最常见的「在线资源链接」）=====
_PAN_RE = re.compile(
    r"(?:https?://)?(?:"
    r"pan\.baidu\.com/s/[\w\-]+|yun\.baidu\.com/s/[\w\-]+"
    r"|pan\.quark\.cn/s/[\w\-]+"
    r"|(?:www\.)?(?:aliyundrive|alipan)\.com/s/[\w\-]+"
    r"|115(?:cdn)?\.com/s/[\w\-]+"
    r"|cloud\.189\.cn/(?:t|web/share)/[\w\-]+"
    r"|(?:www\.)?lanzou[a-z]?\.com/[\w\-]+"
    r"|(?:www\.)?123pan\.com/s/[\w\-]+"
    r"|pan\.xunlei\.com/s/[\w\-]+"
    r"|pan\.uc\.cn/s/[\w\-]+"
    r"|share\.weiyun\.com/[\w\-]+"
    r"|(?:www\.)?mega\.nz/(?:file|folder)/[\w#\-]+"
    r"|drive\.google\.com/(?:file/d/|drive/folders/)[\w\-]+"
    r"|1drv\.ms/[\w]+"
    r")",
    re.IGNORECASE,
)
_PAN_PLATFORMS = (
    ("baidu", "百度网盘"),
    ("quark", "夸克网盘"),
    ("aliyundrive", "阿里云盘"),
    ("alipan", "阿里云盘"),
    ("189", "天翼云盘"),
    ("lanzou", "蓝奏云"),
    ("123pan", "123 云盘"),
    ("xunlei", "迅雷云盘"),
    ("uc.cn", "UC 网盘"),
    ("weiyun", "微云"),
    ("115", "115"),
    ("mega", "MEGA"),
    ("google", "Google Drive"),
    ("1drv", "OneDrive"),
)
# 提取码 / 密码（网盘链接后面往往跟着）
_PAN_CODE_RE = re.compile(r"(?:提取码|访问码|密码)\s*[:：=]?\s*([0-9A-Za-z]{4})")

# 跳转 / 中转链接里的真实地址（例：/go?url=https%3A%2F%2F...）
_UNWRAP_KEYS = (
    "url", "u", "u2", "target", "to", "link", "href", "redirect", "redirect_url",
    "jump", "go", "dest", "destination", "down", "dl", "file", "src",
)
# 直链下载端点（路径 / 参数里带 download 这种）
_DOWNLOAD_HINT_RE = re.compile(r"(?:/download|/down/|/dl/|[?&](?:dl|down|download)=)", re.I)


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


def _unwrap_url(url: str) -> str:
    """把跳转 / 中转链接里的真实地址解出来（?url= / ?u= / ?target= / ?dl= …）。"""
    query = urlparse(url).query
    if not query:
        return url
    params = parse_qs(query)
    for key in _UNWRAP_KEYS:
        for value in params.get(key, []):
            value = value.strip()
            if value.lower().startswith(("http://", "https://")):
                return value
    return url


def _pan_platform(url: str) -> str:
    host = urlparse(url).netloc.lower()
    for key, name in _PAN_PLATFORMS:
        if key in host:
            return name
    return "网盘"


def parse_pan_links(text: str, page_url: str = "") -> list[dict]:
    """从文本 / HTML 里抽出网盘分享链接（顺带把后面的提取码带上），返回资源条目。"""
    if not text:
        return []
    items: list[dict] = []
    seen: set[str] = set()
    for match in _PAN_RE.finditer(text):
        raw = match.group(0)
        url = raw if raw.lower().startswith("http") else "https://" + raw
        if url in seen:
            continue
        seen.add(url)
        tail = text[match.end() : match.end() + 80]
        code_match = _PAN_CODE_RE.search(tail)
        code = code_match.group(1) if code_match else ""
        platform = _pan_platform(url)
        items.append(
            {
                "kind": "pan",
                "name": f"{platform}（提取码 {code}）" if code else f"{platform} 分享",
                "size": 0,
                "hash": "",
                "link": url,
                "source": page_url or url,
                "ext": "",
                "category": "",
                "platform": platform,
                "code": code,
            }
        )
    return items


def _file_item(url: str, text: str, page_url: str, allow_image: bool = True) -> dict | None:
    """普通文件链接（图片 / 压缩包 / 视频 / 文档…）→ 条目；不是真实可下载文件返回 None。"""
    if not url.startswith(("http://", "https://")):
        return None
    parsed_url = urlparse(url)
    path = unquote(parsed_url.path)
    fname = Path(path).name
    ext = filetypes.extension_of(fname)
    if not ext or ext in _SKIP_EXTS:
        return None
    category = filetypes.category_of(fname)
    if category == filetypes.OTHER["id"]:
        return None
    if category == "image" and not allow_image:
        return None
    # 屏蔽非下载链接：站点静态资源目录 / 图标、按钮、占位图这类文件名（全路径都看，如 /pic/thumb/x.png）
    if _NOISE_URL_RE.search(path) or _NOISE_NAME_RE.search(path):
        return None
    # 图片链接的文字写着「营业执照 / 备案 / 二维码」这类，是站点页脚，不是资源
    if category == "image" and _NOISE_TEXT_RE.search(text or ""):
        return None
    # 图片走站点 widget / 图标 CDN 的，也当噪声丢掉
    if category == "image" and _NOISE_HOST_RE.search(parsed_url.netloc):
        return None
    return {
        "kind": "image" if category == "image" else "file",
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
        resolved = _unwrap_url(urljoin(page_url, href))
        file_item = _file_item(resolved, text, page_url)
        if file_item:
            add(file_item)
            continue

        # 没有后缀但明显是下载端点（?dl= / /download/ …），且链接文字写着「下载」才收
        if (
            _DOWNLOAD_HINT_RE.search(resolved)
            and not urlparse(resolved).path.lower().endswith(_PAGE_EXTS)
            and re.search(r"下载|download|点击|点此|立即", text or "", re.IGNORECASE)
        ):
            add(
                {
                    "kind": "file",
                    "name": " ".join((text or "").split()) or Path(urlparse(resolved).path).name or "下载链接",
                    "size": 0,
                    "hash": "",
                    "link": resolved,
                    "source": page_url,
                    "ext": "",
                    "category": filetypes.OTHER["id"],
                }
            )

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

    # 3.5) 正文纯文本里的直链（例如「直链：https://cdn.x.com/xxx.mkv」）
    #     只收非图片文件；内联的 .jpg/.png 基本都是页面配图，不算资源
    for match in re.finditer(r'https?://[^\s"\'<>）)】}]+', unescaped, re.IGNORECASE):
        file_item = _file_item(_unwrap_url(match.group(0)), "", page_url, allow_image=False)
        if file_item:
            add(file_item)

    # 4) <img> 页面配图（大小象的图墙进池，宽/高 < MIN_IMG_SIDE 的、图标/占位图类文件名、
    #    static/widget CDN 上的都丢掉）
    for tag_match in _IMG_TAG_RE.finditer(html):
        tag = tag_match.group(0)
        w_match = _IMG_W_RE.search(tag)
        h_match = _IMG_H_RE.search(tag)
        if (w_match and int(w_match.group(1)) < MIN_IMG_SIDE) or (
            h_match and int(h_match.group(1)) < MIN_IMG_SIDE
        ):
            continue
        src_match = _IMG_URL_RE.search(tag)
        if not src_match:
            continue
        src = html_lib.unescape(
            src_match.group(1) or src_match.group(2) or src_match.group(3) or ""
        ).strip()
        if not src or src.startswith("data:"):
            continue
        file_item = _file_item(_unwrap_url(urljoin(page_url, src)), "", page_url)
        if file_item:
            add(file_item)

    # 5) 网盘分享链接（href 里和正文纯文本里都常出现，顺带把提取码带上）
    for pan_item in parse_pan_links(unescaped, page_url):
        add(pan_item)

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
