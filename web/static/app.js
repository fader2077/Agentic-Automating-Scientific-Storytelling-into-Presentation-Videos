const settingsForm = document.getElementById("settings-form");
const taskForm = document.getElementById("task-form");
const settingsStatus = document.getElementById("settings-status");
const gpuStatus = document.getElementById("gpu-status");
const uploadStatus = document.getElementById("upload-status");
const taskMeta = document.getElementById("task-meta");
const taskStatusPill = document.getElementById("task-status-pill");
const progressFill = document.getElementById("progress-fill");
const stepsRoot = document.getElementById("steps");
const taskLog = document.getElementById("task-log");
const sampleVideo = document.getElementById("sample-video");
const artifactLinks = document.getElementById("artifact-links");
const testOllamaButton = document.getElementById("test-ollama");
const toolCatalogRoot = document.getElementById("tool-catalog");
const ocrSummary = document.getElementById("ocr-summary");
const ocrAssetsRoot = document.getElementById("ocr-assets");
const queueSummary = document.getElementById("queue-summary");
const textModelSelect = document.getElementById("text_model");
const visionModelSelect = document.getElementById("vision_model");
const slideStyleSelect = document.getElementById("preferred_slide_style");
const stylePreviewGrid = document.getElementById("style-preview-grid");

const STEP_KEYS = ["ingest", "planner", "slides", "script", "tts", "cursor", "compose"];
const flowRoot = document.getElementById("flow");
const flowDetail = document.getElementById("flow-detail");

// One node per pipeline stage; artifacts are the files that stage produces.
const FLOW_NODES = {
  ingest: { zh: "OCR 解析", en: "MinerU OCR", icon: "1", artifacts: ["ocr_markdown", "ocr_assets"] },
  planner: { zh: "大綱規劃", en: "Talk planning", icon: "2", artifacts: ["plan_json"] },
  slides: { zh: "投影片＋審查", en: "Beamer + audit", icon: "3", artifacts: ["slides_pdf", "slides_pptx", "slides_tex"] },
  script: { zh: "講稿", en: "Narration script", icon: "4", artifacts: ["script"] },
  tts: { zh: "語音合成", en: "F5TTS voice", icon: "5", artifacts: ["speech_manifest"] },
  cursor: { zh: "游標對位", en: "Cursor grounding", icon: "6", artifacts: ["cursor"] },
  compose: { zh: "影片合成", en: "Subtitles + MP4", icon: "7", artifacts: ["subtitles", "video"] },
};
let flowTask = null;
let selectedFlowKey = null;

function stepSeconds(step) {
  if (!step?.started_at) return null;
  const end = step.finished_at || Date.now() / 1000;
  return Math.max(0, end - step.started_at);
}

