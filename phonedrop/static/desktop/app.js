const params = new URLSearchParams(window.location.search);
const SECRET = params.get("s") || "";

const THEME_STORAGE_KEY = "phonedrop_theme";
const SIDEBAR_STORAGE_KEY = "phonedrop_sidebar_collapsed";

const SVG_ICONS = {
  sun: `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>`,
  moon: `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>`,
  file: `<svg class="file-fallback-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>`,
  close: `<svg class="icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`,
  check: `<svg class="icon-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>`,
};

const state = {
  items: [],
  filter: "all",
  query: "",
  modalItem: null,
  activeTransfers: new Map(),
  batchMode: false,
  selectedIds: new Set(),
};

const el = {
  appShell: document.getElementById("appShell"),
  toggleSidebarBtn: document.getElementById("toggleSidebarBtn"),
  themeToggleBtn: document.getElementById("themeToggleBtn"),
  pcNameLabel: document.getElementById("pcNameLabel"),
  wsBadge: document.getElementById("wsBadge"),
  qrBox: document.getElementById("qrBox"),
  qrUrlInput: document.getElementById("qrUrlInput"),
  copyUrlBtn: document.getElementById("copyUrlBtn"),
  rotateTokenBtn: document.getElementById("rotateTokenBtn"),
  nicSelect: document.getElementById("nicSelect"),
  nicMeta: document.getElementById("nicMeta"),
  refreshNicBtn: document.getElementById("refreshNicBtn"),
  saveDirLabel: document.getElementById("saveDirLabel"),
  pickFolderBtn: document.getElementById("pickFolderBtn"),
  openDirBtn: document.getElementById("openDirBtn"),
  autoCopyTextChk: document.getElementById("autoCopyTextChk"),
  autoCopyImageChk: document.getElementById("autoCopyImageChk"),
  filterTabs: document.getElementById("filterTabs"),
  searchInput: document.getElementById("searchInput"),
  countBadge: document.getElementById("countBadge"),
  batchModeBtn: document.getElementById("batchModeBtn"),
  batchBar: document.getElementById("batchBar"),
  batchCountLabel: document.getElementById("batchCountLabel"),
  batchSelectAllBtn: document.getElementById("batchSelectAllBtn"),
  batchClearSelBtn: document.getElementById("batchClearSelBtn"),
  batchCopyBtn: document.getElementById("batchCopyBtn"),
  batchDeleteBtn: document.getElementById("batchDeleteBtn"),
  batchExitBtn: document.getElementById("batchExitBtn"),
  liveTransfers: document.getElementById("liveTransfers"),
  emptyState: document.getElementById("emptyState"),
  feedGrid: document.getElementById("feedGrid"),
  previewModal: document.getElementById("previewModal"),
  modalTitle: document.getElementById("modalTitle"),
  modalMeta: document.getElementById("modalMeta"),
  modalBody: document.getElementById("modalBody"),
  modalPrevBtn: document.getElementById("modalPrevBtn"),
  modalNextBtn: document.getElementById("modalNextBtn"),
  modalCopyBtn: document.getElementById("modalCopyBtn"),
  modalLocateBtn: document.getElementById("modalLocateBtn"),
  modalCloseBtn: document.getElementById("modalCloseBtn"),
  toast: document.getElementById("toast"),
};

function applyTheme(theme) {
  const normalized = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", normalized);
  if (el.themeToggleBtn) {
    el.themeToggleBtn.innerHTML = normalized === "light" ? SVG_ICONS.moon : SVG_ICONS.sun;
    el.themeToggleBtn.title = normalized === "light" ? "切换到深色主题" : "切换到浅色主题";
  }
  try {
    localStorage.setItem(THEME_STORAGE_KEY, normalized);
  } catch {
    // ignore storage errors
  }
}

function initTheme() {
  let saved = null;
  try {
    saved = localStorage.getItem(THEME_STORAGE_KEY);
  } catch {
    saved = null;
  }
  if (saved === "light" || saved === "dark") {
    applyTheme(saved);
  } else {
    const prefersLight = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
    applyTheme(prefersLight ? "light" : "dark");
  }
}

