// Where a metric's bookmark and forecast are set, said plainly: "Bookmarked in catalog.yml",
// "Forecast set up in predictions/predictions.yml". The list says it as a tooltip on the mark
// and the tag; a metric's page says it under the description, and in ml dev the file's name
// opens it. The two files are where the project's ml.yml puts them (GET /project's `files`).

import { openFileButton } from "../dashboard.js";
import { el } from "../dom.js";

const FILES = { catalog: "catalog.yml", predictions: "predictions/predictions.yml" };
const fileOf = (view, key) => ((view && view.project && view.project.files) || {})[key] || FILES[key];

// {before, file, open}: the words, the file they end in (or null), and what opens it. Null when
// the metric isn't bookmarked, or nothing says where it was set.
export function bookmarkOrigin(metric, view = null) {
  if (!metric.featured) return null;
  if (metric.featuredFrom === "catalog") return { before: "Bookmarked in ", file: fileOf(view, "catalog"), open: { file: "catalog" } };
  if (metric.featuredFrom === "override") return { before: "Bookmarked in the cloud, over the files", file: null, open: null };
  if (metric.featuredFrom !== "meta") return null;
  const file = metric.model && metric.model.file;
  return file ? { before: "Bookmarked in its own definition, in ", file, open: { metric: metric.name } }
    : { before: "Bookmarked in its own definition (featured: true)", file: null, open: null };
}

export function forecastOrigin(metric, view = null) {
  if (!metric.predicted) return null;
  return { before: "Forecast set up in ", file: fileOf(view, "predictions"), open: { file: "predictions" } };
}

export const originText = (origin) => (origin ? `${origin.before}${origin.file || ""}` : null);

// The same as a line of a metric's page.
export function originFact(origin, view) {
  if (!origin) return null;
  let file = null;
  if (origin.file && view.features.openFile) {
    file = openFileButton(view, origin.open);
    file.className = "file-link";
    file.textContent = origin.file;
    file.title = "Open the file";
  } else if (origin.file) file = el("strong", {}, origin.file);
  return el("span", { class: "metric-fact" }, origin.before, file);
}
