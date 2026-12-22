"use strict";
// The Remote tab: the TV in miniature, the controls under your thumb, and its apps.

let state = null;       // living room (/api/state)
let bed = null;         // bedroom (/api/bedroom)
let bedNP = null;
let bedNPTimer = 0;
let appList = [];

let room = "living";
try { if (localStorage.getItem("cc_room") === "bedroom") room = "bedroom"; } catch { /* private mode */ }
const bedroom = () => room === "bedroom";
const tvPath = () => (bedroom() ? "/api/bedroom/tv" : "/api/tv");

function inputName(id) {
  if (!state) return id;
  if (caps && caps.setup.using === "plugin") {
    if (id === state.inputs.streamer) return "Streamer";
    if (state.inputs.ps5 && id === state.inputs.ps5 && !state.tvDisplay) return "PS5";
    if (id === state.inputs.pc) return "PC";
    if (state.inputs.ps5 && id === state.inputs.ps5) return "PS5";
  }
  const found = ((state.tv || {}).inputs || []).find((d) => d.id === id);
  return found ? found.label : String(id).replace(/_/g, " ");
}

const appLabel = (pkg, name) => name || (appList.find((a) => a.pkg === pkg) || {}).name
  || (/limelight/.test(pkg) ? "Moonlight" : /launcher|tvlauncher/.test(pkg) ? "Home screen" : String(pkg).split(".").pop());

// --- what's on ---------------------------------------------------------------------

// What the bar above the remote should say, for either room.
function onScreen() {
  const game = now && now.game;
  if (bedroom()) {
    if (!bed) return { on: false, title: "Connecting…" };
    const onn = bed.onn || {}, tv = bed.tv || {};
    const lit = currentPowerOn();
    if (!lit) {
      const lost = !tv.online && !onn.connected;
      return { on: false, src: lost && onn.error ? onn.error : "", title: lost && !onn.paired ? "Not paired yet" : "TV is off" };
    }
    if (tv.online && !tv.onOnn && tv.app) return { on: true, src: "Roku", title: tv.appName, color: appColor(tv.appName || "Roku") };
    if (/limelight/.test(onn.app || "") && game) return { on: true, src: "Streaming from the PC", title: game.name, game };
    const np = onn.on === true ? bedNP : null;
    const name = appLabel(onn.app || "", onn.appName || (np && np.appName));
    return { on: true, src: name || "onn", title: (np && np.title) || name || "Home screen", sub: np ? np.artist : "", np, color: appColor(name) };
  }
  if (!state) return { on: false, title: "Connecting…" };
  const tv = state.tv || {};
  if (!tv.online) return { on: false, src: tv.error || "", title: "TV is off" };
  if (tv.power !== "Active") return { on: false, title: tv.power === "Screen Off" ? "Screen off, sound on" : "TV is off" };
  const st = tv.streamer || {};
  const plugin = caps && caps.setup.using === "plugin";
  const streaming = state.stream && state.streamRoom !== "bedroom";
  if (streaming && (!plugin || tv.input === state.inputs.streamer)) {
    return { on: true, src: "Game Night", title: game ? game.name : "Streaming the PC", sub: game ? "Playing over Moonlight" : "Pick a game in Games", game };
  }
  if (plugin && tv.input && tv.input !== state.inputs.streamer) {
    const name = inputName(tv.input);
    if (name === "PC") return { on: true, src: "PC", title: game ? game.name : "Desktop", sub: game ? "" : "This PC is on the TV", game };
    return { on: true, src: "Input", title: name, color: appColor(name) };
  }
  if (!st.app && tv.input) return { on: true, src: "Input", title: inputName(tv.input) };
  const np = st.nowPlaying && st.nowPlaying.app ? st.nowPlaying : null;
  const name = appLabel(np ? np.app : st.app || "", np ? np.appName : st.appName);
  return { on: true, src: name || "Streamer", title: (np && np.title) || name || "Home screen", sub: np ? np.artist : "", np,
    color: name === "Home screen" ? "" : appColor(name) };
}

