"use strict";
// Starts the app: signing in, the tabs, and the polling that keeps every part current.

let now = null;          // /api/now: the job, timers, the running game and what's playing
let nowTimer = 0, pollTimer = 0;
let refreshSeq = 0;
let misses = 0;          // failed polls in a row
let nowSeq = 0, nowBusy = false;

// --- sign in ---------------------------------------------------------------------------

let pin = "";

function showLogin() {
  $("#away").hidden = true;
  if (!$("#login").hidden) return;  // several polls can hear "signed out" at once
  stopPolling();
  if (!signedOut()) leavePcTab(false);
  while (openSheets.length) closeTopSheet();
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
  if (pin.length === 4) return;  // still checking the last one
  buzz();
  $("#pin-error").textContent = "";
  pin = d === "del" ? pin.slice(0, -1) : pin + d;
  drawPin();
  if (pin.length === 4) signIn({ pin });
}

async function signIn(body) {
  try {
    await api("/api/login", body);
    pin = "";
    await startApp();
  } catch (e) {
    $("#pin-error").textContent = e.message;
    const dots = $("#pin-dots");
    dots.classList.remove("shake");
    void dots.offsetWidth;
    dots.classList.add("shake");
    buzz([30, 40, 30]);
    setTimeout(() => { pin = ""; drawPin(); }, 350);
  }
}

$("#pinpad").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b) pressDigit(b.dataset.d);
});

// --- polling -------------------------------------------------------------------------------

const wantsRoom = () => ["remote", "scenes"].includes(tab) && (caps.tv || caps.bedroom);

async function refresh() {
  clearTimeout(pollTimer);
  if (!caps || document.hidden || signedOut() || !wantsRoom()) return;
  const seq = ++refreshSeq;
  try {
    const next = await api(bedroom() ? "/api/bedroom" : "/api/state");
    if (seq !== refreshSeq) return;
    const first = bedroom() ? !bed : !state;
    if (bedroom()) bed = next;
    else state = next;
    if (first && bedroom()) pollBedNP();
    drawRemote();
    if (tab === "scenes") drawFeatures();
  } catch { /* pollNow notices a PC that's gone */ }
  if (seq === refreshSeq) pollTimer = setTimeout(refresh, now && now.job.running ? 1000 : 2500);
}

async function pollNow(wait) {
  clearTimeout(nowTimer);
  const seq = ++nowSeq;  // an answer that was already on its way says nothing about what was just pressed
  nowBusy = false;
  if (wait) {
    nowTimer = setTimeout(pollNow, wait);
    return;
  }
  if (document.hidden || signedOut()) return;
  nowBusy = true;
  try {
    const next = await api("/api/now", undefined, misses ? 2500 : 4000);
    if (seq !== nowSeq) return;
    takeNow(next);
    if (misses > 1) comeBack();
    misses = 0;
  } catch (e) {
    if (seq !== nowSeq) return;
    if (e instanceof Unreachable && ++misses > 1) $("#away").hidden = false;
  }
  nowBusy = false;
  if (signedOut()) return;
  nowTimer = setTimeout(pollNow, misses ? (misses > 1 ? 2000 : 500) : now && now.job.running ? 700 : viewing("sound") ? 2000 : 3000);
}

// Something else couldn't reach the PC: find out now, not at the next poll.
function checkNow() {
  if (!nowBusy && !misses) pollNow(0);
}

function takeNow(next) {
  const wasTheme = now && now.theme, hadGame = now && now.game && now.game.id;
  now = next;
  const job = next.job || {};
  if (job.running) {
    lastJobAt = lastJobAt || 1;
  } else if (job.at && job.at !== lastJobAt) {
    if (lastJobAt) toast(job.error ? `${job.name} stopped: ${job.error}` : `${job.name}: done`, !!job.error);
    lastJobAt = job.at;
  } else if (!lastJobAt) lastJobAt = job.at || 1;
  if (wasTheme !== undefined && wasTheme !== null && next.theme !== wasTheme) applyTheme(next.theme);
  takeStamp(next.web);
  timers = next.timers || [];
  takePlayers(next.media || []);
  drawNowbar();
  drawScreen();
  if (tab === "scenes") { drawFeatures(); drawTimers(); drawScenes(); }
  if (tab === "games") drawHero();
  if (sheetOpen("gn-sheet")) renderGameNight();
  if (hadGame && !next.game && tab === "games") loadGames();
}

// The PC updated itself: take the new page as soon as that interrupts nothing. The new stamp has to show up
// in two polls in a row, because the PC restarts this app's server moments after the files change.
let webStamp = "", webNext = "", lastTouch = 0;
for (const type of ["pointerdown", "keydown"]) document.addEventListener(type, () => { lastTouch = performance.now(); }, true);

