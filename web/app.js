"use strict";

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

let state = null;
let games = [];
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
    state = await api("/api/state");
    render();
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
  const busy = state && state.job && state.job.running;
  pollTimer = setTimeout(refresh, busy ? 700 : 2500);
}

function stopPolling() {
  clearTimeout(pollTimer);
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !$("#app").hidden) refresh();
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

// --- remote ------------------------------------------------------------------

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-tv]");
  if (b) act("/api/tv", { action: b.dataset.tv });
  const inp = e.target.closest("[data-input]");
  if (inp) act("/api/tv/input", { id: inp.dataset.input });
});

// D-pad keys repeat while held.
$$("[data-key]").forEach((b) => {
  let delay = 0, repeat = 0;
  const send = () => {
    buzz();
    api("/api/tv/key", { key: b.dataset.key }).catch((e) => toast(e.message, true));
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
  if (await act("/api/tv/type", { text }, "Sent to the TV")) input.value = "";
});

async function loadApps() {
  const box = $("#apps");
  let apps = [];
  try {
    apps = (await api("/api/apps")).apps || [];
  } catch { /* shown as empty below */ }
  if (!apps.length) {
    const p = document.createElement("p");
    p.className = "empty";
    p.textContent = "No Streamer apps (is the TV Remote plugin loaded?)";
    box.replaceChildren(p);
    return;
  }
  box.replaceChildren(...apps.map((a) => {
    const b = document.createElement("button");
    b.textContent = a.name;
    b.addEventListener("click", () => act("/api/tv/app", { name: a.name }, `Opening ${a.name}`));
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

// --- tabs --------------------------------------------------------------------

$$(".tabs button").forEach((b) => b.addEventListener("click", () => {
  buzz();
  $$(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
  $("#tab-remote").hidden = b.dataset.tab !== "remote";
  $("#tab-games").hidden = b.dataset.tab !== "games";
  if (b.dataset.tab === "games") loadGames();
}));

// --- start -------------------------------------------------------------------

function startApp() {
  $("#login").hidden = true;
  $("#app").hidden = false;
  refresh();
  loadApps();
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