let drawnArt = "";
function drawScreen() {
  const s = onScreen();
  const sub = [s.src !== s.title && s.src, s.sub, s.np && s.np.state === "paused" && "Paused"].filter(Boolean).join(" · ");
  $("#onbar").classList.toggle("off", !s.on);
  $("#tv-title").textContent = s.title;
  $("#tv-sub").textContent = sub;
  $("#tv-sub").hidden = !sub;
  $("#tv-transport").hidden = !s.np;
  if (s.np) setIcon($("#tv-pp"), s.np.state === "paused" ? "play" : "pause");

  const art = s.game && s.game.art ? `/api/art/${encodeURIComponent(s.game.id)}` : "";
  drawnArt = art;
  if (tab !== "remote" || !s.on) return setGlow(tab === "remote" ? "" : glowNow);
  if (art) artColor(art).then((c) => { if (tab === "remote" && drawnArt === art) setGlow(c); });
  else setGlow(s.color || "");
}

let vol = { n: null, max: 100, muted: false, until: 0 };
function drawVolume() {
  const b = $("#vol-read");
  setIcon(b, vol.muted ? "mute" : "speaker");
  let n = b.querySelector("b");
  if (!n) b.append(n = el("b"));
  n.textContent = vol.n == null ? "" : String(vol.n);
  b.setAttribute("aria-label", `${vol.muted ? "Unmute" : "Mute"}${vol.n == null ? "" : `, volume ${vol.n}`}`);
}

// --- drawing a room --------------------------------------------------------------------

function showRoom() {
  const bedOn = bedroom();
  const plugin = !!caps && caps.setup.using === "plugin";
  $("#rooms").hidden = false;
  $$("#rooms button").forEach((b) => {
    b.textContent = roomName(b.dataset.room);
    b.hidden = b.dataset.room === "bedroom" ? !(caps && caps.bedroom) : !!caps && !caps.tv && caps.bedroom;
  });
  press($$("#rooms button"), (b) => b.dataset.room === room);
  $("#inputs").hidden = bedOn || !plugin;
  $("#tv-inputs").hidden = bedOn || plugin || !((state && state.tv && state.tv.inputs) || []).length;
  $("#bed-inputs").hidden = !bedOn || !(bed && bed.tv && bed.tv.keys);
  $("#btn-type").hidden = !bedOn && !has("type");
  drawMenus();
  $("#btn-tv-controls").hidden = bedOn || !["volumeSet", "backlight", "picture", "sound", "sleep"].some(has);
  $$("#tv-sheet [data-needs]").forEach((n) => { n.hidden = !has(n.dataset.needs); });
  $("#type-text").placeholder = "Type, or paste a link";
}

function drawRemote() {
  showRoom();
  const lit = currentPowerOn();
  renderPowerSwitch(lit);
  $("#deck").classList.toggle("idle", !lit);
  if (bedroom()) {
    const tv = (bed && bed.tv) || {}, onn = (bed && bed.onn) || {};
    $("#deck").classList.toggle("solo", !!bed && !tv.keys);
    press($$("#bed-inputs button"), (b) => lit && (b.dataset.bedInput === "onn" ? !!tv.onOnn : !tv.onOnn && tv.appName === "Roku home"));
    if (Date.now() > vol.until) vol = { n: null, max: 100, muted: false, until: 0 };
    if (!(onn.on === true)) bedNP = null;
  } else {
    const tv = (state && state.tv) || {};
    $("#deck").classList.remove("solo");
    if (state) {
      const ps5Here = state.inputs.ps5 && state.inputs.ps5 === state.inputs.pc && !state.tvDisplay;
      press($$("#inputs [data-input]"), (b) => lit && state.inputs[b.dataset.input] === tv.input && !(b.dataset.input === "pc" && ps5Here));
    }
    if (Date.now() > vol.until) vol = { n: lit && tv.volume != null ? tv.volume : null, max: tv.volumeMax || 100, muted: !!tv.muted, until: 0 };
    drawTvInputs(tv);
  }
  drawVolume();
  drawScreen();
  if (sheetOpen("input-sheet")) renderInputList();
  if (sheetOpen("tv-sheet")) renderTvControls();
}

function drawTvInputs(tv) {
  const box = $("#tv-inputs");
  if (box.hidden) return;
  const list = (tv.inputs || []).slice(0, 4);
  const key = JSON.stringify([list, tv.input]);
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  box.replaceChildren(...list.map((d) => {
    const b = btn("", d.label, () => act("/api/tv/input", { id: d.id, manual: true }));
    press([b], () => d.id === tv.input);
    return b;
  }));
}

