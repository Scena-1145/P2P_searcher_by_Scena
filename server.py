#!/usr/bin/env python3
"""P2P Searcher by Scena —— 本地搜索服务（仅标准库）

用法:
    python server.py [--port 8080]

提供:
    GET  /               前端搜索页（index.html / style.css / app.js）
    GET  /api/search     搜索本地索引：?q=&kind=&sort=&page=&pageSize=
    GET  /api/websearch  联网搜索（直接调用搜索引擎 + 嗅探结果页）：?q=&engines=&limit=&sniff=
    GET  /api/engines    列出已接入的搜索引擎
    GET  /api/stats      索引概况
    POST /api/crawl      触发嗅探：{"urls": ["https://..."], "limit": 100, "delay": 0.5}
"""

from __future__ import annotations

import argparse
import json
import threading
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from crawler import crawler, engines

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "data" / "index.json"

_crawl_lock = threading.Lock()


# ===== 数据访问 =====
def load_index() -> dict:
    index = crawler.load_index(INDEX)
    index.setdefault("items", [])
    index.setdefault("sources", [])
    return index


def search_items(q: str, kind: str, sort: str, page: int, page_size: int) -> dict:
    """按关键词（空格分词，全部命中）/ 类型过滤，排序后分页返回。"""
    data = load_index()
    items = data.get("items", [])

    tokens = [t for t in (q or "").lower().split() if t]
    if tokens:

        def match(item: dict) -> bool:
            haystack = f"{item.get('name', '')} {item.get('link', '')}".lower()
            return all(t in haystack for t in tokens)

        items = [i for i in items if match(i)]

    if kind and kind != "all":
        items = [i for i in items if i.get("kind") == kind]

    if sort == "size":
        items = sorted(items, key=lambda i: i.get("size") or 0, reverse=True)
    elif sort == "name":
        items = sorted(items, key=lambda i: (i.get("name") or "").lower())
    else:  # time（默认）
        items = sorted(items, key=lambda i: i.get("added_at") or "", reverse=True)

    total = len(items)
    page = max(page, 1)
    page_size = max(1, min(page_size, 200))
    start = (page - 1) * page_size
    return {
        "total": total,
        "page": page,
        "pageSize": page_size,
        "items": items[start : start + page_size],
    }


def stats() -> dict:
    data = load_index()
    items = data.get("items", [])
    kinds: dict[str, int] = {}
    for item in items:
        k = item.get("kind") or "unknown"
        kinds[k] = kinds.get(k, 0) + 1
    return {
        "total": len(items),
        "kinds": kinds,
        "sources": len(data.get("sources", [])),
        "generatedAt": data.get("generated_at") or "",
    }


# ===== HTTP 服务 =====
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {fmt % args}")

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
                kind=(qs.get("kind") or ["all"])[0],
                sort=(qs.get("sort") or ["time"])[0],
                page=page,
                page_size=page_size,
            )
            return self._json(result)

        if url.path == "/api/stats":
            return self._json(stats())

        if url.path == "/api/engines":
            return self._json({"engines": engines.list_engines()})

        if url.path == "/api/websearch":
            qs = parse_qs(url.query)
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                return self._json({"error": "缺少 q 参数"}, 400)

            raw_engines = (qs.get("engines") or [""])[0].strip()
            engine_ids = [e.strip() for e in raw_engines.split(",") if e.strip()] or None
            try:
                per_engine = int((qs.get("limit") or ["10"])[0])
                sniff_limit = int((qs.get("sniff") or ["6"])[0])
            except ValueError:
                per_engine, sniff_limit = 10, 6

            result = engines.web_search(
                q,
                engine_ids=engine_ids,
                per_engine=max(1, min(per_engine, 20)),
                sniff_limit=max(0, min(sniff_limit, 10)),
            )
            return self._json(result)

        return super().do_GET()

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
