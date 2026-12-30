"use strict";

// ============================================================
// P2P Searcher by Scena —— 前端脚本（原生 JS，无构建）
// P2P 搜索页：实时调用搜索引擎（/api/websearch）+ 嗅探结果页 + 本地索引
// 嗅探页：手动输入 URL 抓取入库（/api/crawl）
// ============================================================

const $ = (id) => document.getElementById(id);

const state = {
  q: "",
  typeId: "all", // 文件类型分类（video/audio/...）或 all
  ext: "", // 具体后缀（优先于分类）
  sort: "relevance",
  page: 1,
  pageSize: 20,
  total: 0,
  seq: 0, // 搜索请求序号：丢弃过期的异步结果
  webAbort: null, // 当前联网搜索的 AbortController
};

const KIND_LABEL = { magnet: "磁力", torrent: "种子", ed2k: "eD2k", pan: "网盘" };
// 普通文件链接（没拿到 /api/filetypes 时的兼容文案）
const CATEGORY_LABEL_FALLBACK = {
  video: "视频",
  audio: "音频",
  image: "图片",
  doc: "文档",
  archive: "压缩包",
  iso: "镜像",
  app: "软件",
  code: "代码",
};

function categoryLabel(id) {
  const hit = (FILE_TYPES || []).find((c) => c.id === id);
  return (hit && hit.name) || CATEGORY_LABEL_FALLBACK[id] || "文件";
}

/** 卡片彽标：P2P 链接用类型名（磁力/种子/eD2k），普通文件用文件类型名（图片/视频/…） */
function badgeOf(item) {
  if (KIND_LABEL[item.kind]) return { kind: item.kind, text: KIND_LABEL[item.kind] };
  const cat = item.category && item.category !== "other" ? item.category : "file";
  return { kind: cat, text: categoryLabel(item.category) };
}

// ===== Material 线性进度条（indeterminate）=====
let progressCount = 0;

function showProgress() {
  progressCount++;
  $("linear-progress").hidden = false;
}

function hideProgress() {
  progressCount = Math.max(0, progressCount - 1);
  if (progressCount === 0) $("linear-progress").hidden = true;
}

// ===== 工具函数 =====
function formatSize(bytes) {
  if (!bytes) return "大小未知";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  if (bytes < 1024 ** 4) return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
  return `${(bytes / 1024 ** 4).toFixed(2)} TB`;
}

function escapeHtml(text) {
  return String(text)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

/** 转义后再把关键词高亮成 <mark> */
function highlight(text, query) {
  const safe = escapeHtml(text);
  const tokens = (query || "").toLowerCase().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return safe;
  const pattern = tokens
    .map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
    .sort((a, b) => b.length - a.length)
    .join("|");
  return safe.replace(new RegExp(`(${pattern})`, "gi"), "<mark>$1</mark>");
}

function sourceHost(url) {
  try {
    return new URL(url).hostname || url;
  } catch {
    return url || "";
  }
}

function formatTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString();
}

// ===== 资源卡片（本地索引 & 联网嗅探共用）=====
function buildItemCard(item, query) {
  const row = document.createElement("div");
  row.className = "item";

  const main = document.createElement("div");
  main.className = "item-main";
  const badge = document.createElement("span");
  const badgeInfo = badgeOf(item);
  badge.className = `badge badge-${badgeInfo.kind}`;
  badge.textContent = badgeInfo.text;
  const title = document.createElement("span");
  title.className = "title";
  title.innerHTML = highlight(item.name || "(未命名)", query);
  title.title = item.name || "";
  main.append(badge, title);

  const meta = document.createElement("div");
  meta.className = "item-meta";
  const size = document.createElement("span");
  size.textContent = formatSize(item.size);
  const source = document.createElement("span");
  source.textContent = sourceHost(item.source);
  meta.append(size, source);
  const timeText = formatTime(item.added_at);
  if (timeText) {
    const time = document.createElement("span");
    time.textContent = timeText;
    meta.append(time);
  }

  const actions = document.createElement("div");
  actions.className = "item-actions";
  const copyBtn = document.createElement("button");
  copyBtn.textContent = "复制链接";
  copyBtn.onclick = async () => {
    try {
      await navigator.clipboard.writeText(item.link);
      copyBtn.textContent = "已复制 ✓";
    } catch {
      copyBtn.textContent = "复制失败";
    }
    setTimeout(() => (copyBtn.textContent = "复制链接"), 1500);
  };
  const openLink = document.createElement("a");
  openLink.href = item.link;
  openLink.target = "_blank";
  openLink.rel = "noreferrer noopener";
  openLink.textContent = "打开链接";
  actions.append(copyBtn, openLink);

  row.append(main, meta, actions);
  return row;
}

// ===== 联网搜索 =====
function renderWebStatus(data) {
  const parts = (data.engines || []).map((e) =>
    e.ok
      ? `${escapeHtml(e.name)} ${e.count} 条`
      : `<span class="err">${escapeHtml(e.name)} 失败</span>`,
  );
  parts.push(`嗅探 ${data.sniffedPages} 个结果页`);
  const keywords = data.keywords || [];
  if (keywords.length > 1) {
    parts.push(`合并去重后 ${(data.results || []).length} 条网页结果 / ${(data.resources || []).length} 条资源`);
  }
  const kwNote = keywords.length > 1 ? `（${keywords.length} 个关键字：${escapeHtml(keywords.join(" / "))}）` : "";
  return `联网搜索「${escapeHtml(data.query)}」${kwNote}：${parts.join(" · ")}`;
}

// ===== 搜索状态日志：最多留 5 行，逐行淡入；完成后淡出再淡入汇总行 =====
const WEB_STATUS_MAX_LINES = 5;
let statusSeq = 0; // 防止旧的淡出定时器覆盖新搜索的状态

function statusPushLine(text) {
  const box = $("web-status");
  const line = document.createElement("div");
  line.className = "ws-line";
  line.textContent = text;
  line.title = text;
  box.appendChild(line);
  while (box.children.length > WEB_STATUS_MAX_LINES) box.removeChild(box.firstElementChild);
}

function statusReplaceFirst(text) {
  const box = $("web-status");
  const first = box.firstElementChild;
  if (first) {
    first.textContent = text;
    first.title = text;
  } else {
    statusPushLine(text);
  }
}