$$("#rooms button").forEach((b) => b.addEventListener("click", () => {
  if (b.dataset.room === room) return;
  buzz();
  room = b.dataset.room;
  try { localStorage.setItem("cc_room", room); } catch { /* private mode */ }
  clearPowerPending();
  vol = { n: null, max: 100, muted: false, until: 0 };
  drawRemote();
  loadApps();
  refresh();
}));

async function pollBedNP() {
  clearTimeout(bedNPTimer);
  if (document.hidden || signedOut() || !bedroom() || tab !== "remote") return;
  const onn = bed && bed.onn;
  if (onn && onn.connected && onn.on === true) {
    try {
      const data = await api("/api/bedroom/nowplaying");
      if (!bedroom()) return;
      bedNP = data.nowPlaying && data.nowPlaying.app ? data.nowPlaying : null;
      drawScreen();
    } catch { /* the screen keeps what it had */ }
  }
  bedNPTimer = setTimeout(pollBedNP, 5000);
}

// --- power ---------------------------------------------------------------------------------

const powerEl = $("#power-switch");
const powerThumb = powerEl.querySelector(".power-thumb");
let powerPending = null;   // { room, target, until }
let powerPendingTimer = 0;
let powerDrag = null;      // { id, startX, startOn, travel, ratio, moved }

function currentPowerOn() {
  if (bedroom()) {
    const onn = (bed && bed.onn) || {}, tv = (bed && bed.tv) || {};
    return !!(tv.online && tv.power === "PowerOn") || !!(!tv.online && onn.connected && onn.on === true);
  }
  const tv = (state && state.tv) || {};
  return !!(tv.online && tv.power === "Active");
}

function clearPowerPending() {
  clearTimeout(powerPendingTimer);
  powerPending = null;
  powerEl.classList.remove("pending");
}

function renderPowerSwitch(actualOn) {
  if (powerDrag) return;
  if (powerPending && powerPending.room === room && actualOn !== powerPending.target && Date.now() < powerPending.until) {
    powerEl.setAttribute("aria-checked", String(powerPending.target));
    powerEl.classList.add("pending");
    return;
  }
  if (powerPending) clearPowerPending();
  powerEl.setAttribute("aria-checked", String(!!actualOn));
}

async function sendPower(target) {
  const forRoom = room, holdMs = target ? 10000 : 5000;
  clearTimeout(powerPendingTimer);
  powerPending = { room: forRoom, target, until: Date.now() + holdMs };
  renderPowerSwitch(!target);
  const settle = () => {
    if (!powerPending || powerPending.room !== forRoom) return;
    clearPowerPending();
    renderPowerSwitch(currentPowerOn());
  };
  powerPendingTimer = setTimeout(settle, holdMs + 50);
  const res = await act(forRoom === "bedroom" ? "/api/bedroom/tv" : "/api/tv", { action: target ? "on" : "off" },
    target ? "Turning the TV on" : "Turning the TV off");
  if (!res) settle();
}

{
  let lastUp = 0;
  const finish = (e, cancelled) => {
    if (!powerDrag || e.pointerId !== powerDrag.id) return;
    lastUp = Date.now();
    const d = powerDrag;
    powerDrag = null;
    powerEl.classList.remove("dragging", "drag-on");
    powerEl.style.removeProperty("--slide");
    const target = d.moved ? d.ratio >= 0.5 : !d.startOn;
    if (!cancelled && target !== d.startOn) sendPower(target);
    else renderPowerSwitch(currentPowerOn());
  };
  powerEl.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    e.preventDefault();
    const startOn = powerEl.getAttribute("aria-checked") === "true";
    const travel = Math.max(16, powerEl.clientWidth - powerThumb.offsetWidth - 8);
    powerDrag = { id: e.pointerId, startX: e.clientX, startY: e.clientY, startOn, travel, ratio: startOn ? 1 : 0, moved: false };
    try { powerEl.setPointerCapture(e.pointerId); } catch { /* synthetic event */ }
    powerEl.style.setProperty("--slide", String(powerDrag.ratio));
    powerEl.classList.add("dragging");
    powerEl.classList.toggle("drag-on", startOn);
  });
  powerEl.addEventListener("pointermove", (e) => {
    if (!powerDrag || e.pointerId !== powerDrag.id) return;
    const dx = e.clientX - powerDrag.startX;
    if (Math.abs(dx) >= 5) powerDrag.moved = true;
    else if (!powerDrag.moved && Math.abs(e.clientY - powerDrag.startY) > 16) return finish(e, true);  // going past, not pressing
    powerDrag.ratio = Math.max(0, Math.min(1, (powerDrag.startOn ? 1 : 0) + dx / powerDrag.travel));
    powerEl.style.setProperty("--slide", powerDrag.ratio.toFixed(3));
    powerEl.classList.toggle("drag-on", powerDrag.ratio >= 0.5);
  });
  powerEl.addEventListener("pointerup", (e) => finish(e, false));
  powerEl.addEventListener("pointercancel", (e) => finish(e, true));
  powerEl.addEventListener("click", () => {
    if (Date.now() - lastUp > 400) sendPower(powerEl.getAttribute("aria-checked") !== "true");
  });
  powerEl.addEventListener("contextmenu", (e) => e.preventDefault());
}

