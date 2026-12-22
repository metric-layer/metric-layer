// The dialog every change on the Relationships page opens in (board P11-RelationshipStates),
// and the YAML diff it shows. The dialog sits over the page, inside the page's own root:
// a card in the middle of a wide window, the whole screen on a phone. Focus moves in and
// is kept in; Escape, Close and a click outside close it and put the focus back.

import { el, keepFocus } from "../dom.js";
import { icon } from "../icons.js";
import { plural } from "../format.js";
import { mono } from "./words.js";

// openDialog(view, {title, sub}) -> {node, body, foot, sub(text | nodes), close(), finish(nodes, buttons), open}
//   body and foot are where the caller draws its fields and its buttons.
//   finish() swaps both for a result that stays until it is closed, even when the page
//   behind draws again.
export function openDialog(view, { title, sub = null, onClose = null }) {
  const opener = view.root.getRootNode().activeElement;
  const subLine = el("p", { class: "rel-dialog-sub" }, sub);
  const closeButton = el("button", { type: "button", class: "rel-close", "aria-label": "Close" }, icon("x", 16));
  const heading = el("h2", { class: "rel-dialog-title" }, title);
  const body = el("div", { class: "rel-dialog-body" });
  const foot = el("div", { class: "rel-dialog-foot" });
  const card = el("div", { class: "rel-dialog", role: "dialog", "aria-modal": "true", "aria-label": title },
    el("div", { class: "rel-dialog-head" }, el("div", { class: "rel-dialog-titles" }, heading, subLine), closeButton), body, foot);
  const node = el("div", { class: "rel-overlay" }, card);
  const dialog = {
    node, card, body, foot, open: true, done: false,
    sub(content) {
      subLine.replaceChildren(...[content].flat().filter((each) => each != null));
    },
    close() {
      if (!dialog.open) return;
      dialog.open = false;
      node.remove();
      if (onClose) onClose();
      if (opener && opener.isConnected && typeof opener.focus === "function") opener.focus({ preventScroll: true });
    },
    finish(content, buttons = null) {
      dialog.done = true;
      body.replaceChildren(...[content].flat().filter(Boolean));
      const done = el("button", { type: "button", class: "primary", onclick: () => dialog.close() }, "Done");
      foot.replaceChildren(...[buttons].flat().filter(Boolean), done);
      done.focus({ preventScroll: true });
    },
  };
  closeButton.addEventListener("click", () => dialog.close());
  node.addEventListener("mousedown", (event) => {
    if (event.target === node) dialog.close();
  });
  node.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !event.defaultPrevented) {
      event.preventDefault();
      dialog.close();
      return;
    }
    keepFocus(card, event);
  });
  // The page drew again (a build finished, another page): an unfinished change goes with it.
  view.signal.addEventListener("abort", () => {
    if (!dialog.done) dialog.close();
  }, { once: true });
  view.root.append(node);
  closeButton.focus({ preventScroll: true });
  return dialog;
}

// A field with its label above, and a line under it for a hint or what is wrong.
//   field(label, control, {hint}) -> {node, control, hint(text), say(text | null, bad)}
//   say(null) goes back to the hint.
export function field(label, control, { hint = null } = {}) {
  let rest = hint;
  fields += 1;
  const id = `rel-field-${fields}`;
  const note = el("span", { class: "rel-hint", id: `${id}-note` }, hint);
  control.id = id;
  control.setAttribute("aria-describedby", `${id}-note`);
  const node = el("div", { class: "rel-field" }, el("label", { class: "rel-field-label", for: id }, label), control, note);
  note.hidden = !hint;
  const made = {
    node, control,
    hint(text) {
      rest = text;
      made.say(null);
    },
    say(text, bad = false) {
      const shown = text ?? rest;
      note.replaceChildren(...[shown].flat().filter((each) => each != null));
      note.hidden = !shown;
      note.classList.toggle("bad", bad);
      if (bad) control.setAttribute("aria-invalid", "true");
      else control.removeAttribute("aria-invalid");
    },
  };
  return made;
}

let fields = 0; // each field's label names its control by id, inside the page's own root

export function select(options, value = null, attrs = {}) {
  const node = el("select", { class: "field rel-input", ...attrs },
    options.map((option) => {
      const item = el("option", { value: option.value }, option.label);
      if (option.disabled) item.disabled = true;
      return item;
    }));
  node.value = value ?? "";
  if (node.selectedIndex < 0) node.selectedIndex = 0;
  return node;
}

export const textInput = (value = "", attrs = {}) => {
  const node = el("input", { type: "text", class: "field rel-input", autocomplete: "off", spellcheck: "false", autocapitalize: "off", ...attrs });
  node.value = value;
  return node;
};

// A unified diff as lines: {sign: " " | "+" | "-" | "@", text}. The two file lines go;
// each later hunk starts with a gap line that says where it is.
export function diffLines(diff) {
  const lines = [];
  let hunks = 0;
  for (const line of String(diff || "").replace(/\n$/, "").split("\n")) {
    if (line.startsWith("@@")) {
      hunks += 1;
      const at = /\+(\d+)/.exec(line);
      if (hunks > 1) lines.push({ sign: "@", text: at ? `line ${at[1]}` : "" });
      continue;
    }
    if (!hunks || line.startsWith("\\")) continue; // the two file lines; "\ No newline at end of file"
    lines.push({ sign: line[0] === "+" || line[0] === "-" ? line[0] : " ", text: line.slice(1) });
  }
  return lines;
}

// One file of a preview: its path, how many lines change, and the lines.
export function diffView(file) {
  const lines = diffLines(file.diff);
  const added = lines.filter((line) => line.sign === "+").length;
  const removed = lines.filter((line) => line.sign === "-").length;
  const count = [added ? `${plural(added, "line")} added` : null, removed ? `${added ? removed.toLocaleString("en-US") : plural(removed, "line")} removed` : null].filter(Boolean).join(", ") || "No change";
  const node = el("div", { class: "rel-diff" },
    el("div", { class: "rel-diff-head" }, mono(file.path, { class: "rel-diff-path" }), el("span", {}, file.new ? `New file · ${count}` : count)),
    el("div", { class: "rel-diff-lines", tabindex: "0", role: "group", "aria-label": `Changes to ${file.path}` }, lines.map((line) => {
      const kind = { "+": "add", "-": "del", "@": "gap" }[line.sign] || "same";
      return el("div", { class: `rel-diff-line ${kind}` },
        el("span", { class: "rel-diff-sign", "aria-hidden": "true" }, line.sign === " " ? "\u00a0" : line.sign === "@" ? "⋯" : line.sign),
        line.sign === "+" ? el("span", { class: "sr" }, "added: ") : line.sign === "-" ? el("span", { class: "sr" }, "removed: ") : null,
        el("span", { class: "rel-diff-text" }, line.text || "\u00a0"));
    })));
  node.dataset.path = file.path;
  return node;
}

// The text of a preview's diffs, for Copy YAML.
export const diffText = (files) => files.map((file) => String(file.diff || "")).join("\n");
