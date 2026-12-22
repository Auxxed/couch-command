"use strict";
// --- PC screen, touchpad & keyboard ------------------------------------------
// Uses a single persistent WebSocket (/api/pc/ws) for both binary screen frames
// and low-latency input, eliminating MJPEG connection leaks and making monitor
// switches instantaneous. Falls back to sequential HTTP requests if WS is offline.

const TAP_MS = 220, TAP_SLOP = 8, DOUBLE_MS = 280;
const pcQueue = [];
let pcBusy = false, pcErrorAt = 0;

const MOVE_KEYS = ["dx", "dy", "wheel", "hwheel"];
let pcCarry = { dx: 0, dy: 0, wheel: 0, hwheel: 0 };
let wsMovePending = { dx: 0, dy: 0, wheel: 0, hwheel: 0 };
let wsMoveRaf = 0;

function pcWsReady() {
  return pcWs && pcWs.readyState === WebSocket.OPEN;
}

function pcWsSendJson(obj) {
  if (!pcWsReady()) return false;
  try {
    pcWs.send(JSON.stringify(obj));
    return true;
  } catch {
    return false;
  }
}

function flushWsMove() {
  wsMoveRaf = 0;
  if (!pcWsReady()) return;
  const out = {};
  let any = false;
  for (const k of MOVE_KEYS) {
    const total = wsMovePending[k] + pcCarry[k];
    const whole = Math.trunc(total);
    wsMovePending[k] = 0;
    pcCarry[k] = total - whole;
    out[k] = whole;
    if (whole) any = true;
  }
  if (any) pcWsSendJson({ type: "move", ...out });
}

function pcSend(path, body) {
  if (pcWsReady()) {
    const kind = path.replace("/api/pc/", "");
    if (kind === "move") {
      for (const k of MOVE_KEYS) wsMovePending[k] += body[k] || 0;
      if (!wsMoveRaf) wsMoveRaf = requestAnimationFrame(flushWsMove);
      return;
    }
    if (wsMoveRaf) {
      cancelAnimationFrame(wsMoveRaf);
      flushWsMove();
    }
    if (pcWsSendJson({ type: kind, ...body })) return;
  }
  const last = pcQueue[pcQueue.length - 1];
  if (path === "/api/pc/move") {
    if (last && last.path === path) for (const k of MOVE_KEYS) last.body[k] += body[k] || 0;
    else pcQueue.push({ path, body: { dx: 0, dy: 0, wheel: 0, hwheel: 0, ...body } });
  } else if (path === "/api/pc/point" && !body.button && last && last.path === path && !last.body.button) {
    last.body = body;
  } else {
    pcQueue.push({ path, body });
  }
  pcPump();
}

const pcMove = (dx, dy, wheel = 0, hwheel = 0) => pcSend("/api/pc/move", { dx, dy, wheel, hwheel });

async function pcPump() {
  if (pcBusy || !pcQueue.length) return;
  const item = pcQueue.shift();
  if (item.path === "/api/pc/move") {
    for (const k of MOVE_KEYS) {
      const total = item.body[k] + pcCarry[k];
      item.body[k] = Math.trunc(total);
      pcCarry[k] = total - item.body[k];
    }
    if (MOVE_KEYS.every((k) => !item.body[k])) return pcPump();
  }
  pcBusy = true;
  try {
    await api(item.path, item.body, 6000);
  } catch (e) {
    if (Date.now() - pcErrorAt > 3000) toast(e.message, true);
    pcErrorAt = Date.now();
    const keep = pcQueue.filter((q) => q.path === "/api/pc/button" && q.body.action === "up");
    pcQueue.length = 0;
    pcQueue.push(...keep);
  }
  pcBusy = false;
  pcPump();
}

// The live screen runs only while you're looking at it: the PC tab, on its Screen view.
let pcView = recall("cc_pc_view", "screen");
const onScreenView = () => tab === "pc" && pcView === "screen";

// --- PC live screen (WebSocket + off-thread canvas rendering) ----------------

let pcMonitors = [];
let pcMonitor = "";
let pcScreenAvail = true;
let pcScreenOn = true;
try { if (localStorage.getItem("cc_pc_screen") === "0") pcScreenOn = false; } catch { /* storage off */ }
let pcHd = false;
try { if (localStorage.getItem("cc_pc_hd") === "1") pcHd = true; } catch { /* storage off */ }
let pcFullscreen = false;
let pcAutoFs = false;
let pcKbOpen = false;
let pcScreenMode = "touch";  // "touch" (direct tap/zoom) or "pad" (relative touchpad in fullscreen)
let pcStreamActive = false;

let pcWs = null;
let pcWsRetryTimer = 0;
let pcWsBackoff = 250;
let pcWatchGen = 0;
let pcWatchingKey = "";
let pcBadgeTimer = 0;
let pcHudTimer = 0;

let scrZoom = 1, scrPanX = 0, scrPanY = 0;
let scrHasFrame = false;
let scrPendingBitmap = null;
let scrDrawRaf = 0;
let scrDecoding = false;
let scrQueuedBuf = null;

const scrCanvas = $("#pc-screen-canvas");
const scrCtx = scrCanvas.getContext("2d", { alpha: false });
const scrStage = $("#pc-screen-stage");
const scrBadge = $("#pc-screen-badge");
const scrMsg = $("#pc-screen-msg");
const scrCard = $("#pc-screen-card");
const liveDot = $("#pc-live-dot");

