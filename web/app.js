"use strict";

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

let state = null;
let bed = null;
let bedNP = null;
let bedNPTimer = 0;
let games = [];
let gameFilter = "all";
let streamApp = "";
let streamAppsKey = "";
let pendingShareUrl = "";

// Which room the remote drives: the living room (LG TV + Streamer + PC) or the
// bedroom (onn box on the Roku TV). Remembered per phone.
let room = "living";
try { if (localStorage.getItem("cc_room") === "bedroom") room = "bedroom"; } catch { /* private mode */ }
const bedroom = () => room === "bedroom";
let pollTimer = 0;
let refreshSeq = 0;
let lastJobAt = 0;

// --- api ---------------------------------------------------------------------

async function api(path, body) {
  const opts = body === undefined
    ? { credentials: "same-origin" }
    : { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Couch": "1" },
        body: JSON.stringify(body) };
  let res;
  try {
    res = await fetch(path, opts);
  } catch {
    throw new Error("Can't reach the PC");
  }
  const data = await res.json().catch(() => ({ ok: false, error: "Bad answer from the PC" }));
  if (res.status === 401) {
    showLogin();
    throw new Error("Sign in first");
  }
  if (!res.ok || data.ok === false) throw new Error(data.error || `Error ${res.status}`);
  return data;
}

async function act(path, body, okText) {
  buzz();
  try {
    const data = await api(path, body);
    if (okText) toast(okText);
    setTimeout(refresh, 250);
    return data;
  } catch (e) {
    toast(e.message, true);
    return null;
  }
}

function buzz() {
  if (navigator.vibrate) navigator.vibrate(8);
}

let toastTimer = 0;
function toast(text, bad = false) {
  const el = $("#toast");
  el.textContent = text;
  el.classList.toggle("bad", bad);
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, bad ? 4000 : 2200);
}

// --- sign in -----------------------------------------------------------------

let pin = "";

function showLogin() {
  stopPolling();
  if (typeof leavePcTab === "function") {
    leavePcTab();
  }
  document.body.classList.remove("pc-tab-open", "pc-kb-open", "pc-fs", "pc-hud-hidden");
  $("#app").hidden = true;
  $("#login").hidden = false;
  pin = "";
  drawPin();
}

function drawPin() {
  $$("#pin-dots i").forEach((dot, i) => dot.classList.toggle("on", i < pin.length));
}

async function pressDigit(d) {
  buzz();
  $("#pin-error").textContent = "";
  if (d === "del") pin = pin.slice(0, -1);
  else if (pin.length < 4) pin += d;
  drawPin();
  if (pin.length !== 4) return;
  try {
    await api("/api/login", { pin });
    startApp();
  } catch (e) {
    $("#pin-error").textContent = e.message;
    const dots = $("#pin-dots");
    dots.classList.remove("shake");
    void dots.offsetWidth;
    dots.classList.add("shake");
    if (navigator.vibrate) navigator.vibrate([30, 40, 30]);
    pin = "";
    setTimeout(drawPin, 300);
  }
}

$("#pinpad").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b) pressDigit(b.dataset.d);
});
document.addEventListener("keydown", (e) => {
  if ($("#login").hidden) return;
  if (/^\d$/.test(e.key)) pressDigit(e.key);
  else if (e.key === "Backspace") pressDigit("del");
});

// --- state -------------------------------------------------------------------

async function refresh() {
  clearTimeout(pollTimer);
  const seq = ++refreshSeq;
  try {
    if (bedroom()) {
      const next = await api("/api/bedroom");
      if (seq !== refreshSeq) return;
      bed = next;
      if (bedroom()) renderBedroom();
    } else {
      const next = await api("/api/state");
      if (seq !== refreshSeq) return;
      state = next;
      if (!bedroom()) render();
    }
  } catch (e) {
    if (seq !== refreshSeq || $("#app").hidden) return;
    $("#status-dot").className = "dot";
    $("#status-text").textContent = e.message;
  }
  if (seq === refreshSeq) schedule();
}

function schedule() {
  clearTimeout(pollTimer);
  if (document.hidden || $("#app").hidden) return;
  const cur = bedroom() ? bed : state;
  const busy = cur && cur.job && cur.job.running;
  pollTimer = setTimeout(refresh, busy ? 700 : 2500);
}

function stopPolling() {
  clearTimeout(pollTimer);
  clearTimeout(bedNPTimer);
  stopPeak();
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    stopPolling();
  } else if (!$("#app").hidden) {
    refresh();
    pollPeak();
    if (bedroom()) pollBedNP();
  }
});

function inputName(id) {
  if (!state) return id;
  if (id === state.inputs.streamer) return "Streamer";
  if (state.inputs.ps5 && id === state.inputs.ps5 && !state.tvDisplay) return "PS5";
  if (id === state.inputs.pc) return "PC";
  if (state.inputs.ps5 && id === state.inputs.ps5) return "PS5";
  const found = (state.tv.inputs || []).find((d) => d.id === id);
  return found ? found.label : id;
}

function render() {
  const tv = state.tv || {};
  const on = tv.online && tv.power === "Active";

  showRoom();
  $("#status-dot").className = on ? "dot on" : "dot";
  $("#status-text").textContent = on
    ? `TV on · ${tv.input ? inputName(tv.input) : "—"}`
    : tv.online ? "TV screen off" : "TV off";
  renderPowerSwitch(on);

  const vol = $("#vol-read");
  vol.textContent = on && tv.volume != null ? String(tv.volume) : "··";
  $(".controls").classList.toggle("off", !on);
  vol.classList.toggle("muted", !!tv.muted);

  const pcIsPs5 = state.inputs.ps5 && state.inputs.ps5 === state.inputs.pc && !state.tvDisplay;
  $$("#inputs button").forEach((b) => {
    const key = b.dataset.input;
    b.classList.toggle("active", on && state.inputs[key] === tv.input && !(key === "pc" && pcIsPs5));
  });
  if (!$("#input-sheet").hidden) renderInputList();
  if (!$("#tv-sheet").hidden) renderTvControls();
  renderNowPlaying((tv.streamer && tv.streamer.nowPlaying) || null);
  renderGameNight();
}

function renderGameNight() {
  const bedOn = bedroom();
  const src = bedOn ? bed : state;
  if (!src) return;
  const job = src.job || {};
  const running = !!job.running;
  const cable = !bedOn && !!src.tvDisplay;
  const streamed = bedOn || src.gameNight === "stream";
  const stream = !!src.stream;
  const sRoom = src.streamRoom || "";
  const streamHere = stream && (bedOn ? sRoom !== "living" : sRoom !== "bedroom");
  const streamOther = stream && !streamHere;
  const activeHere = cable || streamHere;
  const canEnd = activeHere || streamOther;

  if (!bedOn) {
    if (!toggleBusy) $("#tg-couch").setAttribute("aria-pressed", String(cable));
    $("#tg-couch").disabled = running;
  }

  // Game Night pill in the top bar: works in both rooms.
  const pill = $("#gn-pill");
  pill.classList.toggle("on", activeHere && !running);
  pill.classList.toggle("busy", running);
  $("#gn-label").textContent = running
    ? job.step + "…"
    : activeHere ? (bedOn ? "Streaming" : "Game Night on")
    : streamOther ? (bedOn ? "Living room" : "Bedroom stream")
    : "Game Night";

  // Stream app picker (e.g. Steam / Desktop)
  const apps = src.streamApps || [];
  const appsBox = $("#gn-apps");
  const showApps = streamed && apps.length > 1;
  appsBox.hidden = !showApps;
  if (showApps) {
    if (!streamApp || !apps.includes(streamApp)) streamApp = apps[0];
    const key = apps.join("\0") + "\0" + streamApp;
    if (key !== streamAppsKey) {
      streamAppsKey = key;
      appsBox.replaceChildren(...apps.map((name) => {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = name;
        b.classList.toggle("active", name === streamApp);
        b.setAttribute("aria-pressed", String(name === streamApp));
        b.addEventListener("click", () => {
          buzz();
          streamApp = name;
          renderGameNight();
        });
        return b;
      }));
    }
  }

  // Game Night sheet
  $("#progress").hidden = !running;
  $("#btn-night").disabled = running;
  $("#btn-desk").disabled = running;
  $("#btn-desk-off").disabled = running;
  $("#btn-party").disabled = running;
  const hasCable = !bedOn && !!(src.tvCable || cable);
  $("#btn-party").hidden = bedOn;
  $("#tg-couch").hidden = !hasCable;
  $("#gn-end-row").hidden = !canEnd || running;
  $("#btn-desk").textContent = bedOn ? "End stream" : "Back to desk";
  if (running) {
    $("#scene-title").textContent = job.name;
    $("#scene-sub").textContent = job.step + "…";
  } else {
    const label = streamApp || "Steam";
    if (bedOn) {
      $("#scene-title").textContent = activeHere ? "Bedroom stream is on" : "Bedroom Game Night";
      $("#scene-sub").textContent = activeHere
        ? "Streaming the PC to the bedroom onn. Pick a game in Games."
        : streamOther
          ? "A stream is active in the living room. Moving it here closes that one first."
          : `Wakes the bedroom TV and streams ${label} to the onn over Moonlight.`;
      $("#btn-night").textContent = activeHere ? "Reconnect stream" : streamOther ? "Move stream here" : `Stream ${label} to Bedroom`;
    } else {
      $("#scene-title").textContent = activeHere ? "Game Night is on" : "Game Night";
      $("#scene-sub").textContent = activeHere
        ? (streamHere ? "Streaming the PC to the TV. Pick a game in Games." : "The PC is on the TV. Pick a game in Games, or open Big Picture.")
        : streamOther
          ? "A stream is active in the bedroom. Starting here moves it to the living room."
          : streamed
            ? `Wakes the TV and streams ${label} from the PC to the Streamer. No cable.`
            : "Wakes the TV, puts the PC and sound on it, opens Big Picture.";
      $("#btn-night").textContent = streamHere ? "Reconnect stream"
        : streamOther ? "Move stream here"
        : activeHere ? "Open Big Picture" : "Start Game Night";
    }
    if (job.at && job.at !== lastJobAt) {
      if (lastJobAt) toast(job.error ? `${job.name} failed: ${job.error}` : `${job.name}: done`, !!job.error);
      lastJobAt = job.at;
    }
  }
}

