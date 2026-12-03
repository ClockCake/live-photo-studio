"use strict";

const maxFileBytes = 100 * 1024 * 1024;
const demoUrl = "/demo.gif";
const el = Object.fromEntries([
  "editor-form", "source-file", "drop-zone", "sample-button",
  "selected-file", "file-type", "file-name", "file-detail", "remove-file",
  "duration", "start", "cover",
  "cover-setting", "audio-setting", "keep-audio", "convert-button", "error",
  "progress", "progress-area", "progress-label", "preview-image",
  "preview-video", "stage-placeholder", "placeholder-text", "stage-caption", "result-title",
  "stage", "photo-frame", "preview-status", "preview-actions", "play-result", "play-label", "preview-convert",
  "motion-preview-switch", "preview-notice", "result-detail", "result-actions", "download"
].map(id => [id, document.getElementById(id)]));

let source = null;
let sourceUrl = null;
let result = null;
let converting = false;
let loadingSample = false;
let dragDepth = 0;
let stageMode = "demo";
let videoWatch = null;

function sourceKind(file) {
  if (file.type === "image/gif" || /\.gif$/i.test(file.name)) return "gif";
  if (file.type.startsWith("video/") || /\.(mp4|mov|m4v|webm|mkv|avi|mpeg|mpg|3gp)$/i.test(file.name)) return "video";
  return null;
}

function setError(message = "") {
  el.error.textContent = message;
  el.error.hidden = !message;
}

function setFormState() {
  const locked = converting || loadingSample;
  el["convert-button"].disabled = locked || !source;
  el["preview-convert"].disabled = locked || !source;
  el["sample-button"].disabled = locked;
  el["remove-file"].disabled = locked;
  el["source-file"].disabled = locked;
  for (const field of [el.duration, el.start, el.cover, el["keep-audio"]]) {
    field.disabled = locked;
  }
  el["convert-button"].lastElementChild.textContent = converting ? "正在生成实况照片" : "生成实况照片";
  el["editor-form"].setAttribute("aria-busy", String(locked));
}

function setNotice(message = "") {
  el["preview-notice"].textContent = message;
  el["preview-notice"].hidden = !message;
}

function setPreviewActions({ play = "", toggle = "" } = {}) {
  el["play-label"].textContent = play;
  el["play-result"].hidden = !play;
  el["motion-preview-switch"].textContent = toggle;
  el["motion-preview-switch"].hidden = !toggle;
  el["preview-actions"].hidden = !play && !toggle;
}

function showPlaceholder(message, offerConversion = false) {
  el["placeholder-text"].textContent = message;
  el["stage-placeholder"].hidden = !message;
  el["preview-convert"].hidden = !offerConversion;
}

function stopVideoWatch() {
  clearTimeout(videoWatch);
  videoWatch = null;
}

function resetStage(mode) {
  stageMode = mode;
  el.stage.dataset.view = mode;
  el["stage-caption"].hidden = mode !== "demo" && !mode.startsWith("result");
  setPreviewActions();
  showPlaceholder();
  setNotice();

  stopVideoWatch();
  const video = el["preview-video"];
  video.hidden = true;
  if (video.hasAttribute("src")) {
    video.pause();
    video.removeAttribute("src");
    video.removeAttribute("poster");
    video.load();
  }

  const image = el["preview-image"];
  el["photo-frame"].hidden = true;
  image.removeAttribute("src");
}

function showPhoto(url, mode, alt) {
  resetStage(mode);
  const image = el["preview-image"];
  el["photo-frame"].hidden = false;
  image.alt = alt;
  image.src = url;
}

function showVideo(url, mode, poster) {
  resetStage(mode);
  const video = el["preview-video"];
  if (poster) video.poster = poster;
  video.hidden = false;
  video.src = url;
}

function setDemo() {
  el["preview-status"].textContent = "示例";
  el["result-detail"].textContent = "选择自己的素材，或试用这段花朵绽放的动图。";
  showPhoto(demoUrl, "demo", "花朵绽放的示例动图");
}

function clearResult() {
  result = null;
  el["result-actions"].hidden = true;
  el.download.hidden = true;
  el.download.removeAttribute("href");
}

