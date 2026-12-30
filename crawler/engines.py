#!/usr/bin/env python3
"""搜索引擎适配层

每个引擎适配器只做一件事：给定关键词 → 返回网页结果列表
    [{"engine": "bing", "title": "...", "url": "...", "snippet": "..."}]

search_engines() 并发调用多个引擎；
web_search() 在搜索结果基础上，对前几个结果页做资源嗅探（magnet / .torrent /
ed2k + 普通文件链接 / 图片），复用 crawler.extract_items；
multi_web_search() 支持多关键字：每个关键字单独查一次，最后合并去重。

仅依赖 Python 标准库。
"""

from __future__ import annotations

import html as html_lib
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from . import crawler, filetypes

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
TIMEOUT = 12
SNIFF_TIMEOUT = 8


# ===== 基础工具 =====
def _fetch(url: str, timeout: float = TIMEOUT, headers: dict | None = None) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            **(headers or {}),
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            return raw.decode(charset, errors="replace")
        except LookupError:
            return raw.decode("utf-8", errors="replace")


def _strip_tags(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment or "")
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


# ===== 各引擎解析器（纯函数，便于离线测试）=====
def parse_bing(page: str, limit: int = 10) -> list[dict]:
    """解析 cn.bing.com 结果页。"""
    results: list[dict] = []
    blocks = re.findall(r'<li class="b_algo"[\s\S]*?(?=<li class="b_algo"|</ol>)', page)
    for block in blocks:
        match = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>', block)
        if not match:
            continue
        href = html_lib.unescape(match.group(1))
        title = _strip_tags(match.group(2))
        if not title:
            continue
        snip = re.search(r"<p[^>]*>([\s\S]*?)</p>", block)
        snippet = _strip_tags(snip.group(1)) if snip else ""
        results.append({"engine": "bing", "title": title, "url": href, "snippet": snippet[:300]})
        if len(results) >= limit:
            break
    return results


def parse_so360(page: str, limit: int = 10) -> list[dict]:
    """解析 www.so.com 结果页。"""
    results: list[dict] = []
    for match in re.finditer(r'<h3[^>]*class="res-title[^"]*"[^>]*>([\s\S]*?)</h3>', page):
        inner = match.group(1)
        anchor = re.search(r"<a[^>]*>([\s\S]*?)</a>", inner)
        if not anchor:
            continue
        # 360 在 data-mdurl 里给了真实地址，href 是跳转链接
        md = re.search(r'data-mdurl="([^"]+)"', inner)
        href_match = re.search(r'href="([^"]+)"', inner)
        href = html_lib.unescape(md.group(1)) if md else (html_lib.unescape(href_match.group(1)) if href_match else "")
        title = _strip_tags(anchor.group(1))
        if not href or not title:
            continue
        after = page[match.end() : match.end() + 2500]
        desc = re.search(r'<p[^>]*class="res-desc[^"]*"[^>]*>([\s\S]*?)</p>', after)
        snippet = _strip_tags(desc.group(1)) if desc else ""
        results.append({"engine": "so360", "title": title, "url": href, "snippet": snippet[:300]})
        if len(results) >= limit:
            break
    return results


def parse_baidu(page: str, limit: int = 10) -> list[dict]:
    """解析 www.baidu.com 结果页（新版页面标题链接 class 含 cosc-title-a）。"""
    results: list[dict] = []
    seen: set[str] = set()

    def add(title: str, href: str, snippet: str) -> None:
        if not title or not href or href in seen:
            return
        seen.add(href)
        results.append({"engine": "baidu", "title": title, "url": href, "snippet": snippet[:300]})

    # 新版结果：<a class="cosc-title-a ..." href="...">标题</a>
    pattern = re.compile(r'<a[^>]*class="[^"]*cosc-title-a[^"]*"[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>')
    for match in pattern.finditer(page):
        href = html_lib.unescape(match.group(1))
        title = _strip_tags(match.group(2))
        after = page[match.end() : match.end() + 2400]
        abs_match = re.search(
            r'<span[^>]*class="[^"]*(?:content-right|c-abstract)[^"]*"[^>]*>([\s\S]*?)</span>', after
        )
        snippet = _strip_tags(abs_match.group(1)) if abs_match else ""
        add(title, href, snippet)
        if len(results) >= limit:
            return results

    if results:
        return results

    # 兜底：老版结构，h3 里的 baidu 跳转链接
    for match in re.finditer(
        r'<h3[^>]*>[\s\S]*?<a[^>]*href="(http[^"]*baidu\.com/link\?url=[^"]+)"[^>]*>([\s\S]*?)</a>', page
    ):
        add(_strip_tags(match.group(2)), html_lib.unescape(match.group(1)), "")
        if len(results) >= limit:
            break
    return results