function renderNowPlaying(np) {
  const box = $("#now-playing");
  if (!np || !np.app) {
    box.hidden = true;
    return;
  }
  const appLabel = np.appName || np.app.split(".").slice(-1)[0];
  const stateLabel = np.state === "paused" ? "Paused" : "Playing";
  $("#np-app").textContent = `${appLabel} · ${stateLabel}`;
  $("#np-title").textContent = np.title || appLabel;
  const artist = $("#np-artist");
  artist.textContent = np.artist || "";
  artist.hidden = !np.artist;
  box.hidden = false;
}

async function pollBedNP() {
  clearTimeout(bedNPTimer);
  if (document.hidden || $("#app").hidden || !bedroom()) return;
  const onn = bed && bed.onn;
  if (onn && onn.connected && onn.on === true) {
    try {
      const data = await api("/api/bedroom/nowplaying");
      if (bedroom()) {
        bedNP = data.nowPlaying || null;
        renderNowPlaying(bedNP);
      }
    } catch { /* quiet */ }
  } else {
    bedNP = null;
    if (bedroom()) renderNowPlaying(null);
  }
  if (!document.hidden && !$("#app").hidden && bedroom()) {
    bedNPTimer = setTimeout(pollBedNP, 5000);
  }
}

// --- bedroom -----------------------------------------------------------------

// Parts that belong to one room only.
function showRoom() {
  const bedOn = bedroom();
  $$("#rooms button").forEach((b) => {
    const mine = b.dataset.room === room;
    b.classList.toggle("active", mine);
    b.setAttribute("aria-pressed", String(mine));
  });
  $("#inputs").hidden = bedOn;
  $("#bed-inputs").hidden = !bedOn || !(bed && bed.tv && bed.tv.keys);
  if (!bedOn) $(".controls").classList.remove("solo");
  $("#gn-pill").hidden = false;
  $("#btn-input").hidden = bedOn;
  $("#btn-tv-controls").hidden = bedOn;
  $("#btn-findremote").hidden = bedOn;
  if (bedOn) {
    closeInputs();
    closeTvControls();
  }
  $("#apps-title").textContent = bedOn ? "Bedroom onn apps" : "Streamer apps";
  $("#type-text").placeholder = bedOn ? "Type or paste a link for bedroom…" : "Type or paste a link…";
}

function renderBedroom() {
  showRoom();
  const onn = bed.onn || {};
  const tv = bed.tv || {};
  const tvOn = tv.online && tv.power === "PowerOn";
  const onnOn = onn.connected && onn.on === true;
  const showing = onnOn && onn.appName ? onn.appName : "onn";
  let text;
  if (!onn.paired && !tv.online) text = "Bedroom: onn not paired yet";
  else if (tvOn) text = tv.onOnn || !tv.app ? `Bedroom · ${showing}` : `Bedroom · ${tv.appName}`;
  else if (tv.online) text = "Bedroom TV off";
  else if (onn.connected) text = onnOn ? `Bedroom · ${showing}` : "Bedroom onn asleep";
  else text = onn.error ? `Bedroom: ${onn.error}` : "Bedroom TV off";
  const lit = tvOn || (!tv.online && onnOn);
  $("#status-dot").className = lit ? "dot on" : "dot";
  $("#status-text").textContent = text;
  renderPowerSwitch(lit);

  // The Roku TV doesn't report its volume, so the middle button is just mute.
  const vol = $("#vol-read");
  if (!vol.querySelector("svg")) vol.replaceChildren(speaker());
  vol.classList.remove("muted");
  $(".controls").classList.toggle("off", !lit);
  $(".controls").classList.toggle("solo", !tv.keys);
  $("#bed-inputs").hidden = !tv.keys;
  $$("#bed-inputs button").forEach((b) => {
    const isOnn = b.dataset.bedInput === "onn";
    b.classList.toggle("active", !!tvOn && (isOnn ? !!tv.onOnn : !tv.onOnn && tv.appName === "Roku home"));
  });
  renderNowPlaying(onnOn ? bedNP : null);
  renderGameNight();
}

function speaker() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", "M4 9h4l5-4v14l-5-4H4zM17 9a4 4 0 0 1 0 6");
  svg.append(path);
  return svg;
}

$$("#rooms button").forEach((b) => b.addEventListener("click", () => {
  if (b.dataset.room === room) return;
  buzz();
  room = b.dataset.room;
  try { localStorage.setItem("cc_room", room); } catch { /* private mode */ }
  showRoom();
  $("#status-text").textContent = "Connecting…";
  $("#status-dot").className = "dot";
  clearPowerPending();
  renderPowerSwitch(false);
  if (!bedroom()) $("#vol-read").textContent = "··";
  renderNowPlaying(null);
  clearTimeout(bedNPTimer);
  loadApps();
  refresh().then(() => { if (bedroom()) pollBedNP(); });
}));

// --- remote ------------------------------------------------------------------

const powerEl = $("#power-switch");
const powerThumb = powerEl ? powerEl.querySelector(".power-thumb") : null;
let powerPending = null;   // { room, target, until }
let powerPendingTimer = 0;
let powerDrag = null;      // { id, startX, startOn, travel, ratio, moved }

function currentPowerOn() {
  if (bedroom()) {
    const onn = (bed && bed.onn) || {};
    const tv = (bed && bed.tv) || {};
    const tvOn = !!(tv.online && tv.power === "PowerOn");
    const onnOn = !!(onn.connected && onn.on === true);
    return tvOn || (!tv.online && onnOn);
  }
  const tv = (state && state.tv) || {};
  return !!(tv.online && tv.power === "Active");
}

function clearPowerPending() {
  clearTimeout(powerPendingTimer);
  powerPendingTimer = 0;
  powerPending = null;
  if (powerEl) powerEl.classList.remove("pending");
}

function renderPowerSwitch(actualOn) {
  if (!powerEl || powerDrag) return;
  const on = !!actualOn;
  if (powerPending && powerPending.room === room) {
    if (on === powerPending.target || Date.now() >= powerPending.until) {
      clearPowerPending();
    } else {
      powerEl.setAttribute("aria-checked", String(powerPending.target));
      powerEl.classList.add("pending");
      return;
    }
  } else if (powerPending) {
    clearPowerPending();
  }
  powerEl.setAttribute("aria-checked", String(on));
  powerEl.classList.remove("pending");
}

async function sendPower(nextOn) {
  if (!powerEl) return;
  const target = !!nextOn;
  const forRoom = room;
  const holdMs = target ? 10000 : 5000;
  clearTimeout(powerPendingTimer);
  powerPending = { room: forRoom, target, until: Date.now() + holdMs };
  powerEl.setAttribute("aria-checked", String(target));
  powerEl.classList.add("pending");
  powerPendingTimer = setTimeout(() => {
    if (powerPending && powerPending.room === forRoom) {
      clearPowerPending();
      renderPowerSwitch(currentPowerOn());
    }
  }, holdMs + 50);

  const path = forRoom === "bedroom" ? "/api/bedroom/tv" : "/api/tv";
  const label = target ? "Turning TV on…" : "Turning TV off…";
  const res = await act(path, { action: target ? "on" : "off" }, label);
  if (!res && powerPending && powerPending.room === forRoom) {
    clearPowerPending();
    renderPowerSwitch(currentPowerOn());
  }
}

if (powerEl) {
  let lastPointerUpAt = 0;
  const finishDrag = (e, cancelled) => {
    if (!powerDrag || e.pointerId !== powerDrag.id) return;
    lastPointerUpAt = Date.now();
    const d = powerDrag;
    powerDrag = null;
    try { powerEl.releasePointerCapture(e.pointerId); } catch { /* already released */ }
    powerEl.classList.remove("dragging", "drag-on");
    powerEl.style.removeProperty("--slide");
    powerEl.style.removeProperty("--travel");
    if (cancelled) {
      renderPowerSwitch(currentPowerOn());
      return;
    }
    if (!d.moved) {
      sendPower(!d.startOn);
    } else {
      const target = d.ratio >= 0.5;
      if (target !== d.startOn) sendPower(target);
      else renderPowerSwitch(currentPowerOn());
    }
  };

  powerEl.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    e.preventDefault();
    const startOn = powerEl.getAttribute("aria-checked") === "true";
    const pad = 6;
    const travel = Math.max(16, powerEl.clientWidth - (powerThumb ? powerThumb.offsetWidth : 26) - pad);
    const ratio = startOn ? 1 : 0;
    powerDrag = { id: e.pointerId, startX: e.clientX, startOn, travel, ratio, moved: false };
    try { powerEl.setPointerCapture(e.pointerId); } catch { /* synthetic event */ }
    powerEl.style.setProperty("--travel", `${travel}px`);
    powerEl.style.setProperty("--slide", String(ratio));
    powerEl.classList.add("dragging");
    powerEl.classList.toggle("drag-on", startOn);
  });

  powerEl.addEventListener("pointermove", (e) => {
    if (!powerDrag || e.pointerId !== powerDrag.id) return;
    const dx = e.clientX - powerDrag.startX;
    if (Math.abs(dx) >= 5) powerDrag.moved = true;
    const base = powerDrag.startOn ? 1 : 0;
    const ratio = Math.max(0, Math.min(1, base + dx / powerDrag.travel));
    powerDrag.ratio = ratio;
    powerEl.style.setProperty("--slide", ratio.toFixed(3));
    powerEl.classList.toggle("drag-on", ratio >= 0.5);
  });

  powerEl.addEventListener("pointerup", (e) => finishDrag(e, false));
  powerEl.addEventListener("pointercancel", (e) => finishDrag(e, true));
  powerEl.addEventListener("click", () => {
    if (Date.now() - lastPointerUpAt < 400) return;
    sendPower(powerEl.getAttribute("aria-checked") !== "true");
  });
  powerEl.addEventListener("contextmenu", (e) => e.preventDefault());
  powerEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      sendPower(powerEl.getAttribute("aria-checked") !== "true");
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      sendPower(true);
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      sendPower(false);
    }
  });
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-tv]");
  if (b && b.dataset.tv !== "up" && b.dataset.tv !== "down") {
    act(bedroom() ? "/api/bedroom/tv" : "/api/tv", { action: b.dataset.tv });
  }
  const inp = e.target.closest("[data-input]");
  if (inp) act("/api/tv/input", { id: inp.dataset.input });
  const bin = e.target.closest("[data-bed-input]");
  if (bin) act("/api/bedroom/input", { id: bin.dataset.bedInput });
});

