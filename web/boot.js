// Runs before the first paint, so a phone with its own look never flashes the PC's theme.
(function () {
  try {
    var look = JSON.parse(localStorage.getItem("cc_prefs") || "{}").look;
    if (look && look !== "pc") document.getElementById("theme-css").href = "/theme.css?look=" + encodeURIComponent(look);
  } catch (e) { /* private mode */ }
})();