/** 搜索完成：先把过程日志淡出，再把汇总行淡入 */
function statusShowSummary(html) {
  const box = $("web-status");
  const token = ++statusSeq;
  box.classList.add("ws-fade-out");
  window.setTimeout(() => {
    if (token !== statusSeq) return;
    box.innerHTML = "";
    const line = document.createElement("div");
    line.className = "ws-line ws-summary";
    line.innerHTML = html;
    box.appendChild(line);
    void box.offsetWidth; // 强制重排，保证淡入过渡生效
    box.classList.remove("ws-fade-out");
  }, 220);
}

function buildWebPageRow(p) {
  const row = document.createElement("div");
  row.className = "web-page";

  const link = document.createElement("a");
  link.className = "wp-title";
  link.href = p.url;
  link.target = "_blank";
  link.rel = "noreferrer noopener";
  link.innerHTML = highlight(p.title || "(无标题)", state.q);
  link.title = p.title || "";

  const meta = document.createElement("div");
  meta.className = "wp-meta";
  const tag = document.createElement("span");
  tag.className = "engine-tag";
  tag.textContent = p.engine || "";
  const url = document.createElement("span");
  url.className = "wp-url";
  url.textContent = p.url;
  meta.append(tag, url);

  row.append(link, meta);
  if (p.snippet) {
    const sn = document.createElement("div");
    sn.className = "wp-snippet";
    sn.textContent = p.snippet;
    row.appendChild(sn);
  }
  return row;
}

// 两组可折叠 / 可分页的列表：嗅探到的资源、网页搜索结果
const WEB_STEP = 50; // 首次显示多少条；每点一次「显示更多」再多给 50 条

const WEB_LISTS = {
  resources: {
    head: "web-res-head",
    title: "web-res-title",
    fold: "web-res-fold",
    box: "web-resources",
    more: "web-res-more",
    label: "联网嗅探到的资源",
    emptyText:
      "这次搜索结果页里没嗅探到资源（磁力 / 种子 / eD2k / 图片 / 压缩包 …），换个关键字试试",
    build: (item) => buildItemCard(item, state.q),
    key: (item) => (item.hash || "").toLowerCase() || item.link || "",
  },
  pages: {
    head: "web-pages-head",
    title: "web-pages-title",
    fold: "web-pages-fold",
    box: "web-pages",
    more: "web-pages-more",
    label: "网页搜索结果",
    emptyText: "这次搜索没有网页结果",
    build: (item) => buildWebPageRow(item),
    key: (item) => item.url || "",
  },
};

const web = {
  streaming: false, // 流还未结束（「更多」按钮会显示“正在搜索更多…”）
  lists: {
    resources: { items: [], keys: new Set(), shown: WEB_STEP, rendered: 0, collapsed: false },
    pages: { items: [], keys: new Set(), shown: WEB_STEP, rendered: 0, collapsed: false },
  },
};

function webResetList(name) {
  const cfg = WEB_LISTS[name];
  const st = web.lists[name];
  st.items = [];
  st.keys = new Set();
  st.shown = settings.step;
  st.rendered = 0;
  st.collapsed = false;
  const box = $(cfg.box);
  box.innerHTML = "";
  box.hidden = false;
  box.style.maxHeight = "";
  box.style.opacity = "";
  box.classList.remove("is-animating");
  $(cfg.head).hidden = true;
  $(cfg.more).hidden = true;
}

function webReset() {
  webResetList("resources");
  webResetList("pages");
}

/** 流式添条目（按 key 查重），只把新增部分渲染出来 */
function webAdd(name, incoming) {
  const cfg = WEB_LISTS[name];
  const st = web.lists[name];
  let added = 0;
  for (const item of incoming || []) {
    if (!item) continue;
    const key = cfg.key(item);
    if (key && st.keys.has(key)) continue;
    if (key) st.keys.add(key);
    st.items.push(item);
    added++;
  }
  if (added) webSync(name);
  return added;
}

/** 按后端给的顺序重排（流式到达的顺序是乱的：图片先到、网盘后到）*/
function webReorder(name, ordered) {
  const cfg = WEB_LISTS[name];
  const st = web.lists[name];
  if (!Array.isArray(ordered) || ordered.length < 2 || st.items.length < 2) return;
  const byKey = new Map();
  for (const item of st.items) byKey.set(cfg.key(item), item);
  const next = [];
  const used = new Set();
  for (const item of ordered) {
    const key = cfg.key(item);
    if (!byKey.has(key) || used.has(key)) continue;
    used.add(key);
    next.push(byKey.get(key));
  }
  for (const item of st.items) {
    const key = cfg.key(item);
    if (!used.has(key)) next.push(item);
  }
  if (next.every((item, i) => item === st.items[i])) return;
  st.items = next;
  st.rendered = 0;
  $(cfg.box).innerHTML = "";
  webSync(name);
}

/** 同步一组列表的 DOM：只追加 [rendered, min(总数, 已显示上限)) 这一段 */
function webSync(name) {
  const cfg = WEB_LISTS[name];
  const st = web.lists[name];
  const box = $(cfg.box);
  const head = $(cfg.head);
  const more = $(cfg.more);
  const fold = $(cfg.fold);
  const total = st.items.length;

  if (total === 0) {
    head.hidden = true;
    more.hidden = true;
    box.hidden = false;
    box.innerHTML = web.streaming ? "" : `<div class="empty">${escapeHtml(cfg.emptyText)}</div>`;
    st.rendered = 0;
    return;
  }

  head.hidden = false;
  const target = Math.min(total, st.shown);
  if (st.rendered > target) {
    box.innerHTML = "";
    st.rendered = 0;
  }
  if (target > st.rendered) {
    const frag = document.createDocumentFragment();
    for (let i = st.rendered; i < target; i++) frag.appendChild(cfg.build(st.items[i]));
    box.appendChild(frag);
    st.rendered = target;
  }

  $(cfg.title).innerHTML = `${cfg.label} <span class="count">（共 ${total} 条）</span>`;

  // 折叠/展开的显隐由过渡动画（webSetCollapsed）接管，这里只在展开时保证可见
  if (!st.collapsed) box.hidden = false;
  fold.hidden = false;
  fold.textContent = st.collapsed ? `展开 ${total} 条` : "收起";
  fold.setAttribute("aria-expanded", String(!st.collapsed));

  if (st.collapsed) {
    more.hidden = true;
    return;
  }
  const remain = total - target;
  if (remain > 0) {
    more.hidden = false;
    more.disabled = false;
    more.textContent = `显示更多（还有 ${remain} 条）`;
  } else if (web.streaming) {
    more.hidden = false;
    more.disabled = true;
    more.textContent = "正在搜索更多…";
  } else {
    more.hidden = true;
  }
}