// Volume up/down repeat while held, like the D-pad.
$$('[data-tv="up"], [data-tv="down"]').forEach((b) => {
  let delay = 0, repeat = 0;
  const send = () => act(bedroom() ? "/api/bedroom/tv" : "/api/tv", { action: b.dataset.tv });
  const stop = () => { clearTimeout(delay); clearInterval(repeat); delay = 0; repeat = 0; };
  b.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    stop();
    send();
    delay = setTimeout(() => { repeat = setInterval(send, 180); }, 450);
  });
  b.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      send();
    }
  });
  ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => b.addEventListener(ev, stop));
  b.addEventListener("contextmenu", (e) => e.preventDefault());
});

// D-pad keys repeat while held; OK supports short tap and long press.
$$("[data-key]").forEach((b) => {
  const key = b.dataset.key;
  const send = (long = false) => {
    if (long && navigator.vibrate) navigator.vibrate(25);
    else buzz();
    const body = long ? { key, long: true } : { key };
    api(bedroom() ? "/api/bedroom/key" : "/api/tv/key", body).catch((e) => toast(e.message, true));
  };

  if (key === "ok") {
    let holdTimer = 0, flashTimer = 0;
    let activeId = null, startX = 0, startY = 0, firedLong = false;
    const reset = () => {
      clearTimeout(holdTimer);
      holdTimer = 0;
      activeId = null;
      b.classList.remove("holding");
    };
    b.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 && e.pointerType === "mouse") return;
      e.preventDefault();
      reset();
      activeId = e.pointerId;
      startX = e.clientX;
      startY = e.clientY;
      firedLong = false;
      try { b.setPointerCapture(e.pointerId); } catch { /* synthetic event */ }
      b.classList.add("holding");
      holdTimer = setTimeout(() => {
        holdTimer = 0;
        firedLong = true;
        b.classList.remove("holding");
        b.classList.add("long-fired");
        clearTimeout(flashTimer);
        flashTimer = setTimeout(() => b.classList.remove("long-fired"), 350);
        send(true);
      }, 450);
    });
    b.addEventListener("pointermove", (e) => {
      if (activeId !== e.pointerId || firedLong) return;
      if (Math.hypot(e.clientX - startX, e.clientY - startY) > 24) {
        try { b.releasePointerCapture(e.pointerId); } catch { /* already released */ }
        reset();
      }
    });
    b.addEventListener("pointerup", (e) => {
      if (activeId !== e.pointerId) return;
      try { b.releasePointerCapture(e.pointerId); } catch { /* already released */ }
      const wasLong = firedLong;
      reset();
      if (!wasLong) send(false);
    });
    b.addEventListener("pointercancel", (e) => {
      if (activeId !== e.pointerId) return;
      try { b.releasePointerCapture(e.pointerId); } catch { /* already released */ }
      reset();
    });
    b.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        send(e.shiftKey);
      }
    });
    b.addEventListener("contextmenu", (e) => e.preventDefault());
    return;
  }

  let delay = 0, repeat = 0;
  const stop = () => { clearTimeout(delay); clearInterval(repeat); delay = 0; repeat = 0; };
  b.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    stop();
    send(false);
    if (["up", "down", "left", "right"].includes(key)) {
      delay = setTimeout(() => { repeat = setInterval(() => send(false), 160); }, 450);
    }
  });
  b.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      send(false);
    }
  });
  ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => b.addEventListener(ev, stop));
  b.addEventListener("contextmenu", (e) => e.preventDefault());
});

const HTTP_URL_RE = /^https?:\/\/\S+$/i;

$("#type-text").addEventListener("input", () => {
  const isUrl = HTTP_URL_RE.test($("#type-text").value.trim());
  $("#type-submit").textContent = isUrl ? "Open" : "Send";
});

$("#type-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#type-text");
  const text = input.value.trim();
  if (!text) return;
  if (HTTP_URL_RE.test(text)) {
    const path = bedroom() ? "/api/bedroom/link" : "/api/tv/link";
    if (await act(path, { url: text }, "Opened on the TV")) {
      input.value = "";
      $("#type-submit").textContent = "Send";
    }
    return;
  }
  if (await act(bedroom() ? "/api/bedroom/type" : "/api/tv/type", { text }, "Sent to the TV")) input.value = "";
});

async function loadApps() {
  const box = $("#apps");
  const forRoom = room;
  let apps = [];
  let error = "";
  try {
    const data = await api(forRoom === "bedroom" ? "/api/bedroom/apps" : "/api/apps");
    apps = data.apps || [];
    error = data.error || "";
  } catch (e) { error = e.message; }
  if (forRoom !== room) return;  // the room changed while this loaded
  if (!apps.length) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = forRoom === "bedroom"
      ? `No apps from the bedroom onn${error ? ` (${error})` : ""}`
      : "No Streamer apps (is the TV Remote plugin loaded?)";
    box.replaceChildren(p);
    return;
  }
  box.replaceChildren(...apps.map((a) => {
    const b = document.createElement("button");
    b.textContent = a.name;
    b.addEventListener("click", () => forRoom === "bedroom"
      ? act("/api/bedroom/app", { pkg: a.pkg }, `Opening ${a.name}`)
      : act("/api/tv/app", { name: a.name }, `Opening ${a.name}`));
    return b;
  }));
}

// Flip the switch right away; polling can't undo it until the PC answers.
let toggleBusy = false;

async function flip(el, path, body) {
  const next = el.getAttribute("aria-pressed") !== "true";
  el.setAttribute("aria-pressed", String(next));
  toggleBusy = true;
  try {
    await act(path, body(next));
  } finally {
    toggleBusy = false;
    refresh();
  }
}

$("#tg-couch").addEventListener("click", (e) =>
  flip(e.currentTarget, "/api/pc-on-tv", (on) => ({ on })));

$("#btn-type").addEventListener("click", (e) => {
  buzz();
  const form = $("#type-form");
  form.hidden = !form.hidden;
  e.currentTarget.setAttribute("aria-expanded", String(!form.hidden));
  if (!form.hidden) $("#type-text").focus();
});

// --- Input sheet -------------------------------------------------------------
// Like the Input button on the TV's own remote: every input the TV lists, named the way
// the TV names it, and a tap switches straight to it (no PC display or sound steps).

function portName(id) {
  return String(id).replace(/_/g, " ");
}

function renderInputList() {
  const box = $("#input-list");
  const tv = (state && state.tv) || {};
  const list = tv.inputs || [];
  box.replaceChildren();
  if (!list.length) {
    const p = document.createElement("p");
    p.className = "muted";
    p.textContent = tv.online ? "The TV hasn't listed its inputs yet." : "The TV is off.";
    box.append(p);
    return;
  }
  for (const d of list) {
    const now = d.id === tv.input;
    const b = document.createElement("button");
    b.className = "input-row";
    b.classList.toggle("active", now);
    b.classList.toggle("unplugged", !d.connected);
    const name = document.createElement("b");
    name.textContent = d.label || portName(d.id);
    const sub = document.createElement("small");
    const port = portName(d.id);
    sub.textContent = [name.textContent === port ? "" : port,
      now ? "On now" : d.connected ? "" : "Nothing plugged in"].filter(Boolean).join(" · ");
    b.append(name, sub);
    b.addEventListener("click", () => {
      closeInputs();
      if (!now) act("/api/tv/input", { id: d.id, manual: true });
    });
    box.append(b);
  }
}

function openInputs() {
  buzz();
  closeTvControls();
  renderInputList();
  $("#input-sheet").hidden = false;
  refresh();
}

function closeInputs() {
  $("#input-sheet").hidden = true;
}

$("#btn-input").addEventListener("click", openInputs);
$("#input-close").addEventListener("click", closeInputs);
$("#input-sheet").addEventListener("click", (e) => { if (e.target.id === "input-sheet") closeInputs(); });

// --- Find remote -------------------------------------------------------------
// The Streamer rings its remote over Bluetooth for a few seconds; each tap rings again.

let ringTimer = 0;
$("#btn-findremote").addEventListener("click", async (e) => {
  const b = e.currentTarget;
  if (await act("/api/tv/findremote", {}, "Ringing the Streamer remote…")) {
    b.classList.add("ringing");
    clearTimeout(ringTimer);
    ringTimer = setTimeout(() => b.classList.remove("ringing"), 10000);
  }
});

// --- TV quick controls sheet -------------------------------------------------

let tvVolDrag = false, tvBackDrag = false;
let tvVolTimer = 0, tvBackTimer = 0;

function renderTvControls() {
  const tv = (state && state.tv) || {};
  const on = tv.online && tv.power === "Active";
  const vol = $("#tv-vol");
  if (!tvVolDrag && tv.volume != null) vol.value = String(tv.volume);
  $("#tv-vol-read").textContent = tv.volume != null ? `${tvVolDrag ? vol.value : tv.volume}` : "—";

  const back = $("#tv-back");
  const hasBack = typeof tv.backlight === "number" && tv.backlight >= 0;
  if (!tvBackDrag && hasBack) back.value = String(tv.backlight);
  $("#tv-back-read").textContent = hasBack ? `${tvBackDrag ? back.value : tv.backlight}%` : "—";

  const sleepLeft = Number(tv.sleepLeft || 0);
  const minsLeft = sleepLeft > 0 ? Math.ceil(sleepLeft / 60) : 0;
  $("#tv-sleep-note").textContent = minsLeft > 0 ? `Off in ${minsLeft} min` : "";
  $$("#tv-sleep-chips button").forEach((b) => {
    b.classList.toggle("on", Number(b.dataset.sleep) === 0 ? minsLeft === 0 : false);
  });
  $$("#tv-sound-chips button").forEach((b) => {
    b.classList.toggle("on", !!tv.soundMode && b.dataset.sound === tv.soundMode);
  });
  $("#tv-screen-btn").disabled = !on;
}

