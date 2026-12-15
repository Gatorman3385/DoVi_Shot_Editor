// Open screen, Settings and Quit: everything that used to need the command line.
"use strict";

const fileName = (path) => (path || "").split(/[\\/]/).pop();

// ---- Open ----------------------------------------------------------------------
function showOpen() {
  $("open-xml").value = app.xml || "";
  $("open-video").value = app.video || "";
  $("open-error").textContent = "";
  $("new-film").hidden = $("new-film-go").hidden = true;
  $("open-go").hidden = false;
  showToolsNote();
  $("open-cancel").hidden = !app.open;           // with no film open there is nothing to go back to
  drawRecent();
  if (!$("open-dialog").open) $("open-dialog").showModal();
}

// Each film on the Recent list has a remove button; Clear list empties it.
// Only the list changes, never a file.
function drawRecent() {
  $("recent").innerHTML = app.recent.length
    ? app.recent.map((film, i) => `<li><button type="button" class="recent-open" data-i="${i}" title="${film.xml}">
        <b>${fileName(film.xml)}</b><span class="muted">${film.video ? fileName(film.video) : "no video"}</span></button><button type="button" class="recent-remove icon" data-i="${i}" title="Take it off the list (no file is touched)" aria-label="Remove from the list">&times;</button></li>`).join("")
    : '<li class="muted">Nothing opened yet.</li>';
  $("recent-clear").hidden = !app.recent.length;
}

async function changeRecent(body) {
  try {
    app = await post("/api/recent", body);
    drawRecent();
  } catch (error) { $("open-error").textContent = error.message; }
}
$("recent-clear").addEventListener("click", () => changeRecent({ clear: true }));

async function openFilm(xml, video) {
  if (app.unsaved && !confirm("This film has unsaved changes. Open another film and lose them?")) return;
  $("open-error").textContent = "Opening...";
  try {
    const reply = await post("/api/open", { xml, video });
    if (reply.new_film) { $("open-error").textContent = ""; return offerNewFilm(reply.new_film); }
    leaving = true;                              // no "unsaved changes" question: it was just answered
    location.hash = "";
    location.reload();
  } catch (error) {
    $("open-error").textContent = error.message;
  }
}

// A video with no XML: madVR finds its shots and a new film is made (newfilm.py).
let newFilm = null;
function offerNewFilm(offer) {
  newFilm = offer;
  const name = fileName(offer.video);
  $("new-film-mastering").innerHTML = offer.masterings.map((m) => `<option value="${m.id}">${m.name}</option>`).join("");
  $("new-film-mastering").value = String(offer.mastering);
  $("new-film-from").textContent = offer.mastering_from_video ? "as the video's HDR10 metadata says" : "the video does not say: choose the one it was graded on";
  $("new-film-xml").textContent = name.replace(/\.[^.]+$/, "") + ".xml";
  $("new-film-meas").textContent = name + ".measurements";
  $("new-film-state").textContent = app.madvr ? "" : "madMeasureHDR.exe was not found: choose it in Settings first.";
  $("new-film-bar").hidden = true;
  $("new-film").hidden = $("new-film-go").hidden = false;
  $("open-go").hidden = true;
}

$("new-film-go").addEventListener("click", async () => {
  if (!newFilm) return;
  $("new-film-go").disabled = $("open-cancel").disabled = true;
  $("new-film-bar").hidden = false;
  $("new-film-state").textContent = "starting madVR...";
  const watch = setInterval(async () => {
    try {
      const p = await (await fetch("/api/new_film")).json();
      if (p.running && p.total) {
        $("new-film-bar").value = Math.round(100 * p.done / p.total);
        $("new-film-state").textContent = `${p.stage}: ${Math.round(100 * p.done / p.total)} %`;
      }
    } catch (error) { /* not important */ }
  }, 500);
  try {
    await post("/api/new_film", { video: newFilm.video, mastering: Number($("new-film-mastering").value) });
    clearInterval(watch);
    leaving = true;
    location.hash = "";
    location.reload();
  } catch (error) {
    clearInterval(watch);
    $("new-film-state").textContent = "";
    $("open-error").textContent = error.message;
    $("new-film-go").disabled = $("open-cancel").disabled = false;
  }
});

async function browse(kind, box) {
  try {
    const reply = await post("/api/browse", { kind, start: $(box).value || $("open-xml").value || $("open-video").value });
    if (reply.path) $(box).value = reply.path;
    showToolsNote();
  } catch (error) {
    $("open-error").textContent = error.message;
  }
}