// --- keys --------------------------------------------------------------------------------------

// The arrows go to the box on screen. This sends them to the TV itself, for its own menus and for pop-ups
// like an update, which the box never hears about. It switches itself off after two quiet minutes.
const MENU_KEYS = ["up", "down", "left", "right", "ok", "back", "home", "settings"];
let menusTimer = 0;

function drawMenus() {
  const b = $("#btn-tv-menus");
  b.hidden = bedroom() || !has("menus") || !(state && state.tv && state.tv.padTarget === "streamer");
  if (b.hidden) setMenus(false);
  b.setAttribute("aria-pressed", String(!!menusTimer));
  $("#deck").classList.toggle("menus", !!menusTimer);
}

function setMenus(on) {
  clearTimeout(menusTimer);
  menusTimer = on ? setTimeout(() => { setMenus(false); drawMenus(); }, 120000) : 0;
}

$("#btn-tv-menus").addEventListener("click", () => {
  buzz();
  setMenus(!menusTimer);
  drawMenus();
  toast(menusTimer ? "The arrows and OK now work the TV's own menus and pop-ups" : "The arrows are back on what you're watching");
});

const pressTv = makeLane((path, body) => api(path, body, bedroom() ? 12000 : 8000).catch((e) => {
  toast(e.message, true);
  throw e;
}));

function sendKey(key, long = false, held = false) {
  const menus = !!menusTimer && !bedroom() && MENU_KEYS.includes(key);
  const body = menus ? { key, menus: true } : long ? { key, long: true } : { key };
  if (!pressTv([bedroom() ? "/api/bedroom/key" : "/api/tv/key", body], held)) return;
  if (menus) setMenus(true);
  buzz(long ? 25 : 8);
  if (key === "playpause") setTimeout(refresh, 500);
}

function sendVolume(action, held = false) {
  if (!pressTv([tvPath(), { action }], held)) return;
  buzz();
  if (action === "mute") vol.muted = !vol.muted;
  else {
    if (vol.n != null) vol.n = Math.max(0, Math.min(vol.max, vol.n + (action === "up" ? 1 : -1)));
    vol.muted = false;
  }
  vol.until = Date.now() + 1500;  // a poll that left before this press can't undo it
  drawVolume();
}

// Press and hold repeats. A finger on these may be starting to scroll the page, so a touch counts when it
// lifts, or after a moment of holding still; if the page scrolls, the browser cancels it and nothing is sent.
// The arrow ring doesn't scroll, so its keys go out at once.
function repeats(b, send, every, wanted = true) {
  const atOnce = !!b.closest("#pad");
  let delay = 0, repeat = 0, held = null;
  const stop = () => { clearTimeout(delay); clearInterval(repeat); held = null; b.classList.remove("down"); };
  const fire = () => {
    held.sent = true;
    send(false);
    if (wanted) delay = setTimeout(() => { repeat = setInterval(() => send(true), every); }, 430);
  };
  b.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    stop();
    b.classList.add("down");
    held = { x: e.clientX, y: e.clientY, sent: false, pinned: atOnce || e.pointerType === "mouse" };
    if (held.pinned) {
      e.preventDefault();
      fire();
    } else if (wanted) delay = setTimeout(fire, 220);
  });
  b.addEventListener("pointermove", (e) => {
    if (held && !held.pinned && Math.hypot(e.clientX - held.x, e.clientY - held.y) > 24) stop();
  });
  b.addEventListener("pointerup", () => {
    if (held && !held.sent) send(false);
  });
  b.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    e.preventDefault();
    e.stopPropagation();
    if (wanted || !e.repeat) send(e.repeat);
  });
  ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => b.addEventListener(ev, stop));
  b.addEventListener("contextmenu", (e) => e.preventDefault());
}

