const params = new URLSearchParams(window.location.search);
const TOKEN = params.get("t") || "";

const CHUNK_THRESHOLD = 8 * 1024 * 1024;
const MAX_CONCURRENT_UPLOADS = 2;
const MAX_TASK_CARDS = 40;
const DIRECT_UPLOAD_TIMEOUT_MS = 60000;
const CHUNK_UPLOAD_TIMEOUT_MS = 45000;
let CHUNK_SIZE = 4 * 1024 * 1024;
const taskCards = [];

const el = {
  connStatus: document.getElementById("connStatus"),
  wechatBanner: document.getElementById("wechatBanner"),
  cameraInput: document.getElementById("cameraInput"),
  galleryInput: document.getElementById("galleryInput"),
  anyFileInput: document.getElementById("anyFileInput"),
  textInput: document.getElementById("textInput"),
  sendTextBtn: document.getElementById("sendTextBtn"),
  queueList: document.getElementById("queueList"),
};

if (/MicroMessenger/i.test(navigator.userAgent)) {
  el.wechatBanner.classList.remove("hidden");
}

let wakeLockSentinel = null;
async function acquireWakeLock() {
  if (wakeLockSentinel || !("wakeLock" in navigator)) return;
  try {
    wakeLockSentinel = await navigator.wakeLock.request("screen");
    wakeLockSentinel.addEventListener("release", () => {
      wakeLockSentinel = null;
    });
  } catch {
    // Silent fallback when unsupported or denied
  }
}

function releaseWakeLock() {
  if (!wakeLockSentinel) return;
  wakeLockSentinel.release().catch(() => {});
  wakeLockSentinel = null;
}

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  let v = bytes;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

async function checkSession() {
  try {
    const resp = await fetch(`/api/mobile/session?t=${encodeURIComponent(TOKEN)}`, {
      headers: { "X-PhoneDrop-Token": TOKEN },
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    if (data.chunk_size) CHUNK_SIZE = data.chunk_size;
    el.connStatus.textContent = `已直连电脑：${data.pc_name || "Windows"}`;
    el.connStatus.className = "ok";
  } catch {
    el.connStatus.textContent = "连接口令无效或无法访问电脑，请重新扫码";
    el.connStatus.className = "err";
  }
}

function createTaskCard(name, sizeText, file = null) {
  const empty = el.queueList.querySelector(".queue-empty");
  if (empty) empty.remove();

  const card = document.createElement("div");
  card.className = "task-item";

  const row = document.createElement("div");
  row.className = "task-row";

  let thumbUrl = null;
  if (file && file.type && file.type.startsWith("image/")) {
    try {
      thumbUrl = URL.createObjectURL(file);
      const thumb = document.createElement("img");
      thumb.className = "task-thumb";
      thumb.src = thumbUrl;
      thumb.alt = "";
      row.appendChild(thumb);
    } catch {
      thumbUrl = null;
    }
  }

  const main = document.createElement("div");
  main.className = "task-main";
  main.innerHTML = `
    <div class="task-top">
      <span class="task-name"></span>
      <span class="task-size"></span>
    </div>
    <div class="progress-track"><div class="progress-fill"></div></div>
    <div class="task-footer">
      <div class="task-status"><span>等待上传...</span><span>0%</span></div>
      <div class="task-btns"></div>
    </div>
  `;
  main.querySelector(".task-name").textContent = name;
  main.querySelector(".task-size").textContent = sizeText;
  row.appendChild(main);
  card.appendChild(row);
  el.queueList.prepend(card);

  const fill = main.querySelector(".progress-fill");
  const statusRow = main.querySelector(".task-status");
  const left = statusRow.children[0];
  const right = statusRow.children[1];
  const btnsWrap = main.querySelector(".task-btns");

  let isDone = false;
  const cardApi = {
    isCompleted() {
      return isDone;
    },
    setAction(label, cls, handler) {
      btnsWrap.innerHTML = "";
      if (!label) return;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `task-mini-btn ${cls || ""}`.trim();
      btn.textContent = label;
      btn.addEventListener("click", handler);
      btnsWrap.appendChild(btn);
    },
    resetPending() {
      fill.classList.remove("error");
      fill.style.width = "0%";
      statusRow.className = "task-status";
      left.textContent = "等待重试...";
      right.textContent = "0%";
    },
    setProgress(pct, msg) {
      const clamped = Math.max(0, Math.min(100, Math.round(pct)));
      fill.classList.remove("error");
      fill.style.width = `${clamped}%`;
      statusRow.className = "task-status";
      left.textContent = msg;
      right.textContent = `${clamped}%`;
    },
    setSuccess(msg) {
      isDone = true;
      fill.classList.remove("error");
      fill.style.width = "100%";
      statusRow.className = "task-status ok";
      left.textContent = msg;
      right.textContent = "100%";
      btnsWrap.innerHTML = "";
      pruneOldTaskCards();
    },
    setError(msg) {
      fill.classList.add("error");
      statusRow.className = "task-status err";
      left.textContent = msg;
    },
    cleanup() {
      if (thumbUrl) {
        URL.revokeObjectURL(thumbUrl);
        thumbUrl = null;
      }
    },
    destroy() {
      this.cleanup();
      card.remove();
    },
  };
  taskCards.unshift(cardApi);
  return cardApi;
}

function pruneOldTaskCards() {
  while (taskCards.length > MAX_TASK_CARDS) {
    let idx = taskCards.length - 1;
    while (idx >= 0 && !taskCards[idx].isCompleted()) {
      idx--;
    }
    if (idx < 0) break;
    const [removed] = taskCards.splice(idx, 1);
    removed.destroy();
  }
}

window.addEventListener("pagehide", () => {
  for (const card of taskCards) {
    card.cleanup();
  }
});

class CancelledError extends Error {
  constructor() {
    super("已取消上传");
    this.name = "CancelledError";
  }
}

function postFormDataXhr(url, formData, onProgress, task, timeoutMs = CHUNK_UPLOAD_TIMEOUT_MS) {
  return new Promise((resolve, reject) => {
    if (task && task.cancelled) {
      reject(new CancelledError());
      return;
    }
    const xhr = new XMLHttpRequest();
    if (task) task.activeXhr = xhr;
    xhr.open("POST", url);
    xhr.timeout = timeoutMs;
    xhr.setRequestHeader("X-PhoneDrop-Token", TOKEN);
    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable && onProgress) {
        onProgress(evt.loaded, evt.total);
      }
    };
    xhr.onload = () => {
      if (task) task.activeXhr = null;
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText));
        } catch {
          resolve({ ok: true });
        }
      } else {
        reject(new Error(`HTTP ${xhr.status}`));
      }
    };
    xhr.onabort = () => {
      if (task) task.activeXhr = null;
      reject(new CancelledError());
    };
    xhr.onerror = () => {
      if (task) task.activeXhr = null;
      reject(new Error("网络断开"));
    };
    xhr.ontimeout = () => {
      if (task) task.activeXhr = null;
      reject(new Error("传输超时"));
    };
    xhr.send(formData);
  });
}