// 折叠 / 展开（带高度 + 透明度过渡）
function afterBoxTransition(box, fn) {
  let done = false;
  const finish = () => {
    if (done) return;
    done = true;
    box.removeEventListener("transitionend", onEnd);
    fn();
  };
  const onEnd = (e) => {
    if (e.target === box && e.propertyName === "max-height") finish();
  };
  box.addEventListener("transitionend", onEnd);
  window.setTimeout(finish, 380); // 无动画（reduced-motion / 无过渡）时的兑底
}

function webSetCollapsed(name, collapse) {
  const cfg = WEB_LISTS[name];
  const st = web.lists[name];
  const box = $(cfg.box);
  if (st.collapsed === collapse) return;
  st.collapsed = collapse;
  webSync(name); // 先刷新按钮文案 / 计数 / “显示更多”

  box.classList.add("is-animating");
  if (collapse) {
    box.hidden = false;
    box.style.maxHeight = `${box.scrollHeight}px`;
    box.style.opacity = "1";
    void box.offsetHeight; // 固化起始高度，让过渡有起点
    box.style.maxHeight = "0px";
    box.style.opacity = "0";
    afterBoxTransition(box, () => {
      box.classList.remove("is-animating");
      if (!st.collapsed) return;
      box.hidden = true;
      box.style.maxHeight = "";
      box.style.opacity = "";
    });
  } else {
    box.hidden = false;
    box.style.maxHeight = "0px";
    box.style.opacity = "0";
    void box.offsetHeight;
    box.style.maxHeight = `${box.scrollHeight}px`;
    box.style.opacity = "1";
    afterBoxTransition(box, () => {
      box.classList.remove("is-animating");
      if (st.collapsed) return;
      box.style.maxHeight = "";
      box.style.opacity = "";
    });
  }
}

// 折叠 / 显示更多
for (const name of ["resources", "pages"]) {
  const cfg = WEB_LISTS[name];
  $(cfg.fold).addEventListener("click", () => {
    webSetCollapsed(name, !web.lists[name].collapsed);
  });
  $(cfg.more).addEventListener("click", () => {
    web.lists[name].shown += settings.step;
    webSync(name);
  });
}

