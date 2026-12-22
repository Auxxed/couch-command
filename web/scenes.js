"use strict";
// Scenes: Game Night, Goodnight, the ones made on the phone, and timers for any of them.

let scenes = [];
let timers = [];
let streamApp = "";
let lastJobAt = 0;

const nightRoom = () => (caps.night[room] ? room : caps.night.living ? "living" : "bedroom");
let gnRoom = "living";

// --- Game Night ------------------------------------------------------------------------

function nightStatus(r) {
  const src = r === "bedroom" ? bed : state;
  if (!src) return { on: false, other: false, cable: false, src: {} };
  const cable = r === "living" && !!src.tvDisplay;
  const here = !!src.stream && (r === "bedroom" ? src.streamRoom !== "living" : src.streamRoom !== "bedroom");
  return { on: cable || here, here, other: !!src.stream && !here, cable, src };
}

function renderGameNight() {
  const job = (now && now.job) || {};
  const running = !!job.running;
  const st = nightStatus(gnRoom), src = st.src, bedOn = gnRoom === "bedroom";
  const streamed = bedOn || src.gameNight === "stream";
  const both = caps.night.living && caps.night.bedroom;

  $("#gn-rooms").hidden = !both || running;
  if (both) {
    redraw($("#gn-rooms"), ["living", "bedroom"].map(roomName), () => ["living", "bedroom"].map((r) =>
      btn("", roomName(r), () => { buzz(); gnRoom = r; loadNight(); renderGameNight(); })));
    press($$("#gn-rooms button"), (b) => b.textContent === roomName(gnRoom));
  }
  const apps = src.streamApps || [];
  if (!apps.includes(streamApp)) streamApp = apps[0] || "";
  $("#gn-apps").hidden = !streamed || apps.length < 2 || running;
  redraw($("#gn-apps"), apps, () => apps.map((name) => btn("", name, () => { buzz(); streamApp = name; renderGameNight(); })));
  press($$("#gn-apps button"), (b) => b.textContent === streamApp);

  $("#progress").hidden = !running;
  $("#progress").firstElementChild.style.width = job.n ? `${Math.max(6, (job.i - 1) / job.n * 100)}%` : "";
  $("#progress").classList.toggle("wait", !job.n);
  $("#btn-night").hidden = running;
  $("#btn-party").hidden = running || bedOn || !caps.party;
  $("#tg-couch").hidden = bedOn || !(src.tvCable || st.cable) || running;
  $("#tg-couch").setAttribute("aria-pressed", String(st.cable));
  $("#gn-end-row").hidden = running || !(st.on || st.other);
  $("#btn-desk").textContent = bedOn ? "End the stream" : "Back to desk";
  if (running) {
    $("#scene-title").textContent = job.name;
    $("#scene-sub").textContent = `${job.step || "Starting"}…`;
    return;
  }
  const name = roomName(gnRoom), what = streamApp || "Steam";
  $("#scene-title").textContent = st.on ? "Game Night is on" : "Game Night";
  $("#scene-sub").textContent = st.on
    ? (st.here ? `The PC is streaming to the ${name}. Pick a game in Games.` : "The PC is on the TV. Pick a game in Games, or open Big Picture.")
    : st.other ? `A stream is running in the other room. Starting here moves it to the ${name}.`
    : streamed ? `Wakes the TV in the ${name} and streams ${what} from the PC. No cable.`
    : "Wakes the TV, puts the PC and its sound on it, and opens Big Picture.";
  $("#btn-night").textContent = st.here ? "Reconnect the stream" : st.other ? "Move the stream here" : st.on ? "Open Big Picture" : "Start Game Night";
}

// The sheet can show a room the Remote isn't on, so its state may need fetching.
async function loadNight() {
  try {
    if (gnRoom === "bedroom") bed = await api("/api/bedroom");
    else state = await api("/api/state");
    if (sheetOpen("gn-sheet")) renderGameNight();
    drawFeatures();
  } catch { /* the sheet keeps what it had */ }
}

function openGameNight() {
  gnRoom = nightRoom();
  renderGameNight();
  openSheet("gn-sheet");
  loadNight();
}

