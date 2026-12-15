// Tooltips on or off (Settings). Every tooltip on the page is
// the browser's own title text, which a style cannot hide, so with tooltips off
// each title is kept aside in data-tip (and put back when they are on again).
// Titles the page sets later are caught as they are set. Status lines that show
// their whole text only as a tooltip when cut short wrap instead (style.css,
// body.no-tooltips).
"use strict";

let tooltipsOn = true;

function hideTitle(element) {
  if (element.hasAttribute("title")) {
    element.dataset.tip = element.getAttribute("title");
    element.removeAttribute("title");
  }
}

const titleWatcher = new MutationObserver((changes) => {
  if (tooltipsOn) return;
  for (const change of changes) {
    if (change.type === "attributes") hideTitle(change.target);
    else change.addedNodes.forEach((node) => {
      if (node.nodeType !== 1) return;
      hideTitle(node);
      node.querySelectorAll("[title]").forEach(hideTitle);
    });
  }
});
titleWatcher.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["title"] });

function applyTooltips(on) {
  tooltipsOn = on !== false;
  document.body.classList.toggle("no-tooltips", !tooltipsOn);
  if (tooltipsOn) {
    document.querySelectorAll("[data-tip]").forEach((element) => {
      if (!element.hasAttribute("title")) element.setAttribute("title", element.dataset.tip);
      delete element.dataset.tip;
    });
  } else {
    document.querySelectorAll("[title]").forEach(hideTitle);
  }
}
