#!/usr/bin/env python3
"""P2P Searcher by Scena —— 本地搜索服务（仅标准库）

用法:
    python server.py [--port 8080]

提供:
    GET  /               前端搜索页（index.html / style.css / app.js）
    GET  /api/search     搜索本地索引（多关键字 AND，容错模糊匹配；按文件类型/后缀筛选）：?q=&type=&ext=&sort=&page=&pageSize=
    GET  /api/filetypes  文件类型分类表（分类 + 后缀），给前端「类型」悬浮窗用
    GET  /api/websearch  联网搜索（直接调用搜索引擎 + 嗅探结果页；多关键字逐个查再合并去重）：?q=&engines=&limit=&sniff=
    GET  /api/websearch/stream  SSE 流式联网搜索（实时推送每个引擎 / 每个嗅探页的进度）
    GET  /api/engines    列出已接入的搜索引擎
    GET  /api/stats      索引概况
    POST /api/crawl      触发嗅探：{"urls": ["https://..."], "limit": 100, "delay": 0.5}
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from datetime import datetime
from difflib import SequenceMatcher
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from crawler import crawler, engines, filetypes

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "data" / "index.json"

_crawl_lock = threading.Lock()


# ===== 数据访问 =====
def load_index() -> dict:
    index = crawler.load_index(INDEX)
    index.setdefault("items", [])
    index.setdefault("sources", [])
    return index


# ===== 模糊搜索打分 =====
_SEP_RE = re.compile(r"[\s\-_./\\|:,，、()（）\[\]【】]+")


def normalize_text(text: str) -> str:
    """小写并把常见分隔符统一成空格，便于模糊匹配。"""
    return _SEP_RE.sub(" ", (text or "").lower()).strip()


def _subsequence_in_windows(token: str, words: list[str], max_span: int = 2) -> bool:
    """在相邻 1~2 个单词拼成的片段里做子序列匹配，避免跨整句乱配。"""
    for i in range(len(words)):
        for span in range(1, max_span + 1):
            if i + span > len(words):
                break
            joined = "".join(words[i : i + span])
            it = iter(joined)
            if all(ch in it for ch in token):
                return True
    return False


def token_score(token: str, haystack: str, words: list[str]) -> float:
    """单个查询词在目标文本中的匹配得分（0~1）。"""
    if not token:
        return 0.0
    # 完整词命中（如 "iso" → "…ubuntu 24 04 desktop amd64 iso"）
    if token in words:
        return 1.0
    # 完整子串
    if token in haystack:
        return 0.9 + 0.1 * min(1.0, len(token) / max(len(haystack), 1))
    # 词前缀（如 "ubu" → "ubuntu"）
    if any(word.startswith(token) for word in words):
        return 0.85
    # 相邻词子序列（如 "ub24" → "ubuntu 24"）；短词容易误命中，只对 4 字符以上启用
    if len(token) >= 4 and _subsequence_in_windows(token, words):
        return 0.55
    # 相似度（拼写错误，如 "ubunut" → "ubuntu"）；短词误伤率高，仅 3 字符以上启用
    if len(token) >= 3:
        best = 0.0
        for word in words:
            if len(word) < 2 or abs(len(word) - len(token)) > max(3, len(token)):
                continue
            ratio = SequenceMatcher(None, token, word).ratio()
            if ratio > best:
                best = ratio
        if best >= 0.62:
            return 0.5 * best
    return 0.0


def fuzzy_score(tokens: list[str], item: dict) -> float:
    """整条记录对查询词的得分；0 表示不匹配。

    多关键字 = AND 语义：每个关键字都必须命中（仍允许拼写容错 / 缩写），
    命中越多、越精确的排越前。
    """
    haystack = normalize_text(f"{item.get('name', '')} {item.get('link', '')}")
    if not haystack or not tokens:
        return 0.0
    words = haystack.split()
    scores = [token_score(token, haystack, words) for token in tokens]
    if any(s <= 0 for s in scores):
        return 0.0  # 有一个关键字没命中就不算匹配
    return sum(scores) / len(tokens) + 0.15  # 全部命中的加成


def search_items(q: str, type_id: str, ext: str, sort: str, page: int, page_size: int) -> dict:
    """模糊搜索 + 文件类型筛选（分类 / 后缀）+ 排序 + 分页。"""
    data = load_index()
    items = data.get("items", [])

    if (type_id and type_id != "all") or ext:
        items = [i for i in items if filetypes.matches(i.get("name", ""), type_id, ext)]

    tokens = [t for t in normalize_text(q).split() if t]
    scored: list[tuple[float, dict]] = []
    if tokens:
        for item in items:
            score = fuzzy_score(tokens, item)
            if score > 0:
                scored.append((score, item))
    else:
        scored = [(0.0, item) for item in items]

    def added_at(it: dict) -> str:
        return it.get("added_at") or ""

    if sort == "size":
        scored.sort(key=lambda pair: (pair[1].get("size") or 0, added_at(pair[1])), reverse=True)
    elif sort == "name":
        scored.sort(key=lambda pair: (pair[1].get("name") or "").lower())
    elif sort == "time" or not tokens:
        scored.sort(key=lambda pair: added_at(pair[1]), reverse=True)
    else:  # relevance（默认）：先按相关度，再按时间
        scored.sort(key=lambda pair: (pair[0], added_at(pair[1])), reverse=True)

    total = len(scored)
    page = max(page, 1)
    page_size = max(1, min(page_size, 200))
    start = (page - 1) * page_size
    page_items = []
    for _, item in scored[start : start + page_size]:
        name = item.get("name", "")
        # 补上文件后缀 / 所属文件类型，方便前端展示
        page_items.append({**item, "ext": filetypes.extension_of(name), "category": filetypes.category_of(name)})
    return {
        "total": total,
        "page": page,
        "pageSize": page_size,
        "keywords": tokens,
        "type": type_id or "all",
        "ext": ext or "",
        "items": page_items,
    }


def stats() -> dict:
    data = load_index()
    items = data.get("items", [])
    categories: dict[str, int] = {}
    for item in items:
        cid = filetypes.category_of(item.get("name", ""))
        categories[cid] = categories.get(cid, 0) + 1
    return {
        "total": len(items),
        "categories": categories,
        "sources": len(data.get("sources", [])),
        "generatedAt": data.get("generated_at") or "",
    }


# ===== 高级搜索参数（对应前端的设置面板）=====
def _flag(qs: dict, name: str, default: bool = True) -> bool:
    """读一个布尔开关：没传就用默认值，传 0/false/off/no 算关。"""
    raw = (qs.get(name) or [""])[0].strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "off", "no")


def websearch_options(qs: dict) -> dict:
    """从查询串里取联网搜索的选项：引擎、条数、嗅探页数、开关、限定站点、排除词。"""
    raw_engines = (qs.get("engines") or [""])[0].strip()
    engine_ids = [e.strip() for e in raw_engines.split(",") if e.strip()] or None
    try:
        per_engine = int((qs.get("limit") or ["20"])[0])
        sniff_limit = int((qs.get("sniff") or ["15"])[0])
    except ValueError:
        per_engine, sniff_limit = 20, 15
    return {
        "engine_ids": engine_ids,
        "per_engine": max(1, min(per_engine, 20)),
        "sniff_limit": max(0, min(sniff_limit, 30)),
        "expand": _flag(qs, "expand", True),
        "split": _flag(qs, "split", True),
        "with_images": _flag(qs, "images", True),
        "with_pan": _flag(qs, "pan", True),
        "site": (qs.get("site") or [""])[0].strip()[:120],
        "exclude": (qs.get("exclude") or [""])[0].strip()[:120],
    }


def websearch_keywords(query: str, split: bool) -> list[str]:
    """关掉「多关键字逐个查」时，把整串查询词当一个关键字。"""
    return engines.split_keywords(query) if split else [query]


# ===== HTTP 服务 =====
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {fmt % args}")

    def end_headers(self) -> None:
        """本地工具：所有响应都让浏览器回源校验，改了 css / js 刷新就能看到最新版。"""
        sent = getattr(self, "_headers_buffer", [])
        if not any(b"Cache-Control" in line for line in sent):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _json(self, obj: dict, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 —— http.server 约定的方法名
        url = urlparse(self.path)

        if url.path == "/api/search":
            qs = parse_qs(url.query)
            try:
                page = int((qs.get("page") or ["1"])[0])
                page_size = int((qs.get("pageSize") or ["20"])[0])
            except ValueError:
                page, page_size = 1, 20
            result = search_items(
                q=(qs.get("q") or [""])[0],
                type_id=(qs.get("type") or ["all"])[0],
                ext=(qs.get("ext") or [""])[0],
                sort=(qs.get("sort") or ["relevance"])[0],
                page=page,
                page_size=page_size,
            )
            return self._json(result)

        if url.path == "/api/filetypes":
            return self._json({"categories": filetypes.all_categories()})

        if url.path == "/api/stats":
            return self._json(stats())

        if url.path == "/api/engines":
            return self._json({"engines": engines.list_engines()})

        if url.path == "/api/websearch":
            qs = parse_qs(url.query)
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                return self._json({"error": "缺少 q 参数"}, 400)

            opts = websearch_options(qs)
            split = opts.pop("split")
            result = engines.multi_web_search(websearch_keywords(q, split), **opts)
            result["query"] = q
            return self._json(result)

        if url.path == "/api/websearch/stream":
            return self._handle_websearch_stream(url)

        return super().do_GET()

    def _handle_websearch_stream(self, url) -> None:
        """SSE 流式联网搜索：每完成一个引擎 / 嗅探一个页面就推一条事件。"""
        qs = parse_qs(url.query)
        q = (qs.get("q") or [""])[0].strip()
        if not q:
            return self._json({"error": "缺少 q 参数"}, 400)

        opts = websearch_options(qs)
        split = opts.pop("split")

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def emit(event: dict) -> None:
            try:
                payload = json.dumps(event, ensure_ascii=False)
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
            except OSError:
                # 前端切了新关键词 / 关页 → 连接断了（Windows 是 ConnectionAbortedError，属 OSError）
                pass

        try:
            keywords = websearch_keywords(q, split)
            emit({"type": "start", "query": q, "keywords": keywords})
            result = engines.multi_web_search(keywords, on_event=emit, **opts)
            result["query"] = q
            emit({"type": "done", **result})
        except Exception as exc:  # noqa: BLE001
            emit({"type": "error", "message": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        if url.path != "/api/crawl":
            return self._json({"error": "not found"}, 404)

        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._json({"error": "请求体不是合法 JSON"}, 400)

        raw_urls = payload.get("urls") or []
        if not isinstance(raw_urls, list):
            return self._json({"error": "urls 必须是数组"}, 400)

        urls = [str(u).strip() for u in raw_urls if str(u).strip()]
        urls = [u for u in urls if u.startswith(("http://", "https://", "file://"))]
        if not urls:
            return self._json({"error": "请至少提供一个 http(s):// 开头的页面地址"}, 400)

        try:
            limit = int(payload.get("limit") or 0)
            delay = float(payload.get("delay", 0.5))
        except (TypeError, ValueError):
            return self._json({"error": "limit / delay 必须是数字"}, 400)

        # 同一时间只允许一个抓取任务，避免并发写索引
        with _crawl_lock:
            result = crawler.crawl_urls(urls, INDEX, limit=limit, delay=delay)
        return self._json(result)


def main() -> int:
    parser = argparse.ArgumentParser(description="P2P Searcher 本地搜索服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    INDEX.parent.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"[*] P2P Searcher 已启动：http://{args.host}:{args.port}")
    print(f"[*] 索引文件：{INDEX}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] 已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
