// dv_shot_editor page. Plain JavaScript, no libraries, no build step.
"use strict";

// Script errors are collected so tests\browser_check.mjs can see them.
window.__errors = [];
window.addEventListener("error", (event) => window.__errors.push(event.message));
window.addEventListener("unhandledrejection", (event) => window.__errors.push(String(event.reason)));

let app = null;         // the data from /api/app: is a film open, recent films, settings
let leaving = false;    // set when the page is about to reload or stop on purpose
let film = null;        // the data from /api/film
let selected = null;    // index into film.shots
const $ = (id) => document.getElementById(id);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const nits = (v) => (v >= 100 ? v.toFixed(0) : v >= 1 ? v.toFixed(1) : v.toFixed(3));

// The graph's vertical axis is PQ (how the eye and the metadata see
// brightness); the labels are the matching nits.
const AXIS_NITS = [0.01, 0.1, 1, 10, 100, 1000, 4000, 10000];
function nitsToPq(n) {
  const m1 = 2610 / 16384, m2 = 2523 / 4096 * 128, c1 = 3424 / 4096, c2 = 2413 / 4096 * 32, c3 = 2392 / 4096 * 32;
  const y = Math.pow(n / 10000, m1);
  return Math.pow((c1 + c2 * y) / (1 + c3 * y), m2);
}

// Every 30 seconds an open tab tells the editor it is still there. When the
// .bat sets DVSHOT_QUIT_MINUTES, the editor quits by itself after that long
// with no tab (server.EditorServer.idle_check).
setInterval(() => { fetch("/api/alive").catch(() => { /* stopped */ }); }, 30000);

async function start() {
  app = await (await fetch("/api/app")).json();
  applyTooltips(app.tooltips);
  if (!app.open) { showOpen(); return; }        // nothing open yet: the Open screen
  const reply = await fetch("/api/film");
  film = await reply.json();
  document.title = film.source + " - DoVi Shot Editor";
  $("title").textContent = film.source;
  document.querySelectorAll(".target-select").forEach((box) => {
    box.innerHTML = film.targets.map((t) => `<option value="${t.id}">${t.peak} nits</option>`).join("");
  });
  if (!film.video) $("picture-note").textContent = "No video is open for this film. Use Open to choose its ProRes.";
  showFilm();
  // An address ending in #shot=30 opens with that shot selected.
  const wanted = /shot=(\d+)/.exec(location.hash);
  if (wanted && film.shots[Number(wanted[1]) - 1]) select(Number(wanted[1]) - 1, true);
}

// Draw everything that depends on the list of shots (at the start, and again
// whenever cuts change or an edit is undone).
function showFilm() {
  const facts = [
    ["Shots", film.shots.length], ["Frames", film.frames], ["Length", film.duration],
    ["Frame rate", film.fps], ["Metadata", film.version],
    ["Mastering display", film.mastering.name],
    ["Targets", film.targets.map((t) => t.peak + " nits").join(", ")],
    ["MaxCLL / MaxFALL", nits(film.max_cll) + " / " + nits(film.max_fall)],
    ["Aspect", "canvas " + film.canvas_aspect.toFixed(2) + ", image " + film.image_aspect.toFixed(2)],
    ...(film.open_note ? [["Opened", film.open_note.replace(/&/g, "&amp;").replace(/</g, "&lt;")]] : []),   // it names files
  ];
  $("facts").innerHTML = facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
  $("problems").hidden = !film.problems.length;
  $("problems").textContent = "Structure problems:\n" + film.problems.join("\n");
  $("colour-note").hidden = !film.colour_note;
  $("colour-note").textContent = film.colour_note || "";
  showSaveState(film);
  showCropped();
  drawRows();
  drawStrip();
  drawGraph();
}

const shotNote = (s) => (s.needs_analysis ? "needs analysis" : s.cut_changed ? "cut changed" : s.edited ? "edited" : "");

