// The Runs page of ml dev (contract Part 11, D24):
//
//   /jobs             a card for each job of jobs.yml, as a dashboard's cards are: what starts it, how
//                     its last run went in large type, its runs so far as bars (a bar is a run: its
//                     height how long it took, its colour how it went; a press opens it), its steps
//                     in order, and Run now or Cancel. While it runs, the card says which step it is
//                     on. Schedules has its switch beside the title; without --schedule, a line under
//                     the cards says how to turn it on.
//                     Under them the recent runs, listed as Metrics and Tables list: a row of choices
//                     (all, the failed ones, one job's), then the newest first under Today, Yesterday
//                     and Earlier, ten to begin with
//   /jobs?job=daily   one job's runs;   /jobs?result=failed   the ones that failed
//   /jobs?run=<id>    one run: how it went in a line, its steps, and its log, which grows while the
//                     run does. Beside them the job's other recent runs, this one lit: a press goes
//                     from one to the next (in narrow space they are under the log)
//
// A host serves the same page for the jobs it runs itself (the cloud's Runs): GET /jobs then says
// scheduler.hosted, and a run may carry the commit it was of, {sha, message, url}. Who may not run
// jobs (settings.can.run_jobs) sees no Run now.
//
// It adds itself through registerPage (11.6.5), shown when the server says features.jobs;
// plugins.js imports it. jobs.css holds its styles.
//
// GET /jobs and /jobs/runs draw the page (D24.4). After that the server's events keep it
// current: job-queued, job-started, job-step and job-finished carry the run, job-log the new
// lines. Without the event stream the page asks again every two seconds while a run is going.
//
// While a job runs, the frame says so on every other page (D24.3): "Job daily running · step 2
// of 2 (ml build)", in a host's top bar, or at the top right of the page beside ml dev's sidebar,
// where it moves nothing. The line starts from the mount hook (registerMount), and the job events
// come on the page's one event stream (registerEvent): this module opens no stream of its own.
//
// Everything from jobs.yml, a run or a log is drawn as text. The module first came as a stub
// from F0-seams-11, which is why it still ends with an empty export.

import { choiceRow, listFromTop } from "./controls/choices.js";
import { el, steadily } from "./dom.js";
import { fileLine, projectFile } from "./fileline.js";
import { plural } from "./format.js";
import { icon } from "./icons.js";
import { kept } from "./lineage/parts.js";
import { copyText } from "./logs.js";
import { catalogStyles, pageLink } from "./metrics/tiles.js";
import { registerEvent, registerMount, registerPage } from "./ml.js";
import { allowed } from "./registry.js";
import { toast } from "./toast.js";
import { attachTip, tipNode } from "./tooltip.js";

const ACTIVE = new Set(["queued", "waiting", "running"]);
// The eight statuses of a run (D24.5): the word, the tile's colour and its drawing.
const STATUS = {
  queued: ["Queued", "idle", "clock"], waiting: ["Waiting", "idle", "clock"], running: ["Running", "run", "spin"], succeeded: ["Succeeded", "ok", "check"],
  failed: ["Failed", "bad", "cross"], canceled: ["Canceled", "idle", "stop"], timed_out: ["Timed out", "bad", "clock"], skipped: ["Skipped", "idle", "skip"],
};
const NONE = ["", "idle", "dash"]; // no status at all: nothing happened
const FEW_RUNS = 10; // the recent runs shown before "All 34 runs"
const FEW_JOBS = 12; // the cards shown before "All 20 jobs"
const FEW_STEPS = 3; // a job's steps before "+4"
const BARS = 20; // a card shows this many of its job's runs
const KEPT = 50; // the server keeps this many runs, and answers at most this many
const JOB_EVENTS = ["job-queued", "job-started", "job-step", "job-finished", "job-log"];
const LOG_LINES = 2000; // the page keeps the newest lines of a long log; the file has them all
const POLL_MS = 2000;
const IDLE_POLLS = 8; // without the event stream, and with no run going: one look in this many

// ---- small pieces ----