$$("[data-tv]").forEach((b) => repeats(b, (held) => sendVolume(b.dataset.tv, held), 170, b.dataset.tv !== "mute"));
$$("[data-key]").forEach((b) => {
  if (b.dataset.key !== "ok") repeats(b, (held) => sendKey(b.dataset.key, false, held), 160, ["up", "down", "left", "right"].includes(b.dataset.key));
});

// OK: a tap selects, a hold is the long press that opens options on a TV.
{
  const b = $(".pad-ok");
  let timer = 0, id = null, x = 0, y = 0, fired = false;
  const reset = () => { clearTimeout(timer); id = null; b.classList.remove("down"); };
  b.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    e.preventDefault();
    e.stopPropagation();
    reset();
    [id, x, y, fired] = [e.pointerId, e.clientX, e.clientY, false];
    try { b.setPointerCapture(e.pointerId); } catch { /* synthetic event */ }
    b.classList.add("down");
    timer = setTimeout(() => { fired = true; b.classList.remove("down"); sendKey("ok", true); }, 450);
  });
  b.addEventListener("pointermove", (e) => {
    if (id === e.pointerId && !fired && Math.hypot(e.clientX - x, e.clientY - y) > 24) reset();
  });
  b.addEventListener("pointerup", (e) => {
    if (id !== e.pointerId) return;
    const was = fired;
    reset();
    if (!was) sendKey("ok");
  });
  b.addEventListener("pointercancel", reset);
  b.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    e.preventDefault();
    e.stopPropagation();
    sendKey("ok", e.shiftKey);
  });
  b.addEventListener("contextmenu", (e) => e.preventDefault());
}

// Swipe pad: every bit of travel is one step; hold still at the end of a swipe to keep going.
{
  const box = $("#swipe");
  const STEP = 46;
  let f = null, still = 0, again = 0;
  const quiet = () => { clearTimeout(still); clearInterval(again); };
  const settle = () => {
    quiet();
    still = setTimeout(() => {
      if (!f) return;
      if (f.key) again = setInterval(() => sendKey(f.key, false, true), 170);
      else { f.done = true; sendKey("ok", true); }
    }, 450);
  };
  box.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    if (f) return;
    box.setPointerCapture(e.pointerId);
    f = { id: e.pointerId, x: e.clientX, y: e.clientY, far: 0, key: "", done: false };
    box.classList.add("touching");
    settle();
  });
  box.addEventListener("pointermove", (e) => {
    if (!f || e.pointerId !== f.id || f.done) return;
    const r = box.getBoundingClientRect();
    box.style.setProperty("--x", `${e.clientX - r.left}px`);
    box.style.setProperty("--y", `${e.clientY - r.top}px`);
    const dx = e.clientX - f.x, dy = e.clientY - f.y;
    f.far = Math.max(f.far, Math.hypot(dx, dy));
    if (Math.max(Math.abs(dx), Math.abs(dy)) < STEP) return;
    f.key = Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
    f.x = e.clientX;
    f.y = e.clientY;
    sendKey(f.key);
    settle();
  });
  const end = (e) => {
    if (!f || e.pointerId !== f.id) return;
    const tap = e.type === "pointerup" && !f.done && !f.key && f.far < 12;
    f = null;
    quiet();
    box.classList.remove("touching");
    if (tap) sendKey("ok");
  };
  box.addEventListener("pointerup", end);
  box.addEventListener("pointercancel", end);
  box.addEventListener("contextmenu", (e) => e.preventDefault());
}

function applySwipe() {
  $("#pad").hidden = prefs.swipe;
  $("#swipe").hidden = !prefs.swipe;
  $("#btn-swipe").setAttribute("aria-pressed", String(prefs.swipe));
  $("#pref-swipe").setAttribute("aria-pressed", String(prefs.swipe));
}
$("#btn-swipe").addEventListener("click", () => { buzz(); setPref("swipe", !prefs.swipe); applySwipe(); });