async function doWebSearch(q, seq) {
  // 新的搜索开始：取消上一次还没结束的流
  if (state.webAbort) state.webAbort.abort();
  const controller = new AbortController();
  state.webAbort = controller;

  const lines = [];
  const statusBox = $("web-status");
  statusSeq++;
  statusBox.classList.remove("ws-fade-out");
  statusBox.innerHTML = "";

  webReset();
  web.streaming = true;

  statusPushLine(`联网搜索「${q}」：并发查询 ${engineLabels()} …`);
  showProgress();

  try {
    const params = new URLSearchParams({
      q,
      limit: String(settings.perEngine),
      sniff: String(settings.sniffLimit),
      expand: settings.expand ? "1" : "0",
      split: settings.split ? "1" : "0",
      images: settings.images ? "1" : "0",
      pan: settings.pan ? "1" : "0",
    });
    if (settings.engines.length) params.set("engines", settings.engines.join(","));
    if (settings.site.trim()) params.set("site", settings.site.trim());
    if (settings.exclude.trim()) params.set("exclude", settings.exclude.trim());
    const res = await fetch(`/api/websearch/stream?${params}`, {
      signal: controller.signal,
    });
    if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finalData = null;

    const handleEvent = (evt) => {
      if (evt.type === "start") {
        // 多关键字：把首行补上关键字列表
        if (Array.isArray(evt.keywords) && evt.keywords.length > 1) {
          statusReplaceFirst(
            `联网搜索「${q}」（${evt.keywords.length} 个关键字：${evt.keywords.join(" / ")}）` +
              `：逐个关键字查询 ${engineLabels()} …`,
          );
        }
      } else if (evt.type === "keyword_start") {
        if (evt.kwTotal > 1) {
          statusPushLine(`── 关键字 ${evt.kwIndex}/${evt.kwTotal}：${evt.keyword} ──`);
        }
      } else if (evt.type === "keyword_done") {
        if (evt.kwTotal > 1) {
          statusPushLine(`✓ 关键字「${evt.keyword}」查完：${evt.pages} 条网页结果 · ${evt.resources} 条资源`);
        }
      } else if (evt.type === "engine_done") {
        statusPushLine(
          evt.ok
            ? `✓ ${evt.name}：${evt.count} 条结果`
            : `✗ ${evt.name}：请求失败（${evt.error || "未知错误"}）`,
        );
      } else if (evt.type === "results") {
        // 一边搜一边显示：某个引擎（或它的变体查询）回来就先渲染
        webAdd("pages", evt.items);
      } else if (evt.type === "images") {
        statusPushLine(`✓ 图片搜索：${evt.count} 张`);
        webAdd("resources", evt.items);
      } else if (evt.type === "pan") {
        statusPushLine(`✓ 网盘分享链接：${evt.count} 条`);
        webAdd("resources", evt.items);
      } else if (evt.type === "sniff_start") {
        statusPushLine(`嗅探 ${evt.total} 个结果页（查找 magnet / .torrent / ed2k / 图片 / 压缩包 …）…`);
      } else if (evt.type === "sniff_page") {
        statusPushLine(
          evt.error
            ? `  · [${evt.index}/${evt.total}] ${sourceHost(evt.url)} → 抓取失败（${evt.error}）`
            : `  · [${evt.index}/${evt.total}] ${sourceHost(evt.url)} → 嗅探到 ${evt.found} 条`,
        );
        webAdd("resources", evt.items);
      } else if (evt.type === "sniff_done") {
        statusPushLine(`✓ 嗅探完成，共发现 ${evt.total} 个资源链接`);
      } else if (evt.type === "done") {
        finalData = evt;
      } else if (evt.type === "error") {
        throw new Error(evt.message || "搜索出错");
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      if (seq !== state.seq) {
        await reader.cancel();
        return;
      }
      buffer += decoder.decode(value, { stream: true });
      const chunks = buffer.split("\n\n");
      buffer = chunks.pop();
      for (const chunk of chunks) {
        const dataLine = chunk.split("\n").find((line) => line.startsWith("data:"));
        if (!dataLine) continue;
        handleEvent(JSON.parse(dataLine.slice(5).trim()));
      }
    }

    if (seq !== state.seq) return;
    if (!finalData) throw new Error("没有收到完整的搜索结果");

    statusShowSummary(renderWebStatus(finalData));

    // 收尾：把 done 里的全量列表也并进来（多关键字 / 去重兼容），按后端排好的顺序重排，并刷新按钮状态
    web.streaming = false;
    webAdd("pages", finalData.results || []);
    webAdd("resources", finalData.resources || []);
    webReorder("resources", finalData.resources || []);
    webReorder("pages", finalData.results || []);
    webSync("pages");
    webSync("resources");
  } catch (err) {
    if (seq !== state.seq || err.name === "AbortError") return;
    $("web-status").classList.remove("ws-fade-out");
    $("web-status").innerHTML = `<div class="ws-line"><span class="err">联网搜索失败：${escapeHtml(err.message)}</span></div>`;
  } finally {
    // 只有当前流才收尾（新搜索已接管 state.webAbort）
    if (state.webAbort === controller) {
      web.streaming = false;
      webSync("pages");
      webSync("resources");
    }
    hideProgress();
  }
}

function clearWebSection() {
  $("web-status").textContent = "";
  web.streaming = false;
  webReset();
}

// ===== 本地索引搜索 =====
function renderLocalResults(items) {
  const box = $("results");
  box.innerHTML = "";
  const title = $("local-title");

  if (items && items.length > 0) {
    title.hidden = false;
    title.innerHTML = `本地索引结果 <span class="count">(${state.total})</span>`;
  } else {
    title.hidden = true;
  }

  if (!items || items.length === 0) {
    if (!state.q) {
      box.innerHTML = `<div class="empty">本地索引为空 —— 切换到「嗅探」页添加来源，抓取并入库后再回来搜索</div>`;
    }
    return;
  }
  for (const item of items) box.appendChild(buildItemCard(item, state.q));
}

async function doSearch(page = 1, skipWeb = false) {
  state.page = page;
  state.q = $("q").value.trim();
  state.sort = $("sort").value;
  const seq = ++state.seq;
  closeSettingsPanel();

  // 联网搜索：有查询词时实时调用搜索引擎（浏览器对本地索引的搜索并行进行）
  if (state.q) {
    if (!skipWeb) doWebSearch(state.q, seq);
  } else {
    clearWebSection();
  }

  const params = new URLSearchParams({
    q: state.q,
    type: state.typeId,
    ext: state.ext,
    sort: state.sort,
    page: String(state.page),
    pageSize: String(state.pageSize),
  });

  try {
    showProgress();
    const res = await fetch(`/api/search?${params}`);
    const data = await res.json();
    if (seq !== state.seq) return;
    state.total = data.total;
    renderLocalResults(data.items);
    renderPager(data.total, data.page, data.pageSize);
    const kws = data.keywords || [];
    if (data.total > 0) {
      $("result-info").textContent = `本地索引：找到 ${data.total} 条结果` +
        (kws.length > 1 ? `（${kws.length} 个关键字全部命中）` : "");
    } else if (kws.length > 1) {
      $("result-info").textContent = `本地索引：没有同时包含全部 ${kws.length} 个关键字的结果（可试试去掉一两个关键字）`;
    } else {
      $("result-info").textContent = "";
    }
  } catch (err) {
    if (seq !== state.seq) return;
    $("result-info").textContent = "本地索引搜索失败：" + err.message;
  } finally {
    hideProgress();
  }
}

function renderPager(total, page, pageSize) {
  const box = $("pager");
  box.innerHTML = "";
  const pages = Math.max(1, Math.ceil(total / pageSize));
  if (pages <= 1) return;

  const prev = document.createElement("button");
  prev.textContent = "上一页";
  prev.disabled = page <= 1;
  prev.onclick = () => doSearch(page - 1, true);

  const info = document.createElement("span");
  info.textContent = `第 ${page} / ${pages} 页`;

  const next = document.createElement("button");
  next.textContent = "下一页";
  next.disabled = page >= pages;
  next.onclick = () => doSearch(page + 1, true);

  box.append(prev, info, next);
}

// ===== 爬虫 / 嗅探 =====
function renderCrawlResults(data) {
  const box = $("crawl-results");
  box.innerHTML = "";
  for (const page of data.pages || []) {
    const row = document.createElement("div");
    row.className = "crawl-item";
    const url = document.createElement("div");
    url.textContent = page.url;
    const detail = document.createElement("div");
    if (page.error) {
      detail.innerHTML = `<span class="err">抓取失败：</span>${escapeHtml(page.error)}`;
    } else {
      detail.textContent = `嗅探 ${page.found} 条，新增 ${page.added} 条`;
    }
    row.append(url, detail);
    box.appendChild(row);
  }
}

async function doCrawl() {
  const urls = $("crawl-urls")
    .value.split(/\n/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (urls.length === 0) {
    $("crawl-status").textContent = "请先输入至少一个页面地址";
    return;
  }

  const btn = $("btn-crawl");
  btn.disabled = true;
  $("crawl-status").textContent = `正在嗅探 ${urls.length} 个页面…`;

  try {
    showProgress();
    const res = await fetch("/api/crawl", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        urls,
        limit: Number($("crawl-limit").value) || 0,
      }),
    });
    const data = await res.json();
    if (data.error) throw new Error(data.error);

    const failed = (data.pages || []).filter((p) => p.error).length;
    $("crawl-status").textContent =
      `完成：新增 ${data.added} 条，索引共 ${data.total} 条` + (failed ? `，${failed} 个页面失败` : "");
    renderCrawlResults(data);
    await doSearch(1, true); // 只刷新本地索引结果，不重复触发联网搜索
  } catch (err) {
    $("crawl-status").textContent = "抓取失败：" + err.message;
  } finally {
    btn.disabled = false;
    hideProgress();
  }
}

// ===== 页面切换（顶栏按钮）=====
let currentPage = "p2p";

function showPage(name) {
  const page = name === "sniff" ? "sniff" : "p2p";
  const changed = page !== currentPage;
  currentPage = page;

  for (const id of ["p2p", "sniff"]) {
    $(`page-${id}`).classList.toggle("active", id === page);
    $(`nav-${id}`).classList.toggle("active", id === page);
  }
  if (location.hash !== `#${page}`) history.replaceState(null, "", `#${page}`);
  if (page === "p2p" && changed) doSearch(state.page, true); // 切回搜索页只刷新本地索引
}

// ===== 事件绑定 =====
$("nav-p2p").onclick = () => showPage("p2p");
$("nav-sniff").onclick = () => showPage("sniff");
$("btn-search").onclick = () => doSearch(1);
$("q").addEventListener("keydown", (e) => {
  if (e.key === "Enter") doSearch(1);
});
$("sort").onchange = () => doSearch(1, true);
$("btn-crawl").onclick = doCrawl;