function displaySource() {
  clearResult();
  if (!source) {
    setDemo();
    return;
  }
  if (source.kind === "video") {
    el["preview-status"].textContent = "原始视频";
    el["result-detail"].textContent = "生成后可预览所选片段。";
    showVideo(sourceUrl, "source-video");
  } else {
    el["preview-status"].textContent = "原始 GIF";
    el["result-detail"].textContent = "生成后可预览所选片段。";
    showPhoto(sourceUrl, "source-gif", "选中的原始 GIF");
  }
}

function showResultVideo() {
  const url = result.preview_url || result.video_url;
  showVideo(url, "result-video", result.image_url);
  if (result.motion_preview_url) setPreviewActions({ toggle: "查看动图预览" });
  watchResultVideo();
}

function showResultGif() {
  if (!result.motion_preview_url) {
    showResultCover();
    return;
  }
  showPhoto(result.motion_preview_url, "result-gif", "实况照片动图预览");
  setPreviewActions({ toggle: "返回视频预览" });
  setNotice("正在加载动图预览…");
}

function showResultCover() {
  showPhoto(result.image_url, "result-cover", "实况照片封面");
  setPreviewActions({ toggle: "重试视频预览" });
  setNotice("视频与动图预览暂不可用，仍可下载实况文件。");
}

function watchResultVideo() {
  if (stageMode !== "result-video" || videoWatch !== null) return;
  videoWatch = setTimeout(() => {
    videoWatch = null;
    if (stageMode === "result-video" && el["preview-video"].readyState < 3) showResultGif();
  }, 8000);
}

function readableSize(bytes) {
  const format = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 });
  return bytes >= 1024 * 1024 ? `${format.format(bytes / (1024 * 1024))} MB` : `${format.format(Math.max(0.1, bytes / 1024))} KB`;
}

function setSource(file) {
  el["source-file"].value = "";
  const kind = file ? sourceKind(file) : null;
  if (file && !kind) {
    setSource(null);
    setError("请选择已有人物或物体动作的动态 GIF 或视频。静态照片无法直接生成动作。");
    return;
  }
  if (file && (!file.size || file.size > maxFileBytes)) {
    setSource(null);
    setError(file.size ? "文件超过 100 MB，请选择更小的素材。" : "这个文件没有内容，请重新选择。");
    return;
  }
  if (sourceUrl) URL.revokeObjectURL(sourceUrl);
  source = file ? { file, kind } : null;
  sourceUrl = file ? URL.createObjectURL(file) : null;
  setError();
  el["selected-file"].hidden = !source;
  el["cover-setting"].hidden = kind !== "video" && kind !== "gif";
  el["audio-setting"].hidden = kind !== "video";
  el.start.value = "0";
  el.cover.value = "";
  if (source) {
    const label = { gif: "GIF", video: "视频" }[source.kind];
    el["file-type"].textContent = label;
    el["file-name"].textContent = file.name;
    el["file-name"].title = file.name;
    el["file-detail"].textContent = readableSize(file.size);
  }
  setFormState();
  displaySource();
}

function setResult(data) {
  if (!data.image_url || !data.video_url || !data.download_url) {
    throw new Error("实况文件不完整，请重新生成。");
  }
  result = data;
  el["preview-status"].textContent = "已生成";
  el["result-detail"].textContent = `${data.duration.toFixed(1)} 秒 · ${data.width} × ${data.height} · 下载链接有效期 30 分钟`;
  showResultVideo();
  el.download.href = data.download_url;
  el.download.hidden = false;
  el["result-actions"].hidden = false;
}

function updateCoverLimit() {
  el.cover.max = el.duration.value || "3";
}

function updateProgress(message, value) {
  el["progress-area"].hidden = false;
  el["progress-label"].textContent = message;
  if (value === undefined) {
    el.progress.removeAttribute("value");
  } else {
    el.progress.value = value;
  }
}