function openTvControls() {
  buzz();
  renderTvControls();
  $("#tv-sheet").hidden = false;
  refresh();
}

function closeTvControls() {
  $("#tv-sheet").hidden = true;
}

$("#btn-tv-controls").addEventListener("click", openTvControls);
$("#tv-close").addEventListener("click", closeTvControls);
$("#tv-sheet").addEventListener("click", (e) => { if (e.target.id === "tv-sheet") closeTvControls(); });

const tvVolEl = $("#tv-vol");
tvVolEl.addEventListener("pointerdown", () => { tvVolDrag = true; });
tvVolEl.addEventListener("input", () => {
  $("#tv-vol-read").textContent = tvVolEl.value;
  clearTimeout(tvVolTimer);
  tvVolTimer = setTimeout(() => act("/api/tv", { action: "volume", value: Number(tvVolEl.value) }), 180);
});
tvVolEl.addEventListener("change", () => {
  tvVolDrag = false;
  clearTimeout(tvVolTimer);
  act("/api/tv", { action: "volume", value: Number(tvVolEl.value) });
});
["pointerup", "pointercancel"].forEach((ev) => tvVolEl.addEventListener(ev, () => { tvVolDrag = false; }));

const tvBackEl = $("#tv-back");
tvBackEl.addEventListener("pointerdown", () => { tvBackDrag = true; });
tvBackEl.addEventListener("input", () => {
  $("#tv-back-read").textContent = `${tvBackEl.value}%`;
  clearTimeout(tvBackTimer);
  tvBackTimer = setTimeout(() => act("/api/tv/backlight", { level: Number(tvBackEl.value) }), 220);
});
tvBackEl.addEventListener("change", () => {
  tvBackDrag = false;
  clearTimeout(tvBackTimer);
  act("/api/tv/backlight", { level: Number(tvBackEl.value) });
});
["pointerup", "pointercancel"].forEach((ev) => tvBackEl.addEventListener(ev, () => { tvBackDrag = false; }));

$("#tv-screen-btn").addEventListener("click", () => act("/api/tv/screen", {}, "Toggled TV screen"));
$("#tv-sleep-chips").addEventListener("click", (e) => {
  const b = e.target.closest("[data-sleep]");
  if (!b) return;
  const minutes = Number(b.dataset.sleep);
  act("/api/tv/sleep", { minutes }, minutes ? `Sleep timer: ${minutes} min` : "Sleep timer off");
});
$("#tv-pic-chips").addEventListener("click", (e) => {
  const b = e.target.closest("[data-pic]");
  if (!b) return;
  act("/api/tv/picture", { mode: b.dataset.pic }, `Picture: ${b.textContent}`);
});
$("#tv-sound-chips").addEventListener("click", (e) => {
  const b = e.target.closest("[data-sound]");
  if (!b) return;
  act("/api/tv/sound", { mode: b.dataset.sound }, `Sound: ${b.textContent}`);
});

// --- Game Night --------------------------------------------------------------

// Starting stays in the sheet so the progress shows; ending closes it.
$("#btn-night").addEventListener("click", () => {
  const payload = { room };
  if (streamApp && (bedroom() || (state && state.gameNight === "stream"))) payload.app = streamApp;
  act("/api/gamenight", payload);
});
$("#btn-party").addEventListener("click", () => act("/api/party", {}));
$("#btn-desk").addEventListener("click", () => {
  closeGameNight();
  act("/api/desk", { tvOff: false, room });
});
$("#btn-desk-off").addEventListener("click", () => {
  closeGameNight();
  act("/api/desk", { tvOff: true, room });
});

function openGameNight() {
  buzz();
  renderGameNight();
  $("#gn-sheet").hidden = false;
}

function closeGameNight() {
  $("#gn-sheet").hidden = true;
}

$("#gn-pill").addEventListener("click", openGameNight);
$("#gn-close").addEventListener("click", closeGameNight);
$("#gn-sheet").addEventListener("click", (e) => { if (e.target.id === "gn-sheet") closeGameNight(); });

// --- games -------------------------------------------------------------------

function hue(name) {
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.codePointAt(0)) % 360;
  return `hsl(${h} 55% 50%)`;
}

function cover(game, cls) {
  const el = document.createElement("div");
  el.className = cls;
  if (game.art) {
    const img = document.createElement("img");
    img.loading = "lazy";
    img.alt = "";
    img.src = `/api/art/${encodeURIComponent(game.id)}`;
    el.append(img);
  } else {
    el.classList.add("text");
    el.style.setProperty("--hue", hue(game.name));
    const b = document.createElement("b");
    b.textContent = game.name;
    el.append(b);
  }
  return el;
}

async function loadGames(fresh = false) {
  const btn = $("#btn-games-refresh");
  if (fresh) btn.classList.add("spin");
  try {
    games = (await api(fresh ? "/api/games?fresh=1" : "/api/games")).games || [];
    if (fresh) toast("Games refreshed");
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.classList.remove("spin");
  }
  drawGames();
}

function drawGames() {
  const q = $("#search").value.trim().toLowerCase();
  const list = games.filter((g) => (gameFilter === "all" || g.source === gameFilter
      || (gameFilter === "Emulators" && g.emu))
    && (!q || g.name.toLowerCase().includes(q)));
  const box = $("#games");
  if (!list.length) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = games.length ? "No match" : "No games found";
    box.replaceChildren(p);
    return;
  }
  box.replaceChildren(...list.map((g) => {
    const b = document.createElement("button");
    b.className = "game";
    b.append(cover(g, "cover"));
    b.setAttribute("aria-label", g.name);
    b.addEventListener("click", () => openSheet(g));
    return b;
  }));
}

$("#search").addEventListener("input", drawGames);
$("#btn-games-refresh").addEventListener("click", () => { buzz(); loadGames(true); });
$("#game-filters").addEventListener("click", (e) => {
  const b = e.target.closest("[data-filter]");
  if (!b) return;
  buzz();
  gameFilter = b.dataset.filter;
  $$("#game-filters button").forEach((x) => x.classList.toggle("active", x === b));
  drawGames();
});

let sheetGame = null;

function openSheet(g) {
  buzz();
  sheetGame = g;
  const art = cover(g, "sheet-art");
  art.id = "sheet-art";
  $("#sheet-art").replaceWith(art);
  $("#sheet-title").textContent = g.name;
  $("#sheet-source").textContent = g.source;
  const bedOn = bedroom();
  $("#sheet-tv").className = bedOn ? "ghost" : "primary";
  $("#sheet-bedroom").className = bedOn ? "primary" : "ghost";
  $("#sheet").hidden = false;
}

function closeSheet() {
  $("#sheet").hidden = true;
  sheetGame = null;
}

$("#sheet").addEventListener("click", (e) => { if (e.target.id === "sheet") closeSheet(); });
$("#sheet-cancel").addEventListener("click", closeSheet);
$("#sheet-tv").addEventListener("click", () => {
  const g = sheetGame;
  closeSheet();
  if (g) act("/api/gamenight", { id: g.id, room: "living" });
});
$("#sheet-bedroom").addEventListener("click", () => {
  const g = sheetGame;
  closeSheet();
  if (g) act("/api/gamenight", { id: g.id, room: "bedroom" });
});
$("#sheet-desk").addEventListener("click", () => {
  const g = sheetGame;
  closeSheet();
  if (g) act("/api/launch", { id: g.id }, `Launching ${g.name}`);
});

// --- Shared link sheet (PWA Web Share Target) --------------------------------

function checkSharedLink() {
  const params = new URLSearchParams(location.search);
  const raw = params.get("share_url") || params.get("share_text") || "";
  const m = raw.match(/https?:\/\/[^\s]+/i);
  if (!m) return;
  pendingShareUrl = m[0];
  try { history.replaceState(null, "", "/"); } catch { /* ignore */ }
  $("#share-url").textContent = pendingShareUrl;
  const bedOn = bedroom();
  $("#share-living").className = bedOn ? "ghost" : "primary";
  $("#share-bedroom").className = bedOn ? "primary" : "ghost";
  $("#share-sheet").hidden = false;
}

function closeShare() {
  $("#share-sheet").hidden = true;
  pendingShareUrl = "";
}

$("#share-sheet").addEventListener("click", (e) => { if (e.target.id === "share-sheet") closeShare(); });
$("#share-cancel").addEventListener("click", closeShare);
$("#share-living").addEventListener("click", () => {
  const url = pendingShareUrl;
  closeShare();
  if (url) act("/api/tv/link", { url }, "Opened in living room");
});
$("#share-bedroom").addEventListener("click", () => {
  const url = pendingShareUrl;
  closeShare();
  if (url) act("/api/bedroom/link", { url }, "Opened in bedroom");
});

$("#btn-logout").addEventListener("click", async () => {
  buzz();
  try {
    await api("/api/logout", {});
    toast("Signed out");
  } catch { /* ignore */ }
  showLogin();
});

document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  if (!$("#share-sheet").hidden) closeShare();
  else if (!$("#sheet").hidden) closeSheet();
  else if (!$("#tv-sheet").hidden) closeTvControls();
  else if (!$("#input-sheet").hidden) closeInputs();
  else if (!$("#gn-sheet").hidden) closeGameNight();
  else if (pcFullscreen) setPcFullscreen(false);
});

// --- Peak (QuickPuff) --------------------------------------------------------
// State, chamber temperature, countdown, battery, profiles and Stop. The phone
// never heats the Peak: there's no button for it here and no route for it in couchd.

