// The Jobs page of ml dev (contract Part 11, D24; boards P11-Jobs and P11-JobsStates): each
// job in jobs.yml with its steps, what starts it, its next run in the job's zone and here, and
// its last result; Run now and Cancel; the recent runs; and one run with its steps and its
// log, which grows while the run does. It adds itself through registerPage (11.6.5), shown
// when the server says features.jobs; plugins.js imports it. jobs.css holds its styles.
//
// GET /jobs and /jobs/runs draw the page (D24.4). After that the server's events keep it
// current: job-queued, job-started, job-step and job-finished carry the run, job-log the new
// lines. Without the event stream the page asks again every two seconds while a run is going.
//
// While a job runs, the frame says so on every page (D24.3): "Job daily running · step 2
// of 2 (ml build)", in a host's top bar, or at the top of the page beside ml dev's sidebar. The line starts from the mount hook (registerMount), and the job events
// come on the page's one event stream (registerEvent): this module opens no stream of its own.
//
// Everything from jobs.yml, a run or a log is drawn as text. The module first came as a stub
// from F0-seams-11, which is why it still ends with an empty export.

import { el } from "./dom.js";
import { icon } from "./icons.js";
import { registerEvent, registerMount, registerPage } from "./ml.js";
import { toast } from "./toast.js";

const ACTIVE = new Set(["queued", "waiting", "running"]);
// The eight statuses of a run (D24.5), with the cloud's pill colours (board 5b).
const STATUS = {
  queued: ["Queued", "idle"], waiting: ["Waiting", "warn"], running: ["Running", "run"], succeeded: ["Succeeded", "ok"],
  failed: ["Failed", "bad"], canceled: ["Canceled", "idle"], timed_out: ["Timed out", "bad"], skipped: ["Skipped", "idle"],
};
const JOB_EVENTS = ["job-queued", "job-started", "job-step", "job-finished", "job-log"];
const LOG_LINES = 2000; // the page keeps the newest lines of a long log; the file has them all
const POLL_MS = 2000;

// ---- small pieces ----