// ===== Header：滚过 60px 后收成居中胶囊（泉美官网同款）=====
const siteHeader = $("site-header");
function syncHeaderScroll() {
  siteHeader.classList.toggle("scrolled", window.scrollY > 60);
}
syncHeaderScroll();
window.addEventListener("scroll", syncHeaderScroll, { passive: true });

// ===== 主题切换：跟随系统 / 浅色 / 深色 =====
const THEME_KEY = "p2p-theme";
const DARK_MQ = window.matchMedia("(prefers-color-scheme: dark)");
const THEME_LABEL = { system: "跟随系统", light: "浅色", dark: "深色" };

function getThemeMode() {
  try {
    const mode = localStorage.getItem(THEME_KEY);
    return mode === "light" || mode === "dark" ? mode : "system";
  } catch {
    return "system";
  }
}

function resolveTheme(mode) {
  if (mode === "light" || mode === "dark") return mode;
  return DARK_MQ.matches ? "dark" : "light";
}

/** 点击顺序：跟随系统 → 与系统相反的主题 → 与系统相同的主题 → 跟随系统（每次点击都有变化） */
function nextThemeMode(mode) {
  const sys = DARK_MQ.matches ? "dark" : "light";
  const other = sys === "dark" ? "light" : "dark";
  if (mode === "system") return other;
  if (mode === other) return sys;
  return "system";
}

function applyTheme(mode) {
  const resolved = resolveTheme(mode);
  const root = document.documentElement;
  root.setAttribute("data-theme-mode", mode);
  root.setAttribute("data-theme", resolved);
  // 深浅色变了，莫奈配色也要按当前主题重算
  if (typeof window.applyMonetTheme === "function") window.applyMonetTheme(resolved);
  const meta = $("theme-color-meta");
  if (meta) meta.setAttribute("content", resolved === "dark" ? "#15181d" : "#ffffff");
  const btn = $("theme-toggle");
  if (btn) {
    const next = nextThemeMode(mode);
    btn.title = `主题：${THEME_LABEL[mode]}（点击切换为${THEME_LABEL[next]}）`;
    btn.setAttribute("aria-label", btn.title);
  }
}

$("theme-toggle").onclick = () => {
  const next = nextThemeMode(getThemeMode());
  try {
    localStorage.setItem(THEME_KEY, next);
  } catch {
    /* 隐私模式等写不进去时忽略，仅本次生效 */
  }
  applyTheme(next);
};

// 跟随系统时：系统切换深浅色立刻跟上
DARK_MQ.addEventListener("change", () => {
  if (getThemeMode() === "system") applyTheme("system");
});

applyTheme(getThemeMode());

// ===== M3 下拉选择（自绘菜单，替换原生 <select> 弹出层）=====
const SVG_NS = "http://www.w3.org/2000/svg";

function makeIcon(paths, className) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", className);
  for (const d of String(paths).split("|")) {
    if (!d.trim()) continue;
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", d.trim());
    svg.appendChild(p);
  }
  return svg;
}

function enhanceSelect(select) {
  if (!select || select.multiple || select.dataset.enhanced) return;
  select.dataset.enhanced = "1";

  // 原生 select 藏起来当数据源，外面套一个 M3 胶囊按钮 + 自绘菜单
  const wrap = document.createElement("div");
  wrap.className = "md-select";
  select.parentNode.insertBefore(wrap, select);
  wrap.appendChild(select);
  select.hidden = true;

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "md-select-btn";
  btn.setAttribute("aria-haspopup", "listbox");
  btn.setAttribute("aria-expanded", "false");
  if (select.title) {
    btn.title = select.title;
    btn.setAttribute("aria-label", select.title);
  }
  const valueEl = document.createElement("span");
  valueEl.className = "md-select-value";
  btn.append(valueEl, makeIcon("m6 9 6 6 6-6", "md-select-caret"));
  wrap.appendChild(btn);

  const menu = document.createElement("div");
  menu.className = "md-menu";
  menu.setAttribute("role", "listbox");
  wrap.appendChild(menu);

  const items = Array.from(select.options).map((opt, i) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "md-menu-item";
    item.setAttribute("role", "option");
    const label = document.createElement("span");
    label.textContent = opt.textContent;
    item.append(label, makeIcon("M20 6 9 17l-5-5", "md-menu-check"));
    item.addEventListener("click", () => pick(i));
    menu.appendChild(item);
    return item;
  });

  function syncValue() {
    const idx = Math.max(0, select.selectedIndex);
    valueEl.textContent = select.options[idx] ? select.options[idx].textContent : "";
    items.forEach((item, i) => {
      const on = i === idx;
      item.classList.toggle("selected", on);
      item.setAttribute("aria-selected", String(on));
    });
  }

  function isOpen() {
    return menu.classList.contains("open");
  }

  function open() {
    if (isOpen()) return;
    wrap.classList.add("open");
    menu.classList.add("open");
    btn.setAttribute("aria-expanded", "true");
    // 菜单靠左对齐按钮；窄屏下别撞到右边缘
    menu.style.left = "0px";
    const overflow = menu.getBoundingClientRect().right - (window.innerWidth - 8);
    if (overflow > 0) menu.style.left = `${-overflow}px`;
    const current = items[Math.max(0, select.selectedIndex)];
    if (current) current.focus({ preventScroll: true });
  }

  function close(returnFocus) {
    if (!isOpen()) return;
    wrap.classList.remove("open");
    menu.classList.remove("open");
    btn.setAttribute("aria-expanded", "false");
    menu.style.left = "0px";
    if (returnFocus) btn.focus();
  }

  function pick(index) {
    if (select.selectedIndex !== index) {
      select.selectedIndex = index;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
    syncValue();
    close(true);
  }

  btn.addEventListener("click", () => {
    if (isOpen()) close();
    else open();
  });
  btn.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!isOpen()) open();
    }
  });

  menu.addEventListener("keydown", (e) => {
    const at = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") {
      e.preventDefault();
      items[(at + 1) % items.length].focus();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      items[(at - 1 + items.length) % items.length].focus();
    } else if (e.key === "Home") {
      e.preventDefault();
      items[0].focus();
    } else if (e.key === "End") {
      e.preventDefault();
      items[items.length - 1].focus();
    } else if (e.key === "Escape") {
      e.preventDefault();
      close(true);
    } else if (e.key === "Tab") {
      close();
    }
  });

  // 点外面 / 滚动 / 改窗口尺寸都收起，免得菜单和按钮错位
  document.addEventListener("pointerdown", (e) => {
    if (isOpen() && !wrap.contains(e.target)) close();
  });
  window.addEventListener("scroll", () => close(), true);
  window.addEventListener("resize", () => close());

  syncValue();
}