function currentMonitorObj() {
  return pcMonitors.find((m) => m.name === pcMonitor) || pcMonitors[0] || null;
}

function setLiveDot(mode) {
  liveDot.classList.toggle("live", mode === "live");
  liveDot.classList.toggle("busy", mode === "busy");
}

function showScreenBadge(text, delayMs = 0) {
  clearTimeout(pcBadgeTimer);
  const show = () => {
    scrMsg.textContent = text;
    scrBadge.hidden = false;
  };
  if (delayMs > 0) pcBadgeTimer = setTimeout(show, delayMs);
  else show();
}

function hideScreenBadge() {
  clearTimeout(pcBadgeTimer);
  pcBadgeTimer = 0;
  scrBadge.hidden = true;
}

function updateScreenControls() {
  const show = pcScreenOn && pcScreenAvail;
  scrCard.hidden = !show;
  $("#btn-pc-screen").setAttribute("aria-pressed", String(show));
  $("#btn-pc-hd").hidden = !show;
  $("#btn-pc-hd").setAttribute("aria-pressed", String(pcHd));
  $("#btn-pc-fs").hidden = !show;
  $("#btn-pc-fs-hd").setAttribute("aria-pressed", String(pcHd));
  $("#btn-pc-mode").textContent = pcScreenMode === "pad" ? "Pad" : "Touch";
  $("#btn-pc-mode").classList.toggle("active", pcScreenMode === "pad");
  $("#btn-pc-kb").setAttribute("aria-pressed", String(pcKbOpen));
  $("#btn-pc-fs-kb").setAttribute("aria-pressed", String(pcKbOpen));
  $("#pc-kb-dock").hidden = !pcKbOpen;
  document.body.classList.toggle("pc-kb-open", onScreenView() && pcKbOpen && !pcFullscreen);
  const mon = currentMonitorObj();
  if (mon && mon.width > 0 && mon.height > 0 && !pcFullscreen && !pcKbOpen) {
    scrCard.style.aspectRatio = `${mon.width} / ${mon.height}`;
  } else {
    scrCard.style.aspectRatio = "";
  }
}

function renderPcMonitors() {
  const renderList = (box, cls) => {
    if (!pcMonitors.length) {
      const span = document.createElement("span");
      span.className = "pc-where";
      span.id = box.id === "pc-monitors" ? "pc-where" : "";
      span.textContent = "Pointer on the desk";
      box.replaceChildren(span);
      return;
    }
    box.replaceChildren(...pcMonitors.map((m) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = cls + (m.name === pcMonitor ? " active" : "");
      b.textContent = m.label || m.name;
      b.setAttribute("aria-pressed", String(m.name === pcMonitor));
      b.addEventListener("click", () => selectPcMonitor(m.name));
      return b;
    }));
  };
  renderList($("#pc-monitors"), "pc-mon-pill");
  renderList($("#pc-fs-monitors"), "pc-fs-chip");
  updateScreenControls();
}

function applyMonitorsPayload(r, keepChoice = true) {
  pcMonitors = r.monitors || [];
  pcScreenAvail = r.available !== false;
  if (!keepChoice || !pcMonitor || !pcMonitors.some((m) => m.name === pcMonitor)) {
    pcMonitor = r.active || (pcMonitors[0] && pcMonitors[0].name) || "";
  }
  renderPcMonitors();
  if (!pcScreenAvail) {
    pausePcWatch();
    showScreenBadge("Screen view needs grim on the PC");
    return;
  }
  if (onScreenView() && pcScreenOn && !document.hidden && pcMonitor) {
    const wantKey = `${pcMonitor}:${pcHd ? 1 : 0}`;
    if (!pcStreamActive || pcWatchingKey !== wantKey) {
      sendPcWatch(false);
    }
  }
}

async function loadPcMonitors(keepChoice = true) {
  try {
    const r = await api("/api/pc/monitors");
    applyMonitorsPayload(r, keepChoice);
  } catch (e) {
    if (onScreenView() && pcScreenOn && !scrHasFrame) {
      showScreenBadge(e.message);
    }
  }
}

function sendPcWatch(focus = false) {
  if (!onScreenView() || !pcScreenOn || !pcScreenAvail || document.hidden || $("#app").hidden || !pcMonitor) {
    pausePcWatch();
    return;
  }
  pcStreamActive = true;
  pcWatchGen = (pcWatchGen + 1) >>> 0;
  pcWatchingKey = `${pcMonitor}:${pcHd ? 1 : 0}`;
  scrQueuedBuf = null;
  if (!scrHasFrame) {
    showScreenBadge("Connecting…", 200);
  } else {
    // Keep the existing frame visible while swapping; only show a pill if the swap is slow.
    showScreenBadge("Switching…", 450);
  }
  if (pcWsReady()) {
    pcWsSendJson({ type: "watch", monitor: pcMonitor, hd: pcHd, focus, gen: pcWatchGen });
  } else {
    connectPcWs();
  }
}

function pausePcWatch() {
  pcStreamActive = false;
  pcWatchingKey = "";
  scrQueuedBuf = null;
  hideScreenBadge();
  resetScreenTouch();
  if (pcWsReady()) pcWsSendJson({ type: "pause" });
}

