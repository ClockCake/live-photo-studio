"use strict";

const maxFileBytes = 100 * 1024 * 1024;
const photoByteLimit = 50_000_000;
const wanPhotoByteLimit = 20_000_000;
const demoUrl = "/demo.gif";
const el = Object.fromEntries([
  "editor-form", "source-file", "drop-zone", "sample-button",
  "selected-file", "file-type", "file-name", "file-detail", "remove-file",
  "duration", "start", "start-setting", "cover", "cover-hint", "photo-settings", "photo-mode", "photo-limits",
  "provider-disclosure", "generation-estimate", "video-pricing", "motion-prompt", "editor-note", "bailian-key-settings", "bailian-key",
  "cover-setting", "audio-setting", "keep-audio", "convert-button", "error",
  "progress", "progress-area", "progress-label", "preview-image",
  "clip-editor", "clip-start", "clip-range-label", "clip-source-length", "clip-play", "clip-loop-note", "clip-edit-again",
  "preview-video", "stage-placeholder", "placeholder-text", "stage-caption", "result-title",
  "stage", "photo-frame", "preview-status", "preview-actions", "play-result", "play-label", "preview-convert",
  "motion-preview-switch", "preview-notice", "result-detail", "result-actions", "download", "download-animation", "download-video"
].map(id => [id, document.getElementById(id)]));

let source = null;
let sourceUrl = null;
let result = null;
let pendingStatusUrl = null;
let converting = false;
let loadingSample = false;
let dragDepth = 0;
let stageMode = "demo";
let videoWatch = null;
const video = el["preview-video"];
let clipPlayback = null;
let clipFrame = 0;

function sourceKind(file) {
  if (file.type === "image/gif" || /\.gif$/i.test(file.name)) return "gif";
  if (file.type.startsWith("video/") || /\.(mp4|mov|m4v|webm|mkv|avi|mpeg|mpg|3gp)$/i.test(file.name)) return "video";
  if (/^image\/(jpeg|png|webp)$/i.test(file.type) || /\.(jpe?g|png|webp)$/i.test(file.name)) return "photo";
  return null;
}

function setError(message = "") {
  el.error.textContent = message;
  el.error.hidden = !message;
}

function photoLimitError() {
  if (source?.kind !== "photo" || el["photo-mode"].value !== "video") return "";
  if (source.file.size > wanPhotoByteLimit) return "百炼万相最多支持 20 MB。可换一张照片，或选择动态 GIF。";
  const { width, height } = source;
  if (width && height && (width > height * 8 || height > width * 8)) {
    return `照片为 ${width} × ${height} 像素。百炼万相要求宽高比在 1:8 至 8:1 之间，可裁剪照片或选择动态 GIF。`;
  }
  return "";
}

function updatePhotoOptions(videoMode, limitError) {
  el["photo-limits"].textContent = limitError || (videoMode
    ? "最多 20 MB，宽高比 1:8 至 8:1。提交给万相的图片会等比适配到每边 240–8000 像素。"
    : "照片须小于 50 MB。");
  el["photo-limits"].classList.toggle("invalid", Boolean(limitError));
  el["provider-disclosure"].textContent = videoMode
    ? "照片和动作描述将发送至阿里云百炼，使用万相 1080P 档生成视频。成片尺寸和构图以模型输出为准。"
    : "照片和动作描述将发送给 OpenAI，生成的 GIF 可能改变尺寸和色彩。费用计入本站配置的 OpenAI API 账户。";
  const duration = el.duration.valueAsNumber;
  const seconds = Math.ceil(duration);
  const estimate = Number.isFinite(duration) && duration >= 2 && duration <= 3
    ? `北京区单价 1 元/秒，预计 ${seconds} 元，按成功生成的 ${seconds} 秒计费。${duration < seconds ? `实况截取前 ${duration} 秒。` : ""}`
    : "北京区成功生成后按 1 元/秒计费。";
  el["generation-estimate"].textContent = videoMode ? estimate : "";
  el["video-pricing"].hidden = !videoMode;
}

