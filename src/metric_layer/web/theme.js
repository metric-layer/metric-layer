// Light and dark. The page follows the system until the person picks one; the
// pick is saved: through the host's savePreference when it gives one (Metric
// Layer Cloud keeps it on the server), else in this browser's localStorage,
// keyed by apiBase so each project of ml dev keeps its own.

export const THEMES = ["system", "light", "dark"];
export const THEME_LABELS = { system: "System", light: "Light", dark: "Dark" };

export const storageKey = (apiBase, name) => `ml:${apiBase}:${name}`;

export function readStored(key) {
  try {
    return window.localStorage.getItem(key);
  } catch (_) {
    return null; // storage is off in this browser
  }
}

export function writeStored(key, value) {
  try {
    if (value == null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch (_) {
    // storage is off or full: the pick lasts until the page closes
  }
}

// createTheme(wrapper, settings) -> {get(), set(name), onChange(fn), dispose()}
export function createTheme(wrapper, settings) {
  const save = settings.host && typeof settings.host.savePreference === "function" ? settings.host.savePreference : null;
  const key = storageKey(settings.apiBase, "theme");
  const listeners = new Set();
  let current = THEMES.includes(settings.theme) ? settings.theme : "system";
  if (!save && !settings.embed) { // a page that embeds a dashboard has no theme menu: its own theme holds
    const stored = readStored(key);
    if (THEMES.includes(stored)) current = stored;
  }

  function show() {
    wrapper.setAttribute("data-theme", current);
    // ml dev's own document: the background outside the shadow root follows.
    if (settings.chrome === "full") document.documentElement.setAttribute("data-ml-theme", current);
  }
  show();

  return {
    get: () => current,
    // unmount(): ml dev's own document goes back to how it was, unless another page has set it since.
    dispose() {
      if (settings.chrome === "full" && document.documentElement.getAttribute("data-ml-theme") === current) document.documentElement.removeAttribute("data-ml-theme");
    },
    set(name) {
      if (!THEMES.includes(name) || name === current) return;
      current = name;
      show();
      if (save) {
        try { Promise.resolve(save({ theme: name })).catch(() => {}); } catch (_) { /* the host's problem */ }
      } else {
        writeStored(key, name === "system" ? null : name);
      }
      for (const fn of listeners) fn(name);
    },
    onChange(fn) {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };
}
