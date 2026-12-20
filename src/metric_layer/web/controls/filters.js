// A select per filter: All, then every value the warehouse holds.

import { el } from "../dom.js";

export function filterControls(info, state, changed) {
  return info.filters.map((f) =>
    el("label", {}, f.label,
      el("select", { onchange: (e) => { state.filters[f.name] = e.target.value; changed(); } },
        el("option", { value: "" }, "All"),
        f.values.map((v) => {
          const option = el("option", { value: v }, v);
          option.selected = state.filters[f.name] === v;
          return option;
        }))));
}