function setFormState() {
  const locked = converting || loadingSample;
  const photo = source?.kind === "photo";
  const videoMode = el["photo-mode"].value === "video";
  const limitError = photoLimitError();
  el["convert-button"].disabled = locked || !source || Boolean(limitError);
  el["preview-convert"].disabled = locked || !source;
  el["sample-button"].disabled = locked;
  el["remove-file"].disabled = locked;
  el["source-file"].disabled = locked;
  el.duration.disabled = el.cover.disabled = locked;
  el.start.disabled = locked || photo;
  el["keep-audio"].disabled = locked || source?.kind !== "video";
  el["motion-prompt"].disabled = locked || !photo;
  el["photo-mode"].disabled = locked || !photo;
  const showBailianKey = !source || (photo && videoMode);
  el["bailian-key-settings"].hidden = !showBailianKey;
  el["bailian-key"].disabled = locked || !showBailianKey || Boolean(pendingStatusUrl);
  el["clip-edit-again"].disabled = locked;
  updateClipEditor();
  if (photo) updatePhotoOptions(videoMode, limitError);
  const submit = el["convert-button"];
  let action = "生成实况照片";
  if (photo) action = videoMode ? "同意使用百炼付费生成 MP4 和实况照片" : "同意使用 OpenAI 付费生成 GIF 和实况照片";
  if (pendingStatusUrl) action = "继续查看此任务";
  submit.lastElementChild.textContent = converting ? "正在生成…" : action;
  if (photo) submit.setAttribute("aria-describedby", "photo-disclosure");
  else submit.removeAttribute("aria-describedby");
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
  stopClipPlayback();
  el["clip-editor"].hidden = true;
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
  video.muted = mode === "source-video" && !el["keep-audio"].checked;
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
  el["clip-edit-again"].hidden = true;
  el["result-actions"].hidden = true;
  el.download.hidden = true;
  el.download.removeAttribute("href");
  el["download-animation"].hidden = true;
  el["download-animation"].removeAttribute("href");
  el["download-video"].hidden = true;
  el["download-video"].removeAttribute("href");
}

function displaySource() {
  clearResult();
  if (!source) {
    setDemo();
    return;
  }
  if (source.kind === "video") {
    el["preview-status"].textContent = "原始视频";
    el["result-detail"].textContent = "拖动预览下方的时间轴，选取要制作成实况照片的片段。";
    showVideo(sourceUrl, "source-video");
  } else if (source.kind === "photo") {
    el["preview-status"].textContent = "原始照片";
    const format = el["photo-mode"].value === "video" ? "完整 MP4" : "生成的 GIF";
    el["result-detail"].textContent = `生成后可下载${format} 和实况 ZIP。`;
    showPhoto(sourceUrl, "source-photo", "选择的原始照片");
  } else {
    el["preview-status"].textContent = "原始 GIF";
    el["result-detail"].textContent = "生成后可预览所选片段。";
    showPhoto(sourceUrl, "source-gif", "选中的原始 GIF");
  }
}

