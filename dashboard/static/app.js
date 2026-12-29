"use strict";

const state = {
  overview: null,
  profiles: { nozzles: ["0.2", "0.4", "0.6", "0.8"], processes: [], filaments: [] },
  slots: [],
  jobs: [],
  models: [],
  pollTimer: null,
};

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function shortFilament(name) {
  return String(name || "").replace(" @BBL H3C", "").replace("Bambu ", "");
}

function shortProcess(name) {
  return String(name || "").replace(" @BBL H3C", "");
}

let toastTimer = null;
function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.hidden = true;
  }, 3200);
}

function openModal(id) {
  document.getElementById(id).hidden = false;
}

function closeModal(id) {
  document.getElementById(id).hidden = true;
}

async function fetchOverview() {
  try {
    const res = await fetch("/api/overview", { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.overview = data;
    state.profiles = data.profiles || state.profiles;
    state.slots = (data.printer && data.printer.slots) || [];
    state.jobs = data.jobs || [];
    state.models = data.models || [];
    renderAll();
  } catch (err) {
    console.error("Failed to fetch overview:", err);
  }
}

function renderAll() {
  const { printer, kpis } = state.overview;
  renderHeader(printer);
  renderKpis(kpis);
  renderKanban(state.jobs);
  renderPrinterAndSlots(printer, state.slots);
  renderModels(state.models);
}

function renderHeader(printer) {
  const pill = document.getElementById("connBadge");
  const label = document.getElementById("connLabel");
  label.textContent = printer.status_label || "未连接实机 · 本地配置模式";
  pill.classList.toggle("online", Boolean(printer.connected));
  pill.classList.toggle("offline", !printer.connected);
}

function renderKpis(kpis) {
  document.getElementById("kpiModels").textContent = kpis.model_count;
  document.getElementById("kpiQueue").textContent = kpis.queue_total;
  document.getElementById("kpiQueueBreakdown").textContent =
    `待打 ${kpis.ready_count} · 打印中 ${kpis.printing_count} · 完成 ${kpis.done_count}`;
  document.getElementById("kpiTime").textContent = kpis.total_time_human || "0m";
  document.getElementById("kpiWeight").textContent = `${Number(kpis.total_weight_g || 0).toFixed(1)} g`;
}

function stageActionsHtml(job) {
  const id = esc(job.id);
  const btns = [];
  if (job.queue_stage === "ready") {
    btns.push(`<button class="btn btn-primary btn-sm" data-stage="${id}" data-target="printing">标记打印中</button>`);
  } else if (job.queue_stage === "printing") {
    btns.push(`<button class="btn btn-primary btn-sm" data-stage="${id}" data-target="done">标记完成</button>`);
    btns.push(`<button class="btn btn-ghost btn-sm" data-stage="${id}" data-target="ready">退回待打</button>`);
  } else if (job.queue_stage === "done") {
    btns.push(`<button class="btn btn-ghost btn-sm" data-stage="${id}" data-target="ready">重新排产</button>`);
  }
  if (job.output_3mf) {
    btns.push(`<a class="btn btn-secondary btn-sm" href="/api/jobs/${id}/download">下载 .3mf</a>`);
  }
  btns.push(`<button class="btn btn-ghost btn-sm" data-log="${id}">日志</button>`);
  btns.push(`<button class="btn btn-danger btn-sm" data-del="${id}">删除</button>`);
  return btns.join("");
}

function renderJobCard(job) {
  const preview = job.preview_png
    ? `<img class="job-thumb" src="/api/preview?path=${encodeURIComponent(job.preview_png)}" alt="${esc(job.name)}" />`
    : `<div class="job-thumb-placeholder">${job.queue_stage === "slicing" ? "切片中" : "无预览"}</div>`;

  const badges = [];
  badges.push(`<span class="badge badge-muted">${esc(job.nozzle || "0.4")} mm</span>`);
  badges.push(`<span class="badge badge-green">${esc(shortFilament(job.filament))}</span>`);
  if (job.overrides && job.overrides.sparse_infill_density) {
    badges.push(`<span class="badge badge-info">填充 ${esc(job.overrides.sparse_infill_density)}</span>`);
  }
  if (job.support_used || (job.overrides && job.overrides.enable_support === "1")) {
    badges.push(`<span class="badge badge-warn">支撑</span>`);
  }
  if (job.source === "cli") {
    badges.push(`<span class="badge badge-muted">CLI</span>`);
  } else {
    badges.push(`<span class="badge badge-info">Web</span>`);
  }

  const weightText = job.filament_weight_g != null ? `${Number(job.filament_weight_g).toFixed(1)} g` : "--";
  const layerText = job.layer_count != null ? `${job.layer_count} 层` : "--";

  return `
    <article class="job-card">
      <div class="job-top">
        ${preview}
        <div class="job-info">
          <div class="job-name" title="${esc(job.name)}">${esc(job.name)}</div>
          <div class="job-sub" title="${esc(job.process)}">${esc(shortProcess(job.process))}</div>
          <div class="badge-row">${badges.join("")}</div>
        </div>
      </div>
      <div class="job-metrics">
        <div class="jm-item"><span class="jm-k">耗时</span><span class="jm-v">${esc(job.prediction_human || "--")}</span></div>
        <div class="jm-item"><span class="jm-k">克重</span><span class="jm-v">${esc(weightText)}</span></div>
        <div class="jm-item"><span class="jm-k">层数</span><span class="jm-v">${esc(layerText)}</span></div>
      </div>
      <div class="job-actions">${stageActionsHtml(job)}</div>
    </article>
  `;
}

function renderKanban(jobs) {
  const buckets = { slicing: [], ready: [], printing: [], done: [], failed: [] };
  for (const job of jobs) {
    const stage = buckets[job.queue_stage] ? job.queue_stage : "ready";
    buckets[stage].push(job);
  }
  for (const stage of ["slicing", "ready", "printing", "done"]) {
    const list = buckets[stage];
    document.getElementById(`cnt-${stage}`).textContent = list.length;
    const container = document.getElementById(`col-${stage}`);
    if (list.length === 0) {
      container.innerHTML = `<div class="empty-col">暂无任务</div>`;
    } else {
      container.innerHTML = list.map(renderJobCard).join("");
    }
  }
  const failedStrip = document.getElementById("failedStrip");
  const failedCol = document.getElementById("col-failed");
  if (buckets.failed.length > 0) {
    failedStrip.hidden = false;
    failedCol.innerHTML = buckets.failed.map(renderJobCard).join("");
  } else {
    failedStrip.hidden = true;
    failedCol.innerHTML = "";
  }
}

function renderPrinterAndSlots(printer, slots) {
  document.getElementById("loadedCountLabel").textContent = `已装料 ${printer.loaded_count} / 9`;
  document.getElementById("printerHint").textContent = printer.hint || "";

  const t = printer.telemetry || {};
  document.getElementById("teleNozzle").textContent = t.nozzle_temp_c != null ? `${t.nozzle_temp_c}°C` : "--°C";
  document.getElementById("teleBed").textContent = t.bed_temp_c != null ? `${t.bed_temp_c}°C` : "--°C";
  document.getElementById("teleChamber").textContent = t.chamber_temp_c != null ? `${t.chamber_temp_c}°C` : "--°C";
  document.getElementById("teleProg").textContent = t.progress_pct != null ? `${t.progress_pct}%` : "--%";

  const grid = document.getElementById("slotsGrid");
  grid.innerHTML = slots
    .map((slot) => {
      const pct = slot.loaded ? Number(slot.remaining_pct || 0) : 0;
      const cls = slot.loaded ? "slot-card" : "slot-card unloaded";
      const statusBadge = slot.loaded
        ? `<span class="badge badge-green">已装料</span>`
        : `<span class="badge badge-muted">空槽</span>`;
      return `
        <button type="button" class="${cls}" data-edit-slot="${slot.index}">
          <div class="slot-top">
            <div class="slot-id">
              <span class="slot-swatch" style="background:${esc(slot.color)}"></span>
              <span>${esc(slot.tool)} · AMS ${esc(slot.ams_slot)}</span>
            </div>
            ${statusBadge}
          </div>
          <div class="slot-filament" title="${esc(slot.filament)}">${esc(shortFilament(slot.filament))}</div>
          <div class="slot-note">${esc(slot.note || "点击编辑槽位")}</div>
          <div class="slot-bar">
            <div class="slot-bar-fill" style="width:${pct}%;background:${esc(slot.color)}"></div>
          </div>
          <div class="slot-foot">
            <span>${esc(slot.nozzle)} mm 喷嘴</span>
            <span>${slot.loaded ? `${pct}%` : "未装料"}</span>
          </div>
        </button>
      `;
    })
    .join("");
}

function renderModels(models) {
  const grid = document.getElementById("modelsGrid");
  if (!models || models.length === 0) {
    grid.innerHTML = `<div class="empty-col">工作区暂无模型，请点击右上角「+ 上传模型」</div>`;
    return;
  }
  grid.innerHTML = models
    .map((m) => {
      const preview = m.preview_png
        ? `<img src="/api/preview?path=${encodeURIComponent(m.preview_png)}" alt="${esc(m.name)}" />`
        : `<span class="section-hint">暂无预览图</span>`;
      const fmtBadges = (m.formats || [])
        .map((ext) => `<span class="badge badge-muted">${esc(ext)}</span>`)
        .join("");
      const scriptBadge = m.cad_script ? `<span class="badge badge-info">.py</span>` : "";
      const latestText = m.latest_slice
        ? `最近切片：${esc(m.latest_slice.prediction_human || "--")} · ${m.latest_slice.filament_weight_g != null ? `${Number(m.latest_slice.filament_weight_g).toFixed(1)} g` : "--"}`
        : "尚未切片";
      return `
        <article class="model-card">
          <div class="model-preview">${preview}</div>
          <div class="model-body">
            <div class="model-name">${esc(m.name)}</div>
            <div class="badge-row">${scriptBadge}${fmtBadges}</div>
            <div class="model-meta">${formatBytes(m.total_size_bytes)} · ${latestText}</div>
            <div class="model-actions">
              <button type="button" class="btn btn-primary btn-sm" data-open-slice="${esc(m.primary_model)}">CLI 切片</button>
            </div>
          </div>
        </article>
      `;
    })
    .join("");
}

function populateSelect(el, options, selected) {
  el.innerHTML = options
    .map((opt) => `<option value="${esc(opt)}" ${opt === selected ? "selected" : ""}>${esc(opt)}</option>`)
    .join("");
}

function openSliceModal(modelRelPath) {
  document.getElementById("sliceModelInput").value = modelRelPath;
  document.getElementById("sliceInfill").value = "";
  document.getElementById("sliceSupport").checked = false;

  const slotSel = document.getElementById("sliceSlotSelect");
  const slotOptions = [
    `<option value="">— 手动选择预设 —</option>`,
    ...state.slots.map((s) =>
      `<option value="${s.index}">${esc(s.tool)} / AMS ${esc(s.ams_slot)} · ${esc(s.nozzle)}mm · ${esc(shortFilament(s.filament))}${s.loaded ? "" : "（空）"}</option>`
    ),
  ];
  slotSel.innerHTML = slotOptions.join("");

  populateSelect(document.getElementById("sliceNozzle"), state.profiles.nozzles, "0.4");
  populateSelect(document.getElementById("sliceProcess"), state.profiles.processes, "0.20mm Standard @BBL H3C");
  populateSelect(document.getElementById("sliceFilament"), state.profiles.filaments, "Bambu PLA Basic @BBL H3C");

  // Default to first loaded slot if available
  const firstLoaded = state.slots.find((s) => s.loaded);
  if (firstLoaded) {
    slotSel.value = String(firstLoaded.index);
    document.getElementById("sliceNozzle").value = firstLoaded.nozzle;
    if (state.profiles.filaments.includes(firstLoaded.filament)) {
      document.getElementById("sliceFilament").value = firstLoaded.filament;
    }
  }
  openModal("sliceModal");
}

function openSlotModal(index) {
  const slot = state.slots.find((s) => s.index === index);
  if (!slot) return;
  document.getElementById("slotModalTitle").textContent = `编辑 ${slot.tool} · AMS 3H 槽位 ${slot.ams_slot}`;
  document.getElementById("slotIndex").value = String(slot.index);
  document.getElementById("slotNozzle").value = slot.nozzle;
  document.getElementById("slotColor").value = slot.color;
  populateSelect(document.getElementById("slotFilament"), state.profiles.filaments, slot.filament);
  document.getElementById("slotLoaded").checked = Boolean(slot.loaded);
  document.getElementById("slotPct").value = String(slot.remaining_pct ?? 0);
  document.getElementById("slotPctLabel").textContent = `${slot.remaining_pct ?? 0}%`;
  document.getElementById("slotNote").value = slot.note || "";
  openModal("slotModal");
}

async function handleSliceSubmit(ev) {
  ev.preventDefault();
  const model = document.getElementById("sliceModelInput").value;
  const nozzle = document.getElementById("sliceNozzle").value;
  const process = document.getElementById("sliceProcess").value;
  const filament = document.getElementById("sliceFilament").value;
  const infill = document.getElementById("sliceInfill").value.trim();
  const support = document.getElementById("sliceSupport").checked;
  const slotVal = document.getElementById("sliceSlotSelect").value;

  const overrides = {};
  if (infill) overrides.sparse_infill_density = infill.endsWith("%") ? infill : `${infill}%`;
  if (support) overrides.enable_support = "1";

  const payload = {
    model,
    nozzle,
    process,
    filament,
    overrides,
    slot_index: slotVal !== "" ? Number(slotVal) : null,
  };

  const btn = document.getElementById("sliceSubmitBtn");
  btn.disabled = true;
  try {
    const res = await fetch("/api/jobs/slice", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    closeModal("sliceModal");
    showToast("已提交 BambuStudio CLI 切片任务");
    await fetchOverview();
  } catch (err) {
    showToast(`提交失败：${err.message}`);
  } finally {
    btn.disabled = false;
  }
}

async function handleSlotSubmit(ev) {
  ev.preventDefault();
  const idx = Number(document.getElementById("slotIndex").value);
  const nextSlots = state.slots.map((s) => {
    if (s.index !== idx) return s;
    const loaded = document.getElementById("slotLoaded").checked;
    return {
      ...s,
      nozzle: document.getElementById("slotNozzle").value,
      color: document.getElementById("slotColor").value,
      filament: document.getElementById("slotFilament").value,
      loaded,
      remaining_pct: loaded ? Number(document.getElementById("slotPct").value) : 0,
      note: document.getElementById("slotNote").value.trim(),
    };
  });

  try {
    const res = await fetch("/api/printer/slots", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slots: nextSlots }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    closeModal("slotModal");
    showToast("已保存槽位配置");
    await fetchOverview();
  } catch (err) {
    showToast(`保存失败：${err.message}`);
  }
}

async function handleUpload(ev) {
  const file = ev.target.files && ev.target.files[0];
  if (!file) return;
  try {
    const res = await fetch(`/api/models/upload?filename=${encodeURIComponent(file.name)}`, {
      method: "POST",
      body: file,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    showToast(`已上传模型：${data.filename}`);
    await fetchOverview();
  } catch (err) {
    showToast(`上传失败：${err.message}`);
  } finally {
    ev.target.value = "";
  }
}

document.addEventListener("click", async (ev) => {
  const closeId = ev.target.getAttribute("data-close");
  if (closeId) {
    closeModal(closeId);
    return;
  }
  if (ev.target.classList.contains("modal-backdrop")) {
    ev.target.hidden = true;
    return;
  }

  const sliceBtn = ev.target.closest("[data-open-slice]");
  if (sliceBtn) {
    openSliceModal(sliceBtn.getAttribute("data-open-slice"));
    return;
  }

  const slotBtn = ev.target.closest("[data-edit-slot]");
  if (slotBtn) {
    openSlotModal(Number(slotBtn.getAttribute("data-edit-slot")));
    return;
  }

  const stageBtn = ev.target.closest("[data-stage]");
  if (stageBtn) {
    const jobId = stageBtn.getAttribute("data-stage");
    const target = stageBtn.getAttribute("data-target");
    try {
      const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ queue_stage: target }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      await fetchOverview();
    } catch (err) {
      showToast(`状态更新失败：${err.message}`);
    }
    return;
  }

  const logBtn = ev.target.closest("[data-log]");
  if (logBtn) {
    const job = state.jobs.find((j) => j.id === logBtn.getAttribute("data-log"));
    if (job) {
      document.getElementById("logModalTitle").textContent = `日志 · ${job.name}`;
      document.getElementById("logContent").textContent = job.log || "暂无日志";
      openModal("logModal");
    }
    return;
  }

  const delBtn = ev.target.closest("[data-del]");
  if (delBtn) {
    const jobId = delBtn.getAttribute("data-del");
    try {
      const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      showToast("已从队列移除");
      await fetchOverview();
    } catch (err) {
      showToast(`删除失败：${err.message}`);
    }
  }
});

document.getElementById("sliceSlotSelect").addEventListener("change", (ev) => {
  const val = ev.target.value;
  if (val === "") return;
  const slot = state.slots.find((s) => s.index === Number(val));
  if (!slot) return;
  document.getElementById("sliceNozzle").value = slot.nozzle;
  if (state.profiles.filaments.includes(slot.filament)) {
    document.getElementById("sliceFilament").value = slot.filament;
  }
});

document.getElementById("slotPct").addEventListener("input", (ev) => {
  document.getElementById("slotPctLabel").textContent = `${ev.target.value}%`;
});

document.getElementById("sliceForm").addEventListener("submit", handleSliceSubmit);
document.getElementById("slotForm").addEventListener("submit", handleSlotSubmit);
document.getElementById("uploadInput").addEventListener("change", handleUpload);
document.getElementById("refreshBtn").addEventListener("click", () => {
  fetchOverview();
  showToast("已刷新看板数据");
});
document.getElementById("connBadge").addEventListener("click", () => openModal("lanModal"));
document.getElementById("openLanBtn").addEventListener("click", () => openModal("lanModal"));
document.getElementById("copyCliBtn").addEventListener("click", async () => {
  const text = document.getElementById("cliSnippet").textContent;
  try {
    await navigator.clipboard.writeText(text);
    showToast("已复制 CLI 命令");
  } catch {
    showToast("请手动选中命令复制");
  }
});

fetchOverview();
state.pollTimer = setInterval(fetchOverview, 3000);