// 18 px drawings, which icons.js doesn't have.
const GLYPHS = {
  play: "M6 4 L14 9 L6 14 Z",
  stop: "M5.5 5.5 H12.5 V12.5 H5.5 Z",
  check: "M4 9.5 L7.5 13 L14 5.5",
  cross: "M5 5 L13 13 M13 5 L5 13",
  clock: "M9 3 A6 6 0 1 0 9 15 A6 6 0 1 0 9 3 M9 5.8 V9 L11.2 10.4",
  dash: "M5.5 9 H12.5",
  skip: "M5 5 L10 9 L5 13 M13 5 V13",
  spin: "M9 3 A6 6 0 1 1 3 9",
  download: "M9 3 V11.5 M5.5 8 L9 11.5 L12.5 8 M4 14.5 H14",
  // what starts a job: a commit on its line, a branch coming back in, an arrow from the job before, a pointer
  commit: "M9 6 A3 3 0 1 0 9 12 A3 3 0 1 0 9 6 M2.5 9 H6 M12 9 H15.5",
  pull: "M5 3 A1.8 1.8 0 1 0 5 6.6 A1.8 1.8 0 1 0 5 3 M5 11.4 A1.8 1.8 0 1 0 5 15 A1.8 1.8 0 1 0 5 11.4 M13 11.4 A1.8 1.8 0 1 0 13 15 A1.8 1.8 0 1 0 13 11.4 M5 6.6 V11.4 M13 11.4 V8 A3.2 3.2 0 0 0 9.8 4.8 H9.2",
  after: "M4.5 4 V8 A3 3 0 0 0 7.5 11 H13.5 M10.5 8 L13.5 11 L10.5 14",
  hand: "M5 3.5 V13.6 L7.9 11.2 L9.9 15 L11.6 14.1 L9.7 10.4 H13.2 Z",
};
function glyph(name, size = 16, width = 1.5) {
  return el("svg:svg", { width: size, height: size, viewBox: "0 0 18 18", "aria-hidden": "true", class: `icon${name === "spin" ? " jobs-spin" : ""}` },
    el("svg:path", { d: GLYPHS[name], fill: "none", stroke: "currentColor", "stroke-width": width, "stroke-linecap": "round", "stroke-linejoin": "round" }));
}
const mono = (text) => el("span", { class: "mono" }, text);
const words = (status) => String(status || "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
const known = (status) => (status ? STATUS[status] || [words(status), "idle", "dash"] : NONE);
// How it went, as a soft tile: the same place, size and shape as a metric's or a table's. The words beside it say it too.
const tile = (status) => el("span", { class: `jobs-tile ${known(status)[1]}`, "aria-hidden": "true" }, glyph(known(status)[2], 15, 1.8));
// What starts a job, as a drawing before the words that say it.
const START = [["schedules", "clock"], ["after", "after"], ["push", "commit"], ["pullRequest", "pull"]];
function startGlyph(job) {
  const triggers = job.triggers || {};
  const [, name] = START.find(([key]) => list(triggers[key] === true ? [true] : triggers[key] || null).length) || [null, "hand"];
  return glyph(name, 14, 1.6);
}
// "ml build --select +fct_orders" as a card says it: "build". The whole of it is on hover and on the run's page.
const shortStep = (command) => String(command).replace(/^ml /, "").replace(/ --.*$/, "");
// A step the run has not reached has its number where its result will be.
const numberTile = (n) => el("span", { class: "jobs-tile idle number", "aria-hidden": "true" }, String(n));
// How long something took beside the others: the small bar of the Tables list. Square roots, so a
// long one leaves the short ones to be seen.
function track(seconds, most) {
  const bar = el("i", {});
  bar.style.width = `${typeof seconds === "number" && most > 0 ? Math.max(6, Math.sqrt(seconds / most) * 100) : 0}%`;
  return el("span", { class: "jobs-track", "aria-hidden": "true" }, bar);
}
const list = (value) => (Array.isArray(value) ? value : value == null || value === "" ? [] : [value]);
const and = (nodes) => nodes.flatMap((node, i) => (i === 0 ? [node] : [i === nodes.length - 1 ? " and " : ", ", node]));

// ---- times: in a zone, and on this computer ----

function partsIn(date, zone) {
  const read = (timeZone) => new Intl.DateTimeFormat("en-GB", {
    timeZone, weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
    second: "2-digit", hourCycle: "h23", timeZoneName: "short",
  }).formatToParts(date);
  let found;
  try { found = read(zone || undefined); } catch (_) { found = read("UTC"); }
  const get = (type) => (found.find((part) => part.type === type) || {}).value || "";
  return {
    weekday: get("weekday"), day: get("day"), month: get("month"), time: `${get("hour")}:${get("minute")}`, seconds: get("second"),
    key: `${get("year")}-${get("month")}-${get("day")}`, zone: zone === "UTC" ? "UTC" : get("timeZoneName"),
  };
}

// An instant as a person says it, on this computer's clock: {text: "Today, 16:22", title: the whole of it, and UTC}.
export function moment(at, { now = new Date() } = {}) {
  const date = new Date(at);
  if (!at || Number.isNaN(date.getTime())) return null;
  const here = partsIn(date, null);
  const utc = partsIn(date, "UTC");
  const day = [["Today", 0], ["Yesterday", -1], ["Tomorrow", 1]].find(([, by]) => {
    const other = new Date(now);
    other.setDate(other.getDate() + by);
    return partsIn(other, null).key === here.key;
  });
  const year = here.key.slice(0, 4) === partsIn(now, null).key.slice(0, 4) ? "" : ` ${here.key.slice(0, 4)}`;
  const whole = (parts) => `${parts.weekday} ${parts.day} ${parts.month}, ${parts.time}:${parts.seconds} ${parts.zone}`;
  return {
    text: `${day ? day[0] : `${here.weekday} ${here.day} ${here.month}${year}`}, ${here.time}`,
    title: here.zone === "UTC" ? whole(utc) : `${whole(here)} (${whole(utc)})`,
  };
}

// "4.2 s", "38 s", "1m 06s".
export function took(seconds, { whole = false } = {}) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "";
  if (seconds >= 60) return `${Math.floor(seconds / 60)}m ${String(Math.floor(seconds % 60)).padStart(2, "0")}s`;
  return `${whole || seconds >= 30 ? Math.round(seconds) : seconds.toFixed(1)} s`;
}
const secondsBetween = (from, to) => {
  const value = (new Date(to).getTime() - new Date(from).getTime()) / 1000;
  return Number.isFinite(value) ? Math.max(0, value) : null;
};
// How long a finished run took: the server's own figure (the one its summary names), else from its times.
const duration = (run) => (!run ? "" : typeof run.seconds === "number" ? took(run.seconds)
  : run.startedAt && run.finishedAt ? took(secondsBetween(run.startedAt, run.finishedAt)) : "");

// ---- a schedule in words: "Mon–Fri 15:30 UTC", "Every hour, Mon–Fri" ----

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
function daysOf(field) {
  if (field === "*") return "";
  const named = field.split(",").map((part) => {
    const range = /^([0-7])(?:-([0-7]))?$/.exec(part);
    if (!range) return null;
    return range[2] === undefined || range[2] === range[1] ? DAYS[range[1]] : `${DAYS[range[1]]}–${DAYS[range[2]]}`;
  });
  return named.includes(null) ? null : named.join(", ");
}
// The common shapes only; anything else returns null and the page shows the expression.
export function describeCron(cron, zone = "UTC") {
  const fields = String(cron || "").trim().split(/\s+/);
  if (fields.length !== 5) return null;
  const [minute, hour, dayOfMonth, month, dayOfWeek] = fields;
  const days = daysOf(dayOfWeek);
  if (dayOfMonth !== "*" || month !== "*" || days === null) return null;
  const on = days ? `, ${days}` : "";
  const number = (text) => (/^\d{1,2}$/.test(text) ? Number(text) : null);
  const every = (text) => { const found = /^\*\/(\d{1,2})$/.exec(text); return found ? Number(found[1]) : null; };
  const m = number(minute);
  const h = number(hour);
  if (m !== null && h !== null && m < 60 && h < 24) {
    return `${days || "Every day"} ${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")} ${zone}`;
  }
  if (m !== null && m < 60 && hour === "*") return `Every hour${m ? ` at :${String(m).padStart(2, "0")}` : ""}${on}`;
  if (minute === "*" && hour === "*") return `Every minute${on}`;
  if (every(minute) && hour === "*") return `Every ${every(minute)} minutes${on}`;
  if (m === 0 && every(hour)) return `Every ${every(hour)} hours${on}`;
  return null;
}

// ---- the styles, once per page ----

const STYLED = new WeakMap(); // the shadow root -> its stylesheet, and a promise of it
function styles(root) {
  const home = root.getRootNode();
  if (!STYLED.get(home)?.sheet.parentNode) { // none yet, or one a page unmounted from here took away
    const sheet = el("link", { rel: "stylesheet", href: new URL("./jobs.css", import.meta.url).href });
    STYLED.set(home, { sheet, ready: new Promise((resolve) => {
      sheet.addEventListener("load", resolve);
      sheet.addEventListener("error", resolve);
    }) });
    (home instanceof Document ? home.head : home).append(sheet);
  }
  return STYLED.get(home).ready;
}

// ---- the server's events, and the frame's line ----

const stepOf = (run, count) => {
  const steps = list(run.steps);
  const at = steps.find((step) => step.status === "running") || steps[steps.length - 1];
  if (!at) return null;
  const total = count || 0;
  return { index: at.index, command: at.command, total: Math.max(total, at.index, steps.length) };
};

// D24.1's line: "Job daily running · step 2 of 2 (ml build)".
export function statusText(run, count) {
  const at = stepOf(run, count);
  return `Job ${run.job} running${at ? ` · step ${at.index} of ${at.total} (${at.command})` : ""}`;
}

const HUBS = new WeakMap(); // the page's wrapper -> its hub