# ===== 各引擎搜索入口 =====
def search_bing(query: str, limit: int = 10) -> list[dict]:
    url = "https://cn.bing.com/search?" + urllib.parse.urlencode({"q": query, "setlang": "zh-CN"})
    return parse_bing(_fetch(url), limit)


def search_baidu(query: str, limit: int = 10) -> list[dict]:
    url = "https://www.baidu.com/s?" + urllib.parse.urlencode({"wd": query})
    return parse_baidu(_fetch(url), limit)


def search_so360(query: str, limit: int = 10) -> list[dict]:
    url = "https://www.so.com/s?" + urllib.parse.urlencode({"q": query})
    return parse_so360(_fetch(url), limit)


# ===== 引擎注册表 =====
ENGINES: dict[str, dict] = {
    "bing": {"name": "Bing", "search": search_bing},
    "baidu": {"name": "百度", "search": search_baidu},
    "so360": {"name": "360 搜索", "search": search_so360},
}


def list_engines() -> list[dict]:
    return [{"id": eid, "name": cfg["name"]} for eid, cfg in ENGINES.items()]


def search_engines(
    query: str,
    engine_ids: list[str] | None = None,
    per_engine: int = 10,
) -> dict:
    """并发调用多个搜索引擎，返回 {results: [...], status: [...]}。"""
    selected = [e for e in (engine_ids or list(ENGINES)) if e in ENGINES] or list(ENGINES)

    def run(eid: str) -> list[dict]:
        fn: Callable[[str, int], list[dict]] = ENGINES[eid]["search"]
        return fn(query, per_engine)

    by_engine: dict[str, list[dict]] = {}
    status: dict[str, dict] = {}

    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        futures = {pool.submit(run, eid): eid for eid in selected}
        for future in as_completed(futures):
            eid = futures[future]
            try:
                items = future.result()
                by_engine[eid] = items
                status[eid] = {"id": eid, "name": ENGINES[eid]["name"], "ok": True, "count": len(items), "error": ""}
            except Exception as exc:  # noqa: BLE001 —— 单个引擎失败不影响其它引擎
                by_engine[eid] = []
                status[eid] = {
                    "id": eid,
                    "name": ENGINES[eid]["name"],
                    "ok": False,
                    "count": 0,
                    "error": str(exc),
                }

    # 按注册顺序交替合并：各引擎内部保持原顺序，结果穿插排列
    merged: list[dict] = []
    lists = [by_engine.get(eid, []) for eid in selected]
    max_len = max((len(lst) for lst in lists), default=0)
    for i in range(max_len):
        for lst in lists:
            if i < len(lst):
                merged.append(lst[i])

    return {
        "results": merged,
        "status": [status[eid] for eid in selected],
    }


# ===== 图片搜索（像搜索引擎的图片结果一样，一次给一大堆）=====
def _image_item(link: str, name: str, page: str) -> dict | None:
    """图片结果 → 资源条目（kind=image，前端用「图片」彽标展示）。"""
    link = (link or "").strip()
    if not link.startswith(("http://", "https://")):
        return None
    fname = urllib.parse.unquote(urllib.parse.urlparse(link).path.rsplit("/", 1)[-1])
    ext = filetypes.extension_of(fname) or "jpg"
    return {
        "kind": "image",
        "name": (name or fname or "图片").strip()[:200],
        "size": 0,
        "hash": "",
        "link": link,
        "source": page or link,
        "ext": ext,
        "category": "image",
    }


_BING_IMAGES_URL = "https://cn.bing.com/images/async"