function showResultVideo() {
  const url = result.preview_url || result.video_url;
  showVideo(url, "result-video", result.image_url);
  if (result.motion_preview_url) setPreviewActions({ toggle: "查看静音 GIF 预览" });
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
  if (source || kind !== "photo" || el["photo-mode"].value !== "video") el["bailian-key"].value = "";
  if (file && !kind) {
    setSource(null);
    setError("请选择 JPG、PNG、静态 WebP、动态 GIF 或视频。");
    return;
  }
  if (kind === "photo" && file.size >= photoByteLimit) {
    setSource(null);
    setError("静态照片须小于 50 MB，请选择更小的照片。");
    return;
  }
  if (file && (!file.size || file.size > maxFileBytes)) {
    setSource(null);
    setError(file.size ? "文件超过 100 MB，请选择更小的素材。" : "这个文件没有内容，请重新选择。");
    return;
  }
  if (sourceUrl) URL.revokeObjectURL(sourceUrl);
  pendingStatusUrl = null;
  source = file ? { file, kind } : null;
  if (!source) el["photo-mode"].value = "video";
  sourceUrl = file ? URL.createObjectURL(file) : null;
  setError();
  el["selected-file"].hidden = !source;
  el["cover-setting"].hidden = !source;
  el["cover-hint"].textContent = kind === "photo" ? "留空使用上传的原图" : "从片段起点算起";
  el.cover.placeholder = kind === "photo" ? "填秒数可改用动画中的一帧" : "自动选取片段中间";
  el["start-setting"].hidden = kind === "photo";
  el["audio-setting"].hidden = kind !== "video";
  el["photo-settings"].hidden = kind !== "photo";
  el["editor-note"].hidden = kind === "photo";
  el["motion-prompt"].value = "";
  el["keep-audio"].checked = true;
  el.start.value = "0";
  el.start.removeAttribute("max");
  el.cover.value = "";
  if (source) {
    const label = { gif: "GIF", video: "视频", photo: "照片" }[source.kind];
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
  const dimensions = data.cover_from_original && data.cover_width && data.cover_height
    ? `原图封面 ${data.cover_width} × ${data.cover_height} 像素 · 动画 ${data.width} × ${data.height} 像素`
    : `成品 ${data.width} × ${data.height} 像素`;
  el["result-detail"].textContent = `${dimensions} · ${data.duration.toFixed(1)} 秒 · 下载链接有效期 30 分钟`;
  showResultVideo();
  el.download.href = data.download_url;
  el.download.hidden = false;
  if (data.animation_url) {
    el["download-animation"].href = data.animation_url;
    el["download-animation"].hidden = false;
  }
  if (data.generated_video_url) {
    el["download-video"].href = data.generated_video_url;
    el["download-video"].hidden = false;
  }
  el["result-actions"].hidden = false;
  el["clip-edit-again"].hidden = source?.kind !== "video" || !source.duration;
}

function clipTime(seconds) {
  const tenths = Math.round(seconds * 10);
  const minutes = Math.floor(tenths / 600);
  return `${minutes}:${String(Math.floor(tenths / 10) % 60).padStart(2, "0")}.${tenths % 10}`;
}

function updateClipEditor() {
  const panel = el["clip-editor"];
  const total = source?.duration;
  panel.hidden = !(stageMode === "source-video" && total > 0 && !video.hidden && video.currentSrc === sourceUrl);
  if (panel.hidden) return;

  const duration = el.duration.valueAsNumber;
  const start = el.start.valueAsNumber;
  const valid = el.start.validity.valid && el.duration.validity.valid;
  const from = Number.isFinite(start) ? Math.min(total, Math.max(0, start)) : 0;
  const end = Math.min(total, from + (Number.isFinite(duration) ? Math.max(0, duration) : 0));
  // 拖到最右端默认截取完整片段。手动指定片尾起点时仍支持循环补足。
  const lastFullStart = Math.max(0, Math.floor((total - duration) * 10 + 1e-6) / 10);
  const slider = el["clip-start"];
  const latest = Number(el.start.max);
  const max = from > lastFullStart || !Number.isFinite(lastFullStart) ? latest : Math.min(lastFullStart, latest);
  slider.max = String(max);
  slider.value = String(from);
  slider.disabled = converting || loadingSample || max === 0;
  el["clip-play"].disabled = converting || loadingSample || !valid;
  const label = valid ? `${clipTime(from)} – ${clipTime(end)}` : "请检查起点和实况时长";
  el["clip-range-label"].textContent = label;
  slider.setAttribute("aria-valuetext", label);
  el["clip-source-length"].textContent = `原片 ${clipTime(total)}`;
  panel.style.setProperty("--clip-left", `${from / total * 100}%`);
  panel.style.setProperty("--clip-width", `${(end - from) / total * 100}%`);
  panel.style.setProperty("--clip-travel", `${max / total * 100}%`);
  const note = el["clip-loop-note"];
  note.hidden = !valid || from + duration <= total + 0.001;
  if (!note.hidden) note.textContent = `所选素材不足 ${duration} 秒，将循环播放至 ${duration} 秒。`;
}

function stopClipPlayback() {
  if (!clipPlayback) return;
  clipPlayback = null;
  cancelAnimationFrame(clipFrame);
  video.pause();
  el["clip-play"].textContent = "播放片段";
  el["clip-play"].setAttribute("aria-pressed", "false");
}

function playClipPass(clip) {
  const available = source.duration - clip.start;
  const length = Math.min(available, clip.remaining);
  clip.end = clip.start + length;
  clip.remaining -= length;
  video.currentTime = clip.start;
  video.play().catch(() => {
    if (clipPlayback !== clip) return;
    stopClipPlayback();
    setNotice("当前浏览器无法播放所选片段，仍可按起始时间生成。");
  });
}

function checkClipEnd() {
  const clip = clipPlayback;
  if (!clip || video.seeking) return;
  if (!video.ended && video.currentTime < clip.end) return;
  if (clip.remaining > 0.001) {
    playClipPass(clip);
  } else {
    stopClipPlayback();
    // 结束时间不包含在选区内，停在边界之前，避免预览定格到下一个镜头。
    video.currentTime = Math.max(clip.start, clip.end - 0.001);
  }
}

function watchClipFrame() {
  checkClipEnd();
  if (clipPlayback) clipFrame = requestAnimationFrame(watchClipFrame);
}

el["clip-play"].addEventListener("click", () => {
  if (clipPlayback) {
    stopClipPlayback();
    return;
  }
  if (el["clip-editor"].hidden || !el.start.validity.valid || !el.duration.validity.valid) return;
  clipPlayback = { start: el.start.valueAsNumber, remaining: el.duration.valueAsNumber };
  el["clip-play"].textContent = "暂停片段";
  el["clip-play"].setAttribute("aria-pressed", "true");
  playClipPass(clipPlayback);
  clipFrame = requestAnimationFrame(watchClipFrame);
});

el["clip-start"].addEventListener("input", () => {
  el.start.value = el["clip-start"].value;
  el.start.dispatchEvent(new Event("input", { bubbles: true }));
});
el["clip-edit-again"].addEventListener("click", () => {
  displaySource();
  setFormState();
});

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
  const deadline = Date.now() + 6 * 60 * 1000;
  let interrupted = 0;
  let interval = 800;
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, interrupted ? 2000 : interval));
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
      if (data) pendingStatusUrl = null;
      throw new Error(responseError(response.status, data, response.headers.get("content-type")?.includes("text/html")));
    }
    interrupted = 0;
    if (response.status !== 202) {
      pendingStatusUrl = null;
      return data;
    }
    interval = Math.min(interval + 500, 4000);
  }
  throw new Error("等待生成结果超时。可点击「继续查看此任务」查询进度。");
}

