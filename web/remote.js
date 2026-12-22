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

// --- the miniature TV ----------------------------------------------------------------

const ticks = $("#osd-ticks");
for (let i = 0; i < 24; i++) ticks.append(el("i"));

// What the screen should say, for either room.
function onScreen() {
  const job = (now && now.job) || {};
  if (job.running) {
    return { on: true, src: job.name, title: job.step || "Starting", busy: true,
      line: job.n ? Math.max(0.04, (job.i - 1) / job.n) : -1 };
  }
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
    color: name === "Home screen" ? "" : appColor(name),
    line: np && np.duration ? Math.min(1, (np.position || 0) / np.duration) : null };
}

let drawnArt = "";
function drawScreen() {
  const s = onScreen();
  $("#tvset").classList.toggle("off", !s.on);
  $("#tvset").classList.toggle("busy", !!s.busy);
  const src = s.src && s.src !== s.title ? s.src : s.on ? "" : roomName(room);
  $("#tv-src").textContent = s.np && s.np.state === "paused" ? `${src || s.title} · Paused` : src;
  $("#tv-title").textContent = s.title;
  $("#tv-sub").textContent = s.sub || "";
  $("#tv-transport").hidden = !s.np;
  if (s.np) setIcon($("#tv-pp"), s.np.state === "paused" ? "play" : "pause");
  const line = $("#tv-line");
  line.hidden = s.line == null;
  line.classList.toggle("wait", s.line === -1);
  line.firstElementChild.style.width = s.line >= 0 ? `${s.line * 100}%` : "";

  const art = s.game && s.game.art ? `/api/art/${encodeURIComponent(s.game.id)}` : "";
  const img = $("#tv-art");
  img.hidden = !art;
  if (art !== drawnArt) {
    drawnArt = art;
    if (art) img.src = art;
    else img.removeAttribute("src");
  }
  if (tab !== "remote" || !s.on) return setGlow(tab === "remote" ? "" : glowNow);
  if (art) artColor(art).then((c) => { if (tab === "remote" && drawnArt === art) setGlow(c); });
  else setGlow(s.color || "");
}

// Every press answers on the screen, the way a TV's own display does.
const KEY_ICONS = { up: "up", down: "down", left: "left", right: "right", back: "back", home: "home",
  playpause: "playpause", next: "next", previous: "prev", settings: "gear" };
let osdKeyTimer = 0, osdVolTimer = 0;

function flashKey(key) {
  const box = $("#osd-key");
  box.replaceChildren(KEY_ICONS[key] ? icon(KEY_ICONS[key]) : el("b", "", "OK"));
  box.className = "osd-key";
  void box.offsetWidth;
  box.className = `osd-key show ${key}`;
  clearTimeout(osdKeyTimer);
  osdKeyTimer = setTimeout(() => { box.className = "osd-key"; }, 420);
}