def _bing_images_page(query: str, first: int, count: int = 35) -> list[dict]:
    """拉一页 Bing 图片 async 结果（结果页里每个结果的 m 属性是一坨 JSON：murl/purl/t）。"""
    url = _BING_IMAGES_URL + "?" + urllib.parse.urlencode(
        {"q": query, "first": str(first), "count": str(count), "mmasync": "1"}
    )
    page = _fetch(url)
    items: list[dict] = []
    for match in re.finditer(r'\bm="(\{&quot;.*?&quot;\})"', page):
        try:
            meta = json.loads(html_lib.unescape(match.group(1)))
        except ValueError:
            continue
        item = _image_item(meta.get("murl", ""), meta.get("t", ""), meta.get("purl", ""))
        if item:
            items.append(item)
    return items


def search_images_bing(query: str, limit: int = 60) -> list[dict]:
    """Bing 图片：async 接口分页（每页 ~30 张），并发拉几页凑够 limit。"""
    pages = max(1, min(4, (limit + 29) // 30))
    per_page: list[list[dict]] = []
    with ThreadPoolExecutor(max_workers=pages) as pool:
        futures = [pool.submit(_bing_images_page, query, 1 + i * 35) for i in range(pages)]
        for future in futures:
            try:
                per_page.append(future.result() or [])
            except Exception:  # noqa: BLE001 —— 某一页失败不影响其它页
                per_page.append([])

    merged: list[dict] = []
    seen: set[str] = set()
    for lst in per_page:
        for item in lst:
            link = item.get("link") or ""
            if not link or link in seen:
                continue
            seen.add(link)
            merged.append(item)
            if len(merged) >= limit:
                return merged
    return merged


def search_images_baidu(query: str, limit: int = 60) -> list[dict]:
    """百度图片：acjson 接口直接返回 JSON（thumbURL/middleURL/fromPageTitleEnc）。"""
    url = "https://image.baidu.com/search/acjson?" + urllib.parse.urlencode(
        {
            "tn": "resultjson_com",
            "ipn": "rj",
            "word": query,
            "pn": "0",
            "rn": str(min(60, max(limit, 30))),
        }
    )
    data = json.loads(_fetch(url, headers={"Referer": "https://image.baidu.com/"}))
    items: list[dict] = []
    for row in data.get("data") or []:
        if not isinstance(row, dict):
            continue
        link = row.get("middleURL") or row.get("hoverURL") or row.get("thumbURL") or ""
        name = row.get("fromPageTitleEnc") or row.get("fromPageTitle") or ""
        item = _image_item(link, _strip_tags(name), row.get("fromURLHost") or "https://image.baidu.com/")
        if item:
            items.append(item)
        if len(items) >= limit:
            break
    return items


def search_images(query: str, limit: int = 60) -> list[dict]:
    """Bing 图片 + 百度图片 并发，取回后交替合并去重。"""
    per_bucket: list[list[dict]] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(search_images_bing, query, limit),
            pool.submit(search_images_baidu, query, limit),
        ]
        for future in futures:
            try:
                per_bucket.append(future.result() or [])
            except Exception:  # noqa: BLE001 —— 单个图片源失败不影响另一个
                per_bucket.append([])

    merged: list[dict] = []
    seen: set[str] = set()
    max_len = max((len(lst) for lst in per_bucket), default=0)
    for i in range(max_len):
        for lst in per_bucket:
            if i >= len(lst):
                continue
            link = lst[i].get("link") or ""
            if link and link in seen:
                continue
            if link:
                seen.add(link)
            merged.append(lst[i])
            if len(merged) >= limit:
                return merged
    return merged


# 资源展示排序：真资源在前，图片类（含图片搜索）放最后
_KIND_RANK = {"magnet": 0, "torrent": 1, "ed2k": 2, "pan": 3, "file": 4, "image": 5}


# ===== 结果页资源嗅探 =====
_BILI_VIDEO_RE = re.compile(r"bilibili\.com/video/(BV[0-9A-Za-z]{10}|av\d+)", re.IGNORECASE)
_BILI_READ_RE = re.compile(r"bilibili\.com/read/(?:cv|mobile/)?(\d+)", re.IGNORECASE)


def bilibili_extra(url: str) -> list[dict]:
    """B 站视频 / 专栏的简介里经常放网盘链接 —— 走官方 API 拿简介 + 标签再嗅一遍。"""
    try:
        video = _BILI_VIDEO_RE.search(url)
        if video:
            vid = video.group(1)
            key = "bvid" if vid.lower().startswith("bv") else "aid"
            data = json.loads(
                _fetch(
                    f"https://api.bilibili.com/x/web-interface/view?{key}={vid}",
                    timeout=SNIFF_TIMEOUT,
                    headers={"Referer": "https://www.bilibili.com/"},
                )
            )
            info = data.get("data") or {}
            text = " ".join(str(info.get(k) or "") for k in ("title", "desc", "dynamic"))
            return crawler.parse_pan_links(text, url)
        read = _BILI_READ_RE.search(url)
        if read:
            data = json.loads(
                _fetch(
                    f"https://api.bilibili.com/x/article/view?id={read.group(1)}",
                    timeout=SNIFF_TIMEOUT,
                    headers={"Referer": "https://www.bilibili.com/"},
                )
            )
            info = data.get("data") or {}
            text = " ".join(str(info.get(k) or "") for k in ("title", "summary", "content"))
            text = html_lib.unescape(re.sub(r"<[^>]+>", " ", text))
            return crawler.parse_pan_links(text, url)
    except Exception:  # noqa: BLE001 —— B 站接口抽风不影响正常嗅探
        return []
    return []


def sniff_result_pages(
    urls: list[str],
    timeout: float = SNIFF_TIMEOUT,
    on_page: Callable[[int, str, list[dict], str], None] | None = None,
) -> list[dict]:
    """并发抓取一批页面并嗅探资源链接（magnet / .torrent / ed2k / 普通文件 / 图片）。

    on_page(index, url, items, error) 在每个页面抓完后回调（用于实时进度与流式渲染）。
    """
    found_by_index: dict[int, list[dict]] = {}
    errors_by_index: dict[int, str] = {}

    def fetch_one(url: str) -> list[dict]:
        items = crawler.extract_items(_fetch(url, timeout=timeout), url)
        # B 站：页面正文在 JS 里，简介靠 API 补
        extra = bilibili_extra(url)
        if extra:
            known = {crawler.item_key(i) for i in items}
            for item in extra:
                if crawler.item_key(item) not in known:
                    items.append(item)
        return items

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(urls)))) as pool:
        futures = {pool.submit(fetch_one, url): i for i, url in enumerate(urls)}
        for future in as_completed(futures):
            index = futures[future]
            url = urls[index]
            try:
                found = future.result()
                found_by_index[index] = found
            except Exception as exc:  # noqa: BLE001 —— 页面打不开就跳过
                found = []
                found_by_index[index] = found
                errors_by_index[index] = str(exc)
            if on_page:
                on_page(index + 1, url, found, errors_by_index.get(index, ""))

    items: list[dict] = []
    seen: set[str] = set()
    for i in range(len(urls)):
        for item in found_by_index.get(i, []):
            key = crawler.item_key(item)
            if key and key not in seen:
                seen.add(key)
                items.append(item)
    return items


