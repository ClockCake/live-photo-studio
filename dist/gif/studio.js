"use strict";

const el = Object.fromEntries([
  "gif-form", "settings", "image-picker", "source-file", "picker-label", "prompt",
  "openai-key", "error", "progress", "generate", "resume", "stage", "preview",
  "placeholder", "preview-status", "result-actions", "download", "download-label", "bundle", "result-title",
  "item", "item-picker", "telegram-panel", "telegram-form", "pack-fields", "bot-token",
  "owner-id", "pack-title", "pack-status", "install-pack"
].map(id => [id, document.getElementById(id)]));
const form = el["gif-form"];
const fileInput = el["source-file"];
const keyInput = el["openai-key"];
let sourceUrl = "";
let busy = false;
let statusUrl = "";
let batch = null;
let creatingPack = false;

function showMessage(element, text) {
  element.textContent = text;
  element.hidden = !text;
}

function showPreview(kind, url, label, description) {
  el.stage.dataset.view = kind;
  el["preview-status"].textContent = label;
  el.placeholder.hidden = true;
  el.preview.alt = description;
  el.preview.src = url;
  el["result-actions"].hidden = kind !== "result";
}

function updateSource() {
  clearBatch();
  const imageMode = form.elements.mode.value === "image";
  el["image-picker"].hidden = !imageMode;
  fileInput.disabled = !imageMode;
  fileInput.required = imageMode;
  el.prompt.placeholder = imageMode
    ? "例如，保持镜头固定，让照片中的花瓣随风轻轻摆动。"
    : "例如，一只橘猫坐在窗台上，慢慢眨眼，尾巴轻轻摇摆。";
  if (sourceUrl) URL.revokeObjectURL(sourceUrl);
  sourceUrl = "";
  const file = imageMode && fileInput.files[0];
  let message = "";
  if (file) {
    if (!file.size || file.size >= 50_000_000) message = "请选择非空且小于 50 MB 的参考图。";
    else if (!(file.type ? /^image\/(jpeg|png|webp)$/i.test(file.type) : /\.(jpe?g|png|webp)$/i.test(file.name))) {
      message = "请选择静态 JPG、PNG 或 WebP 图片。";
    }
  }
  fileInput.setCustomValidity(message);
  showMessage(el.error, message);
  el["picker-label"].textContent = file ? file.name + " · 更换" : "选择参考图";
  if (file && !message) {
    sourceUrl = URL.createObjectURL(file);
    showPreview("source", sourceUrl, "参考图", "本次动画的参考图");
  } else {
    showPreview("demo", "/demo.gif", "示例", "花朵绽放的示例动图");
  }
}

function updateControls() {
  el.settings.disabled = busy || Boolean(statusUrl) || creatingPack;
  el.generate.disabled = busy || creatingPack;
  el["pack-fields"].disabled = busy || Boolean(statusUrl) || creatingPack;
  el.generate.hidden = Boolean(statusUrl) && !busy;
  el.generate.textContent = busy ? "生成中…" : `生成 ${form.elements.count.value} 张 GIF`;
  el.resume.hidden = busy || !statusUrl;
}

function clearBatch() {
  batch = null;
  el["telegram-form"].reset();
  el["telegram-form"].hidden = false;
  el["bot-token"].setCustomValidity("");
  el["pack-title"].setCustomValidity("");
  el["telegram-panel"].open = false;
  el["install-pack"].hidden = true;
  el["install-pack"].removeAttribute("href");
  showMessage(el["pack-status"], "");
}

function showItem() {
  const index = el.item.selectedIndex;
  const item = batch.items[index];
  el.download.href = item.download_url;
  el.download.download = item.filename || "Animation.gif";
  const label = batch.items.length === 1 ? "已生成" : `第 ${index + 1} 张 · 共 ${batch.items.length} 张`;
  showPreview("result", item.preview_url, label, `生成的第 ${index + 1} 张动态 GIF`);
}

function showResult(data) {
  const items = data?.items || [data];
  if (!items.length || !items.every(item => item?.preview_url && item.download_url)) {
    throw new Error("未收到完整的 GIF 下载链接。");
  }
  clearBatch();
  batch = { id: data.id, items };
  el.item.replaceChildren(...items.map((_, index) => new Option(`第 ${index + 1} 张`, String(index))));
  el["item-picker"].hidden = items.length < 2;
  el["download-label"].textContent = items.length === 1 ? "下载 GIF" : "下载当前 GIF";
  el.bundle.textContent = items.length === 1 ? "下载 ZIP" : "下载全部 ZIP";
  el.bundle.hidden = !data.bundle_url;
  if (data.bundle_url) el.bundle.href = data.bundle_url;
  else el.bundle.removeAttribute("href");
  el["telegram-panel"].hidden = !batch.id;
  showItem();
  if (matchMedia("(max-width: 760px)").matches) el["result-title"].scrollIntoView({ block: "start" });
}

el.item.addEventListener("change", showItem);

