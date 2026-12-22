"use strict";
// Shared by every part of the app: talking to the PC, sheets, toasts, taps, colours.

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

function el(tag, cls = "", text = "") {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== "") node.textContent = text;
  return node;
}

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "i");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", `/icons.svg#${name}`);
  svg.append(use);
  return svg;
}

function setIcon(box, name) {
  const use = box.querySelector("use");
  const href = `/icons.svg#${name}`;
  if (!use) box.prepend(icon(name));
  else if (use.getAttribute("href") !== href) use.setAttribute("href", href);
}

function btn(cls, label, onClick) {
  const b = el("button", cls);
  b.type = "button";
  if (label) b.append(label);
  if (onClick) b.addEventListener("click", onClick);
  return b;
}

// A list row: icon, name, small print, and what happens on tap.
function row({ ic, name, sub = "", on = false, end = "", cls = "", click }) {
  const b = btn(`row ${cls}${on ? " on" : ""}`.trim(), null, click);
  if (ic) b.append(icon(ic));
  const text = el("span");
  text.append(el("b", "", name));
  if (sub) text.append(el("small", "", sub));
  b.append(text);
  if (end) {
    const e = icon(end);
    e.setAttribute("data-end", "");
    b.append(e);
  }
  return b;
}

function press(btns, isOn) {
  for (const b of btns) {
    const on = !!isOn(b);
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", String(on));
  }
}

// Redraws a list only when what it shows has changed. A button that a poll replaces between the finger
// landing and lifting never gets the click. `shows` holds everything the buttons say or act on.
function redraw(box, shows, build) {
  const key = JSON.stringify(shows);
  if (box.dataset.shows === key) return;
  box.dataset.shows = key;
  box.replaceChildren(...build());
}

// --- what this phone remembers -------------------------------------------------

function recall(key, fallback) {
  try {
    const v = JSON.parse(localStorage.getItem(key));
    return v === null ? fallback : v;
  } catch { return fallback; }
}

function remember(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private mode */ }
}

const prefs = { look: "pc", haptics: true, swipe: false, ...recall("cc_prefs", {}) };
function setPref(key, value) {
  prefs[key] = value;
  remember("cc_prefs", prefs);
}

let caps = null;        // what this home has (/api/caps)
let tab = "remote";
const signedOut = () => $("#app").hidden;
const has = (feature) => !!caps && caps.features.includes(feature);
const roomName = (r) => (caps && caps.names[r]) || (r === "bedroom" ? "Bedroom" : "Living room");

// --- api -------------------------------------------------------------------------

class Unreachable extends Error {}

