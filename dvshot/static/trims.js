// Trims window: sliders for the selected shot, sent to the editor as you move
// them; the picture is re-made with the new values. Uses film, selected, $,
// drawRows, drawDetail, requestPicture from app.js.
"use strict";

// name in the file, label on the page. The page order follows the trims page
// the user knows (Lift, Gamma, Gain, ...); the order in the XML is different
// and is handled by the editor, not here.
const PRIMARY = [
  ["lift", "Lift"], ["gamma", "Gamma"], ["gain", "Gain"],
  ["saturation_gain", "Saturation Gain"], ["chroma_weight", "Chroma Weight"], ["tone_detail", "Tone Detail"],
  ["mid_contrast_bias", "Mid Contrast Bias"], ["highlight_clipping", "Highlight Clipping"],
];
const COLOURS = ["Red", "Yellow", "Green", "Cyan", "Blue", "Magenta"];
const controls = [];     // { key, read(shot, target), write(payload, value) }

function addControl(holder, key, label, read, write) {
  // read(shot, target, trims) gets this control's value out of one set of trims
  const row = document.createElement("div");
  row.className = "trim-row";
  row.innerHTML = `<label title="Double-click to restore the source value">${label}</label>
    <input type="range" min="-1" max="1" step="0.001" value="0" data-key="${key}">
    <input type="number" min="-1" max="1" step="0.001" value="0" data-key="${key}">`;
  $(holder).appendChild(row);
  const [name, slider, box] = row.children;
  const control = { key, slider, box, read, write, source: 0 };
  const changed = (from) => {
    if (slider.disabled) return;                       // a locked shot (CM v2.9, before Analyse)
    let value = Number(from.value);
    if (!Number.isFinite(value)) return;
    value = Math.min(1, Math.max(-1, value));
    slider.value = value;
    if (from !== box) box.value = value.toFixed(3);
    queueTrim(control, value);
  };
  slider.addEventListener("input", () => changed(slider));
  box.addEventListener("change", () => { changed(box); box.value = Number(slider.value).toFixed(3); });
  name.addEventListener("dblclick", () => { slider.value = control.source; changed(slider); });
  // The wheel over the number box steps it: 0.01 a notch, 0.001 with Shift
  // (Shift turns the wheel sideways in the browser, so either direction counts).
  // Only once the box is clicked: scrolling the page over it changed trims by
  // accident; unclicked, the wheel scrolls the page.
  box.addEventListener("wheel", (event) => {
    const amount = Math.abs(event.deltaY) >= Math.abs(event.deltaX) ? event.deltaY : event.deltaX;
    if (!amount || document.activeElement !== box) return;
    event.preventDefault();                       // no page scroll, no second step from the browser itself
    const step = event.shiftKey ? 0.001 : 0.01;
    box.value = (Math.round((Number(slider.value) - Math.sign(amount) * step) * 1000) / 1000).toFixed(3);
    changed(box);
    box.value = Number(slider.value).toFixed(3);
  }, { passive: false });
  controls.push(control);
}

addControl("analysis-sliders", "mid_tone_offset", "Mid Tone Offset",
  (shot, target, trims) => (trims === shot.source_trims ? 0 : shot.mid_tone_offset),
  (payload, value) => { payload.mid_tone_offset = value; });
PRIMARY.forEach(([key, label]) => addControl("primary-sliders", key, label,
  (shot, target, trims) => trims[target][key], (payload, value) => { payload.trims[key] = value; }));
["saturation", "hue"].forEach((kind) => COLOURS.forEach((colour, index) =>
  addControl(kind + "-sliders", `${kind}-${index}`, colour,
    (shot, target, trims) => trims[target][kind][index],
    (payload, value, shot, target) => {
      payload.trims[kind] = payload.trims[kind] || shot.trims[target][kind].slice();
      payload.trims[kind][index] = value;
    })));

const trimTarget = () => $("trim-target").value;

// Fill the window from the selected shot. Each control also remembers the
// value in the source file, for the double-click restore.
function showTrims() {
  if (selected === null) return;
  const shot = film.shots[selected], target = trimTarget();
  $("trims-note").hidden = true; $("trims-body").hidden = false; $("reset-shot").disabled = false;
  $("trims-title").textContent = "Trims - shot " + shot.n;
  $("l1-min").textContent = shot.pq[0].toFixed(3);
  $("l1-avg").textContent = shot.pq[1].toFixed(3);
  $("l1-max").textContent = shot.pq[2].toFixed(3);
  controls.forEach((control) => {
    const value = control.read(shot, target, shot.trims);
    control.source = control.read(shot, target, shot.source_trims);
    control.slider.value = value;
    control.box.value = Number(value).toFixed(3);
  });
  $("trim-state").textContent = shot.edited ? "edited" : "as in the source file";
  // A stand-in shot (converted CM v2.9, or a new film from madVR cuts) is locked until Analyse; any other shot waiting
  // for Analyse can be trimmed, with a reminder.
  const wait = $("trims-wait");
  wait.hidden = !shot.trims_locked && !shot.needs_analysis;
  wait.className = shot.trims_locked ? "locked" : "muted";
  wait.textContent = shot.trims_locked ? film.lock_note
    : "This shot waits for Analyse. Trims made now are judged on its old analysis; re-analysing keeps trims made here (not those the file came with) but changes the picture under them.";
  const own = shot.own_frames[target];                 // a change on the shot does not reach these
  $("trims-own").hidden = !own;
  $("trims-own").textContent = own ? `${own} of this shot's ${shot.duration} frames have their own trims from the file. Trims set here do not reach them.` : "";
  controls.forEach((control) => { control.slider.disabled = control.box.disabled = !!shot.trims_locked; });
}