// ---- shot list -------------------------------------------------------------
function drawRows() {
  const limit = Number($("short").value) || 0;
  const shown = film.shots.filter((s) => !limit || s.duration < limit);
  $("count").textContent = limit ? `${shown.length} of ${film.shots.length} shots` : `${film.shots.length} shots`;
  $("rows").innerHTML = shown.map((s) => `
    <tr data-i="${s.n - 1}" class="${selected === s.n - 1 ? "selected" : ""}${picked.has(s.n - 1) && picked.size > 1 ? " picked" : ""}">
      <td>${s.n}</td><td>${s.timecode}</td><td>${s.start}</td><td>${s.duration}</td><td>${s.seconds.toFixed(2)}</td>
      <td>${nits(s.nits[0])}</td><td>${nits(s.nits[1])}</td><td>${nits(s.nits[2])}</td><td>${shotNote(s)}</td>
    </tr>`).join("");
}
// A row picks shots as a thumbnail does: a plain click picks
// that shot alone, Ctrl / Shift + click add to the picks (pickClick). Before,
// every row clicked stayed picked.
$("rows").addEventListener("click", (event) => {
  const row = event.target.closest("tr");
  if (row) pickClick(Number(row.dataset.i), event, (i) => select(i, false, film.shots[i].start));   // first frame, as a thumbnail
});
$("short").addEventListener("input", drawRows);

// frame: the film frame to show; left out, the shot opens on its middle.
function select(index, scroll, frame) {
  selected = index;
  picked.add(index);
  drawRows();
  drawGraph();
  drawDetail();
  showTrims();
  showShotPicture(frame);
  updateStrip(true);
  if (window.updateBlanking) updateBlanking();
  if (scroll) {
    const row = $("rows").querySelector("tr.selected");
    // scroll the list only, never the whole page; only as far as needed to show
    // the row (no centring, it was confusing)
    const wrap = $("table-wrap");
    if (row) {
      const top = row.offsetTop, bottom = top + row.offsetHeight;
      if (top < wrap.scrollTop) wrap.scrollTop = top;
      else if (bottom > wrap.scrollTop + wrap.clientHeight) wrap.scrollTop = bottom - wrap.clientHeight;
    }
  }
}

// Up / Down go to the shot before / after, the same as clicking its thumbnail
// does. The keyboard stays on the strip if it was there.
function stepShot(delta) {
  if (!film || selected === null) return;
  const i = Math.min(Math.max(selected + delta, 0), film.shots.length - 1);
  if (i === selected) return;
  const onStrip = document.activeElement && document.activeElement.closest && document.activeElement.closest("#strip");
  picked.clear();
  select(i, true, film.shots[i].start);
  if (onStrip) $("strip").querySelector(`.thumb[data-i="${i}"]`).focus({ preventScroll: true });
}

function drawDetail() {
  const s = film.shots[selected];
  const trims = Object.entries(s.l2).map(([tid, values]) => {
    const target = film.targets.find((t) => String(t.id) === tid);
    return `<tr><td>${target ? target.peak + " nits" : "target " + tid}</td><td class="raw">${values.join(" ")}</td></tr>`;
  }).join("");
  $("detail-title").textContent = "Shot " + s.n;
  $("detail-body").innerHTML = `
    <div>${s.timecode} &middot; frames ${s.start}-${s.start + s.duration - 1} &middot; ${s.duration} frames (${s.seconds.toFixed(2)} s)</div>
    ${s.analysed_with ? `<div>Analysed here: ${s.analysed_with}</div>` : ""}
    <h3>Brightness used for mapping (analysis + offset)</h3>
    <table><tr><th></th><th>Min</th><th>Average</th><th>Max</th></tr>
      <tr><td>nits</td>${s.nits.map((v) => `<td>${nits(v)}</td>`).join("")}</tr>
      <tr><td>PQ</td>${s.pq.map((v) => `<td>${v.toFixed(4)}</td>`).join("")}</tr>
      <tr><td>analysis (L1)</td>${s.l1.map((v) => `<td>${v.toFixed(4)}</td>`).join("")}</tr>
      <tr><td>offset (L3)</td>${s.l3.map((v) => `<td>${v.toFixed(4)}</td>`).join("")}</tr></table>
    <h3>L2 trims, as stored (read only for now)</h3>
    <table>${trims || '<tr><td class="muted">none</td></tr>'}</table>
    <h3>L8 trims</h3>
    <div class="muted">${s.l8_targets.length ? "present for target ids " + s.l8_targets.join(", ") : "none on this shot"}</div>`;
}

// ---- picture ---------------------------------------------------------------
// One still at a time: if the slider moves while a still is being made, only
// the newest position is asked for next.
let pictureBusy = false, pictureWanted = null, pictureUrl = null;