function selectPcMonitor(name) {
  if (!name) return;
  buzz();
  const changed = name !== pcMonitor;
  pcMonitor = name;
  resetScreenZoom();
  renderPcMonitors();
  if (pcFullscreen) showFsHud(true);
  if (pcScreenOn && pcScreenAvail && onScreenView() && !document.hidden) {
    if (changed || !pcStreamActive) {
      sendPcWatch(true);
    } else if (pcWsReady()) {
      pcWsSendJson({ type: "focus", monitor: name });
    } else {
      api("/api/pc/focus", { monitor: name }).catch((e) => toast(e.message, true));
    }
  } else {
    pcSend("/api/pc/focus", { monitor: name });
  }
}

function drawPendingBitmap() {
  scrDrawRaf = 0;
  const bmp = scrPendingBitmap;
  scrPendingBitmap = null;
  if (!bmp) return;
  try {
    const w = bmp.width || bmp.naturalWidth;
    const h = bmp.height || bmp.naturalHeight;
    if (w > 0 && h > 0) {
      if (scrCanvas.width !== w || scrCanvas.height !== h) {
        scrCanvas.width = w;
        scrCanvas.height = h;
      }
      scrCtx.drawImage(bmp, 0, 0);
      scrHasFrame = true;
      scrCanvas.hidden = false;
      hideScreenBadge();
      clampScreenPan();
    }
  } finally {
    if (typeof bmp.close === "function") bmp.close();
  }
}

function decodeImageFallback(blob) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
    img.onerror = (err) => { URL.revokeObjectURL(url); reject(err); };
    img.src = url;
  });
}

function handleBinaryFrame(buf) {
  // Ack before decode. The server stops sending once a couple of frames are
  // unacked, so waiting for JPEG decode stalls the live screen.
  const plan = planBinaryFrame(
    { active: pcStreamActive, decoding: scrDecoding, watchGen: pcWatchGen }, buf);
  if (plan.ack) pcWsSendJson({ type: "ack", gen: plan.gen, seq: plan.seq });
  if (!plan.use) return;
  if (plan.queue) {
    scrQueuedBuf = { buf, gen: plan.gen, seq: plan.seq };
    return;
  }
  decodeAndQueueFrame(buf, plan.gen, plan.seq);
}

async function decodeAndQueueFrame(buf, gen, seq) {
  scrDecoding = true;
  try {
    const blob = new Blob([buf.slice(8)], { type: "image/jpeg" });
    const bmp = typeof createImageBitmap === "function"
      ? await createImageBitmap(blob)
      : await decodeImageFallback(blob);
    if (gen !== pcWatchGen || !pcStreamActive) {
      if (typeof bmp.close === "function") bmp.close();
    } else {
      if (scrPendingBitmap && typeof scrPendingBitmap.close === "function") scrPendingBitmap.close();
      scrPendingBitmap = bmp;
      if (!scrDrawRaf) scrDrawRaf = requestAnimationFrame(drawPendingBitmap);
    }
  } catch {
    // Already acked on arrival. A bad JPEG is dropped.
  } finally {
    scrDecoding = false;
    const next = scrQueuedBuf;
    scrQueuedBuf = null;
    if (next && next.gen === pcWatchGen && pcStreamActive) {
      decodeAndQueueFrame(next.buf, next.gen, next.seq);
    }
  }
}

function connectPcWs() {
  clearTimeout(pcWsRetryTimer);
  if (!onScreenView() || document.hidden || $("#app").hidden) return;
  if (pcWs && (pcWs.readyState === WebSocket.OPEN || pcWs.readyState === WebSocket.CONNECTING)) return;

  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/api/pc/ws`);
  ws.binaryType = "arraybuffer";
  pcWs = ws;
  setLiveDot("busy");

  ws.addEventListener("open", () => {
    if (ws !== pcWs) return;
    pcWsBackoff = 250;
    setLiveDot("live");
    if (pcScreenOn && pcScreenAvail && pcMonitor) {
      sendPcWatch(false);
    }
  });

  ws.addEventListener("message", (ev) => {
    if (ws !== pcWs) return;
    if (ev.data instanceof ArrayBuffer) {
      handleBinaryFrame(ev.data);
      return;
    }
    if (typeof ev.data !== "string") return;
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.type === "monitors") {
      applyMonitorsPayload(msg, !!pcMonitor);
    } else if (msg.type === "watching") {
      if (msg.gen === pcWatchGen && msg.width > 0 && msg.height > 0 && !pcFullscreen && !pcKbOpen) {
        scrCard.style.aspectRatio = `${msg.width} / ${msg.height}`;
      }
    } else if (msg.type === "pointer") {
      const elWhere = $("#pc-where");
      if (elWhere) {
        elWhere.textContent = msg.screen === "tv" ? "Pointer on the TV" : "Pointer on the desk";
        elWhere.classList.toggle("on-tv", msg.screen === "tv");
      }
    } else if (msg.type === "text_result" && msg.skipped) {
      toast(`Typed it, minus ${msg.skipped} character${msg.skipped > 1 ? "s" : ""} the keyboard can't type`);
    } else if (msg.type === "error") {
      if (msg.gen && msg.gen === pcWatchGen) {
        showScreenBadge(msg.error || "Capture error");
        pcWsSendJson({ type: "monitors" });
      } else if (Date.now() - pcErrorAt > 2500) {
        toast(msg.error || "PC error", true);
        pcErrorAt = Date.now();
      }
    }
  });

  ws.addEventListener("close", () => {
    if (ws !== pcWs) return;
    pcWs = null;
    if (!onScreenView() || document.hidden || $("#app").hidden) {
      setLiveDot("off");
      return;
    }
    setLiveDot("busy");
    if (pcScreenOn && pcScreenAvail) {
      showScreenBadge("Reconnecting…", 650);
    }
    const wait = pcWsBackoff;
    pcWsBackoff = Math.min(2000, pcWsBackoff * 2);
    clearTimeout(pcWsRetryTimer);
    pcWsRetryTimer = setTimeout(() => {
      if (onScreenView() && !document.hidden && !$("#app").hidden) connectPcWs();
    }, wait);
  });

  ws.addEventListener("error", () => {
    // close handler runs next and schedules reconnect.
  });
}

