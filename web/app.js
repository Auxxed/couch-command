"use strict";

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

let state = null;
let bed = null;
let games = [];

// Which room the remote drives: the living room (LG TV + Streamer + PC) or the
// bedroom (onn box on the Roku TV). Remembered per phone.
let room = "living";
try { if (localStorage.getItem("cc_room") === "bedroom") room = "bedroom"; } catch { /* private mode */ }
const bedroom = () => room === "bedroom";
let pollTimer = 0;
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
  try {
    if (bedroom()) {
      bed = await api("/api/bedroom");
      if (bedroom()) renderBedroom();
    } else {
      state = await api("/api/state");
      if (!bedroom()) render();
    }
  } catch (e) {
    if ($("#app").hidden) return;
    $("#status-dot").className = "dot";
    $("#status-text").textContent = e.message;
  }
  schedule();
}

function schedule() {
  clearTimeout(pollTimer);
  if (document.hidden || $("#app").hidden) return;
  const busy = !bedroom() && state && state.job && state.job.running;
  pollTimer = setTimeout(refresh, busy ? 700 : 2500);
}

function stopPolling() {
  clearTimeout(pollTimer);
  stopPeak();
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    stopPeak();
  } else if (!$("#app").hidden) {
    refresh();
    pollPeak();
  }
});

function inputName(id) {
  if (!state) return id;
  if (id === state.inputs.pc) return "PC";
  if (id === state.inputs.streamer) return "Streamer";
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

  const vol = $("#vol-read");
  vol.textContent = on ? String(tv.volume) : "··";
  $(".controls").classList.toggle("off", !on);
  vol.classList.toggle("muted", !!tv.muted);

  $$("#inputs button").forEach((b) => {
    b.classList.toggle("active", on && state.inputs[b.dataset.input] === tv.input);
  });

  // The switch follows the TV display, which the desk keybind also flips.
  const job = state.job || {};
  const running = !!job.running;
  const couch = !!state.tvDisplay;
  if (!toggleBusy) $("#tg-couch").setAttribute("aria-pressed", String(couch));
  $("#tg-couch").disabled = running;

  // Game Night button in the top bar: glows while the PC is on the TV.
  const pill = $("#gn-pill");
  pill.classList.toggle("on", couch && !running);
  pill.classList.toggle("busy", running);
  $("#gn-label").textContent = running ? job.step + "…" : couch ? "Game Night on" : "Game Night";

  // Game Night sheet
  $("#progress").hidden = !running;
  $("#btn-night").disabled = running;
  $("#btn-desk").disabled = running;
  $("#btn-party").disabled = running;
  $("#btn-desk").hidden = !couch || running;
  if (running) {
    $("#scene-title").textContent = job.name;
    $("#scene-sub").textContent = job.step + "…";
  } else {
    $("#scene-title").textContent = couch ? "Game Night is on" : "Game Night";
    $("#scene-sub").textContent = couch
      ? "The PC is on the TV. Pick a game in Games, or open Big Picture."
      : "Wakes the TV, puts the PC and sound on it, opens Big Picture.";
    $("#btn-night").textContent = couch ? "Open Big Picture" : "Start Game Night";
    if (job.at && job.at !== lastJobAt) {
      if (lastJobAt) toast(job.error ? `${job.name} failed: ${job.error}` : `${job.name}: done`, !!job.error);
      lastJobAt = job.at;
    }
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
  $("#gn-pill").hidden = bedOn;
  $("#apps-title").textContent = bedOn ? "Bedroom onn apps" : "Streamer apps";
  $("#type-text").placeholder = bedOn ? "Type on the bedroom TV…" : "Type on the TV…";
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
  if (!bedroom()) $("#vol-read").textContent = "··";
  loadApps();
  refresh();
}));

// --- remote ------------------------------------------------------------------

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-tv]");
  if (b) act(bedroom() ? "/api/bedroom/tv" : "/api/tv", { action: b.dataset.tv });
  const inp = e.target.closest("[data-input]");
  if (inp) act("/api/tv/input", { id: inp.dataset.input });
  const bin = e.target.closest("[data-bed-input]");
  if (bin) act("/api/bedroom/input", { id: bin.dataset.bedInput });
});

// D-pad keys repeat while held.
$$("[data-key]").forEach((b) => {
  let delay = 0, repeat = 0;
  const send = () => {
    buzz();
    api(bedroom() ? "/api/bedroom/key" : "/api/tv/key", { key: b.dataset.key }).catch((e) => toast(e.message, true));
  };
  const stop = () => { clearTimeout(delay); clearInterval(repeat); };
  b.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    send();
    if (["up", "down", "left", "right"].includes(b.dataset.key)) {
      delay = setTimeout(() => { repeat = setInterval(send, 160); }, 450);
    }
  });
  ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => b.addEventListener(ev, stop));
  b.addEventListener("contextmenu", (e) => e.preventDefault());
});

$("#type-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#type-text");
  const text = input.value.trim();
  if (!text) return;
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

// --- Game Night --------------------------------------------------------------

// Starting stays in the sheet so the progress shows; Back to desk closes it.
$("#btn-night").addEventListener("click", () => act("/api/gamenight", {}));
$("#btn-party").addEventListener("click", () => act("/api/party", {}));
$("#btn-desk").addEventListener("click", () => {
  closeGameNight();
  act("/api/desk", { tvOff: false });
});

function openGameNight() {
  buzz();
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

async function loadGames() {
  try {
    games = (await api("/api/games")).games || [];
  } catch (e) {
    toast(e.message, true);
  }
  drawGames();
}

function drawGames() {
  const q = $("#search").value.trim().toLowerCase();
  const list = games.filter((g) => !q || g.name.toLowerCase().includes(q));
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

let sheetGame = null;

function openSheet(g) {
  buzz();
  sheetGame = g;
  const art = cover(g, "sheet-art");
  art.id = "sheet-art";
  $("#sheet-art").replaceWith(art);
  $("#sheet-title").textContent = g.name;
  $("#sheet-source").textContent = g.source;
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
  act("/api/gamenight", { id: g.id });
});
$("#sheet-desk").addEventListener("click", () => {
  const g = sheetGame;
  closeSheet();
  act("/api/launch", { id: g.id }, `Launching ${g.name}`);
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