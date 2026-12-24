// "This page shows sample data for exchange rates": said on the dashboards and metrics that
// read it, never on every page. The server says which sources a page reaches that still hold
// the sample they shipped with (`samples` in a dashboard's description and a metric's answer);
// ml ingest replaces it. Where someone else runs the project (the cloud), there is no command
// to type, so the note says when it goes instead.

import { el } from "./dom.js";
import { icon } from "./icons.js";

const words = (source) => String(source).replace(/[_-]+/g, " ").trim();
const joined = (names) => (names.length < 3 ? names.join(" and ") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`);
const command = (text) => el("code", { class: "name-chip" }, text);

// sampleNote(samples, view, "dashboard" | "metric") -> the note, or null when nothing here is a sample
export function sampleNote(samples, view, what) {
  if (!Array.isArray(samples) || !samples.length || view.settings.print) return null;
  const build = (view.project && view.project.buildCommand) || "ml build";
  return el("div", { class: "sample-note", role: "note" }, icon("info", 15), el("p", {},
    `This ${what} shows sample data for ${joined(samples.map(words))}, which came with the project. `,
    ...(view.settings.chrome === "full"
      ? ["To load the real data, run ", command("ml ingest"), ", then ", command(build), "."]
      : ["The next time this project loads its data, the real data replaces it."])));
}
