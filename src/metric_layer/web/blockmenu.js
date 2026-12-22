// A block's menu, behind the three dots on its card (contract Part 12, 12.2.9
// and 12.2.10; board P12-BlockMenu):
//
//   Full screen · Download CSV · Download PNG (charts)
//   Show SQL (where the server allows it) · About this block
//   Refresh this block
//
// Viewers have the downloads too: the files hold only what they already see.
// The button is 44 px and says which block it belongs to. Enter, Space or the
// down arrow opens the menu on its first item; the arrows, Home and End move;
// Escape closes it and gives the button its focus back.

import { el } from "./dom.js";
import { icon } from "./icons.js";
import { openPopover } from "./controls/popover.js";

// blockMenu({title, groups, signal, label}) -> the element to put on the card.
//   label: the button's name, when the menu isn't a block's ("Actions: Gross adds").
//   groups: [[{label, glyph, run()}]] ; a label may be a function, read when the menu opens.
//   Empty groups are left out, with a line between the others.
export function blockMenu({ title, groups, signal = null, label = `Block menu: ${title}` }) {
  const button = el("button", { type: "button", class: "block-menu-button", "aria-haspopup": "menu", "aria-expanded": "false", "aria-label": label }, icon("dots", 18));
  const holder = el("span", { class: "block-menu" }, button);
  let pop = null;

  function open() {
    pop = openPopover(button, { label, className: "menu block-menu-pop", signal });
    pop.node.setAttribute("role", "menu");
    const items = [];
    groups.map((group) => group.filter(Boolean)).filter((group) => group.length).forEach((group, index) => {
      if (index) pop.node.append(el("div", { class: "menu-separator", role: "separator" }));
      for (const item of group) {
        const node = el("button", { type: "button", role: "menuitem", class: "menu-item block-menu-item", tabindex: "-1" },
          icon(item.glyph, 16), el("span", {}, typeof item.label === "function" ? item.label() : item.label));
        node.addEventListener("click", () => {
          pop.close();
          item.run();
        });
        items.push(node);
        pop.node.append(node);
      }
    });
    pop.node.addEventListener("keydown", (event) => {
      const at = items.indexOf(pop.node.getRootNode().activeElement);
      const to = event.key === "ArrowDown" ? at + 1 : event.key === "ArrowUp" ? at - 1 : event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : null;
      if (event.key === "Tab") {
        pop.close(); // the menu isn't a tab stop: Tab leaves it, from the button
        return;
      }
      if (to === null) return;
      event.preventDefault();
      items[(to + items.length) % items.length].focus();
    });
    pop.place(items[0]);
  }

  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) pop.close();
    else open();
  });
  button.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowDown" || (pop && pop.isOpen())) return;
    event.preventDefault();
    open();
  });
  return holder;
}
