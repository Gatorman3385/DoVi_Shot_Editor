// Check blanking: the selected shot's frame straight from the
// video, at full size and with no mapping, its dark parts lifted the way
// DoVi_Scripts' manual L5 check does (AvsPmod, Levels gamma 2.5), so a dark
// picture edge stands out from the black bars. The wheel zooms around the
// pointer, dragging moves the picture, Fit and 1:1 set the zoom. The edges are
// drawn as lines; the chosen edge moves 1 pixel per arrow key (10 with Shift)
// through the Blanking window's boxes, so it is applied and undone exactly as
// typing there is. Top / Bottom move with Up / Down, Left / Right with Left /
// Right. Choosing an edge brings it into view.
"use strict";

const cv = { frame: 0, scale: 1, x: 0, y: 0, width: 0, height: 0, edge: "top", asked: 0, url: null };

function checkShot() { return film.shots[selected]; }

function openCheck() {
  if (!film || selected === null || !film.video) return;
  const s = checkShot();
  cv.frame = s.start;
  cv.width = 0;
  $("check-title").textContent = `Check blanking - shot ${s.n}`;
  $("check-dialog").showModal();
  loadCheckFrame();
  $("check-view").focus();
}

async function loadCheckFrame() {
  const s = checkShot(), gamma = Number($("check-gamma").value), asked = ++cv.asked;
  $("check-gamma-value").textContent = gamma.toFixed(1);
  $("check-frame").textContent = `frame ${cv.frame} (${cv.frame - s.start + 1} of ${s.duration})`;
  $("check-note").textContent = "loading...";
  try {
    const reply = await fetch(`/api/raw_frame?frame=${cv.frame}&gamma=${gamma}`);
    if (!reply.ok) throw new Error((await reply.json().catch(() => ({}))).error || reply.statusText);
    const blob = await reply.blob();
    if (asked !== cv.asked) return;                // a newer frame was asked for meanwhile
    if (cv.url) URL.revokeObjectURL(cv.url);
    cv.url = URL.createObjectURL(blob);
    const picture = $("check-picture");
    picture.src = cv.url;
    await picture.decode();
    const first = !cv.width;
    cv.width = picture.naturalWidth; cv.height = picture.naturalHeight;
    if (first) fitCheck();
    drawCheck();
    $("check-note").textContent = `${cv.width} x ${cv.height}, straight from the video, lifted with gamma ${gamma.toFixed(1)}. ` +
      "Wheel: zoom. Drag: move. Arrow keys: move the chosen edge 1 pixel (Shift: 10).";
  } catch (error) {
    if (asked === cv.asked) $("check-note").textContent = "No picture: " + error.message;
  }
}

function fitCheck() {
  const view = $("check-view").getBoundingClientRect();
  cv.scale = Math.min(view.width / cv.width, view.height / cv.height);
  cv.x = (view.width - cv.width * cv.scale) / 2;
  cv.y = (view.height - cv.height * cv.scale) / 2;
  drawCheck();
}

function zoomCheck(scale, px, py) {
  const view = $("check-view").getBoundingClientRect();
  if (px === undefined) { px = view.width / 2; py = view.height / 2; }
  const fit = Math.min(view.width / cv.width, view.height / cv.height);
  scale = Math.min(Math.max(scale, Math.min(fit, 1)), 32);
  const ix = (px - cv.x) / cv.scale, iy = (py - cv.y) / cv.scale;   // the picture point under the pointer stays put
  cv.scale = scale;
  cv.x = px - ix * scale; cv.y = py - iy * scale;
  drawCheck();
}

// The edge lines, in picture pixels: from the Blanking window's boxes, so a
// typed or stepped value shows at once.
function drawCheck() {
  if (!cv.width) return;
  $("check-stage").style.transform = `translate(${cv.x}px, ${cv.y}px) scale(${cv.scale})`;
  $("check-stage").style.width = cv.width + "px";
  $("check-stage").style.height = cv.height + "px";
  $("check-picture").style.imageRendering = cv.scale >= 2 ? "pixelated" : "auto";
  const e = typedEdges(), thin = 1 / cv.scale;
  document.querySelectorAll(".check-line").forEach((line) => {
    const edge = line.dataset.edge, across = edge === "top" || edge === "bottom";
    line.hidden = !e;
    if (!e) return;
    line.classList.toggle("chosen", edge === cv.edge);
    Object.assign(line.style, across
      ? { left: "0px", width: cv.width + "px", top: e[edge] + "px", height: "0px", borderTopWidth: (edge === cv.edge ? 2 : 1) * thin + "px", borderLeftWidth: "0px" }
      : { top: "0px", height: cv.height + "px", left: e[edge] + "px", width: "0px", borderLeftWidth: (edge === cv.edge ? 2 : 1) * thin + "px", borderTopWidth: "0px" });
  });
  $("check-edges").textContent = e ? `Top ${e.top}  Right ${e.right}  Bottom ${e.bottom}  Left ${e.left}` : "";
}

