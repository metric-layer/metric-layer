// The page's frame: the top bar (the ml badge and the project's name, a link per
// dashboard, MCP when the server serves it, and the warehouse chip) and the area
// each page draws into. With chrome "embedded" the host draws its own app bar and
// has its own header and main landmarks, so the badge and name are left out and
// plain divs stand in for header and main.

import { el } from "./dom.js";
import { href } from "./router.js";

export function createShell(wrapper, { chrome, basePath, go }) {
  const embedded = chrome === "embedded";
  const name = el("span", {});
  const nav = el("nav", { "aria-label": "Dashboards" });
  const chip = el("span", { class: "pill" });
  chip.hidden = true;
  const brand = embedded ? null : el("div", { class: "brand" }, el("span", { class: "logo" }, "ml"), name);
  const main = el(embedded ? "div" : "main", { class: "page" }, el("p", { class: "muted" }, "Loading…"));
  wrapper.replaceChildren(el(embedded ? "div" : "header", { class: "top" }, brand, nav, chip), main);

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
    // project: /project's answer, or null when it failed (the last name and chip stay);
    // dashboards: /dashboards' list; current: the dashboard shown.
    draw({ project, label, dashboards, route, current, features }) {
      if (project) name.textContent = project.name;
      chip.textContent = label || "";
      chip.hidden = !label;
      const links = dashboards.map((d) => link(href(basePath, { page: "dashboard", name: d.name }), d.title, d.name === current));
      if (features.mcp) links.push(link(href(basePath, { page: "mcp" }), "MCP", route.page === "mcp"));
      nav.replaceChildren(...links);
    },
  };
}