const PREHEAT = 7, READY = 8, COOLING = 9;  // QuickPuff's operating_state_id
let peak = null;           // last /api/peak answer
let peakTimer = 0;
let peakTick = 0;
let peakInFlight = false;
let peakAgain = false;
let peakEndsAt = 0;        // Date.now() when the countdown reaches zero
let peakTotal = 0;
let peakPending = -1;      // a profile just tapped, shown until the Peak agrees
let peakPendingUntil = 0;
let peakChipsKey = "";

const peakHeating = (p) => !!p && p.connected && (p.stateId === PREHEAT || p.stateId === READY);
const peakCycle = (p) => !!p && p.connected && [PREHEAT, READY, COOLING].includes(p.stateId);
const peakKind = (p) => (p && p.family === "proxy" ? "Proxy" : "Peak");

async function pollPeak() {
  clearTimeout(peakTimer);
  if (document.hidden || $("#app").hidden) return;
  if (peakInFlight) {
    peakAgain = true;
    return;
  }
  peakInFlight = true;
  let next, failed = false;
  try {
    next = (await api("/api/peak")).peak || null;
  } catch {
    failed = true;  // the PC itself is unreachable; the top bar says so
  }
  peakInFlight = false;
  if ($("#app").hidden) return;  // signed out meanwhile
  if (!failed) takePeak(next);
  if (peakAgain) {
    peakAgain = false;
    schedulePeak(0);
  } else {
    schedulePeak(failed ? 5000 : undefined);
  }
}

// About once a second while it heats, slower otherwise, never while the page is hidden.
function peakDelay() {
  if (!peak || !peak.running) return 15000;
  if (!peak.connected) return 8000;
  if (peakHeating(peak)) return 1000;
  if (peak.stateId === COOLING) return 2500;
  return 5000;
}

function schedulePeak(ms) {
  clearTimeout(peakTimer);
  if (document.hidden || $("#app").hidden) return;
  peakTimer = setTimeout(pollPeak, ms ?? peakDelay());
}

function stopPeak() {
  clearTimeout(peakTimer);
  clearInterval(peakTick);
  peakTick = 0;
}

function takePeak(next) {
  const was = peak && peak.connected ? peak.stateId : null;
  peak = next;
  peakEndsAt = peakHeating(next) && next.left != null ? Date.now() + next.left * 1000 : 0;
  peakTotal = next && next.total ? next.total : 0;
  if (peakPending >= 0 && next && (next.profile === peakPending || Date.now() > peakPendingUntil)) peakPending = -1;
  renderPeak();
  // Only a change seen here counts: opening the page on a Ready Peak stays quiet.
  if (was !== null && was !== READY && next && next.connected && next.stateId === READY) peakReady();
}

function peakReady() {
  try {
    if (navigator.vibrate) navigator.vibrate([90, 70, 90, 70, 260]);
  } catch { /* vibration not allowed yet */ }
  const card = $("#peak-card");
  card.classList.remove("ding");
  void card.offsetWidth;
  card.classList.add("ding");
  toast(`${peakKind(peak)} ready`);
}

$("#peak-card").addEventListener("animationend", (e) => {
  if (e.animationName === "ding") e.currentTarget.classList.remove("ding");
});