function closePcWs() {
  clearTimeout(pcWsRetryTimer);
  pcWsRetryTimer = 0;
  pcStreamActive = false;
  pcWatchingKey = "";
  scrQueuedBuf = null;
  if (scrPendingBitmap && typeof scrPendingBitmap.close === "function") {
    scrPendingBitmap.close();
    scrPendingBitmap = null;
  }
  if (scrDrawRaf) {
    cancelAnimationFrame(scrDrawRaf);
    scrDrawRaf = 0;
  }
  if (wsMoveRaf) {
    cancelAnimationFrame(wsMoveRaf);
    wsMoveRaf = 0;
  }
  const ws = pcWs;
  pcWs = null;
  if (ws) {
    try { ws.close(1000, "bye"); } catch { /* ignore */ }
  }
  setLiveDot("off");
  hideScreenBadge();
  resetScreenTouch();
}

function stopPcScreen() {
  pausePcWatch();
  scrHasFrame = false;
  scrCanvas.hidden = true;
}

// --- Fullscreen, HUD auto-hide, keyboard drawer & orientation ----------------

function showFsHud(autoHide = true) {
  clearTimeout(pcHudTimer);
  document.body.classList.remove("pc-hud-hidden");
  if (pcFullscreen && autoHide && !pcKbOpen) {
    pcHudTimer = setTimeout(() => {
      if (pcFullscreen && !pcKbOpen) document.body.classList.add("pc-hud-hidden");
    }, 3500);
  }
}

function setPcFullscreen(on, fromAuto = false) {
  const want = !!on && pcScreenOn && pcScreenAvail;
  pcFullscreen = want;
  if (!want) {
    pcAutoFs = false;
    pcScreenMode = "touch";
    clearTimeout(pcHudTimer);
    document.body.classList.remove("pc-hud-hidden");
  } else {
    if (!fromAuto) pcAutoFs = false;
    showFsHud(true);
  }
  document.body.classList.toggle("pc-fs", pcFullscreen);
  updateScreenControls();
  resetScreenTouch();
  requestAnimationFrame(clampScreenPan);
}

function setPcKeyboard(open) {
  pcKbOpen = !!open;
  updateScreenControls();
  if (pcKbOpen) {
    if (pcFullscreen) showFsHud(false);
    requestAnimationFrame(() => {
      $("#pc-type-text").focus();
      clampScreenPan();
    });
  } else {
    clearPcMods();
    $("#pc-type-text").blur();
    if (pcFullscreen) showFsHud(true);
    requestAnimationFrame(clampScreenPan);
  }
}

$("#btn-pc-fs-reveal").addEventListener("click", () => { buzz(); showFsHud(true); });
$("#pc-fs-bar").addEventListener("pointerdown", () => { if (pcFullscreen) showFsHud(true); });

$("#btn-pc-screen").addEventListener("click", () => {
  buzz();
  pcScreenOn = !pcScreenOn;
  try { localStorage.setItem("cc_pc_screen", pcScreenOn ? "1" : "0"); } catch { /* storage off */ }
  if (!pcScreenOn) {
    setPcFullscreen(false);
    stopPcScreen();
  } else {
    updateScreenControls();
    if (pcMonitor) sendPcWatch(false);
    else if (pcWsReady()) pcWsSendJson({ type: "monitors" });
    else connectPcWs();
  }
  updateScreenControls();
});

function togglePcHd() {
  buzz();
  pcHd = !pcHd;
  try { localStorage.setItem("cc_pc_hd", pcHd ? "1" : "0"); } catch { /* storage off */ }
  updateScreenControls();
  if (pcStreamActive) sendPcWatch(false);
}

$("#btn-pc-hd").addEventListener("click", togglePcHd);
$("#btn-pc-fs-hd").addEventListener("click", togglePcHd);
$("#btn-pc-fs").addEventListener("click", () => { buzz(); setPcFullscreen(true, false); });
$("#btn-pc-fs-close").addEventListener("click", () => { buzz(); setPcFullscreen(false, false); });
$("#btn-pc-mode").addEventListener("click", () => {
  buzz();
  pcScreenMode = pcScreenMode === "touch" ? "pad" : "touch";
  resetScreenTouch();
  updateScreenControls();
  showFsHud(true);
});
$("#btn-pc-kb").addEventListener("click", () => { buzz(); setPcKeyboard(!pcKbOpen); });
$("#btn-pc-fs-kb").addEventListener("click", () => { buzz(); setPcKeyboard(!pcKbOpen); });
$("#btn-pc-kb-done").addEventListener("click", () => { buzz(); setPcKeyboard(false); });

