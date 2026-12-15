// Scopes: waveform, RGB waveform, parade, vectorscope and histogram of the
// picture on show. They measure the mapped picture for the chosen target (its
// 8-bit picture, #scope-picture, also when the window shows HDR), with the scale written the
// 10-bit way (0-1023) like Resolve, or in nits: the marks then sit where each
// brightness falls on the picture's own curve (PQ for an HDR target and for the
// original frame, BT.1886 for the 100-nit target); the traces do not move.
// The black bars are left out unless "Full frame" is ticked, so they do not
// pile up at zero.
"use strict";

(() => {
  const SAMPLE = 480;                       // the picture is measured at this width: plenty for a scope
  const canvas = $("scope"), picture = $("picture"), source = $("scope-picture");
  let pixels = null;                        // { data, width, height } of the measured area

  function measure() {
    pixels = null;
    if (!source.naturalWidth || picture.style.display === "none") return;
    const w = SAMPLE, h = Math.max(Math.round(SAMPLE * source.naturalHeight / source.naturalWidth), 1);
    const work = document.createElement("canvas");
    work.width = w; work.height = h;
    const c = work.getContext("2d", { willReadFrequently: true });
    c.drawImage(source, 0, 0, w, h);
    // the picture's own area inside the frame, from the film's aspect ratios
    let x = 0, y = 0, aw = w, ah = h;
    if (!$("scope-full").checked && film && film.image_aspect > 0) {
      const frame = w / h;
      if (film.image_aspect > frame) { ah = Math.round(w / film.image_aspect); y = Math.round((h - ah) / 2); }
      else if (film.image_aspect < frame) { aw = Math.round(h * film.image_aspect); x = Math.round((w - aw) / 2); }
    }
    pixels = { data: c.getImageData(x, y, aw, ah).data, width: aw, height: ah };
  }

  // Nits marks: [nits, height 0..1] on the curve of the picture on show.
  const PQ_MARKS = [0, 1, 10, 100, 400, 1000, 4000, 10000], SDR_MARKS = [0, 1, 10, 25, 50, 100];
  function pqCode(nits) {
    const m1 = 2610 / 16384, m2 = 2523 / 32, c1 = 3424 / 4096, c2 = 2413 / 128, c3 = 2392 / 128;
    const y = Math.pow(Math.max(nits, 0) / 10000, m1);
    return Math.pow((c1 + c2 * y) / (1 + c3 * y), m2);
  }
  function nitsMarks() {
    const t = film && film.targets.find((x) => x.id === Number($("target").value));
    const pq = !$("tone-mapping").checked || !t || /2084/.test(t.name) || (!/1886/.test(t.name) && t.peak > 100);
    if (pq) return PQ_MARKS.map((n) => [n, pqCode(n)]);
    const peak = t.peak, black = Math.max(t.min || 0, 0), g = 1 / 2.4;    // BT.1886 with the target's own black and peak
    const span = Math.pow(peak, g) - Math.pow(black, g), a = Math.pow(span, 2.4), b = Math.pow(black, g) / span;
    return SDR_MARKS.filter((n) => n <= peak).map((n) => [n, Math.min(Math.max(Math.pow(Math.max(n, black) / a, g) - b, 0), 1)]);
  }
  const marks = () => $("scope-nits").checked
    ? nitsMarks()
    : [0, 128, 256, 384, 512, 640, 768, 896, 1023].map((v) => [v, v / 1023]);

  // A trace is counted into a small picture (cols x 256), then stretched.
  function trace(cols, fill) {
    const image = new ImageData(cols, 256);
    const count = new Float32Array(cols * 256 * 3);
    fill((col, value, channel) => { count[((255 - value) * cols + col) * 3 + channel] += 1; });
    const gain = Number($("scope-gain").value) * 255 / Math.max(pixels.height / 24, 1);
    for (let i = 0, o = 0; i < count.length; i += 3, o += 4) {
      image.data[o] = Math.min(count[i] * gain, 255);
      image.data[o + 1] = Math.min(count[i + 1] * gain, 255);
      image.data[o + 2] = Math.min(count[i + 2] * gain, 255);
      image.data[o + 3] = 255;
    }
    const work = document.createElement("canvas");
    work.width = cols; work.height = 256;
    work.getContext("2d").putImageData(image, 0, 0);
    return work;
  }

  const luma = (r, g, b) => Math.min(Math.round(0.2126 * r + 0.7152 * g + 0.0722 * b), 255);

  function draw() {
    const width = canvas.clientWidth, height = canvas.clientHeight;
    if (!width || !height) return;
    const ratio = pixelRatio();
    canvas.width = width * ratio; canvas.height = height * ratio;
    const c = canvas.getContext("2d");
    c.scale(ratio, ratio);
    c.fillStyle = "#000"; c.fillRect(0, 0, width, height);
    const kind = $("scope-kind").value;
    $("scope-note").textContent = pixels ? "" : "No picture to measure.";
    const left = kind === "vector" ? 0 : 38, top = 6, bottom = 6;
    const boxW = width - left - 6, boxH = height - top - bottom;
    c.font = "11px Segoe UI, sans-serif";

    if (kind === "vector") {
      const size = Math.min(boxW, boxH), cx = width / 2, cy = top + boxH / 2, radius = size / 2;
      if (pixels) {
        const image = new ImageData(256, 256), count = new Float32Array(256 * 256), d = pixels.data;
        for (let i = 0; i < d.length; i += 4) {
          const yy = 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2];
          const cb = (d[i + 2] - yy) / 1.8556, cr = (d[i] - yy) / 1.5748;          // BT.709, each -127.5..127.5
          count[Math.round(127.5 - cr) * 256 + Math.round(127.5 + cb)] += 1;
        }
        const gain = Number($("scope-gain").value) * 4000 / (d.length / 4);
        for (let i = 0; i < count.length; i += 1) {
          const v = Math.min(count[i] * gain * 255, 255);
          image.data.set([v, v, v, 255], i * 4);
        }
        const work = document.createElement("canvas");
        work.width = work.height = 256;
        work.getContext("2d").putImageData(image, 0, 0);
        c.imageSmoothingEnabled = true;
        c.drawImage(work, cx - radius, cy - radius, size, size);
      }
      c.strokeStyle = "#555"; c.lineWidth = 1;
      c.beginPath(); c.arc(cx, cy, radius - 1, 0, Math.PI * 2); c.stroke();
      c.beginPath(); c.moveTo(cx - radius, cy); c.lineTo(cx + radius, cy); c.moveTo(cx, cy - radius); c.lineTo(cx, cy + radius); c.stroke();
      // where fully saturated 75 % colours sit
      [["R", 255, 0, 0], ["Yl", 255, 255, 0], ["G", 0, 255, 0], ["Cy", 0, 255, 255], ["B", 0, 0, 255], ["Mg", 255, 0, 255]].forEach(([name, r, g, b]) => {
        const yy = 0.2126 * r + 0.7152 * g + 0.0722 * b;
        const px = cx + ((b - yy) / 1.8556) * 0.75 / 127.5 * radius, py = cy - ((r - yy) / 1.5748) * 0.75 / 127.5 * radius;
        c.strokeStyle = `rgb(${r},${g},${b})`; c.strokeRect(px - 4, py - 4, 8, 8);
        c.fillStyle = "#888"; c.fillText(name, px + 7, py + 4);
      });
      return;
    }

    // the scale on the left: 0-1023, or nits where they fall
    c.textAlign = "right";
    for (const [label, at] of marks()) {
      const y = Math.round(top + boxH * (1 - at)) + 0.5;
      c.strokeStyle = "#3a3320"; c.beginPath(); c.moveTo(left, y); c.lineTo(left + boxW, y); c.stroke();
      c.fillStyle = "#b9953c"; c.fillText(String(label), left - 5, Math.min(Math.max(y + 4, 10), height - 2));
    }
    c.textAlign = "left";
    if (!pixels) return;
    const d = pixels.data, w = pixels.width;
    c.imageSmoothingEnabled = true;
    c.globalCompositeOperation = "lighter";

    if (kind === "waveform" || kind === "rgb") {
      const cols = Math.min(w, 480);
      c.drawImage(trace(cols, (put) => {
        for (let i = 0, p = 0; i < d.length; i += 4, p += 1) {
          const col = Math.floor((p % w) * cols / w);
          if (kind === "rgb") { put(col, d[i], 0); put(col, d[i + 1], 1); put(col, d[i + 2], 2); }
          else { const v = luma(d[i], d[i + 1], d[i + 2]); put(col, v, 0); put(col, v, 1); put(col, v, 2); }
        }
      }), left, top, boxW, boxH);
    } else if (kind === "parade") {
      const cols = Math.min(w, 240), part = boxW / 3;
      [0, 1, 2].forEach((channel) => {
        c.drawImage(trace(cols, (put) => {
          for (let i = 0, p = 0; i < d.length; i += 4, p += 1) put(Math.floor((p % w) * cols / w), d[i + channel], channel);
        }), left + part * channel + 2, top, part - 4, boxH);
      });
    } else {                                   // histogram: how many pixels at each level, red, green, blue
      const bins = [new Float32Array(256), new Float32Array(256), new Float32Array(256)];
      for (let i = 0; i < d.length; i += 4) { bins[0][d[i]] += 1; bins[1][d[i + 1]] += 1; bins[2][d[i + 2]] += 1; }
      // the tallest column that is not pure black or pure white sets the height
      const peak = Math.max(...bins.map((b) => Math.max(...b.subarray(1, 255))), 1);
      ["#ff3b3b", "#35d24a", "#4a7dff"].forEach((colour, channel) => {
        c.fillStyle = colour; c.globalAlpha = 0.8;
        c.beginPath(); c.moveTo(left, top + boxH);
        for (let v = 0; v < 256; v += 1) c.lineTo(left + (v / 255) * boxW, top + boxH - Math.min(bins[channel][v] / peak, 1) * boxH);
        c.lineTo(left + boxW, top + boxH); c.closePath(); c.fill();
      });
      c.globalAlpha = 1;
    }
    c.globalCompositeOperation = "source-over";
  }

  const refresh = () => { measure(); draw(); };
  source.addEventListener("load", refresh);
  ["scope-kind", "scope-nits", "scope-gain", "scope-full"].forEach((id) => $(id).addEventListener("input", () => {
    try { localStorage.setItem("dvshot.scope", JSON.stringify({ kind: $("scope-kind").value, nits: $("scope-nits").checked, gain: $("scope-gain").value, full: $("scope-full").checked })); } catch (e) { /* private mode */ }
    refresh();
  }));
  try {
    const kept = JSON.parse(localStorage.getItem("dvshot.scope")) || {};
    if (kept.kind) $("scope-kind").value = kept.kind;
    if (kept.nits === false) $("scope-nits").checked = false;    // nits unless 10-bit was chosen
    if (kept.gain) $("scope-gain").value = kept.gain;
    $("scope-full").checked = Boolean(kept.full);
  } catch (e) { /* start with the defaults */ }
  new ResizeObserver(draw).observe(canvas);
  window.addEventListener("dvshot-scale", draw);
  window.dvScope = { pixels: () => pixels, refresh, marks };
})();
