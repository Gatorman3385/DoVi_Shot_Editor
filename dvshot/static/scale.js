// Interface size. The page is laid out for a window of about 1900 x 950.
// In a smaller window the whole interface is drawn smaller, down to 75 %, so
// it still fits; below that the windows rearrange instead (see the @container
// rules in style.css). A fixed size can be chosen in Settings.
"use strict";

const DESIGN_WIDTH = 1900, DESIGN_HEIGHT = 950, SMALLEST = 0.75;
let uiScale = 1;                           // 1 = text and controls at their normal size

function chosenScale() {
  try { return localStorage.getItem("dvshot.scale") || "auto"; } catch (e) { return "auto"; }
}

function fitInterface() {
  const chosen = Number(chosenScale());
  const fit = Math.min(window.innerWidth / DESIGN_WIDTH, window.innerHeight / DESIGN_HEIGHT);
  const scale = chosen >= 0.5 && chosen <= 2 ? chosen : Math.round(Math.min(1, Math.max(SMALLEST, fit)) * 100) / 100;
  uiScale = scale;
  document.body.style.zoom = String(scale);
  // the height of the window in the page's own (scaled) pixels, for sizes that depend on it
  document.documentElement.style.setProperty("--view", (window.innerHeight / scale).toFixed(1) + "px");
  window.dispatchEvent(new Event("dvshot-scale"));
}

// Canvases are drawn at the screen's real pixels: the display's own ratio times the interface size.
const pixelRatio = () => (window.devicePixelRatio || 1) * uiScale;

fitInterface();
window.addEventListener("resize", fitInterface);
