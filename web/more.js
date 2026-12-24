"use strict";
// More: agents and their limits, how the app looks, the home's TV and rooms, and phones.

const agentBusy = { claude: false, gemini: false };
const agentNow = { claude: { on: false, ready: false, folder: "~", mode: "auto" }, gemini: { on: false, ready: false, name: "" } };

function drawAgent(who, fresh) {
  const a = Object.assign(agentNow[who], fresh), busy = agentBusy[who];
  const b = $(`#${who}-toggle`);
  b.hidden = !caps.agents[who];
  b.setAttribute("aria-pressed", String(!!a.on));
  b.disabled = busy;
  $(`#${who}-sub`).textContent = busy ? (a.on ? "Turning off…" : "Starting…") : !a.on ? "Off"
    : !a.ready ? "Connecting…" : who === "claude" ? `Ready in ${a.folder}, ${a.mode} mode` : a.name || "Ready";
  const open = $(`#${who}-open`);
  open.hidden = b.hidden || !(a.on && a.ready && a.link);
  if (a.link) open.href = a.link;
}

for (const [who, name] of [["claude", "Claude"], ["gemini", "Gemini"]]) {
  $(`#${who}-toggle`).addEventListener("click", async () => {
    if (agentBusy[who]) return;
    buzz();
    const on = !agentNow[who].on;
    agentBusy[who] = true;
    drawAgent(who);
    try {
      const r = await api(`/api/agents/${who}`, { on });
      Object.assign(agentNow[who], r[who]);
      toast(!on ? `${name} is off` : r[who].ready ? `${name} is ready` : `${name} is still connecting`);
    } catch (e) { toast(e.message, true); }
    agentBusy[who] = false;
    drawAgent(who);
  });
}

function untilText(iso) {
  const min = Math.round((Date.parse(iso) - Date.now()) / 60000);
  if (!(min > 0)) return "";
  if (min < 60) return `resets in ${min} min`;
  const h = Math.floor(min / 60);
  if (h < 24) return `resets in ${h} h${min % 60 ? ` ${min % 60} min` : ""}`;
  return `resets in ${Math.floor(h / 24)} d${h % 24 ? ` ${h % 24} h` : ""}`;
}

function renderUsage(list) {
  $("#agent-usage").replaceChildren(...list.map((a) => {
    const card = el("div", "usage-card"), head = el("div", "usage-head");
    head.append(el("b", "", a.name), el("small", "", [a.tier, a.stale ? "cached" : "", a.age > 1800 ? `${Math.round(a.age / 60)} min old` : ""].filter(Boolean).join(" · ")));
    card.append(head);
    for (const l of a.limits) {
      const pct = Math.round(l.percent * 100);
      const m = el("div", `meter${pct >= 90 ? " high" : pct >= 75 ? " warn" : ""}`), top = el("div", "meter-top"), bar = el("i"), fill = el("b");
      top.append(el("span", "", l.label), el("em", "", `${pct}%`));
      fill.style.width = `${pct > 0 ? Math.max(pct, 2) : 0}%`;
      bar.append(fill);
      m.append(top, bar, el("small", "", untilText(l.resetsAt)));
      card.append(m);
    }
    return card;
  }));
}

async function loadAgents() {
  const box = $("#agents-box"), switches = caps.agents.claude || caps.agents.gemini;
  $("#agents-hint").hidden = !switches;
  if (!switches && !caps.agents.usage) { box.hidden = true; return; }
  if (switches) box.hidden = false;
  try {
    const r = await api("/api/agents");
    for (const who of ["claude", "gemini"]) if (!agentBusy[who]) drawAgent(who, r[who] || {});
    renderUsage(r.usage || []);
    box.hidden = !switches && !(r.usage || []).length;
  } catch (e) { toast(e.message, true); }
}
setInterval(() => { if (tab === "more" && !document.hidden && !signedOut()) loadAgents(); }, 30000);

// --- this phone ---------------------------------------------------------------------------------------

const LOOKS = [["pc", "Match the PC"], ["midnight", "Midnight"], ["black", "Black"], ["moss", "Moss"], ["daylight", "Daylight"]];

function themeHref(stamp = "") {
  const look = prefs.look && prefs.look !== "pc" ? `look=${prefs.look}` : stamp ? `v=${stamp}` : "";
  return `/theme.css${look ? `?${look}` : ""}`;
}