async function startNight(body) {
  if (await act("/api/gamenight", body)) pollNow(300);
}
$("#btn-night").addEventListener("click", () => {
  const body = { room: gnRoom };
  if (streamApp && (gnRoom === "bedroom" || (state && state.gameNight === "stream"))) body.app = streamApp;
  startNight(body);
});
$("#btn-party").addEventListener("click", () => act("/api/party", {}).then(() => pollNow(300)));
for (const [id, tvOff] of [["#btn-desk", false], ["#btn-desk-off", true]]) {
  $(id).addEventListener("click", () => {
    closeSheet("gn-sheet");
    act("/api/desk", { tvOff, room: gnRoom }).then(() => pollNow(300));
  });
}
$("#tg-couch").addEventListener("click", (e) => {
  const on = e.currentTarget.getAttribute("aria-pressed") !== "true";
  e.currentTarget.setAttribute("aria-pressed", String(on));
  act("/api/pc-on-tv", { on }).then(loadNight);
});

// --- Goodnight -----------------------------------------------------------------------------

const NIGHT_DEFAULT = { living: true, bedroom: true, peak: true, lights: true, sleep: false };
let nightIn = 0;
const LATER = [[0, "Now"], [15, "15 min"], [30, "30 min"], [60, "1 hour"], [90, "1½ hours"]];

$("#night-when").replaceChildren(...LATER.map(([m, label]) => {
  const b = btn("", label, () => { buzz(); nightIn = m; drawWhen(); });
  b.dataset.min = String(m);
  return b;
}));
function drawWhen() {
  press($$("#night-when button"), (b) => Number(b.dataset.min) === nightIn);
  $("#btn-night-go").textContent = nightIn ? `Goodnight in ${LATER.find(([m]) => m === nightIn)[1]}` : "Goodnight";
}

async function openGoodnight() {
  const picks = { ...NIGHT_DEFAULT, ...recall("cc_goodnight", {}) };
  $$("[data-night]").forEach((b) => b.setAttribute("aria-pressed", String(!!picks[b.dataset.night])));
  $('[data-night="living"]').hidden = !caps.tv;
  $("#night-living").textContent = `${roomName("living")} TV`;
  $("#night-bedroom").textContent = `${roomName("bedroom")} TV`;
  nightIn = 0;
  drawWhen();
  openSheet("night-sheet");
  try {
    const can = await api("/api/goodnight");
    for (const part of ["bedroom", "peak", "lights"]) $(`[data-night="${part}"]`).hidden = !can[part];
  } catch { /* offer what was shown last time */ }
}
$$("[data-night]").forEach((b) => b.addEventListener("click", () => {
  buzz();
  const on = b.getAttribute("aria-pressed") !== "true";
  b.setAttribute("aria-pressed", String(on));
  remember("cc_goodnight", { ...NIGHT_DEFAULT, ...recall("cc_goodnight", {}), [b.dataset.night]: on });
}));
$("#btn-night-go").addEventListener("click", () => {
  const parts = {};
  $$("[data-night]").forEach((b) => { parts[b.dataset.night] = !b.hidden && b.getAttribute("aria-pressed") === "true"; });
  if (!Object.values(parts).some(Boolean)) return toast("Tick something to turn off", true);
  closeSheet("night-sheet");
  if (nightIn) runLater({ goodnight: parts }, nightIn, "Goodnight");
  else act("/api/goodnight", parts).then(() => pollNow(300));
});

async function runLater(what, minutes, name) {
  if (await act("/api/timers/add", { ...what, minutes }, `${name} in ${span(minutes)}`)) pollNow(0);
}

// --- the tab -----------------------------------------------------------------------------------

function feature(cls, ic, title, sub, click) {
  const b = btn(`feature ${cls}`, null, click);
  const text = el("span");
  text.append(el("b", "", title), el("small", "", sub));
  b.append(icon(ic), text);
  return b;
}

function drawFeatures() {
  if (!caps) return;
  const list = [];
  if (caps.night.living || caps.night.bedroom) {
    const on = ["living", "bedroom"].filter((r) => caps.night[r]).find((r) => nightStatus(r).on);
    const game = now && now.game;
    list.push(feature(`night${on ? " on" : ""}`, "game", "Game Night",
      on ? (game ? `On · ${game.name}` : `On in the ${roomName(on)}`) : "The PC's games on the TV", openGameNight));
  }
  list.push(feature("sleep", "moon", "Goodnight", "Everything off, now or later", openGoodnight));
  const key = list.map((n) => n.outerHTML).join("");
  if ($("#features").dataset.key === key) return;
  $("#features").dataset.key = key;
  $("#features").replaceChildren(...list);
}

