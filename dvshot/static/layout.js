// Window layout: show or hide windows, swap them or move them to a free place,
// change heights, change the widths in a row.
// The layout is remembered in this browser (localStorage) and can be reset.
"use strict";

(() => {
  const KEY = "dvshot.layout.v5";
  const slots = [...document.querySelectorAll(".slot")];
  const panels = [...document.querySelectorAll(".panel")];
  const rows = [...document.querySelectorAll(".columns")];
  // a place may have no window: it takes no room, and shows only while a window is dragged
  const placesNow = () => Object.fromEntries(slots.map((s) => [s.dataset.slot, (s.querySelector(".panel") || { id: null }).id]));
  const original = placesNow();
  const hiddenAtStart = panels.filter((p) => p.hasAttribute("data-hidden")).map((p) => p.id);
  const titles = Object.fromEntries(panels.map((p) => [p.id, p.querySelector("h2").textContent.replace(/ - .*/, "")]));

  // ---- remember / restore ---------------------------------------------------
  function current() {
    return {
      places: placesNow(),
      heights: Object.fromEntries(panels.filter((p) => p.style.height).map((p) => [p.id, parseInt(p.style.height, 10)])),
      splits: Object.fromEntries(rows.filter((r) => r.style.getPropertyValue("--left")).map((r) => [r.id, r.style.getPropertyValue("--left")])),
      hidden: panels.filter((p) => p.hidden).map((p) => p.id),
    };
  }
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(current())); } catch (e) { /* private mode */ } };

  function apply(state) {
    // places: only accepted if it names every window exactly once; the other places stay free
    const places = state && state.places;
    const named = places ? slots.map((s) => places[s.dataset.slot]).filter(Boolean) : [];
    const valid = named.length === panels.length && panels.every((p) => named.includes(p.id));
    const want = valid ? places : original;
    slots.forEach((s) => { if (want[s.dataset.slot]) s.appendChild(document.getElementById(want[s.dataset.slot])); });
    panels.forEach((p) => {
      const h = state && state.heights && state.heights[p.id];
      setHeight(p, Number.isFinite(h) ? h : Number(p.dataset.height) || 0);
    });
    const hide = state && Array.isArray(state.hidden) ? state.hidden : hiddenAtStart;
    // a window newer than the stored layout starts as it would in a fresh one
    const known = valid ? named : [];
    panels.forEach((p) => { p.hidden = known.includes(p.id) || !state ? hide.includes(p.id) : hiddenAtStart.includes(p.id); });
    markEmpty();
    drawMenu();
    rows.forEach((r) => {
      const share = state && state.splits && state.splits[r.id];
      if (/^\d+(\.\d+)?%$/.test(share || "")) r.style.setProperty("--left", share); else r.style.removeProperty("--left");
    });
  }

  // A place with no window, or a hidden one, is marked so the page can close it
  // up. While a window is dragged the places with no window open, to drop it on.
  function markEmpty(showFree = false) {
    slots.forEach((s) => {
      const panel = s.querySelector(".panel");
      s.classList.toggle("vacant", !panel);
      s.classList.toggle("empty", panel ? panel.hidden : !showFree);
    });
    document.querySelectorAll(".stack").forEach((k) => k.classList.toggle("empty", !k.querySelector(".slot:not(.empty)")));
  }

  // ---- "Windows" menu: one tick box per window --------------------------------
  const list = document.getElementById("windows-list");
  function drawMenu() {
    list.innerHTML = panels.map((p) =>
      `<label><input type="checkbox" data-panel="${p.id}" ${p.hidden ? "" : "checked"}> ${titles[p.id]}</label>`).join("");
  }
  list.addEventListener("change", (event) => {
    const panel = document.getElementById(event.target.dataset.panel);
    panel.hidden = !event.target.checked;
    markEmpty();
    save();
  });
  document.getElementById("windows-button").addEventListener("click", (event) => {
    event.stopPropagation();
    list.hidden = !list.hidden;
  });
  document.addEventListener("click", (event) => { if (!list.contains(event.target)) list.hidden = true; });

  function setHeight(panel, pixels) {
    if (pixels) { panel.style.height = Math.max(140, Math.round(pixels)) + "px"; panel.classList.add("sized"); }
    else { panel.style.height = ""; panel.classList.remove("sized"); }
  }

  let stored = null;
  try { stored = JSON.parse(localStorage.getItem(KEY)); } catch (e) { stored = null; }
  apply(stored);

  document.getElementById("reset-layout").addEventListener("click", () => {
    try { localStorage.removeItem(KEY); } catch (e) { /* private mode */ }
    apply(null);
  });

  // ---- drag a bar: one helper for heights and for the width split ------------
  function dragBar(bar, onMove) {
    bar.addEventListener("pointerdown", (down) => {
      down.preventDefault();
      bar.setPointerCapture(down.pointerId);
      document.body.classList.add("dragging");
      const move = (event) => onMove(event);
      const up = () => {
        bar.removeEventListener("pointermove", move);
        bar.removeEventListener("pointerup", up);
        bar.removeEventListener("pointercancel", up);
        document.body.classList.remove("dragging");
        save();
      };
      bar.addEventListener("pointermove", move);
      bar.addEventListener("pointerup", up);
      bar.addEventListener("pointercancel", up);
    });
  }

  panels.forEach((panel) => {
    const grip = panel.querySelector(".grip");
    dragBar(grip, (event) => setHeight(panel, (event.clientY - panel.getBoundingClientRect().top) / uiScale));   // the mouse is in screen pixels
    grip.addEventListener("dblclick", () => { setHeight(panel, Number(panel.dataset.height) || 0); save(); });
  });

  rows.forEach((row) => {
    dragBar(row.querySelector(".splitter"), (event) => {
      const box = row.getBoundingClientRect();
      const share = Math.min(80, Math.max(20, ((event.clientX - box.left) / box.width) * 100));
      row.style.setProperty("--left", share.toFixed(1) + "%");
    });
  });

  // ---- drag a window by its title: onto another window swaps them, onto a free place moves it
  let moving = null;
  panels.forEach((panel) => {
    const handle = panel.querySelector("h2[draggable]");
    handle.addEventListener("dragstart", (event) => {
      moving = panel;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", panel.id);
      document.body.classList.add("moving");
      // a moment later: a page that changes shape during dragstart can end the drag
      setTimeout(() => { if (moving) markEmpty(true); }, 0);
    });
    handle.addEventListener("dragend", () => {
      moving = null;
      document.body.classList.remove("moving");
      slots.forEach((s) => s.classList.remove("drop"));
      markEmpty();
    });
  });
  slots.forEach((slot) => {
    slot.addEventListener("dragover", (event) => {
      if (!moving || slot.contains(moving)) return;
      event.preventDefault();
      slot.classList.add("drop");
    });
    slot.addEventListener("dragleave", () => slot.classList.remove("drop"));
    slot.addEventListener("drop", (event) => {
      event.preventDefault();
      slot.classList.remove("drop");
      if (!moving || slot.contains(moving)) return;
      swap(moving.parentElement, slot);
    });
  });

  function swap(slotA, slotB) {
    const a = slotA.querySelector(".panel"), b = slotB.querySelector(".panel");
    if (b) slotA.appendChild(b);                          // none there: a move, and slotA is free now
    slotB.appendChild(a);
    markEmpty();
    save();
  }

  // For checks from the console or an automated browser test.
  window.dvLayout = { current, key: KEY };
})();