// Choosing an edge brings it into view, zoomed in to at least 4x.
function goToEdge(edge) {
  cv.edge = edge;
  document.querySelectorAll("#check-edge-buttons button").forEach((b) => b.classList.toggle("on", b.dataset.edge === edge));
  const e = typedEdges();
  if (!e || !cv.width) return drawCheck();
  const view = $("check-view").getBoundingClientRect();
  cv.scale = Math.max(cv.scale, 4);
  const ix = edge === "left" || edge === "right" ? e[edge] : cv.width / 2;
  const iy = edge === "top" || edge === "bottom" ? e[edge] : cv.height / 2;
  cv.x = view.width / 2 - ix * cv.scale; cv.y = view.height / 2 - iy * cv.scale;
  drawCheck();
}

function stepEdge(amount) {
  const input = edgeBox(cv.edge);
  if (input.disabled) return;
  input.value = fmtEdge(Number(input.value) + amount);
  showOpenArea(); drawBlankOverlay();
  applyTyped();                                     // the same request as the boxes: one Undo step per run
  drawCheck();
}

$("blank-check").addEventListener("click", openCheck);
$("check-close").addEventListener("click", () => $("check-dialog").close());
$("check-dialog").addEventListener("close", () => { cv.asked += 1; });
$("check-fit").addEventListener("click", fitCheck);
$("check-one").addEventListener("click", () => zoomCheck(1));
$("check-gamma").addEventListener("change", loadCheckFrame);
$("check-gamma").addEventListener("input", () => { $("check-gamma-value").textContent = Number($("check-gamma").value).toFixed(1); });
$("check-prev").addEventListener("click", () => stepCheckFrame(-1));
$("check-next").addEventListener("click", () => stepCheckFrame(1));
document.querySelectorAll("#check-edge-buttons button").forEach((b) => b.addEventListener("click", () => { goToEdge(b.dataset.edge); $("check-view").focus(); }));

function stepCheckFrame(amount) {
  const s = checkShot();
  const frame = Math.min(Math.max(cv.frame + amount, s.start), s.start + s.duration - 1);
  if (frame === cv.frame) return;
  cv.frame = frame;
  loadCheckFrame();
}

$("check-view").addEventListener("wheel", (event) => {
  if (!cv.width) return;
  event.preventDefault();
  const r = $("check-view").getBoundingClientRect();
  zoomCheck(cv.scale * (event.deltaY < 0 ? 1.25 : 0.8), event.clientX - r.left, event.clientY - r.top);
}, { passive: false });

let checkDrag = null;
$("check-view").addEventListener("pointerdown", (event) => {
  checkDrag = { x: event.clientX - cv.x, y: event.clientY - cv.y };
  $("check-view").setPointerCapture(event.pointerId);
});
$("check-view").addEventListener("pointermove", (event) => {
  if (!checkDrag) return;
  cv.x = event.clientX - checkDrag.x; cv.y = event.clientY - checkDrag.y;
  drawCheck();
});
$("check-view").addEventListener("pointerup", () => { checkDrag = null; });

$("check-view").addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  const across = cv.edge === "top" || cv.edge === "bottom";
  const move = across ? { ArrowUp: -1, ArrowDown: 1 }[event.key] : { ArrowLeft: -1, ArrowRight: 1 }[event.key];
  if (move) stepEdge(move * (event.shiftKey ? 10 : 1));
  else if (event.key === "PageUp" || event.key === "PageDown") stepCheckFrame((event.key === "PageDown" ? 1 : -1) * (event.shiftKey ? 10 : 1));
  else if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(event.key)) { /* the other direction: nothing */ }
  else return;
  event.preventDefault();
});
new ResizeObserver(() => { if ($("check-dialog").open && cv.width) drawCheck(); }).observe($("check-view"));
