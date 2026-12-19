// The page's frame: the top bar (the ml badge and the project's name, a link per
// dashboard, MCP when the server serves it, and the warehouse chip) and the main
// area each page draws into. With chrome "embedded" the host draws its own app
// bar, so the badge and name are left out.

import { el } from "./dom.js";
import { href } from "./router.js";

export function createShell(wrapper, { chrome, basePath, go }) {
  const name = el("span", {});
  const nav = el("nav", {});
  const chip = el("span", { class: "pill" });
  chip.hidden = true;
  const brand = chrome === "embedded" ? null : el("div", { class: "brand" }, el("span", { class: "logo" }, "ml"), name);
  const main = el("main", {}, el("p", { class: "muted" }, "Loading…"));
  wrapper.replaceChildren(el("header", { class: "bar" }, brand, nav, chip), main);

  // A plain click on a link moves within the page; anything else (a new tab) is the browser's.
  function link(to, text, on) {
    return el("a", {
      href: to,
      class: on ? "on" : "",
      onclick: (event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        go(to);
      },
    }, text);
  }

  return {
    main,
    // project: /project's answer (or null); dashboards: /dashboards' list; current: the dashboard shown.
    draw({ project, dashboards, route, current, features }) {
      name.textContent = project ? project.name : "";
      const label = project && project.target ? project.target.label : "";
      chip.textContent = label;
      chip.hidden = !label;
      const links = dashboards.map((d) => link(href(basePath, { page: "dashboard", name: d.name }), d.title, d.name === current));
      if (features.mcp) links.push(link(href(basePath, { page: "mcp" }), "MCP", route.page === "mcp"));
      nav.replaceChildren(...links);
    },
  };
}
