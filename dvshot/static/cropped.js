// A video that was cropped before it was opened (cropped.py), e.g. 3840 x 1600
// of a 3840 x 2160 film. The editor asks once what an export is for: the full
// frame, with the bars put back (the choice it starts on), or
// the cropped picture. The Blanking window says which, and can change it.
// Everything else on the page stays in pixels of the video.
"use strict";

const barBoxes = () => [...document.querySelectorAll("#cropped-bars input")];
const chosenCrop = () => document.querySelector("#cropped-dialog input[name=cropped]:checked").value;
const by = (size) => `${size[0]} x ${size[1]}`;

function showCropped() {
  const c = film.cropped, line = $("blank-cropped");
  line.hidden = !c;
  if (!c) return;
  const [l, r, t, b] = c.removed;
  line.querySelector("span").textContent = c.choice === "video" ? `Export is for this cropped video, ${by(c.video)}.`
    : `Export is for ${by(c.full)}, with the cropped bars put back (top ${t}, bottom ${b}` + (l || r ? `, left ${l}, right ${r}).` : ").");
  if (c.ask && !$("cropped-dialog").open) askCropped();
}

function askCropped() {
  const c = film.cropped;
  $("cropped-what").textContent = `The video is ${by(c.video)}. It looks cropped from ${by(c.full)}.`;
  $("cropped-full").textContent = `The full ${by(c.full)} frame: the bars are put back`;
  $("cropped-video").textContent = `This cropped ${by(c.video)} picture: no bars added`;
  document.querySelector(`#cropped-dialog input[value=${c.choice}]`).checked = true;
  for (const box of barBoxes()) {
    const bar = Number(box.dataset.bar);
    box.value = c.removed[bar];
    box.closest("label").hidden = bar < 2 ? c.full[0] === c.video[0] : c.full[1] === c.video[1];
  }
  $("cropped-source").textContent = c.known ? "" : "The same on both sides is a guess: correct it if the film's bars are uneven.";
  $("cropped-cut").hidden = !c.cut;
  $("cropped-cut").textContent = c.cut ? `${c.cut === 1 ? "1 shot has" : c.cut + " shots have"} picture outside this crop ` +
    `(first: shot ${c.first_cut}). Analyse cannot measure what is missing: use the uncropped video for this film.` : "";
  $("cropped-error").hidden = true;
  showBarBoxes();
  $("cropped-dialog").showModal();
}

function showBarBoxes() { barBoxes().forEach((box) => { box.disabled = chosenCrop() !== "full"; }); }
document.querySelectorAll("#cropped-dialog input[name=cropped]").forEach((radio) => radio.addEventListener("change", showBarBoxes));

// one bar typed: the other side gets the rest of what is missing
barBoxes().forEach((box) => box.addEventListener("input", () => {
  const c = film.cropped, bar = Number(box.dataset.bar), other = bar ^ 1, axis = bar < 2 ? 0 : 1;
  const rest = c.full[axis] - c.video[axis] - Number(box.value);
  if (box.value !== "" && rest >= 0) barBoxes().find((b) => Number(b.dataset.bar) === other).value = rest;
}));

$("cropped-ok").addEventListener("click", async () => {
  const body = { choice: chosenCrop() };
  if (body.choice === "full") {
    body.removed = [0, 0, 0, 0];
    barBoxes().forEach((box) => { body.removed[Number(box.dataset.bar)] = box.value === "" ? -1 : Number(box.value); });
  }
  try {
    const data = await post("/api/cropped", body);
    $("cropped-dialog").close();
    if (selected === null) { film = data; showFilm(); } else applyFilm(data, selected + 1, true);
  } catch (error) {
    $("cropped-error").textContent = error.message;
    $("cropped-error").hidden = false;
  }
});
// The question stays until it is answered. (Esc on a page nobody clicked yet
// closes a dialog even when "cancel" is refused, so it is opened again.)
$("cropped-dialog").addEventListener("cancel", (event) => { if (film.cropped && film.cropped.ask) event.preventDefault(); });
$("cropped-dialog").addEventListener("close", () => { if (film.cropped && film.cropped.ask) askCropped(); });
$("blank-cropped").querySelector("button").addEventListener("click", askCropped);
