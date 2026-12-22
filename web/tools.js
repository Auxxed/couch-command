"use strict";
// The PC tab's other two views: Sound (what's playing, the mixer) and Tools.

let sound = null;
let players = [];
let playersAt = 0;      // performance.now() when `players` arrived, to run the clock between polls
let playerId = "";
let soundTimer = 0, vitalsTimer = 0, seekTick = 0;
let seeking = false;
let pcApps = [];

const viewing = (v) => tab === "pc" && pcView === v && !document.hidden && !signedOut();

function showPcView(v, first = false) {
  const wasScreen = !first && onScreenView();
  const allowed = [caps.input && "screen", (caps.sound || caps.media) && "sound", "tools"].filter(Boolean);
  pcView = allowed.includes(v) ? v : allowed[0];
  remember("cc_pc_view", pcView);
  $$("#pc-seg button").forEach((b) => { b.hidden = !allowed.includes(b.dataset.view); });
  press($$("#pc-seg button"), (b) => b.dataset.view === pcView);
  for (const name of ["screen", "sound", "tools"]) $(`#pc-view-${name}`).hidden = name !== pcView;
  document.body.classList.toggle("pc-tab-open", onScreenView());
  if (wasScreen && pcView !== "screen") leavePcTab();
  if (onScreenView() && !wasScreen) enterPcTab();
  clearInterval(seekTick);
  if (pcView === "sound") {
    drawPlayer();
    pollSound();
    seekTick = setInterval(drawSeek, 500);
  }
  if (pcView === "tools") {
    pollVitals();
    if (!pcApps.length) loadPcApps();
  }
}
$$("#pc-seg button").forEach((b) => b.addEventListener("click", () => { buzz(); showPcView(b.dataset.view); }));

// --- now playing on the PC ------------------------------------------------------------------

const player = () => players.find((p) => p.id === playerId) || players[0];
const playedTo = (p) => {
  const at = p.position + (p.status === "playing" ? (performance.now() - playersAt) / 1000 : 0);
  return p.length ? Math.min(at, p.length) : at;
};

async function media(action, extra = {}, id = "") {
  const p = id ? players.find((x) => x.id === id) : player();
  if (!p) return;
  buzz();
  if (action === "playpause") {
    p.position = playedTo(p);
    playersAt = performance.now();
    p.status = p.status === "playing" ? "paused" : "playing";
    drawPlayer();
  }
  try {
    await api("/api/media", { id: p.id, action, ...extra });
  } catch (e) { toast(e.message, true); }
  pollNow(350);
}

function takePlayers(list) {
  players = list;
  playersAt = performance.now();
  if (viewing("sound") && !seeking) drawPlayer();
}

let playerKey = "";
function drawPlayer() {
  const p = player(), box = $("#player");
  if (!p) {
    playerKey = "";
    box.className = "player empty";
    box.replaceChildren(icon("music"), el("p", "", "Nothing is playing on the PC. Start something and its controls show up here."));
    redraw($("#players"), [], () => []);
    if (tab === "pc") setGlow("");
    return;
  }
  const art = p.art ? `/api/media/art/${p.art}` : "";
  const key = JSON.stringify([p.id, p.title, p.artist, art, p.canNext, p.canPrevious, p.canSeek, !!p.length]);
  if (key !== playerKey) {
    playerKey = key;
    box.className = "player";
    const pic = el("div", "player-art");
    if (art) {
      const img = el("img");
      img.alt = "";
      img.addEventListener("error", () => pic.replaceChildren(icon("music")));
      img.src = art;
      pic.append(img);
    } else pic.append(icon("music"));
    const text = el("div", "player-text");
    text.append(el("p", "player-app", p.app), el("h2", "", p.title || p.app), el("p", "", [p.artist, p.album].filter(Boolean).join(" · ")));
    const line = el("div", "seek");
    if (p.length) {
      const input = el("input");
      Object.assign(input, { type: "range", id: "seek", min: 0, max: Math.round(p.length), step: 1, disabled: !p.canSeek });
      input.setAttribute("aria-label", "Position");
      steady(input);
      input.addEventListener("input", () => { seeking = true; drawSeek(); });
      input.addEventListener("change", () => {
        const to = Number(input.value);
        p.position = to;
        playersAt = performance.now();
        seeking = false;
        media("seek", { to });
      });
      line.append(input, el("span", "t0"), el("span", "t1", clock(p.length)));
    }
    const keys = el("div", "player-keys");
    const key3 = (ic, name, action, off) => {
      const b = btn(action === "playpause" ? "big" : "", icon(ic), () => media(action));
      b.setAttribute("aria-label", name);
      b.disabled = off;
      return b;
    };
    const pp = key3("play", "Play or pause", "playpause", false);
    pp.id = "player-pp";
    keys.append(key3("prev", "Previous", "previous", !p.canPrevious), pp, key3("next", "Next", "next", !p.canNext));
    box.replaceChildren(pic, text, line, keys);
  }
  setIcon($("#player-pp"), p.status === "playing" ? "pause" : "play");
  drawSeek();
  if (art) artColor(art).then((c) => { if (tab === "pc" && pcView === "sound") setGlow(c); });
  else if (tab === "pc") setGlow(appColor(p.app));

  const others = players.filter((x) => x !== p);
  redraw($("#players"), others.map((x) => [x.id, x.status, x.title, x.app]), () => others.map((x) => row({
    ic: x.status === "playing" ? "play" : "pause", name: x.title || x.app, sub: x.app,
    click: () => { buzz(); playerId = x.id; drawPlayer(); } })));
}