const IDEAS = [
  { name: "Movie night", icon: "film", color: "red", need: () => has("picture"), steps: () => [
    { do: "tv_power", on: true }, { do: "tv_picture", mode: "filmMaker" }, { do: "tv_volume", value: 20 },
    ...(caps.lights ? [{ do: "lights", on: false }] : [])] },
  { name: "TV on", icon: "couch", color: "accent", need: () => caps.tv && !has("picture"), steps: () => [{ do: "tv_power", on: true }] },
  { name: "Quiet PC", icon: "book", color: "blue", need: () => caps.sound && caps.media, steps: () => [
    { do: "media", action: "pause" }, { do: "pc_volume", value: 15 }] },
  { name: "Music on", icon: "music", color: "green", need: () => caps.sound && caps.media, steps: () => [
    { do: "pc_volume", value: 40 }, { do: "media", action: "play" }] },
  { name: "Step away", icon: "coffee", color: "yellow", need: () => caps.media, steps: () => [
    { do: "media", action: "pause" }, { do: "power", action: "lock" }] },
];

function drawScenes() {
  const job = (now && now.job) || {};
  const ideas = scenes.length ? [] : IDEAS.filter((i) => i.need());
  redraw($("#scenes"), [scenes, ideas.map((i) => [i.name, i.steps()]), job.running ? [job.name, job.step] : null, caps && caps.names], () => {
    const tiles = scenes.map((s) => {
      const running = job.running && job.name === s.name;
      const wrap = el("div", `scene${running ? " running" : ""}`);
      wrap.style.setProperty("--c", `var(--hue-${s.color})`);
      const go = btn("scene-go", null, () => runScene(s));
      go.disabled = !!job.running;
      const text = el("span");
      text.append(el("b", "", s.name), el("small", "", running ? `${job.step}…` : s.steps.length === 1 ? describe(s.steps[0]) : `${s.steps.length} steps`));
      go.append(icon(s.icon), text);
      const edit = btn("scene-edit", icon("dots"), () => openEditor(s));
      edit.setAttribute("aria-label", `Change ${s.name}`);
      wrap.append(go, edit);
      return wrap;
    });
    if (ideas.length) tiles.push(el("p", "ideas-head", "Make your own. Start from one of these, or tap + for a blank one."));
    for (const i of ideas) {
      const b = btn("scene idea", null, () => openEditor({ name: i.name, icon: i.icon, color: i.color, steps: i.steps() }));
      b.style.setProperty("--c", `var(--hue-${i.color})`);
      const text = el("span");
      text.append(el("b", "", i.name), el("small", "", i.steps().map(describe).join(", ")));
      b.append(icon(i.icon), text);
      tiles.push(b);
    }
    return tiles;
  });
}

function drawTimers() {
  redraw($("#timers"), timers.map((t) => [t.id, t.name, untilTime(t.at)]), () => timers.map((t) => {
    const r = el("div", "timer");
    const text = el("span");
    text.append(el("b", "", t.name), el("small", "", untilTime(t.at)));
    const x = btn("round small", icon("close"), async () => {
      if (await act("/api/timers/cancel", { id: t.id }, "Timer cancelled")) pollNow(0);
    });
    x.setAttribute("aria-label", `Cancel ${t.name}`);
    r.append(icon("clock"), text, x);
    return r;
  }));
}