async function abortRemoteChunkUpload(uploadId) {
  if (!uploadId) return;
  try {
    await fetch(`/api/mobile/chunk/abort?t=${encodeURIComponent(TOKEN)}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-PhoneDrop-Token": TOKEN,
      },
      body: JSON.stringify({ upload_id: uploadId }),
    });
  } catch {
    // Best-effort cleanup
  }
}

async function uploadDirect(task) {
  const { file, ui } = task;
  const fd = new FormData();
  const filename = file.name || `photo_${Date.now()}.jpg`;
  fd.append("file", file, filename);
  const start = performance.now();
  return postFormDataXhr(
    `/api/mobile/upload?t=${encodeURIComponent(TOKEN)}`,
    fd,
    (loaded, total) => {
      const elapsed = Math.max(0.1, (performance.now() - start) / 1000);
      const speed = formatBytes(loaded / elapsed) + "/s";
      ui.setProgress((loaded / total) * 100, `直传中 · ${speed}`);
    },
    task,
    DIRECT_UPLOAD_TIMEOUT_MS
  );
}

async function uploadChunked(task) {
  const { file, ui } = task;
  const filename = file.name || `video_${Date.now()}.mp4`;
  const totalChunks = Math.ceil(file.size / CHUNK_SIZE);
  const controller = new AbortController();
  task.abortController = controller;

  const initResp = await fetch(`/api/mobile/chunk/init?t=${encodeURIComponent(TOKEN)}`, {
    method: "POST",
    signal: controller.signal,
    headers: {
      "Content-Type": "application/json",
      "X-PhoneDrop-Token": TOKEN,
    },
    body: JSON.stringify({
      filename,
      size: file.size,
      total_chunks: totalChunks,
      content_type: file.type || "",
    }),
  });
  if (!initResp.ok) throw new Error(`初始化失败 HTTP ${initResp.status}`);
  const { upload_id } = await initResp.json();
  task.uploadId = upload_id;

  const start = performance.now();
  for (let idx = 0; idx < totalChunks; idx++) {
    if (task.cancelled) throw new CancelledError();
    const offset = idx * CHUNK_SIZE;
    const blob = file.slice(offset, Math.min(file.size, offset + CHUNK_SIZE));
    let ok = false;
    let lastErr = null;
    for (let attempt = 0; attempt < 3; attempt++) {
      if (task.cancelled) throw new CancelledError();
      try {
        const fd = new FormData();
        fd.append("upload_id", upload_id);
        fd.append("index", String(idx));
        fd.append("chunk", blob, `part_${idx}`);
        await postFormDataXhr(
          `/api/mobile/chunk/part?t=${encodeURIComponent(TOKEN)}`,
          fd,
          (loaded) => {
            const totalLoaded = offset + loaded;
            const elapsed = Math.max(0.1, (performance.now() - start) / 1000);
            const speed = formatBytes(totalLoaded / elapsed) + "/s";
            ui.setProgress((totalLoaded / file.size) * 98, `分片上传 (${idx + 1}/${totalChunks}) · ${speed}`);
          },
          task,
          CHUNK_UPLOAD_TIMEOUT_MS
        );
        ok = true;
        break;
      } catch (err) {
        if (err instanceof CancelledError) throw err;
        lastErr = err;
      }
    }
    if (!ok) throw lastErr || new Error("分片传输失败");
  }

  if (task.cancelled) throw new CancelledError();
  ui.setProgress(99, "电脑端正在合并保存...");
  const compResp = await fetch(`/api/mobile/chunk/complete?t=${encodeURIComponent(TOKEN)}`, {
    method: "POST",
    signal: controller.signal,
    headers: {
      "Content-Type": "application/json",
      "X-PhoneDrop-Token": TOKEN,
    },
    body: JSON.stringify({ upload_id }),
  });
  if (!compResp.ok) throw new Error(`合并失败 HTTP ${compResp.status}`);
  task.uploadId = null;
  return compResp.json();
}

const pendingTasks = [];
let activeWorkers = 0;

function cancelTask(task) {
  task.cancelled = true;
  const idx = pendingTasks.indexOf(task);
  if (idx >= 0) {
    pendingTasks.splice(idx, 1);
    task.ui.setError("已取消");
    task.ui.setAction("重试", "retry", () => retryTask(task));
    return;
  }
  if (task.activeXhr) {
    task.activeXhr.abort();
  }
  if (task.abortController) {
    task.abortController.abort();
  }
}

function retryTask(task) {
  task.cancelled = false;
  task.uploadId = null;
  task.activeXhr = null;
  task.abortController = null;
  task.ui.resetPending();
  task.ui.setAction("取消", "cancel", () => cancelTask(task));
  pendingTasks.push(task);
  pumpQueue();
}

async function runSingleTask(task) {
  try {
    const res = task.file.size > CHUNK_THRESHOLD ? await uploadChunked(task) : await uploadDirect(task);
    task.ui.setSuccess(res && res.auto_copied ? "已达电脑并写入剪贴板 ✓" : "已无损到达电脑 ✓");
  } catch (err) {
    if (task.uploadId) {
      await abortRemoteChunkUpload(task.uploadId);
      task.uploadId = null;
    }
    const isCancel = task.cancelled || err instanceof CancelledError || (err && err.name === "AbortError");
    task.ui.setError(isCancel ? "已取消" : `失败：${err.message}`);
    task.ui.setAction("重试", "retry", () => retryTask(task));
  } finally {
    task.activeXhr = null;
    task.abortController = null;
  }
}

function pumpQueue() {
  if (pendingTasks.length > 0 || activeWorkers > 0) {
    acquireWakeLock();
  }
  while (activeWorkers < MAX_CONCURRENT_UPLOADS && pendingTasks.length > 0) {
    const task = pendingTasks.shift();
    if (task.cancelled) continue;
    activeWorkers++;
    runSingleTask(task).finally(() => {
      activeWorkers--;
      if (pendingTasks.length > 0) {
        pumpQueue();
      } else if (activeWorkers === 0) {
        releaseWakeLock();
      }
    });
  }
}

function enqueueFiles(fileList) {
  if (!fileList || fileList.length === 0) return;
  for (const file of Array.from(fileList)) {
    const name = file.name || `photo_${Date.now()}.jpg`;
    const ui = createTaskCard(name, formatBytes(file.size), file);
    const task = {
      file,
      ui,
      cancelled: false,
      uploadId: null,
      activeXhr: null,
      abortController: null,
    };
    ui.setAction("取消", "cancel", () => cancelTask(task));
    pendingTasks.push(task);
  }
  pumpQueue();
}

for (const input of [el.cameraInput, el.galleryInput, el.anyFileInput]) {
  input.addEventListener("change", () => {
    enqueueFiles(input.files);
    input.value = "";
  });
}

el.sendTextBtn.addEventListener("click", async () => {
  const text = el.textInput.value.trim();
  if (!text) return;
  el.sendTextBtn.disabled = true;
  const ui = createTaskCard(`文本：${text.slice(0, 24)}`, `${text.length} 字`);
  try {
    const resp = await fetch(`/api/mobile/text?t=${encodeURIComponent(TOKEN)}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-PhoneDrop-Token": TOKEN,
      },
      body: JSON.stringify({ text }),
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    el.textInput.value = "";
    ui.setSuccess(data.auto_copied ? "已发电脑并写入剪贴板 ✓" : "已发送到电脑 ✓");
  } catch (err) {
    ui.setError(`发送失败：${err.message}`);
  } finally {
    el.sendTextBtn.disabled = false;
  }
});

checkSession();