const inUse = () => performance.now() - lastTouch < 1500 || !!openSheets.length || onScreenView() || !$("#upload").hidden
  || now.job.running || [...$$("#app input, #app textarea")].some((n) => n.offsetParent && n.type !== "range" && n.type !== "file" && n.value);

function takeStamp(stamp) {
  if (!stamp) return;
  if (!webStamp) webStamp = stamp;
  if (stamp === webStamp) webNext = "";
  else if (stamp !== webNext) webNext = stamp;
  else if (!inUse()) location.reload();
}

function comeBack() {
  $("#away").hidden = true;
  loadCaps().then(() => { refresh(); loadApps(); });
}
let retry = () => pollNow(0);
$("#btn-retry").addEventListener("click", () => { buzz(); retry(); });

function stopPolling() {
  clearTimeout(pollTimer);
  clearTimeout(nowTimer);
  clearTimeout(bedNPTimer);
  stopPeak();
}

document.addEventListener("visibilitychange", () => {
  if (signedOut()) return;
  if (document.hidden) return stopPolling();
  pollNow(0);
  refresh();
  pollPeak();
  pollBedNP();
  pollSound();
  pollVitals();
});

// --- the live bar ------------------------------------------------------------------------------
// Whatever matters most right now, on every tab: a scene running, then a game, then music.

function drawNowbar() {
  const box = $("#nowbar"), job = now.job || {};
  const p = players[0], g = now.game;
  const parts = [];
  let key = "";
  if (job.running) {
    key = "job";
    parts.push({ ic: "scenes", name: job.name, sub: `${job.step || "Starting"}…`, line: job.n ? (job.i - 1) / job.n : -1, open: () => go("scenes"),
      end: job.stoppable ? ["stop", "Stop", () => act("/api/scenes/stop", {}, "Stopping after this step")] : null });
  } else if (g && tab !== "games") {
    key = `game${g.id}`;
    parts.push({ game: g, name: g.name, sub: playedFor(g), open: () => go("games") });
  } else if (p && p.status === "playing" && !(tab === "pc" && pcView !== "tools")) {
    key = `media${p.id}${p.title}`;
    parts.push({ art: p.art, name: p.title || p.app, sub: p.artist || p.app, open: () => go("pc", "sound"), end: ["pause", "Pause", () => media("playpause", {}, p.id)] });
  } else if (timers.length && tab !== "scenes") {
    key = `timer${timers[0].id}`;
    parts.push({ ic: "clock", name: timers[0].name, sub: untilTime(timers[0].at), open: () => go("scenes") });
  }
  box.hidden = !parts.length;
  document.body.classList.toggle("has-nowbar", !box.hidden);
  if (!parts.length) { box.dataset.key = ""; return; }
  const it = parts[0];
  key += it.end ? it.end[0] : "";
  if (box.dataset.key !== key) {
    box.dataset.key = key;
    const b = btn("nowbar-open", null, () => { buzz(); it.open(); });
    let pic;
    if (it.game) pic = cover(it.game, "nowbar-pic");
    else {
      pic = el("span", "nowbar-pic");
      if (it.art) {
        const img = el("img");
        img.alt = "";
        img.addEventListener("error", () => pic.replaceChildren(icon("music")));
        img.src = `/api/media/art/${it.art}`;
        pic.append(img);
      } else pic.append(icon(it.ic || "music"));
    }
    const text = el("span", "nowbar-text");
    text.append(el("b"), el("small"));
    b.append(pic, text);
    box.replaceChildren(b);
    if (it.end) {
      const x = btn("round", icon(it.end[0]), it.end[2]);
      x.setAttribute("aria-label", it.end[1]);
      box.append(x);
    }
    box.append(el("i", "nowbar-line"));
  }
  box.querySelector("b").textContent = it.name;
  box.querySelector("small").textContent = it.sub;
  const line = box.querySelector(".nowbar-line");
  line.hidden = it.line == null;
  line.classList.toggle("wait", it.line === -1);
  line.style.setProperty("--done", String(Math.max(0.04, it.line || 0)));
}

// --- tabs --------------------------------------------------------------------------------------------