function untilTime(at) {
  const m = Math.max(0, Math.ceil((at - Date.now() / 1000) / 60));
  const when = new Date(at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return m <= 1 ? `in a minute, at ${when}` : `in ${span(m)}, at ${when}`;
}

async function runScene(s) {
  if (await act("/api/scenes/run", { scene: s.id })) pollNow(200);
}

async function loadScenes() {
  try {
    const r = await api("/api/scenes");
    scenes = r.scenes;
    timers = r.timers;
  } catch (e) { toast(e.message, true); }
  drawFeatures();
  drawTimers();
  drawScenes();
}

// --- what a scene can do ------------------------------------------------------------------------------

const PICTURES = [["filmMaker", "Filmmaker"], ["cinema", "Cinema"], ["game", "Game"], ["normal", "Standard"], ["vivid", "Vivid"]];
const SOUNDS = [["aiSoundPlus", "AI Sound"], ["movie", "Cinema"], ["news", "Voice"], ["music", "Music"], ["game", "Game"], ["standard", "Standard"]];
const label = (list, v) => (list.find(([k]) => String(k) === String(v)) || [v, v])[1];
const flips = (ic, name, on, off) => ({ ic, choices: () => [[{ on: true }, on], [{ on: false }, off]], say: (s) => (s.on ? on : off), name });

const STEPS = {
  tv_power: { group: "TV", when: () => caps.tv, ...flips("power", "TV on or off", "Turn the TV on", "Turn the TV off") },
  tv_input: { group: "TV", ic: "input", name: "Switch input", when: () => has("inputs"), say: (s) => `Switch the TV to ${s.name || s.id}`,
    load: async () => ((state || await api("/api/state")).tv.inputs || []).map((d) => [{ id: d.id, name: d.label }, d.label]) },
  tv_app: { group: "TV", ic: "apps", name: "Open a TV app", when: () => caps.tv, say: (s) => `Open ${s.name}`,
    load: async () => (await api("/api/apps")).apps.map((a) => [{ name: a.name }, a.name]) },
  tv_volume: { group: "TV", ic: "speaker", name: "TV volume", when: () => has("volumeSet"), range: ["value", 0, 100, 20], say: (s) => `TV volume to ${s.value}` },
  tv_picture: { group: "TV", ic: "sliders", name: "Picture mode", when: () => has("picture"), say: (s) => `Picture: ${label(PICTURES, s.mode)}`,
    choices: () => PICTURES.map(([mode, n]) => [{ mode }, n]) },
  tv_sound: { group: "TV", ic: "music", name: "Sound mode", when: () => has("sound"), say: (s) => `Sound: ${label(SOUNDS, s.mode)}`,
    choices: () => SOUNDS.map(([mode, n]) => [{ mode }, n]) },
  tv_sleep: { group: "TV", ic: "clock", name: "TV sleep timer", when: () => has("sleep"), say: (s) => (s.minutes ? `TV off in ${span(s.minutes)}` : "Sleep timer off"),
    choices: () => [15, 30, 60, 90, 120].map((minutes) => [{ minutes }, span(minutes)]) },
  bedroom_power: { group: "TV", when: () => caps.bedroom, ...flips("bed", "Second room's TV", "Turn the second room's TV on", "Turn the second room's TV off") },
  night: { group: "Games", ic: "game", name: "Start Game Night", when: () => caps.night.living || caps.night.bedroom, say: (s) => `Game Night in the ${roomName(s.room)}`,
    choices: () => ["living", "bedroom"].filter((r) => caps.night[r]).map((r) => [{ room: r }, roomName(r)]) },
  desk: { group: "Games", ic: "pc", name: "End Game Night", when: () => caps.night.living || caps.night.bedroom, say: () => "End Game Night", choices: () => [[{}, "End it, back to the desk"]] },
  play: { group: "Games", ic: "play", name: "Play a game on the PC", say: (s) => `Play ${s.name || "a game"}`, find: true,
    load: async () => (games.length ? games : (await api("/api/games")).games).map((g) => [{ id: g.id, name: g.name }, g.name]) },
  pc_app: { group: "PC", ic: "apps", name: "Open an app", find: true, say: (s) => `Open ${s.name || "an app"} on the PC`,
    load: async () => (await api("/api/pcapps")).apps.map((a) => [{ id: a.id, name: a.name.slice(0, 60) }, a.name]) },
  pc_link: { group: "PC", ic: "link", name: "Open a link", text: ["url", "https://"], say: (s) => `Open ${s.url.replace(/^https?:\/\/(www\.)?/, "").slice(0, 32)}` },
  pc_volume: { group: "PC", ic: "speaker", name: "PC volume", when: () => caps.sound, range: ["value", 0, 100, 40], say: (s) => `PC volume to ${s.value}%` },
  pc_output: { group: "PC", ic: "headphones", name: "Play sound through", when: () => caps.sound, say: (s) => `Sound through ${s.name || "another output"}`,
    load: async () => (await api("/api/sound")).outputs.map((o) => [{ id: o.id, name: o.name }, o.name]) },
  media: { group: "PC", ic: "playpause", name: "Music and video", when: () => caps.media, say: (s) => (s.action === "play" ? "Play on the PC" : "Pause the PC"),
    choices: () => [[{ action: "play" }, "Play"], [{ action: "pause" }, "Pause"]] },
  power: { group: "PC", ic: "lock", name: "Lock or sleep the PC", say: (s) => (s.action === "lock" ? "Lock the PC" : "Sleep the PC"),
    choices: () => [[{ action: "lock" }, "Lock"], [{ action: "sleep" }, "Sleep"]] },
  lights: { group: "Room", when: () => caps.lights, ...flips("lamp", "Desk lights", "Desk lights on", "Desk lights off") },
  lantern: { group: "Room", when: () => caps.peak, ...flips("sun", "Peak lantern", "Peak lantern on", "Peak lantern off") },
  wait: { group: "Room", ic: "hourglass", name: "Wait a moment", say: (s) => `Wait ${s.seconds} s`, choices: () => [2, 5, 10, 30, 60].map((seconds) => [{ seconds }, `${seconds} seconds`]) },
};
const describe = (s) => (STEPS[s.do] ? STEPS[s.do].say(s) : s.do);

// --- making one -------------------------------------------------------------------------------------------

const SCENE_ICONS = ["film", "game", "music", "moon", "sun", "couch", "party", "book", "bolt", "heart", "coffee", "star"];
const SCENE_COLORS = ["accent", "red", "orange", "yellow", "green", "cyan", "blue", "magenta"];
let draft = null;

function openEditor(scene) {
  draft = { id: scene.id || "", name: scene.name || "", icon: scene.icon || "star", color: scene.color || "accent", steps: scene.steps.map((s) => ({ ...s })) };
  $("#scene-edit-title").textContent = draft.id ? "Change scene" : "New scene";
  $("#scene-name").value = draft.name;
  $("#btn-scene-delete").hidden = !draft.id;
  $("#scene-later").hidden = !draft.id;
  drawEditor();
  openSheet("scene-sheet");
}

function drawEditor() {
  $("#scene-sheet .sheet").style.setProperty("--c", `var(--hue-${draft.color})`);
  $("#scene-icons").replaceChildren(...SCENE_ICONS.map((n) => {
    const b = btn("", icon(n), () => { buzz(); draft.icon = n; drawEditor(); });
    b.setAttribute("aria-label", n);
    press([b], () => draft.icon === n);
    return b;
  }));
  $("#scene-colors").replaceChildren(...SCENE_COLORS.map((n) => {
    const b = btn("", null, () => { buzz(); draft.color = n; drawEditor(); });
    b.style.setProperty("--c", `var(--hue-${n})`);
    b.setAttribute("aria-label", n);
    press([b], () => draft.color === n);
    return b;
  }));
  $("#scene-steps").replaceChildren(...draft.steps.map((s, i) => {
    const li = el("li");
    li.step = s;
    const grip = btn("grip", icon((STEPS[s.do] || {}).ic || "star"));
    grip.setAttribute("aria-label", `Step ${i + 1}, ${describe(s)}. Drag, or press the up and down arrows, to move it`);
    const x = btn("round small", icon("close"), () => { buzz(); draft.steps.splice(draft.steps.indexOf(s), 1); drawEditor(); });
    x.setAttribute("aria-label", `Remove ${describe(s)}`);
    li.append(grip, el("span", "", describe(s)), x);
    dragStep(li, grip);
    return li;
  }));
  $("#btn-step-add").hidden = draft.steps.length >= 16;
}

function dragStep(li, grip) {
  const list = li.parentNode || $("#scene-steps");
  const commit = () => { draft.steps = [...list.children].map((n) => n.step); };
  let id = null;
  grip.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    id = e.pointerId;
    grip.setPointerCapture(id);
    li.classList.add("moving");
    buzz();
  });
  grip.addEventListener("pointermove", (e) => {
    if (e.pointerId !== id) return;
    const over = [...list.children].find((n) => { const r = n.getBoundingClientRect(); return e.clientY >= r.top && e.clientY < r.bottom; });
    if (!over || over === li) return;
    const r = over.getBoundingClientRect(), below = li.compareDocumentPosition(over) & Node.DOCUMENT_POSITION_FOLLOWING;
    if (below ? e.clientY > r.top + r.height / 2 : e.clientY < r.top + r.height / 2) {
      // Move the neighbour, never the one being held: a node that leaves the page loses the finger.
      below ? li.before(over) : li.after(over);
      buzz();
    }
  });
  const end = (e) => {
    if (e.pointerId !== id) return;
    id = null;
    li.classList.remove("moving");
    commit();
  };
  grip.addEventListener("pointerup", end);
  grip.addEventListener("pointercancel", end);
  grip.addEventListener("keydown", (e) => {
    const to = e.key === "ArrowUp" ? li.previousElementSibling : e.key === "ArrowDown" ? li.nextElementSibling : null;
    if (!to) return;
    e.preventDefault();
    e.key === "ArrowUp" ? to.before(li) : to.after(li);
    commit();
    grip.focus();
  });
}