function fmtLeft(s) {
  s = Math.max(0, Math.ceil(s));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function renderPeak() {
  const p = peak;
  const box = $("#peak");
  // No QuickPuff on the PC: no card at all.
  box.hidden = !p || !p.running;
  if (box.hidden) {
    peakEndsAt = 0;
    drawPeakTimer();  // stops the countdown tick
    renderLights();
    return;
  }
  const card = $("#peak-card");
  const live = p.connected;
  const id = live ? p.stateId : null;
  const heating = peakHeating(p);
  const locked = peakCycle(p);
  // Profiles work while connected, and while resting (picking one wakes the Peak).
  const usable = !p.error && (live || p.resting) && p.profiles && p.profiles.length > 0;
  const current = peakPending >= 0 ? peakPending : p.profile;
  const tint = (p.profiles || []).find((q) => q.index === current);

  $("#peak-title").textContent = peakKind(p);
  card.classList.toggle("quiet", !live);
  card.classList.toggle("heating", heating);
  card.classList.toggle("preheat", id === PREHEAT);
  card.classList.toggle("ready", id === READY);
  if (tint && tint.color) card.style.setProperty("--tint", tint.color);
  else card.style.removeProperty("--tint");

  let state = p.state || "Unknown";
  if (!live) {
    state = p.error ? "QuickPuff isn't answering"
      : p.handedOff ? "On another computer"
      : p.resting ? "Resting" : "Not connected";
  }
  $("#peak-state").textContent = p.demo ? `${state} · demo` : state;
  $("#peak-dot").className = "dot" + (id === PREHEAT ? " warm" : id === COOLING ? " cool" : live ? " on" : "");

  const batt = $("#peak-batt");
  batt.hidden = p.battery == null || !!p.error || !(live || p.resting);  // no stale readings
  if (!batt.hidden) {
    $("#peak-batt-text").textContent = `${p.battery}%`;
    $("#peak-batt-level").setAttribute("width", String(Math.max(1, 12 * p.battery / 100)));
    $("#peak-bolt").hidden = !p.charging;
    batt.classList.toggle("charging", p.charging);
    batt.classList.toggle("low", !p.charging && p.battery <= 15);
  }

  $("#peak-live").hidden = !live;
  $("#peak-temp").textContent = p.temp != null ? `${p.temp}°${p.units}` : "—";

  let note = "";
  if (p.resting && !p.error) note = "Resting to save its battery. Picking a profile wakes it.";
  else if (locked) note = "Profiles stay put while it heats.";
  else if (live && p.cleanDue) note = "Due for a clean.";
  $("#peak-note").textContent = note;
  $("#peak-note").hidden = !note;

  $("#peak-stop").hidden = !heating;

  drawPeakChips(p, usable, locked, current);
  drawPeakTimer();
  if (peakEndsAt && !peakTick) peakTick = setInterval(drawPeakTimer, 250);
  renderLights();
}

function drawPeakTimer() {
  const on = peakEndsAt > 0 && peakHeating(peak) && !document.hidden;
  $("#peak-timer").hidden = !on;
  $("#peak-bar").hidden = !on;
  if (!on) {
    clearInterval(peakTick);
    peakTick = 0;
    return;
  }
  const left = Math.max(0, (peakEndsAt - Date.now()) / 1000);
  const preheat = peak.stateId === PREHEAT;
  $("#peak-left").textContent = fmtLeft(left);
  $("#peak-left-label").textContent = preheat ? (left > 0 ? "to ready" : "almost ready") : "left";
  const done = peakTotal > 0 ? 1 - left / peakTotal : 0;
  $("#peak-fill").style.width = `${Math.round(Math.min(1, Math.max(0, done)) * 1000) / 10}%`;
}

function drawPeakChips(p, usable, locked, current) {
  const box = $("#peak-profiles");
  box.hidden = !usable;
  const key = usable ? JSON.stringify([p.profiles, p.units, locked, current]) : "";
  if (key === peakChipsKey) return;  // rebuilding mid-tap would swallow the tap
  peakChipsKey = key;
  if (!usable) {
    box.replaceChildren();
    return;
  }
  box.replaceChildren(...p.profiles.map((q) => {
    const b = document.createElement("button");
    const on = q.index === current;
    b.className = on ? "peak-chip on" : "peak-chip";
    b.disabled = locked;
    b.setAttribute("aria-pressed", String(on));
    if (q.color) b.style.setProperty("--chip", q.color);
    const name = document.createElement("b");
    name.textContent = q.name;
    const sub = document.createElement("small");
    sub.textContent = [q.temp != null ? `${q.temp}°${p.units}` : "", q.time ? `${q.time} s` : ""]
      .filter(Boolean).join(" · ");
    const text = document.createElement("span");
    text.append(name, sub);
    b.append(document.createElement("i"), text);
    b.addEventListener("click", () => pickProfile(q));
    return b;
  }));
}

async function pickProfile(q) {
  if (!peak || peakCycle(peak) || q.index === (peakPending >= 0 ? peakPending : peak.profile)) return;
  buzz();
  peakPending = q.index;
  peakPendingUntil = Infinity;  // a resting Peak takes a few seconds to wake
  renderPeak();
  try {
    await api("/api/peak/profile", { index: q.index });
    peakPendingUntil = Date.now() + 4000;
  } catch (e) {
    peakPending = -1;
    renderPeak();
    toast(e.message, true);
  }
  schedulePeak(300);
}

// --- Peak lights (QuickPuff's Lights tab) ------------------------------------
// Optimistic like QuickPuff's panel: a change shows at once, holds a moment
// after couchd takes it so a poll can't flick it back, and snaps back with a
// toast if couchd says no. Sliders and steppers send once the finger settles.

const LT_SWATCHES = ["#3b9eff", "#3dd68c", "#ff4d4d", "#ffffff", "#ff6a1a", "#a855f7", "#f6d32d", "#99ffff"];
const LT_STYLES = [["fade", "Fade"], ["spin", "Spin"], ["breathe", "Breathe"], ["disco", "Disco"],
  ["split", "Split"], ["fill", "Fill"], ["lava", "Lava"], ["confetti", "Confetti"]];
const LT_PROXY_STYLES = ["fade", "spin", "disco", "split", "fill"];
const LT_PALETTES = [
  { name: "Rainbow", colors: ["#ff0000", "#ffaa00", "#f6f600", "#00e05a", "#0080ff", "#a020ff"] },
  { name: "Sunset", colors: ["#ff2d55", "#ff6a1a", "#ffb000"] },
  { name: "Ocean", colors: ["#0040ff", "#00b4ff", "#00ffd0"] },
  { name: "Vapor", colors: ["#ff4fa3", "#a855f7", "#3b9eff"] },
  { name: "Fire", colors: ["#ff1a00", "#ff5a00", "#ffae00"] },
  { name: "Forest", colors: ["#1f8f3a", "#8fd400", "#00c090"] },
];
const LT_STOPS = [60, 300, 600, 900, 1800, 3600, 7200, 14400, 28800];
const LT_HOLD = 2500;  // ms a change outranks the status after couchd took it

const ltPending = {};  // field -> { v, until }
// The cycle editor, seeded from the current profile's cycle (QuickPuff's seedCycle).
const ltEdit = { style: "fade", colors: LT_PALETTES[0].colors.slice(), tempo: 0.5, inhale: false };
let ltEditFor = -1;
let ltSeenCycle = "";
let ltCycleTimer = 0, ltBrightTimer = 0, ltTimeoutTimer = 0;
let ltBrightLive = null, ltTimeoutLive = null;  // a slider or stepper still moving
let ltBrightDrag = false, ltTempoDrag = false;
let ltSentBright = { level: -1, at: 0 };
const ltKeys = {};
let ltOpen = false;
try { ltOpen = localStorage.getItem("couch-lights-open") === "1"; } catch { /* storage off */ }

const ltStyles = () => (peak && peak.family === "proxy"
  ? LT_STYLES.filter(([v]) => LT_PROXY_STYLES.includes(v)) : LT_STYLES);

function ltHeld(field, fallback) {
  const p = ltPending[field];
  if (!p) return fallback;
  if (Date.now() > p.until) {
    delete ltPending[field];
    return fallback;
  }
  return p.v;
}

// Send one change; `fields` are what the card shows meanwhile. True if couchd took it.
async function ltSend(fields, path, body) {
  const marks = Object.entries(fields).map(([k, v]) => {
    const mark = { v, until: Infinity };
    ltPending[k] = mark;
    return [k, mark];
  });
  renderLights();
  let ok = true;
  try {
    await api(path, body);
    const until = Date.now() + LT_HOLD;
    for (const [k, m] of marks) if (ltPending[k] === m) m.until = until;
  } catch (e) {
    ok = false;
    for (const [k, m] of marks) if (ltPending[k] === m) delete ltPending[k];
    toast(e.message, true);
  }
  renderLights();
  schedulePeak(300);
  return ok;
}

function ltProfile() {
  if (!peak) return null;
  const i = peakPending >= 0 ? peakPending : peak.profile;
  return (peak.profiles || []).find((q) => q.index === i) || null;
}

function ltState() {
  const p = peak, prof = ltProfile(), i = prof ? prof.index : -1;
  return {
    i, prof,
    lantern: ltHeld("lantern", p.lantern),
    brightness: ltBrightLive ?? ltHeld("brightness", p.brightness),
    stealth: ltHeld("stealth", p.stealth),
    timeout: ltTimeoutLive ?? ltHeld("timeout", p.lanternTimeout || 1800),
    theme: ltHeld("theme", p.themeLight),
    music: ltHeld("music", p.musicLight),
    visualizer: ltHeld("visualizer", p.visualizer),
    color: prof ? ltHeld(`color:${i}`, prof.color) : null,
    cycleOn: prof ? ltHeld(`cycle:${i}`, !!prof.cycle) : false,
    lightId: prof ? ltHeld(`light:${i}`, prof.lightId) : null,
  };
}

function ltSeed(prof) {
  if (!prof) return;
  const c = prof.cycle;
  const key = JSON.stringify(c);
  if (prof.index === ltEditFor) {
    // Don't overwrite edits on their way to the Peak.
    if (key === ltSeenCycle || ltCycleTimer || ltPending[`cycle:${prof.index}`]) return;
  } else {
    clearTimeout(ltCycleTimer);  // edits were for the other profile
    ltCycleTimer = 0;
  }
  ltEditFor = prof.index;
  ltSeenCycle = key;
  if (!c) return;
  if (ltStyles().some(([v]) => v === c.style)) ltEdit.style = c.style;
  if (c.colors.length) ltEdit.colors = c.colors.slice(0, 6);
  ltEdit.tempo = Math.max(0.1, Math.min(1, c.tempo));
  ltEdit.inhale = c.inhale;
}

function ltLight(hex) {
  const n = parseInt(hex.slice(1), 16);
  return (0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255 > 0.62;
}

function ltStopIndex(seconds) {
  let best = 0;
  LT_STOPS.forEach((s, i) => { if (Math.abs(s - seconds) < Math.abs(LT_STOPS[best] - seconds)) best = i; });
  return best;
}

function ltFormat(seconds) {
  const m = Math.round(seconds / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60), r = m % 60;
  return `${h} h${r ? ` ${r} min` : ""}`;
}

const ltSpeedName = (t) => (t < 0.35 ? "Chill" : t < 0.7 ? "Groovy" : "Rave");
const ltSame = (a, b) => a.length === b.length && a.every((c, i) => c.toLowerCase() === b[i]);

function ltStyleName(style) {
  if (style === "custom") return "Exclusive";
  if (style === "solid") return "Solid";
  return style ? style[0].toUpperCase() + style.slice(1) : "Light";
}

function renderLights() {
  const p = peak;
  const box = $("#lights");
  // Light commands need the Peak (a resting one wakes up for them).
  box.hidden = $("#peak").hidden || !p || !!p.error || !(p.connected || p.resting);
  if (box.hidden) return;
  const s = ltState();
  ltSeed(s.prof);
  const kind = peakKind(p);
  $("#lights-heading").textContent = `${kind} lights`;

  // Lantern row, with an orb in the light it's wearing.
  const pct = Math.round(s.brightness / 255 * 100);
  $("#lt-lantern").setAttribute("aria-pressed", String(s.lantern));
  $("#lt-lantern-sub").textContent = s.lantern ? `On · ${pct}%` : "Off";
  const colors = s.cycleOn ? ltEdit.colors : [s.color || "#888888"];
  const orb = $("#lt-orb");
  orb.style.setProperty("--orb", colors.length > 1 ? `conic-gradient(${[...colors, colors[0]].join(", ")})` : colors[0]);
  orb.style.setProperty("--glow", `${colors[0]}99`);
  orb.style.setProperty("--orb-level", String(0.4 + 0.6 * s.brightness / 255));
  orb.classList.toggle("on", s.lantern);

  $("#lt-more").setAttribute("aria-expanded", String(ltOpen));
  $("#lt-more-label").textContent = ltOpen ? "Fewer lights" : "Brightness, colors and cycles";
  $("#lt-body").hidden = !ltOpen;
  if (!ltOpen) return;

  // LEDs
  const bright = $("#lt-bright");
  if (!ltBrightDrag && Number(bright.value) !== s.brightness) bright.value = String(s.brightness);
  $("#lt-bright-read").textContent = `${pct}%`;
  $("#lt-stealth").setAttribute("aria-pressed", String(s.stealth));
  const stop = ltStopIndex(s.timeout);
  $("#lt-timeout").textContent = ltFormat(LT_STOPS[stop]);
  $("#lt-timeout-down").disabled = stop <= 0;
  $("#lt-timeout-up").disabled = stop >= LT_STOPS.length - 1;

  // Profile light and colour cycle, for the current profile.
  const name = s.prof ? s.prof.name : "";
  $("#lt-color-title").textContent = name ? `Profile light · ${name}` : "Profile light";
  $("#lt-cycle-title").textContent = name ? `Color cycle · ${name}` : "Color cycle";
  ltDrawSwatches(s);
  $("#lt-cycle-on").setAttribute("aria-pressed", String(s.cycleOn));
  ltDrawCycle();
  const tempo = $("#lt-tempo");
  if (!ltTempoDrag && Number(tempo.value) !== Math.round(ltEdit.tempo * 100)) tempo.value = String(Math.round(ltEdit.tempo * 100));
  $("#lt-tempo-read").textContent = ltSpeedName(ltEdit.tempo);
  $("#lt-inhale").setAttribute("aria-pressed", String(ltEdit.inhale));
  $("#lt-cycle-note").textContent = s.cycleOn
    ? `The ${kind} runs the animation itself, even when this computer is away.${s.lantern ? "" : " Turn the lantern on above to see it."}`
    : "Pick a style and colours, then switch it on.";

  // Lantern colours
  $("#lt-theme").setAttribute("aria-pressed", String(s.theme));
  $("#lt-music").setAttribute("aria-pressed", String(s.music));
  $("#lt-visualizer").setAttribute("aria-pressed", String(s.visualizer));
  $("#lt-ambient-note").textContent = s.visualizer
    ? "While music plays the lantern dances to its tempo in the album's colours (or your theme's). QuickPuff listens to your desktop's sound to find the beat; nothing is kept."
    : s.theme || s.music
      ? "The lantern takes these colours whenever it's on (your heat profiles keep theirs). Switch both off and it gets its own light back."
      : "Let the lantern glow in your theme's colours, following you when you switch themes, or in the colours of the album you're playing.";

  ltDrawSaved(s, p.savedLights || []);
}

function ltDrawSwatches(s) {
  const cur = (s.color || "").toLowerCase();
  const custom = cur && !LT_SWATCHES.includes(cur) ? cur : "";
  const key = cur;
  if (ltKeys.swatches === key) return;  // rebuilding would close an open colour picker
  ltKeys.swatches = key;
  const chips = LT_SWATCHES.map((hex) => {
    const b = document.createElement("button");
    b.className = `lt-swatch${hex === cur ? " on" : ""}${ltLight(hex) ? " light" : ""}`;
    b.style.setProperty("--sw", hex);
    b.dataset.hex = hex;
    b.setAttribute("aria-label", `Color ${hex}`);
    b.setAttribute("aria-pressed", String(hex === cur));
    b.textContent = hex === cur ? "✓" : "";
    return b;
  });
  const own = document.createElement("label");
  own.className = `lt-custom${custom ? " on" : ""}${custom && ltLight(custom) ? " light" : ""}`;
  if (custom) own.style.setProperty("--sw", custom);
  const dot = document.createElement("b");
  dot.textContent = custom ? "✓" : "+";
  const input = document.createElement("input");
  input.type = "color";
  input.value = custom || cur || "#ffffff";
  input.setAttribute("aria-label", "Your own color");
  own.append(dot, input);
  $("#lt-swatches").replaceChildren(...chips, own);
}

function ltDrawCycle() {
  const styles = ltStyles();
  const key = JSON.stringify([styles.length, ltEdit.style, ltEdit.colors]);
  if (ltKeys.cycle === key) return;
  ltKeys.cycle = key;
  $("#lt-styles").replaceChildren(...styles.map(([v, label]) => {
    const b = document.createElement("button");
    b.className = v === ltEdit.style ? "on" : "";
    b.dataset.style = v;
    b.setAttribute("aria-pressed", String(v === ltEdit.style));
    b.textContent = label;
    return b;
  }));
  $("#lt-palettes").replaceChildren(...LT_PALETTES.map((pal, i) => {
    const on = ltSame(ltEdit.colors, pal.colors);
    const b = document.createElement("button");
    b.className = on ? "on" : "";
    b.dataset.pal = String(i);
    b.setAttribute("aria-pressed", String(on));
    b.style.setProperty("--pal", `linear-gradient(90deg, ${pal.colors.join(", ")})`);
    const label = document.createElement("span");
    label.textContent = on ? `✓ ${pal.name}` : pal.name;
    b.append(label);
    return b;
  }));
  $("#lt-dots").replaceChildren(...ltEdit.colors.map((c) => {
    const dot = document.createElement("i");
    dot.style.setProperty("--dot", c);
    return dot;
  }));
}

function ltDrawSaved(s, saved) {
  $("#lt-saved-block").hidden = !saved.length || !s.prof;
  if (!saved.length || !s.prof) return;
  $("#lt-saved-note").textContent = `Tap one to put it on ${s.prof.name || "this profile"}.`;
  const key = JSON.stringify([saved, s.lightId]);
  if (ltKeys.saved === key) return;
  ltKeys.saved = key;
  $("#lt-saved").replaceChildren(...saved.map((x) => {
    const worn = x.id === s.lightId;
    const b = document.createElement("button");
    b.className = worn ? "on" : "";
    b.dataset.id = x.id;
    b.setAttribute("aria-pressed", String(worn));
    const sw = document.createElement("i");
    if (x.colors.length) {
      sw.style.setProperty("--pal", x.colors.length > 1 ? `linear-gradient(135deg, ${x.colors.join(", ")})` : x.colors[0]);
    }
    const name = document.createElement("b");
    name.textContent = x.name;
    const sub = document.createElement("small");
    sub.textContent = worn ? `✓ On this profile · ${ltStyleName(x.style)}` : ltStyleName(x.style);
    const text = document.createElement("span");
    text.append(name, sub);
    b.append(sw, text);
    return b;
  }));
}

// Actions

function ltApplyColor(hex) {
  const s = ltState();
  if (s.i < 0 || !/^#[0-9a-f]{6}$/.test(hex)) return;
  clearTimeout(ltCycleTimer);  // a steady colour replaces any cycle
  ltCycleTimer = 0;
  ltSend({ [`color:${s.i}`]: hex, [`cycle:${s.i}`]: false, [`light:${s.i}`]: "-", lantern: true },
    "/api/peak/color", { index: s.i, hex });
}

function ltSendCycle() {
  const s = ltState();
  if (s.i < 0 || !ltEdit.colors.length) return;
  const colors = ltEdit.colors.slice(0, 6);
  ltSend({ [`cycle:${s.i}`]: true, [`color:${s.i}`]: colors[0], [`light:${s.i}`]: "-", lantern: true },
    "/api/peak/cycle", { index: s.i, style: ltEdit.style, colors, tempo: ltEdit.tempo, inhale: ltEdit.inhale });
}

// While the cycle is on, edits go to the Peak once the taps settle.
function ltCycleEdited() {
  renderLights();
  if (!ltState().cycleOn) return;
  clearTimeout(ltCycleTimer);
  ltCycleTimer = setTimeout(() => {
    ltCycleTimer = 0;
    ltSendCycle();
  }, 600);
}

function ltSendBrightness() {
  clearTimeout(ltBrightTimer);
  ltBrightTimer = 0;
  if (ltBrightLive === null) return;
  const level = ltBrightLive;
  ltBrightLive = null;
  // The debounce and the release can both land on the same value.
  if (level === ltSentBright.level && Date.now() - ltSentBright.at < 1500) {
    renderLights();
    return;
  }
  ltSentBright = { level, at: Date.now() };
  ltSend({ brightness: level }, "/api/peak/brightness", { level }).then((ok) => {
    if (!ok) ltSentBright = { level: -1, at: 0 };
  });
}

$("#lt-lantern").addEventListener("click", () => {
  if (!peak) return;
  buzz();
  const on = !ltState().lantern;
  ltSend({ lantern: on }, "/api/peak/lantern", { on });
});

$("#lt-more").addEventListener("click", () => {
  buzz();
  ltOpen = !ltOpen;
  try { localStorage.setItem("couch-lights-open", ltOpen ? "1" : "0"); } catch { /* storage off */ }
  renderLights();
});

[["#lt-stealth", "stealth", "/api/peak/stealth"], ["#lt-theme", "theme", "/api/peak/theme-light"],
  ["#lt-music", "music", "/api/peak/music-light"], ["#lt-visualizer", "visualizer", "/api/peak/visualizer"],
].forEach(([sel, field, path]) => $(sel).addEventListener("click", () => {
  if (!peak) return;
  buzz();
  const on = !ltState()[field];
  ltSend({ [field]: on }, path, { on });
}));

const ltBright = $("#lt-bright");
ltBright.addEventListener("pointerdown", () => { ltBrightDrag = true; });
ltBright.addEventListener("input", () => {
  ltBrightLive = Number(ltBright.value);
  renderLights();
  clearTimeout(ltBrightTimer);
  ltBrightTimer = setTimeout(ltSendBrightness, 250);
});
ltBright.addEventListener("change", () => {
  ltBrightDrag = false;
  ltSendBrightness();
});
["pointerup", "pointercancel"].forEach((ev) => ltBright.addEventListener(ev, () => { ltBrightDrag = false; }));

function ltStepTimeout(delta) {
  if (!peak) return;
  buzz();
  const i = Math.max(0, Math.min(LT_STOPS.length - 1, ltStopIndex(ltState().timeout) + delta));
  ltTimeoutLive = LT_STOPS[i];
  renderLights();
  clearTimeout(ltTimeoutTimer);
  ltTimeoutTimer = setTimeout(() => {
    const seconds = ltTimeoutLive;
    ltTimeoutLive = null;
    ltSend({ timeout: seconds }, "/api/peak/lantern-timeout", { seconds });
  }, 450);
}
$("#lt-timeout-down").addEventListener("click", () => ltStepTimeout(-1));
$("#lt-timeout-up").addEventListener("click", () => ltStepTimeout(1));

$("#lt-swatches").addEventListener("click", (e) => {
  const b = e.target.closest(".lt-swatch");
  if (!b) return;
  buzz();
  ltApplyColor(b.dataset.hex);
});
$("#lt-swatches").addEventListener("change", (e) => {
  if (e.target.type === "color") ltApplyColor(e.target.value.toLowerCase());
});

$("#lt-cycle-on").addEventListener("click", () => {
  if (!peak) return;
  buzz();
  clearTimeout(ltCycleTimer);
  ltCycleTimer = 0;
  if (ltState().cycleOn) ltApplyColor(ltEdit.colors[0] || "#ffffff");  // back to a steady light
  else ltSendCycle();
});
$("#lt-styles").addEventListener("click", (e) => {
  const b = e.target.closest("[data-style]");
  if (!b) return;
  buzz();
  ltEdit.style = b.dataset.style;
  ltCycleEdited();
});
$("#lt-palettes").addEventListener("click", (e) => {
  const b = e.target.closest("[data-pal]");
  if (!b) return;
  buzz();
  ltEdit.colors = LT_PALETTES[Number(b.dataset.pal)].colors.slice();
  ltCycleEdited();
});
const ltTempo = $("#lt-tempo");
ltTempo.addEventListener("pointerdown", () => { ltTempoDrag = true; });
ltTempo.addEventListener("input", () => {
  ltEdit.tempo = Number(ltTempo.value) / 100;
  $("#lt-tempo-read").textContent = ltSpeedName(ltEdit.tempo);
});
ltTempo.addEventListener("change", () => {
  ltTempoDrag = false;
  ltEdit.tempo = Number(ltTempo.value) / 100;
  ltCycleEdited();
});
["pointerup", "pointercancel"].forEach((ev) => ltTempo.addEventListener(ev, () => { ltTempoDrag = false; }));
$("#lt-inhale").addEventListener("click", () => {
  buzz();
  ltEdit.inhale = !ltEdit.inhale;
  ltCycleEdited();
});

$("#lt-saved").addEventListener("click", (e) => {
  const b = e.target.closest("[data-id]");
  const s = peak && ltState();
  if (!b || !s || s.i < 0) return;
  buzz();
  clearTimeout(ltCycleTimer);
  ltCycleTimer = 0;
  ltSend({ [`light:${s.i}`]: b.dataset.id, lantern: true }, "/api/peak/light", { index: s.i, id: b.dataset.id });
});

$("#peak-stop").addEventListener("click", async (e) => {
  const b = e.currentTarget;
  buzz();
  b.disabled = true;
  try {
    await api("/api/peak/stop", {});
    toast(`Stopped the ${peakKind(peak)}`);
  } catch (err) {
    toast(err.message, true);
  }
  b.disabled = false;
  schedulePeak(300);
});

// --- tabs --------------------------------------------------------------------

let tab = "remote";
$$(".tabs button").forEach((b) => b.addEventListener("click", () => {
  buzz();
  const was = tab;
  tab = b.dataset.tab;
  $$(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
  $("#tab-remote").hidden = tab !== "remote";
  $("#tab-games").hidden = tab !== "games";
  $("#tab-pc").hidden = tab !== "pc";
  $("#tab-agents").hidden = tab !== "agents";
  $("main").classList.toggle("pc-mode", tab === "pc");
  document.body.classList.toggle("pc-tab-open", tab === "pc");
  if (tab === "games") loadGames();
  if (tab === "agents") loadAgents();
  if (tab === "pc" && was !== "pc") enterPcTab();
  if (was === "pc" && tab !== "pc") leavePcTab();
}));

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
    await api(item.path, item.body);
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
  document.body.classList.toggle("pc-kb-open", tab === "pc" && pcKbOpen && !pcFullscreen);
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
  if (tab === "pc" && pcScreenOn && !document.hidden && pcMonitor) {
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
    if (tab === "pc" && pcScreenOn && !scrHasFrame) {
      showScreenBadge(e.message);
    }
  }
}

function sendPcWatch(focus = false) {
  if (tab !== "pc" || !pcScreenOn || !pcScreenAvail || document.hidden || $("#app").hidden || !pcMonitor) {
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
  if (pcScreenOn && pcScreenAvail && tab === "pc" && !document.hidden) {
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
  if (tab !== "pc" || document.hidden || $("#app").hidden) return;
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
    if (tab !== "pc" || document.hidden || $("#app").hidden) {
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
      if (tab === "pc" && !document.hidden && !$("#app").hidden) connectPcWs();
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
  if (tab !== "pc" || !pcScreenOn || !pcScreenAvail) return;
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
  if (tab === "pc" && h > 150) {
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
  if (tab === "pc" && pcStreamActive) clampScreenPan();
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
  if (tab !== "pc") return;
  connectPcWs();
  syncLandscapeMode();
}

function leavePcTab() {
  setPcKeyboard(false);
  setPcFullscreen(false);
  closePcWs();
  scrHasFrame = false;
  scrCanvas.hidden = true;
  resetTouchpad();
  clearPcMods();
  document.documentElement.style.removeProperty("--vvh");
  pointerHere(false);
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
  if (tab === "pc" && !$("#app").hidden) {
    if (document.hidden) {
      resetTouchpad();
      closePcWs();
      pointerHere(false);
    } else {
      pointerHere(true).then(() => {
        if (tab === "pc" && !document.hidden) connectPcWs();
      });
    }
  }
});

window.addEventListener("online", () => {
  if (tab === "pc" && !document.hidden && !$("#app").hidden) {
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

// --- Goodnight ---------------------------------------------------------------

// --- Agents ------------------------------------------------------------------

let claudeBusy = false;
let geminiBusy = false;
let lastClaude = { on: false, ready: false, folder: "~/Work", mode: "auto" };
let lastGemini = { on: false, ready: false, name: "" };

function el(tag, cls = "", text = "") {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text) node.textContent = text;
  return node;
}

function untilText(iso) {
  const ms = Date.parse(iso) - Date.now();
  if (!(ms > 0)) return "";
  const min = Math.round(ms / 60000);
  if (min < 60) return `resets in ${min} min`;
  const h = Math.floor(min / 60);
  if (h < 24) return `resets in ${h}h ${min % 60 ? `${min % 60}m` : ""}`.trim();
  const d = Math.floor(h / 24);
  const rem = h % 24;
  return rem ? `resets in ${d}d ${rem}h` : `resets in ${d} day${d > 1 ? "s" : ""}`;
}

function renderClaude(c) {
  lastClaude = { ...lastClaude, ...c };
  const cur = lastClaude;
  const toggle = $("#claude-toggle");
  toggle.setAttribute("aria-pressed", String(!!cur.on));
  toggle.disabled = claudeBusy;
  const dot = $("#claude-dot");
  dot.classList.toggle("on", !!cur.on && !!cur.ready);
  dot.classList.toggle("wait", claudeBusy || (!!cur.on && !cur.ready));
  $("#claude-sub").textContent = claudeBusy ? (cur.on ? "Turning off…" : "Starting…")
    : !cur.on ? "Off" : cur.ready ? `${cur.folder} · ${cur.mode}` : "Connecting…";
  const open = $("#claude-open");
  open.hidden = !(cur.on && cur.ready && cur.link);
  if (cur.link) open.href = cur.link;
}

function renderGemini(g) {
  lastGemini = { ...lastGemini, ...g };
  const cur = lastGemini;
  const toggle = $("#gemini-toggle");
  toggle.setAttribute("aria-pressed", String(!!cur.on));
  toggle.disabled = geminiBusy;
  const dot = $("#gemini-dot");
  dot.classList.toggle("on", !!cur.on && !!cur.ready);
  dot.classList.toggle("wait", geminiBusy || (!!cur.on && !cur.ready));
  $("#gemini-sub").textContent = geminiBusy ? (cur.on ? "Turning off…" : "Starting…")
    : !cur.on ? "Off" : cur.ready ? (cur.name || "Ready") : "Connecting…";
  const open = $("#gemini-open");
  open.hidden = !(cur.on && cur.ready && cur.link);
  if (cur.link) open.href = cur.link;
}

function renderUsage(list) {
  const box = $("#agent-usage");
  box.replaceChildren();
  if (!list.length) {
    box.innerHTML = '<p class="muted">No usage yet. The Agents widget on the bar collects it.</p>';
    return;
  }
  for (const a of list) {
    const card = el("div", "usage-card");
    const head = el("div", "usage-head");
    const meta = [a.tier, a.stale ? "cached" : "", a.age > 1800 ? `${Math.round(a.age / 60)} min old` : ""].filter(Boolean).join(" · ");
    head.append(el("b", "", a.name), el("small", "", meta));
    card.append(head);
    for (const l of a.limits) {
      const pct = Math.round(l.percent * 100);
      const tone = l.percent >= 0.9 ? " high" : l.percent >= 0.75 ? " warn" : "";
      const row = el("div", "meter" + tone);
      const top = el("div", "meter-top");
      top.append(el("span", "", l.label), el("em", "", `${pct}%`));
      const bar = el("i");
      const fill = el("b");
      fill.style.width = `${pct > 0 ? Math.max(pct, 2) : 0}%`;
      bar.append(fill);
      row.append(top, bar);
      const until = untilText(l.resetsAt);
      if (until) row.append(el("small", "", until));
      card.append(row);
    }
    box.append(card);
  }
}

async function loadAgents() {
  try {
    const r = await api("/api/agents");
    if (r.claude) renderClaude(r.claude);
    if (r.gemini) renderGemini(r.gemini);
    renderUsage(r.usage || []);
  } catch (e) {
    toast(e.message, true);
  }
}

$("#claude-toggle").addEventListener("click", async () => {
  if (claudeBusy) return;
  buzz();
  const on = $("#claude-toggle").getAttribute("aria-pressed") !== "true";
  claudeBusy = true;
  renderClaude({ on: !on });
  try {
    const r = await api("/api/agents/claude", { on });
    claudeBusy = false;
    renderClaude(r.claude);
    toast(on ? (r.claude.ready ? "Claude is ready in the app" : "Claude is still connecting") : "Claude is off");
  } catch (e) {
    claudeBusy = false;
    toast(e.message, true);
    loadAgents();
  }
});

$("#gemini-toggle").addEventListener("click", async () => {
  if (geminiBusy) return;
  buzz();
  const on = $("#gemini-toggle").getAttribute("aria-pressed") !== "true";
  geminiBusy = true;
  renderGemini({ on: !on });
  try {
    const r = await api("/api/agents/gemini", { on });
    geminiBusy = false;
    renderGemini(r.gemini);
    toast(on ? (r.gemini.ready ? "Gemini is ready in Antigravity" : "Gemini is still connecting") : "Gemini is off");
  } catch (e) {
    geminiBusy = false;
    toast(e.message, true);
    loadAgents();
  }
});

setInterval(() => { if (tab === "agents" && !document.hidden && !claudeBusy && !geminiBusy) loadAgents(); }, 30000);

const NIGHT_KEY = "cc_goodnight";
const NIGHT_DEFAULT = { living: true, bedroom: true, peak: true, lights: true, sleep: false };

function nightChoices() {
  try {
    return { ...NIGHT_DEFAULT, ...JSON.parse(localStorage.getItem(NIGHT_KEY) || "{}") };
  } catch {
    return { ...NIGHT_DEFAULT };
  }
}

async function openGoodnight() {
  buzz();
  const picks = nightChoices();
  $$("[data-night]").forEach((b) => b.setAttribute("aria-pressed", String(!!picks[b.dataset.night])));
  $("#night-sheet").hidden = false;
  try {
    const can = await api("/api/goodnight");
    for (const part of ["bedroom", "peak", "lights"]) $(`[data-night="${part}"]`).hidden = !can[part];
  } catch {
    // Offer what was shown last time.
  }
}

function closeGoodnight() {
  $("#night-sheet").hidden = true;
}

$("#btn-goodnight").addEventListener("click", openGoodnight);
$("#night-close").addEventListener("click", closeGoodnight);
$("#night-sheet").addEventListener("click", (e) => { if (e.target.id === "night-sheet") closeGoodnight(); });
$$("[data-night]").forEach((b) => b.addEventListener("click", () => {
  buzz();
  const on = b.getAttribute("aria-pressed") !== "true";
  b.setAttribute("aria-pressed", String(on));
  const picks = nightChoices();
  picks[b.dataset.night] = on;
  localStorage.setItem(NIGHT_KEY, JSON.stringify(picks));
}));
$("#btn-night-go").addEventListener("click", () => {
  const body = {};
  $$("[data-night]").forEach((b) => { body[b.dataset.night] = !b.hidden && b.getAttribute("aria-pressed") === "true"; });
  if (!Object.values(body).some(Boolean)) {
    toast("Tick something to turn off", true);
    return;
  }
  closeGoodnight();
  act("/api/goodnight", body);
});

// --- start -------------------------------------------------------------------

function startApp() {
  $("#login").hidden = true;
  $("#app").hidden = false;
  showRoom();
  refresh().then(() => { if (bedroom()) pollBedNP(); });
  loadApps();
  pollPeak();
  checkSharedLink();
}

(async () => {
  try {
    const me = await api("/api/me");
    me.authed ? startApp() : showLogin();
  } catch (e) {
    showLogin();
    $("#pin-error").textContent = e.message;
  }
})();
