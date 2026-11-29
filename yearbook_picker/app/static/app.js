/* Yearbook picker front end: vanilla JS, canvas annotation + exact-cover UI. */
(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const state = { payload: null, selectedImageId: null, imageEl: null, drawing: null };

  const els = {
    rosterInput: $("#roster-input"),
    rosterStatus: $("#roster-status"),
    rosterOptions: $("#roster-options"),
    fileInput: $("#file-input"),
    uploadStatus: $("#upload-status"),
    tabs: $("#image-tabs"),
    mode: $("#mode-select"),
    faceName: $("#face-name"),
    canvas: $("#canvas"),
    canvasEmpty: $("#canvas-empty"),
    faceTable: $("#face-table tbody"),
    cropTable: $("#crop-table tbody"),
    cropCounter: $("#crop-counter"),
    summary: $("#solver-summary"),
    panel: $("#solution-panel"),
    btnDownload: $("#btn-download"),
    downloadStatus: $("#download-status"),
    toast: $("#toast"),
  };
  const ctx = els.canvas.getContext("2d");

  // ------------------------------------------------------------------ //
  // API helpers
  // ------------------------------------------------------------------ //
  let toastTimer = null;
  function toast(msg, isError = false) {
    els.toast.textContent = msg;
    els.toast.classList.toggle("error", isError);
    els.toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => els.toast.classList.add("hidden"), 3500);
  }

  async function api(path, options = {}) {
    const headers = { "X-State-Token": state.payload?.token || "" };
    if (options.json !== undefined) headers["Content-Type"] = "application/json";
    const res = await fetch(path, {
      method: options.method || "GET",
      headers,
      body: options.body,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (res.status === 410 || res.status === 409) {
        await refresh("当前页面状态已过期，已自动刷新。");
      }
      throw new Error(data.error || `请求失败 (${res.status})`);
    }
    if (data.token) {
      state.payload = data;
      render();
    }
    return data;
  }

  async function refresh(message) {
    const res = await fetch("/api/state");
    state.payload = await res.json();
    render();
    if (message) toast(message);
  }

  // ------------------------------------------------------------------ //
  // rendering
  // ------------------------------------------------------------------ //
  function currentImage() {
    const images = state.payload.state.images;
    return images.find((im) => im.id === state.selectedImageId) || images[0] || null;
  }

  function render() {
    const { state: s, solver } = state.payload;
    // roster textarea: only overwrite when not focused to avoid caret jumps
    if (document.activeElement !== els.rosterInput) {
      els.rosterInput.value = s.roster.join("\n");
    }
    els.rosterOptions.innerHTML = s.roster
      .map((n) => `<option value="${escapeHtml(n)}"></option>`).join("");

    renderTabs(s.images);
    const image = currentImage();
    state.selectedImageId = image ? image.id : null;
    renderCanvas(image);
    renderTables(image);
    renderSolver(s, solver);
  }

  function renderTabs(images) {
    els.tabs.innerHTML = images
      .map((im) => {
        const active = im.id === state.selectedImageId ? "active" : "";
        return `<li class="${active}" data-id="${im.id}">
          <span class="tab-name">${escapeHtml(im.filename)}</span>
          <small>${im.width}×${im.height}</small>
          <button type="button" data-del="${im.id}" title="删除">×</button>
        </li>`;
      })
      .join("");
  }

  function renderCanvas(image) {
    if (!image) {
      els.canvas.style.display = "none";
      els.canvasEmpty.style.display = "flex";
      return;
    }
    els.canvas.style.display = "block";
    els.canvasEmpty.style.display = "none";

    if (!state.imageEl || state.imageEl.dataset.id !== image.id) {
      const img = new Image();
      img.dataset.id = image.id;
      img.onload = drawCanvas;
      img.src = `/api/raw/${image.id}`;
      state.imageEl = img;
    } else {
      drawCanvas();
    }
  }

  function canvasScale(image) {
    // fit the canvas width to the container; keep original-pixel coordinates
    const maxW = els.canvas.parentElement.clientWidth || 800;
    const scale = Math.min(1, maxW / image.width);
    return scale;
  }

  function drawCanvas() {
    const image = currentImage();
    if (!image || !state.imageEl || state.imageEl.dataset.id !== image.id) return;
    const scale = canvasScale(image);
    els.canvas.width = Math.round(image.width * scale);
    els.canvas.height = Math.round(image.height * scale);
    ctx.drawImage(state.imageEl, 0, 0, els.canvas.width, els.canvas.height);

    for (const face of image.faces) {
      drawRect(face, scale, "rgba(37,99,235,0.9)", "rgba(37,99,235,0.18)", face.name);
    }
    for (const crop of image.crops) {
      const bad = crop.status === "invalid";
      drawRect(crop, scale,
        bad ? "rgba(185,28,28,0.95)" : "rgba(21,128,61,0.95)",
        bad ? "rgba(185,28,28,0.15)" : "rgba(21,128,61,0.15)",
        bad ? `✗ ${crop.reason}` : `✓ ${crop.names.join(", ")}`);
    }
    if (state.drawing) {
      const d = state.drawing;
      ctx.strokeStyle = d.mode === "face" ? "#f59e0b" : "#10b981";
      ctx.setLineDash([6, 4]);
      ctx.lineWidth = 2;
      ctx.strokeRect(d.x * scale, d.y * scale, d.w * scale, d.h * scale);
      ctx.setLineDash([]);
    }
  }

  function drawRect(rect, scale, stroke, fill, label) {
    const x = rect.x * scale, y = rect.y * scale;
    const w = rect.w * scale, h = rect.h * scale;
    ctx.fillStyle = fill;
    ctx.fillRect(x, y, w, h);
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 2;
    ctx.strokeRect(x, y, w, h);
    ctx.font = "12px sans-serif";
    const tw = ctx.measureText(label).width + 10;
    ctx.fillStyle = stroke;
    ctx.fillRect(x, Math.max(0, y - 17), tw, 17);
    ctx.fillStyle = "#fff";
    ctx.fillText(label, x + 5, Math.max(12, y - 5));
  }

  function renderTables(image) {
    if (!image) {
      els.faceTable.innerHTML = "";
      els.cropTable.innerHTML = "";
      els.cropCounter.textContent = "";
      return;
    }
    els.faceTable.innerHTML = image.faces
      .map((f) => `<tr data-face="${f.id}">
        <td><input data-field="name" value="${escapeHtml(f.name)}" ${f.valid === false ? 'style="border-color:#b91c1c"' : ""}></td>
        ${["x", "y", "w", "h"].map((k) => `<td><input data-field="${k}" type="number" value="${f[k]}"></td>`).join("")}
        <td><button type="button" class="danger" data-del-face="${f.id}">删</button></td>
      </tr>`).join("");

    els.cropCounter.textContent = `（${image.crops.length}/3）`;
    els.cropTable.innerHTML = image.crops
      .map((c) => {
        const badge = c.status === "invalid"
          ? `<span class="badge bad" title="${escapeHtml(c.reason)}">淘汰</span>`
          : `<span class="badge ok">可用</span>${c.extra_names.length
              ? ` <span class="badge extra" title="非名单成员">${escapeHtml(c.extra_names.join(","))}</span>` : ""}`;
        return `<tr data-crop="${c.id}">
          ${["x", "y", "w", "h"].map((k) => `<td><input data-field="${k}" type="number" value="${c[k]}"></td>`).join("")}
          <td>${badge}<div class="hint">${c.status === "invalid" ? escapeHtml(c.reason) : escapeHtml(c.names.join(", "))}</div></td>
          <td><button type="button" class="danger" data-del-crop="${c.id}">删</button></td>
        </tr>`;
      }).join("");
  }

  function renderSolver(s, solver) {
    const c = solver.counts;
    els.summary.innerHTML = `
      <div>名单 <b>${c.roster}</b> 人 · 照片 <b>${c.images}</b> 张 ·
      候选裁切框 <b>${c.crops}</b> 个（含被淘汰框）</div>`;

    if (!s.roster.length) {
      els.summary.innerHTML += `<div class="warn" style="margin-top:6px">请先录入并保存名单。</div>`;
      els.panel.innerHTML = "";
      els.btnDownload.disabled = true;
      els.downloadStatus.textContent = "";
      return;
    }
    if (solver.solvable) {
      const n = solver.solutions.length;
      els.summary.innerHTML += `<div class="ok" style="margin-top:6px">
        找到 ${n}${solver.truncated ? "+" : ""} 种满足名单的组合
        ${solver.truncated ? "（数量较多，仅展示前 " + n + " 种）" : ""}，
        当前展示第 1 种；每张原图均至多使用一个框。</div>`;
      els.panel.innerHTML = solutionHtml(s, solver.solutions[0]);
      els.btnDownload.disabled = false;
      els.downloadStatus.textContent = "下载内容为当前组合的全部裁图 + manifest.txt";
    } else {
      els.summary.innerHTML += `<div class="bad" style="margin-top:6px">无解：${escapeHtml(solver.diagnosis)}</div>`;
      els.panel.innerHTML = "";
      els.btnDownload.disabled = true;
      els.downloadStatus.textContent = "停用下载：请修改裁切框或补充照片";
    }
  }

  function solutionHtml(s, solution) {
    const token = state.payload.token;
    const images = Object.fromEntries(s.images.map((im) => [im.id, im]));
    return `<div class="solution-picker">当前组合（按名单顺序）：</div>
      <div class="solution-grid">${solution
        .map((entry) => {
          const im = images[entry.image_id];
          const crop = im.crops.find((c) => c.id === entry.crop_id);
          return `<div class="solution-item">
            <img src="/api/preview/${token}/${entry.image_id}/${entry.crop_id}" alt="${escapeHtml(entry.names.join(","))}">
            <div class="cap"><b>${escapeHtml(entry.names.join("、"))}</b>
              <small>${escapeHtml(im.filename)} · 框 (${crop.x},${crop.y},${crop.w},${crop.h})</small></div>
          </div>`;
        })
        .join("")}</div>`;
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (ch) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }

  // ------------------------------------------------------------------ //
  // canvas drawing (original-pixel coordinates)
  // ------------------------------------------------------------------ //
  function pointerToImage(event) {
    const image = currentImage();
    const rect = els.canvas.getBoundingClientRect();
    const scale = canvasScale(image);
    return {
      x: Math.round((event.clientX - rect.left) / scale),
      y: Math.round((event.clientY - rect.top) / scale),
    };
  }

  els.canvas.addEventListener("pointerdown", (event) => {
    const image = currentImage();
    if (!image) return;
    if (els.mode.value === "crop" && image.crops.length >= 3) {
      toast("每张原图最多 3 个候选裁切框", true);
      return;
    }
    const p = pointerToImage(event);
    state.drawing = { mode: els.mode.value, x: p.x, y: p.y, w: 0, h: 0 };
    els.canvas.setPointerCapture(event.pointerId);
  });

  els.canvas.addEventListener("pointermove", (event) => {
    if (!state.drawing) return;
    const image = currentImage();
    const p = pointerToImage(event);
    const x = Math.max(0, Math.min(state.drawing.x, p.x));
    const y = Math.max(0, Math.min(state.drawing.y, p.y));
    state.drawing.w = Math.min(Math.abs(p.x - state.drawing.x), image.width - x);
    state.drawing.h = Math.min(Math.abs(p.y - state.drawing.y), image.height - y);
    state.drawing.x = x;
    state.drawing.y = y;
    drawCanvas();
  });

  els.canvas.addEventListener("pointerup", async () => {
    const d = state.drawing;
    state.drawing = null;
    if (!d || d.w < 4 || d.h < 4) { drawCanvas(); return; }
    const image = currentImage();
    try {
      if (d.mode === "face") {
        const name = els.faceName.value.trim();
        if (!name) { toast("请先在工具栏填写姓名", true); drawCanvas(); return; }
        await api(`/api/images/${image.id}/faces`, {
          method: "POST", json: true,
          body: JSON.stringify({ name, x: d.x, y: d.y, w: d.w, h: d.h }),
        });
      } else {
        await api(`/api/images/${image.id}/crops`, {
          method: "POST", json: true,
          body: JSON.stringify({ x: d.x, y: d.y, w: d.w, h: d.h }),
        });
      }
    } catch (err) {
      toast(err.message, true);
      drawCanvas();
    }
  });

  // ------------------------------------------------------------------ //
  // events
  // ------------------------------------------------------------------ //
  $("#btn-roster-save").addEventListener("click", async () => {
    const roster = els.rosterInput.value.split("\n").map((s) => s.trim());
    try {
      await api("/api/roster", {
        method: "POST", json: true, body: JSON.stringify({ roster }),
      });
      els.rosterStatus.textContent = `已保存 ${state.payload.state.roster.length} 人`;
    } catch (err) { toast(err.message, true); }
  });

  els.fileInput.addEventListener("change", async () => {
    const files = Array.from(els.fileInput.files);
    if (!files.length) return;
    for (const file of files) {
      const form = new FormData();
      form.append("image", file);
      try {
        const data = await api("/api/images", { method: "POST", body: form });
        if (!state.selectedImageId) state.selectedImageId = data.state.images[0]?.id;
        els.uploadStatus.textContent = `已上传 ${file.name}`;
      } catch (err) { toast(err.message, true); }
    }
    els.fileInput.value = "";
  });

  els.tabs.addEventListener("click", async (event) => {
    const delId = event.target.dataset.del;
    if (delId) {
      if (!confirm("删除该照片及其所有人脸框、裁切框？")) return;
      try {
        await api(`/api/images/${delId}`, { method: "DELETE" });
        if (state.selectedImageId === delId) state.selectedImageId = null;
      } catch (err) { toast(err.message, true); }
      return;
    }
    const li = event.target.closest("li[data-id]");
    if (li) {
      state.selectedImageId = li.dataset.id;
      state.imageEl = null;
      render();
    }
  });

  els.faceTable.addEventListener("click", async (event) => {
    const id = event.target.dataset.delFace;
    if (!id) return;
    try { await api(`/api/faces/${id}`, { method: "DELETE" }); }
    catch (err) { toast(err.message, true); }
  });

  els.cropTable.addEventListener("click", async (event) => {
    const id = event.target.dataset.delCrop;
    if (!id) return;
    try { await api(`/api/crops/${id}`, { method: "DELETE" }); }
    catch (err) { toast(err.message, true); }
  });

  // inline coordinate / name editing: PUT on change
  async function inlineEdit(table, kind) {
    table.addEventListener("change", async (event) => {
      const input = event.target.closest("input[data-field]");
      if (!input) return;
      const row = event.target.closest("tr");
      const id = row.dataset[kind];
      const payload = {};
      row.querySelectorAll("input[data-field]").forEach((i) => {
        payload[i.dataset.field] = i.dataset.field === "name" ? i.value : Number(i.value);
      });
      const base = kind === "face" ? "/api/faces/" : "/api/crops/";
      try { await api(base + id, { method: "PUT", json: true, body: JSON.stringify(payload) }); }
      catch (err) { toast(err.message, true); }
    });
  }
  inlineEdit(els.faceTable, "face");
  inlineEdit(els.cropTable, "crop");

  $("#btn-sample").addEventListener("click", async () => {
    if (!confirm("将用合成样例替换当前全部素材，继续？")) return;
    try {
      const data = await api("/api/sample", { method: "POST" });
      state.selectedImageId = data.state.images[0]?.id;
      state.imageEl = null;
      render();
    } catch (err) { toast(err.message, true); }
  });

  $("#btn-reset").addEventListener("click", async () => {
    if (!confirm("清空全部照片、框和名单？此操作不可恢复。")) return;
    try {
      await api("/api/reset", { method: "POST" });
      state.selectedImageId = null;
      state.imageEl = null;
    } catch (err) { toast(err.message, true); }
  });

  els.btnDownload.addEventListener("click", async () => {
    const token = state.payload.token;
    if (!token || els.btnDownload.disabled) return;
    // HEAD-like fetch first so a 410/409 can be surfaced as a toast
    try {
      const res = await fetch(`/api/download/${token}`, { headers: { "X-State-Token": token } });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        if (res.status === 410) await refresh("下载链接已失效，已刷新页面，请重新下载。");
        toast(data.description || data.error || "下载失败", true);
        return;
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `yearbook_${token.slice(0, 12)}.zip`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) { toast(err.message, true); }
  });

  window.addEventListener("resize", () => drawCanvas());

  refresh().catch((err) => toast(`初始化失败：${err.message}`, true));
})();