el["telegram-form"].addEventListener("submit", async event => {
  event.preventDefault();
  if (!batch?.id || creatingPack || busy || statusUrl || !el["install-pack"].hidden) return;
  const token = el["bot-token"];
  const title = el["pack-title"];
  token.setCustomValidity(token.value.trim() ? "" : "请填写 Telegram Bot Token。");
  title.setCustomValidity(title.value.trim() ? "" : "请填写贴纸包名称。");
  if (!event.currentTarget.reportValidity()) return;
  creatingPack = true;
  const payload = JSON.stringify({ bot_token: token.value.trim(), user_id: el["owner-id"].value, title: title.value.trim() });
  token.value = "";
  updateControls();
  showMessage(el["pack-status"], "正在把动图制作成 Telegram 贴纸包…");
  try {
    const response = await fetch(`/api/jobs/${encodeURIComponent(batch.id)}/telegram-stickers`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: payload
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new Error(data?.error || "未能确认建包结果，请重新填写 Token 后重试。");
    if (!/^https:\/\/t\.me\/addstickers\/[A-Za-z0-9_]+$/.test(data?.install_url)) {
      throw new Error("未收到有效的贴纸包安装链接，请重新填写 Token 后重试。");
    }
    el["install-pack"].href = data.install_url;
    el["install-pack"].hidden = false;
    el["telegram-form"].hidden = true;
    showMessage(el["pack-status"], "贴纸包已创建，点击下方链接，在 Telegram 中完成安装。");
    el["install-pack"].focus();
  } catch (error) {
    showMessage(el["pack-status"], error instanceof TypeError ? "连接中断，请重新填写 Token 后重试。" : error.message);
  } finally {
    creatingPack = false;
    updateControls();
  }
});
el["telegram-form"].addEventListener("input", event => event.target.setCustomValidity(""));

async function queryResult() {
  updateControls();
  showMessage(el.progress, "OpenAI 正在生成 GIF，可能需要几分钟…");
  const deadline = Date.now() + 6 * 60_000;
  let interruptions = 0;
  while (Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 2000));
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 12_000);
    let response;
    let data;
    try {
      response = await fetch(statusUrl, { cache: "no-store", signal: controller.signal });
      if (response.headers.get("content-type")?.includes("application/json")) data = await response.json();
    } catch {
      // 网络恢复后只查询原任务，避免重复产生费用。
    } finally {
      clearTimeout(timer);
    }
    if (!data && response?.status === 404) {
      statusUrl = "";
      throw new Error("任务链接已过期，请重新生成。");
    }
    if (!data) {
      if (++interruptions > 3) throw new Error("查询进度时连接中断，可继续查询此任务。");
      continue;
    }
    interruptions = 0;
    if (response.status === 202) continue;
    statusUrl = "";
    if (!response.ok) throw new Error(data.error || "生成失败，请稍后再试。");
    return data;
  }
  throw new Error("仍在等待生成结果，可继续查询此任务。");
}

async function submitGif() {
  const body = new FormData(form);
  body.set("prompt", el.prompt.value.trim());
  body.set("openai_key", keyInput.value.trim());
  keyInput.value = "";
  const request = fetch("/api/gifs", { method: "POST", headers: { Prefer: "respond-async" }, body });
  body.delete("openai_key");
  const response = await request;
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new Error(data?.error || "服务暂时无法接受生成请求。");
  if (response.status !== 202) return data;
  if (!data?.status_url) throw new Error("服务已受理生成请求，但未返回任务链接。");
  statusUrl = data.status_url;
  return queryResult();
}

async function run(resume) {
  if (busy) return;
  busy = true;
  showMessage(el.error, "");
  showMessage(el.progress, resume ? "正在查询已有任务…" : "正在提交生成请求…");
  try {
    // 先读取表单，再锁定控件。禁用的控件不会包含在 FormData 中。
    const pending = resume ? queryResult() : submitGif();
    updateControls();
    showResult(await pending);
  } catch (error) {
    showMessage(el.error, error instanceof TypeError ? "网络连接中断，未能确认提交结果。" : error.message);
  } finally {
    busy = false;
    showMessage(el.progress, "");
    updateControls();
  }
}

form.addEventListener("submit", event => {
  event.preventDefault();
  if (busy || statusUrl || creatingPack) return;
  el.prompt.setCustomValidity(el.prompt.value.trim() ? "" : "请填写动画提示词。");
  keyInput.setCustomValidity(/^[\x21-\x7e]+$/.test(keyInput.value.trim()) ? "" : "请填写有效的 OpenAI API Key。");
  if (form.reportValidity()) run(false);
});
form.addEventListener("input", event => {
  if (event.target === el.prompt || event.target === keyInput) event.target.setCustomValidity("");
});
form.addEventListener("change", event => {
  if (event.target.name === "mode" || event.target === fileInput) updateSource();
  if (event.target.name === "count") updateControls();
});
el.resume.addEventListener("click", () => { if (statusUrl) run(true); });
el.preview.addEventListener("error", () => {
  const text = el.stage.dataset.view === "result" ? "暂时无法预览，可下载后查看。" : "此图片暂时无法预览";
  showMessage(el.placeholder, text);
});
window.addEventListener("pagehide", () => {
  keyInput.value = "";
  el["bot-token"].value = "";
});
updateSource();
updateControls();
