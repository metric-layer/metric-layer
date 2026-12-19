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