// Auto-enter fullscreen when rotating phone to landscape on the PC tab.
const landscapeMq = window.matchMedia("(orientation: landscape) and (max-height: 540px)");
function syncLandscapeMode() {
  if (!onScreenView() || !pcScreenOn || !pcScreenAvail) return;
  if (landscapeMq.matches && !pcFullscreen) {
    pcAutoFs = true;
    setPcFullscreen(true, true);
  } else if (!landscapeMq.matches && pcFullscreen && pcAutoFs) {
    setPcFullscreen(false, false);
  }
}
if (landscapeMq.addEventListener) landscapeMq.addEventListener("change", syncLandscapeMode);
else if (landscapeMq.addListener) landscapeMq.addListener(syncLandscapeMode);

// Keep the screen + keyboard dock flush above mobile soft keyboards.
function syncVisualViewport() {
  if (!window.visualViewport) return;
  const h = Math.round(window.visualViewport.height);
  if (onScreenView() && h > 150) {
    document.documentElement.style.setProperty("--vvh", `${h}px`);
    if (pcStreamActive) requestAnimationFrame(clampScreenPan);
  } else {
    document.documentElement.style.removeProperty("--vvh");
  }
}
if (window.visualViewport) {
  window.visualViewport.addEventListener("resize", syncVisualViewport);
}

// --- Screen zoom, pan & direct touch -----------------------------------------

function screenMetrics() {
  const rect = scrStage.getBoundingClientRect();
  const mon = currentMonitorObj();
  const natW = scrCanvas.width || (mon && mon.width) || 16;
  const natH = scrCanvas.height || (mon && mon.height) || 9;
  const stageW = rect.width || 1, stageH = rect.height || 1;
  const imgRatio = natW / natH;
  const stageRatio = stageW / stageH;
  let drawW, drawH, offX, offY;
  if (imgRatio > stageRatio) {
    drawW = stageW;
    drawH = stageW / imgRatio;
    offX = 0;
    offY = (stageH - drawH) / 2;
  } else {
    drawH = stageH;
    drawW = stageH * imgRatio;
    offX = (stageW - drawW) / 2;
    offY = 0;
  }
  return { rect, stageW, stageH, drawW, drawH, offX, offY };
}

function applyScreenTransform() {
  scrCanvas.style.transform = `translate3d(${scrPanX}px, ${scrPanY}px, 0) scale(${scrZoom})`;
  $("#btn-pc-zoom-reset").hidden = scrZoom <= 1.03;
  if (scrZoom > 1.03) $("#btn-pc-zoom-reset").textContent = `${scrZoom.toFixed(1)}× · Reset`;
}

function clampScreenPan() {
  if (scrZoom <= 1.01) {
    scrZoom = 1;
    scrPanX = 0;
    scrPanY = 0;
    applyScreenTransform();
    return;
  }
  const { stageW, stageH, drawW, drawH, offX, offY } = screenMetrics();
  const scaledW = drawW * scrZoom, scaledH = drawH * scrZoom;
  if (scaledW <= stageW) {
    scrPanX = stageW / 2 - (offX + drawW / 2) * scrZoom;
  } else {
    const minX = stageW - (offX + drawW) * scrZoom;
    const maxX = -offX * scrZoom;
    scrPanX = Math.max(minX, Math.min(maxX, scrPanX));
  }
  if (scaledH <= stageH) {
    scrPanY = stageH / 2 - (offY + drawH / 2) * scrZoom;
  } else {
    const minY = stageH - (offY + drawH) * scrZoom;
    const maxY = -offY * scrZoom;
    scrPanY = Math.max(minY, Math.min(maxY, scrPanY));
  }
  applyScreenTransform();
}

function resetScreenZoom() {
  scrZoom = 1;
  scrPanX = 0;
  scrPanY = 0;
  applyScreenTransform();
}

$("#btn-pc-zoom-reset").addEventListener("click", (e) => {
  e.stopPropagation();
  buzz();
  resetScreenZoom();
});

window.addEventListener("resize", () => {
  if (onScreenView() && pcStreamActive) clampScreenPan();
});

function screenNormalized(clientX, clientY) {
  const { rect, drawW, drawH, offX, offY } = screenMetrics();
  const sx = clientX - rect.left;
  const sy = clientY - rect.top;
  const ux = (sx - scrPanX) / scrZoom;
  const uy = (sy - scrPanY) / scrZoom;
  const margin = 14 / scrZoom;
  if (ux < offX - margin || ux > offX + drawW + margin || uy < offY - margin || uy > offY + drawH + margin) {
    return null;
  }
  return {
    x: Math.max(0, Math.min(1, (ux - offX) / drawW)),
    y: Math.max(0, Math.min(1, (uy - offY) / drawH)),
    sx, sy,
  };
}

let tapDotTimer = 0;
function showTapDot(sx, sy, right = false) {
  const dot = $("#pc-tap-dot");
  dot.classList.toggle("right", right);
  dot.style.left = `${sx}px`;
  dot.style.top = `${sy}px`;
  dot.hidden = false;
  dot.style.animation = "none";
  void dot.offsetWidth;
  dot.style.animation = "";
  clearTimeout(tapDotTimer);
  tapDotTimer = setTimeout(() => { dot.hidden = true; }, 340);
}