// Every request has a time limit: a PC that's asleep doesn't refuse a connection, it just never answers.
// Limits stay above the PC's own for the same job, so a slow TV isn't mistaken for a missing PC.
async function api(path, body, ms = body === undefined ? 20000 : 60000) {
  const opts = body === undefined
    ? { credentials: "same-origin" }
    : { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Couch": "1" },
        body: JSON.stringify(body) };
  const stop = new AbortController();
  const late = setTimeout(() => stop.abort(), ms);
  let res, data;
  try {
    res = await fetch(path, { ...opts, signal: stop.signal });
    data = await res.json().catch((e) => {
      if (stop.signal.aborted) throw e;
      return { ok: false, error: "The PC gave an answer this app can't read" };
    });
  } catch {
    if (path !== "/api/now") checkNow();
    throw new Unreachable("Can't reach the PC");
  } finally {
    clearTimeout(late);
  }
  if (res.status === 401) {
    showLogin();
    throw new Error("Sign in first");
  }
  if (!res.ok || data.ok === false) {
    const why = data.error || `The PC answered with error ${res.status}`;
    throw new Error(why[0].toUpperCase() + why.slice(1));
  }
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

// --- taps you can feel -------------------------------------------------------------
// Android vibrates. An iPhone has no vibration for web pages, but flipping a native switch
// ticks, so a hidden one gets flipped (iOS 18 and later; older ones just stay quiet).

let ticker = null;
if (!navigator.vibrate && "ontouchend" in document) {
  ticker = el("label", "ticker");
  ticker.setAttribute("aria-hidden", "true");
  const sw = el("input");
  sw.type = "checkbox";
  sw.setAttribute("switch", "");
  sw.tabIndex = -1;
  ticker.append(sw);
  document.body.append(ticker);
}

function buzz(pattern = 8) {
  if (!prefs.haptics) return;
  try {
    if (navigator.vibrate) navigator.vibrate(pattern);
    else if (ticker && !/^(INPUT|TEXTAREA)$/.test((document.activeElement || {}).tagName)) ticker.click();
  } catch { /* not allowed yet */ }
}

// A finger that lands on a slider may only be scrolling past it, and some phones move the slider the
// moment it's touched. So a touch changes nothing for the first quarter second unless it goes sideways,
// and if the page scrolls instead, the slider goes back to where it was.
function steady(input) {
  let t = null;
  const tell = (type) => {
    const e = new Event(type, { bubbles: true });
    e.ours = true;
    input.dispatchEvent(e);
  };
  const scroller = () => {
    let n = input.parentElement;
    while (n && !(n.scrollHeight > n.clientHeight && /auto|scroll/.test(getComputedStyle(n).overflowY))) n = n.parentElement;
    return n;
  };
  const watch = () => {
    if (!t || t.dropped || t.sideways || !t.box || Math.abs(t.box.scrollTop - t.top) < 6) return;
    t.dropped = true;
    input.value = t.value;
    if (!t.passed) return;
    tell("input");  // it already went out: send the old value after it
    tell("change");
  };
  input.addEventListener("pointerdown", (e) => {
    if (t && t.box) t.box.removeEventListener("scroll", watch);
    t = null;
    if (e.pointerType === "mouse") return;
    const box = scroller();
    t = { value: input.value, x: e.clientX, at: performance.now(), box, top: box ? box.scrollTop : 0 };
    if (box) box.addEventListener("scroll", watch, { passive: true });
  });
  input.addEventListener("pointermove", (e) => { if (t && Math.abs(e.clientX - t.x) > 8) t.sideways = true; });
  input.addEventListener("input", (e) => {
    if (!t || e.ours) return;
    if (t.dropped || (!t.sideways && performance.now() - t.at < 250)) {
      t.waiting = true;
      e.stopImmediatePropagation();
    } else t.passed = true;
  });
  input.addEventListener("change", (e) => {
    if (!t || e.ours) return;
    if (t.dropped) return e.stopImmediatePropagation();
    if (t.waiting && !t.passed) tell("input");  // a quick tap: what was held back counts after all
  });
}
$$('input[type="range"]').forEach(steady);  // first in line, before anything else listens to them

let toastTimer = 0;
function toast(text, bad = false) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.toggle("bad", bad);
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, bad ? 4500 : 2200);
}

// Buttons that do something you can't take back: hold until the ring closes.
function holdToConfirm(b, go, ms = 900) {
  let timer = 0;
  const stop = () => {
    clearTimeout(timer);
    timer = 0;
    b.classList.remove("filling");
  };
  const start = () => {
    if (timer || b.disabled) return;
    buzz();
    b.style.setProperty("--hold", `${ms}ms`);
    b.classList.add("filling");
    timer = setTimeout(() => {
      stop();
      buzz([20, 40, 30]);
      go();
    }, ms);
  };
  b.addEventListener("pointerdown", (e) => { if (e.button === 0) start(); });
  ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => b.addEventListener(ev, stop));
  b.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && !e.repeat) { e.preventDefault(); start(); } });
  b.addEventListener("keyup", stop);
  b.addEventListener("blur", stop);
  b.addEventListener("contextmenu", (e) => e.preventDefault());
}

// --- sheets --------------------------------------------------------------------------
// Close with the X, a tap outside, a drag down, Escape or the phone's back gesture.

const openSheets = [];
let backGuard = false;  // one history entry stands in for "a sheet is open"

