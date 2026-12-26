// When something fails: Download logs in ml dev (GET /logs, saved as one file,
// ml-dev-logs-2026-12-18-1142.json; nothing leaves the machine), and Copy error
// details where the server keeps its logs to itself (contracts.md 2.5.7, 2.5.8).

import { el } from "./dom.js";
import { icon } from "./icons.js";
import { toast } from "./toast.js";

const two = (n) => String(n).padStart(2, "0");

// The file's name, from the clock of the person saving it.
export function logsName(now = new Date()) {
  return `ml-dev-logs-${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}-${two(now.getHours())}${two(now.getMinutes())}.json`;
}

async function download(view, button) {
  const root = button.closest(".ml");
  button.disabled = true;
  try {
    const logs = await view.client(view.signal).get("/logs");
    const url = URL.createObjectURL(new Blob([JSON.stringify(logs, null, 2)], { type: "application/json" }));
    const link = el("a", { href: url, download: logsName(), hidden: "" });
    root.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (error) {
    if (error.code !== "aborted") toast(root, `The logs couldn't be saved. ${error.message}`);
  } finally {
    button.disabled = false;
  }
}

export function errorDetails(error) {
  return [
    `Status: ${error.status ?? "none"}`,
    `Code: ${error.code || "none"}`,
    `Message: ${error.message}`,
    `Request id: ${error.requestId || "none"}`,
    `URL: ${location.href}`,
    `Time: ${new Date().toISOString()}`,
  ].join("\n");
}

export async function copyText(root, text, done = "Copied.") {
  try {
    await navigator.clipboard.writeText(text);
    toast(root, done, { ms: 3000, kind: "copy" });
  } catch (_) {
    toast(root, "Copying isn't allowed here. Select the text and copy it yourself.", { kind: "copy" });
  }
}

// The button for a failure: Download logs, or Copy error details with features.logs off.
export function logsButton(view, error = null) {
  if (view.features.logs) {
    const button = el("button", { type: "button", class: "plain small" }, icon("download", 14), "Download logs");
    button.addEventListener("click", () => download(view, button));
    return button;
  }
  if (!error) return null;
  const button = el("button", { type: "button", class: "plain small" }, icon("copy", 14), "Copy error details");
  button.addEventListener("click", () => copyText(button.closest(".ml"), errorDetails(error), "Error details copied."));
  return button;
}
