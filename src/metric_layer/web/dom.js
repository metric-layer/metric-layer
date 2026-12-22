// Builds DOM nodes. Text goes in as text nodes and attributes as attributes, never
// as HTML, so names and values from files, AI or the warehouse can't become markup.

const SVG = "http://www.w3.org/2000/svg";

// el("div", {class: "card", onclick: f}, "text", child, [more]); "svg:path" for SVG.
export function el(tag, attrs = {}, ...children) {
  const node = tag.startsWith("svg:") ? document.createElementNS(SVG, tag.slice(4)) : document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.setAttribute("class", value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child != null) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// Keeps the keyboard's focus inside a dialog that covers the page (the phone's drawer, a
// popover shown as a sheet, full screen): Tab from the last control goes to the first, and
// Shift+Tab from the first to the last. Call it from the dialog's keydown; `when()` may say
// the dialog isn't covering the page right now (a popover on a wide screen).
export function keepFocus(node, event, when = () => true) {
  if (event.key !== "Tab" || !when()) return;
  const list = [...node.querySelectorAll("button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])")]
    .filter((each) => !each.disabled && each.getClientRects().length);
  if (!list.length) {
    event.preventDefault();
    return;
  }
  const active = node.getRootNode().activeElement;
  const edge = event.shiftKey ? list[0] : list[list.length - 1];
  if (active === edge || !node.contains(active)) {
    event.preventDefault();
    (event.shiftKey ? list[list.length - 1] : list[0]).focus();
  }
}