// --- inputs --------------------------------------------------------------------------------------

$$("#inputs [data-input]").forEach((b) => b.addEventListener("click", () => act("/api/tv/input", { id: b.dataset.input })));
$$("[data-bed-input]").forEach((b) => b.addEventListener("click", () => act("/api/bedroom/input", { id: b.dataset.bedInput })));

// Like the Input button on the TV's own remote: every input the TV lists, named the way it names them.
function renderInputList() {
  const tv = (state && state.tv) || {};
  const list = tv.inputs || [];
  if (!list.length) {
    const why = tv.online ? "The TV hasn't listed its inputs yet." : "Turn the TV on to see its inputs.";
    redraw($("#input-list"), why, () => [el("p", "muted", why)]);
    return;
  }
  redraw($("#input-list"), [list, tv.input], () => list.map((d) => {
    const isOn = d.id === tv.input, port = String(d.id).replace(/_/g, " ");
    return row({ ic: "input", name: d.label || port, on: isOn, cls: d.connected ? "" : "dim", end: isOn ? "check" : "",
      sub: [d.label && d.label !== port ? port : "", isOn ? "On now" : d.connected ? "" : "Nothing plugged in"].filter(Boolean).join(" · "),
      click: () => { closeSheet("input-sheet"); if (!isOn) act("/api/tv/input", { id: d.id, manual: true }); } });
  }));
}
$("#btn-input").addEventListener("click", () => { renderInputList(); openSheet("input-sheet"); refresh(); });

// --- picture and sound sheet ------------------------------------------------------------------------

function slider(input, read, show, send, ms = 180) {
  let timer = 0, next = null, sending = false;
  // One value at a time, always ending on the newest: an older one must never land last.
  const push = async (value) => {
    next = value;
    if (sending) return;
    sending = true;
    while (next !== null) {
      const v = next;
      next = null;
      await send(v);
    }
    sending = false;
  };
  const s = { busy: false, set(v) { if (!s.busy) { input.value = String(v); draw(); } } };
  const draw = () => {
    input.style.setProperty("--p", String((input.value - input.min) / (input.max - input.min)));
    read.textContent = show(Number(input.value));
  };
  input.addEventListener("input", () => {
    s.busy = true;
    draw();
    clearTimeout(timer);
    timer = setTimeout(() => push(Number(input.value)), ms);
  });
  input.addEventListener("change", () => {
    clearTimeout(timer);
    draw();
    push(Number(input.value));
    setTimeout(() => { s.busy = false; }, 900);  // let the last value land before polls draw again
  });
  draw();
  return s;
}

const tvVol = slider($("#tv-vol"), $("#tv-vol-read"), String, (value) => {
  vol = { ...vol, n: value, muted: false, until: Date.now() + 1500 };
  drawVolume();
  return api("/api/tv", { action: "volume", value }, 8000).catch((e) => toast(e.message, true));
});
const tvBack = slider($("#tv-back"), $("#tv-back-read"), (v) => `${v}%`, (level) =>
  api("/api/tv/backlight", { level }, 8000).catch((e) => toast(e.message, true)), 220);

