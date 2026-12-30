# P2P_searcher_by_Scena

一个极简的 **P2P 下载 / 搜索器**（学习 / 演示用）。

- **前端**：原生 HTML + CSS + JavaScript（零依赖、无构建）
- **爬虫模块**：Python（仅标准库，无需 pip 安装）

## 目录结构

```
index.html          页面结构
style.css           样式
app.js              前端逻辑（WebRTC 手动信令 / 文件共享 / 搜索 / 下载）
crawler/crawler.py  爬虫模块（Python）：提取网页里的 magnet / .torrent 链接生成索引
data/index.json     爬虫输出的 JSON 索引（首次运行爬虫后生成）
```

## 快速开始（P2P 文件共享 demo）

1. 用浏览器直接打开 `index.html`（或先起静态服务器：`python -m http.server 8080`，再访问 `http://localhost:8080`）
2. 开两个标签页（或两台设备），一个当 **发起方 A**，一个当 **加入方 B**：
   1. A 点「创建 Offer」→ 复制生成的文本发给 B
   2. B 粘贴 Offer → 点「生成 Answer」→ 复制 Answer 发回 A
   3. A 粘贴 Answer → 点「完成连接」
3. 连接建立后：
   - 任意一方在「共享我的文件」里选文件，对端会自动收到文件清单
   - 在「搜索」框输入关键词，点「下载」即可通过 P2P 数据通道直传文件

> 当前版本没有信令服务器，所以需要手动复制 Offer / Answer 文本一次。

## 爬虫模块（Python）

从网页中提取 `magnet:` 与 `.torrent` 链接，写成可搜索的 JSON 索引：

```bash
# 抓取一个或多个页面（结果会合并进 data/index.json，按 infohash / 链接去重）
python crawler/crawler.py https://example.com/page --out data/index.json

# 离线自测解析器（不访问网络）
python crawler/crawler.py --selftest
```

输出示例：

```json
{
  "generated_at": "2026-12-30T08:00:00+00:00",
  "sources": ["https://example.com/page"],
  "items": [
    {
      "kind": "magnet",
      "infohash": "abcdef0123456789abcdef0123456789abcdef01",
      "name": "Ubuntu Demo.iso",
      "size_text": "1.2 GB",
      "magnet": "magnet:?xt=urn:btih:...",
      "source": "https://example.com/page"
    }
  ]
}
```

> 请只抓取允许访问的公开页面，遵守目标站点的 robots.txt 与当地法律法规。

## 路线图

- [ ] 信令服务器（免去手动复制 Offer / Answer）
- [ ] DHT / 磁力链接解析与下载
- [ ] 爬虫：多页翻页、定时调度、失败重试
- [ ] 索引搜索与前端整合
