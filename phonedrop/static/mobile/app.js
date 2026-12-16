const params = new URLSearchParams(window.location.search);
const TOKEN = params.get("t") || "";

const CHUNK_THRESHOLD = 8 * 1024 * 1024;
let CHUNK_SIZE = 4 * 1024 * 1024;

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

function createTaskCard(name, sizeText) {
  const empty = el.queueList.querySelector(".queue-empty");
  if (empty) empty.remove();

  const card = document.createElement("div");
  card.className = "task-item";
  card.innerHTML = `
    <div class="task-top">
      <span class="task-name"></span>
      <span class="task-size"></span>
    </div>
    <div class="progress-track"><div class="progress-fill"></div></div>
    <div class="task-status"><span>等待上传...</span><span>0%</span></div>
  `;
  card.querySelector(".task-name").textContent = name;
  card.querySelector(".task-size").textContent = sizeText;
  el.queueList.prepend(card);

  const fill = card.querySelector(".progress-fill");
  const statusRow = card.querySelector(".task-status");
  const left = statusRow.children[0];
  const right = statusRow.children[1];

  return {
    setProgress(pct, msg) {
      const clamped = Math.max(0, Math.min(100, Math.round(pct)));
      fill.style.width = `${clamped}%`;
      left.textContent = msg;
      right.textContent = `${clamped}%`;
    },
    setSuccess(msg) {
      fill.style.width = "100%";
      statusRow.className = "task-status ok";
      left.textContent = msg;
      right.textContent = "100%";
    },
    setError(msg) {
      fill.classList.add("error");
      statusRow.className = "task-status err";
      left.textContent = msg;
    },
  };
}

function postFormDataXhr(url, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("X-PhoneDrop-Token", TOKEN);
    xhr.upload.onprogress = (evt) => {
      if (evt.lengthComputable && onProgress) {
        onProgress(evt.loaded, evt.total);
      }
    };
    xhr.onload = () => {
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
    xhr.onerror = () => reject(new Error("网络断开"));
    xhr.ontimeout = () => reject(new Error("传输超时"));
    xhr.send(formData);
  });
}

async function uploadDirect(file, ui) {
  const fd = new FormData();
  const filename = file.name || `photo_${Date.now()}.jpg`;
  fd.append("file", file, filename);
  const start = performance.now();
  await postFormDataXhr(`/api/mobile/upload?t=${encodeURIComponent(TOKEN)}`, fd, (loaded, total) => {
    const elapsed = Math.max(0.1, (performance.now() - start) / 1000);
    const speed = formatBytes(loaded / elapsed) + "/s";
    ui.setProgress((loaded / total) * 100, `直传中 · ${speed}`);
  });
}

async function uploadChunked(file, ui) {
  const filename = file.name || `video_${Date.now()}.mp4`;
  const totalChunks = Math.ceil(file.size / CHUNK_SIZE);
  const initResp = await fetch(`/api/mobile/chunk/init?t=${encodeURIComponent(TOKEN)}`, {
    method: "POST",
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

  const start = performance.now();
  for (let idx = 0; idx < totalChunks; idx++) {
    const offset = idx * CHUNK_SIZE;
    const blob = file.slice(offset, Math.min(file.size, offset + CHUNK_SIZE));
    let ok = false;
    let lastErr = null;
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const fd = new FormData();
        fd.append("upload_id", upload_id);
        fd.append("index", String(idx));
        fd.append("chunk", blob, `part_${idx}`);
        await postFormDataXhr(`/api/mobile/chunk/part?t=${encodeURIComponent(TOKEN)}`, fd, (loaded) => {
          const totalLoaded = offset + loaded;
          const elapsed = Math.max(0.1, (performance.now() - start) / 1000);
          const speed = formatBytes(totalLoaded / elapsed) + "/s";
          ui.setProgress((totalLoaded / file.size) * 98, `分片上传 (${idx + 1}/${totalChunks}) · ${speed}`);
        });
        ok = true;
        break;
      } catch (err) {
        lastErr = err;
      }
    }
    if (!ok) throw lastErr || new Error("分片传输失败");
  }

  ui.setProgress(99, "电脑端正在合并保存...");
  const compResp = await fetch(`/api/mobile/chunk/complete?t=${encodeURIComponent(TOKEN)}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-PhoneDrop-Token": TOKEN,
    },
    body: JSON.stringify({ upload_id }),
  });
  if (!compResp.ok) throw new Error(`合并失败 HTTP ${compResp.status}`);
}

const pendingFiles = [];
let workerBusy = false;

async function processQueue() {
  if (workerBusy) return;
  workerBusy = true;
  while (pendingFiles.length > 0) {
    const { file, ui } = pendingFiles.shift();
    try {
      if (file.size > CHUNK_THRESHOLD) {
        await uploadChunked(file, ui);
      } else {
        await uploadDirect(file, ui);
      }
      ui.setSuccess("已无损到达电脑 ✓");
    } catch (err) {
      ui.setError(`失败：${err.message}`);
    }
  }
  workerBusy = false;
}

function enqueueFiles(fileList) {
  if (!fileList || fileList.length === 0) return;
  for (const file of Array.from(fileList)) {
    const name = file.name || `photo_${Date.now()}.jpg`;
    const ui = createTaskCard(name, formatBytes(file.size));
    pendingFiles.push({ file, ui });
  }
  processQueue();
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