$("open-button").addEventListener("click", async () => { app = await (await fetch("/api/app")).json(); showOpen(); });
$("browse-xml").addEventListener("click", () => browse("xml", "open-xml"));
$("open-xml").addEventListener("input", showToolsNote);
$("browse-video").addEventListener("click", () => browse("video", "open-video"));
$("open-go").addEventListener("click", () => openFilm($("open-xml").value, $("open-video").value));
$("open-cancel").addEventListener("click", () => $("open-dialog").close());
$("open-dialog").addEventListener("cancel", (event) => { if (!app.open) event.preventDefault(); });   // Esc cannot leave an empty page
$("recent").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  const film = app.recent[button.dataset.i];
  if (button.classList.contains("recent-remove")) changeRecent({ remove: film.xml });
  else openFilm(film.xml, film.video || "");
});

// ---- Settings --------------------------------------------------------------------
const TOOL_USES = { cm_offline: "the picture", cm_analyze: "Analyse", metafier: "the check on Save", ffmpeg: "the picture",
                    dovi_tool: "the RPU on Save", dovi_meta: "opening an RPU" };

// The Open dialog leaves out dovi_meta unless an RPU is chosen (it only opens RPUs);
// Settings lists every tool.
const rpuChosen = () => /\.(bin|rpu)"?\s*$/i.test($("open-xml").value);
// "cm_offline.exe (the picture)" for every tool that is not there
function missingTools(forOpen = false) {
  return Object.keys(TOOL_USES).filter((name) => !app.tools[name] && !(forOpen && name === "dovi_meta" && !rpuChosen())).map((name) => `${name}.exe (${TOOL_USES[name]})`);
}

function showToolsNote() {
  const missing = missingTools(true);
  $("open-tools").hidden = !missing.length;
  $("open-tools").firstElementChild.textContent = missing.length ? "Not found: " + missing.join(", ") + ". Say where they are in" : "";
}

function showToolsState() {
  const missing = missingTools();
  $("tools-state").textContent = missing.length ? "Not found: " + missing.join(", ") + "." : "All the tools were found.";
  $("tools-state").className = missing.length ? "bad" : "";
}

async function showSettings() {
  app = await (await fetch("/api/app")).json();
  $("cache-folder").value = app.cache_folder;
  $("tools-folder").value = app.tools_folder;
  $("ffmpeg-file").value = app.ffmpeg_choice;                   // only a chosen override; empty = found by itself
  $("ffmpeg-file").placeholder = app.ffmpeg && !app.ffmpeg_choice ? "found: " + app.ffmpeg : "";
  $("madvr-file").value = app.madvr_choice;
  $("madvr-file").placeholder = app.madvr && !app.madvr_choice ? "found: " + app.madvr : "";
  $("cpu-only").checked = !!app.cpu_only;
  $("autosave").checked = !!app.autosave;
  $("tooltips").checked = app.tooltips !== false;
  $("diagnostic").checked = !!app.diagnostic;
  $("app-version").textContent = "DoVi Shot Editor " + app.version;
  showLog();
  showCacheSize();
  const where = `http://127.0.0.1:${app.port}/` + (app.port_asked && app.port !== app.port_asked ? ` (port ${app.port_asked} was in use)` : "");
  const quits = app.quit_minutes ? `quits after ${app.quit_minutes} minutes with no tab open` : "does not quit by itself";
  $("port-state").textContent = where + " \u00b7 " + quits;
  showToolsState();
  $("cache-use-default").title = app.default_cache_folder;
  $("ui-scale").value = chosenScale();
  if ($("ui-scale").selectedIndex < 0) $("ui-scale").value = "auto";
  $("settings-error").textContent = "";
  $("settings-dialog").showModal();
}
$("settings-button").addEventListener("click", showSettings);
$("open-settings").addEventListener("click", showSettings);