// One per mounted page, from the mount hook: the page's job events, handed to whoever
// listens, and the frame's line. It ends with unmount().
function hubFor(ctx) {
  const root = ctx.root;
  let hub = HUBS.get(root);
  if (hub) return hub;
  const listeners = new Set();
  const counts = new Map(); // job -> how many steps it has
  let current = null; // the run that is running
  let hellos = 0;
  const text = el("span", {});
  const line = el("span", { class: "jobs-status", role: "status" }, el("span", { class: "jobs-dot", "aria-hidden": "true" }), text);
  line.hidden = true;
  const draw = () => {
    // Last in a host's bar: at the far right when there is room, else on a row of its own.
    // Beside ml dev's sidebar: at the top of the page's column, under the banners.
    if (!line.isConnected) root.querySelector(".top > .top-right")?.after(line);
    if (!line.isConnected) root.querySelector(".content > .status-slot")?.append(line);
    line.hidden = !current;
    const said = current ? statusText(current, counts.get(current.job)) : "";
    if (text.textContent !== said) text.textContent = said;
  };
  const note = (run) => {
    if (!run || !run.id) return;
    if (run.status === "running") current = run;
    else if (current && current.id === run.id) current = null;
    draw();
  };
  hub = {
    // ml.js listens to the server's events in ml dev's own page, when the server has a stream.
    live: Boolean(ctx.features.events) && ctx.settings.chrome === "full" && typeof EventSource === "function",
    on(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    // An event from the page's stream (registerEvent). The stream says hello each time it
    // connects: after the first, what happened in the gap is asked for again.
    emit(name, data) {
      if (name === "hello") {
        hellos += 1;
        if (hellos === 1) return;
        name = "reconnected";
        if (!listeners.size) hub.read();
      } else if (name !== "job-log") note(data.run);
      for (const each of [...listeners]) {
        try { each(name, data); } catch (error) { console.error(error); }
      }
    },
    // What was just read: the jobs' step counts and the run that is running, if any.
    seed(jobs, runs) {
      for (const job of jobs) counts.set(job.name, list(job.steps).length);
      const going = jobs.map((job) => job.activeRun && { ...job.activeRun, job: job.name }).find((run) => run && run.status === "running");
      current = runs.find((run) => run.status === "running") || (going && !runs.some((run) => run.id === going.id) ? going : null);
      draw();
    },
    // For the frame's line on a page that isn't Jobs: is a job running now?
    async read() {
      try {
        const api = ctx.client(ctx.signal);
        const [jobs, runs] = await Promise.all([api.get("/jobs"), api.get("/jobs/runs?limit=20")]);
        if (!ctx.signal.aborted) hub.seed(list(jobs.jobs), list(runs.items));
      } catch (_) { /* the next event says */ }
    },
    note,
  };
  ctx.signal.addEventListener("abort", () => {
    listeners.clear();
    line.remove();
    HUBS.delete(root);
  }, { once: true });
  HUBS.set(root, hub);
  return hub;
}

// ---- the log ----

// A line of ml's output with its mark in colour: ✓ green, ✗ red, ! bright, pending lines dim, and
// the headings bright: the job's own, and the rule each step begins with.
function logLine(number, value) {
  const found = /^(\s*)(✓|!|✗|──|·)(.*)$/.exec(value);
  const kind = found ? { "✓": "ok", "!": "w", "✗": "e", "──": "h" }[found[2]] || "d" : null;
  let body;
  if (!found) body = number <= 2 && /^\s*Job /.test(value) ? el("span", { class: "h" }, value) : value;
  else if (kind === "d" || kind === "h") body = [found[1], el("span", { class: kind }, found[2] + found[3])];
  else body = [found[1], el("span", { class: kind }, found[2]), found[3]];
  return el("div", { class: `jobs-lg${kind === "e" ? " bad" : ""}` }, el("span", { class: "n" }, number), el("span", {}, body));
}

function createLog(view, run) {
  const count = el("span", { class: "jobs-log-count" });
  // Nothing to read yet says so (jobs.css draws data-empty while there are no lines).
  const lines = el("div", { class: "jobs-log-lines", role: "log", "aria-label": "Log", tabindex: "0", "data-empty": ACTIVE.has(run.status) ? "The log begins when the run does." : "This run wrote no log." });
  const node = el("section", { class: "jobs-log", "aria-label": "Log" },
    el("div", { class: "jobs-log-head" },
      el("h2", { class: "jobs-log-title" }, "Log", count),
      el("a", { class: "jobs-log-file", href: `${view.settings.apiBase}/jobs/runs/${encodeURIComponent(run.id)}/log`, download: `${run.id}.log`, title: `data/logs/runs/${run.id}.log` },
        glyph("download", 14), "Download")),
    lines);
  let total = 0;
  let live = ACTIVE.has(run.status);
  let loaded = false;
  let waiting = []; // lines that came while the log was being read
  let held = []; // the text of the lines on screen, to line new ones up with
  let level = false; // whether the lines that come are past what was read

  function say() {
    const n = total.toLocaleString("en-GB");
    const cut = total > LOG_LINES ? `, the last ${LOG_LINES.toLocaleString("en-GB")} shown` : "";
    count.textContent = total ? `${n} line${total === 1 ? "" : "s"}${cut}${live ? ", live" : ""}` : "";
  }
  function add(more) {
    if (!more.length) return;
    const pinned = lines.scrollHeight - lines.scrollTop - lines.clientHeight < 40;
    for (const value of more) {
      total += 1;
      if (value.trim() || lines.childElementCount) lines.append(logLine(total, value)); // not the blank lines it begins with
      held.push(value);
    }
    while (lines.childElementCount > LOG_LINES) lines.firstElementChild.remove();
    if (held.length > LOG_LINES) held = held.slice(-LOG_LINES);
    if (pinned) lines.scrollTop = lines.scrollHeight;
    say();
  }
  // The server writes a line to the file, then sends it up to a second later: what comes just after
  // the file was read may be in it already. Only what follows it is new.
  function news(more) {
    if (level) return more;
    for (let from = 0; from < held.length; from += 1) {
      const same = Math.min(held.length - from, more.length);
      let at = 0;
      while (at < same && held[from + at] === more[at]) at += 1;
      if (at < same) continue;
      const rest = more.slice(held.length - from);
      level = rest.length > 0;
      return rest;
    }
    level = true;
    return more;
  }
  function set(text) {
    const all = String(text).replace(/\r\n/g, "\n").split("\n");
    if (all[all.length - 1] === "") all.pop();
    // Someone who scrolled up to read stays there when the log is read again.
    const reading = lines.scrollHeight - lines.scrollTop - lines.clientHeight >= 40 ? lines.scrollTop : null;
    lines.replaceChildren();
    held = [];
    total = Math.max(0, all.length - LOG_LINES);
    add(all.slice(-LOG_LINES));
    lines.scrollTop = reading === null ? lines.scrollHeight : reading;
    say();
  }
  async function read() {
    const extra = typeof view.settings.headers === "function" ? view.settings.headers() : view.settings.headers || {};
    try {
      const response = await fetch(`${view.settings.apiBase}/jobs/runs/${encodeURIComponent(run.id)}/log`, {
        credentials: view.settings.credentials, signal: view.signal, headers: { Accept: "text/plain", ...extra },
      });
      if (!response.ok) throw new Error(response.status === 404 ? "This run's log is gone." : `The server answered ${response.status}.`);
      const text = await response.text();
      if (view.signal.aborted) return;
      set(text);
      const late = waiting;
      waiting = [];
      loaded = true;
      level = false;
      add(news(late));
    } catch (error) {
      if (view.signal.aborted) return;
      loaded = true;
      if (!total) lines.replaceChildren(el("div", { class: "jobs-lg" }, el("span", { class: "n" }, ""), el("span", { class: "d" }, error.message)));
    }
  }
  say();
  read();
  return {
    node,
    id: run.id,
    append(more) {
      if (loaded) add(news(more));
      else waiting.push(...more);
    },
    // The run ended, or the page asked again: the file is read whole, so nothing is missing or twice.
    reread({ ended = false } = {}) {
      if (ended) {
        live = false;
        lines.setAttribute("data-empty", "This run wrote no log.");
      }
      loaded = false;
      return read();
    },
  };
}

// ---- the page ----

async function renderJobsPage(main, view) {
  await Promise.all([styles(view.root), catalogStyles(main)]);
  if (view.stale()) return;
  const hub = HUBS.get(view.root) || hubFor({ root: view.root, settings: view.settings, features: view.features, client: view.client, signal: view.signal });
  // The jobs and the runs, asked for again when a run changed meanwhile: that answer can be older than
  // the event, and a run that has ended would show as running until the next one.
  let heard = 0;
  const hearing = hub.on((name) => { if (name !== "job-log") heard += 1; });
  view.signal.addEventListener("abort", hearing, { once: true });
  async function ask({ jobs = true } = {}) {
    for (;;) {
      const before = heard;
      const found = await Promise.all([jobs ? view.api.get("/jobs") : null, view.api.get(`/jobs/runs?limit=${KEPT}`)]);
      if (heard === before || view.stale()) return found;
    }
  }
  const [listing, recent] = await ask();
  if (view.stale()) return;

  const state = {
    scheduler: listing.scheduler || {},
    error: (listing.jobsFile && listing.jobsFile.error) || null,
    jobs: list(listing.jobs),
    elsewhere: list(listing.elsewhere),
    runs: list(recent.items),
  };
  hub.seed(state.jobs, state.runs);

  const place = view.settings.chrome === "embedded" ? "Jobs" : "Runs"; // ml dev's sidebar calls the page Runs, as the cloud's does
  const home = `${view.settings.basePath}/jobs`;
  const runHref = (id) => `${home}?run=${encodeURIComponent(id)}`;
  const jobNamed = (name) => state.jobs.find((job) => job.name === name) || null;
  const titleOf = (name) => (jobNamed(name) || {}).title || name;
  const zoneOf = (job) => (job && job.triggers && job.triggers.timezone) || "UTC";
  // The job's last run, with what the list of runs knows about it.
  const lastOf = (job) => (job.lastRun ? state.runs.find((run) => run.id === job.lastRun.id) || job.lastRun : null);
  // The job's run that is queued, waiting or running: the server names it (activeRun); the
  // list of runs, which the events keep current, has the last word on its status.
  const activeOf = (job) => {
    const named = job.activeRun ? state.runs.find((run) => run.id === job.activeRun.id) || { ...job.activeRun, job: job.name } : null;
    if (named && ACTIVE.has(named.status)) return named;
    return state.runs.find((run) => run.job === job.name && ACTIVE.has(run.status)) || null;
  };
  const startedBy = (run) => {
    const after = list((jobNamed(run.job) || { triggers: {} }).triggers.after);
    return { manual: "By hand", schedule: "On schedule", commit: "On a commit", push: "On a push", rerun: "Run again", setup: "When it was connected", after: after.length ? `After ${after.map(titleOf).join(" or ")}` : "After another job" }[run.trigger] || words(run.trigger);
  };
  // How it went, or where it is: "Succeeded", "Failed at step 2", "Running, step 1 of 2".
  const stepsOf = (run) => Math.max(list((jobNamed(run.job) || {}).steps).length, list(run.steps).length);
  function result(run) {
    const [word, tone] = known(run.status);
    const bad = list(run.steps).find((step) => step.status === "failed" || step.status === "timed_out");
    const at = run.status === "running" ? stepOf(run, stepsOf(run)) : null;
    const where = stepsOf(run) < 2 ? "" : at ? `, step ${at.index} of ${at.total}` : run.status === "failed" && bad ? ` at step ${bad.index}` : "";
    return el("span", { class: `jobs-result ${tone}` }, `${word}${where}`);
  }
  // How long it took; while it runs, a clock.
  const length = (run) => (run.status === "running" && run.startedAt
    ? el("span", { class: "jobs-tick", "data-since": run.startedAt }, took(secondsBetween(run.startedAt, new Date()), { whole: true })) : duration(run) || null);
  const time = (at) => {
    const said = moment(at);
    return said ? el("span", { title: said.title }, said.text) : null;
  };
  const dotted = (parts) => parts.filter(Boolean).flatMap((part, i) => (i ? [" · ", part] : [part]));

  function upsert(run) {
    if (!run || !run.id) return;
    const at = state.runs.findIndex((each) => each.id === run.id);
    if (at >= 0) state.runs[at] = run;
    else state.runs.unshift(run);
    const job = jobNamed(run.job);
    if (job && (!job.lastRun || job.lastRun.id.localeCompare(run.id, "en", { numeric: true }) <= 0)) job.lastRun = { id: run.id, status: run.status, finishedAt: run.finishedAt || null };
    if (job && ACTIVE.has(run.status)) job.activeRun = { id: run.id, status: run.status, startedAt: run.startedAt || null };
    else if (job && job.activeRun && job.activeRun.id === run.id) job.activeRun = null;
    hub.note(run);
  }

  // A button's call: off while it runs (which takes the keyboard's focus away), then the page
  // is drawn again and the focus goes back to the button that stands in its place.
  const act = async (button, call) => {
    const key = button.getAttribute("data-key");
    button.disabled = true;
    try {
      await call();
    } catch (error) {
      if (error.code !== "aborted") toast(view.root, error.message);
    } finally {
      button.disabled = false;
      if (!view.stale()) draw(key);
    }
  };
  // Run now stays on the page, where the job's card then says how far it is; Run again, on a run's page, opens the new run.
  const runNow = (job, open) => (event) => act(event.currentTarget, async () => {
    const answer = await view.api.post(`/jobs/${encodeURIComponent(job)}/run`);
    upsert(answer.run);
    if (open && answer.run) view.go(runHref(answer.run.id));
  });
  const cancel = (id) => (event) => {
    if (event.detail > 1) return; // the second press of a double click on Run now, whose place Cancel took
    act(event.currentTarget, async () => upsert((await view.api.post(`/jobs/runs/${encodeURIComponent(id)}/cancel`)).run));
  };
  const pause = (paused) => (event) => act(event.currentTarget, async () => {
    state.scheduler = await view.api.post("/jobs/schedules", { paused });
    heard += 1; // what was being asked meanwhile is older than this: it is asked again
  });

  // ---- the list: Schedules beside the title, the jobs, the runs ----
  const may = allowed(view, "run_jobs");
  const hasSchedules = () => state.jobs.some((job) => list((job.triggers || {}).schedules).length);
  function schedulesSwitch() {
    const { on, paused } = state.scheduler;
    if (!on || !allowed(view, "manage_environments") || !hasSchedules()) return null;
    return el("button", { type: "button", class: "jobs-switch", role: "switch", "aria-checked": String(!paused), "data-key": "pause", title: paused ? "Paused: no schedule starts a job" : "On: jobs start on their schedules", onclick: pause(!paused) },
      "Schedules", el("i", {}));
  }
  // What doesn't start by itself here, and the command that turns it on.
  function offNote() {
    const { on, onCommit, environment } = state.scheduler;
    const schedules = !on && hasSchedules();
    const commits = !onCommit && state.jobs.some((job) => (job.triggers || {}).push);
    if (!schedules && !commits) return null;
    const command = ["ml dev", on || schedules ? "--schedule" : null, onCommit || commits ? "--on-commit" : null,
      environment && environment !== "local" ? `--environment ${environment}` : null].filter(Boolean).join(" ");
    const copy = el("button", { type: "button", class: "jobs-copy", title: "Copy the command", "aria-label": `Copy the command ${command}`, "data-key": "copy" }, el("code", {}, command), icon("copy", 13));
    copy.addEventListener("click", () => copyText(view.root, command, "Command copied."));
    return el("p", { class: "jobs-note" }, schedules && commits ? "Schedules and pushes are off on this computer. Turn them on with " : schedules ? "Schedules are off on this computer. Turn them on with " : "Pushes are off on this computer. Turn them on with ", copy);
  }

  // What the reader opened stays open: through the next event, and when they come back to the page.
  const memo = kept(view, "runs");
  const opened = new Set(list(memo.get()));
  const turn = (key) => (event) => {
    if (opened.has(key)) opened.delete(key);
    else opened.add(key);
    memo.set(opened.size ? [...opened] : null);
    draw(event.currentTarget.getAttribute("data-key"));
  };
  // The first few of some things, and "+4", which opens the rest in place.
  function some(things, key, few = FEW_STEPS) {
    if (things.length <= few) return things;
    const open = opened.has(key);
    return [...(open ? things : things.slice(0, few)),
      el("button", { type: "button", class: "jobs-more", "aria-expanded": String(open), "data-key": `more:${key}`, onclick: turn(key) }, open ? "Show fewer" : `+${things.length - few}`)];
  }
  const heads = (names) => el("div", { class: "jobs-heads", role: "row" }, names.map((name) => el("span", { role: "columnheader" }, name || el("span", { class: "sr" }, "Actions"))));
  // The whole row, or card, opens its run, as a row of the Metrics list opens its metric.
  function opens(row, to) {
    if (!to) return row;
    row.classList.add("opens");
    row.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (event.target.closest("a, button") || String(window.getSelection() || "")) return;
      view.go(to);
    });
    return row;
  }

  // What starts a job, in words, and when it next does.
  function starts(job) {
    const triggers = job.triggers || {};
    const { on, paused, onCommit, hosted } = state.scheduler;
    const zone = zoneOf(job);
    // The schedule's clock is named where it isn't this computer's.
    const ours = partsIn(new Date(), zone).time === partsIn(new Date(), null).time;
    const zoneName = ours ? "" : partsIn(new Date(), zone).zone;
    const said = list(triggers.schedules).map((cron) => {
      const text = describeCron(cron, zoneName);
      return el("span", { title: `${cron} (${zone})` }, text ? text.trim() : [mono(cron), ` ${zoneName}`]);
    });
    const scheduled = said.length > 0;
    if (list(triggers.after).length) said.push(el("span", {}, `After ${list(triggers.after).map(titleOf).join(" or ")}`));
    if (triggers.push) said.push(el("span", {}, onCommit && !hosted ? "On each commit" : "On push"));
    if (triggers.pullRequest) said.push(el("span", {}, "On pull request"));
    if (!said.length) said.push(el("span", {}, "By hand"));
    const at = on && !paused && scheduled ? moment(list(job.nextRuns)[0]) : null;
    return {
      line: el("div", { class: "jobs-starts" }, startGlyph(job), el("div", { class: "jobs-starts-says" }, some(said, `starts:${job.name}`, 1))),
      next: on && paused && scheduled ? el("span", { class: "jobs-next" }, "Paused")
        : at ? el("span", { class: "jobs-next", title: at.title }, `Next ${at.text.replace(/^To/, "to")}${ours ? "" : " here"}`)
          : triggers.pullRequest && !hosted && said.length === 1 ? el("span", { class: "jobs-next" }, "Only in the cloud") : null,
    };
  }
  // A job's steps in order. While it runs, the ones that are done, and the one it is on.
  function flow(job, run) {
    const at = run && run.status === "running" ? stepOf(run, 0) : null;
    const steps = list(job.steps).map((command, i) => {
      const where = !at ? "" : i + 1 < at.index ? " done" : i + 1 === at.index ? " on" : "";
      return el("span", { class: `jobs-flow-step${where}`, title: String(command) }, shortStep(command));
    });
    return el("div", { class: "jobs-flow", role: "group", "aria-label": "Steps" }, some(steps, `steps:${job.name}`).flatMap((node, i) => (i && !node.matches("button") ? [icon("right", 11), node] : [node])));
  }
  // Its runs so far that did start, the newest at the right. The list below has the same runs as links for a
  // keyboard and a screen reader, so the bars are for the eye and the pointer.
  function history(job) {
    const runs = state.runs.filter((run) => run.job === job.name && run.startedAt).slice(0, BARS).reverse();
    const lasted = (run) => (typeof run.seconds === "number" ? run.seconds : secondsBetween(run.startedAt, run.finishedAt || new Date()) || 0);
    const most = Math.max(...runs.map(lasted), 1);
    return el("div", { class: "jobs-bars", "aria-hidden": "true" }, runs.map((run) => {
      const fill = el("i", {});
      fill.style.height = `${Math.max(20, Math.sqrt(lasted(run) / most) * 100)}%`;
      const bar = pageLink(view, runHref(run.id), fill, { class: `jobs-bar ${known(run.status)[1]}`, tabindex: "-1" });
      const at = moment(run.startedAt);
      tips.push(attachTip(bar, () => tipNode({ title: at ? at.text : "", chip: null, notes: [[result(run).textContent, duration(run)].filter(Boolean).join(" · ")] })));
      return bar;
    }));
  }
  function jobCard(job) {
    const last = activeOf(job) || lastOf(job); // while a run is going, the card is about that run
    const going = Boolean(last && ACTIVE.has(last.status));
    const running = going && last.status === "running";
    const title = job.title || job.name;
    const to = last ? runHref(last.id) : null;
    const { line, next } = starts(job);
    const at = running ? stepOf(last, list(job.steps).length) : null;
    const under = !last ? null : running ? dotted([at && at.total > 1 ? `Step ${at.index} of ${at.total}` : null, length(last)])
      : last.status === "queued" ? "Starts after the run before it" : last.status === "waiting" ? "Another ml command is running"
        : dotted([time(last.startedAt || last.finishedAt), duration(last)]);
    const button = !may ? null : going
      ? el("button", { type: "button", class: "jobs-press stop", "data-key": `act:${job.name}`, "aria-label": `Cancel: ${title}`, onclick: cancel(last.id) }, glyph("stop", 14, 1.8), "Cancel")
      : el("button", { type: "button", class: "jobs-press", "data-key": `act:${job.name}`, "aria-label": `Run now: ${title}`, onclick: runNow(job.name) }, glyph("play", 14, 1.8), "Run now");
    return opens(el("section", { class: `jobs-job${running ? " running" : ""}`, "data-job": job.name, "aria-label": title },
      el("div", { class: "jobs-job-top" }, el("div", { class: "jobs-lines" },
        to ? pageLink(view, to, title, { class: "jobs-title", title: going ? "Open this run" : "Open its last run", "data-key": `job:${job.name}` }) : el("span", { class: "jobs-title" }, title), line), button),
      el("div", { class: "jobs-job-now" },
        el("div", { class: `jobs-big ${last ? known(last.status)[1] : "none"}` }, last ? [glyph(known(last.status)[2], 20, 1.9), running ? "Running" : result(last).textContent] : "Not run yet"),
        el("div", { class: "jobs-under" }, under)),
      state.runs.length ? history(job) : null, // before any job has run, the cards are only as high as what they say
      el("div", { class: "jobs-job-foot" }, flow(job, last), next)), to);
  }
  // Jobs limited to other environments are named, not listed.
  function elsewhereNote() {
    const others = state.elsewhere.filter((job) => job && job.name);
    if (!others.length) return null;
    const places = [...new Set(others.flatMap((job) => list(job.environments)))];
    return el("p", { class: "jobs-note" }, and(others.map((job) => mono(job.name))), others.length === 1 ? " runs only in " : " run only in ", places.length ? and(places.map((each) => el("span", {}, each))) : "other environments", ".");
  }
  function jobsPart() {
    // A mistake in jobs.yml replaces the list until the file is fixed.
    if (state.error) {
      const { file, line, message } = state.error;
      return el("div", { class: "jobs-error", role: "alert" }, icon("warning", 16),
        el("div", { class: "jobs-lines" },
          el("span", { class: "jobs-error-where" }, `${file || "jobs.yml"}${line ? `, line ${line}` : ""}`),
          el("span", { class: "jobs-error-message" }, message || "")));
    }
    if (!state.jobs.length) {
      const others = elsewhereNote(); // every job is another environment's
      return el("div", { class: "jobs-none" }, el("span", { class: "jobs-none-title" }, others ? `No jobs for ${state.scheduler.environment || "local"}` : "No jobs yet"),
        others || el("span", {}, "Add ", mono("jobs.yml"), " to run ml commands in order, on a schedule or by hand."));
    }
    const open = opened.has("jobs");
    return el("div", { class: "jobs-part" },
      el("div", { class: "jobs-grid" }, state.jobs.slice(0, open ? state.jobs.length : FEW_JOBS).map(jobCard)),
      state.jobs.length > FEW_JOBS ? el("button", { type: "button", class: "jobs-all", "aria-expanded": String(open), "data-key": "more:jobs", onclick: turn("jobs") }, open ? "Show fewer" : `All ${plural(state.jobs.length, "job")}`) : null,
      offNote(), elsewhereNote());
  }
  // ---- the recent runs, listed as Metrics and Tables list ----
  const query = new URLSearchParams(view.route.query);
  const isBad = (run) => known(run.status)[1] === "bad";
  const choices = choiceRow({ label: "Which runs to list", signal: view.signal });
  const runsList = el("div", { class: "jobs-list" });
  const box = el("div", { class: "catalog-box" }, choices.menu, choices.row, runsList);
  function pick(patch) {
    for (const key of ["job", "result"]) query.delete(key);
    for (const [key, value] of Object.entries(patch)) query.set(key, value);
    const text = query.toString();
    view.setUrl(`${home}${text ? `?${text}` : ""}`);
    draw();
    listFromTop(box);
  }
  function drawChoices(listed, job, bad) {
    const count = (name) => state.runs.filter((run) => run.job === name).length;
    const failed = state.runs.filter(isBad).length;
    const names = [...new Set([...state.jobs.map((each) => each.name), ...state.runs.map((run) => run.job)])].filter((name) => count(name) || name === job);
    const options = [
      { value: "all", label: "All runs", count: state.runs.length, on: !job && !bad, go: () => { if (job || bad) pick({}); } },
      ...(failed || bad ? [{ value: "failed", label: "Failed", count: failed, on: bad, go: () => pick(bad ? {} : { result: "failed" }) }] : []),
      ...names.map((name, at) => ({ value: `job ${name}`, label: titleOf(name), count: count(name), on: job === name, gives: true,
        ...(at === 0 ? { heading: "Jobs" } : {}), go: () => pick(job === name ? {} : { job: name }) })),
    ];
    choices.draw(options.length > 2 ? options : [], { showing: job ? titleOf(job) : bad ? "Failed" : "All runs", count: listed.length });
  }
  function runRow(run, most, short) {
    const to = runHref(run.id);
    const at = moment(run.startedAt || run.scheduledFor);
    return opens(el("div", { class: "jobs-row", role: "row", "data-run": run.id },
      el("div", { class: "jobs-name", role: "cell" }, tile(run.status), pageLink(view, to, titleOf(run.job), { class: "jobs-title", "data-key": `run:${run.id}` })),
      el("div", { class: "jobs-cell jobs-how", role: "cell" }, result(run)),
      el("div", { class: "jobs-cell jobs-when", role: "cell" }, at ? el("span", { title: at.title }, short ? at.text.split(", ").pop() : at.text) : el("span", { class: "jobs-sub" }, "Not started")),
      el("div", { class: "jobs-cell jobs-by", role: "cell" }, startedBy(run)),
      el("div", { class: "jobs-cell jobs-took", role: "cell" }, typeof run.seconds === "number" || run.status === "running" ? track(run.seconds, most) : null, el("span", {}, length(run)))), to);
  }
  function drawRuns() {
    const job = query.get("job");
    const bad = query.get("result") === "failed";
    const listed = state.runs.filter((run) => (!job || run.job === job) && (!bad || isBad(run)));
    drawChoices(listed, job, bad);
    if (!listed.length) {
      runsList.replaceChildren(el("div", { class: "empty" }, bad ? "No run failed." : `No runs of ${titleOf(job)} yet.`));
      return;
    }
    const open = opened.has("runs");
    const shownRuns = listed.slice(0, open ? KEPT : FEW_RUNS);
    const most = Math.max(...listed.map((run) => run.seconds || 0), 1);
    const dayOf = (run) => {
      const at = moment(run.startedAt || run.scheduledFor);
      const day = at ? at.text.split(", ")[0] : "Today"; // one that waits is today's
      return day === "Today" || day === "Yesterday" ? day : "Earlier";
    };
    const days = ["Today", "Yesterday", "Earlier"].map((day) => [day, shownRuns.filter((run) => dayOf(run) === day), listed.filter((run) => dayOf(run) === day).length]).filter(([, runs]) => runs.length);
    runsList.replaceChildren(...[
      el("div", { class: "card jobs-card" }, el("div", { class: "jobs-table", role: "table", "aria-label": "Recent runs" },
        heads(["Job", "Result", "Started", "Started by", "Took"]),
        days.map(([day, runs, all]) => el("div", { class: "jobs-day", role: "rowgroup", "aria-label": day },
          el("div", { class: "jobs-day-name", "aria-hidden": "true" }, day, el("small", {}, all)), runs.map((run) => runRow(run, most, day !== "Earlier"))))),
      listed.length > FEW_RUNS ? el("button", { type: "button", class: "jobs-all", "aria-expanded": String(open), "data-key": "more:runs", onclick: turn("runs") }, open ? "Show fewer" : `All ${plural(listed.length, "run")}`) : null),
      open && state.runs.length >= KEPT ? el("p", { class: "jobs-note" }, `The newest ${KEPT} runs are kept.`) : null].filter(Boolean));
  }
  // Where the page comes from, over its title as on every page (fileline.js).
  function sourceLine() {
    const line = fileLine(view, projectFile(view, "jobs"), { says: "The file these jobs are in", open: { file: "jobs" } });
    if (line) line.setAttribute("data-key", "file");
    return line;
  }
  const head = el("div", { class: "head jobs-head" });
  const jobsSlot = el("div", {});
  const runsSlot = el("section", { class: "jobs-part jobs-recent", "aria-label": "Recent runs" }, el("h2", { class: "jobs-heading" }, "Recent runs"), box);
  let tips = []; // the bars' notes: one that is showing goes when its bar is drawn again
  function drawList() {
    const { environment } = state.scheduler;
    for (const hide of tips) hide?.();
    tips = [];
    head.replaceChildren(...[el("div", { class: "head-text" }, sourceLine(), el("h1", {}, place),
      el("p", { class: "description" }, `${environment && environment !== "local" ? `The jobs for ${environment}` : "Each job"}, what starts it, and how its runs went`)), schedulesSwitch()].filter(Boolean));
    jobsSlot.replaceChildren(jobsPart());
    if (!page.contains(head)) page.replaceChildren(head, jobsSlot, runsSlot);
    runsSlot.hidden = !state.runs.length; // the cards already say "Not run yet", with Run now beside it
    if (state.runs.length) drawRuns();
  }

  // ---- one run: how it went, its steps, its log ----
  const id = view.route.query.get("run");
  let shown = id ? state.runs.find((run) => run.id === id) || null : null;
  let log = null;
  const runTop = el("div", { class: "jobs-run-top" });
  const stepsSlot = el("div", {});
  const sideSlot = el("aside", { class: "jobs-side", "aria-label": "Recent runs of this job" });
  const runMain = el("div", { class: "jobs-run-main" }, stepsSlot);
  const runBody = el("div", { class: "jobs-run-body" }, runMain, sideSlot);

  // The job's recent runs, the newest first and this one lit. Opened whole, they stay so from one run
  // to the next (the hub lasts as long as the page is mounted), and this one is always among them.
  function besides(run) {
    const runs = state.runs.filter((each) => each.job === run.job);
    sideSlot.hidden = runs.length < 2; // nothing to go to
    if (sideSlot.hidden) return;
    const deep = runs.findIndex((each) => each.id === run.id) >= FEW_RUNS;
    const open = Boolean(hub.whole) || deep;
    const row = (each) => {
      const on = each.id === run.id;
      const at = moment(each.startedAt || each.scheduledFor);
      return el("li", {}, pageLink(view, runHref(each.id), [tile(each.status), el("span", { class: "jobs-lines" }, result(each),
        el("span", { class: "jobs-sub", ...(at ? { title: at.title } : {}) }, dotted([at ? at.text : "Not started", length(each)])))],
      { class: `jobs-side-run${on ? " on" : ""}`, "data-key": `side:${each.id}`, ...(on ? { "aria-current": "page" } : {}) }));
    };
    sideSlot.replaceChildren(...[el("h2", {}, "Recent runs", el("small", {}, runs.length)),
      el("ul", {}, runs.slice(0, open ? KEPT : FEW_RUNS).map(row)),
      runs.length > FEW_RUNS && !deep ? el("button", { type: "button", class: "jobs-all", "aria-expanded": String(open), "data-key": "more:side", onclick: () => {
        hub.whole = !hub.whole;
        draw("more:side");
      } }, open ? "Show fewer" : `All ${plural(runs.length, "run")}`) : null].filter(Boolean));
  }

  function stepRow(step, run, most) {
    const { status } = step;
    const warnings = list(step.warnings);
    const going = ACTIVE.has(run.status);
    const notes = warnings.map((warning) => el("span", { class: "jobs-warning" }, icon("warning", 13), el("span", {}, String(warning))));
    if (status === "running" && /^ml build\b.*--test\b/.test(String(step.command))) {
      notes.push(el("span", { class: "jobs-sub" }, "Tests run on the new build. It is swapped in only if they pass."));
    }
    const says = !status ? (going ? "Queued" : "Not run") : status === "succeeded" ? null : known(status)[0];
    return el("li", { class: "jobs-step-row" }, status ? tile(status) : numberTile(step.index),
      el("div", { class: "jobs-lines" }, el("span", { class: "jobs-step-command" }, step.command), some(notes, `warnings:${run.id}:${step.index}`)),
      el("span", { class: "jobs-step-took" }, dotted([says ? el("span", { class: `jobs-result ${known(status)[1]}` }, says) : null, took(step.seconds)])),
      most ? track(step.seconds, most) : null);
  }
  // The commit a host's run was of: its first line, and its short name, which opens it.
  function commitOf(run) {
    const { sha, message, url } = run.commit || {};
    if (!sha) return null;
    const short = el(url ? "a" : "span", { class: "mono", ...(url ? { href: url, target: "_blank", rel: "noreferrer", title: "Open this commit" } : {}) }, sha.slice(0, 7));
    return el("p", { class: "jobs-commit" }, glyph("commit", 14, 1.6), short, message ? el("span", {}, message) : null);
  }
  function drawRun() {
    const run = shown = state.runs.find((each) => each.id === id) || shown;
    const crumbs = el("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, pageLink(view, home, place, { "data-key": "home" }));
    if (!run) {
      page.replaceChildren(crumbs, el("div", { class: "jobs-none" }, el("h1", { class: "jobs-none-title" }, "This run is no longer here"),
        el("span", {}, `The newest ${KEPT} runs are kept, with their logs.`)));
      return;
    }
    const job = jobNamed(run.job);
    const going = ACTIVE.has(run.status);
    if (view.settings.chrome === "full") document.title = `${titleOf(run.job)} · ${place}`;
    // The steps the run has reached, then the job's others: queued while it runs, not run after.
    const reached = list(run.steps);
    const steps = [...reached];
    list(job && job.steps).forEach((command, i) => {
      if (!reached.some((step) => step.index === i + 1)) steps.push({ index: i + 1, command, status: null, seconds: null, warnings: [] });
    });
    steps.sort((a, b) => a.index - b.index);
    // Why it ended, where the steps don't show it: canceled, skipped, waiting for another command, a log that can't be written.
    const told = run.status === "succeeded" || reached.some((step) => step.status === "failed") || !/[a-z]{3,}.*[:.] /i.test(run.summary || "");
    const why = told ? null : String(run.summary).replace(/^[a-z_ ]+[:.] +/i, "").replace(/^./, (c) => c.toUpperCase());
    const button = !may ? null : going ? el("button", { type: "button", class: "plain jobs-cancel", "data-key": "act:run", onclick: cancel(run.id) }, glyph("stop"), "Cancel")
      : job ? el("button", { type: "button", class: "primary jobs-again", "data-key": "act:run", onclick: runNow(run.job, true) }, glyph("play"), "Run again") : null;
    const by = startedBy(run);
    runTop.replaceChildren(...[
      crumbs, sourceLine(),
      el("div", { class: "head jobs-run-head" }, tile(run.status),
        el("div", { class: "head-text" }, el("h1", {}, titleOf(run.job)),
          el("p", { class: "jobs-lead" }, dotted([result(run), length(run), time(run.startedAt), run.startedAt ? `Started ${by.charAt(0).toLowerCase()}${by.slice(1)}` : by])),
          commitOf(run),
          why ? el("p", { class: "jobs-why" }, why) : null),
        button ? el("div", { class: "jobs-run-act" }, button) : null),
    ].filter(Boolean));
    stepsSlot.replaceChildren(...[steps.length ? el("ol", { class: "card jobs-card jobs-step-rows", "aria-label": "Steps" }, steps.map((step) => stepRow(step, run, steps.length > 1 ? Math.max(...steps.map((each) => each.seconds || 0)) : 0))) : null].filter(Boolean));
    besides(run);
    if (!log) {
      log = createLog(view, run);
      runMain.append(log.node);
      page.replaceChildren(runTop, runBody);
    }
  }

  // ---- drawn again when what it shows changes, without moving what the reader is looking at ----
  const page = el("div", { class: `jobs${id ? " jobs-run" : ""}` });
  // A run's news can come in the middle of a press. What is under the finger is not swapped then: a
  // press whose row was drawn again before it ended is lost (Safari above all). It is drawn once the press is over.
  let pressing = false;
  let owed = null; // the drawing that waits: {pressed}
  let settle = null;
  const over = () => {
    clearTimeout(settle);
    pressing = false;
    if (!owed || view.stale()) return;
    const { pressed } = owed;
    owed = null;
    draw(pressed);
  };
  page.addEventListener("pointerdown", () => {
    clearTimeout(settle);
    pressing = true;
  });
  page.addEventListener("click", () => {
    pressing = false; // what was pressed may draw by itself, right now
    setTimeout(over, 0);
  }, true);
  for (const end of ["pointerup", "pointercancel"]) {
    window.addEventListener(end, () => {
      if (pressing) settle = setTimeout(over, end === "pointerup" ? 350 : 0); // the click follows the finger, on a phone a moment later
    }, { signal: view.signal });
  }

  function draw(pressed = null) {
    if (pressing) {
      owed = { pressed: pressed || (owed && owed.pressed) };
      return;
    }
    owed = null;
    // Drawing again keeps the keyboard where it was: on the same button of the same job or run.
    const active = view.root.getRootNode().activeElement;
    const key = active && page.contains(active) ? active.getAttribute("data-key") : active ? null : pressed;
    steadily(page, main, id ? drawRun : drawList);
    if (key) [...page.querySelectorAll("[data-key]")].find((node) => node.getAttribute("data-key") === key)?.focus({ preventScroll: true });
  }

  // ---- keeping current ----
  async function again({ jobs = true } = {}) {
    try {
      const [fresh, runs] = await ask({ jobs });
      if (view.stale()) return;
      if (fresh) {
        state.scheduler = fresh.scheduler || state.scheduler;
        state.error = (fresh.jobsFile && fresh.jobsFile.error) || null;
        state.jobs = list(fresh.jobs);
        state.elsewhere = list(fresh.elsewhere);
      }
      state.runs = list(runs.items);
      hub.seed(state.jobs, state.runs);
      draw();
    } catch (_) { /* the next event or tick asks again */ }
  }
  const off = hub.on((name, data) => {
    if (view.stale()) return;
    if (name === "reconnected") {
      again();
      log?.reread();
    } else if (name === "job-log") {
      if (log && log.id === data.id) log.append(list(data.lines).map(String));
    } else if (data.run) {
      upsert(data.run);
      draw();
      if (name === "job-finished") {
        if (log && log.id === data.run.id) log.reread({ ended: true });
        again(); // the next runs, and the jobs that run after this one
      }
    }
  });
  const ticking = setInterval(() => {
    for (const node of page.querySelectorAll(".jobs-tick")) {
      node.textContent = took(secondsBetween(node.getAttribute("data-since"), new Date()), { whole: true });
    }
  }, 1000);
  // Without the event stream: ask again while a run is going, and once more when it ends.
  let wasGoing = false;
  let idle = 0;
  const polling = hub.live ? null : setInterval(async () => {
    const going = state.runs.some((run) => ACTIVE.has(run.status));
    if (!going && !wasGoing) { // nothing is known to run: now and then, for a run a push or a schedule started
      idle += 1;
      if (idle % IDLE_POLLS === 0 && !document.hidden) await again();
      return;
    }
    await again({ jobs: !going });
    if (log && shown) log.reread({ ended: !ACTIVE.has(shown.status) });
    wasGoing = going;
  }, POLL_MS);
  view.signal.addEventListener("abort", () => {
    off();
    clearInterval(ticking);
    clearInterval(polling);
  }, { once: true });

  draw();
  main.replaceChildren(page);
}

registerPage({ path: "/jobs", title: "Jobs", nav: true, action: "view", feature: "jobs", names: ["run"], unbuilt: true, render: renderJobsPage });
// The frame's line starts with the page, whichever page that is (D24.3).
registerMount((ctx) => {
  if (!ctx.features.jobs) return;
  styles(ctx.root); // the frame's line is on every page, before this one was ever opened
  hubFor(ctx).read();
});
// The job events come on the page's one stream.
for (const name of [...JOB_EVENTS, "hello"]) registerEvent(name, (data, ctx) => HUBS.get(ctx.root)?.emit(name, data));

export {};
