// The page's paths, under basePath (contracts.md 2.5.5): / (the first dashboard),
// /dashboards (all of them, in their folders), /dashboards/{name}, /metrics, /metrics/{name}, /explore and /mcp. A full path is basePath +
// page path + "?query", the form the host's router and onNavigate use.

export function parse(fullPath, basePath = "") {
  const url = new URL(fullPath, "http://ml.invalid");
  const query = url.searchParams;
  let rest = url.pathname;
  if (basePath) {
    if (rest !== basePath && !rest.startsWith(`${basePath}/`)) return { page: "missing", path: url.pathname, query };
    rest = rest.slice(basePath.length);
  }
  let parts;
  try {
    parts = rest.split("/").filter(Boolean).map(decodeURIComponent);
  } catch (_) {
    return { page: "missing", path: url.pathname, query };
  }
  if (parts.length === 0) {
    const old = query.get("d"); // the address an earlier ml used: /?d=growth
    return old ? { page: "dashboard", name: old, old: true, query } : { page: "home", query };
  }
  const [first, name] = parts;
  if (first === "dashboards" && parts.length === 1) return { page: "dashboards", query };
  if (first === "dashboards" && parts.length === 2) return { page: "dashboard", name, query };
  if (first === "metrics" && parts.length === 1) return { page: "metrics", query };
  if (first === "metrics" && parts.length === 2) return { page: "metric", name, query };
  if (first === "mcp" && parts.length === 1) return { page: "mcp", query };
  if (first === "explore" && parts.length === 1) return { page: "explore", query };
  return { page: "missing", path: rest, query }; // a page another module adds, or nothing
}

export function href(basePath, route) {
  const page = {
    dashboards: () => "/dashboards",
    dashboard: () => `/dashboards/${encodeURIComponent(route.name)}`,
    metrics: () => "/metrics",
    metric: () => `/metrics/${encodeURIComponent(route.name)}`,
    mcp: () => "/mcp",
    explore: () => "/explore",
  }[route.page];
  return `${basePath}${page ? page() : "/"}`;
}