let holdRingDelay = 0;
function startHoldRing(sx, sy) {
  stopHoldRing();
  holdRingDelay = setTimeout(() => {
    holdRingDelay = 0;
    const ring = $("#pc-hold-ring");
    ring.style.left = `${sx}px`;
    ring.style.top = `${sy}px`;
    ring.hidden = false;
    ring.style.animation = "none";
    void ring.offsetWidth;
    ring.style.animation = "";
  }, 110);
}
function stopHoldRing() {
  clearTimeout(holdRingDelay);
  holdRingDelay = 0;
  $("#pc-hold-ring").hidden = true;
}

const scrFingers = new Map();
let scrStart = 0, scrMaxFingers = 0, scrTravel = 0, scrLongTimer = 0, scrLongFired = false;
let scrPinchDist = 0, scrPinchStartDist = 0, scrPinchMid = null, scrTwoMode = "";
let scrLastTap = 0, scrDragging = false, scrHoverAt = 0;

function resetScreenTouch() {
  clearTimeout(scrLongTimer);
  scrLongTimer = 0;
  scrLongFired = false;
  stopHoldRing();
  if (scrDragging) {
    scrDragging = false;
    pcSend("/api/pc/button", { button: "left", action: "up" });
  }
  scrFingers.clear();
  scrPinchDist = 0;
  scrPinchStartDist = 0;
  scrPinchMid = null;
  scrTwoMode = "";
}

scrStage.addEventListener("pointerdown", (e) => {
  if (!pcMonitor || !pcStreamActive) return;
  e.preventDefault();
  scrStage.setPointerCapture(e.pointerId);
  if (pcFullscreen && !document.body.classList.contains("pc-hud-hidden") && !pcKbOpen) {
    showFsHud(true);
  }
  if (!scrFingers.size) {
    scrStart = e.timeStamp;
    scrMaxFingers = 0;
    scrTravel = 0;
    scrLongFired = false;
    if (pcScreenMode === "pad" && pcFullscreen && e.timeStamp - scrLastTap < DOUBLE_MS) {
      scrDragging = true;
      pcSend("/api/pc/button", { button: "left", action: "down" });
    }
  }
  scrFingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
  scrMaxFingers = Math.max(scrMaxFingers, scrFingers.size);

  if (scrFingers.size === 1 && !(pcScreenMode === "pad" && pcFullscreen)) {
    const startX = e.clientX, startY = e.clientY;
    const pt0 = screenNormalized(startX, startY);
    if (pt0) startHoldRing(pt0.sx, pt0.sy);
    clearTimeout(scrLongTimer);
    scrLongTimer = setTimeout(() => {
      scrLongTimer = 0;
      stopHoldRing();
      if (scrFingers.size !== 1 || scrTravel > 10) return;
      const pt = screenNormalized(startX, startY);
      if (!pt) return;
      scrLongFired = true;
      if (navigator.vibrate) navigator.vibrate(18);
      showTapDot(pt.sx, pt.sy, true);
      pcSend("/api/pc/point", { monitor: pcMonitor, x: pt.x, y: pt.y, button: "right", action: "click" });
    }, 440);
  } else {
    clearTimeout(scrLongTimer);
    scrLongTimer = 0;
    stopHoldRing();
    if (scrFingers.size === 2 && !(pcScreenMode === "pad" && pcFullscreen)) {
      const [a, b] = [...scrFingers.values()];
      scrPinchDist = Math.hypot(b.x - a.x, b.y - a.y) || 1;
      scrPinchStartDist = scrPinchDist;
      scrPinchMid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      scrTwoMode = scrZoom > 1.03 ? "zoom" : "";
    }
  }
});

scrStage.addEventListener("pointermove", (e) => {
  const f = scrFingers.get(e.pointerId);
  if (!f) return;
  e.preventDefault();
  const dx = e.clientX - f.x, dy = e.clientY - f.y;
  f.x = e.clientX;
  f.y = e.clientY;
  scrTravel += Math.hypot(dx, dy);
  if (scrTravel > 10) {
    clearTimeout(scrLongTimer);
    scrLongTimer = 0;
    stopHoldRing();
  }

  // Fullscreen Pad mode: whole screen acts like a large native touchpad.
  if (pcScreenMode === "pad" && pcFullscreen) {
    if (scrFingers.size >= 2) {
      if (e.pointerId !== scrFingers.keys().next().value) return;
      pcMove(0, 0, dy * 5, -dx * 5);
      return;
    }
    const speed = Math.hypot(dx, dy);
    const gain = 2.2 + Math.min(speed / 6, 2.8);
    pcMove(dx * gain, dy * gain);
    return;
  }

  // Touch mode: 2 fingers either pinch-zoom/pan or (at 1x parallel drag) scroll smoothly.
  if (scrFingers.size === 2) {
    const [a, b] = [...scrFingers.values()];
    const dist = Math.hypot(b.x - a.x, b.y - a.y) || 1;
    const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
    if (scrPinchDist > 0 && scrPinchMid) {
      const midDx = mid.x - scrPinchMid.x;
      const midDy = mid.y - scrPinchMid.y;
      if (!scrTwoMode) {
        if (Math.abs(dist - scrPinchStartDist) >= 20) scrTwoMode = "zoom";
        else if (Math.hypot(midDx, midDy) >= 8) scrTwoMode = "scroll";
      }
      if (scrTwoMode === "scroll") {
        pcMove(0, 0, midDy * 4.5, -midDx * 4.5);
      } else if (scrTwoMode === "zoom") {
        const rect = scrStage.getBoundingClientRect();
        const oldMidX = scrPinchMid.x - rect.left;
        const oldMidY = scrPinchMid.y - rect.top;
        const newMidX = mid.x - rect.left;
        const newMidY = mid.y - rect.top;
        const ux = (oldMidX - scrPanX) / scrZoom;
        const uy = (oldMidY - scrPanY) / scrZoom;
        scrZoom = Math.max(1, Math.min(5, scrZoom * (dist / scrPinchDist)));
        scrPanX = newMidX - ux * scrZoom;
        scrPanY = newMidY - uy * scrZoom;
        clampScreenPan();
      }
    }
    scrPinchDist = dist;
    scrPinchMid = mid;
    return;
  }

  if (scrFingers.size === 1 && !scrLongFired) {
    if (scrZoom > 1.03) {
      scrPanX += dx;
      scrPanY += dy;
      clampScreenPan();
    } else if (scrTravel > 10 && e.timeStamp - scrHoverAt > 30) {
      const pt = screenNormalized(e.clientX, e.clientY);
      if (pt) {
        scrHoverAt = e.timeStamp;
        pcSend("/api/pc/point", { monitor: pcMonitor, x: pt.x, y: pt.y });
      }
    }
  }
});

