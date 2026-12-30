// Where a metric's bookmark and prediction are set, said plainly: "Bookmarked in catalog.yml",
// "Forecast set up in predictions/predictions.yml", "Predicted by predictions/ltv/model.py". The
// list says it as a tooltip on the mark and the tag; a metric's page says it under the
// description, and in ml dev the file's name opens it. The first two files are where the
// project's ml.yml puts them (GET /project's `files`); the third is the metric's own `madeBy`.
//
// Everything predicted wears one label, "Predicted" (predictedTag): a forecast over time
// (`predicted`) and a number the project's own Python file predicts (`madeBy`). Only the first
// is a line into the future, so dates and dashed lines go by `predicted` alone.

import { openFileButton } from "../dashboard.js";
import { el } from "../dom.js";
import { predictedLabel } from "./tiles.js";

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

export const isPredicted = (thing) => Boolean(thing && (thing.predicted || thing.madeBy));

export function forecastOrigin(metric, view = null) {
  if (metric.madeBy) return { before: "Predicted by ", file: String(metric.madeBy), open: { made: metric.name } };
  if (!metric.predicted) return null;
  return { before: "Forecast set up in ", file: fileOf(view, "predictions"), open: { file: "predictions" } };
}

export const originText = (origin) => (origin ? `${origin.before}${origin.file || ""}` : null);

// The small label of everything predicted; its tooltip says where the prediction is set.
export function predictedTag(metric, view = null) {
  if (!isPredicted(metric)) return null;
  return predictedLabel(originText(forecastOrigin(metric, view)));
}

// The same as a line of a metric's page. A file that is already written over the title isn't said twice.
export function originFact(origin, view, over = null) {
  if (!origin) return null;
  if (over && origin.file === over) return el("span", { class: "metric-fact" }, origin.before.replace(/,? in $/, ""));
  let file = null;
  if (origin.file && view.features.openFile) {
    file = openFileButton(view, origin.open);
    file.className = "file-link";
    file.textContent = origin.file;
    file.title = "Open the file";
  } else if (origin.file) file = el("strong", {}, origin.file);
  return el("span", { class: "metric-fact" }, origin.before, file);
}