function responseError(status, data, htmlResponse) {
  if (typeof data?.error === "string") return data.error;
  if (typeof data?.detail === "string") return data.detail;
  if (Array.isArray(data?.detail)) {
    const detail = data.detail.map(item => item.msg).filter(Boolean).join("；");
    if (detail) return `请检查上传文件和片段设置（${detail}）。`;
  }
  if (status === 401 || status === 403 || (htmlResponse && status >= 200 && status < 300)) {
    return "请刷新本页，确认已登录打开此预览的账号，然后重新选择文件。";
  }
  if (status === 413) return "上传文件过大，请缩小文件后再试。";
  if (status === 404 || status === 410) return "转换任务或服务已失效，请刷新页面后重新生成。";
  if (status === 429) return "当前转换任务较多，请稍后再提交。";
  if ([502, 503, 504].includes(status)) return `转换服务暂时无法连接（HTTP ${status}），请确认云端服务仍在运行。`;
  if (status >= 500) return `云端处理出错（HTTP ${status}），可以用「试用示例」检查服务状态。`;
  return `服务返回了无法处理的响应（HTTP ${status}）。请检查素材与片段设置。`;
}

async function waitForResult(statusUrl) {
  const deadline = Date.now() + 5 * 60 * 1000;
  let interrupted = 0;
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, interrupted ? 2000 : 800));
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12000);
    let response;
    let data;
    try {
      response = await fetch(statusUrl, { cache: "no-store", signal: controller.signal });
      if (response.headers.get("content-type")?.includes("application/json")) {
        data = await response.json();
      }
    } catch {
      if (++interrupted > 4) throw new Error("无法获取生成结果，请检查网络并确认云端服务仍在运行。");
      continue;
    } finally {
      clearTimeout(timeout);
    }
    if (!data && [502, 503, 504].includes(response.status) && ++interrupted <= 4) continue;
    if (!response.ok || !data) {
      throw new Error(responseError(response.status, data, response.headers.get("content-type")?.includes("text/html")));
    }
    interrupted = 0;
    if (response.status !== 202) return data;
  }
  throw new Error("等待生成结果超时，请缩小素材或缩短选取的片段后重试。");
}

function sendConversion(form) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/convert");
    request.setRequestHeader("Prefer", "respond-async");
    request.responseType = "json";
    request.timeout = 240000;
    request.upload.addEventListener("progress", event => {
      if (event.lengthComputable && event.loaded < event.total) {
        const percentage = Math.floor(event.loaded / event.total * 100);
        updateProgress(`正在上传 · ${percentage}%`, percentage);
      }
    });
    request.upload.addEventListener("load", () => updateProgress("正在合成照片与动态片段…"));
    request.addEventListener("load", () => {
      if (request.status === 202 && request.response?.status_url) {
        resolve(waitForResult(request.response.status_url));
        return;
      }
      if (request.status === 200 && request.response) {
        resolve(request.response);
        return;
      }
      reject(new Error(responseError(request.status, request.response,
        request.getResponseHeader("content-type")?.includes("text/html"))));
    });
    request.addEventListener("timeout", () => reject(new Error("这次处理时间较长，请尝试更短的视频或更小的文件。")));
    request.addEventListener("error", () => reject(new Error("与转换服务的连接中断，请重试。")));
    request.send(form);
  });
}

el["editor-form"].addEventListener("submit", async event => {
  event.preventDefault();
  if (!source || converting) return;
  converting = true;
  setError();
  setFormState();
  if (result) displaySource();
  updateProgress("正在上传素材…", 0);
  const form = new FormData();
  form.set("file", source.file);
  form.set("duration", el.duration.value);
  form.set("start", el.start.value || "0");
  if (el.cover.value !== "") {
    form.set("cover", el.cover.value);
  }
  if (source.kind === "video" && !el["keep-audio"].checked) {
    form.set("mute", "1");
  }

  try {
    setResult(await sendConversion(form));
    if (matchMedia("(max-width: 760px)").matches) {
      el["result-title"].scrollIntoView({ block: "start" });
    }
  } catch (error) {
    setError(error.message);
  } finally {
    converting = false;
    setFormState();
    el["progress-area"].hidden = true;
  }
});

el["source-file"].addEventListener("change", event => {
  if (event.target.files.length) setSource(event.target.files[0]);
});
el["remove-file"].addEventListener("click", () => setSource(null));