def _apply_query_filters(term: str, site: str = "", exclude: str = "") -> str:
    """高级搜索：把「限定站点 site:」和「排除词 -词」拼到查询词后面。"""
    out = (term or "").strip()
    for host in re.split(r"[\s,，]+", site or ""):
        host = host.strip().replace(" ", "")
        if host:
            out = f"{out} site:{host}"
    for word in re.split(r"[\s,，]+", exclude or ""):
        word = word.strip()
        if word:
            out = f"{out} -{word}"
    return out


def web_search(
    query: str,
    engine_ids: list[str] | None = None,
    per_engine: int = 10,
    sniff_limit: int = 15,
    expand: bool = True,
    on_event: Callable[[dict], None] | None = None,
    with_images: bool = True,
    with_pan: bool = True,
    site: str = "",
    exclude: str = "",
) -> dict:
    """联网搜索：并发调用多个搜索引擎（含资源词扩展查询）+ 对最可能的 N 个结果页做资源嗅探。

    expand=True 时除了原始关键词，还会自动加搜「关键词 magnet」「关键词 ed2k」——
    更容易命中带资源链接的页面（经典资源嗅探器的做法）。
    with_images / with_pan 控制是否做图片搜索 / 从结果摘要里提取网盘链接；
    site / exclude 是高级搜索里的「限定站点」与「排除关键词」。

    on_event 回调用于实时进度推送，事件类型：
      results     {engine, name, items}      每个（引擎×查询变体）回来就推一批，供前端边搜边显示
      engine_done {engine, name, ok, count, error}
      images      {count, items}             图片搜索结果（Bing 图片 + 百度图片）
      sniff_start {total}
      sniff_page  {index, total, url, found, items, error}
      sniff_done  {total}
    """

    def emit(event: dict) -> None:
        if on_event:
            try:
                on_event(event)
            except Exception:  # noqa: BLE001 —— 进度回调出错不影响搜索
                pass

    selected = [e for e in (engine_ids or list(ENGINES)) if e in ENGINES] or list(ENGINES)
    variants = [_apply_query_filters(query, site, exclude)]
    if expand:
        # 中文关键字加「下载 / 磁力」比只加 magnet / ed2k 更容易命中资源页
        variants += [
            _apply_query_filters(f"{query} 下载", site, exclude),
            _apply_query_filters(f"{query} 磁力", site, exclude),
            _apply_query_filters(f"{query} ed2k", site, exclude),
        ]

    def run_task(eid: str, term: str) -> list[dict]:
        fn: Callable[[str, int], list[dict]] = ENGINES[eid]["search"]
        return fn(term, per_engine)

    # 所有 (引擎 × 查询变体) 一起并发
    collected: dict[tuple[str, int], list[dict]] = {}
    ok_engines: set[str] = set()
    errors: dict[str, str] = {}
    remaining = {eid: len(variants) for eid in selected}

    with ThreadPoolExecutor(max_workers=len(selected) * len(variants)) as pool:
        futures = {}
        for eid in selected:
            for vi in range(len(variants)):
                futures[pool.submit(run_task, eid, variants[vi])] = (eid, vi)
        # 图片搜索同时并发（图片像搜索引擎一样多），结果作为资源流式推给前端
        image_future = pool.submit(search_images, query) if with_images else None
        for future in as_completed(futures):
            eid, vi = futures[future]
            try:
                items = future.result()
                collected[(eid, vi)] = items
                ok_engines.add(eid)
                # 一边搜一边显示：这个任务的结果立刻推给前端（前端按 URL 去重）
                if items:
                    emit({"type": "results", "engine": eid, "name": ENGINES[eid]["name"], "items": items})
            except Exception as exc:  # noqa: BLE001 —— 单个任务失败不影响其它
                collected[(eid, vi)] = []
                errors[eid] = str(exc)
            remaining[eid] -= 1
            if remaining[eid] == 0:
                # 该引擎的所有查询变体都回来了 → 推一条进度
                urls_seen: set[str] = set()
                for v in range(len(variants)):
                    for result in collected.get((eid, v), []):
                        url = result.get("url") or ""
                        if url:
                            urls_seen.add(url)
                ok = eid in ok_engines
                emit(
                    {
                        "type": "engine_done",
                        "engine": eid,
                        "name": ENGINES[eid]["name"],
                        "ok": ok,
                        "count": len(urls_seen),
                        "error": "" if ok else errors.get(eid, ""),
                    }
                )

    # 图片结果（失败/超时就当没有，不影响文字搜索）
    images: list[dict] = []
    if image_future is not None:
        try:
            images = image_future.result() or []
        except Exception:  # noqa: BLE001
            images = []
    if images:
        emit({"type": "images", "count": len(images), "items": images})

    # 每个引擎内部去重（变体之间的重复 URL）
    per_engine_lists: dict[str, list[dict]] = {}
    for eid in selected:
        seen_local: set[str] = set()
        lst: list[dict] = []
        for vi in range(len(variants)):
            for result in collected.get((eid, vi), []):
                url = result.get("url") or ""
                if url and url in seen_local:
                    continue
                seen_local.add(url)
                lst.append(result)
        per_engine_lists[eid] = lst

    # 引擎之间交替合并（跨引擎去重）
    merged: list[dict] = []
    seen_global: set[str] = set()
    lists = [per_engine_lists[eid] for eid in selected]
    max_len = max((len(lst) for lst in lists), default=0)
    for i in range(max_len):
        for lst in lists:
            if i < len(lst):
                url = lst[i].get("url") or ""
                if url and url in seen_global:
                    continue
                if url:
                    seen_global.add(url)
                merged.append(lst[i])

    status = [
        {
            "id": eid,
            "name": ENGINES[eid]["name"],
            "ok": eid in ok_engines,
            "count": len(per_engine_lists[eid]),
            "error": "" if eid in ok_engines else errors.get(eid, ""),
        }
        for eid in selected
    ]

    # 搜索结果本身的 URL / 标题 / 摘要里也可能直接带着网盘链接（贴吧、论坛、抄文站…）
    pan_items: list[dict] = []
    seen_pan: set[str] = set()
    if with_pan:
        for result in merged:
            blob = " ".join(str(result.get(key) or "") for key in ("url", "title", "snippet"))
            for item in crawler.parse_pan_links(blob, result.get("url") or ""):
                link = item.get("link") or ""
                if link and link not in seen_pan:
                    seen_pan.add(link)
                    pan_items.append(item)
    if pan_items:
        emit({"type": "pan", "count": len(pan_items), "items": pan_items})

    def priority(result: dict) -> int:
        text = " ".join(
            str(result.get(key) or "") for key in ("title", "url", "snippet")
        ).lower()
        # 0：一看就是资源页（磁力 / 种子 / 网盘 / 提取码）
        if any(
            k in text
            for k in ("magnet", "torrent", "ed2k", "种子", "磁力", "提取码", "网盘", " pan.", "pan.baidu", "pan.quark")
        ):
            return 0
        # 3：百科 / 词典 / 维基这类页面基本不会有资源，排到最后
        if any(k in text for k in ("百科", "baike", "wiki", "zdic", "汉典", "字典", "词典")):
            return 3
        # 1：下载 / 资源类页面
        if any(k in text for k in ("download", "下载", "资源", "镜像", "百度云", "蓝光", "字幕组")):
            return 1
        return 2

    candidates = [
        r for r in merged if isinstance(r.get("url"), str) and r["url"].startswith(("http://", "https://"))
    ]
    candidates.sort(key=priority)  # 稳定排序：同优先级保持原顺序
    sniff_urls: list[str] = []
    for result in candidates:
        if result["url"] not in sniff_urls:
            sniff_urls.append(result["url"])
        if len(sniff_urls) >= max(0, sniff_limit):
            break

    emit({"type": "sniff_start", "total": len(sniff_urls)})
    sniffed = sniff_result_pages(
        sniff_urls,
        on_page=lambda index, url, found, error: emit(
            {
                "type": "sniff_page",
                "index": index,
                "total": len(sniff_urls),
                "url": url,
                "found": len(found),
                "items": found,
                "error": error,
            }
        ),
    )

    # 网盘 + 图片 + 结果页嗅探到的资源合并去重，再按「像不像资源」排序
    resources: list[dict] = []
    seen_res: set[str] = set()
    for item in [*pan_items, *images, *sniffed]:
        key = crawler.item_key(item) or item.get("link") or ""
        if key and key in seen_res:
            continue
        if key:
            seen_res.add(key)
        resources.append(item)
    resources.sort(key=lambda it: _KIND_RANK.get(it.get("kind") or "", 6))
    emit({"type": "sniff_done", "total": len(resources)})

    return {
        "query": query,
        "engines": status,
        "results": merged,
        "resources": resources,
        "sniffedPages": len(sniff_urls),
    }