function settingsBrowse(button, kind, box) {
  $(button).addEventListener("click", async () => {
    try {
      const reply = await post("/api/browse", { kind, start: $(box).value });
      if (reply.path) $(box).value = reply.path;
    } catch (error) { $("settings-error").textContent = error.message; }
  });
}
settingsBrowse("browse-cache", "folder", "cache-folder");
settingsBrowse("browse-tools", "tools", "tools-folder");
settingsBrowse("browse-ffmpeg", "ffmpeg", "ffmpeg-file");
settingsBrowse("browse-madvr", "madvr", "madvr-file");
$("cache-use-default").addEventListener("click", () => { $("cache-folder").value = app.default_cache_folder; });
$("settings-cancel").addEventListener("click", () => $("settings-dialog").close());
$("settings-save").addEventListener("click", async () => {
  const folder = $("cache-folder").value.trim(), before = app.cache_folder, toolsBefore = app.tools_folder + "|" + app.ffmpeg;
  const change = { cache_folder: folder === app.default_cache_folder ? "" : folder };   // the default is stored as "no choice"
  // a tool box left as it was is not sent: a place found by itself stays "found by itself"
  if ($("tools-folder").value.trim() !== app.tools_folder) change.tools_folder = $("tools-folder").value.trim();
  if ($("ffmpeg-file").value.trim() !== app.ffmpeg_choice) change.ffmpeg = $("ffmpeg-file").value.trim();
  if ($("madvr-file").value.trim() !== app.madvr_choice) change.madvr = $("madvr-file").value.trim();
  if ($("cpu-only").checked !== !!app.cpu_only) change.cpu_only = $("cpu-only").checked;
  if ($("autosave").checked !== !!app.autosave) change.autosave = $("autosave").checked;
  if ($("diagnostic").checked !== !!app.diagnostic) change.diagnostic = $("diagnostic").checked;
  if ($("tooltips").checked !== (app.tooltips !== false)) change.tooltips = $("tooltips").checked;
  try {
    app = await post("/api/settings", change);
    try { localStorage.setItem("dvshot.scale", $("ui-scale").value); } catch (e) { /* private mode */ }
    fitInterface();
    applyTooltips(app.tooltips);
    $("settings-dialog").close();
    if (app.open && film) { drawGraph(); drawFilmBar(); }
    const toolsMoved = app.tools_folder + "|" + app.ffmpeg !== toolsBefore;
    if (app.open && film && film.video && (folder !== before || toolsMoved)) restartThumbs();
    if (app.open && film && film.video && toolsMoved && selected !== null) requestPicture();
    if ($("open-dialog").open) showToolsNote();
  } catch (error) {
    $("settings-error").textContent = error.message;
  }
});

// ---- the diagnostic log (off unless ticked) -------------------------
function showLog() {
  $("diagnostic-state").textContent = app.diagnostic_size ? `Log: ${Math.ceil(app.diagnostic_size / 1024)} KB` : "No log";
  $("diagnostic-report").disabled = $("diagnostic-delete").disabled = !app.diagnostic_size;
}
$("diagnostic-report").addEventListener("click", async () => {
  try {
    const reply = await fetch("/api/report");
    if (!reply.ok) throw new Error((await reply.json()).error);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await reply.blob());
    link.download = `dvshot_report_${app.version}.txt`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  } catch (error) { $("settings-error").textContent = error.message; }
});
$("diagnostic-delete").addEventListener("click", async () => {
  try {
    const now = await post("/api/diagnostic", { delete: true });
    app.diagnostic_size = now.diagnostic_size;
    showLog();
  } catch (error) { $("settings-error").textContent = error.message; }
});

// ---- the thumbnail cache, as a whole ------------------------------
const megabytes = (bytes) => (bytes / 1048576).toFixed(bytes < 10485760 ? 1 : 0) + " MB";

function showCache(reply) {
  $("cache-size").textContent = `${reply.folders} film${reply.folders === 1 ? "" : "s"}, ${megabytes(reply.bytes)}` +
    (reply.unused_folders ? `; ${reply.unused_folders} unused, ${megabytes(reply.unused_bytes)}` : "; none unused") +
    (reply.removed ? `. Removed ${reply.removed.folders}, ${megabytes(reply.removed.bytes)}.` : "");
  $("cache-clear-unused").disabled = !reply.unused_folders;
  $("cache-clear-all").disabled = !reply.folders;
}

async function showCacheSize(clear) {
  try {
    showCache(await post("/api/cache", clear ? { clear } : {}));
  } catch (error) { $("cache-size").textContent = "cache: " + error.message; }
}
$("cache-clear-unused").addEventListener("click", () => showCacheSize("unused"));
$("cache-clear-all").addEventListener("click", () => {
  if (confirm("Remove the thumbnails of every film but the open one? They are made again when a film is opened.")) showCacheSize("all");
});

// ---- Quit ------------------------------------------------------------------------
$("quit-button").addEventListener("click", async () => {
  const state = await (await fetch("/api/app")).json();
  if (state.unsaved && !confirm("This film has unsaved changes. Quit and lose them?")) return;
  try { await post("/api/quit", {}); } catch (error) { /* it may stop before it answers */ }
  leaving = true;
  document.body.innerHTML = '<p id="stopped">The editor has stopped. You can close this tab.<br>To start it again, run "Editor.bat".</p>';
});