let vol = { n: null, max: 100, muted: false, until: 0 };
function showVolume(n, muted, max = 100) {
  const box = $("#osd-vol");
  box.classList.toggle("muted", muted);
  setIcon($("#osd-vol-icon"), muted ? "mute" : "speaker");
  $("#osd-vol-n").textContent = n == null ? "" : String(n);
  ticks.hidden = n == null;
  if (n != null) [...ticks.children].forEach((t, i) => t.classList.toggle("on", i < Math.round(n / max * 24)));
  box.classList.add("show");
  clearTimeout(osdVolTimer);
  osdVolTimer = setTimeout(() => box.classList.remove("show"), 1400);
}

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
    powerDrag = { id: e.pointerId, startX: e.clientX, startOn, travel, ratio: startOn ? 1 : 0, moved: false };
    try { powerEl.setPointerCapture(e.pointerId); } catch { /* synthetic event */ }
    powerEl.style.setProperty("--slide", String(powerDrag.ratio));
    powerEl.classList.add("dragging");
    powerEl.classList.toggle("drag-on", startOn);
  });
  powerEl.addEventListener("pointermove", (e) => {
    if (!powerDrag || e.pointerId !== powerDrag.id) return;
    const dx = e.clientX - powerDrag.startX;
    if (Math.abs(dx) >= 5) powerDrag.moved = true;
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

function sendKey(key, long = false) {
  buzz(long ? 25 : 8);
  flashKey(key);
  api(bedroom() ? "/api/bedroom/key" : "/api/tv/key", long ? { key, long: true } : { key })
    .catch((e) => toast(e.message, true));
  if (key === "playpause") setTimeout(refresh, 500);
}

function sendVolume(action) {
  buzz();
  if (action === "mute") vol.muted = !vol.muted;
  else {
    if (vol.n != null) vol.n = Math.max(0, Math.min(vol.max, vol.n + (action === "up" ? 1 : -1)));
    vol.muted = false;
  }
  vol.until = Date.now() + 1500;  // a poll that left before this press can't undo it
  drawVolume();
  showVolume(vol.n, vol.muted, vol.max);
  api(tvPath(), { action }).catch((e) => toast(e.message, true));
}

// Press and hold repeats.
function repeats(b, send, every, wanted = true) {
  let delay = 0, repeat = 0;
  const stop = () => { clearTimeout(delay); clearInterval(repeat); b.classList.remove("down"); };
  b.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 && e.pointerType === "mouse") return;
    e.preventDefault();
    stop();
    b.classList.add("down");
    send();
    if (wanted) delay = setTimeout(() => { repeat = setInterval(send, every); }, 430);
  });
  b.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    e.preventDefault();
    e.stopPropagation();
    send();
  });
  ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => b.addEventListener(ev, stop));
  b.addEventListener("contextmenu", (e) => e.preventDefault());
}

$$("[data-tv]").forEach((b) => repeats(b, () => sendVolume(b.dataset.tv), 170, b.dataset.tv !== "mute"));
$$("[data-key]").forEach((b) => {
  if (b.dataset.key !== "ok") repeats(b, () => sendKey(b.dataset.key), 160, ["up", "down", "left", "right"].includes(b.dataset.key));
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
      if (f.key) again = setInterval(() => sendKey(f.key), 170);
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
    $("#input-list").replaceChildren(el("p", "muted", tv.online ? "The TV hasn't listed its inputs yet." : "Turn the TV on to see its inputs."));
    return;
  }
  $("#input-list").replaceChildren(...list.map((d) => {
    const isOn = d.id === tv.input, port = String(d.id).replace(/_/g, " ");
    return row({ ic: "input", name: d.label || port, on: isOn, cls: d.connected ? "" : "dim", end: isOn ? "check" : "",
      sub: [d.label && d.label !== port ? port : "", isOn ? "On now" : d.connected ? "" : "Nothing plugged in"].filter(Boolean).join(" · "),
      click: () => { closeSheet("input-sheet"); if (!isOn) act("/api/tv/input", { id: d.id, manual: true }); } });
  }));
}
$("#btn-input").addEventListener("click", () => { renderInputList(); openSheet("input-sheet"); refresh(); });

// --- picture and sound sheet ------------------------------------------------------------------------

function slider(input, read, show, send, ms = 180) {
  let timer = 0;
  const s = { busy: false, set(v) { if (!s.busy) { input.value = String(v); draw(); } } };
  const draw = () => {
    input.style.setProperty("--p", String((input.value - input.min) / (input.max - input.min)));
    read.textContent = show(Number(input.value));
  };
  input.addEventListener("input", () => {
    s.busy = true;
    draw();
    clearTimeout(timer);
    timer = setTimeout(() => send(Number(input.value)), ms);
  });
  input.addEventListener("change", () => {
    clearTimeout(timer);
    send(Number(input.value));
    setTimeout(() => { s.busy = false; }, 900);  // let the last value land before polls draw again
  });
  draw();
  return s;
}

const tvVol = slider($("#tv-vol"), $("#tv-vol-read"), String, (value) => {
  vol = { ...vol, n: value, muted: false, until: Date.now() + 1500 };
  drawVolume();
  api("/api/tv", { action: "volume", value }).catch((e) => toast(e.message, true));
});
const tvBack = slider($("#tv-back"), $("#tv-back-read"), (v) => `${v}%`, (level) =>
  api("/api/tv/backlight", { level }).catch((e) => toast(e.message, true)), 220);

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