function showShotPicture(frame) {
  if (selected === null) return;
  const s = film.shots[selected];
  const slider = $("frame");
  slider.min = s.start; slider.max = s.start + s.duration - 1;
  slider.value = frame === undefined ? s.start + Math.floor(s.duration / 2) : frame;   // the middle of the shot unless told
  drawFilmBar();
  if (!film.video) {
    // no picture to change: say which shot was selected, so a click visibly does something
    $("picture-note").textContent = `Shot ${s.n} selected (frames ${s.start}-${s.start + s.duration - 1}). ` +
      "No video is open, so there is no picture. Use Open to choose its ProRes.";
    return;
  }
  $("frame-row").hidden = false;
  requestPicture();
}

// Tone mapping off shows the frame straight from the video (the PQ picture as it
// is), so the target means nothing then.
// The picture is HDR by default: a 16-bit PQ PNG that Chrome and Edge show as
// HDR on a screen with HDR turned on (the 100-nit target too, at its 100 nits).
// "SDR" brings back the plain 8-bit JPEG, and is remembered in this browser.
// The scopes always measure the 8-bit picture (#scope-picture).
const PQ_TARGET_NOTE = $("pq-note").textContent;
const PQ_SOURCE_NOTE = "Tone mapping is off: this is the HDR (PQ) picture straight from the video. A normal browser window shows it flat and dim.";
const HDR_NOTE = "HDR picture: it shows right only with HDR turned on in Windows. Tick SDR if your screen has no HDR.";
const HDR_SOURCE_NOTE = "Tone mapping is off: the HDR picture straight from the video. It shows right only with HDR turned on in Windows. Tick SDR if your screen has no HDR.";
// Only Chrome-family browsers (Chrome, Edge and others built on the same engine,
// which all have navigator.userAgentData) show the PQ PNG as HDR. Any other
// browser gets this note in place of the HDR one, without naming it.
const HDR_BROWSER = !!navigator.userAgentData;
const OTHER_BROWSER_NOTE = "This browser may not show the HDR picture. Edge and Chrome do. Tick SDR, or choose Edge or Chrome in Settings.";
try { $("sdr-picture").checked = localStorage.getItem("dvshot.sdr") === "1"; } catch (e) { /* private mode */ }
let scopeUrl = null;

function showPictureNote(mapped, hdr) {
  const t = film.targets.find((x) => x.id === Number($("target").value));
  if (hdr && !HDR_BROWSER) {                                   // even the 100-nit target: the PNG is PQ
    $("pq-note").textContent = OTHER_BROWSER_NOTE;
    $("pq-note").hidden = false;
    return;
  }
  $("pq-note").textContent = hdr ? (mapped ? HDR_NOTE : HDR_SOURCE_NOTE) : mapped ? PQ_TARGET_NOTE : PQ_SOURCE_NOTE;
  $("pq-note").hidden = mapped && !(t && t.peak > 100);       // the 100-nit target needs no note, HDR or not
}

function requestPicture() {
  const frame = Number($("frame").value), target = Number($("target").value), mapped = $("tone-mapping").checked;
  const hdr = !$("sdr-picture").checked;
  $("target").disabled = !mapped;
  showPictureNote(mapped, hdr);
  $("frame-label").textContent = `frame ${frame} (${frame - Number($("frame").min) + 1} of ${film.shots[selected].duration})`;
  pictureWanted = { frame, target, mapped, hdr };
  drawFilmBar();
  if (!pictureBusy) loadPicture();
}