function drawSeek() {
  const input = $("#seek"), p = player();
  if (!input || !p || !viewing("sound")) return;
  if (!seeking) input.value = String(Math.round(playedTo(p)));
  input.style.setProperty("--p", String(input.value / Math.max(1, input.max)));
  $(".seek .t0").textContent = clock(input.value);
}

// --- mixer ---------------------------------------------------------------------------------------

const send = (path, body) => api(path, body, 12000).catch((e) => toast(e.message, true));
const pcVol = slider($("#pc-vol"), $("#pc-vol-read"), (v) => `${v}`, (value) => send("/api/sound/volume", { value }));
$("#pc-mute").addEventListener("click", () => {
  if (!sound) return;
  buzz();
  sound.muted = !sound.muted;
  drawSound();
  send("/api/sound/volume", { muted: sound.muted });
});
$("#pc-mic").addEventListener("click", () => {
  if (!sound || !sound.mic) return;
  buzz();
  sound.mic.muted = !sound.mic.muted;
  drawSound();
  send("/api/sound/mic", { muted: sound.mic.muted });
});

async function pollSound() {
  clearTimeout(soundTimer);
  if (!viewing("sound")) return;
  if (caps.sound) {
    try {
      sound = await api("/api/sound");
      drawSound();
    } catch { /* the away screen covers a PC that's gone */ }
  }
  soundTimer = setTimeout(pollSound, 3000);
}

const appSliders = new Map();
function drawSound() {
  $("#mixer").hidden = !sound.available;
  if (!sound.available) return;
  pcVol.set(sound.volume);
  $("#pc-mute").setAttribute("aria-pressed", String(sound.muted));
  setIcon($("#pc-mute"), sound.muted ? "mute" : "speaker");
  redraw($("#outputs"), sound.outputs.map((o) => [o.id, o.name, o.active]), () => sound.outputs.map((o) => row({
    ic: /headphone|headset|earbud|airpod/i.test(o.name) ? "headphones" : /tv|hdmi/i.test(o.name) ? "tv" : "speaker",
    name: o.name, on: o.active, end: o.active ? "check" : "", click: () => {
      buzz();
      sound.outputs.forEach((x) => { x.active = x.id === o.id; });  // a newer poll's list, maybe
      drawSound();
      send("/api/sound/output", { id: o.id });
    } })));
  $("#pc-mic").hidden = !sound.mic;
  if (sound.mic) {
    $("#pc-mic").setAttribute("aria-pressed", String(!sound.mic.muted));
    $("#pc-mic-name").textContent = sound.mic.name;
  }
  // Sliders are kept between polls, so one under a finger never jumps.
  $("#app-mix-box").hidden = !sound.apps.length;
  const ids = new Set(sound.apps.map((a) => a.id));
  for (const [id, s] of appSliders) if (!ids.has(id)) { s.node.remove(); appSliders.delete(id); }
  for (const a of sound.apps) {
    let s = appSliders.get(a.id);
    if (!s) {
      const node = el("div", "mix"), top = el("div", "mix-top"), text = el("span");
      const mute = btn("round small", icon("speaker"));
      const input = el("input"), out = el("output"), fader = el("div", "fader");
      Object.assign(input, { type: "range", min: 0, max: 100, step: 1, value: a.volume });
      input.setAttribute("aria-label", `${a.name} volume`);
      steady(input);
      text.append(el("b", "", a.name), el("small"));
      top.append(text);
      fader.append(input, out);
      node.append(mute, top, fader);
      s = { node, mute, sub: text.lastChild, app: a, slide: slider(input, out, String, (value) => send("/api/sound/app", { id: a.id, value })) };
      mute.addEventListener("click", () => {
        buzz();
        s.app.muted = !s.app.muted;
        drawSound();
        send("/api/sound/app", { id: a.id, muted: s.app.muted });
      });
      appSliders.set(a.id, s);
      $("#app-mix").append(node);
    }
    s.app = a;
    s.slide.set(Math.min(100, a.volume));
    s.sub.textContent = a.what && a.what !== a.name ? a.what : "";
    s.node.classList.toggle("muted", a.muted);
    s.mute.setAttribute("aria-pressed", String(a.muted));
    s.mute.setAttribute("aria-label", `${a.muted ? "Unmute" : "Mute"} ${a.name}`);
    setIcon(s.mute, a.muted ? "mute" : "speaker");
  }
}