// The board's 18 px drawings, which icons.js doesn't have.
const GLYPHS = {
  play: "M6 4 L14 9 L6 14 Z",
  stop: "M5 5 H13 V13 H5 Z",
  pause: "M6.5 4.5 V13.5 M11.5 4.5 V13.5",
  check: "M4 9.5 L7.5 13 L14 5.5",
  cross: "M5 5 L13 13 M13 5 L5 13",
  download: "M9 3 V11.5 M5.5 8 L9 11.5 L12.5 8 M4 14.5 H14",
};
function glyph(name, size = 16) {
  return el("svg:svg", { width: size, height: size, viewBox: "0 0 18 18", "aria-hidden": "true", class: "icon" },
    el("svg:path", { d: GLYPHS[name], fill: "none", stroke: "currentColor", "stroke-width": 1.5, "stroke-linecap": "round", "stroke-linejoin": "round" }));
}
const mono = (text) => el("span", { class: "mono" }, text);
const pill = (text, tone) => el("span", { class: `jobs-pill ${tone}` }, text);
const words = (status) => String(status || "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
const statusPill = (status) => pill(...(STATUS[status] || [words(status), "idle"]));
const label = (text) => el("span", { class: "jobs-label" }, text);
const list = (value) => (Array.isArray(value) ? value : value == null || value === "" ? [] : [value]);
const and = (nodes) => nodes.flatMap((node, i) => (i === 0 ? [node] : [i === nodes.length - 1 ? " and " : ", ", node]));

// ---- times: in a zone, and here ----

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

// An instant as the page says it: {day: "Mon 21 Dec" or "" for today, clock: "15:30 UTC",
// here: "07:30 here" or "Fri 18:00 here", or "" when the zone is this computer's}.
export function moment(at, zone = "UTC", { now = new Date(), seconds = false } = {}) {
  const date = new Date(at);
  if (!at || Number.isNaN(date.getTime())) return null;
  const there = partsIn(date, zone);
  const here = partsIn(date, null);
  const same = there.key === here.key && there.time === here.time;
  return {
    day: there.key === partsIn(now, zone).key ? "" : `${there.weekday} ${there.day} ${there.month}`,
    clock: `${there.time}${seconds ? `:${there.seconds}` : ""} ${there.zone}`,
    here: same ? "" : `${there.key === here.key ? "" : `${here.weekday} `}${here.time} here`,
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
// The common shapes only; anything else returns null and the page shows the expression alone.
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

const STYLED = new WeakMap(); // the shadow root -> a promise of its stylesheet
function styles(root) {
  const home = root.getRootNode();
  if (!STYLED.has(home)) {
    const sheet = el("link", { rel: "stylesheet", href: new URL("./jobs.css", import.meta.url).href });
    STYLED.set(home, new Promise((resolve) => {
      sheet.addEventListener("load", resolve);
      sheet.addEventListener("error", resolve);
    }));
    (home instanceof Document ? home.head : home).append(sheet);
  }
  return STYLED.get(home);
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

// A line of ml's output with its mark in colour: ✓ green, ! amber, ✗ red, rules and
// pending lines dim, the job's heading bright.
function logLine(number, value) {
  const found = /^(\s*)(✓|!|✗|──|·)(.*)$/.exec(value);
  const kind = found ? { "✓": "ok", "!": "w", "✗": "e" }[found[2]] || "d" : null;
  let body;
  if (!found) body = number === 1 && /^\s*Job /.test(value) ? el("span", { class: "h" }, value) : value;
  else if (kind === "d") body = [found[1], el("span", { class: "d" }, found[2] + found[3])];
  else body = [found[1], el("span", { class: kind }, found[2]), found[3]];
  return el("div", { class: `jobs-lg${kind === "e" ? " bad" : ""}` }, el("span", { class: "n" }, number), el("span", {}, body));
}

function createLog(view, run) {
  const count = el("span", { class: "jobs-log-count" });
  const lines = el("div", { class: "jobs-log-lines", role: "log", "aria-label": "Log", tabindex: "0" });
  const file = `data/logs/runs/${run.id}.log`;
  const node = el("div", { class: "jobs-log" },
    el("div", { class: "jobs-log-head" },
      el("div", { class: "jobs-log-title" }, "Log", count),
      el("a", { class: "jobs-log-file", href: `${view.settings.apiBase}/jobs/runs/${encodeURIComponent(run.id)}/log`, download: `${run.id}.log` },
        glyph("download", 14), mono(file))),
    lines);
  let total = 0;
  let live = ACTIVE.has(run.status);
  let loaded = false;
  let waiting = []; // lines that came while the log was being read
  let kept = []; // the text of the lines on screen, to line new ones up with

  function say() {
    const n = total.toLocaleString("en-GB");
    const cut = total > LOG_LINES ? `, the last ${LOG_LINES.toLocaleString("en-GB")} shown` : "";
    count.textContent = `${live ? "live · " : ""}${n} line${total === 1 ? "" : "s"}${cut}`;
  }
  function add(more) {
    if (!more.length) return;
    const pinned = lines.scrollHeight - lines.scrollTop - lines.clientHeight < 40;
    for (const value of more) {
      total += 1;
      lines.append(logLine(total, value));
      kept.push(value);
    }
    while (lines.childElementCount > LOG_LINES) lines.firstElementChild.remove();
    if (kept.length > LOG_LINES) kept = kept.slice(-LOG_LINES);
    if (pinned) lines.scrollTop = lines.scrollHeight;
    say();
  }
  function set(text) {
    const all = String(text).replace(/\r\n/g, "\n").split("\n");
    if (all[all.length - 1] === "") all.pop();
    lines.replaceChildren();
    kept = [];
    total = Math.max(0, all.length - LOG_LINES);
    add(all.slice(-LOG_LINES));
    lines.scrollTop = lines.scrollHeight;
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
      // Lines that came while reading may already be in what was read: add only what follows.
      const late = waiting;
      waiting = [];
      loaded = true;
      let overlap = Math.min(late.length, kept.length);
      while (overlap > 0 && !late.slice(0, overlap).every((value, i) => value === kept[kept.length - overlap + i])) overlap -= 1;
      add(late.slice(overlap));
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
      if (loaded) add(more);
      else waiting.push(...more);
    },
    // The run ended, or the page asked again: the file is read whole, so nothing is missing or twice.
    reread({ ended = false } = {}) {
      if (ended) live = false;
      loaded = false;
      return read();
    },
  };
}

// ---- the page ----

async function renderJobsPage(main, view) {
  await styles(view.root);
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
      const found = await Promise.all([jobs ? view.api.get("/jobs") : null, view.api.get("/jobs/runs?limit=20")]);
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
    pinned: view.route.query.get("run"), // the run the link names; else the one running, else the newest
  };
  hub.seed(state.jobs, state.runs);

  const jobNamed = (name) => state.jobs.find((job) => job.name === name) || null;
  const zoneOf = (job) => (job && job.triggers && job.triggers.timezone) || "UTC";
  const shownRun = () => state.runs.find((run) => run.id === state.pinned)
    || (state.pinned ? null : state.runs.find((run) => run.status === "running") || state.runs.find((run) => ACTIVE.has(run.status)) || state.runs[0])
    || null;
  const runHref = (id) => `${view.settings.basePath}/jobs?run=${encodeURIComponent(id)}`;
  // The job's last run, with what the list of runs knows about it.
  const lastOf = (job) => (job.lastRun ? state.runs.find((run) => run.id === job.lastRun.id) || job.lastRun : null);
  // The job's run that is queued, waiting or running: the server names it (activeRun); the
  // list of runs, which the events keep current, has the last word on its status.
  const activeOf = (job) => {
    const named = job.activeRun ? state.runs.find((run) => run.id === job.activeRun.id) || { ...job.activeRun, job: job.name } : null;
    if (named && ACTIVE.has(named.status)) return named;
    return state.runs.find((run) => run.job === job.name && ACTIVE.has(run.status)) || null;
  };
  const triggerText = (run) => {
    const after = list((jobNamed(run.job) || { triggers: {} }).triggers.after);
    return { manual: "Run now", after: after.length ? `after ${after.join(", ")}` : "after" }[run.trigger] || String(run.trigger || "");
  };

  function upsert(run) {
    if (!run || !run.id) return;
    const at = state.runs.findIndex((each) => each.id === run.id);
    if (at >= 0) state.runs[at] = run;
    else state.runs.unshift(run);
    const job = jobNamed(run.job);
    if (job && (!job.lastRun || job.lastRun.id <= run.id)) job.lastRun = { id: run.id, status: run.status, finishedAt: run.finishedAt || null };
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
  function select(id, { replace = false } = {}) {
    state.pinned = id;
    view.setUrl(id ? runHref(id) : `${view.settings.basePath}/jobs`, { replace });
    draw();
  }
  const runNow = (job) => (event) => act(event.currentTarget, async () => {
    const answer = await view.api.post(`/jobs/${encodeURIComponent(job)}/run`);
    upsert(answer.run);
    if (answer.run && state.pinned) select(answer.run.id); // the page was on another run: show the new one
  });
  const cancel = (id) => (event) => act(event.currentTarget, async () => upsert((await view.api.post(`/jobs/runs/${encodeURIComponent(id)}/cancel`)).run));
  const pause = (paused) => (event) => act(event.currentTarget, async () => {
    state.scheduler = await view.api.post("/jobs/schedules", { paused });
  });
  const runButton = (job, key) => el("button", { type: "button", class: "plain", "data-key": key, onclick: runNow(job) }, glyph("play"), "Run now");
  const cancelButton = (id, key) => el("button", { type: "button", class: "plain jobs-cancel", "data-key": key, onclick: cancel(id) }, glyph("stop"), "Cancel");

  // ---- the head: jobs.yml, the title, and the scheduler ----
  function schedulerLine() {
    const { on, paused, environment, onCommit } = state.scheduler;
    return el("div", { class: "jobs-scheduler" },
      on && !paused ? pill("Schedules on", "ok") : null,
      el("span", {}, "environment ", mono(environment || "local"), ` · on commit ${onCommit ? "on" : "off"}`),
      on && !paused ? el("button", { type: "button", class: "plain", "data-key": "pause", onclick: pause(true) }, glyph("pause"), "Pause schedules") : null);
  }
  // Schedules off, or paused (P11-JobsStates, panel 7).
  function notice() {
    const { on, paused } = state.scheduler;
    if (!on) {
      return el("div", { class: "jobs-notice" },
        el("div", { class: "jobs-notice-line" }, pill("Schedules off", "idle"), el("span", {}, "Started without ", mono("--schedule"), ". Run now still works.")),
        el("pre", { class: "jobs-command" }, "ml dev --schedule"));
    }
    if (!paused) return null;
    return el("div", { class: "jobs-notice row" },
      el("div", { class: "jobs-notice-line" }, pill("Schedules paused", "warn"), el("span", {}, "Nothing fires until you resume.")),
      el("button", { type: "button", class: "plain", "data-key": "pause", onclick: pause(false) }, glyph("play"), "Resume schedules"));
  }

  // ---- a job's row ----
  function whenNext(job) {
    const { on, paused } = state.scheduler;
    const triggers = job.triggers || {};
    const after = list(triggers.after);
    if (list(triggers.schedules).length) {
      if (!on) return "Not scheduled on this computer";
      if (paused) return "Schedules paused";
      const next = moment(list(job.nextRuns)[0], zoneOf(job));
      if (next) return ["Next ", next.day ? `${next.day}, ` : "", next.clock, next.here ? " " : null, next.here ? el("span", { class: "muted" }, `(${next.here})`) : null];
    }
    if (after.length) {
      const going = state.runs.some((run) => after.includes(run.job) && ACTIVE.has(run.status));
      return `Next when ${going ? "this run" : "a run"} of ${after.join(" or ")} passes`;
    }
    if (triggers.push) return state.scheduler.onCommit ? "Next after a commit on this branch" : "On commit is off";
    return null;
  }
  function triggerLines(job) {
    const triggers = job.triggers || {};
    const zone = zoneOf(job);
    const zoneName = partsIn(new Date(), zone).zone;
    const after = list(triggers.after);
    const lines = list(triggers.schedules).map((cron) => {
      const said = describeCron(cron, zoneName);
      return el("span", { class: "jobs-when" }, said ? `${said} ` : null, el("span", { class: "jobs-cron" }, cron), said ? null : ` ${zoneName}`);
    });
    if (after.length) lines.push(el("span", { class: "jobs-when" }, "After ", and(after.map(mono)), " succeeds"));
    if (triggers.push) lines.push(el("span", { class: "jobs-when" }, "On push"));
    if (!lines.length) lines.push(el("span", { class: "jobs-when" }, "By hand"));
    const next = whenNext(job);
    if (next) lines.push(el("span", { class: "jobs-next" }, next));
    return lines;
  }
  function lastLine(job, last) {
    if (!last) return el("span", { class: "jobs-next" }, "Not run yet");
    if (last.status === "running") {
      const at = stepOf(last, list(job.steps).length);
      const started = moment(last.startedAt, zoneOf(job));
      const by = last.trigger === "after" ? `started ${triggerText(last)}` : `started by ${triggerText(last)}`;
      return el("span", { class: "jobs-next" }, [at ? `Step ${at.index} of ${at.total}` : null, last.trigger ? `${by}${started ? `, ${started.here || started.clock}` : ""}` : null].filter(Boolean).join(" · "));
    }
    if (ACTIVE.has(last.status)) return el("span", { class: "jobs-next" }, last.trigger ? `By ${triggerText(last)}` : "");
    const at = moment(last.startedAt || last.finishedAt, zoneOf(job));
    const time = at ? `${at.day ? `${at.day},` : "Today"} ${at.clock}${at.here ? ` (${at.here})` : ""}` : "";
    return el("span", { class: "jobs-next" }, [time, duration(last)].filter(Boolean).join(" · "));
  }
  function jobRow(job) {
    const last = activeOf(job) || lastOf(job); // while a run is going, the row is about that run
    const going = last && ACTIVE.has(last.status);
    const at = going && last.status === "running" ? stepOf(last, 0) : null;
    return el("div", { class: "jobs-row", "data-job": job.name },
      el("div", { class: "jobs-name" }, job.title && job.title !== job.name
        ? [el("span", { class: "jobs-title" }, job.title), el("span", { class: "jobs-id" }, job.name)]
        : el("span", { class: "jobs-title mono" }, job.name)),
      el("div", { class: "jobs-col jobs-steps" }, label("Steps"), list(job.steps).map((command, i) =>
        el("span", { class: `jobs-step${at && at.index === i + 1 ? " on" : ""}` }, el("span", { class: "n" }, i + 1), el("span", { class: "c" }, command)))),
      el("div", { class: "jobs-col jobs-runs" }, label("Runs"), triggerLines(job)),
      el("div", { class: "jobs-col jobs-last" }, label("Last run"), last ? statusPill(last.status) : null, lastLine(job, last)),
      el("div", { class: "jobs-act" }, going ? cancelButton(last.id, `act:${job.name}`) : runButton(job.name, `act:${job.name}`)));
  }
  // Jobs limited to other environments are named, not listed.
  function elsewhereLine() {
    const others = state.elsewhere.filter((job) => job && job.name);
    if (!others.length) return null;
    const places = [...new Set(others.flatMap((job) => list(job.environments)))];
    const one = others.length === 1;
    return el("div", { class: "jobs-foot" }, el("span", {},
      "Showing the jobs for environment ", mono(state.scheduler.environment || "local"), ". ",
      one ? "One more job, " : `${others.length} more jobs, `, and(others.map((job) => mono(job.name))),
      one ? ", runs only in " : ", run only in ", places.length ? and(places.map(mono)) : "other environments", "."));
  }
  function jobsCard() {
    // A mistake in jobs.yml replaces the list until the file is fixed (panel 8).
    if (state.error) {
      const { file, line, message } = state.error;
      return el("div", { class: "jobs-error", role: "alert" }, icon("warning", 16),
        el("div", { class: "jobs-error-text" },
          el("span", { class: "jobs-error-where" }, `${file || "jobs.yml"}${line ? `, line ${line}` : ""}`),
          el("span", { class: "jobs-error-message" }, message || "")));
    }
    if (!state.jobs.length) {
      return el("div", { class: "jobs-none" }, el("span", { class: "jobs-none-title" }, "No jobs yet"),
        el("span", {}, "Add ", mono("jobs.yml"), " to run ml commands in order, on a schedule or by hand."));
    }
    return el("section", { class: "jobs-card jobs-list", "aria-label": "Jobs" }, state.jobs.map(jobRow), elsewhereLine());
  }

  // ---- recent runs ----
  function recentCard() {
    const shown = shownRun();
    const rows = state.runs.map((run) => {
      const at = moment(run.startedAt || run.scheduledFor, "UTC");
      const going = run.status === "running" && run.startedAt;
      const time = going
        ? el("span", { class: "jobs-tick", "data-since": run.startedAt }, took(secondsBetween(run.startedAt, new Date()), { whole: true }))
        : duration(run);
      const on = shown && shown.id === run.id;
      const link = el("a", {
        class: "jobs-run-link", href: runHref(run.id), "data-key": `run:${run.id}`, ...(on ? { "aria-current": "true" } : {}),
        onclick: (event) => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          select(run.id);
        },
      }, run.job);
      return el("tr", { class: on ? "on" : "" },
        el("th", { scope: "row", class: "text" }, el("div", { class: "jobs-two" }, link, el("span", { class: "jobs-sub" }, triggerText(run)))),
        el("td", { class: "text" }, at ? el("div", { class: "jobs-two" }, at.day ? el("span", {}, `${at.day},`) : null, el("span", {}, at.clock), at.here ? el("span", { class: "jobs-sub" }, at.here) : null) : null),
        el("td", { class: "text" }, el("div", { class: "jobs-two" }, statusPill(run.status), el("span", { class: "jobs-sub jobs-took-under" }, going ? null : duration(run)))),
        el("td", { class: "jobs-took" }, time));
    });
    return el("section", { class: "jobs-card jobs-recent" }, el("h2", {}, "Recent runs"),
      rows.length ? el("div", { class: "jobs-table" }, el("table", {},
        el("thead", {}, el("tr", {}, el("th", { scope: "col", class: "text" }, "Run"), el("th", { scope: "col", class: "text" }, "Started"),
          el("th", { scope: "col", class: "text" }, "Result"), el("th", { scope: "col", class: "jobs-took" }, "Took"))),
        el("tbody", {}, rows))) : el("p", { class: "jobs-note" }, "No runs yet."),
      el("p", { class: "jobs-note" }, "The newest 50 runs are kept, with their logs, in ", mono("data/logs/runs/"), "."));
  }

  // ---- one run: its facts, its steps, its log ----
  function stepRow(step, run) {
    const status = step.status;
    const mark = status === "succeeded" ? el("span", { class: "jobs-mark ok" }, glyph("check"))
      : status === "running" ? el("span", { class: "jobs-mark" }, el("span", { class: "jobs-dot", "aria-hidden": "true" }))
        : status === "failed" || status === "timed_out" ? el("span", { class: "jobs-mark bad" }, glyph("cross"))
          : el("span", { class: "jobs-mark" }, el("span", { class: "jobs-ring", "aria-hidden": "true" }));
    const warnings = list(step.warnings);
    const notes = warnings.map((warning) => el("span", { class: "jobs-warning" }, el("span", { class: "m" }, "!"), el("span", {}, String(warning))));
    if (status === "running" && /^ml build\b.*--test\b/.test(String(step.command))) {
      notes.push(el("span", { class: "jobs-step-note" }, "Tests run on the new build. It is swapped in only if they pass."));
    }
    return el("div", { class: "jobs-step-row" },
      el("div", { class: "jobs-step-line" }, mark, el("span", { class: "jobs-step-n" }, `Step ${step.index}`), el("span", { class: "jobs-step-command" }, step.command),
        warnings.length ? pill(`${warnings.length} warning${warnings.length === 1 ? "" : "s"}`, "warn") : null,
        status ? statusPill(status) : pill(ACTIVE.has(run.status) ? "Queued" : "Not reached", "idle"),
        el("span", { class: "jobs-step-took" }, took(step.seconds))),
      notes.length ? el("div", { class: "jobs-step-notes" }, notes) : null);
  }
  function runHead(run) {
    const job = jobNamed(run.job);
    const going = ACTIVE.has(run.status);
    const started = moment(run.startedAt, "UTC", { seconds: true });
    const hereOf = started && moment(run.startedAt, "UTC").here;
    const fact = (name, ...value) => el("div", { class: "jobs-fact" }, label(name), el("span", {}, value));
    // The steps the run has reached, then the job's others: queued while it runs, not reached after.
    const reached = list(run.steps);
    const steps = [...reached];
    list(job && job.steps).forEach((command, i) => {
      if (!reached.some((step) => step.index === i + 1)) steps.push({ index: i + 1, command, status: null, seconds: null, warnings: [] });
    });
    steps.sort((a, b) => a.index - b.index);
    return [
      el("div", { class: "jobs-run-head" },
        el("div", { class: "jobs-run-titles" },
          el("div", { class: "jobs-run-title" }, el("h2", { class: job && job.title ? "" : "mono" }, (job && job.title) || run.job), statusPill(run.status)),
          el("span", { class: "jobs-id" }, `run ${run.id}`)),
        going ? cancelButton(run.id, "act:run") : job ? runButton(run.job, "act:run") : null),
      el("div", { class: "jobs-facts" },
        fact("Trigger", triggerText(run)),
        fact("Started", ...(started ? [started.day ? `${started.day}, ` : "", started.clock, hereOf ? " " : null, hereOf ? el("span", { class: "muted" }, `(${hereOf})`) : null] : ["Not started"])),
        run.startedAt && going
          ? fact("Running for", el("span", { class: "jobs-tick", "data-since": run.startedAt }, took(secondsBetween(run.startedAt, new Date()), { whole: true })))
          : duration(run) ? fact("Took", duration(run)) : null),
      steps.length ? el("div", { class: "jobs-step-rows" }, steps.map((step) => stepRow(step, run))) : null,
      run.summary ? el("p", { class: `jobs-summary${STATUS[run.status] && STATUS[run.status][1] === "bad" ? " bad" : ""}` }, run.summary) : null,
    ];
  }

  // ---- the page's frame; each part is drawn again when what it shows changes ----
  const head = el("div", { class: "head jobs-head" });
  const noticeSlot = el("div", { class: "jobs-slot" });
  const jobsSlot = el("div", { class: "jobs-slot" });
  const recentSlot = el("div", { class: "jobs-slot jobs-recent-slot" });
  const runTop = el("div", { class: "jobs-run-top" });
  const runCard = el("section", { class: "jobs-card jobs-run", "aria-label": "Run" }, runTop);
  const runSlot = el("div", { class: "jobs-slot jobs-run-slot" }, runCard);
  const page = el("div", { class: "jobs" }, head, noticeSlot, jobsSlot, el("div", { class: "jobs-lower" }, recentSlot, runSlot));
  let log = null;

  function draw(pressed = null) {
    // Drawing again keeps the keyboard where it was: on the same button of the same job or run.
    const active = view.root.getRootNode().activeElement;
    const key = active && page.contains(active) ? active.getAttribute("data-key") : active ? null : pressed;
    head.replaceChildren(
      el("div", { class: "head-text" }, el("div", { class: "file" }, icon("file", 13), "jobs.yml"), el("h1", {}, view.settings.chrome === "full" ? "Runs" : "Jobs"), // ml dev's sidebar calls the page Runs, as the cloud's does
        el("p", { class: "description" }, "The jobs in jobs.yml, run on this computer. Each run is one at a time, with its own log.")),
      schedulerLine());
    noticeSlot.replaceChildren(...[notice()].filter(Boolean));
    jobsSlot.replaceChildren(jobsCard());
    recentSlot.replaceChildren(recentCard());
    const run = shownRun();
    runSlot.hidden = !run;
    if (run) {
      runTop.replaceChildren(...runHead(run).filter(Boolean));
      if (!log || log.id !== run.id) {
        log?.node.remove();
        log = createLog(view, run);
        runCard.append(log.node);
      }
    } else if (log) {
      log.node.remove();
      log = null;
    }
    if (key) [...page.querySelectorAll("[data-key]")].find((node) => node.getAttribute("data-key") === key)?.focus();
  }

  // The link changed under the page (Back, Forward): show the run it names.
  view.intercept((fullPath) => {
    state.pinned = new URL(fullPath, "http://ml.invalid").searchParams.get("run");
    draw();
    return true;
  });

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
  const polling = hub.live ? null : setInterval(async () => {
    const going = state.runs.some((run) => ACTIVE.has(run.status));
    if (!going && !wasGoing) return;
    const shown = shownRun();
    await again({ jobs: !going });
    if (log && shown && log.id === shown.id) log.reread({ ended: !ACTIVE.has((shownRun() || {}).status) });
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

registerPage({ path: "/jobs", title: "Jobs", nav: true, action: "view", feature: "jobs", render: renderJobsPage });
// The frame's line starts with the page, whichever page that is (D24.3).
registerMount((ctx) => {
  if (!ctx.features.jobs) return;
  hubFor(ctx).read();
});
// The job events come on the page's one stream.
for (const name of [...JOB_EVENTS, "hello"]) registerEvent(name, (data, ctx) => HUBS.get(ctx.root)?.emit(name, data));

export {};
