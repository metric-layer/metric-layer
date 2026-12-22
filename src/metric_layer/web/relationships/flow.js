// What every change dialog does once its fields say what to change (contract Part 11,
// D15.4 and D15.5; board P11-RelationshipStates): ask the server for the YAML diff, show it
// with its warnings, and then
//
//   view.writes === "file"      Save: POST /relationships/apply with the preview's files, so
//                               a file that changed since the diff was made is refused;
//                               then "Wrote …. Run ml build to use it."
//   view.writes === "propose"   Propose as pull request: the host's propose({kind, change}),
//                               then the confirmation with the pull request's number and link
//
// The browser sends the change and the files' names, never file text.

import { el } from "../dom.js";
import { copyText } from "../logs.js";
import { diffText, diffView } from "./dialog.js";
import { mono, notice } from "./words.js";

// A refusal in place of the diff. A file ml won't edit is shown as the contract writes it:
// the file and line, then the sentence.
function problem(error) {
  if (error.code === "file_error" && error.file) {
    const where = error.line ? `${error.file}, line ${error.line}` : null;
    return notice("bad", el("pre", { class: "rel-refusal" }, [where, error.message].filter(Boolean).join("\n")));
  }
  return notice("bad", error.message);
}

// changeFlow(view, dialog, options) -> {update({now}), hold()}
//   slot       where the warnings and the diff are drawn
//   change()   the change the fields describe, or null while they don't describe one
//   blocked()  true while the check refuses it (Save stays off)
//   verb       the button's word when ml writes the file: "Save", "Remove link"
//   refused(error) -> true when the dialog shows this refusal at one of its own fields
//   onSaved({summary, written})
export function changeFlow(view, dialog, { slot, change, blocked = () => false, verb = "Save", danger = false, refused = null, onSaved = null }) {
  const proposing = view.writes === "propose";
  const note = el("span", { class: "rel-foot-note" });
  const cancel = el("button", { type: "button", class: "plain", onclick: () => dialog.close() }, "Cancel");
  const save = el("button", { type: "button", class: `primary${danger ? " rel-danger" : ""}` }, proposing ? "Propose as pull request" : verb);
  const status = el("div", { class: "rel-status", "aria-live": "polite" });
  dialog.foot.replaceChildren(note, cancel, save);
  save.disabled = true;

  // What happened to a Save or a proposal, under the diff (the dialog draws its body after this runs).
  const say = (...nodes) => {
    if (!status.isConnected) slot.after(status);
    status.replaceChildren(...nodes);
  };

  let preview = null;
  let made = null;
  let asked = 0;
  let timer = null;
  let busy = false;
  const gate = () => {
    save.disabled = busy || !preview || Boolean(blocked());
  };

  async function run() {
    clearTimeout(timer);
    const call = ++asked;
    const wanted = change();
    preview = null;
    made = null;
    gate();
    say();
    if (!wanted) {
      slot.replaceChildren();
      note.textContent = "";
      return;
    }
    if (!slot.querySelector(".rel-diff")) slot.replaceChildren(notice("quiet", "Working out the change…"));
    let answer;
    try {
      answer = await view.api.post("/relationships/preview", wanted);
    } catch (error) {
      if (error.code === "aborted" || call !== asked || !dialog.open) return;
      note.textContent = "";
      slot.replaceChildren(...(refused && refused(error) ? [] : [problem(error)]));
      return;
    }
    if (call !== asked || !dialog.open) return;
    const files = Array.isArray(answer.files) ? answer.files : [];
    const warnings = Array.isArray(answer.warnings) ? answer.warnings : [];
    preview = { ...answer, files };
    made = wanted;
    slot.replaceChildren(
      ...(warnings.length ? [notice("warn", warnings.map((text) => el("div", {}, text)))] : []),
      ...files.map(diffView));
    note.textContent = proposing ? "Nothing changes until the pull request is merged."
      : files.length === 1 ? `${verb} writes this one file.` : `${verb} writes these ${files.length} files.`;
    gate();
  }

  async function write() {
    const { files, summary } = preview;
    let answer;
    try {
      answer = await view.api.post("/relationships/apply", { change: made, files: files.map((file) => ({ path: file.path, baseSha: file.baseSha })) });
    } catch (error) {
      if (error.code === "aborted" || !dialog.open) return;
      // The file changed since the diff was made: nothing was written, and the diff is old.
      const stale = Boolean(error.path) || /changed since/.test(error.message);
      if (stale) {
        preview = null;
        const again = el("button", { type: "button", class: "plain", onclick: () => run() }, "Look at the change again");
        say(notice("bad", error.message), again);
        again.focus({ preventScroll: true });
      } else say(problem(error));
      return;
    }
    const written = Array.isArray(answer.written) ? answer.written : [];
    dialog.finish([
      notice("ok", "Wrote ", written.flatMap((path, index) => [index ? (index === written.length - 1 ? " and " : ", ") : null, mono(path)]), ". ",
        el("b", {}, answer.next || "Run ml build to use it.")),
      summary ? el("p", { class: "rel-result-summary" }, summary) : null,
    ]);
    if (onSaved) onSaved({ summary, written });
  }

  async function propose() {
    const { files, summary } = preview;
    say(el("div", { class: "rel-proposal" },
      el("div", { class: "rel-proposal-head" }, el("span", { class: "rel-pill" }, "Opening")),
      el("p", {}, "Opening the pull request on GitHub…")));
    let answer;
    try {
      answer = await view.propose({ kind: made.kind, change: made });
    } catch (error) {
      if (!dialog.open) return;
      const copy = el("button", { type: "button", class: "plain", onclick: () => copyText(view.root, diffText(files), "YAML copied.") }, "Copy YAML");
      say(notice("bad", (error && error.message) || "The pull request couldn't be opened. Nothing was changed."), copy);
      return;
    }
    const pr = (answer && answer.pr) || answer || {};
    const url = typeof pr.url === "string" && /^https?:\/\//.test(pr.url) ? pr.url : null;
    dialog.finish(el("div", { class: "rel-proposal" },
      el("div", { class: "rel-proposal-head" }, el("span", { class: "rel-pill ok" }, "Pull request opened")),
      summary ? el("p", { class: "rel-proposal-title" }, summary) : null,
      el("p", {}, `${pr.number != null ? `Pull request #${pr.number}. ` : ""}Nothing changes until it is merged; the run after the merge builds it.`),
      el("p", { class: "rel-proposal-note" }, "It builds with samples only and no secrets until an admin presses Build with secrets."),
      url ? el("a", { class: "rel-link", href: url, target: "_blank", rel: "noopener" }, "Open the pull request on GitHub") : null));
  }

  save.addEventListener("click", async () => {
    if (!preview || busy) return;
    busy = true;
    gate();
    say();
    try {
      await (proposing ? propose() : write());
    } finally {
      busy = false;
      gate();
    }
  });

  return {
    // The fields changed: the diff is made again, a moment after the last change.
    update({ now = false } = {}) {
      clearTimeout(timer);
      preview = null;
      gate();
      if (now) run();
      else timer = setTimeout(run, 250);
    },
    // The fields are changing: Save goes off until update() has made the new diff.
    hold() {
      clearTimeout(timer);
      asked += 1;
      preview = null;
      gate();
    },
  };
}
