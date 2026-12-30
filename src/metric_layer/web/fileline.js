// The line at the top left of every page, directly over its title: where in the project the page
// comes from. One file is that file; many files are the folder they are in.
//
//   a dashboard            dashboards/overview.yml          one metric   the .yml that defines it
//   the Metrics list       pipeline/models/                 one table    the .sql that makes it
//   Developers             ml.yml, pipeline/, exports.yml (a tab each)
//   Runs, and one run      jobs.yml
//
// A press opens the file where ml dev can (features.openFile), else copies its path. A folder's is
// copied. It is small and quiet everywhere, in the font of code; its look is ml.css's .file.

import { el } from "./dom.js";
import { icon } from "./icons.js";
import { copyText } from "./logs.js";
import { toast } from "./toast.js";

// What a press on a file does: `open()` asks ml dev to open it. Where it can't, the path is copied.
export function pressFile(button, view, path, open = null) {
  const can = Boolean(open && view.features.openFile);
  button.addEventListener("click", async () => {
    const root = button.closest(".ml");
    if (!can) {
      copyText(root, String(path), "Path copied.");
      return;
    }
    try {
      await open();
    } catch (error) {
      if (error.code === "aborted") return;
      if (error.path) copyText(root, error.path, "No editor opened it. Path copied.");
      else toast(root, error.message);
    }
  });
  return can;
}

// fileLine(view, path, {says, open}) -> the line, or null where there is no file to name.
//   path   as the server writes it, from the project's folder; a folder ends in "/"
//   says   what the file is to this page: "The file that defines this metric"
//   open   what POST /open is asked to open: {metric: "sales"}, {file: "jobs"}, or a function that
//          asks something else. None: a press copies the path
//   place  (folder's path, its name) -> a link to what is kept in that folder, or null. With it the
//          folders are links and the file's own name is what is pressed (a table's page, a dashboard's)
export function fileLine(view, path, { says = "Where this page comes from", open = null, place = null } = {}) {
  if (!path) return null;
  const text = String(path);
  const folder = text.endsWith("/");
  const ask = typeof open === "function" ? open : open ? () => view.client(view.signal).post("/open", open) : null;
  const parts = text.replace(/\/$/, "").split("/");
  const last = `${parts.pop()}${folder ? "/" : ""}`;
  // It may break after a slash, so a long path on a phone wraps between its folders.
  const folders = parts.flatMap((part, i) => [(place && place(parts.slice(0, i + 1).join("/"), `${part}/`)) || `${part}/`, el("wbr")]);
  const mark = icon(folder ? "folder" : "file", 13);
  const button = place ? el("button", { type: "button", class: "file-name" }, last)
    : el("button", { type: "button", class: "file" }, mark, el("span", {}, folders, last));
  const can = pressFile(button, view, text, folder ? null : ask);
  button.title = `${says}. ${can ? "Press to open it" : "Press to copy the path"}`;
  button.setAttribute("aria-label", `${says}: ${text}. ${can ? "Open the file" : "Copy the path"}`);
  return place ? el("div", { class: "file is-path" }, mark, el("span", {}, folders, button)) : button;
}

// The one file that all of `files` are, else the folder they share ("pipeline/models/"), else null.
export function sharedFile(files) {
  const found = [...new Set(files.filter(Boolean).map(String))];
  if (found.length < 2) return found[0] || null;
  const split = found.map((file) => file.split("/").slice(0, -1));
  let same = 0;
  while (split.every((parts) => same < parts.length && parts[same] === split[0][same])) same += 1;
  return same ? `${split[0].slice(0, same).join("/")}/` : null;
}

// The files GET /project names (`files`): catalog, predictions, project (ml.yml), jobs, and the
// folders pipeline and models. An older server, or a host's, may not name them: then no line.
export const projectFile = (view, key) => ((view.project && view.project.files) || {})[key] || null;
