"use strict";
// Games: what's running or was last played, then the whole library.

let games = [];
let gameFilter = "all";
let sheetGame = null;
let shuffling = false;
const favs = new Set(recall("cc_favs", []));
$("#game-sort").value = recall("cc_sort", "recent") || "recent";

async function loadGames(fresh = false) {
  const b = $("#btn-games-refresh");
  if (fresh) b.classList.add("spin");
  try {
    games = (await api(fresh ? "/api/games?fresh=1" : "/api/games")).games || [];
    if (fresh) toast(`${games.length} games`);
  } catch (e) {
    toast(e.message, true);
  }
  b.classList.remove("spin");
  drawGames();
  drawHero();
}

const filters = {
  all: () => true,
  favs: (g) => favs.has(g.id),
  new: (g) => !g.played && !g.minutes,
  emu: (g) => g.emu,
};

function shownGames() {
  const q = $("#search").value.trim().toLowerCase(), sort = $("#game-sort").value;
  const test = filters[gameFilter] || ((g) => g.source === gameFilter);
  return games.filter((g) => test(g) && (!q || g.name.toLowerCase().includes(q))).sort((a, b) =>
    (sort === "recent" ? (b.played || 0) - (a.played || 0) : sort === "time" ? (b.minutes || 0) - (a.minutes || 0) : 0)
    || a.name.localeCompare(b.name));
}

function drawFilters() {
  const sources = [...new Set(games.filter((g) => !g.emu).map((g) => g.source))];
  const list = [["all", "All"]];
  if (games.some((g) => favs.has(g.id))) list.push(["favs", "Favorites"]);
  if (games.some(filters.new) && !games.every(filters.new)) list.push(["new", "Never played"]);
  if (sources.length > 1 || games.some((g) => g.emu)) list.push(...sources.map((s) => [s, s === "Steam shortcut" ? "Shortcuts" : s]));
  if (games.some((g) => g.emu)) list.push(["emu", "Emulators"]);
  if (!list.some(([k]) => k === gameFilter)) gameFilter = "all";
  const box = $("#game-filters");
  box.hidden = list.length < 2;
  box.replaceChildren(...list.map(([k, name]) => {
    const b = btn("", name, () => { buzz(); gameFilter = k; drawGames(); });
    press([b], () => k === gameFilter);
    return b;
  }));
}

function drawGames() {
  drawFilters();
  const list = shownGames(), box = $("#games");
  $("#btn-shuffle").disabled = !list.length;
  if (!list.length) {
    box.replaceChildren(el("p", "empty", games.length ? "No game matches that."
      : "No games found. Couch Command looks in Steam, Lutris and Omakade on this PC."));
    return;
  }
  box.replaceChildren(...list.map((g) => {
    const b = btn("game", cover(g), () => openGame(g));
    b.setAttribute("aria-label", g.name);
    if (favs.has(g.id)) b.append(icon("star-on"));
    return b;
  }));
}

const playedFor = (g) => {
  const m = (Date.now() / 1000 - g.since) / 60;
  return m < 1 ? "Just started" : `Playing for ${span(m)}`;
};

let heroKey = "";
function drawHero() {
  const run = now && now.game;
  const last = run ? null : [...games].filter((g) => g.played).sort((a, b) => b.played - a.played)[0];
  const g = run || last, box = $("#hero");
  const key = JSON.stringify([g && g.id, !!run]);
  box.hidden = !g;
  if (!g) { heroKey = ""; return; }
  if (key !== heroKey) {
    heroKey = key;
    const text = el("div", "hero-text");
    text.append(el("p", "hero-kind", run ? "Playing now" : "Jump back in"), el("h2", "", g.name), el("p", "hero-sub"));
    const acts = el("div", "hero-acts");
    if (run) {
      acts.append(btn("primary", "Controls", () => { buzz(); caps.input ? go("pc", "screen") : go("remote"); }));
      const x = btn("ghost", "Hold to close");
      holdToConfirm(x, () => closeGame());
      acts.append(x);
    } else {
      acts.append(btn("primary", "Play", () => openGame(g)));
    }
    text.append(acts);
    const art = cover(g, "hero-art"), back = cover(g, "hero-back");
    box.replaceChildren(back, art, text);
    if (g.art) artColor(`/api/art/${encodeURIComponent(g.id)}`).then((c) => { if (c && heroKey === key) box.style.setProperty("--glow", c); });
    else box.style.setProperty("--glow", `hsl(${hashHue(g.name)} 52% 58%)`);
  }
  box.querySelector(".hero-sub").textContent = run ? playedFor(run)
    : [`Played ${ago(g.played)}`, g.minutes ? `${span(g.minutes)} in all` : ""].filter(Boolean).join(" · ");
}

let closeTries = 0;
async function closeGame() {
  const r = await act("/api/game/close", { force: closeTries > 0 }, closeTries ? "Forcing it closed" : "Asking the game to close");
  closeTries = r ? closeTries + 1 : 0;
  setTimeout(() => { closeTries = 0; }, 20000);  // a second hold soon after means it didn't listen
  pollNow(1500);
}

function openGame(g, shuffled = false) {
  sheetGame = g;
  shuffling = shuffled;
  $("#sheet-art").replaceChildren(cover(g));
  $("#sheet-title").textContent = g.name;
  $("#sheet-source").textContent = [g.source, g.minutes ? `${span(g.minutes)} played` : "",
    g.played ? `last played ${ago(g.played)}` : "never played"].filter(Boolean).join(" · ");
  drawFav();
  const start = (body, path, text) => () => { closeSheet("game-sheet"); act(path, body, text).then(() => pollNow(400)); };
  const rows = [];
  for (const r of ["living", "bedroom"]) {
    if (caps.night[r]) rows.push(row({ ic: r === "living" ? "tv" : "bed", name: roomName(r), sub: "On the TV, with Game Night", click: start({ id: g.id, room: r }, "/api/gamenight") }));
  }
  if (bedroom() && rows.length > 1) rows.reverse();
  rows.push(row({ ic: "pc", name: "This PC", sub: "On the desk", click: start({ id: g.id }, "/api/launch", `Starting ${g.name}`) }));
  rows[0].classList.add("lead");
  $("#sheet-where").replaceChildren(...rows);
  $("#btn-another").hidden = !shuffled;
  openSheet("game-sheet");
}

function drawFav() {
  const on = favs.has(sheetGame.id);
  $("#sheet-fav").setAttribute("aria-pressed", String(on));
  setIcon($("#sheet-fav"), on ? "star-on" : "star");
}
$("#sheet-fav").addEventListener("click", () => {
  buzz();
  favs.has(sheetGame.id) ? favs.delete(sheetGame.id) : favs.add(sheetGame.id);
  remember("cc_favs", [...favs]);
  drawFav();
  drawGames();
});

function shuffle() {
  const list = shownGames().filter((g) => g !== (shuffling && sheetGame));
  if (list.length) openGame(list[Math.floor(Math.random() * list.length)], true);
}
$("#btn-shuffle").addEventListener("click", shuffle);
$("#btn-another").addEventListener("click", () => { buzz(); shuffle(); });
$("#search").addEventListener("input", drawGames);
$("#game-sort").addEventListener("change", (e) => { remember("cc_sort", e.target.value); drawGames(); });
$("#btn-games-refresh").addEventListener("click", () => { buzz(); loadGames(true); });