// --- tools: how the PC is doing --------------------------------------------------------------------

async function pollVitals() {
  clearTimeout(vitalsTimer);
  if (!viewing("tools")) return;
  try {
    drawVitals(await api("/api/vitals"));
  } catch { /* shown by the away screen */ }
  vitalsTimer = setTimeout(pollVitals, 3000);
}

function drawVitals(v) {
  const cells = [["Processor", v.cpu, v.cpuTemp], ["Memory", v.memory, null], v.gpu && ["Graphics", v.gpu.load, v.gpu.temp]]
    .filter((c) => c && c[1] != null);
  const box = $("#vitals");
  if (box.childElementCount !== cells.length + 1) {
    box.replaceChildren(...cells.map(([name]) => {
      const c = el("div", "vital");
      c.append(el("b"), el("small", "", name), el("i"));
      return c;
    }), el("p", "hint"));
  }
  cells.forEach(([name, pct, temp], i) => {
    const c = box.children[i];
    c.children[0].textContent = `${pct}%`;
    c.children[1].textContent = temp != null ? `${name} · ${temp}°` : name;
    c.style.setProperty("--v", String(pct / 100));
    c.classList.toggle("hot", pct >= 90 || temp >= 85);
  });
  const up = v.uptime / 3600;
  box.lastChild.textContent = [v.diskFreeGb != null ? `${v.diskFreeGb} GB free` : "", v.uptime ? `on for ${up < 48 ? span(v.uptime / 60) : `${Math.floor(up / 24)} days`}` : ""].filter(Boolean).join(", ");
}

// --- tools: send something over -------------------------------------------------------------------------

$("#send-text").addEventListener("input", (e) => {
  $("#send-submit").textContent = HTTP_URL_RE.test(e.target.value.trim()) ? "Open" : caps.clipboard ? "Copy" : "Send";
});
$("#send-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#send-text"), text = input.value.trim();
  if (!text) return input.focus();
  const link = HTTP_URL_RE.test(text);
  if (!link && !caps.clipboard) return toast("That isn't a link, and this PC has no clipboard tool", true);
  if (await act(`/api/send/${link ? "link" : "text"}`, link ? { url: text } : { text }, link ? "Opened on the PC" : "On the PC's clipboard")) {
    input.value = "";
    $("#send-submit").textContent = "Send";
  }
});

$("#btn-clip").addEventListener("click", async () => {
  const r = await act("/api/send/clipboard", {});
  if (!r) return;
  if (!r.text) return toast("The PC's clipboard has no text");
  $("#clip-text").value = r.text;
  openSheet("clip-sheet");
});
$("#btn-clip-copy").addEventListener("click", async () => {
  const box = $("#clip-text");
  let ok = false;
  try {
    // Plain http pages don't get the modern clipboard, so fall back to copying a selection.
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(box.value); ok = true; }
    else { box.focus(); box.setSelectionRange(0, box.value.length); ok = document.execCommand("copy"); }
  } catch { /* handled below */ }
  toast(ok ? "Copied" : "Press and hold the text to copy it", !ok);
  if (ok) closeSheet("clip-sheet");
});