async function loadPicture() {
  const want = pictureWanted; pictureWanted = null; pictureBusy = true;
  $("picture-box").classList.add("busy");
  try {
    const plain = want.mapped ? `/api/still?frame=${want.frame}&target=${want.target}` : `/api/raw_frame?frame=${want.frame}&gamma=1`;
    const reply = await fetch(plain + (want.hdr ? "&hdr=1" : ""));
    if (!reply.ok) throw new Error((await reply.json()).error);
    const seconds = Number(reply.headers.get("X-Render-Seconds"));
    const hdr = reply.headers.get("X-Picture") === "hdr";      // a target that cannot be put into PQ comes as SDR
    const url = URL.createObjectURL(await reply.blob());
    // the scopes measure the 8-bit picture: for an HDR one, its JPEG (a mapped one comes from memory)
    const scope = hdr ? await fetch(plain) : null;
    const scopeNext = scope && scope.ok ? URL.createObjectURL(await scope.blob()) : null;
    $("picture").src = url; $("picture").style.display = "block"; $("picture-note").style.display = "none";
    $("scope-picture").src = scopeNext || url;                // scopes.js draws when it has loaded
    if (pictureUrl) URL.revokeObjectURL(pictureUrl);
    if (scopeUrl) URL.revokeObjectURL(scopeUrl);
    pictureUrl = url; scopeUrl = scopeNext;
    showPictureNote(want.mapped, hdr);
    $("render-info").textContent = (!want.mapped ? "original, no tone mapping" : seconds ? `made in ${seconds.toFixed(2)} s` : "from memory") + (hdr ? ", HDR" : "");
  } catch (error) {
    $("picture").style.display = "none"; $("picture-note").style.display = "block";
    $("picture-note").textContent = "No picture: " + error.message;
    $("render-info").textContent = "";
  }
  pictureBusy = false;
  $("picture-box").classList.remove("busy");
  if (pictureWanted) loadPicture();
}
$("frame").addEventListener("input", requestPicture);
$("sdr-picture").addEventListener("change", () => {
  try { localStorage.setItem("dvshot.sdr", $("sdr-picture").checked ? "1" : "0"); } catch (e) { /* private mode */ }
  if (film && selected !== null && !$("frame-row").hidden) requestPicture();
});
$("tone-mapping").addEventListener("change", () => {
  if (film && selected !== null && !$("frame-row").hidden) requestPicture();
  else $("target").disabled = !$("tone-mapping").checked;
});
// M flips tone mapping from anywhere on the page, except while typing or in a dialog.
window.addEventListener("keydown", (event) => {
  if (event.key.toLowerCase() !== "m" || event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
  if (!film || document.querySelector("dialog[open]") || /^(text|number|search)$/.test(event.target.type || "")
      || ["SELECT", "TEXTAREA"].includes(event.target.tagName)) return;
  const box = $("tone-mapping");
  box.checked = !box.checked;
  box.dispatchEvent(new Event("change"));
});

// Stepping through the shot's frames: the wheel over the
// picture, or the arrow keys once the picture is clicked. One frame a notch or
// key press, 10 with Shift; Home / End go to the shot's first / last frame.
// It stops at the ends of the shot.
function stepFrame(delta, to) {
  const slider = $("frame");
  if (selected === null || $("frame-row").hidden) return;
  const min = Number(slider.min), max = Number(slider.max);
  const next = to !== undefined ? to : Math.min(max, Math.max(min, Number(slider.value) + delta));
  if (next === Number(slider.value)) return;
  slider.value = next;
  requestPicture();
}
$("picture-box").tabIndex = 0;                     // clicking it gives it the keys
$("picture-box").addEventListener("wheel", (event) => {
  if (selected === null || $("frame-row").hidden) return;
  event.preventDefault();
  const turn = event.deltaY || event.deltaX;          // Shift turns the wheel sideways in the browser
  if (turn) stepFrame((turn > 0 ? 1 : -1) * (event.shiftKey ? 10 : 1));
}, { passive: false });
$("picture-box").addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  const slider = $("frame");
  const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
  const shot = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (step) stepFrame(step * (event.shiftKey ? 10 : 1));
  else if (shot && !event.shiftKey) stepShot(shot);
  else if (event.key === "Home") stepFrame(0, Number(slider.min));
  else if (event.key === "End") stepFrame(0, Number(slider.max));
  else return;
  event.preventDefault();                          // the page does not scroll
});

// ---- shot strip: one numbered thumbnail per shot, and a bar for the film ------
// A thumbnail is the first frame of its shot. They are made one at a time, only
// for the shots scrolled into view, and never ahead of the big picture.
let thumbWatcher = null;
const thumbAsking = new Set();      // shots whose thumbnail has been asked for and not yet arrived
const thumbTimers = {};
const picked = new Set();           // shots picked for a cut action (Ctrl or Shift + click adds to it)
let stripVersion = 0;               // goes up when the strip is drawn again: older thumbnail answers are dropped