// ===== 文件类型筛选（悬浮窗：分类 + 后缀 + 搜索）=====
let FILE_TYPES = [];

function typeName(id) {
  const hit = FILE_TYPES.find((c) => c.id === id);
  return hit ? hit.name : id;
}

async function loadFileTypes() {
  try {
    const res = await fetch("/api/filetypes");
    const data = await res.json();
    FILE_TYPES = data.categories || [];
  } catch {
    FILE_TYPES = [];
  }
  buildTypePicker();
}

function buildTypePicker() {
  const host = $("type-picker");
  if (!host) return;
  host.classList.add("md-select", "type-picker");
  host.innerHTML = "";

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "md-select-btn";
  btn.setAttribute("aria-haspopup", "dialog");
  btn.setAttribute("aria-expanded", "false");
  const labelEl = document.createElement("span");
  labelEl.className = "md-select-value";
  btn.append(labelEl, makeIcon("m6 9 6 6 6-6", "md-select-caret"));
  host.appendChild(btn);

  const panel = document.createElement("div");
  panel.className = "type-panel";

  // 悬浮窗里的搜索框
  const searchWrap = document.createElement("label");
  searchWrap.className = "type-search";
  searchWrap.appendChild(makeIcon("M11 5a6 6 0 1 0 0 12 6 6 0 0 0 0-12Z|m21 21-4.35-4.35", "type-search-icon"));
  const searchInput = document.createElement("input");
  searchInput.type = "text";
  searchInput.placeholder = "搜索类型或后缀，如 视频 / mp4";
  searchInput.autocomplete = "off";
  searchInput.addEventListener("input", () => renderList(searchInput.value));
  searchWrap.appendChild(searchInput);
  panel.appendChild(searchWrap);

  const list = document.createElement("div");
  list.className = "type-list";
  panel.appendChild(list);
  host.appendChild(panel);

  function setLabel() {
    if (state.ext) {
      labelEl.textContent = `${typeName(state.typeId)} · ${state.ext}`;
    } else if (state.typeId && state.typeId !== "all") {
      labelEl.textContent = typeName(state.typeId);
    } else {
      labelEl.textContent = "全部类型";
    }
  }

  function makeChip(text, className, onClick) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = className;
    b.textContent = text;
    b.addEventListener("click", onClick);
    return b;
  }

  function renderList(query) {
    const q = (query || "").trim().toLowerCase();
    list.innerHTML = "";

    // 「全部类型」
    const allGroup = document.createElement("div");
    allGroup.className = "type-group";
    allGroup.appendChild(
      makeChip("全部类型", `type-chip${state.typeId === "all" ? " active" : ""}`, () => pick("all", "")),
    );
    list.appendChild(allGroup);

    for (const cat of FILE_TYPES) {
      const nameHit = !q || cat.name.toLowerCase().includes(q) || cat.id.includes(q);
      const exts = (cat.exts || []).filter((e) => nameHit || e.includes(q));
      if (q && !nameHit && exts.length === 0) continue;

      const group = document.createElement("div");
      group.className = "type-group";
      group.appendChild(
        makeChip(cat.name, `type-group-name${state.typeId === cat.id && !state.ext ? " active" : ""}`, () =>
          pick(cat.id, ""),
        ),
      );
      if (exts.length) {
        const chips = document.createElement("div");
        chips.className = "type-chips";
        for (const ext of exts) {
          const active = state.typeId === cat.id && state.ext === ext;
          chips.appendChild(makeChip(ext, `type-chip${active ? " active" : ""}`, () => pick(cat.id, ext)));
        }
        group.appendChild(chips);
      }
      list.appendChild(group);
    }
  }

  function pick(typeId, ext) {
    state.typeId = typeId || "all";
    state.ext = ext || "";
    setLabel();
    close();
    doSearch(1, true);
  }

  function isOpen() {
    return panel.classList.contains("open");
  }

  function open() {
    if (isOpen()) return;
    host.classList.add("open");
    panel.classList.add("open");
    btn.setAttribute("aria-expanded", "true");
    searchInput.value = "";
    renderList("");
    // 窄屏时别撞到右边缘
    panel.style.left = "0px";
    const overflow = panel.getBoundingClientRect().right - (window.innerWidth - 8);
    if (overflow > 0) panel.style.left = `${-overflow}px`;
    searchInput.focus({ preventScroll: true });
  }

  function close(returnFocus) {
    if (!isOpen()) return;
    host.classList.remove("open");
    panel.classList.remove("open");
    btn.setAttribute("aria-expanded", "false");
    panel.style.left = "0px";
    if (returnFocus) btn.focus();
  }

  btn.addEventListener("click", () => {
    if (isOpen()) close();
    else open();
  });
  panel.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      close(true);
    }
  });

  // 点外面 / 页面滚动 / 改窗口尺寸收起（悬浮窗内部列表自己滚不算）
  document.addEventListener("pointerdown", (e) => {
    if (isOpen() && !host.contains(e.target)) close();
  });
  window.addEventListener(
    "scroll",
    (e) => {
      if (isOpen() && !panel.contains(e.target)) close();
    },
    true,
  );
  window.addEventListener("resize", () => close());

  setLabel();
}

// ===== 高级搜索设置（header 齿轮按钮 → 悬浮面板）=====
const SETTINGS_KEY = "p2p-advanced";

// 与后端 /api/engines 的 id 对应
const ENGINE_LIST = [
  { id: "bing", name: "Bing" },
  { id: "baidu", name: "百度" },
  { id: "so360", name: "360 搜索" },
];

const DEFAULT_SETTINGS = {
  engines: ENGINE_LIST.map((e) => e.id), // 参与搜索的引擎
  perEngine: 20, // 每个引擎每轮取回条数 1–20
  sniffLimit: 15, // 嗅探的结果页数量 0–30
  expand: true, // 追加「下载 / 磁力 / ed2k」变体查询
  split: true, // 多关键字逐个查询
  images: true, // 图片搜索
  pan: true, // 从结果摘要里提取网盘链接
  site: "", // 限定站点（site:）
  exclude: "", // 排除关键词（-词）
  step: 50, // 每次「显示更多」追加的条数
};

const settings = {
  ...DEFAULT_SETTINGS,
  engines: [...DEFAULT_SETTINGS.engines],
};