function sendConversion(form) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/convert");
    request.setRequestHeader("Prefer", "respond-async");
    request.responseType = "json";
    request.timeout = 360000;
    request.upload.addEventListener("progress", event => {
      if (event.lengthComputable && event.loaded < event.total) {
        const percentage = Math.floor(event.loaded / event.total * 100);
        updateProgress(`正在上传 · ${percentage}%`, percentage);
      }
    });
    request.upload.addEventListener("load", () => {
      const service = el["photo-mode"].value === "video" ? "百炼万相正在生成视频" : "OpenAI 正在生成 GIF";
      updateProgress(source.kind === "photo" ? `${service}，可能需要几分钟…` : "正在合成照片与动态片段…");
    });
    request.addEventListener("load", () => {
      if (request.status === 202 && request.response?.status_url) {
        pendingStatusUrl = request.response.status_url;
        resolve(waitForResult(pendingStatusUrl));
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
    const key = el["bailian-key"];
    if (source.kind === "photo" && el["photo-mode"].value === "video" && key.value.trim()) {
      form.set("animate", "video-personal");
      form.set("bailian_key", key.value.trim());
      request.addEventListener("loadend", () => form.delete("bailian_key"), { once: true });
    }
    try {
      request.send(form);
    } finally {
      key.value = "";
    }
  });
}