function applySidebarCollapsed(collapsed) {
  el.appShell.classList.toggle("sidebar-collapsed", collapsed);
  if (el.toggleSidebarBtn) {
    el.toggleSidebarBtn.classList.toggle("active", collapsed);
    el.toggleSidebarBtn.title = collapsed ? "展开侧边栏（显示二维码与设置）" : "收起侧边栏（更大浏览空间）";
  }
  try {
    localStorage.setItem(SIDEBAR_STORAGE_KEY, collapsed ? "1" : "0");
  } catch {
    // ignore storage errors
  }
}

function initSidebar() {
  let collapsed = false;
  try {
    collapsed = localStorage.getItem(SIDEBAR_STORAGE_KEY) === "1";
  } catch {
    collapsed = false;
  }
  applySidebarCollapsed(collapsed);
}

let toastTimer = null;
function showToast(msg) {
  el.toast.textContent = msg;
  el.toast.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.toast.classList.add("hidden"), 2600);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}), "X-Desktop-Secret": SECRET };
  const resp = await fetch(path, { ...options, headers });
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(errText || `HTTP ${resp.status}`);
  }
  return resp.json();
}

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

function formatLocalDateKey(dateObj) {
  const y = dateObj.getFullYear();
  const m = String(dateObj.getMonth() + 1).padStart(2, "0");
  const d = String(dateObj.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function formatDateHeading(dateKey) {
  if (!dateKey || dateKey === "older") return "更早";
  const now = new Date();
  const todayKey = formatLocalDateKey(now);
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  const yesterdayKey = formatLocalDateKey(yesterday);

  if (dateKey === todayKey) return `今天 · ${dateKey}`;
  if (dateKey === yesterdayKey) return `昨天 · ${dateKey}`;
  return dateKey;
}

function renderNetwork(data) {
  el.nicSelect.innerHTML = "";
  const list = data.interfaces || [];
  if (list.length === 0) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "未检测到可用局域网 IPv4";
    el.nicSelect.appendChild(opt);
    el.qrBox.innerHTML = '<div class="qr-empty">未检测到可用公司内网 IP，请检查网线或 Wi-Fi</div>';
    el.qrUrlInput.value = "";
    el.nicMeta.textContent = "已自动过滤虚拟网卡 (xray_tun / 蓝牙 / 169.254.*)";
    return;
  }

  for (const nic of list) {
    const opt = document.createElement("option");
    opt.value = nic.name;
    const tag = nic.kind === "wifi" ? "Wi-Fi" : nic.kind === "ethernet" ? "有线" : "网卡";
    opt.textContent = `[${tag}] ${nic.name} (${nic.ip})`;
    if (nic.name === data.selected_nic) {
      opt.selected = true;
    }
    el.nicSelect.appendChild(opt);
  }

  el.qrBox.innerHTML = data.qr_svg || '<div class="qr-empty">二维码生成中...</div>';
  el.qrUrlInput.value = data.qr_url || "";
  el.nicMeta.textContent = `当前监听端口 ${data.port} · 已自动屏蔽 xray_tun 等虚拟网卡`;
}

function renderLiveTransfers() {
  const entries = Array.from(state.activeTransfers.values());
  el.liveTransfers.classList.toggle("hidden", entries.length === 0);
  el.liveTransfers.innerHTML = "";

  for (const tr of entries) {
    const pct = tr.totalChunks > 0 ? Math.min(99, Math.round((tr.doneChunks / tr.totalChunks) * 100)) : 0;
    const bar = document.createElement("div");
    bar.className = "transfer-bar";

    const top = document.createElement("div");
    top.className = "transfer-top";

    const name = document.createElement("span");
    name.className = "transfer-name";
    name.textContent = `正在接收：${tr.filename} (${formatBytes(tr.size)})`;

    const pctSpan = document.createElement("span");
    pctSpan.className = "transfer-pct";
    pctSpan.textContent = `${tr.doneChunks}/${tr.totalChunks} 分片 · ${pct}%`;

    top.appendChild(name);
    top.appendChild(pctSpan);

    const track = document.createElement("div");
    track.className = "transfer-track";
    const fill = document.createElement("div");
    fill.className = "transfer-fill";
    fill.style.width = `${pct}%`;
    track.appendChild(fill);

    bar.appendChild(top);
    bar.appendChild(track);
    el.liveTransfers.appendChild(bar);
  }
}

function getFilteredItems() {
  const q = state.query.trim().toLowerCase();
  return state.items.filter((item) => {
    if (state.filter !== "all" && item.kind !== state.filter) return false;
    if (!q) return true;
    const hay = `${item.filename || ""} ${item.text_preview || ""}`.toLowerCase();
    return hay.includes(q);
  });
}

function updateBatchBar() {
  el.batchBar.classList.toggle("hidden", !state.batchMode);
  el.batchModeBtn.textContent = state.batchMode ? "退出批量" : "批量管理";
  const count = state.selectedIds.size;
  el.batchCountLabel.textContent = `已选 ${count} 项`;
  el.batchCopyBtn.disabled = count === 0;
  el.batchDeleteBtn.disabled = count === 0;
}

function setBatchMode(enabled) {
  state.batchMode = enabled;
  if (!enabled) {
    state.selectedIds.clear();
  }
  updateBatchBar();
  renderFeed();
}

function toggleSelectItem(itemId) {
  if (state.selectedIds.has(itemId)) {
    state.selectedIds.delete(itemId);
  } else {
    state.selectedIds.add(itemId);
  }
  updateBatchBar();
  renderFeed();
}

function buildItemCard(item, flashId) {
  const isSelected = state.selectedIds.has(item.id);
  const card = document.createElement("article");
  card.className =
    "item-card" +
    (item.id === flashId ? " flash" : "") +
    (state.batchMode ? " selectable" : "") +
    (isSelected ? " selected" : "");

  if (state.batchMode) {
    const check = document.createElement("div");
    check.className = "card-select-check";
    if (isSelected) check.innerHTML = SVG_ICONS.check;
    card.appendChild(check);
    card.addEventListener("click", () => toggleSelectItem(item.id));
  }

  if (item.kind === "text") {
    const box = document.createElement("div");
    box.className = "text-preview-box";
    box.textContent = item.text_preview || "";
    if (!state.batchMode) box.addEventListener("click", () => openModal(item));
    card.appendChild(box);
  } else {
    const wrap = document.createElement("div");
    wrap.className = "thumb-wrap";
    if (!state.batchMode) wrap.addEventListener("click", () => openModal(item));
    if (item.thumb_filename) {
      const img = document.createElement("img");
      img.loading = "lazy";
      img.src = `/media/thumb/${item.id}?s=${encodeURIComponent(SECRET)}`;
      wrap.appendChild(img);
    } else {
      wrap.innerHTML = SVG_ICONS.file;
    }
    const tag = document.createElement("span");
    tag.className = "kind-tag";
    tag.textContent = item.kind === "image" ? "照片" : item.kind === "video" ? "视频" : "文件";
    wrap.appendChild(tag);
    card.appendChild(wrap);
  }

  const body = document.createElement("div");
  body.className = "card-body";

  const title = document.createElement("div");
  title.className = "card-title";
  title.title = item.filename;
  title.textContent = item.filename;
  body.appendChild(title);

  const meta = document.createElement("div");
  meta.className = "card-meta";
  const dim = item.width && item.height ? `${item.width}×${item.height} · ` : "";
  meta.textContent = `${dim}${formatBytes(item.size)}`;
  const timeSpan = document.createElement("span");
  timeSpan.textContent = (item.created_at || "").slice(11, 19);
  meta.appendChild(timeSpan);
  body.appendChild(meta);

  const actions = document.createElement("div");
  actions.className = "card-actions";

  const primaryBtn = document.createElement("button");
  primaryBtn.className = "btn-primary";
  primaryBtn.textContent = item.kind === "image" ? "复制图片" : item.kind === "text" ? "复制文字" : "复制文件";
  primaryBtn.addEventListener("click", () => copyItem(item, "auto"));
  actions.appendChild(primaryBtn);

  if (item.kind !== "text") {
    if (item.kind === "image") {
      const fileBtn = document.createElement("button");
      fileBtn.className = "btn-secondary";
      fileBtn.title = "作为文件复制（方便直接粘贴发文件）";
      fileBtn.textContent = "文件";
      fileBtn.addEventListener("click", () => copyItem(item, "file"));
      actions.appendChild(fileBtn);
    }
    const locBtn = document.createElement("button");
    locBtn.className = "btn-secondary";
    locBtn.title = "在文件夹中定位";
    locBtn.textContent = "位置";
    locBtn.addEventListener("click", () => openLocation(item));
    actions.appendChild(locBtn);
  }

  const delBtn = document.createElement("button");
  delBtn.className = "btn-danger-ghost";
  delBtn.title = "从列表移除（保留硬盘原文件）";
  delBtn.setAttribute("aria-label", "从列表移除");
  delBtn.innerHTML = SVG_ICONS.close;
  delBtn.addEventListener("click", () => removeItem(item.id));
  actions.appendChild(delBtn);

  if (!state.batchMode) {
    body.appendChild(actions);
  }
  card.appendChild(body);
  return card;
}

function renderFeed(flashId = null) {
  const items = getFilteredItems();
  el.countBadge.textContent = `${items.length} 项`;
  el.emptyState.classList.toggle("hidden", items.length > 0);
  el.feedGrid.innerHTML = "";

  if (items.length === 0) return;

  const groups = new Map();
  for (const item of items) {
    const rawDate = (item.created_at || "").slice(0, 10);
    const key = /^\d{4}-\d{2}-\d{2}$/.test(rawDate) ? rawDate : "older";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }

  for (const [dateKey, groupItems] of groups.entries()) {
    const section = document.createElement("section");
    section.className = "date-group";

    const header = document.createElement("div");
    header.className = "date-group-header";

    const title = document.createElement("span");
    title.className = "date-group-title";
    title.textContent = formatDateHeading(dateKey);

    const badge = document.createElement("span");
    badge.className = "date-group-count";
    badge.textContent = `${groupItems.length} 项`;

    header.appendChild(title);
    header.appendChild(badge);
    section.appendChild(header);

    const grid = document.createElement("div");
    grid.className = "feed-grid";
    for (const item of groupItems) {
      grid.appendChild(buildItemCard(item, flashId));
    }
    section.appendChild(grid);
    el.feedGrid.appendChild(section);
  }
}

async function copyItem(item, mode = "auto") {
  try {
    const res = await api(`/api/desktop/items/${item.id}/copy?mode=${mode}`, { method: "POST" });
    if (res.mode === "image") showToast("已复制图片到剪贴板，可直接 Ctrl+V 粘贴到 PPT / 微信");
    else if (res.mode === "file") showToast("已复制文件到剪贴板，可直接 Ctrl+V 粘贴发送");
    else showToast("已复制文字到剪贴板");
  } catch (err) {
    showToast(`复制失败：${err.message}`);
  }
}

async function openLocation(item) {
  try {
    await api(`/api/desktop/items/${item.id}/open-location`, { method: "POST" });
  } catch (err) {
    showToast(`打开失败：${err.message}`);
  }
}

async function removeItem(itemId) {
  try {
    await api(`/api/desktop/items/${itemId}?delete_file=false`, { method: "DELETE" });
    state.items = state.items.filter((x) => x.id !== itemId);
    if (state.modalItem && state.modalItem.id === itemId) {
      closeModal();
    }
    renderFeed();
  } catch (err) {
    showToast(`移除失败：${err.message}`);
  }
}

function updateModalNav() {
  if (!state.modalItem) return;
  const list = getFilteredItems();
  const idx = list.findIndex((x) => x.id === state.modalItem.id);
  const posText = idx >= 0 ? `${idx + 1} / ${list.length}` : "";
  el.modalMeta.textContent = `${posText ? posText + " · " : ""}←/→ 切换 · Ctrl+C 复制 · Esc 关闭`;
  el.modalPrevBtn.disabled = idx <= 0;
  el.modalNextBtn.disabled = idx < 0 || idx >= list.length - 1;
}

function navigateModal(delta) {
  if (!state.modalItem) return;
  const list = getFilteredItems();
  const idx = list.findIndex((x) => x.id === state.modalItem.id);
  const nextIdx = idx + delta;
  if (idx >= 0 && nextIdx >= 0 && nextIdx < list.length) {
    openModal(list[nextIdx]);
  }
}

function openModal(item) {
  state.modalItem = item;
  el.modalTitle.textContent = item.filename;
  el.modalBody.innerHTML = "";
  el.modalLocateBtn.classList.toggle("hidden", item.kind === "text");
  el.modalCopyBtn.textContent = item.kind === "image" ? "复制图片" : item.kind === "text" ? "复制文字" : "复制文件";

  if (item.kind === "image") {
    const img = document.createElement("img");
    img.src = `/media/preview/${item.id}?s=${encodeURIComponent(SECRET)}`;
    el.modalBody.appendChild(img);
  } else if (item.kind === "video") {
    const video = document.createElement("video");
    video.controls = true;
    video.autoplay = true;
    video.src = `/media/file/${item.id}?s=${encodeURIComponent(SECRET)}`;
    el.modalBody.appendChild(video);
  } else if (item.kind === "text") {
    const pre = document.createElement("pre");
    pre.textContent = item.text_preview || "";
    el.modalBody.appendChild(pre);
  } else {
    const pre = document.createElement("pre");
    pre.textContent = `文件已保存至：\n${item.saved_path || ""}`;
    el.modalBody.appendChild(pre);
  }
  updateModalNav();
  el.previewModal.classList.remove("hidden");
}

function closeModal() {
  el.previewModal.classList.add("hidden");
  el.modalBody.innerHTML = "";
  state.modalItem = null;
}

async function syncDesktopState() {
  const data = await api("/api/desktop/state");
  el.pcNameLabel.textContent = `电脑：${data.pc_name || "Windows"} · 无损快传`;
  el.saveDirLabel.textContent = data.save_dir || "";
  el.autoCopyTextChk.checked = Boolean(data.auto_copy_text);
  el.autoCopyImageChk.checked = Boolean(data.auto_copy_image);
  state.items = data.items || [];
  renderNetwork(data);
  renderFeed();
}

let wsHasConnected = false;
let wsReconnectDelay = 1500;
let wsPingTimer = null;

function connectWs() {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${window.location.host}/ws/desktop?s=${encodeURIComponent(SECRET)}`);

  ws.onopen = () => {
    const isReconnect = wsHasConnected;
    wsHasConnected = true;
    wsReconnectDelay = 1500;
    el.wsBadge.textContent = "实时在线";
    el.wsBadge.classList.add("live");

    clearInterval(wsPingTimer);
    wsPingTimer = setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send("ping");
      }
    }, 25000);

    if (isReconnect) {
      syncDesktopState().catch(() => {});
    }
  };
  ws.onmessage = (evt) => {
    const msg = JSON.parse(evt.data);
    if (msg.type === "pong") {
      return;
    }
    if (msg.type === "upload_progress" && msg.upload_id) {
      if (msg.status === "completed" || msg.status === "aborted") {
        state.activeTransfers.delete(msg.upload_id);
      } else {
        state.activeTransfers.set(msg.upload_id, {
          filename: msg.filename || "大文件",
          size: msg.size || 0,
          doneChunks: msg.done_chunks || 0,
          totalChunks: msg.total_chunks || 1,
        });
      }
      renderLiveTransfers();
      return;
    }
    if (msg.type === "item_added" && msg.item) {
      state.items = [msg.item, ...state.items.filter((x) => x.id !== msg.item.id)];
      renderFeed(msg.item.id);
      if (state.modalItem) updateModalNav();
      if (msg.item.kind === "text" && msg.auto_copied) {
        showToast("收到手机文字并已自动写入剪贴板");
      } else if (msg.item.kind === "image" && msg.auto_copied) {
        showToast(`已收到照片并写入剪贴板：${msg.item.filename}`);
      } else {
        showToast(`已收到：${msg.item.filename}`);
      }
    } else if (msg.type === "item_deleted") {
      state.items = state.items.filter((x) => x.id !== msg.id);
      state.selectedIds.delete(msg.id);
      if (state.modalItem && state.modalItem.id === msg.id) {
        closeModal();
      }
      updateBatchBar();
      renderFeed();
    } else if (msg.type === "items_deleted" && Array.isArray(msg.ids)) {
      const removedSet = new Set(msg.ids);
      state.items = state.items.filter((x) => !removedSet.has(x.id));
      for (const id of removedSet) state.selectedIds.delete(id);
      if (state.modalItem && removedSet.has(state.modalItem.id)) {
        closeModal();
      }
      updateBatchBar();
      renderFeed();
    } else if (msg.type === "network_changed" || msg.type === "token_rotated") {
      renderNetwork(msg);
    } else if (msg.type === "settings_changed" && msg.save_dir) {
      el.saveDirLabel.textContent = msg.save_dir;
    }
  };
  ws.onclose = () => {
    clearInterval(wsPingTimer);
    wsPingTimer = null;
    el.wsBadge.textContent = "重连中";
    el.wsBadge.classList.remove("live");
    const delay = wsReconnectDelay;
    wsReconnectDelay = Math.min(10000, Math.round(wsReconnectDelay * 1.6));
    setTimeout(connectWs, delay);
  };
}

async function init() {
  initTheme();
  initSidebar();
  try {
    await syncDesktopState();
    connectWs();
  } catch (err) {
    showToast(`初始化失败：${err.message}`);
  }
}

el.toggleSidebarBtn.addEventListener("click", () => {
  const next = !el.appShell.classList.contains("sidebar-collapsed");
  applySidebarCollapsed(next);
});

el.themeToggleBtn.addEventListener("click", () => {
  const current = document.documentElement.getAttribute("data-theme") || "dark";
  applyTheme(current === "light" ? "dark" : "light");
});

el.nicSelect.addEventListener("change", async () => {
  if (!el.nicSelect.value) return;
  const res = await api("/api/desktop/select-nic", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: el.nicSelect.value }),
  });
  renderNetwork(res);
});

el.refreshNicBtn.addEventListener("click", async () => {
  const res = await api("/api/desktop/refresh-nics", { method: "POST" });
  renderNetwork(res);
  showToast("已重新扫描可用局域网网卡");
});

el.rotateTokenBtn.addEventListener("click", async () => {
  const res = await api("/api/desktop/rotate-token", { method: "POST" });
  renderNetwork(res);
  showToast("已更新连接口令，旧二维码已作废");
});

el.copyUrlBtn.addEventListener("click", async () => {
  if (!el.qrUrlInput.value) return;
  try {
    await navigator.clipboard.writeText(el.qrUrlInput.value);
    showToast("已复制手机连接地址");
  } catch {
    el.qrUrlInput.select();
    document.execCommand("copy");
    showToast("已复制手机连接地址");
  }
});

el.pickFolderBtn.addEventListener("click", async () => {
  const res = await api("/api/desktop/pick-folder", { method: "POST" });
  if (res.changed) {
    el.saveDirLabel.textContent = res.save_dir;
    showToast("已切换素材保存目录");
  }
});

el.openDirBtn.addEventListener("click", async () => {
  await api("/api/desktop/open-save-dir", { method: "POST" });
});

el.autoCopyTextChk.addEventListener("change", async () => {
  await api("/api/desktop/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ auto_copy_text: el.autoCopyTextChk.checked }),
  });
  showToast(el.autoCopyTextChk.checked ? "已开启自动复制手机文字" : "已关闭自动复制手机文字");
});

el.autoCopyImageChk.addEventListener("change", async () => {
  await api("/api/desktop/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ auto_copy_image: el.autoCopyImageChk.checked }),
  });
  showToast(el.autoCopyImageChk.checked ? "已开启收到照片自动写入剪贴板" : "已关闭照片自动写入剪贴板");
});

el.filterTabs.addEventListener("click", (e) => {
  const btn = e.target.closest(".tab");
  if (!btn) return;
  for (const b of el.filterTabs.querySelectorAll(".tab")) b.classList.remove("active");
  btn.classList.add("active");
  state.filter = btn.dataset.filter;
  renderFeed();
});

el.searchInput.addEventListener("input", () => {
  state.query = el.searchInput.value;
  renderFeed();
});

el.modalCloseBtn.addEventListener("click", closeModal);
el.modalPrevBtn.addEventListener("click", () => navigateModal(-1));
el.modalNextBtn.addEventListener("click", () => navigateModal(1));
el.previewModal.addEventListener("click", (e) => {
  if (e.target === el.previewModal) closeModal();
});
el.modalCopyBtn.addEventListener("click", () => {
  if (state.modalItem) copyItem(state.modalItem, "auto");
});
el.modalLocateBtn.addEventListener("click", () => {
  if (state.modalItem) openLocation(state.modalItem);
});

document.addEventListener("keydown", (e) => {
  if (!state.modalItem || el.previewModal.classList.contains("hidden")) return;
  if (e.key === "Escape") {
    e.preventDefault();
    closeModal();
  } else if (e.key === "ArrowLeft") {
    e.preventDefault();
    navigateModal(-1);
  } else if (e.key === "ArrowRight") {
    e.preventDefault();
    navigateModal(1);
  } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "c") {
    const selected = window.getSelection ? window.getSelection().toString() : "";
    if (!selected) {
      e.preventDefault();
      copyItem(state.modalItem, "auto");
    }
  }
});

el.batchModeBtn.addEventListener("click", () => {
  setBatchMode(!state.batchMode);
});

el.batchExitBtn.addEventListener("click", () => {
  setBatchMode(false);
});

el.batchSelectAllBtn.addEventListener("click", () => {
  for (const item of getFilteredItems()) {
    state.selectedIds.add(item.id);
  }
  updateBatchBar();
  renderFeed();
});

el.batchClearSelBtn.addEventListener("click", () => {
  state.selectedIds.clear();
  updateBatchBar();
  renderFeed();
});

el.batchCopyBtn.addEventListener("click", async () => {
  const ids = Array.from(state.selectedIds);
  if (ids.length === 0) return;
  try {
    const res = await api("/api/desktop/items/batch-copy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_ids: ids }),
    });
    if (res.mode === "files") {
      showToast(`已复制 ${res.count} 个文件到剪贴板，可直接 Ctrl+V 粘贴发送`);
    } else {
      showToast(`已复制 ${res.count} 条文字到剪贴板`);
    }
  } catch (err) {
    showToast(`批量复制失败：${err.message}`);
  }
});

el.batchDeleteBtn.addEventListener("click", async () => {
  const ids = Array.from(state.selectedIds);
  if (ids.length === 0) return;
  try {
    const res = await api("/api/desktop/items/batch-delete?delete_file=false", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_ids: ids }),
    });
    const removedSet = new Set(res.ids || ids);
    state.items = state.items.filter((x) => !removedSet.has(x.id));
    state.selectedIds.clear();
    updateBatchBar();
    renderFeed();
    showToast(`已从列表移除 ${res.deleted || 0} 项（硬盘原文件已保留）`);
  } catch (err) {
    showToast(`批量移除失败：${err.message}`);
  }
});

init();
