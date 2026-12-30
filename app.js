"use strict";

// ============================================================
// P2P Searcher by Scena —— 前端脚本（原生 JS，无构建）
// 调用本地 server.py 的 /api/search /api/stats /api/crawl
// ============================================================

const $ = (id) => document.getElementById(id);

const state = {
  q: "",
  kind: "all",
  sort: "time",
  page: 1,
  pageSize: 20,
  total: 0,
};

const KIND_LABEL = { magnet: "磁力", torrent: "种子", ed2k: "eD2k" };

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

// ===== 统计信息 =====
async function loadStats() {
  try {
    const res = await fetch("/api/stats");
    const s = await res.json();
    const parts = [`索引 ${s.total} 条`];
    if (s.sources) parts.push(`${s.sources} 个来源`);
    const kinds = Object.entries(s.kinds || {})
      .map(([k, v]) => `${KIND_LABEL[k] || k} ${v}`)
      .join(" / ");
    if (kinds) parts.push(kinds);
    if (s.generatedAt) parts.push(`更新于 ${formatTime(s.generatedAt)}`);
    $("stats").textContent = parts.join(" · ");
  } catch {
    $("stats").textContent = "索引不可用（请先运行 python server.py）";
  }
}

// ===== 搜索 =====
async function doSearch(page = 1) {
  state.page = page;
  state.q = $("q").value.trim();
  state.kind = $("kind").value;
  state.sort = $("sort").value;

  const params = new URLSearchParams({
    q: state.q,
    kind: state.kind,
    sort: state.sort,
    page: String(state.page),
    pageSize: String(state.pageSize),
  });

  try {
    const res = await fetch(`/api/search?${params}`);
    const data = await res.json();
    state.total = data.total;
    renderResults(data.items);
    renderPager(data.total, data.page, data.pageSize);
    $("result-info").textContent = data.total > 0 ? `找到 ${data.total} 条结果` : "";
  } catch (err) {
    $("result-info").textContent = "搜索失败：" + err.message;
    $("results").innerHTML = `<div class="empty">无法连接服务，请确认已运行 python server.py</div>`;
  }
}

function renderResults(items) {
  const box = $("results");
  box.innerHTML = "";

  if (!items || items.length === 0) {
    box.innerHTML = `<div class="empty">${
      state.q ? "没有匹配的结果，换个关键词试试" : "索引为空 —— 切换到「嗅探」页添加来源，抓取并入库后再回来搜索"
    }</div>`;
    return;
  }

  for (const item of items) {
    const row = document.createElement("div");
    row.className = "item";

    const main = document.createElement("div");
    main.className = "item-main";
    const badge = document.createElement("span");
    badge.className = `badge badge-${item.kind}`;
    badge.textContent = KIND_LABEL[item.kind] || item.kind;
    const title = document.createElement("span");
    title.className = "title";
    title.innerHTML = highlight(item.name || "(未命名)", state.q);
    title.title = item.name || "";
    main.append(badge, title);

    const meta = document.createElement("div");
    meta.className = "item-meta";
    const size = document.createElement("span");
    size.textContent = formatSize(item.size);
    const source = document.createElement("span");
    source.textContent = sourceHost(item.source);
    const time = document.createElement("span");
    time.textContent = formatTime(item.added_at);
    meta.append(size, source);
    if (time.textContent) meta.append(time);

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
    box.appendChild(row);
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
  prev.onclick = () => doSearch(page - 1);

  const info = document.createElement("span");
  info.textContent = `第 ${page} / ${pages} 页`;

  const next = document.createElement("button");
  next.textContent = "下一页";
  next.disabled = page >= pages;
  next.onclick = () => doSearch(page + 1);

  box.append(prev, info, next);
}

// ===== 爬虫 / 嗅探 =====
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
    await loadStats();
    await doSearch(1);
  } catch (err) {
    $("crawl-status").textContent = "抓取失败：" + err.message;
  } finally {
    btn.disabled = false;
  }
}

// ===== 嗅探结果 =====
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
  if (page === "p2p" && changed) doSearch(state.page);
}

// ===== 事件绑定 =====
$("nav-p2p").onclick = () => showPage("p2p");
$("nav-sniff").onclick = () => showPage("sniff");
$("btn-search").onclick = () => doSearch(1);
$("q").addEventListener("keydown", (e) => {
  if (e.key === "Enter") doSearch(1);
});
$("kind").onchange = () => doSearch(1);
$("sort").onchange = () => doSearch(1);
$("btn-crawl").onclick = doCrawl;

// ===== 初始化 =====
loadStats();
doSearch(1);
showPage(location.hash === "#sniff" ? "sniff" : "p2p");
window.addEventListener("hashchange", () => {
  showPage(location.hash === "#sniff" ? "sniff" : "p2p");
});
