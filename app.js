"use strict";

// ============================================================
// P2P Searcher by Scena —— 前端脚本（原生 JS，无构建）
// 最小演示：WebRTC DataChannel + 手动信令 + 文件共享 / 搜索 / 下载
// ============================================================

const $ = (id) => document.getElementById(id);

// ===== 全局状态 =====
let pc = null; // RTCPeerConnection
let dc = null; // RTCDataChannel（P2P 数据通道）
const localFiles = new Map(); // 我共享的文件：id -> File
let peerFiles = []; // 对方共享的文件：[{ id, name, size }]
let incoming = null; // 正在接收的文件：{ id, name, size, parts: [] }

const CHUNK_SIZE = 32 * 1024; // 每块 32KB（DataChannel 单条消息上限约 256KB）
const HIGH_WATER = 4 * 1024 * 1024; // 发送缓冲超过 4MB 就等一等

// ===== 工具函数 =====
function log(msg) {
  const el = $("log");
  const time = new Date().toLocaleTimeString();
  el.textContent += `[${time}] ${msg}\n`;
  el.scrollTop = el.scrollHeight;
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function setStatus(text, ok) {
  const el = $("status");
  el.textContent = text;
  el.className = ok ? "badge ok" : "badge";
}

// 信令文本用 base64 包一层，方便复制（SDP 是纯 ASCII）
const encodeDesc = (desc) => btoa(JSON.stringify({ type: desc.type, sdp: desc.sdp }));
const decodeDesc = (text) => JSON.parse(atob(text.trim()));

// ===== 连接（手动信令） =====
function createPeerConnection() {
  if (pc) pc.close();
  dc = null;

  const conn = new RTCPeerConnection({
    iceServers: [{ urls: "stun:stun.l.google.com:19302" }],
  });

  conn.onconnectionstatechange = () => {
    log(`连接状态：${conn.connectionState}`);
    if (conn.connectionState === "connected") setStatus("已连接", true);
    else if (conn.connectionState === "failed" || conn.connectionState === "disconnected") {
      setStatus("未连接", false);
    }
  };

  // 加入方：发起方创建的数据通道会从这里送过来
  conn.ondatachannel = (e) => setupChannel(e.channel);

  pc = conn;
  return conn;
}

// 等待 ICE 候选收集完成，把完整 SDP 一次性交给对方（非 trickle）
function waitIceGatheringComplete(conn) {
  return new Promise((resolve) => {
    if (conn.iceGatheringState === "complete") return resolve();
    const timer = setTimeout(resolve, 3000); // 最多等 3 秒
    conn.addEventListener("icegatheringstatechange", () => {
      if (conn.iceGatheringState === "complete") {
        clearTimeout(timer);
        resolve();
      }
    });
  });
}

function setupChannel(channel) {
  dc = channel;
  dc.binaryType = "arraybuffer";

  dc.onopen = () => {
    log("P2P 数据通道已建立");
    setStatus("已连接", true);
    sendIndex(); // 建立连接后先互发文件清单
  };

  dc.onclose = () => {
    log("数据通道已关闭");
    setStatus("未连接", false);
  };

  dc.onmessage = (e) => {
    if (typeof e.data === "string") {
      try {
        handleControl(JSON.parse(e.data));
      } catch (err) {
        log("控制消息解析失败：" + err.message);
      }
    } else {
      handleBinary(e.data);
    }
  };
}

// —— 发起方 A ——
$("btn-create-offer").onclick = async () => {
  const conn = createPeerConnection();
  const channel = conn.createDataChannel("p2p", { ordered: true });
  setupChannel(channel);

  await conn.setLocalDescription(await conn.createOffer());
  log("正在收集网络候选…");
  await waitIceGatheringComplete(conn);

  $("offer-out").value = encodeDesc(conn.localDescription);
  log("Offer 已生成，把它发给对方");
};

$("btn-accept-answer").onclick = async () => {
  if (!pc) return log("请先点击「创建 Offer」");
  const text = $("answer-in").value.trim();
  if (!text) return log("请先粘贴对方的 Answer");
  try {
    await pc.setRemoteDescription(decodeDesc(text));
    log("已接受 Answer，等待连接建立…");
  } catch (err) {
    log("Answer 无效：" + err.message);
  }
};

// —— 加入方 B ——
$("btn-join").onclick = async () => {
  const text = $("offer-in").value.trim();
  if (!text) return log("请先粘贴对方的 Offer");
  try {
    const conn = createPeerConnection();
    await conn.setRemoteDescription(decodeDesc(text));
    await conn.setLocalDescription(await conn.createAnswer());
    log("正在收集网络候选…");
    await waitIceGatheringComplete(conn);

    $("answer-out").value = encodeDesc(conn.localDescription);
    log("Answer 已生成，把它发回给发起方");
  } catch (err) {
    log("Offer 无效：" + err.message);
  }
};

// ===== 复制按钮 =====
document.querySelectorAll("[data-copy]").forEach((btn) => {
  btn.onclick = async () => {
    const ta = $(btn.dataset.copy);
    const text = ta.value.trim();
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      log("已复制到剪贴板");
    } catch {
      ta.select();
      document.execCommand("copy");
      log("已复制（兼容模式）");
    }
  };
});

