# P2P_searcher_by_Scena

一个复刻 2010 年代「**全网搜索 + BT 资源嗅探**」形态的本地工具（学习 / 演示用）：
爬虫去页面里嗅探资源链接（磁力 / 种子 / eD2k）→ 写入索引 → 网页上全文搜索。

- **前端**：原生 HTML + CSS + JavaScript（零依赖、无构建）
- **后端 & 爬虫**：Python（仅标准库，无需 pip 安装）

## 目录结构

```
index.html          页面结构（「P2P 搜索」与「嗅探」两页）
style.css           样式
app.js              前端逻辑（页面切换 / 搜索 / 分页 / 复制链接 / 触发嗅探）
server.py           本地服务：静态页面 + 搜索 API + 触发爬虫
crawler/crawler.py  爬虫 / 嗅探模块：从网页提取 magnet / .torrent / ed2k 链接
data/index.json     索引文件（运行后生成）
```

## 启动

```bash
python server.py            # 默认 http://127.0.0.1:8080
# 或指定端口
python server.py --port 9000
```

打开 http://127.0.0.1:8080 即可看到搜索界面。

## 使用流程

界面分两页，用顶栏的「P2P 搜索」/「嗅探」按钮切换（地址栏 `#p2p` / `#sniff` 可直达）：

1. 在「嗅探」页粘贴页面地址（每行一个），点「抓取并入库」
2. 爬虫嗅探页面里的 `magnet:` / `.torrent` / `ed2k://` 链接，写入 `data/index.json`
3. 切到「P2P 搜索」页：输入关键词即可搜索（空格分词、全部命中），支持按类型筛选、按大小/时间/名称排序
4. 结果里可以一键复制链接（磁力 / eD2k 链接可交给下载工具打开）

爬虫也可以脱离界面单独运行：

```bash
python crawler/crawler.py https://example.com/page --out data/index.json --limit 100 --delay 1
python crawler/crawler.py --selftest    # 离线自测嗅探逻辑，不访问网络
```

## 索引格式

```json
{
  "generated_at": "2026-12-30T12:00:00+00:00",
  "sources": ["https://example.com/page"],
  "count": 1,
  "items": [
    {
      "kind": "magnet",
      "name": "Ubuntu Demo.iso",
      "size": 1288490188,
      "hash": "abcdef0123456789abcdef0123456789abcdef01",
      "link": "magnet:?xt=urn:btih:...",
      "source": "https://example.com/page",
      "added_at": "2026-12-30T12:00:00+00:00"
    }
  ]
}
```

`kind` 取值：`magnet`（磁力链接）/ `torrent`（.torrent 链接）/ `ed2k`（电驴链接）。

## HTTP API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/search?q=&kind=&sort=&page=&pageSize=` | 搜索索引，`sort` 可选 `time` / `size` / `name` |
| GET | `/api/stats` | 索引概况（总条数、类型分布、来源数、更新时间）|
| POST | `/api/crawl` | 触发嗅探，body：`{"urls": ["https://..."], "limit": 100, "delay": 0.5}` |

## 路线图

- [ ] 爬虫：多页翻页、定时调度、失败重试、并发抓取
- [ ] 索引：SQLite / 倒排索引，支持更大数据量
- [ ] 嗅探范围：更宽的链接规则、页面编码 / 压缩处理
- [ ] 磁力链接解析（提取真实文件列表与大小）

> 请只抓取允许访问的公开页面，遵守目标站点的 robots.txt 与当地法律法规；本项目仅用于技术演示。