function drawStrip() {
  stripVersion += 1;
  thumbAsking.clear();
  Object.values(thumbTimers).forEach(clearTimeout);
  if (thumbWatcher) thumbWatcher.disconnect();
  $("strip").querySelectorAll("img[src]").forEach((image) => URL.revokeObjectURL(image.src));
  $("strip").innerHTML = film.shots.map((s) => `
    <button type="button" class="thumb" data-i="${s.n - 1}" title="Shot ${s.n}, ${s.duration} frames">
      <span class="thumb-top"><b>${String(s.n).padStart(2, "0")}</b><span>${s.timecode}</span></span>
      <span class="thumb-picture"><img alt=""></span>
    </button>`).join("");
  if (film.video) {
    thumbWatcher = new IntersectionObserver((entries) => {
      entries.filter((e) => e.isIntersecting).forEach((e) => { thumbWatcher.unobserve(e.target); wantThumb(Number(e.target.dataset.i)); });
    }, { root: $("strip"), rootMargin: "0px 400px" });
    $("strip").querySelectorAll(".thumb").forEach((t) => thumbWatcher.observe(t));
    $("clear-thumbs").hidden = false;
    thumbProgress();
  }
  updateStrip(false);
  drawFilmBar();
}

function updateStrip(scroll) {
  const strip = $("strip");
  strip.querySelectorAll(".thumb").forEach((t) => {
    const i = Number(t.dataset.i);
    t.classList.toggle("selected", i === selected);
    t.classList.toggle("picked", picked.has(i) && picked.size > 1);
    t.classList.toggle("edited", film.shots[i].edited);
    t.classList.toggle("needs", film.shots[i].needs_analysis);
  });
  const now = strip.querySelector(".thumb.selected");
  // Move the strip only, never the whole page, and only as far as needed to
  // show the shot: no centring, it was confusing.
  if (scroll && now) {
    const left = now.offsetLeft - strip.offsetLeft, right = left + now.offsetWidth;
    if (left < strip.scrollLeft) strip.scrollLeft = left;
    else if (right > strip.scrollLeft + strip.clientWidth) strip.scrollLeft = right - strip.clientWidth;
  }
}

// A clicked thumbnail has the keys: Up / Down go to the shot before / after.
$("strip").addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
  const shot = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (!shot || !event.target.closest(".thumb")) return;
  event.preventDefault();                          // the page does not scroll
  stepShot(shot);
});

// The mouse wheel scrolls the strip sideways, with no need to hold Shift. At
// either end it simply stops: the page does not take over.
$("strip").addEventListener("wheel", (event) => {
  const strip = $("strip");
  if (Math.abs(event.deltaY) <= Math.abs(event.deltaX) || strip.scrollWidth <= strip.clientWidth) return;
  event.preventDefault();
  strip.scrollLeft += event.deltaY * (event.deltaMode === 1 ? 40 : event.deltaMode === 2 ? strip.clientWidth : 1);
}, { passive: false });

// The editor makes thumbnails many at a time in the background. A shot that is
// not ready yet answers "ask again" (202); asking is also what moves it, and
// its neighbours, to the front of the line.
function wantThumb(index) {
  if (!film.video || thumbAsking.has(index)) return;
  thumbAsking.add(index);
  askThumb(index);
}

async function askThumb(index, version = stripVersion) {
  let again = false;
  try {
    const reply = await fetch(`/api/thumb?shot=${index + 1}`);
    const made = reply.status !== 202 && reply.ok ? await reply.blob() : null;
    if (version !== stripVersion) return;          // the shots changed or the strip was cleared meanwhile
    if (reply.status === 202) again = true;
    else if (made) {
      const image = $("strip").querySelector(`.thumb[data-i="${index}"] img`);
      const old = image.src;
      image.src = URL.createObjectURL(made);
      if (old) URL.revokeObjectURL(old);
    }
  } catch (error) { /* the strip simply keeps its empty box */ }
  if (version !== stripVersion) return;
  if (again) setTimeout(() => askThumb(index, version), 400); else thumbAsking.delete(index);
}

// After an edit the shot's thumbnail is re-made, once the sliders have rested.
function refreshThumb(index) {
  clearTimeout(thumbTimers[index]);
  thumbTimers[index] = setTimeout(() => wantThumb(index), 1200);
}

// "Clear thumbnails": the saved ones are removed and made again from scratch.
$("clear-thumbs").addEventListener("click", async () => {
  await post("/api/thumbs/clear", {});
  restartThumbs();
});