$$(".scrim").forEach((scrim) => {
  const sheet = scrim.querySelector(".sheet");
  sheet.tabIndex = -1;
  const top = el("div", "sheet-top");
  top.append(el("i"));
  const x = btn("sheet-x", icon("close"), () => closeSheet(scrim.id));
  x.setAttribute("aria-label", "Close");
  top.append(x);
  sheet.prepend(top);
  scrim.addEventListener("click", (e) => { if (e.target === scrim) closeSheet(scrim.id); });

  let from = null;
  top.addEventListener("pointerdown", (e) => {
    if (e.target.closest(".sheet-x")) return;
    from = { y: e.clientY, at: e.timeStamp };
    top.setPointerCapture(e.pointerId);
    sheet.classList.add("dragging");
  });
  top.addEventListener("pointermove", (e) => {
    if (from) sheet.style.transform = `translateY(${Math.max(0, e.clientY - from.y)}px)`;
  });
  const end = (e) => {
    if (!from) return;
    const dy = e.clientY - from.y, fast = dy / Math.max(1, e.timeStamp - from.at) > 0.5;
    from = null;
    sheet.classList.remove("dragging");
    sheet.style.transform = "";
    if (e.type === "pointerup" && (dy > 110 || (fast && dy > 24))) closeSheet(scrim.id);
  };
  top.addEventListener("pointerup", end);
  top.addEventListener("pointercancel", end);
});

function layerSheets() {
  const top = openSheets[openSheets.length - 1];
  $("#app").inert = !!top;
  $$(".scrim").forEach((s) => { s.inert = !!top && s.id !== top.id; });
}

function openSheet(id) {
  const scrim = $(`#${id}`);
  if (!scrim.hidden) return;
  buzz();
  openSheets.push({ id, back: document.activeElement });
  scrim.style.zIndex = String(40 + openSheets.length);
  scrim.hidden = false;
  scrim.querySelector(".sheet").scrollTop = 0;
  layerSheets();
  scrim.querySelector(".sheet").focus({ preventScroll: true });
  if (!backGuard) {
    backGuard = true;
    try { history.pushState({ sheet: true }, ""); } catch { /* ignore */ }
  }
}

function closeSheet(id) {
  const at = openSheets.findIndex((s) => s.id === id);
  if (at < 0) return;
  const [gone] = openSheets.splice(at, 1);
  $(`#${id}`).hidden = true;
  layerSheets();
  if (gone.back && gone.back.isConnected) gone.back.focus({ preventScroll: true });
  $(`#${id}`).dispatchEvent(new Event("sheetclose"));
}

const sheetOpen = (id) => !$(`#${id}`).hidden;
const closeTopSheet = () => { if (openSheets.length) closeSheet(openSheets[openSheets.length - 1].id); };

window.addEventListener("popstate", () => {
  backGuard = false;
  if (!openSheets.length) return;
  closeTopSheet();
  if (openSheets.length) {
    backGuard = true;
    history.pushState({ sheet: true }, "");
  }
});

// --- colour ----------------------------------------------------------------------------

const APP_COLORS = [[/youtube|smarttube/i, "#ff3d3d"], [/netflix/i, "#e50914"], [/plex/i, "#e5a00d"],
  [/spotify/i, "#1ed760"], [/disney/i, "#3a7bff"], [/twitch/i, "#9b5cff"], [/prime|amazon/i, "#1a98ff"],
  [/hulu/i, "#1ce783"], [/\bmax\b|hbo/i, "#7a5cff"], [/apple/i, "#c9ccd6"], [/stremio/i, "#8a5aff"],
  [/crunchyroll/i, "#ff7a1f"], [/jellyfin/i, "#a95ce0"], [/kodi/i, "#17b2e7"], [/paramount/i, "#1f74ff"],
  [/peacock/i, "#f6c944"], [/tubi/i, "#ff5a36"], [/pluto/i, "#ffe14d"], [/nuvio/i, "#5ad1c8"],
  [/moonlight|limelight/i, "#8fb8ff"], [/steam/i, "#66c0f4"], [/firefox/i, "#ff8a3d"], [/browser|chrome/i, "#5b9dff"]];

