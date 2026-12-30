# P2P_searcher_by_Scena

一个复刻 2010 年代「**全网搜索 + BT 资源嗅探**」形态的本地工具（学习 / 演示用）：
用户输入关键词 → 后端**实时调用多个搜索引擎** → 展示网页结果并**嗅探结果页里的资源链接**（磁力 / 种子 / eD2k）。

- **前端**：原生 HTML + CSS + JavaScript（零依赖、无构建）
- **后端 & 爬虫**：Python（仅标准库，无需 pip 安装）
- **已接入搜索引擎**：Bing（cn.bing.com）、百度、360 搜索
- **界面**：Header 仿泉美官网（贴顶，滚过 60px 收成居中的玻璃胶囊）；配色令牌取自泉美 `@repo/ui` Carbon Frost，**深浅色自动跟随系统**（可手动切，按钮在 Header 右侧）；**主色（按钮 / 激活导航 / 链接 / 进度条）跟随 Windows 系统强调色**（CSS `AccentColor`），不支持的浏览器默认用 `#39c5bb`

## 目录结构

```
index.html           页面结构（「P2P 搜索」与「嗅探」两页）
style.css            样式
app.js               前端逻辑（页面切换 / 联网搜索 / 本地索引 / 分页 / 触发嗅探）
server.py            本地服务：静态页面 + 联网搜索 + 本地索引搜索 + 触发爬虫
crawler/engines.py   搜索引擎适配层（Bing / 百度 / 360：解析结果页 + 结果页嗅探）
crawler/crawler.py   嗅探模块：从网页提取 magnet / .torrent / ed2k 链接，写入索引
data/index.json      本地索引文件（运行后生成）
```

## 启动

```bash
python server.py            # 默认 http://127.0.0.1:8080
python server.py --port 9000
```

## 使用流程

界面分两页，用顶栏的「P2P 搜索」/「嗅探」按钮切换（地址栏 `#p2p` / `#sniff` 可直达）：

### P2P 搜索页（联网搜索）

1. 输入关键词，回车或点「搜索」
2. **支持多关键字**：用下划线连接多个关键字，例如 `ubuntu_24.04_iso`（也可用空格 / 逗号，最多 5 个）
   - **本地索引**：AND 语义 —— 每个关键字都要命中（仍保留拼写容错 / 缩写）
   - **联网搜索**：每个关键字单独查一次（各自引擎 × 变体并发），最后把网页结果与嗅探到的资源合并去重；状态栏按关键字分段实时显示进度
3. 后端**并发调用 Bing / 百度 / 360**，并自动追加 `关键词 magnet`、`关键词 ed2k` 两个扩展查询（更容易搜到带资源链接的页面）
3. 对最可能的若干结果页（优先标题 / 链接含 torrent / magnet / 种子 / 磁力 / 下载 的结果）实时抓取并**嗅探磁力 / 种子 / eD2k 链接**
4. 页面依次展示：
   - **联网嗅探到的资源**：magnet / .torrent / eD2k，可一键复制或打开
   - **网页搜索结果**：来自各引擎的网页链接（带引擎标记与摘要）
- **本地索引结果**：之前用「嗅探」页抓取入库的内容（**模糊搜索 + 多关键字 AND**：拼写容错 / 缩写 / 分隔符归一化，默认按相关度排序；**类型筛选按文件类型/后缀**（视频 / 音频 / 图片 / 文档 / 压缩包 / 镜像 / 软件 / 代码 / 其他，点「类型」弹悬浮窗，里面带搜索），支持排序、分页 ）

> 搜索 / 抓取进行中，页面顶部会显示 Material 风格的线性加载进度条（indeterminate）。

### 嗅探页（手动抓取入库）

1. 粘贴页面地址（每行一个），点「抓取并入库」
2. 爬虫嗅探页面里的 `magnet:` / `.torrent` / `ed2k://` 链接（含纯文本形式），写入 `data/index.json`

爬虫也可以脱离界面单独运行：

```bash
python crawler/crawler.py https://example.com/page --out data/index.json --limit 100 --delay 1
python crawler/crawler.py --selftest    # 离线自测，不访问网络
```

## HTTP API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/websearch?q=&engines=&limit=&sniff=` | 联网搜索：调用搜索引擎 + 嗅探结果页（`engines` 可选 `bing,baidu,so360`；`sniff` 为嗅探页数，默认 6）|
| GET | `/api/websearch/stream?q=` | SSE 流式联网搜索：实时推送各引擎完成 / 每个嗅探页的进度（搜索页用的就是这个，实时显示在状态栏）|
| GET | `/api/engines` | 列出已接入的搜索引擎 |
| GET | `/api/search?q=&type=&ext=&sort=&page=&pageSize=` | 模糊搜索本地索引（多关键字 AND；`type` 文件类型分类，`ext` 具体后缀（优先）；`sort`：`relevance` 默认 / `time` / `size` / `name`）|
| GET | `/api/filetypes` | 文件类型分类表（分类 + 后缀列表，前端类型悬浮窗用）|
| GET | `/api/stats` | 本地索引概况（总条数、各文件类型数量、来源数、更新时间）|
| POST | `/api/crawl` | 触发嗅探入库，body：`{"urls": ["https://..."], "limit": 100, "delay": 0.5}` |

## 路线图

- [ ] 更多搜索引擎 / 自定义引擎配置
- [ ] 嗅探深度控制（二级页面跟随）
- [ ] 异步任务 + 进度推送（长时嗅探）
- [ ] SQLite 索引 / 更大数据量

> 请只抓取允许访问的公开页面，遵守目标站点的 robots.txt 与当地法律法规；本项目仅用于技术演示。