function go(name, view) {
  const was = tab, wasScreen = onScreenView();
  if (name === was && !view) return $(`#tab-${name}`).scrollTo({ top: 0, behavior: "smooth" });
  tab = name;
  for (const t of ["remote", "scenes", "games", "pc", "more"]) $(`#tab-${t}`).hidden = t !== name;
  $$("#tabs button").forEach((b) => {
    if (b.dataset.tab === name) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  document.body.dataset.tab = name;
  remember("cc_tab", name);
  if (wasScreen && name !== "pc") {
    document.body.classList.remove("pc-tab-open");
    leavePcTab();
  }
  if (name !== "remote" && name !== "pc") setGlow("");
  if (name === "remote") { drawRemote(); pollBedNP(); }
  if (name === "scenes") loadScenes();
  if (name === "games") { drawHero(); loadGames(); }
  if (name === "pc") showPcView(view || pcView, was !== "pc");
  if (name === "more") { drawMore(); loadAgents(); }
  if (now) drawNowbar();
  refresh();
}
$("#tabs").addEventListener("click", (e) => {
  const b = e.target.closest("[data-tab]");
  if (b) { buzz(); go(b.dataset.tab); }
});

// Show only what this home has.
function applyCaps() {
  const noTv = !caps.tv && !caps.bedroom;
  const skip = noTv && recall("cc_no_tv", false);
  $('#tabs [data-tab="remote"]').hidden = skip;
  $("#tab-remote .remote-grid").hidden = noTv;
  $("#tv-setup").hidden = !noTv;
  if (room === "bedroom" && !caps.bedroom) room = "living";
  if (room === "living" && !caps.tv && caps.bedroom) room = "bedroom";
  $("#btn-clip").hidden = !caps.clipboard;
  $("#send-text").placeholder = caps.clipboard ? "A link to open, or text to copy" : "A link to open on the PC";
  if (!noTv) drawRemote();
  return skip;
}

async function loadCaps() {
  try {
    caps = await api("/api/caps");
    applyCaps();
  } catch { /* the next poll tries again */ }
}

// --- keyboard, for a laptop or tablet ------------------------------------------------------------------

const KEYS = { ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right", Enter: "ok", Backspace: "back", Home: "home", " ": "playpause" };
document.addEventListener("keydown", (e) => {
  if (!$("#login").hidden) {
    if (/^\d$/.test(e.key)) pressDigit(e.key);
    else if (e.key === "Backspace") pressDigit("del");
    return;
  }
  if (e.key === "Escape") {
    if (openSheets.length) closeTopSheet();
    else if (pcFullscreen) setPcFullscreen(false);
    return;
  }
  if (tab !== "remote" || openSheets.length || e.ctrlKey || e.metaKey || e.altKey || !caps
      || e.target.closest("input, textarea, select")) return;
  const onButton = e.target.closest("button, a");
  if (onButton && (e.key === "Enter" || e.key === " ")) return;
  if (onButton && e.key.startsWith("Arrow")) onButton.blur();  // so the Enter that follows is OK, not that button
  if (KEYS[e.key]) { if (!e.repeat || e.key.startsWith("Arrow")) sendKey(KEYS[e.key], e.shiftKey && e.key === "Enter", e.repeat); }
  else if (e.key === "+" || e.key === "=") sendVolume("up", e.repeat);
  else if (e.key === "-") sendVolume("down", e.repeat);
  else if (e.key === "m") sendVolume("mute");
  else return;
  e.preventDefault();
});

// --- start ----------------------------------------------------------------------------------------------

async function startApp() {
  caps = await api("/api/caps");
  $("#login").hidden = true;
  $("#app").hidden = false;
  const skip = applyCaps();
  drawPrefs();
  const params = new URLSearchParams(location.search);
  const asked = params.get("tab");
  const first = ["remote", "scenes", "games", "pc", "more"].includes(asked) ? asked : recall("cc_tab", "remote");
  tab = "";
  go(skip && first === "remote" ? "pc" : first || "remote");
  pollNow(0);
  if (caps.tv || caps.bedroom) loadApps();
  pollPeak();
  checkSharedLink();
  if (location.search || location.hash) try { history.replaceState(null, "", "/"); } catch { /* ignore */ }
}

(async () => {
  syncChrome();
  const code = (location.hash.match(/^#pair=([\w-]{8,64})$/) || [])[1];
  for (;;) {
    try {
      const me = await api("/api/me", undefined, 5000);
      if (me.authed) await startApp();
      else {
        showLogin();
        if (code) {
          try { history.replaceState(null, "", "/"); } catch { /* ignore */ }
          await signIn({ code });
        }
      }
      break;
    } catch (e) {
      if (!(e instanceof Unreachable)) {  // startApp already showed the sign-in screen if that's what's needed
        showLogin();
        $("#pin-error").textContent = e.message;
        break;
      }
      $("#away").hidden = false;
      await new Promise((again) => { retry = again; setTimeout(again, 2000); });
    }
  }
  $("#away").hidden = true;
  retry = () => pollNow(0);
})();
