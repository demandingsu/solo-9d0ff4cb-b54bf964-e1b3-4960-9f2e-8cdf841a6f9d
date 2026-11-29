/* Yearbook picker front end: vanilla JS, canvas annotation + exact-cover UI. */
(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const VIEW_THUMB = "thumb";
  const VIEW_LOCAL = "local";
  const LOCAL_SIZE = 1024;      // original-pixel window requested per click
  const MIN_DRAG_SOURCE = 4;    // minimum box edge in original pixels
  const state = {
    payload: null,
    selectedImageId: null,
    viewKind: VIEW_THUMB,
    localCenter: null,          // {cx, cy} in original pixels
    view: {
      key: null,                // identifies image + view + window
      meta: null,
      imageEl: null,
      status: "idle",           // idle | loading | ready | error
      error: "",
      seq: 0,
    },
    seqCounter: 0,
    drawing: null,
  };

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
    canvasStatus: $("#canvas-status"),
    canvasStatusText: $("#canvas-status-text"),
    btnRetryView: $("#btn-retry-view"),
    btnViewThumb: $("#btn-view-thumb"),
    btnViewLocal: $("#btn-view-local"),
    viewLabel: $("#view-label"),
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
  const BG = "#1e293b";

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
  // view lifecycle: only derived images (<= 1024 px per axis)
  // ------------------------------------------------------------------ //
  function currentImage() {
    const images = state.payload.state.images;
    return images.find((im) => im.id === state.selectedImageId) || images[0] || null;
  }

  function localCenterFor(image) {
    if (!state.localCenter) {
      return { cx: Math.round(image.width / 2), cy: Math.round(image.height / 2) };
    }
    return {
      cx: Math.max(0, Math.min(image.width, Math.round(state.localCenter.cx))),
      cy: Math.max(0, Math.min(image.height, Math.round(state.localCenter.cy))),
    };
  }

  function viewKey(image) {
    if (!image) return null;
    if (state.viewKind === VIEW_LOCAL) {
      const c = localCenterFor(image);
      return `${image.id}|${VIEW_LOCAL}|${c.cx},${c.cy}`;
    }
    return `${image.id}|${VIEW_THUMB}`;
  }

  function ensureView(image) {
    if (!image) {
      state.drawing = null;
      state.view = {
        key: null, meta: null, imageEl: null,
        status: "idle", error: "", seq: ++state.seqCounter,
      };
      els.canvas.style.display = "none";
      els.canvasEmpty.style.display = "flex";
      els.viewLabel.textContent = "";
      updateViewChrome();
      return;
    }
    els.canvas.style.display = "block";
    els.canvasEmpty.style.display = "none";
    const key = viewKey(image);
    if (state.view.key !== key) {
      startLoad(image, key);
    } else {
      drawCanvas();
      updateViewChrome();
    }
  }

  function startLoad(image, key) {
    const seq = ++state.seqCounter;
    state.drawing = null;   // an unfinished drag never survives a view change
    state.view = {
      key, meta: null, imageEl: null,
      status: "loading", error: "", seq,
    };
    drawCanvas();           // clears the canvas: no stale image is painted
    updateViewChrome();

    const isLocal = state.viewKind === VIEW_LOCAL;
    const center = localCenterFor(image);
    const base = `/api/images/${encodeURIComponent(image.id)}`;
    const metaUrl = isLocal
      ? `${base}/local.json?cx=${center.cx}&cy=${center.cy}&size=${LOCAL_SIZE}`
      : `${base}/thumb.json`;
    const label = isLocal ? "局部 1:1" : "整图缩略图";

    fetch(metaUrl)
      .then((res) => {
        if (!res.ok) throw new Error(`${label}加载失败 (${res.status})`);
        return res.json();
      })
      .then((meta) => {
        if (!isCurrent(seq, key)) return;
        state.view.meta = meta;
        updateViewChrome();
        const img = new Image();
        img.onload = () => {
          if (!isCurrent(seq, key)) return;   // a newer view won the race
          state.view.imageEl = img;
          state.view.status = "ready";
          drawCanvas();
          updateViewChrome();
        };
        img.onerror = () => {
          if (!isCurrent(seq, key)) return;
          failView(seq, key, `${label}图片加载失败`);
        };
        img.src = meta.url;   // derived PNG only, never /api/raw
      })
      .catch((err) => {
        if (!isCurrent(seq, key)) return;
        failView(seq, key, err.message);
      });
  }

  function isCurrent(seq, key) {
    return state.view.seq === seq && state.view.key === key;
  }

  function failView(seq, key, message) {
    if (!isCurrent(seq, key)) return;
    state.view.imageEl = null;
    state.view.status = "error";
    state.view.error = message;
    drawCanvas();            // clears: keeps saved annotations, shows no image
    updateViewChrome();
  }

  function retryCurrentView() {
    const image = currentImage();
    if (!image) return;
    startLoad(image, viewKey(image));
  }

  function openLocalView(cx, cy) {
    state.localCenter = { cx, cy };
    state.viewKind = VIEW_LOCAL;
    render();
  }

  function updateViewChrome() {
    const image = currentImage();
    const kindLabel = state.viewKind === VIEW_LOCAL ? "局部 1:1" : "整图缩略图";
    els.btnViewThumb.classList.toggle("active", state.viewKind === VIEW_THUMB);
    els.btnViewLocal.classList.toggle("active", state.viewKind === VIEW_LOCAL);

    if (!image) {
      els.viewLabel.textContent = "";
      els.canvasStatus.classList.add("hidden");
      return;
    }
    const meta = state.view.meta;
    if (state.view.status === "ready" && meta) {
      if (state.viewKind === VIEW_LOCAL) {
        els.viewLabel.textContent =
          `局部 1:1 · 原图区域 (${meta.region.x}, ${meta.region.y}) ` +
          `${meta.region.w}×${meta.region.h} · 原图 ${image.width}×${image.height}`;
      } else {
        els.viewLabel.textContent =
          `整图 · 原图 ${image.width}×${image.height} → 派生 ${meta.size.w}×${meta.size.h}`;
      }
    } else if (state.view.status === "loading") {
      els.viewLabel.textContent = `${kindLabel} · 正在加载…`;
    } else if (state.view.status === "error") {
      els.viewLabel.textContent = `${kindLabel} · 加载失败`;
    } else {
      els.viewLabel.textContent = kindLabel;
    }

    const showStatus = state.view.status === "loading" || state.view.status === "error";
    els.canvasStatus.classList.toggle("hidden", !showStatus);
    if (state.view.status === "loading") {
      els.canvasStatusText.textContent = `正在加载${kindLabel}…`;
      els.btnRetryView.classList.add("hidden");
    } else if (state.view.status === "error") {
      els.canvasStatusText.textContent =
        `${kindLabel}加载失败：${state.view.error}（已保存的标注不受影响）`;
      els.btnRetryView.classList.remove("hidden");
    } else {
      els.canvasStatusText.textContent = "";
      els.btnRetryView.classList.add("hidden");
    }
  }

  // ------------------------------------------------------------------ //
  // rendering
  // ------------------------------------------------------------------ //
  function render() {
    const { state: s, solver } = state.payload;
    // roster textarea: only overwrite when not focused to avoid caret jumps
    if (document.activeElement !== els.rosterInput) {
      els.rosterInput.value = s.roster.join("\n");
    }
    els.rosterOptions.innerHTML = s.roster
      .map((n) => `<option value="${escapeHtml(n)}"></option>`).join("");

    // Resolve the selected image first so the tab strip paints the active
    // state on the very first render (when nothing was selected yet).
    const image = currentImage();
    state.selectedImageId = image ? image.id : null;
    renderTabs(s.images);
    ensureView(image);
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

  function drawCanvas() {
    const canvas = els.canvas;
    const view = state.view;
    const image = currentImage();

    if (!image) {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      updateViewChrome();
      return;
    }

    // Until the current view's derivative has loaded, paint nothing but the
    // backdrop: a previous photo/window is never left on the canvas.
    if (view.status !== "ready" || !view.meta || !view.imageEl) {
      if (canvas.width > 0 && canvas.height > 0) {
        ctx.fillStyle = BG;
        ctx.fillRect(0, 0, canvas.width, canvas.height);
      }
      return;
    }

    const meta = view.meta;
    const sx = meta.size.w / meta.region.w;
    const sy = meta.size.h / meta.region.h;
    // Canvas backing store is the derived size, capped at 1024 per axis.
    canvas.width = meta.size.w;
    canvas.height = meta.size.h;
    ctx.drawImage(view.imageEl, 0, 0, canvas.width, canvas.height);

    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, canvas.width, canvas.height);
    ctx.clip();

    for (const face of image.faces) {
      drawRect(toCanvas(face, meta, sx, sy), "rgba(37,99,235,0.9)",
               "rgba(37,99,235,0.18)", face.name);
    }
    for (const crop of image.crops) {
      const bad = crop.status === "invalid";
      drawRect(toCanvas(crop, meta, sx, sy),
        bad ? "rgba(185,28,28,0.95)" : "rgba(21,128,61,0.95)",
        bad ? "rgba(185,28,28,0.15)" : "rgba(21,128,61,0.15)",
        bad ? `✗ ${crop.reason}` : `✓ ${crop.names.join(", ")}`);
    }
    if (state.drawing) {
      const d = state.drawing;
      const r = toCanvas(d, meta, sx, sy);
      ctx.strokeStyle = d.mode === "face" ? "#f59e0b" : "#10b981";
      ctx.setLineDash([6, 4]);
      ctx.lineWidth = 2;
      ctx.strokeRect(r.x, r.y, r.w, r.h);
      ctx.setLineDash([]);
    }
    ctx.restore();
  }

  // Original-pixel rect -> canvas rect for the current view window.
  function toCanvas(rect, meta, sx, sy) {
    return {
      x: (rect.x - meta.region.x) * sx,
      y: (rect.y - meta.region.y) * sy,
      w: rect.w * sx,
      h: rect.h * sy,
    };
  }

  function drawRect(r, stroke, fill, label) {
    ctx.fillStyle = fill;
    ctx.fillRect(r.x, r.y, r.w, r.h);
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 2;
    ctx.strokeRect(r.x, r.y, r.w, r.h);
    ctx.font = "12px sans-serif";
    const tw = ctx.measureText(label).width + 10;
    ctx.fillStyle = stroke;
    ctx.fillRect(r.x, Math.max(0, r.y - 17), tw, 17);
    ctx.fillStyle = "#fff";
    ctx.fillText(label, r.x + 5, Math.max(12, r.y - 5));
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
  // pointer -> original-pixel coordinates (works for both views)
  // ------------------------------------------------------------------ //
  function eventToSource(event) {
    const meta = state.view.meta;
    const image = currentImage();
    if (!meta || !image || state.view.status !== "ready") return null;
    const rect = els.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const canvasX = (event.clientX - rect.left) * (els.canvas.width / rect.width);
    const canvasY = (event.clientY - rect.top) * (els.canvas.height / rect.height);
    const sx = meta.size.w / meta.region.w;
    const sy = meta.size.h / meta.region.h;
    const x = Math.max(0, Math.min(image.width,
      Math.round(meta.region.x + canvasX / sx)));
    const y = Math.max(0, Math.min(image.height,
      Math.round(meta.region.y + canvasY / sy)));
    return { x, y, canvasX, canvasY };
  }

  els.canvas.addEventListener("pointerdown", (event) => {
    if (!currentImage() || state.view.status !== "ready") return;
    const p = eventToSource(event);
    if (!p) return;
    state.drawing = {
      mode: els.mode.value,
      startX: p.x, startY: p.y,
      x: p.x, y: p.y, w: 0, h: 0,
      startCanvasX: p.canvasX, startCanvasY: p.canvasY,
      moved: false,
      pointerId: event.pointerId,
    };
    els.canvas.setPointerCapture(event.pointerId);
  });

  els.canvas.addEventListener("pointermove", (event) => {
    const d = state.drawing;
    if (!d || event.pointerId !== d.pointerId) return;
    const p = eventToSource(event);
    if (!p) return;
    if (Math.hypot(p.canvasX - d.startCanvasX, p.canvasY - d.startCanvasY) > 3) {
      d.moved = true;
    }
    if (!d.moved) return;   // a click stays a click, even if the pointer jitters
    const image = currentImage();
    const x = Math.max(0, Math.min(d.startX, p.x));
    const y = Math.max(0, Math.min(d.startY, p.y));
    d.x = x;
    d.y = y;
    d.w = Math.min(Math.abs(p.x - d.startX), image.width - x);
    d.h = Math.min(Math.abs(p.y - d.startY), image.height - y);
    drawCanvas();
  });

  els.canvas.addEventListener("pointerup", async (event) => {
    const d = state.drawing;
    if (!d || event.pointerId !== d.pointerId) return;
    state.drawing = null;
    const image = currentImage();
    if (!image) return;
    if (!d.moved) {
      handleViewClick(d, image);
      return;
    }
    if (d.w < MIN_DRAG_SOURCE || d.h < MIN_DRAG_SOURCE) {
      drawCanvas();
      return;
    }
    try {
      if (d.mode === "face") {
        const name = els.faceName.value.trim();
        if (!name) { toast("请先在工具栏填写姓名", true); drawCanvas(); return; }
        await api(`/api/images/${image.id}/faces`, {
          method: "POST", json: true,
          body: JSON.stringify({ name, x: d.x, y: d.y, w: d.w, h: d.h }),
        });
      } else {
        if (image.crops.length >= 3) {
          toast("每张原图最多 3 个候选裁切框", true);
          drawCanvas();
          return;
        }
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

  els.canvas.addEventListener("pointercancel", () => {
    state.drawing = null;
    drawCanvas();
  });

  // Click (no drag): thumbnail -> 1:1 window at that point; local -> recentre.
  function handleViewClick(point, image) {
    if (state.viewKind === VIEW_THUMB) {
      openLocalView(point.x, point.y);
      return;
    }
    const center = localCenterFor(image);
    if (center.cx === point.x && center.cy === point.y) return;
    openLocalView(point.x, point.y);
  }

  // ------------------------------------------------------------------ //
  // events
  // ------------------------------------------------------------------ //
  els.btnViewThumb.addEventListener("click", () => {
    state.viewKind = VIEW_THUMB;
    render();
  });

  els.btnViewLocal.addEventListener("click", () => {
    const image = currentImage();
    if (!image) return;
    const center = localCenterFor(image);
    state.viewKind = VIEW_LOCAL;
    state.localCenter = center;
    render();
  });

  els.btnRetryView.addEventListener("click", retryCurrentView);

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
        state.viewKind = VIEW_THUMB;
        state.localCenter = null;
        render();
      } catch (err) { toast(err.message, true); }
      return;
    }
    const li = event.target.closest("li[data-id]");
    if (li) {
      if (li.dataset.id === state.selectedImageId) return;
      state.selectedImageId = li.dataset.id;
      state.viewKind = VIEW_THUMB;   // photo switch starts from the whole image
      state.localCenter = null;
      state.drawing = null;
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
      state.viewKind = VIEW_THUMB;
      state.localCenter = null;
      render();
    } catch (err) { toast(err.message, true); }
  });

  $("#btn-reset").addEventListener("click", async () => {
    if (!confirm("清空全部照片、框和名单？此操作不可恢复。")) return;
    try {
      await api("/api/reset", { method: "POST" });
      state.selectedImageId = null;
      state.localCenter = null;
      state.viewKind = VIEW_THUMB;
      render();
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