// Swap the colours only once the new ones have loaded, so nothing flashes unstyled.
function applyTheme(stamp) {
  const old = $("#theme-css"), href = themeHref(stamp);
  if (old.getAttribute("href") === href) return;
  const link = old.cloneNode();
  link.href = href;
  link.addEventListener("load", () => { old.remove(); syncChrome(); });
  link.addEventListener("error", () => link.remove());
  old.removeAttribute("id");
  old.after(link);
}

// The strip around the phone's clock takes the page's colour.
function syncChrome() {
  const bg = getComputedStyle(document.documentElement).getPropertyValue("--darker-background").trim();
  if (bg) $('meta[name="theme-color"]').content = bg;
}

$("#looks").replaceChildren(...LOOKS.map(([key, name]) => {
  const b = btn("look", null, () => { buzz(); setPref("look", key); applyTheme(now && now.theme); drawPrefs(); });
  b.dataset.look = key;
  const chip = el("i");
  chip.append(el("u"), el("u"), el("u"));
  b.append(chip, el("span", "", name));
  return b;
}));

// "Match the PC" shows the PC's own colours even while another look is on.
async function drawPcLook() {
  try {
    const css = await (await fetch("/theme.css")).text();
    const chip = $('[data-look="pc"] i');
    for (const [to, from] of [["--a", "accent"], ["--b", "darker-background"], ["--c", "selection"]]) {
      const m = css.match(new RegExp(`--${from}: (#[0-9a-fA-F]{6})`));
      if (m) chip.style.setProperty(to, m[1]);
    }
  } catch { /* it keeps the current colours */ }
}

function drawPrefs() {
  press($$("#looks button"), (b) => b.dataset.look === (prefs.look || "pc"));
  $("#pref-haptics").setAttribute("aria-pressed", String(prefs.haptics));
  $("#pref-haptics").hidden = !(navigator.vibrate || ticker);
  applySwipe();
}
$("#pref-haptics").addEventListener("click", () => { setPref("haptics", !prefs.haptics); buzz(); drawPrefs(); });
$("#pref-swipe").addEventListener("click", () => { buzz(); setPref("swipe", !prefs.swipe); drawPrefs(); });

// --- this home ------------------------------------------------------------------------------------------

const TV_KINDS = [
  ["auto", "LG with the TV Remote plugin", "Everything: inputs, picture, sound, Game Night", () => caps.setup.plugin],
  ["roku", "Roku TV or stick", "Built in, nothing to install", () => true],
  ["android", "Android TV, Google TV or Fire TV", "Needs adb on the PC, and network debugging on the box", () => true],
  ["none", "No TV", "Only this PC", () => true]];
const TV_NAMES = { plugin: "LG through the TV Remote plugin", roku: "Roku", android: "Android TV box", none: "No TV" };
let homeKind = "auto";

function drawMore() {
  drawPrefs();
  drawPcLook();
  $("#home-sub").textContent = TV_NAMES[caps.setup.using] + (caps.setup.host && caps.setup.using !== "plugin" ? ` at ${caps.setup.host}` : "");
  $("#about").textContent = `Couch Command ${caps.version} on ${caps.host}. It only answers your own network.`;
}

function drawHome() {
  $("#tv-kinds").replaceChildren(...TV_KINDS.filter((k) => k[3]()).map(([key, name, sub]) => {
    const b = row({ name, sub, on: key === homeKind, end: key === homeKind ? "check" : "", click: () => { buzz(); homeKind = key; drawHome(); } });
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(key === homeKind));
    return b;
  }));
  $("#tv-host-box").hidden = !["roku", "android"].includes(homeKind);
  $("#btn-tv-find").hidden = homeKind !== "roku";
  $("#tv-found").hidden = homeKind !== "roku";
  $("#tv-host-hint").textContent = homeKind === "roku" ? "On the TV: Settings, Network, About."
    : "On the box: Settings, About, tap Build seven times, then turn on network debugging. Say yes on the TV the first time.";
}

function openHome() {
  homeKind = caps.setup.driver === "auto" && !caps.setup.plugin ? "none" : caps.setup.driver;
  $("#name-living").value = roomName("living");
  $("#name-bedroom").value = roomName("bedroom");
  $("#name-bedroom-box").hidden = !caps.bedroom;
  $("#tv-host").value = caps.setup.host || "";
  $("#tv-found").replaceChildren();
  drawHome();
  openSheet("home-sheet");
}
$("#btn-home-setup").addEventListener("click", openHome);
$("#btn-setup-tv").addEventListener("click", () => { openHome(); if (homeKind === "none") { homeKind = "roku"; drawHome(); } });
$("#btn-no-tv").addEventListener("click", () => { buzz(); remember("cc_no_tv", true); applyCaps(); go("pc"); });