function scrFingerUp(e) {
  if (!scrFingers.delete(e.pointerId)) return;
  clearTimeout(scrLongTimer);
  scrLongTimer = 0;
  stopHoldRing();
  if (scrFingers.size < 2) {
    scrPinchDist = 0;
    scrPinchStartDist = 0;
    scrPinchMid = null;
    scrTwoMode = "";
  }
  if (scrFingers.size) return;

  if (pcScreenMode === "pad" && pcFullscreen) {
    const quick = e.timeStamp - scrStart < TAP_MS && scrTravel < TAP_SLOP * scrMaxFingers;
    if (scrDragging) {
      scrDragging = false;
      pcSend("/api/pc/button", { button: "left", action: "up" });
      scrLastTap = 0;
      return;
    }
    if (e.type === "pointerup" && quick) {
      buzz();
      pcSend("/api/pc/button", { button: scrMaxFingers >= 2 ? "right" : "left", action: "click" });
      scrLastTap = scrMaxFingers >= 2 ? 0 : e.timeStamp;
    }
    return;
  }

  // Two-finger quick tap in touch mode = instant right-click.
  if (e.type === "pointerup" && !scrLongFired && scrMaxFingers === 2 && scrTravel < 18 && e.timeStamp - scrStart < 260) {
    const pt = screenNormalized(e.clientX, e.clientY);
    if (pt) {
      buzz();
      showTapDot(pt.sx, pt.sy, true);
      pcSend("/api/pc/point", { monitor: pcMonitor, x: pt.x, y: pt.y, button: "right", action: "click" });
    }
    return;
  }

  if (e.type === "pointerup" && !scrLongFired && scrMaxFingers === 1 && scrTravel < 12 && e.timeStamp - scrStart < 450) {
    const pt = screenNormalized(e.clientX, e.clientY);
    if (pt) {
      buzz();
      showTapDot(pt.sx, pt.sy, false);
      pcSend("/api/pc/point", { monitor: pcMonitor, x: pt.x, y: pt.y, button: "left", action: "click" });
    }
  }
}
scrStage.addEventListener("pointerup", scrFingerUp);
scrStage.addEventListener("pointercancel", scrFingerUp);
scrStage.addEventListener("contextmenu", (e) => e.preventDefault());

async function enterPcTab() {
  pcMonitor = "";
  updateScreenControls();
  syncVisualViewport();
  await pointerHere(true);
  if (!onScreenView()) return;
  connectPcWs();
  syncLandscapeMode();
}

function leavePcTab(signedIn = true) {
  setPcKeyboard(false);
  setPcFullscreen(false);
  closePcWs();
  scrHasFrame = false;
  scrCanvas.hidden = true;
  resetTouchpad();
  clearPcMods();
  document.documentElement.style.removeProperty("--vvh");
  if (signedIn) pointerHere(false);
}

async function pointerHere(on) {
  try {
    const r = await api("/api/pc/pointer", { tv: on });
    if (on) {
      const elWhere = $("#pc-where");
      if (elWhere) {
        elWhere.textContent = r.screen === "tv" ? "Pointer on the TV" : "Pointer on the desk";
        elWhere.classList.toggle("on-tv", r.screen === "tv");
      }
    }
  } catch (e) {
    if (on) toast(e.message, true);
  }
}

function resetTouchpad() {
  fingers.clear();
  dragging = false;
  lastTap = 0;
  pad.classList.remove("touching");
  $$(".tp-buttons button.down").forEach((b) => b.classList.remove("down"));
}

document.addEventListener("visibilitychange", () => {
  if (onScreenView() && !$("#app").hidden) {
    if (document.hidden) {
      resetTouchpad();
      closePcWs();
      pointerHere(false);
    } else {
      pointerHere(true).then(() => {
        if (onScreenView() && !document.hidden) connectPcWs();
      });
    }
  }
});