$("#file-label").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#send-file").click(); } });
$("#send-file").addEventListener("change", async (e) => {
  const files = [...e.target.files];
  e.target.value = "";
  if (!files.length) return;
  let done = 0;
  $("#upload").hidden = false;
  for (const f of files) {
    $("#upload-name").textContent = files.length > 1 ? `${f.name} (${done + 1} of ${files.length})` : f.name;
    try {
      await upload(f, (part) => { $("#upload-fill").style.width = `${(done + part) / files.length * 100}%`; });
      done++;
    } catch (err) {
      toast(`${f.name}: ${err.message}`, true);
      break;
    }
  }
  $("#upload").hidden = true;
  $("#upload-fill").style.width = "0";
  if (done === files.length) toast(`${done === 1 ? files[0].name : `${done} files`} saved in Downloads, From phone`);
});

function upload(file, progress) {
  return new Promise((yes, no) => {
    const x = new XMLHttpRequest();
    x.open("POST", `/api/send/file?name=${encodeURIComponent(file.name)}`);
    x.setRequestHeader("X-Couch", "1");
    x.responseType = "json";
    x.upload.addEventListener("progress", (e) => { if (e.lengthComputable) progress(e.loaded / e.total); });
    x.addEventListener("load", () => (x.status === 200 ? yes() : no(new Error((x.response || {}).error || "the PC refused it"))));
    x.addEventListener("error", () => no(new Error("the connection dropped")));
    x.send(file);
  });
}

// --- tools: open an app, and power ----------------------------------------------------------------------------

async function loadPcApps() {
  try {
    pcApps = (await api("/api/pcapps")).apps;
  } catch (e) { return toast(e.message, true); }
  drawPcApps();
}

const appUses = recall("cc_app_uses", {});
function drawPcApps() {
  const q = $("#pcapp-search").value.trim().toLowerCase();
  const hits = pcApps.filter((a) => !q || a.name.toLowerCase().includes(q))
    .sort((a, b) => (appUses[b.id] || 0) - (appUses[a.id] || 0) || a.name.localeCompare(b.name));
  const shown = q ? hits : hits.slice(0, pcAppsAll ? undefined : 8);
  const tiles = shown.map((a) => {
    const b = btn("app", null, async () => {
      if (!await act("/api/pcapps/open", { id: a.id }, `Opening ${a.name}`)) return;
      appUses[a.id] = (appUses[a.id] || 0) + 1;
      remember("cc_app_uses", appUses);
    });
    const tile = el("i", a.icon ? "pic" : "", a.icon ? "" : [...a.name][0].toUpperCase());
    tile.style.setProperty("--app", appColor(a.name));
    if (a.icon) {
      const img = el("img");
      img.alt = "";
      img.loading = "lazy";
      img.addEventListener("error", () => { tile.className = ""; tile.textContent = [...a.name][0].toUpperCase(); });
      img.src = `/api/pcapps/icon/${a.id}`;
      tile.append(img);
    }
    b.append(tile, el("span", "", a.name));
    return b;
  });
  if (!tiles.length) tiles.push(el("p", "empty", "No app by that name."));
  if (!q && hits.length > 8) tiles.push(btn("quiet wide", pcAppsAll ? "Show fewer" : `Show all ${hits.length}`, () => { buzz(); pcAppsAll = !pcAppsAll; drawPcApps(); }));
  $("#pcapps").replaceChildren(...tiles);
}
let pcAppsAll = false;
$("#pcapp-search").addEventListener("input", drawPcApps);

const POWER_SAID = { lock: "Locked", sleep: "The PC is going to sleep", restart: "Restarting the PC", off: "Shutting the PC down" };
$$("[data-power]").forEach((b) => {
  const go = () => act("/api/power", { action: b.dataset.power }, POWER_SAID[b.dataset.power]);
  if ("hold" in b.dataset) holdToConfirm(b, go);
  else b.addEventListener("click", go);
});
