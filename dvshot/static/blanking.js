// Blanking (Level 5), set the way Resolve's output blanking is: Top, Right,
// Bottom and Left are where the picture starts and ends, in pixels of the
// video (Top 280, Right 3840, Bottom 1880, Left 0 on a 2160 frame). Uneven
// edges are fine; the analysis crops each up to even pixels. A shot without
// its own edges shows the bars of its Level 5 shape, else the film's.
//
// Typing moves the outline on the picture at once; Enter, leaving the box or
// the mouse wheel applies the edges to the selected shot (edits to one shot in
// a row are one Undo step). The XML keeps the open area's shape as the shot's
// Level 5; Save writes the edges themselves beside the XML. With no video open
// the frame size is chosen here, so blanking and
// the RPU work from the XML alone.
"use strict";

const EDGES = ["top", "right", "bottom", "left"];
const edgeBox = (edge) => $("blank-" + edge);

// [left, right, top, bottom] bars -> {top, right, bottom, left} edges, and back
function edgesOf(bars, size) {
  const [l, r, t, b] = bars;
  return { top: t, right: size[0] - r, bottom: size[1] - b, left: l };
}
const fmtEdge = (v) => String(Math.round(v * 1000) / 1000);

function typedEdges() {
  const e = {};
  for (const edge of EDGES) {
    const v = Number(edgeBox(edge).value);
    if (edgeBox(edge).value === "" || !Number.isFinite(v)) return null;
    e[edge] = v;
  }
  return e;
}

function updateBlanking() {
  if (!film) return;
  const has = selected !== null && selected < film.shots.length;
  $("blank-note").hidden = has;
  $("blank-body").hidden = !has;
  $("blanking-title").textContent = has ? `Blanking (L5) - shot ${selected + 1}` : "Blanking (L5)";
  if (!has) { drawBlankOverlay(); return; }
  const s = film.shots[selected], size = film.video_size;
  const typing = EDGES.some((edge) => document.activeElement === edgeBox(edge));
  EDGES.forEach((edge) => { edgeBox(edge).disabled = !size; });
  $("blank-check").disabled = !film.video || !size;       // Check needs the frames themselves
  showSizeRow();
  if (!size) {
    $("blank-now").textContent = "No video is open: choose the frame size above to set blanking.";
  } else if (!typing && !blankWaiting) {                // wheel notches still to send keep their values
    const e = edgesOf(s.bars, size);
    EDGES.forEach((edge) => { edgeBox(edge).value = fmtEdge(e[edge]); });
  }
  showOpenArea();
  const several = pickedShots().length > 1;
  $("blank-picked").disabled = !several || !size;
  $("blank-all").disabled = !size;
  $("blank-reset").disabled = !s.own_edges && !s.own_aspect;
  drawBlankOverlay();
}

// With no video the editor cannot know the frame size (the XML holds only
// shapes): the Frame size row asks for it. A video, when open, decides.
function showSizeRow() {
  const row = $("blank-size-row"), size = film.video_size;
  row.hidden = !!film.video;
  if (row.hidden || row.contains(document.activeElement)) return;      // not while it is being chosen
  const value = size ? `${size[0]}x${size[1]}` : "";
  const listed = [...$("blank-size").options].some((o) => o.value === value);
  $("blank-size").value = listed ? value : "other";
  $("blank-size-other").hidden = listed;
  if (!listed && size) { $("blank-width").value = size[0]; $("blank-height").value = size[1]; }
}

async function chooseSize(width, height) {
  try {
    applyFilm(await post("/api/frame_size", { size: [width, height] }), selected === null ? 1 : selected + 1);
    $("blank-state").textContent = `frame size ${width} x ${height}`;
  } catch (error) {
    $("blank-state").textContent = "not set: " + error.message;
    document.activeElement.blur();
    updateBlanking();
  }
  $("blank-state").title = $("blank-state").textContent;
}
$("blank-size").addEventListener("change", () => {
  const value = $("blank-size").value;
  $("blank-size-other").hidden = value !== "other";
  if (value === "other") { $("blank-width").focus(); return; }
  if (value) { const [w, h] = value.split("x").map(Number); $("blank-size").blur(); chooseSize(w, h); }
});
["blank-width", "blank-height"].forEach((id) => $(id).addEventListener("keydown", (event) => {
  if (event.key === "Enter") $("blank-size-use").click();
}));
$("blank-size-use").addEventListener("click", () => {
  const w = Number($("blank-width").value), h = Number($("blank-height").value);
  if (Number.isInteger(w) && Number.isInteger(h)) { $("blank-size-use").blur(); chooseSize(w, h); }
});

// A line under the boxes: what is left of the picture, and where the edges come from
function showOpenArea() {
  const s = film.shots[selected], e = typedEdges(), size = film.video_size;
  if (!size || !e) return;
  const w = e.right - e.left, h = e.bottom - e.top;
  const whose = s.own_edges ? "this shot's own blanking" : s.own_aspect ? "from this shot's Level 5" : "the film's shape";
  $("blank-now").textContent = w > 0 && h > 0
    ? `Picture ${fmtEdge(w)} x ${fmtEdge(h)} (${(w / h).toFixed(2)}), ${whose}` + (s.needs_analysis ? " - waits for Analyse" : "")
    : "Right must be past Left, and Bottom below Top.";
}