$("#btn-tv-find").addEventListener("click", async (e) => {
  const b = e.currentTarget;
  buzz();
  b.disabled = true;
  try {
    const { found } = await api("/api/tv/find", {});
    $("#tv-found").replaceChildren(...found.map((r) => row({ ic: "tv", name: r.name || "Roku", sub: r.host, click: () => { buzz(); $("#tv-host").value = r.host; toast("Now tap Save"); } })));
    if (!found.length) toast("No Roku answered. Is the TV on, and on the same Wi-Fi?", true);
  } catch (err) { toast(err.message, true); }
  b.disabled = false;
});

$("#btn-home-save").addEventListener("click", async () => {
  const body = { living_name: $("#name-living").value };
  if (caps.bedroom) body.bedroom_name = $("#name-bedroom").value;
  if (homeKind !== caps.setup.driver) body.tv_driver = homeKind;
  if (["roku", "android"].includes(homeKind)) body.tv_host = $("#tv-host").value;
  const r = await act("/api/settings", body, "Saved");
  if (!r) return;
  caps = r.caps;
  remember("cc_no_tv", homeKind === "none");
  closeSheet("home-sheet");
  state = null;
  applyCaps();
  drawMore();
  loadApps();
});

// --- phones ------------------------------------------------------------------------------------------------

async function loadDevices() {
  try {
    const { devices } = await api("/api/devices");
    const said = (d) => (d.me ? "This one" : d.seen ? `Used ${ago(d.seen)}` : d.since ? `Signed in ${ago(d.since)}` : "");
    redraw($("#devices"), devices.map((d) => [d.id, d.name, said(d)]), () => devices.map((d) => {
      const r = el("div", "row"), text = el("span");
      text.append(el("b", "", d.name), el("small", "", said(d)));
      r.append(icon(/desktop|linux|mac|windows/i.test(d.name) ? "pc" : "phone"), text);
      if (!d.me) {
        const x = btn("ghost small", "Sign out", async () => { if (await act("/api/devices/revoke", { id: d.id }, `${d.name} is signed out`)) loadDevices(); });
        x.setAttribute("aria-label", `Sign out ${d.name}`);
        r.append(x);
      }
      return r;
    }));
  } catch (e) { toast(e.message, true); }
}

let qrTimer = 0;
function drawQr(rows) {
  const ns = "http://www.w3.org/2000/svg", n = rows.length + 8;
  const svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
  svg.setAttribute("viewBox", `0 0 ${n} ${n}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "QR code that signs a phone in");
  svg.setAttribute("shape-rendering", "crispEdges");
  path.setAttribute("d", rows.map((r, y) => [...r].map((c, x) => (c === "1" ? `M${x + 4} ${y + 4}h1v1h-1z` : "")).join("")).join(""));
  svg.append(path);
  $("#qr-code").replaceChildren(svg);
}

$("#btn-devices").addEventListener("click", () => { hideQr(); loadDevices(); openSheet("devices-sheet"); });
$("#btn-pair").addEventListener("click", async () => {
  const r = await act("/api/pair", {});
  if (!r) return;
  drawQr(r.rows);
  $("#qr").hidden = false;
  $("#btn-pair").hidden = true;
  const until = Date.now() + r.seconds * 1000;
  clearInterval(qrTimer);
  const tick = () => {
    const left = (until - Date.now()) / 1000;
    if (left <= 0) return hideQr();
    $("#qr-text").textContent = `Point the other phone's camera here. It signs in one phone, on this Wi-Fi, in the next ${clock(left)}. Or open ${r.url.replace(/^http:\/\/|\/$/g, "")} and use the PIN.`;
    if (Math.round(left) % 4 === 0) loadDevices();
  };
  tick();
  qrTimer = setInterval(tick, 1000);
});
function hideQr() {
  clearInterval(qrTimer);
  $("#qr").hidden = true;
  $("#btn-pair").hidden = false;
}
$("#devices-sheet").addEventListener("sheetclose", hideQr);

$("#btn-logout").addEventListener("click", async () => {
  buzz();
  try { await api("/api/logout", {}); } catch { /* signed out here either way */ }
  showLogin();
});