// ===== 共享文件 =====
$("file-input").onchange = (e) => {
  for (const file of e.target.files) {
    const id = `${file.name}:${file.size}:${file.lastModified}`;
    localFiles.set(id, file);
  }
  renderLocalFiles();
  sendIndex();
  e.target.value = ""; // 允许再次选择同一文件
};

function renderLocalFiles() {
  const box = $("local-files");
  box.innerHTML = "";
  if (localFiles.size === 0) {
    box.innerHTML = `<div class="muted">还没有共享文件</div>`;
    return;
  }
  for (const file of localFiles.values()) {
    const row = document.createElement("div");
    row.className = "row";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = file.name;
    const size = document.createElement("span");
    size.className = "size";
    size.textContent = formatSize(file.size);
    row.append(name, size);
    box.appendChild(row);
  }
}

// ===== 搜索对方文件 =====
$("search").oninput = renderResults;

function renderResults() {
  const q = $("search").value.trim().toLowerCase();
  const box = $("results");
  box.innerHTML = "";

  const list = peerFiles.filter((f) => !q || f.name.toLowerCase().includes(q));
  if (list.length === 0) {
    box.innerHTML = `<div class="muted">${
      peerFiles.length === 0 ? "连接后会自动收到对方的文件清单" : "没有匹配的文件"
    }</div>`;
    return;
  }

  for (const f of list) {
    const row = document.createElement("div");
    row.className = "row";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = f.name;
    const size = document.createElement("span");
    size.className = "size";
    size.textContent = formatSize(f.size);
    const btn = document.createElement("button");
    btn.textContent = "下载";
    btn.onclick = () => {
      sendJSON({ type: "request", id: f.id });
      log(`已请求下载：${f.name}`);
    };
    row.append(name, size, btn);
    box.appendChild(row);
  }
}

// ===== 通道消息处理 =====
function sendJSON(obj) {
  if (dc && dc.readyState === "open") dc.send(JSON.stringify(obj));
}

function sendIndex() {
  if (!dc || dc.readyState !== "open") return;
  sendJSON({
    type: "index",
    files: [...localFiles.entries()].map(([id, f]) => ({ id, name: f.name, size: f.size })),
  });
}

async function handleControl(msg) {
  switch (msg.type) {
    case "index":
      peerFiles = Array.isArray(msg.files) ? msg.files : [];
      log(`收到对方文件清单：${peerFiles.length} 个文件`);
      renderResults();
      break;
    case "request":
      await sendFile(msg.id);
      break;
    case "file-start":
      incoming = { id: msg.id, name: msg.name, size: msg.size, parts: [] };
      log(`开始接收：${msg.name}（${formatSize(msg.size)}）`);
      break;
    case "file-end":
      finishIncoming();
      break;
    default:
      log("未知控制消息：" + msg.type);
  }
}

// ===== 文件传输（分块） =====
async function sendFile(id) {
  const file = localFiles.get(id);
  if (!file) return log("对方请求了不存在的文件：" + id);

  sendJSON({ type: "file-start", id, name: file.name, size: file.size });

  let offset = 0;
  while (offset < file.size) {
    // 背压：发送缓冲堆积太多就等一等
    if (dc.bufferedAmount > HIGH_WATER) {
      await new Promise((r) => setTimeout(r, 30));
      continue;
    }
    const chunk = await file.slice(offset, offset + CHUNK_SIZE).arrayBuffer();
    dc.send(chunk);
    offset += chunk.byteLength;
  }

  sendJSON({ type: "file-end", id });
  log(`已发送：${file.name}`);
}

function handleBinary(buf) {
  if (!incoming) return;
  incoming.parts.push(buf);
}

function finishIncoming() {
  if (!incoming) return;
  const blob = new Blob(incoming.parts);
  const url = URL.createObjectURL(blob);
  addReceived(incoming.name, blob.size, url);
  log(`接收完成：${incoming.name}（${formatSize(blob.size)}）`);
  incoming = null;
}

function addReceived(name, size, url) {
  const box = $("received");
  const row = document.createElement("div");
  row.className = "row";
  const n = document.createElement("span");
  n.className = "name";
  n.textContent = name;
  const s = document.createElement("span");
  s.className = "size";
  s.textContent = formatSize(size);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.textContent = "保存";
  row.append(n, s, a);
  box.prepend(row);
}

// ===== 初始化 =====
renderLocalFiles();
renderResults();
