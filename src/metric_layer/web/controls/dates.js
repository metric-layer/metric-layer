// The date range: one of the dashboard's presets.

import { el } from "../dom.js";
import { PRESETS } from "../format.js";

export function dateControl(info, state, changed) {
  const select = el("select", { onchange: (e) => { state.dates = e.target.value; changed(); } },
    info.datePresets.map((p) => {
      const option = el("option", { value: p }, PRESETS[p]);
      option.selected = state.dates === p;
      return option;
    }));
  return el("label", {}, "Dates", select);
}