// 由 buildSettingsPanel 赋值；开始搜索时用它把面板收起来
let closeSettingsPanel = () => {};

function clampNum(value, min, max, fallback) {
  const n = Number(value);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, Math.round(n)));
}

function loadSettings() {
  let raw = null;
  try {
    raw = JSON.parse(localStorage.getItem(SETTINGS_KEY) || "null");
  } catch {
    raw = null;
  }
  if (!raw || typeof raw !== "object") return;
  const ids = ENGINE_LIST.map((e) => e.id);
  if (Array.isArray(raw.engines)) {
    const list = [...new Set(raw.engines.filter((id) => typeof id === "string" && ids.includes(id)))];
    if (list.length) settings.engines = list;
  }
  settings.perEngine = clampNum(raw.perEngine, 1, 20, DEFAULT_SETTINGS.perEngine);
  settings.sniffLimit = clampNum(raw.sniffLimit, 0, 30, DEFAULT_SETTINGS.sniffLimit);
  settings.step = clampNum(raw.step, 10, 200, DEFAULT_SETTINGS.step);
  for (const key of ["expand", "split", "images", "pan"]) {
    if (typeof raw[key] === "boolean") settings[key] = raw[key];
  }
  if (typeof raw.site === "string") settings.site = raw.site.slice(0, 120);
  if (typeof raw.exclude === "string") settings.exclude = raw.exclude.slice(0, 120);
}

function saveSettings() {
  try {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
  } catch {
    // 隐私模式下 localStorage 不可用，忽略
  }
}

function isDefaultSettings() {
  const a = JSON.stringify({ ...settings, engines: [...settings.engines].sort() });
  const b = JSON.stringify({ ...DEFAULT_SETTINGS, engines: [...DEFAULT_SETTINGS.engines].sort() });
  return a === b;
}

function engineName(id) {
  const hit = ENGINE_LIST.find((e) => e.id === id);
  return hit ? hit.name : id;
}

/** 状态行里显示「正在查询哪些引擎」 */
function engineLabels() {
  const names = settings.engines.map(engineName);
  return names.length ? names.join(" / ") : "全部引擎";
}

function buildSettingsPanel() {
  const host = $("adv-settings");
  if (!host) return;
  host.innerHTML = "";

  const btn = document.createElement("button");
  btn.type = "button";
  btn.id = "btn-settings";
  btn.className = "icon-btn";
  btn.setAttribute("aria-haspopup", "dialog");
  btn.setAttribute("aria-expanded", "false");
  btn.setAttribute("aria-label", "高级搜索设置");
  btn.title = "高级搜索设置";
  btn.appendChild(
    makeIcon(
      "M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z|M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
      "icon-gear",
    ),
  );
  host.appendChild(btn);

  const panel = document.createElement("div");
  panel.className = "settings-panel";
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "高级搜索设置");
  host.appendChild(panel);

  function syncBtn() {
    btn.classList.toggle("modified", !isDefaultSettings());
    btn.title = isDefaultSettings() ? "高级搜索设置" : "高级搜索设置（已修改）";
  }

  function onChanged() {
    saveSettings();
    syncBtn();
  }

  function section(title) {
    const sec = document.createElement("section");
    sec.className = "set-section";
    const h = document.createElement("div");
    h.className = "set-title";
    h.textContent = title;
    sec.appendChild(h);
    return sec;
  }

  function chip(text, active) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = `type-chip${active ? " active" : ""}`;
    b.textContent = text;
    b.setAttribute("aria-pressed", active ? "true" : "false");
    return b;
  }

  function switchRow(label, key) {
    const wrap = document.createElement("label");
    wrap.className = "set-switch";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = !!settings[key];
    const track = document.createElement("span");
    track.className = "set-track";
    const text = document.createElement("span");
    text.textContent = label;
    input.addEventListener("change", () => {
      settings[key] = input.checked;
      onChanged();
    });
    wrap.append(input, track, text);
    return wrap;
  }

  function numberRow(label, hint, key, min, max) {
    const row = document.createElement("label");
    row.className = "set-row";
    const text = document.createElement("span");
    text.className = "set-row-label";
    text.textContent = label;
    const small = document.createElement("small");
    small.textContent = hint;
    text.appendChild(small);
    const input = document.createElement("input");
    input.type = "number";
    input.className = "set-number";
    input.min = String(min);
    input.max = String(max);
    input.value = String(settings[key]);
    input.addEventListener("change", () => {
      settings[key] = clampNum(input.value, min, max, DEFAULT_SETTINGS[key]);
      input.value = String(settings[key]);
      onChanged();
    });
    row.append(text, input);
    return row;
  }

  function textField(placeholder, key) {
    const input = document.createElement("input");
    input.type = "text";
    input.className = "set-text";
    input.placeholder = placeholder;
    input.autocomplete = "off";
    input.value = settings[key] || "";
    input.addEventListener("input", () => {
      settings[key] = input.value.slice(0, 120);
      onChanged();
    });
    return input;
  }

  function render() {
    panel.innerHTML = "";

    const head = document.createElement("div");
    head.className = "set-head";
    const title = document.createElement("h2");
    title.textContent = "高级搜索设置";
    const done = document.createElement("button");
    done.type = "button";
    done.className = "set-done";
    done.textContent = "完成";
    done.addEventListener("click", () => close(true));
    head.append(title, done);
    panel.appendChild(head);

    // 1) 搜索引擎
    const engineSec = section("搜索引擎");
    const engineChips = document.createElement("div");
    engineChips.className = "type-chips";
    for (const eng of ENGINE_LIST) {
      const active = settings.engines.includes(eng.id);
      const b = chip(eng.name, active);
      b.addEventListener("click", () => {
        const next = active
          ? settings.engines.filter((id) => id !== eng.id)
          : [...settings.engines, eng.id];
        if (next.length === 0) return; // 至少保留一个引擎
        settings.engines = next;
        onChanged();
        render();
      });
      engineChips.appendChild(b);
    }
    engineSec.appendChild(engineChips);
    panel.appendChild(engineSec);

    // 2) 抓取深度
    const depthSec = section("抓取深度");
    depthSec.appendChild(numberRow("每个引擎取回条数", "1–20，越大越慢", "perEngine", 1, 20));
    depthSec.appendChild(numberRow("嗅探结果页数", "0–30，0 = 只搜不嗅探", "sniffLimit", 0, 30));
    panel.appendChild(depthSec);

    // 3) 搜索方式
    const modeSec = section("搜索方式");
    modeSec.appendChild(switchRow("追加资源变体词（下载 / 磁力 / ed2k）", "expand"));
    modeSec.appendChild(switchRow("多关键字逐个查询（_ 空格 逗号 分隔）", "split"));
    modeSec.appendChild(switchRow("图片搜索", "images"));
    modeSec.appendChild(switchRow("从结果里提取网盘链接", "pan"));
    panel.appendChild(modeSec);

    // 4) 限定范围
    const scopeSec = section("限定范围");
    scopeSec.appendChild(textField("限定站点，如 pan.baidu.com，多个用逗号分隔", "site"));
    scopeSec.appendChild(textField("排除关键词，多个用空格分隔", "exclude"));
    panel.appendChild(scopeSec);

    // 5) 结果展示
    const viewSec = section("结果展示");
    const stepChips = document.createElement("div");
    stepChips.className = "type-chips";
    for (const n of [20, 50, 100, 200]) {
      const b = chip(`每次 ${n} 条`, settings.step === n);
      b.addEventListener("click", () => {
        settings.step = n;
        onChanged();
        render();
      });
      stepChips.appendChild(b);
    }
    viewSec.appendChild(stepChips);
    panel.appendChild(viewSec);

    // 底部
    const foot = document.createElement("div");
    foot.className = "set-foot";
    const hint = document.createElement("span");
    hint.className = "set-hint";
    hint.textContent = "改动自动保存，下一次搜索生效";
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "set-reset";
    reset.textContent = "恢复默认";
    reset.addEventListener("click", () => {
      Object.assign(settings, { ...DEFAULT_SETTINGS, engines: [...DEFAULT_SETTINGS.engines] });
      onChanged();
      render();
    });
    foot.append(hint, reset);
    panel.appendChild(foot);
  }

  function isOpen() {
    return panel.classList.contains("open");
  }

  // 窄屏时往右挪一点，避免面板撞到视口左边缘（offsetWidth 不受入场缩放影响）
  function align() {
    panel.style.right = "";
    const left = host.getBoundingClientRect().right - panel.offsetWidth;
    if (left < 8) panel.style.right = `${left - 8}px`; // right 为负数 = 面板整体右移
  }

  function open() {
    if (isOpen()) return;
    render();
    host.classList.add("open");
    panel.classList.add("open");
    btn.setAttribute("aria-expanded", "true");
    align();
    const first = panel.querySelector("button, input");
    if (first) first.focus({ preventScroll: true });
  }

  function close(returnFocus) {
    if (!isOpen()) return;
    host.classList.remove("open");
    panel.classList.remove("open");
    panel.style.right = "";
    btn.setAttribute("aria-expanded", "false");
    if (returnFocus) btn.focus();
  }

  btn.addEventListener("click", () => {
    if (isOpen()) close();
    else open();
  });
  // Esc 在面板内、面板外都能关掉
  document.addEventListener("keydown", (e) => {
    if (isOpen() && e.key === "Escape") {
      e.preventDefault();
      close(true);
    }
  });
  // 点外面收起（面板内部滚动不算）；改窗口尺寸只重新对齐，不关闭
  document.addEventListener("pointerdown", (e) => {
    if (isOpen() && !host.contains(e.target)) close();
  });
  window.addEventListener("resize", () => {
    if (isOpen()) align();
  });

  closeSettingsPanel = () => close();
  syncBtn();
  render();
}