// One request at a time; while one is on its way, later moves are merged and
// sent together when it returns, so the newest values always win.
let trimBusy = false, trimPending = null;
function queueTrim(control, value) {
  const shot = film.shots[selected], target = trimTarget();
  if (!trimPending || trimPending.shot !== shot.n || trimPending.target !== Number(target)) {
    trimPending = { shot: shot.n, target: Number(target), trims: {} };
  }
  control.write(trimPending, value, shot, target);
  if (!trimBusy) sendTrim();
}

async function post(path, body) {
  const reply = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error || "request failed");
  return data;
}

async function sendTrim() {
  const payload = trimPending; trimPending = null; trimBusy = true;
  if (!Object.keys(payload.trims).length) delete payload.trims;
  try {
    applyReply(await post("/api/trim", payload));
    $("trim-state").textContent = "edited";
  } catch (error) {
    $("trim-state").textContent = "not applied: " + error.message;
  }
  trimBusy = false;
  if (trimPending) sendTrim();
}

function applyReply(data) {
  film.shots[data.shot.n - 1] = data.shot;
  showSaveState(data);
  drawRows(); drawGraph(); updateStrip(false); drawFilmBar();
  if (selected === data.shot.n - 1) {
    drawDetail();
    $("l1-min").textContent = data.shot.pq[0].toFixed(3);
    $("l1-avg").textContent = data.shot.pq[1].toFixed(3);
    $("l1-max").textContent = data.shot.pq[2].toFixed(3);
    if (film.video) requestPicture();
  }
}

// Save project keeps the film without writing an XML; Export
// writes the XML and RPUs. Either one counts as saved.
function showSaveState(state) {
  $("save-state").textContent = state.unsaved ? "unsaved changes" : (state.saved_to || state.project ? "saved" : "");
  $("save-project").disabled = !state.unsaved;
  $("save").disabled = false;
  if ("undo" in state) {                       // how many steps Undo and Redo have, how many shots wait for analysis
    Object.assign(film, { undo: state.undo, redo: state.redo, needs_analysis: state.needs_analysis });
    if (window.updateCutTools) updateCutTools();
  }
}

$("reset-shot").addEventListener("click", async () => {
  if (selected === null) return;
  try {
    applyReply(await post("/api/reset", { shot: film.shots[selected].n }));
    showTrims();
  } catch (error) { $("trim-state").textContent = "not reset: " + error.message; }
});

$("save").addEventListener("click", async () => {
  const note = $("save-result");
  note.hidden = false;
  try {
    const data = await post("/api/save", {});
    showSaveState(data);
    const bad = data.validation.ok === false || (data.rpu && data.rpu.ok === false);
    note.className = bad ? "bad" : "good";
    note.textContent = `Saved to ${data.path}  -  ${data.validation.message}` +
      (data.l2 ? `  -  ${data.l2.message}` : "") +
      (data.rpu ? `  -  ${data.rpu.message}` : "") + (data.note ? `  -  ${data.note}` : "");
    if (!bad && (data.note || (data.rpu && data.rpu.ok === null) || (data.l2 && !data.l2.ok))) note.className = "warn";
  } catch (error) {
    note.className = "bad";
    note.textContent = "Not saved: " + error.message;
  }
});

async function saveProject() {
  const note = $("save-result");
  note.hidden = false;
  try {
    const data = await post("/api/save_project", {});
    showSaveState(data);
    note.className = "good";
    note.textContent = `Project saved to ${data.path}` +
      (film.needs_analysis ? `  -  ${film.needs_analysis} shot${film.needs_analysis === 1 ? "" : "s"} still wait for Analyse` : "");
  } catch (error) {
    note.className = "bad";
    note.textContent = "Project not saved: " + error.message;
  }
}
$("save-project").addEventListener("click", saveProject);

// The two target boxes (picture and trims) always show the same target.
document.querySelectorAll(".target-select").forEach((box) => box.addEventListener("change", () => {
  document.querySelectorAll(".target-select").forEach((other) => { other.value = box.value; });
  showTrims();
  if (selected !== null && film.video) requestPicture();
}));

window.addEventListener("beforeunload", (event) => { if (!leaving && film && !$("save-project").disabled) event.preventDefault(); });