function hashHue(name) {
  let h = 0;
  for (const ch of String(name)) h = (h * 31 + ch.codePointAt(0)) % 360;
  return h;
}

function appColor(name) {
  const hit = APP_COLORS.find(([re]) => re.test(name));
  return hit ? hit[1] : `hsl(${hashHue(name)} 52% 58%)`;
}

let glowNow = "";
function setGlow(color) {
  if (color === glowNow) return;
  glowNow = color;
  if (color) document.documentElement.style.setProperty("--glow", color);
  else document.documentElement.style.removeProperty("--glow");
}

// The colour a picture feels like: its most common vivid one.
const artColors = new Map();
async function artColor(src) {
  if (artColors.has(src)) return artColors.get(src);
  let color = "";
  try {
    const img = new Image();
    img.src = src;
    await img.decode();
    const c = document.createElement("canvas");
    c.width = c.height = 28;
    const g = c.getContext("2d", { willReadFrequently: true });
    g.drawImage(img, 0, 0, 28, 28);
    const px = g.getImageData(0, 0, 28, 28).data;
    const bins = new Map();
    for (let i = 0; i < px.length; i += 4) {
      const [r, gr, b] = [px[i], px[i + 1], px[i + 2]];
      const hi = Math.max(r, gr, b), lo = Math.min(r, gr, b);
      const weight = (hi - lo) / 255 * (hi / 255) + 0.01;
      const key = (r >> 5) << 6 | (gr >> 5) << 3 | b >> 5;
      const bin = bins.get(key) || [0, 0, 0, 0];
      bin[0] += weight; bin[1] += r * weight; bin[2] += gr * weight; bin[3] += b * weight;
      bins.set(key, bin);
    }
    const [w, r, gr, b] = [...bins.values()].sort((x, y) => y[0] - x[0])[0];
    const lift = Math.max(1, 170 / Math.max(1, Math.max(r, gr, b) / w));  // dark covers still light the room
    color = `rgb(${[r, gr, b].map((v) => Math.round(Math.min(255, v / w * lift))).join(" ")})`;
  } catch { /* no picture, no colour */ }
  if (artColors.size > 60) artColors.clear();
  artColors.set(src, color);
  return color;
}

// --- time ---------------------------------------------------------------------------------

function clock(s) {
  s = Math.max(0, Math.floor(s));
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  return `${h ? `${h}:${String(m).padStart(2, "0")}` : m}:${String(s % 60).padStart(2, "0")}`;
}

function span(minutes) {
  minutes = Math.round(minutes);
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  return h >= 10 || minutes % 60 === 0 ? `${h} h` : `${h} h ${minutes % 60} min`;
}

function ago(seconds) {
  const m = (Date.now() / 1000 - seconds) / 60;
  if (m < 2) return "just now";
  if (m < 60) return `${Math.round(m)} min ago`;
  if (m < 60 * 24) return `${Math.round(m / 60)} h ago`;
  const d = Math.round(m / 60 / 24);
  if (d < 14) return d === 1 ? "yesterday" : `${d} days ago`;
  return d < 60 ? `${Math.round(d / 7)} weeks ago` : d < 700 ? `${Math.round(d / 30)} months ago` : `${Math.round(d / 365)} years ago`;
}

// --- games' covers (used on the TV, in Games and in the bar) --------------------------------

function cover(game, cls = "cover") {
  const box = el("div", cls);
  const plain = () => {
    box.classList.add("text");
    box.style.setProperty("--hue", hashHue(game.name));
    box.replaceChildren(el("b", "", game.name));
  };
  if (!game.art) {
    plain();
    return box;
  }
  const img = el("img");
  img.loading = "lazy";
  img.decoding = "async";
  img.alt = "";
  img.addEventListener("error", plain);
  img.src = `/api/art/${encodeURIComponent(game.id)}`;
  box.append(img);
  return box;
}