// Empty the strip and ask again for what is in view (after a clear, or when
// the cache folder was changed).
function restartThumbs() {
  stripVersion += 1;                   // answers still on their way are old pictures
  thumbAsking.clear();
  $("strip").querySelectorAll(".thumb").forEach((t) => {
    const image = t.querySelector("img");
    if (image.src) { URL.revokeObjectURL(image.src); image.removeAttribute("src"); }
    thumbWatcher.unobserve(t);
    thumbWatcher.observe(t);          // the ones in view are asked for again
  });
  thumbProgress();
}

// While the whole film's thumbnails are being made, say how far it has got.
async function thumbProgress() {
  try {
    const p = await (await fetch("/api/thumbs")).json();
    $("thumb-progress").textContent = p.filling ? `making thumbnails: ${p.ready} of ${p.total}` : "";
    if (p.filling) setTimeout(thumbProgress, 1500);
  } catch (error) { /* not important */ }
}

// Click: go to that shot. Ctrl + click adds a shot to the ones picked for a
// cut action, or takes it out; Shift + click picks every shot from the
// selected one to the one clicked.
$("strip").addEventListener("click", (event) => {
  const thumb = event.target.closest(".thumb");
  if (thumb) pickClick(Number(thumb.dataset.i), event, (i) => select(i, true, film.shots[i].start));
});

// One click on a shot (thumbnail or table row): Shift adds every shot from the
// selected one to this one, Ctrl adds or takes away this one; a plain click
// picks this shot alone and selects it (plain(i)).
function pickClick(i, event, plain) {
  if (event.shiftKey && selected !== null) {
    for (let k = Math.min(selected, i); k <= Math.max(selected, i); k += 1) picked.add(k);
  } else if (event.ctrlKey || event.metaKey) {
    if (picked.has(i) && i !== selected) picked.delete(i); else picked.add(i);
  } else {
    picked.clear();
    return plain(i);
  }
  updateStrip(false);
  drawFilmBar();
  drawRows();
}

// The bar under the strip is the whole film: one block per shot, edited shots
// coloured, a line where the picture is. Click or drag it to move.
function drawFilmBar() {
  if (!film) return;
  const canvas = $("filmbar");
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width) return;
  const ratio = pixelRatio();
  canvas.width = width * ratio; canvas.height = height * ratio;
  const c = canvas.getContext("2d");
  c.scale(ratio, ratio);
  const x = (frame) => (frame / film.frames) * width;
  film.shots.forEach((s, i) => {
    const marked = i === selected || (picked.size > 1 && picked.has(i));
    c.fillStyle = marked ? css("--accent") : s.needs_analysis ? css("--max") : s.edited ? css("--avg") : css(i % 2 ? "--line" : "--bar");
    c.globalAlpha = i === selected ? 0.55 : marked ? 0.35 : 1;
    c.fillRect(x(s.start), 3, Math.max(x(s.start + s.duration) - x(s.start) - 1, 1), height - 6);
  });
  c.globalAlpha = 1;
  if (selected !== null) {
    const frame = Number($("frame").value);
    c.fillStyle = css("--ink");
    c.fillRect(Math.min(Math.round(x(frame)), width - 2), 0, 2, height);
    const s = film.shots[selected];
    $("film-label").textContent = `Shot ${s.n} of ${film.shots.length}, frame ${frame} of ${film.frames}` +
      (picked.size > 1 ? `, ${picked.size} shots picked` : "");
  }
  if (window.updateCutTools) updateCutTools();
}

function goToFrame(frame) {
  frame = Math.min(Math.max(Math.round(frame), 0), film.frames - 1);
  const i = shotAtFrame(frame);
  if (i < 0) return;
  if (i !== selected) {                 // into another shot: it alone is picked
    picked.clear();
    return select(i, true, frame);
  }
  $("frame").value = frame;
  if (film.video) requestPicture(); else drawFilmBar();
}
$("filmbar").addEventListener("pointerdown", (down) => {
  const bar = $("filmbar");
  const go = (event) => goToFrame(((event.clientX - bar.getBoundingClientRect().left) / bar.getBoundingClientRect().width) * film.frames);
  bar.setPointerCapture(down.pointerId);
  go(down);
  const up = () => { bar.removeEventListener("pointermove", go); bar.removeEventListener("pointerup", up); bar.removeEventListener("pointercancel", up); };
  bar.addEventListener("pointermove", go);
  bar.addEventListener("pointerup", up);
  bar.addEventListener("pointercancel", up);
});
new ResizeObserver(() => drawFilmBar()).observe($("filmbar"));