function formatSeconds(seconds) {
  if (seconds === null || seconds === undefined) return "";
  const s = Math.round(seconds);
  return s >= 60 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`;
}

function flowStatus(step, task) {
  if (!step) return "pending";
  if (task?.status === "failed" && step.status === "running") return "failed";
  return step.status || "pending";
}

function renderFlow(task) {
  flowTask = task;
  const steps = Object.fromEntries((task?.steps || []).map((step) => [step.key, step]));
  flowRoot.innerHTML = STEP_KEYS.map((key, index) => {
    const node = FLOW_NODES[key];
    const step = steps[key];
    const status = flowStatus(step, task);
    const seconds = formatSeconds(stepSeconds(step));
    const link = index < STEP_KEYS.length - 1
      ? `<div class="flow-link ${status === "completed" ? "done" : ""} ${flowStatus(steps[STEP_KEYS[index + 1]], task) === "running" ? "active" : ""}"></div>`
      : "";
    return `
      <button type="button" class="flow-node ${status} ${selectedFlowKey === key ? "selected" : ""}" data-key="${key}" role="listitem">
        <span class="flow-icon">${status === "completed" ? "✓" : node.icon}</span>
        <span class="flow-zh">${escapeHtml(node.zh)}</span>
        <span class="flow-en">${escapeHtml(node.en)}</span>
        <span class="flow-time">${escapeHtml(seconds || status)}</span>
      </button>${link}`;
  }).join("");
  if (selectedFlowKey) renderFlowDetail(selectedFlowKey);
}

function renderFlowDetail(key) {
  selectedFlowKey = key;
  const node = FLOW_NODES[key];
  const step = (flowTask?.steps || []).find((item) => item.key === key);
  const status = flowStatus(step, flowTask);
  const result = step?.result && Object.keys(step.result).length
    ? `<dl class="flow-result">${Object.entries(step.result)
        .filter(([, value]) => value !== null && value !== "" && typeof value !== "object")
        .map(([name, value]) => `<dt>${escapeHtml(name.replaceAll("_", " "))}</dt><dd>${escapeHtml(String(value).split(/[\\/]/).slice(-2).join("/"))}</dd>`)
        .join("")}</dl>`
    : "";
  const links = node.artifacts
    .filter((name) => flowTask?.artifacts?.[name])
    .map((name) => `<a href="${escapeHtml(flowTask.artifacts[name])}" target="_blank">${escapeHtml(name.replaceAll("_", " "))}</a>`)
    .join("");
  const calls = (step?.tools || [])
    .map((tool) => `<li><strong>${escapeHtml(tool.title)}</strong> — ${escapeHtml(tool.recent_call || tool.purpose || "")}</li>`)
    .join("");
  flowDetail.innerHTML = `
    <div class="flow-detail-head">
      <div><span class="flow-detail-zh">${escapeHtml(node.zh)}</span> <span class="flow-detail-en">${escapeHtml(node.en)} · ${escapeHtml(step?.agent || "")}</span></div>
      <span class="step-state ${escapeHtml(status)}">${escapeHtml(status)} ${escapeHtml(formatSeconds(stepSeconds(step)))}</span>
    </div>
    <p class="step-detail">${escapeHtml(step?.detail || "Not started yet.")}</p>
    ${result}
    ${links ? `<div class="artifact-links">${links}</div>` : ""}
    ${key === "ingest" && flowTask?.id ? `<p class="help-text">Extracted figures and tables are listed in the OCR panel below.</p>` : ""}
    ${calls ? `<ul class="flow-calls">${calls}</ul>` : ""}
  `;
  [...flowRoot.querySelectorAll(".flow-node")].forEach((item) => item.classList.toggle("selected", item.dataset.key === key));
}

flowRoot.addEventListener("click", (event) => {
  const nodeButton = event.target.closest(".flow-node");
  if (nodeButton) renderFlowDetail(nodeButton.dataset.key);
});

let uploadedPaper = null;
let activeTaskId = null;
let pollHandle = null;
let currentSettings = {};
let slideStyles = [];

async function request(url, options = {}) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(formatApiError(payload.detail, response.status));
  }
  return response.json();
}

function formatApiError(detail, status) {
  if (!detail) return `Request failed: ${status}`;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const lines = detail.map((item) => {
      if (typeof item === "string") return item;
      const loc = Array.isArray(item?.loc) ? item.loc.join(".") : "";
      const msg = item?.msg || JSON.stringify(item);
      return loc ? `${loc}: ${msg}` : msg;
    });
    return lines.join("\n");
  }
  if (typeof detail === "object") {
    return detail.message || detail.error || JSON.stringify(detail, null, 2);
  }
  return String(detail);
}

async function requestText(url) {
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`Request failed: ${response.status}`);
  }
  return response.text();
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function asDisplayText(value, fallback = "") {
  if (value === undefined || value === null || value === "") return fallback;
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return JSON.stringify(value);
}

function formToObject(form) {
  const data = new FormData(form);
  return Object.fromEntries(data.entries());
}

function getStepTicksFromForm() {
  const ticks = {};
  STEP_KEYS.forEach((key) => {
    ticks[key] = Number(document.getElementById(`step_ticks_${key}`).value);
  });
  return ticks;
}

function setSelectOptions(select, values, selectedValue) {
  const unique = [...new Set(values.filter(Boolean))];
  if (selectedValue && !unique.includes(selectedValue)) {
    unique.unshift(selectedValue);
  }
  select.innerHTML = "";
  unique.forEach((value) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value;
    select.appendChild(option);
  });
  if (selectedValue) {
    select.value = selectedValue;
  }
}

function applySettings(settings) {
  currentSettings = settings;
  Object.entries(settings).forEach(([key, value]) => {
    const field = document.getElementById(key);
    if (field && typeof value !== "object") {
      field.value = value;
    }
  });
  STEP_KEYS.forEach((key) => {
    const field = document.getElementById(`step_ticks_${key}`);
    if (field) {
      field.value = settings.step_ticks?.[key] ?? "";
    }
  });
}

function renderSlideStyles(items = []) {
  slideStyles = items;
  setSelectOptions(slideStyleSelect, items.map((item) => item.value), slideStyleSelect.value || items[0]?.value);
  stylePreviewGrid.innerHTML = "";
  items.forEach((item) => {
    const card = document.createElement("button");
    card.type = "button";
    card.className = "style-template-card";
    card.dataset.value = item.value;
    card.style.setProperty("--accent", item.accent || "#126b9a");
    const preview = item.preview || {};
    card.innerHTML = `
      <div class="slide-preview">
        <div class="preview-bar"></div>
        <div class="preview-title">${escapeHtml(preview.headline || item.title)}</div>
        <div class="preview-body">
          <span></span><span></span><span></span>
        </div>
        <div class="preview-visual">${escapeHtml(preview.visual || "OCR visual")}</div>
      </div>
      <div class="style-template-title">${escapeHtml(item.title)}</div>
      <p>${escapeHtml(preview.notes || item.value)}</p>
    `;
    card.addEventListener("click", () => {
      slideStyleSelect.value = item.value;
      updateStyleSelection();
    });
    stylePreviewGrid.appendChild(card);
  });
  updateStyleSelection();
}

function updateStyleSelection() {
  [...stylePreviewGrid.querySelectorAll(".style-template-card")].forEach((card) => {
    card.classList.toggle("selected", card.dataset.value === slideStyleSelect.value);
  });
}

function renderToolCatalog(items = []) {
  toolCatalogRoot.innerHTML = "";
  items.forEach((item) => {
    const card = document.createElement("article");
    card.className = "tool-card";
    card.innerHTML = `
      <div class="tool-card-top">
        <h3>${escapeHtml(item.title)}</h3>
        <span class="tool-kind">${escapeHtml(item.kind)}</span>
      </div>
      <div class="tool-key">${escapeHtml(item.key)}</div>
      <div class="tool-entry">${escapeHtml(item.entrypoint || "")}</div>
      <p class="tool-purpose">${escapeHtml(item.purpose)}</p>
      ${item.uses_gpu ? `<div class="tool-gpu">GPU</div>` : ""}
    `;
    toolCatalogRoot.appendChild(card);
  });
}

function renderOcrAssets(manifest = {}) {
  const counts = manifest.counts || {};
  const assets = manifest.assets || [];
  const countText = Object.entries(counts).map(([key, value]) => `${key}: ${value}`).join(" | ");
  ocrSummary.textContent = countText || "No OCR visual assets found for this run.";
  ocrAssetsRoot.innerHTML = "";
  assets.slice(0, 24).forEach((asset) => {
    const card = document.createElement("article");
    card.className = "ocr-card";
    const preview = asset.image_url
      ? `<img src="${escapeHtml(asset.image_url)}" alt="${escapeHtml(asset.kind)} from page ${escapeHtml(asset.page)}" loading="lazy" />`
      : `<div class="ocr-text-preview">${escapeHtml(asset.body || asset.caption || "Text-only OCR asset")}</div>`;
    card.innerHTML = `
      ${preview}
      <div class="ocr-card-body">
        <div class="ocr-kind">${escapeHtml(asset.kind)} | page ${escapeHtml(asset.page)}</div>
        <p>${escapeHtml(asset.caption || asset.body || "No caption extracted.")}</p>
      </div>
    `;
    ocrAssetsRoot.appendChild(card);
  });
}

function renderArtifacts(artifacts = {}) {
  artifactLinks.innerHTML = "";
  Object.entries(artifacts).forEach(([key, value]) => {
    const link = document.createElement("a");
    link.href = value;
    link.textContent = key.replaceAll("_", " ");
    link.target = "_blank";
    artifactLinks.appendChild(link);
  });
}

function renderTools(tools = []) {
  if (!tools.length) return "";
  return `
    <div class="tool-run-list">
      ${tools.map((tool) => `
        <div class="tool-run">
          <div class="tool-run-top">
            <div>
              <div class="tool-run-title">${escapeHtml(tool.title)}</div>
              <div class="tool-run-purpose">${escapeHtml(tool.purpose)}</div>
            </div>
            <span class="tool-run-state ${escapeHtml(tool.status)}">${escapeHtml(tool.status)}</span>
          </div>
          <div class="tool-run-count">Count ${escapeHtml(tool.tick_progress || 0)} / ${escapeHtml(tool.tick_total || 0)}</div>
          <div class="tool-run-call">${escapeHtml(tool.recent_call || "Waiting for dispatch.")}</div>
        </div>`).join("")}
    </div>
  `;
}

function renderSteps(steps = []) {
  stepsRoot.innerHTML = "";
  steps.forEach((step) => {
    const card = document.createElement("article");
    card.className = "step-card";
    card.innerHTML = `
      <div class="step-head">
        <h3>${escapeHtml(step.title)}</h3>
        <span class="step-state ${escapeHtml(step.status)}">${escapeHtml(step.status)}</span>
      </div>
      <div class="step-meta">${escapeHtml(step.agent)}</div>
      <p class="step-detail">${escapeHtml(step.detail || "")}</p>
      <div class="step-count">Count ${escapeHtml(step.tick_progress || 0)} / ${escapeHtml(step.tick_total || 0)}</div>
      ${renderTools(step.tools || [])}
    `;
    stepsRoot.appendChild(card);
  });
}

function renderQueue(queue) {
  if (!queue) {
    queueSummary.textContent = "Queue is idle.";
    return;
  }
  const active = queue.active_task_id ? `Active ${String(queue.active_task_id).slice(0, 8)}` : "No active job";
  const pending = Number(queue.queued_count || 0) > 0 ? `Queued ${queue.queued_count}` : "No queued jobs";
  const worker = asDisplayText(queue.worker_id, "worker unavailable");
  queueSummary.textContent = `${active} | ${pending} | Worker ${worker}`;
}

function renderTask(task) {
  activeTaskId = task.id;
  const counts = task.progress_counts || { completed: 0, total: 0 };
  const currentStep = (task.current_step ?? -1) + 1;
  const totalSteps = (task.steps || []).length;
  const queuePos = task.job?.queue_position ? `Queue ${task.job.queue_position}` : asDisplayText(task.job?.state, "queued");
  const slideTarget = task.target_slide_count ? ` | ${task.target_slide_count} slides` : "";
  taskMeta.textContent = `${asDisplayText(task.upload_name, "uploaded source")} | ${asDisplayText(task.desired_minutes, "?")} min target${slideTarget} | Stage ${Math.max(currentStep, 0)} / ${totalSteps} | Count ${counts.completed} / ${counts.total} | ${queuePos}`;
  taskStatusPill.textContent = asDisplayText(task.status, "idle");
  progressFill.style.width = `${Math.round((task.progress || 0) * 100)}%`;
  renderSteps(task.steps || []);
  renderFlow(task);
  taskLog.textContent = (task.log || []).join("\n");
  renderArtifacts(task.artifacts || {});
  if (task.status === "completed" && task.sample_video_url) {
    sampleVideo.src = task.sample_video_url;
    sampleVideo.load();
  }
}

async function loadOcrAssets(taskId) {
  if (!taskId) return;
  try {
    renderOcrAssets(await request(`/api/tasks/${taskId}/ocr-assets`));
  } catch (error) {
    ocrSummary.textContent = error.message;
  }
}

async function loadQueue() {
  renderQueue(await request("/api/queue"));
}

async function loadHealth() {
  const health = await request("/api/health");
  const gpu = health.gpu || {};
  gpuStatus.textContent = gpu.cuda_available
    ? `GPU ready: ${gpu.device_name} | torch ${gpu.torch} | CUDA ${gpu.cuda_build}`
    : `GPU unavailable for Python runtime: ${gpu.error || "CUDA not detected"}`;
}

async function pollTask(taskId) {
  if (pollHandle) clearInterval(pollHandle);
  const refresh = async () => {
    try {
      const [task, queue] = await Promise.all([request(`/api/tasks/${taskId}`), request("/api/queue")]);
      renderTask(task);
      renderQueue(queue);
      await loadOcrAssets(taskId);
      if (task.status === "completed" || task.status === "failed") {
        clearInterval(pollHandle);
        pollHandle = null;
      }
    } catch (error) {
      taskLog.textContent = `${taskLog.textContent}\nPolling error: ${error.message}`;
      clearInterval(pollHandle);
      pollHandle = null;
    }
  };
  await refresh();
  pollHandle = setInterval(refresh, 1000);
}

async function loadSettings() {
  applySettings(await request("/api/settings"));
}

async function loadModelOptions() {
  try {
    const payload = await request("/api/ollama/models");
    const models = payload.models || [];
    setSelectOptions(textModelSelect, models, currentSettings.text_model);
    setSelectOptions(visionModelSelect, models, currentSettings.vision_model);
  } catch (error) {
    setSelectOptions(textModelSelect, [currentSettings.text_model], currentSettings.text_model);
    setSelectOptions(visionModelSelect, [currentSettings.vision_model], currentSettings.vision_model);
    settingsStatus.textContent = error.message;
  }
}

async function loadSlideStyles() {
  renderSlideStyles(await request("/api/slide-styles"));
}

async function loadToolCatalog() {
  renderToolCatalog(await request("/api/tool-catalog"));
}

async function uploadPaper(file) {
  const data = new FormData();
  data.append("file", file);
  const payload = await request("/api/upload", { method: "POST", body: data });
  uploadedPaper = payload;
  uploadStatus.textContent = `Uploaded ${payload.file_name} (${payload.size_bytes} bytes).`;
}

document.getElementById("paper_file").addEventListener("change", async (event) => {
  const file = event.target.files?.[0];
  if (!file) return;
  uploadStatus.textContent = `Uploading ${file.name}...`;
  try {
    await uploadPaper(file);
  } catch (error) {
    uploadStatus.textContent = error.message;
  }
});

settingsForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  settingsStatus.textContent = "Saving settings...";
  try {
    const raw = formToObject(settingsForm);
    raw.temperature = Number(raw.temperature);
    raw.top_p = Number(raw.top_p);
    raw.max_tokens = Number(raw.max_tokens);
    raw.tick_seconds = Number(currentSettings.tick_seconds || 1);
    raw.step_ticks = getStepTicksFromForm();
    const saved = await request("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(raw),
    });
    applySettings(saved);
    await loadModelOptions();
    settingsStatus.textContent = "Settings saved.";
  } catch (error) {
    settingsStatus.textContent = error.message;
  }
});

testOllamaButton.addEventListener("click", async () => {
  settingsStatus.textContent = "Checking local Ollama...";
  try {
    const raw = formToObject(settingsForm);
    const result = await request("/api/settings/test-ollama", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ollama_url: raw.ollama_url, text_model: raw.text_model, vision_model: raw.vision_model }),
    });
    await loadModelOptions();
    const suffix = result.reachable ? " Endpoint responded." : " Endpoint is configured.";
    settingsStatus.textContent = `${result.message}${suffix}`;
  } catch (error) {
    settingsStatus.textContent = error.message;
  }
});

taskForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!uploadedPaper) {
    uploadStatus.textContent = "Upload a paper before starting the pipeline.";
    return;
  }
  const raw = formToObject(taskForm);
  taskMeta.textContent = "Creating task...";
  try {
    const task = await request("/api/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        upload_id: uploadedPaper.id,
        goal_prompt: raw.goal_prompt,
        desired_minutes: Number(raw.desired_minutes),
        target_slide_count: raw.target_slide_count ? Number(raw.target_slide_count) : null,
        subtitle_language: raw.subtitle_language || "bilingual",
        preferred_slide_style: raw.preferred_slide_style,
        avatar_mode: raw.avatar_mode || "none",
        avatar_position: raw.avatar_position || "bottom_right",
      }),
    });
    renderTask(task);
    await loadQueue();
    await pollTask(task.id);
  } catch (error) {
    taskMeta.textContent = error.message;
  }
});

slideStyleSelect.addEventListener("change", updateStyleSelection);

async function initialize() {
  renderFlow(null);
  await loadSettings();
  await Promise.all([loadModelOptions(), loadSlideStyles(), loadToolCatalog(), loadQueue(), loadHealth()]);
  const linkedTask = new URLSearchParams(window.location.search).get("task");
  if (linkedTask) await pollTask(linkedTask);  // /?task=<id> reopens a run in the flow view
}

initialize().catch((error) => {
  settingsStatus.textContent = error.message;
});