// The blanking over the picture, from what is typed in the boxes right now:
// the picture area is outlined and the blanked parts are tinted.
function drawBlankOverlay() {
  const overlay = $("blank-overlay"), frame = $("blank-frame"), picture = $("picture"), box = $("picture-box");
  const e = film && selected !== null ? typedEdges() : null, size = film && film.video_size;
  const show = e && size && $("blank-show").checked && !$("blanking-panel").hidden &&
    picture.style.display !== "none" && picture.naturalWidth > 0;
  if (!show || (e.top <= 0 && e.left <= 0 && e.right >= size[0] && e.bottom >= size[1]) ||
      e.right <= e.left || e.bottom <= e.top) { overlay.hidden = true; return; }
  // The picture is drawn "contain" inside its own element, which can be larger
  // than the box that clips it: measure the element, not the box.
  const w = picture.naturalWidth, h = picture.naturalHeight;
  // Rects are in screen pixels; with an interface size other than 100% (CSS
  // zoom) the overlay's own pixels differ, by the box's width over its rect's.
  const br = box.getBoundingClientRect(), k = br.width ? box.offsetWidth / br.width : 1;
  const raw = picture.getBoundingClientRect();
  const pr = { left: (raw.left - br.left) * k, top: (raw.top - br.top) * k, width: raw.width * k, height: raw.height * k };
  const scale = Math.min(pr.width / w, pr.height / h);
  const left = pr.left - box.clientLeft + (pr.width - w * scale) / 2;
  const top = pr.top - box.clientTop + (pr.height - h * scale) / 2;
  const sx = (w * scale) / size[0], sy = (h * scale) / size[1];     // video pixels -> layout pixels
  // the frame clips the red: only the blanked part of the picture is tinted
  Object.assign(frame.style, { left: `${left}px`, top: `${top}px`, width: `${w * scale}px`, height: `${h * scale}px` });
  Object.assign(overlay.style, {
    left: `${e.left * sx}px`, top: `${e.top * sy}px`,
    width: `${(e.right - e.left) * sx}px`, height: `${(e.bottom - e.top) * sy}px`,
  });
  overlay.hidden = false;
}

async function setBlanking(shots, edges) {
  try {
    const data = await post("/api/blanking", { shots, edges });
    const keep = selected;
    applyFilm(data, keep === null ? data.select : keep + 1, shots !== null && (shots === "all" || shots.length > 1));
    const count = shots === "all" ? film.shots.length : shots.length;
    const what = edges === null ? "back to the film's shape" : "blanking set";
    $("blank-state").textContent = `${count === 1 ? "shot " + (keep + 1) : count + " shots"}: ${what}` +
      (data.changed ? `, ${data.changed} waiting for Analyse` : "");
    $("blank-state").title = $("blank-state").textContent;
  } catch (error) {
    // say which edges were refused: the boxes go back to the shot's own, which
    // are fine, so a bare "not set" beside them read as if they were refused
    const tried = edges ? ` (top ${fmtEdge(edges.top)}, right ${fmtEdge(edges.right)}, bottom ${fmtEdge(edges.bottom)}, left ${fmtEdge(edges.left)})` : "";
    $("blank-state").textContent = `not set${tried}: ${error.message} The boxes show the shot's edges again.`;
    $("blank-state").title = $("blank-state").textContent;
    updateBlanking();                                    // back to the shot's real edges
  }
}

// One request at a time: wheel notches that come faster than the replies are
// sent together, as the latest edges, when the request before them is back.
let blankBusy = false, blankWaiting = false;
async function applyTyped() {
  if (blankBusy) { blankWaiting = true; return; }
  const e = typedEdges();
  if (!e || selected === null) return;
  blankBusy = true;
  await setBlanking([selected + 1], e);
  blankBusy = false;
  if (blankWaiting) { blankWaiting = false; applyTyped(); }
}
EDGES.forEach((edge) => {
  const input = edgeBox(edge);
  input.addEventListener("input", () => { showOpenArea(); drawBlankOverlay(); });
  input.addEventListener("change", applyTyped);
  input.addEventListener("keydown", (event) => { if (event.key === "Enter") input.blur(); });
  // the wheel steps the edge by 1 pixel a notch (10 with Shift), like the trim
  // boxes, and like them only once the box is clicked
  input.addEventListener("wheel", (event) => {
    const amount = Math.abs(event.deltaY) >= Math.abs(event.deltaX) ? event.deltaY : event.deltaX;
    if (!amount || input.disabled || document.activeElement !== input) return;
    event.preventDefault();
    input.value = fmtEdge(Number(input.value) - Math.sign(amount) * (event.shiftKey ? 10 : 1));
    showOpenArea(); drawBlankOverlay();
    applyTyped();
  }, { passive: false });
});
$("blank-reset").addEventListener("click", () => { if (selected !== null) setBlanking([selected + 1], null); });
$("blank-picked").addEventListener("click", () => {
  const e = typedEdges(); if (e) setBlanking(pickedShots().map((i) => i + 1), e);
});
$("blank-all").addEventListener("click", () => { const e = typedEdges(); if (e) setBlanking("all", e); });
$("blank-show").addEventListener("change", drawBlankOverlay);
$("picture").addEventListener("load", drawBlankOverlay);
new ResizeObserver(drawBlankOverlay).observe($("picture-box"));
new MutationObserver(drawBlankOverlay).observe($("blanking-panel"), { attributes: true, attributeFilter: ["hidden"] });
