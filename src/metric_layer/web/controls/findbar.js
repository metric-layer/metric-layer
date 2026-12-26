// The one search bar of the lists: Overview, Tables, the Metrics list, and the Models list a host's
// frame keeps. It is the same bar in the same place on each of them, full width under the page's
// title and tabs: a magnifier, the words, and the "/" key at the right (catalog.css draws it).
//
//   findBar(view, {label, long, short, attrs}) -> {node, input, say(long, short)}
//     label    what a screen reader hears ("Search tables")
//     long     the placeholder, in one pattern: "Find any of 22 tables" (findWords makes it)
//     short    the same for a phone, where the long line would be cut mid-word: "Find a table"
//     attrs    more attributes for the field (Overview's is a combobox)
//     say      sets the placeholder again, once the page knows how many there are
//
// What a bar searches is its page's own business: the page listens to `input`'s input event.
// The keys are the same on every page:
//
//   /        puts the cursor in the bar, and what was typed before is picked, so typing replaces
//            it. Never while the reader types in another field, has a dialog open, or is in the
//            host's own page
//   Escape   empties the bar, and the page hears that as it hears typing
//
// The field's type is 16px or more, so Safari on a phone doesn't zoom the page on a press.

import { el } from "../dom.js";
import { icon } from "../icons.js";

// "Find any of 22 tables", and "Find a table" for a phone (and for a project that has one).
export function findWords(count, many, one) {
  const short = `Find ${/^[aeiou]/i.test(one) ? "an" : "a"} ${one}`;
  return { long: typeof count === "number" && count > 1 ? `Find any of ${count.toLocaleString("en-US")} ${many}` : short, short };
}

export function findBar(view, { label, long, short = long, attrs = {} }) {
  const main = view.main;
  const input = el("input", { type: "search", class: "field search-field", "aria-label": label, autocomplete: "off", spellcheck: "false", ...attrs });
  const say = (wide, narrow = wide) => {
    input.placeholder = main.clientWidth && main.clientWidth < 560 ? narrow : wide;
  };
  say(long, short);
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !input.value) return;
    event.preventDefault();
    event.stopPropagation(); // it emptied the bar: nothing around the bar closes on the same press
    input.value = "";
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  function onKey(event) {
    if (view.stale() || !input.isConnected || event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || event.key !== "/") return;
    if (input.closest("[hidden]")) return; // a page that has no use for its bar hides it (a small project's Metrics list)
    const root = main.getRootNode();
    const outer = document.activeElement;
    if (outer && outer !== document.body && outer !== (root.host || null) && !main.contains(outer)) return; // the focus is in the host's own page
    const at = root.activeElement || null;
    if (at && (at.matches("input, textarea, select, [contenteditable]") || at.closest("[role=dialog]"))) return;
    event.preventDefault();
    input.focus();
    input.select(); // what was typed before is replaced by what is typed now
  }
  document.addEventListener("keydown", onKey, { signal: view.signal });
  const node = el("div", { class: "search-box find-bar" }, icon("search", 18), input, el("kbd", { class: "kbd", "aria-hidden": "true" }, "/"));
  return { node, input, say };
}