el["drop-zone"].addEventListener("dragenter", event => {
  event.preventDefault();
  if (converting || loadingSample) return;
  dragDepth += 1;
  el["drop-zone"].classList.add("dragging");
});
el["drop-zone"].addEventListener("dragover", event => {
  event.preventDefault();
  event.dataTransfer.dropEffect = converting || loadingSample ? "none" : "copy";
});
el["drop-zone"].addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) el["drop-zone"].classList.remove("dragging");
});
el["drop-zone"].addEventListener("drop", event => {
  event.preventDefault();
  dragDepth = 0;
  el["drop-zone"].classList.remove("dragging");
  if (converting || loadingSample) return;
  if (event.dataTransfer.files.length !== 1) {
    setError("请一次拖入一个文件。");
    return;
  }
  setSource(event.dataTransfer.files[0]);
});

el["sample-button"].addEventListener("click", async () => {
  if (loadingSample || converting) return;
  loadingSample = true;
  setFormState();
  setError();
  try {
    const response = await fetch(demoUrl);
    if (!response.ok) throw new Error("示例暂时无法加载，请试试上传自己的素材。");
    const sample = await response.blob();
    setSource(new File([sample], "花朵绽放.gif", { type: "image/gif" }));
  } catch (error) {
    setError(error.message);
  } finally {
    loadingSample = false;
    setFormState();
  }
});

function refreshPreviewOptions() {
  updateCoverLimit();
  if (!source || converting) return;
  if (result) {
    displaySource();
    setNotice("设置已更改，请重新生成实况照片。");

  }
}

for (const field of [el.duration, el.start, el.cover]) {
  field.addEventListener("input", refreshPreviewOptions);
}
el["keep-audio"].addEventListener("change", refreshPreviewOptions);

el["play-result"].addEventListener("click", () => {
  const image = el["preview-image"];
  if (stageMode === "source-gif") {
    URL.revokeObjectURL(sourceUrl);
    sourceUrl = URL.createObjectURL(source.file);
    image.src = sourceUrl;
  } else if (stageMode === "result-gif") {
    const versionedGif = new URL(result.motion_preview_url, location.href);
    versionedGif.searchParams.set("play", Date.now());
    image.src = versionedGif.href;
  }
});

el["motion-preview-switch"].addEventListener("click", () => {
  if (!result) return;
  if (stageMode === "result-video") {
    showResultGif();
  } else {
    showResultVideo();
  }
});

const image = el["preview-image"];
image.addEventListener("load", () => {
  if (el["photo-frame"].hidden) return;
  if (stageMode === "source-gif") {
    setPreviewActions({ play: "重播 GIF" });
  } else if (stageMode === "result-gif") {
    setNotice("当前播放静音动图预览。");
    setPreviewActions({ play: "重播动图", toggle: "返回视频预览" });
  }
});

image.addEventListener("error", () => {
  if (el["photo-frame"].hidden || !image.hasAttribute("src")) return;
  if (stageMode === "result-gif") {
    showResultCover();
    return;
  }
  el["photo-frame"].hidden = true;
  setPreviewActions({ toggle: result ? "重试视频预览" : "" });
  showPlaceholder(result ? "成片预览暂不可用" : "当前浏览器无法显示这份素材", Boolean(source && !result));
  if (source && !result) setNotice("转换完成后，可播放生成的实况成片。");
});

const video = el["preview-video"];
video.addEventListener("error", () => {
  if (video.hidden || !video.hasAttribute("src")) return;
  if (stageMode === "result-video") {
    showResultGif();
  } else {
    video.hidden = true;
    showPlaceholder("当前浏览器无法播放原视频", true);
    setNotice("转换完成后，可播放生成的实况成片。");
  }
});

for (const event of ["loadedmetadata", "canplay", "playing", "timeupdate"]) {
  video.addEventListener(event, stopVideoWatch);
}
for (const event of ["waiting", "stalled"]) {
  video.addEventListener(event, watchResultVideo);
}

if (image.complete && image.getAttribute("src") && !image.naturalWidth) {
  showPlaceholder("示例动图暂不可用");
}
