// Cut editing on the shot strip: add, remove and move cuts, merge shots, join
// a shot with both neighbours, undo / redo, and analysing changed shots again.
"use strict";

const cutState = (text) => { $("cut-state").textContent = text; };
const frameNow = () => Number($("frame").value);
const pickedShots = () => [...picked].filter((i) => i < film.shots.length).sort((a, b) => a - b);

// Which buttons can be used right now. Called whenever the shot, the frame or
// the film changes.
function updateCutTools() {
  if (!film) return;
  const s = selected === null ? null : film.shots[selected];
  const frame = frameNow(), last = film.shots.length - 1;
  const several = pickedShots();
  $("cut-add").disabled = !s || frame <= s.start || frame >= s.start + s.duration;
  $("cut-remove").disabled = !s || selected === 0;
  $("cut-merge").disabled = !several.some((i, k) => several[k + 1] === i + 1);
  $("cut-start").disabled = !s || selected === 0 || frame <= s.start;
  $("cut-end").disabled = !s || selected === last || frame >= s.start + s.duration - 1;
  $("cut-join").disabled = !s || last < 1;
  $("undo").disabled = !film.undo;
  $("redo").disabled = !film.redo;
  if (!$("tuning").options.length && film.tunings) drawTunings();
  $("analyse").textContent = analyseLabel();
  $("analyse").disabled = !film.video || analysing || (!film.needs_analysis && !several.length);
  $("tuning").disabled = !film.video || analysing;
  $("analyse-all").disabled = !film.video || analysing;
  if (window.updateBlanking) updateBlanking();
}

// Show the film as the editor now has it, on shot `number`. The frame in the
// picture stays where it was when it still belongs to that shot.
// keepStrip: leave the shot strip scrolled where it is (Copy to picked / all:
// the user is working far from the shot the edges came from).
function applyFilm(data, number, keepStrip) {
  const frame = frameNow(), stripAt = $("strip").scrollLeft;
  film = data;
  picked.clear();
  showFilm();
  const index = Math.min(Math.max((number || 1) - 1, 0), film.shots.length - 1);
  const s = film.shots[index];
  select(index, !keepStrip, frame >= s.start && frame < s.start + s.duration ? frame : undefined);
  if (keepStrip) $("strip").scrollLeft = stripAt;
}

async function cutAction(body, done) {
  try {
    const data = await post("/api/cuts", body);
    applyFilm(data, data.select);
    cutState(done(data));
  } catch (error) {
    cutState("not done: " + error.message);
  }
}

$("cut-add").addEventListener("click", () => cutAction({ action: "add", frame: frameNow() }, (d) => `cut added at frame ${film.shots[d.select - 1].start}`));
$("cut-remove").addEventListener("click", () => cutAction({ action: "remove", shot: selected + 1 }, () => "cut removed"));
$("cut-merge").addEventListener("click", () => cutAction({ action: "merge", shots: pickedShots().map((i) => i + 1) },
  (d) => `${d.merged} cut${d.merged === 1 ? "" : "s"} removed`));
$("cut-start").addEventListener("click", () => cutAction({ action: "move", shot: selected + 1, frame: frameNow() }, () => "cut moved"));
$("cut-end").addEventListener("click", () => cutAction({ action: "move", shot: selected + 2, frame: frameNow() + 1 }, () => "cut moved"));
$("cut-join").addEventListener("click", () => cutAction({ action: "join", shot: selected + 1 },
  (d) => `${d.merged + 1} shots joined into shot ${d.select}`));

async function step(path, word) {
  try {
    const keep = selected === null ? 1 : selected + 1;
    applyFilm(await post(path, {}), keep);
    cutState(word);
  } catch (error) { cutState(error.message); }
}
$("undo").addEventListener("click", () => step("/api/undo", "undone"));
$("redo").addEventListener("click", () => step("/api/redo", "redone"));
window.addEventListener("keydown", (event) => {
  if (!film || !(event.ctrlKey || event.metaKey) || event.altKey) return;
  // Ctrl+S saves the project, from anywhere on the page
  if (event.key.toLowerCase() === "s" && !event.shiftKey) {
    event.preventDefault();
    if (!document.querySelector("dialog[open]")) saveProject();
    return;
  }
  if (document.querySelector("dialog[open]") || /^(text|number)$/.test(event.target.type || "")) return;
  const key = event.key.toLowerCase();
  if (key === "z" && !event.shiftKey && film.undo) { event.preventDefault(); step("/api/undo", "undone"); }
  else if ((key === "y" || (key === "z" && event.shiftKey)) && film.redo) { event.preventDefault(); step("/api/redo", "redone"); }
  else if (key === "a" && !event.shiftKey && selected !== null) {
    // Ctrl+A with a shot selected picks every shot, for Copy to picked and
    // Analyse. In a text or number box it still selects the text.
    event.preventDefault();
    film.shots.forEach((s, i) => picked.add(i));
    updateStrip(false);
    drawFilmBar();
    cutState(`all ${film.shots.length} shots picked`);
  }
});