function renderTvControls() {
  const tv = (state && state.tv) || {};
  $("#tv-vol").max = String(tv.volumeMax || 100);
  if (tv.volume != null) tvVol.set(tv.volume);
  if (typeof tv.backlight === "number" && tv.backlight >= 0) tvBack.set(tv.backlight);
  const left = Math.ceil(Number(tv.sleepLeft || 0) / 60);
  $("#tv-sleep-note").textContent = left > 0 ? `· ${left} min left` : "";
  press($$("#tv-sleep-chips button"), (b) => b.dataset.sleep === "0" && left <= 0);
  press($$("#tv-sound-chips button"), (b) => tv.soundMode && b.dataset.sound === tv.soundMode);
  press($$("#tv-pic-chips button"), (b) => tv.pictureMode && b.dataset.pic === tv.pictureMode);
  $("#tv-screen-btn").disabled = !currentPowerOn();
}
$("#btn-tv-controls").addEventListener("click", () => { renderTvControls(); openSheet("tv-sheet"); refresh(); });
$("#tv-screen-btn").addEventListener("click", () => act("/api/tv/screen", {}, "Switched the screen, sound stays on"));
$("#tv-sleep-chips").addEventListener("click", (e) => {
  const b = e.target.closest("[data-sleep]");
  if (b) act("/api/tv/sleep", { minutes: Number(b.dataset.sleep) }, b.dataset.sleep === "0" ? "Sleep timer off" : `The TV turns off in ${b.textContent}`);
});
$("#tv-pic-chips").addEventListener("click", (e) => {
  const b = e.target.closest("[data-pic]");
  if (b) act("/api/tv/picture", { mode: b.dataset.pic }, `Picture: ${b.textContent}`);
});
$("#tv-sound-chips").addEventListener("click", (e) => {
  const b = e.target.closest("[data-sound]");
  if (b) act("/api/tv/sound", { mode: b.dataset.sound }, `Sound: ${b.textContent}`);
});
$("#btn-findremote").addEventListener("click", () => act("/api/tv/findremote", {}, "The remote is ringing"));

// --- typing and links ---------------------------------------------------------------------------------

const HTTP_URL_RE = /^https?:\/\/\S+$/i;
$("#btn-type").addEventListener("click", (e) => {
  buzz();
  const form = $("#type-form");
  form.hidden = !form.hidden;
  e.currentTarget.setAttribute("aria-expanded", String(!form.hidden));
  if (!form.hidden) $("#type-text").focus();
});
$("#type-text").addEventListener("input", (e) => {
  $("#type-submit").textContent = HTTP_URL_RE.test(e.target.value.trim()) ? "Open" : "Send";
});
$("#type-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#type-text"), text = input.value.trim(), base = bedroom() ? "/api/bedroom" : "/api/tv";
  if (!text) return;
  const link = HTTP_URL_RE.test(text);
  if (await act(`${base}/${link ? "link" : "type"}`, link ? { url: text } : { text }, link ? "Opened on the TV" : "Typed on the TV")) {
    input.value = "";
    $("#type-submit").textContent = "Send";
  }
});

// --- apps ------------------------------------------------------------------------------------------------

async function loadApps() {
  const forRoom = room;
  let apps = [], error = "";
  try {
    const data = await api(forRoom === "bedroom" ? "/api/bedroom/apps" : "/api/apps");
    apps = data.apps || [];
  } catch (e) { error = e.message; }
  if (forRoom !== room) return;  // the room changed while this loaded
  appList = apps;
  const box = $("#apps");
  if (!apps.length) {
    box.replaceChildren(el("p", "muted", error ? `Couldn't load the apps: ${error}` : "No apps to show while the TV is off."));
    return;
  }
  box.replaceChildren(...apps.map((a) => {
    const b = btn("app", null, () => (forRoom === "bedroom"
      ? act("/api/bedroom/app", { pkg: a.pkg }, `Opening ${a.name}`)
      : act("/api/tv/app", { name: a.name }, `Opening ${a.name}`)));
    const tile = el("i", "", [...a.name][0].toUpperCase());
    tile.style.setProperty("--app", appColor(a.name));
    b.append(tile, el("span", "", a.name));
    return b;
  }));
  drawScreen();
}

// --- a link shared to the app (Android's share menu) -------------------------------------------------------

function checkSharedLink() {
  const params = new URLSearchParams(location.search);
  const m = (params.get("share_url") || params.get("share_text") || "").match(/https?:\/\/[^\s]+/i);
  if (!m) return;
  const url = m[0];
  $("#share-url").textContent = url;
  const go = (path, where) => () => { closeSheet("share-sheet"); act(path, { url }, `Opened ${where}`); };
  const rows = [];
  if (caps.tv && has("link")) rows.push(row({ ic: "tv", name: roomName("living"), sub: "On the TV", click: go("/api/tv/link", "on the TV") }));
  if (caps.bedroom) rows.push(row({ ic: "bed", name: roomName("bedroom"), sub: "On the TV", click: go("/api/bedroom/link", "on the TV") }));
  if (bedroom()) rows.reverse();
  rows.push(row({ ic: "pc", name: "This PC", sub: "In the browser", click: go("/api/send/link", "on the PC") }));
  $("#share-where").replaceChildren(...rows);
  openSheet("share-sheet");
}