window.addEventListener("online", () => {
  if (onScreenView() && !document.hidden && !$("#app").hidden) {
    pcWsBackoff = 250;
    connectPcWs();
  }
});

const pad = $("#touchpad");
const fingers = new Map();       // pointerId -> last {x, y}
let touchStart = 0, maxFingers = 0, travel = 0, lastTap = 0, dragging = false;

pad.addEventListener("pointerdown", (e) => {
  e.preventDefault();
  pad.setPointerCapture(e.pointerId);
  if (!fingers.size) {
    touchStart = e.timeStamp;
    maxFingers = 0;
    travel = 0;
    // Tap, then touch again and hold: drag with the left button down.
    if (e.timeStamp - lastTap < DOUBLE_MS) {
      dragging = true;
      pcSend("/api/pc/button", { button: "left", action: "down" });
    }
  }
  fingers.set(e.pointerId, { x: e.clientX, y: e.clientY });
  maxFingers = Math.max(maxFingers, fingers.size);
  pad.classList.add("touching");
});

pad.addEventListener("pointermove", (e) => {
  const f = fingers.get(e.pointerId);
  if (!f) return;
  e.preventDefault();
  const dx = e.clientX - f.x, dy = e.clientY - f.y;
  f.x = e.clientX;
  f.y = e.clientY;
  travel += Math.hypot(dx, dy);
  if (fingers.size >= 2) {
    if (e.pointerId !== fingers.keys().next().value) return;
    pcMove(0, 0, dy * 5, -dx * 5);
    return;
  }
  const speed = Math.hypot(dx, dy);
  const gain = 2.2 + Math.min(speed / 6, 2.8);
  pcMove(dx * gain, dy * gain);
});

function fingerUp(e) {
  if (!fingers.delete(e.pointerId)) return;
  if (fingers.size) return;
  pad.classList.remove("touching");
  const quick = e.timeStamp - touchStart < TAP_MS && travel < TAP_SLOP * maxFingers;
  if (dragging) {
    dragging = false;
    pcSend("/api/pc/button", { button: "left", action: "up" });
    lastTap = 0;
    return;
  }
  if (e.type === "pointerup" && quick) {
    buzz();
    pcSend("/api/pc/button", { button: maxFingers >= 2 ? "right" : "left", action: "click" });
    lastTap = maxFingers >= 2 ? 0 : e.timeStamp;
  }
}
pad.addEventListener("pointerup", fingerUp);
pad.addEventListener("pointercancel", fingerUp);
pad.addEventListener("contextmenu", (e) => e.preventDefault());

$$(".tp-buttons button").forEach((b) => {
  const button = b.dataset.pcbtn;
  b.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    buzz();
    b.setPointerCapture(e.pointerId);
    b.classList.add("down");
    pcSend("/api/pc/button", { button, action: "down" });
  });
  const up = () => {
    if (!b.classList.contains("down")) return;
    b.classList.remove("down");
    pcSend("/api/pc/button", { button, action: "up" });
  };
  b.addEventListener("pointerup", up);
  b.addEventListener("pointercancel", up);
  b.addEventListener("contextmenu", (e) => e.preventDefault());
});

const pcMods = new Set();
function clearPcMods() {
  pcMods.clear();
  $$(".pc-mod").forEach((b) => b.setAttribute("aria-pressed", "false"));
}

function handlePcKeyClick(e) {
  const modBtn = e.target.closest("[data-pcmod]");
  if (modBtn) {
    buzz();
    const m = modBtn.dataset.pcmod;
    if (pcMods.has(m)) pcMods.delete(m);
    else pcMods.add(m);
    modBtn.setAttribute("aria-pressed", String(pcMods.has(m)));
    return;
  }
  const b = e.target.closest("[data-pckey]");
  if (!b) return;
  buzz();
  const payload = { key: b.dataset.pckey };
  if (pcMods.size) {
    payload.mods = [...pcMods];
    clearPcMods();
  }
  pcSend("/api/pc/key", payload);
}

$("#pc-quickbar").addEventListener("click", handlePcKeyClick);
$("#pc-kb-dock").addEventListener("click", handlePcKeyClick);

// Backspace on an empty input sends a real PC Backspace key — feels native on phone keyboards.
$("#pc-type-text").addEventListener("keydown", (e) => {
  if (e.key === "Backspace" && !e.currentTarget.value) {
    e.preventDefault();
    buzz();
    pcSend("/api/pc/key", { key: "backspace" });
  }
});

$("#pc-type-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#pc-type-text");
  const text = input.value;
  if (!text) {
    const payload = { key: "enter" };
    if (pcMods.size) {
      payload.mods = [...pcMods];
      clearPcMods();
    }
    pcSend("/api/pc/key", payload);
    return;
  }
  buzz();
  if (pcMods.size && text.length === 1) {
    const mods = [...pcMods];
    clearPcMods();
    pcSend("/api/pc/key", { key: text, mods });
    input.value = "";
    return;
  }
  clearPcMods();
  if (pcWsReady()) {
    pcSend("/api/pc/text", { text });
    input.value = "";
    return;
  }
  try {
    const r = await api("/api/pc/text", { text });
    input.value = "";
    if (r.skipped) toast(`Typed it, minus ${r.skipped} character${r.skipped > 1 ? "s" : ""} the keyboard can't type`);
  } catch (err) {
    toast(err.message, true);
  }
});