function addStep(kind, value) {
  draft.steps.push({ do: kind, ...value });
  closeSheet("step-sheet");
  drawEditor();
  $("#scene-steps").lastElementChild.scrollIntoView({ block: "nearest" });
}

function pickStep() {
  $("#step-title").textContent = "Add a step";
  const parts = [];
  for (const group of ["TV", "Games", "PC", "Room"]) {
    const kinds = Object.entries(STEPS).filter(([, d]) => d.group === group && (!d.when || d.when()));
    if (!kinds.length) continue;
    const rows = el("div", "rows");
    rows.append(...kinds.map(([kind, d]) => row({ ic: d.ic, name: d.name, end: "right", click: () => { buzz(); fillStep(kind, d); } })));
    parts.push(el("p", "lab", group), rows);
  }
  $("#step-body").replaceChildren(...parts);
  openSheet("step-sheet");
}

async function fillStep(kind, d) {
  $("#step-title").textContent = d.name;
  const body = $("#step-body");
  if (d.range) {
    const [key, min, max, start] = d.range;
    const wrap = el("div", "fader"), input = el("input"), out = el("output");
    Object.assign(input, { type: "range", min, max, step: 1, value: start });
    input.setAttribute("aria-label", d.name);
    wrap.append(input, out);
    steady(input);
    slider(input, out, String, () => {});
    body.replaceChildren(wrap, btn("primary", "Add it", () => addStep(kind, { [key]: Number(input.value) })));
    return;
  }
  if (d.text) {
    const form = el("form"), input = el("input", "text");
    Object.assign(input, { type: "url", value: d.text[1], maxLength: 500, required: true, pattern: "https?://.+" });
    input.setAttribute("aria-label", d.name);
    const add = el("button", "primary", "Add it");
    form.append(input, add);
    form.addEventListener("submit", (e) => { e.preventDefault(); addStep(kind, { [d.text[0]]: input.value.trim() }); });
    body.replaceChildren(form);
    input.focus();
    return;
  }
  let list;
  try {
    body.replaceChildren(el("p", "muted", "Loading…"));
    list = d.load ? await d.load() : d.choices();
  } catch (e) {
    body.replaceChildren(el("p", "error", e.message));
    return;
  }
  const rows = el("div", "rows");
  const draw = (q = "") => rows.replaceChildren(...list.filter(([, name]) => name.toLowerCase().includes(q))
    .map(([value, name]) => row({ name, click: () => { buzz(); addStep(kind, value); } })));
  draw();
  if (!list.length) return body.replaceChildren(el("p", "muted", "Nothing to pick from right now. If the TV is off, turn it on first."));
  if (d.find) {
    const box = el("label", "search-box"), input = el("input");
    Object.assign(input, { type: "search", placeholder: "Search" });
    input.setAttribute("aria-label", "Search");
    input.addEventListener("input", () => draw(input.value.trim().toLowerCase()));
    box.append(icon("search"), input);
    body.replaceChildren(box, rows);
  } else body.replaceChildren(rows);
}

$("#btn-scene-new").addEventListener("click", () => openEditor({ steps: [] }));
$("#scene-name").addEventListener("input", (e) => { draft.name = e.target.value; });
$("#btn-step-add").addEventListener("click", pickStep);
$("#btn-scene-save").addEventListener("click", async () => {
  if (!draft.name.trim()) { toast("Give it a name first", true); $("#scene-name").focus(); return; }
  if (!draft.steps.length) return toast("Add at least one step", true);
  if (!await act("/api/scenes/save", draft, "Scene saved")) return;
  closeSheet("scene-sheet");
  loadScenes();
});
holdToConfirm($("#btn-scene-delete"), async () => {
  if (!await act("/api/scenes/delete", { id: draft.id }, "Scene deleted")) return;
  closeSheet("scene-sheet");
  loadScenes();
});
$("#scene-when").replaceChildren(...[15, 30, 60, 120].map((m) => btn("", span(m), () => {
  closeSheet("scene-sheet");
  runLater({ scene: draft.id }, m, draft.name);
})));