// ---- analysing changed shots again ---------------------------------------------
// The shots that wait for Analyse; when none wait, the picked shots (or the
// selected one), to analyse them again at another tuning.
let analysing = false;
const analyseTargets = () => (film.needs_analysis ? null : pickedShots().map((i) => i + 1));
function analyseLabel() {
  const waiting = film.needs_analysis || 0, shots = analyseTargets();
  if (waiting) return `Analyse ${waiting} changed shot${waiting === 1 ? "" : "s"}`;
  if (!shots.length) return "Nothing to analyse";
  return shots.length === 1 ? `Analyse shot ${shots[0]}` : `Analyse ${shots.length} picked shots`;
}
function drawTunings() {
  const kept = localStorage.getItem("dvshot.tuning") || "1";
  $("tuning").innerHTML = Object.entries(film.tunings || {}).map(([id, name]) =>
    `<option value="${id}" ${id === kept ? "selected" : ""}>${name}</option>`).join("");
}
$("tuning").addEventListener("change", () => { try { localStorage.setItem("dvshot.tuning", $("tuning").value); } catch (e) { /* private mode */ } });

// While Analyse runs a window shows how far it is: the percentage of frames
// cm_analyze has measured, and a rough time left. It closes by itself.
const minSec = (s) => (s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);
function showProgress(done, total, started) {
  const percent = total ? Math.min(100, Math.floor(done * 100 / total)) : 0;
  $("analyse-bar").value = percent;
  $("analyse-percent").textContent = `${percent} %`;
  const seconds = (Date.now() - started) / 1000;
  const left = done > 0 && seconds > 2 ? ` - about ${minSec(seconds * (total - done) / done)} left` : "";
  $("analyse-detail").textContent = total ? `frame ${done} of ${total}${left}` : "starting cm_analyze...";
  if (total) cutState(`analysing: ${percent} %`);
}
$("analyse-dialog").addEventListener("cancel", (event) => event.preventDefault());   // Esc does not hide it

// Analysing the whole film again asks first, from Analyse all or with every shot picked (Ctrl+A).
function sureOfAll() {
  const count = film.shots.length, tuning = $("tuning").selectedOptions[0].textContent;
  return confirm(`Analyse all ${count} shots again at ${tuning}?

Every shot's L1, L2 and L3 are replaced; L8 trims made here stay, those the file came with go. ` +
                 "This can take a long time. Undo brings the old analysis back.");
}
$("analyse").addEventListener("click", () => {
  const shots = analyseTargets();
  if (shots && shots.length > 1 && shots.length === film.shots.length && !sureOfAll()) return;
  runAnalyse(shots, $("analyse").textContent);
});
$("analyse-all").addEventListener("click", () => {
  if (!sureOfAll()) return;
  runAnalyse(film.shots.map((s) => s.n), `Analyse all ${film.shots.length} shots`);
});

// shots: shot numbers to analyse, or null for the ones that wait for it
async function runAnalyse(shots, label) {
  analysing = true;
  updateCutTools();
  cutState("analysing...");
  const started = Date.now();
  $("analyse-title").textContent = label.replace(/^Analyse/, "Analysing");
  showProgress(0, 0, started);
  $("analyse-dialog").showModal();
  const watch = setInterval(async () => {
    try {
      const p = await (await fetch("/api/analysis")).json();
      if (analysing && p.running && p.total) showProgress(p.done, p.total, started);
    } catch (error) { /* not important */ }
  }, 500);
  try {
    const data = await post("/api/analyse", shots ? { tuning: Number($("tuning").value), shots }
                                                   : { tuning: Number($("tuning").value) });
    analysing = false;
    applyFilm(data, selected === null ? 1 : selected + 1);
    cutState(`${data.analysed} shot${data.analysed === 1 ? "" : "s"} analysed (${data.tuning}) in ${minSec((Date.now() - started) / 1000)}` +
             (data.trims_dropped ? `; the trims the file came with were taken off ${data.trims_dropped} shot${data.trims_dropped === 1 ? "" : "s"}` : ""));
  } catch (error) {
    analysing = false;
    cutState("not analysed: " + error.message);
    updateCutTools();
  }
  clearInterval(watch);
  $("analyse-dialog").close();
}