// ---- whole-film graph ------------------------------------------------------
const PAD = { left: 52, right: 10, top: 8, bottom: 20 };
function graphGeometry() {
  const canvas = $("graph");
  const width = canvas.clientWidth, height = canvas.clientHeight;
  const top = Math.min(1, Math.max(...film.shots.map((s) => s.pq[2])) + 0.05);
  return {
    canvas, width, height, top,
    x: (frame) => PAD.left + (frame / film.frames) * (width - PAD.left - PAD.right),
    y: (pq) => PAD.top + (1 - pq / top) * (height - PAD.top - PAD.bottom),
    frameAt: (px) => Math.round(((px - PAD.left) / (width - PAD.left - PAD.right)) * film.frames),
  };
}

function drawGraph() {
  if (!film) return;
  const g = graphGeometry();
  const ratio = pixelRatio();
  g.canvas.width = g.width * ratio;
  g.canvas.height = g.height * ratio;
  const c = g.canvas.getContext("2d");
  c.scale(ratio, ratio);
  c.clearRect(0, 0, g.width, g.height);
  c.font = "11px Segoe UI, sans-serif";

  // horizontal grid, labelled in nits
  c.strokeStyle = css("--line"); c.fillStyle = css("--muted"); c.lineWidth = 1; c.textAlign = "right";
  for (const n of AXIS_NITS) {
    const pq = nitsToPq(n);
    if (pq > g.top) continue;
    const y = Math.round(g.y(pq)) + 0.5;
    c.beginPath(); c.moveTo(PAD.left, y); c.lineTo(g.width - PAD.right, y); c.stroke();
    c.fillText(n + " nits", PAD.left - 6, y + 4);
  }

  // selected shot band
  if (selected !== null) {
    const s = film.shots[selected];
    c.fillStyle = css("--select");
    c.fillRect(g.x(s.start), PAD.top, Math.max(g.x(s.start + s.duration) - g.x(s.start), 2), g.height - PAD.top - PAD.bottom);
  }

  // cut markers along the bottom
  c.strokeStyle = css("--muted"); c.globalAlpha = 0.5;
  for (const s of film.shots) {
    const x = Math.round(g.x(s.start)) + 0.5;
    c.beginPath(); c.moveTo(x, g.height - PAD.bottom); c.lineTo(x, g.height - PAD.bottom + 5); c.stroke();
  }
  c.globalAlpha = 1;

  // one stepped line each for min, average, max
  [["--min", 0], ["--avg", 1], ["--max", 2]].forEach(([colour, k]) => {
    c.strokeStyle = css(colour); c.lineWidth = 1.5; c.beginPath();
    film.shots.forEach((s, i) => {
      const y = g.y(s.pq[k]);
      if (i === 0) c.moveTo(g.x(s.start), y); else c.lineTo(g.x(s.start), y);
      c.lineTo(g.x(s.start + s.duration), y);
    });
    c.stroke();
  });
}

function shotAtFrame(frame) {
  // shots are in order; a simple search is fast enough for a few thousand
  return film.shots.findIndex((s) => frame >= s.start && frame < s.start + s.duration);
}
$("graph").addEventListener("mousemove", (event) => {
  const g = graphGeometry();
  const i = shotAtFrame(g.frameAt(event.offsetX / uiScale));        // the mouse is in screen pixels
  if (i < 0) return;
  const s = film.shots[i];
  $("hover").textContent = `Shot ${s.n} at ${s.timecode}: min ${nits(s.nits[0])}, average ${nits(s.nits[1])}, max ${nits(s.nits[2])} nits`;
});
$("graph").addEventListener("click", (event) => {
  // a plain click: that shot alone is picked, shown at the frame clicked
  const frame = graphGeometry().frameAt(event.offsetX / uiScale), i = shotAtFrame(frame);
  if (i < 0) return;
  picked.clear();
  select(i, true, frame);
});
// redraw whenever the graph's box changes size (window resize, layout drag, swap)
new ResizeObserver(() => drawGraph()).observe($("graph"));

// Started once every script of the page has been read.
window.addEventListener("DOMContentLoaded", () => {
  start().catch((error) => { $("title").textContent = "Could not load the film data: " + error; });
});