# ===== 多关键字搜索 =====
MAX_KEYWORDS = 5
# 分隔符：下划线 / 空白 / 逗号 / 顿号 / 分号；顺便把用户习惯写的 " or " 也当分隔符（多关键字是同义词，不是布尔 OR）
_KEYWORD_SEP_RE = re.compile(r"\s+(?:or|OR)\s+|[\s,，、;；_]+")


def split_keywords(query: str, limit: int = MAX_KEYWORDS) -> list[str]:
    """把查询串按 下划线 / 空白 / 逗号 / 顿号 / 分号 拆成多个关键字（去重、限量）。

    例："ubuntu_24.04_iso" → ["ubuntu", "24.04", "iso"]
    """
    seen: set[str] = set()
    keywords: list[str] = []
    for part in _KEYWORD_SEP_RE.split(query or ""):
        part = part.strip()
        key = part.lower()
        if not part or key in seen:
            continue
        seen.add(key)
        keywords.append(part)
        if len(keywords) >= max(1, limit):
            break
    return keywords


def multi_web_search(
    queries: list[str],
    engine_ids: list[str] | None = None,
    per_engine: int = 10,
    sniff_limit: int = 15,
    expand: bool = True,
    on_event: Callable[[dict], None] | None = None,
    with_images: bool = True,
    with_pan: bool = True,
    site: str = "",
    exclude: str = "",
) -> dict:
    """多关键字联网搜索：逐个关键字单独查询（每个关键字内部仍是 引擎 × 变体 全并发），
    再把各关键字的网页结果、嗅探到的资源合并去重。

    单关键字时直接走 web_search，行为与返回值完全不变。

    事件（除 web_search 原有事件外）：
      keyword_start {kwIndex, kwTotal, keyword}
      keyword_done  {kwIndex, kwTotal, keyword, pages, resources}
    """
    keywords = [q for q in queries if q]
    if not keywords:
        keywords = [""]
    if len(keywords) == 1:
        result = web_search(
            keywords[0],
            engine_ids=engine_ids,
            per_engine=per_engine,
            sniff_limit=sniff_limit,
            expand=expand,
            on_event=on_event,
            with_images=with_images,
            with_pan=with_pan,
            site=site,
            exclude=exclude,
        )
        result["keywords"] = keywords
        return result

    def emit(event: dict) -> None:
        if on_event:
            try:
                on_event(event)
            except Exception:  # noqa: BLE001 —— 进度回调出错不影响搜索
                pass

    merged_results: list[dict] = []
    seen_urls: set[str] = set()
    merged_resources: list[dict] = []
    seen_resource_keys: set[str] = set()
    sniffed_pages = 0

    engine_urls: dict[str, set[str]] = {}  # 每个引擎命中的唯一 URL（跨关键字累计）
    engine_order: list[str] = []
    engine_names: dict[str, str] = {}
    engine_ok: dict[str, bool] = {}
    engine_error: dict[str, str] = {}

    for index, keyword in enumerate(keywords, start=1):
        emit({"type": "keyword_start", "kwIndex": index, "kwTotal": len(keywords), "keyword": keyword})
        result = web_search(
            keyword,
            engine_ids=engine_ids,
            per_engine=per_engine,
            sniff_limit=sniff_limit,
            expand=expand,
            on_event=on_event,
            with_images=with_images,
            with_pan=with_pan,
            site=site,
            exclude=exclude,
        )

        for status in result.get("engines", []):
            eid = status.get("id") or ""
            if eid not in engine_names:
                engine_order.append(eid)
                engine_names[eid] = status.get("name") or eid
                engine_ok[eid] = False
            engine_ok[eid] = engine_ok[eid] or bool(status.get("ok"))
            if status.get("error"):
                engine_error[eid] = status["error"]

        for item in result.get("results", []):
            url = item.get("url") or ""
            eid = item.get("engine") or ""
            if eid:
                engine_urls.setdefault(eid, set()).add(url)
            if url and url in seen_urls:
                continue
            if url:
                seen_urls.add(url)
            merged_results.append(item)

        for item in result.get("resources", []):
            key = crawler.item_key(item) or (item.get("link") or "")
            if key and key in seen_resource_keys:
                continue
            if key:
                seen_resource_keys.add(key)
            merged_resources.append(item)

        sniffed_pages += int(result.get("sniffedPages") or 0)
        emit(
            {
                "type": "keyword_done",
                "kwIndex": index,
                "kwTotal": len(keywords),
                "keyword": keyword,
                "pages": len(result.get("results", [])),
                "resources": len(result.get("resources", [])),
            }
        )

    status = [
        {
            "id": eid,
            "name": engine_names.get(eid, eid),
            "ok": engine_ok.get(eid, False),
            "count": len(engine_urls.get(eid, ())),
            "error": "" if engine_ok.get(eid) else engine_error.get(eid, ""),
        }
        for eid in engine_order
    ]

    return {
        "query": " ".join(keywords),
        "keywords": keywords,
        "engines": status,
        "results": merged_results,
        "resources": merged_resources,
        "sniffedPages": sniffed_pages,
    }