el["editor-form"].addEventListener("submit", async event => {
  event.preventDefault();
  if (!source || converting || loadingSample || photoLimitError()) return;
  if (stageMode === "source-video") {
    stopClipPlayback();
    video.pause();
  }
  converting = true;
  setError();
  setFormState();
  if (result) displaySource();
  if (pendingStatusUrl) updateProgress("正在查询已有任务…");
  else updateProgress("正在上传素材…", 0);
  const form = new FormData();
  form.set("file", source.file);
  form.set("duration", el.duration.value);
  if (source.kind === "photo") {
    form.set("animate", el["photo-mode"].value);
    const prompt = el["motion-prompt"].value.trim();
    if (prompt) form.set("motion_prompt", prompt);
  } else {
    form.set("start", el.start.value || "0");
  }
  if (el.cover.value !== "") {
    form.set("cover", el.cover.value);
  }
  if (source.kind === "video" && !el["keep-audio"].checked) {
    form.set("mute", "1");
  }

  try {
    setResult(await (pendingStatusUrl ? waitForResult(pendingStatusUrl) : sendConversion(form)));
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

function refreshPreviewOptions(event) {
  updateCoverLimit();
  if (!source || converting) return;
  pendingStatusUrl = null;
  stopClipPlayback();
  setFormState();
  if (result) {
    displaySource();
    setNotice("设置已更改，请重新生成实况照片。");
  } else if (stageMode === "source-video" && video.readyState >= 1) {
    video.muted = !el["keep-audio"].checked;
    if ((event.target === el.start || event.target === el.duration) && el.start.validity.valid) {
      video.pause();
      video.currentTime = el.start.valueAsNumber;
    }
  }
}

el["photo-mode"].addEventListener("change", () => {
  el["bailian-key"].value = "";
  pendingStatusUrl = null;
  setError();
  displaySource();
  setFormState();
});
window.addEventListener("pagehide", () => { el["bailian-key"].value = ""; });
for (const field of [el.duration, el.start, el.cover, el["motion-prompt"]]) {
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
  if (stageMode === "source-photo" && source && image.src === sourceUrl) {
    source.width = image.naturalWidth;
    source.height = image.naturalHeight;
    el["file-detail"].textContent = `${readableSize(source.file.size)} · ${source.width} × ${source.height} 像素`;
    setFormState();
  } else if (stageMode === "source-gif") {
    setPreviewActions({ play: "重播 GIF" });
  } else if (stageMode === "result-gif") {
    setNotice(`静音 GIF 预览 · ${image.naturalWidth} × ${image.naturalHeight} 像素`);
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
  showPlaceholder(result ? "成片预览暂不可用" : "当前浏览器无法显示这份素材", Boolean(source && !result && source.kind !== "photo"));
  if (source && !result) setNotice("转换完成后，可播放生成的实况成片。");
});

function loadClipTimeline() {
  if (stageMode !== "source-video" || video.currentSrc !== sourceUrl || !source || video.hidden) return;
  if (!Number.isFinite(video.duration) || video.duration <= 0) {
    delete source.duration;
    el.start.removeAttribute("max");
    updateClipEditor();
    el["result-detail"].textContent = "读取原片时长后可拖动时间轴，也可在素材设置中输入起始时间。";
    return;
  }
  source.duration = video.duration;
  el.start.max = String(Math.min(86400, Math.max(0, (Math.ceil(video.duration * 10 - 1e-6) - 1) / 10)));
  el["result-detail"].textContent = "拖动时间轴选取片段，可在素材设置中微调起点和时长。";
  updateClipEditor();
}
video.addEventListener("durationchange", loadClipTimeline);
video.addEventListener("loadedmetadata", () => {
  loadClipTimeline();
  if (!el["clip-editor"].hidden && el.start.validity.valid) video.currentTime = el.start.valueAsNumber;
});
video.addEventListener("pause", () => {
  if (video.paused && !video.ended) stopClipPlayback();
});
video.addEventListener("seeking", () => {
  if (clipPlayback && (video.currentTime < clipPlayback.start - 0.001 || video.currentTime > clipPlayback.end + 0.001)) {
    stopClipPlayback();
  }
});
video.addEventListener("timeupdate", checkClipEnd);
video.addEventListener("ended", checkClipEnd);
video.addEventListener("error", () => {
  if (video.hidden || !video.hasAttribute("src")) return;
  if (stageMode === "result-video") {
    showResultGif();
  } else {
    stopClipPlayback();
    video.hidden = true;
    el["clip-editor"].hidden = true;
    el["result-detail"].textContent = "可在素材设置中输入起始时间和实况时长。";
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