// ===== 初始化 =====
loadSettings();
buildSettingsPanel();
loadFileTypes();
enhanceSelect($("sort"));
doSearch(1);
showPage(location.hash === "#sniff" ? "sniff" : "p2p");
window.addEventListener("hashchange", () => {
  showPage(location.hash === "#sniff" ? "sniff" : "p2p");
});

// ===== 自定义滚动条（静止一个点，悬停 / 拖动时拉成一根粗线）=====
function initCustomScrollBar() {
  const bar = $("scrollbar");
  if (!bar) return;
  const thumb = bar.querySelector(".fbar-thumb");
  const MIN_LEN = 56; // 展开后最短长度，触屏也好抓
  let len = MIN_LEN;
  let drag = null; // { grab: 指针到滑块顶部的距离 }

  function metrics() {
    const viewH = window.innerHeight;
    const scrollH = document.documentElement.scrollHeight;
    return { viewH, scrollH, maxScroll: Math.max(0, scrollH - viewH) };
  }

  function update() {
    const { viewH, scrollH, maxScroll } = metrics();
    if (maxScroll <= 1) {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    // 滑块长度按可视比例算，最短 MIN_LEN
    len = Math.min(viewH, Math.max(MIN_LEN, Math.round((viewH * viewH) / scrollH)));
    thumb.style.setProperty("--fbar-len", `${len}px`);
    const p = Math.min(1, Math.max(0, window.scrollY / maxScroll));
    thumb.style.transform = `translateY(${Math.round(p * (viewH - len))}px)`;
  }

  /** 把滑块顶端移到 clientY - grab 处并同步滚动 */
  function scrollToPointer(clientY, grab) {
    const { viewH, maxScroll } = metrics();
    const p = Math.min(1, Math.max(0, (clientY - grab) / Math.max(1, viewH - len)));
    window.scrollTo(0, p * maxScroll);
  }

  // 只有滑块（及其扩大的 ::before 命中区）接收指针事件，轨道不挡页面点击
  thumb.addEventListener("pointerdown", (e) => {
    if (bar.hidden) return;
    e.preventDefault();
    bar.classList.add("dragging");
    thumb.setPointerCapture(e.pointerId);
    // 静止时圆点在「展开后的槽位」里垂直居中，换算回槽位顶部再记抓取偏移
    const rect = thumb.getBoundingClientRect();
    const slotTop = rect.top - (len - rect.height) / 2;
    drag = { grab: e.clientY - slotTop };
  });

  thumb.addEventListener("pointermove", (e) => {
    if (!drag) return;
    e.preventDefault();
    scrollToPointer(e.clientY, drag.grab);
  });

  function endDrag(e) {
    if (!drag) return;
    drag = null;
    bar.classList.remove("dragging");
    if (thumb.hasPointerCapture(e.pointerId)) thumb.releasePointerCapture(e.pointerId);
  }

  thumb.addEventListener("pointerup", endDrag);
  thumb.addEventListener("pointercancel", endDrag);

  window.addEventListener("scroll", update, { passive: true });
  window.addEventListener("resize", update);
  // 内容高度变化（搜索结果 / 嗅探结果）时重算
  if (typeof ResizeObserver === "function") {
    new ResizeObserver(update).observe(document.body);
  }
  update();
}

initCustomScrollBar();
