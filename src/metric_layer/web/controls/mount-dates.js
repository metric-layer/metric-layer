// The page's date control (dates.js) on its own, for a host that has a page of its own with dates to
// pick: the cloud's Settings > Activity. Same button, same popover, same phrases.
//
//   mountDates(root, {range, presets, units, today, dataRange, theme, ask, onChange}) -> {update, unmount}
//     range      what is picked: {phrase, label, start, end, days}, as GET /ranges answers it
//     presets    the quick list, each as `range` is; units and today as GET /project has them
//     ask(phrase, asOf)  -> a promise of a range; it rejects with an Error whose message is shown
//     onChange(range)

import { el } from "../dom.js";
import { dateControl } from "./dates.js";
import { ownMenus } from "./select.js";

export function mountDates(root, options) {
  const shadow = root.shadowRoot || root.attachShadow({ mode: "open" });
  const gone = new AbortController();
  const wrapper = el("div", { class: "ml only-dates", "data-chrome": "embedded" });
  const styles = el("link", { rel: "stylesheet", href: new URL("../ml.css", import.meta.url).href });
  wrapper.hidden = true; // until its styles are in
  for (const event of ["load", "error"]) styles.addEventListener(event, () => { wrapper.hidden = false; }, { once: true });
  shadow.replaceChildren(styles, wrapper);
  ownMenus(wrapper, gone.signal);
  const update = (now) => {
    wrapper.setAttribute("data-theme", now.theme || "system");
    const api = { get: (path) => {
      const query = new URLSearchParams(path.split("?")[1]);
      return now.ask(query.get("phrase"), query.get("as_of"));
    } };
    wrapper.replaceChildren(dateControl({ api, signal: gone.signal }, { asOf: null, noAsOf: true, ...now, onApply: ({ range }) => now.onChange(range) }));
  };
  update(options);
  return { update, unmount: () => {
    gone.abort();
    shadow.replaceChildren();
  } };
}
