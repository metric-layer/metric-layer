// Mounts the page for ml dev. With several projects, each one's page lives under
// /p/<name> and its API under /api/p/<name>.
import { mount } from "./ml.js";

const project = location.pathname.match(/^\/p\/[^/]+/);
const base = project ? project[0] : "";
mount(document.getElementById("ml"), { apiBase: `/api${base}`, basePath: base, chrome: "full" });
