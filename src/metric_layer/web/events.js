// Live updates from ml dev's GET /events (contracts.md 2.5.6): a changed
// dashboard file redraws, a finished build reloads everything, and a change
// that needs a build or a restart shows a banner. The browser reconnects on its
// own; while it can't, the page says so.
//
// listen(apiBase, handlers) -> stop().  handlers, each optional:
//   hello({builtAt, code}), dashboardChanged({name, file}), needsBuild({message}),
//   needsRestart({message}), built({builtAt}), catalogChanged(), mcpCall(line),
//   down(isDown)
// more: [{name, call}], the events other modules registered (registerEvent): call(data).

const EVENTS = {
  hello: "hello", "dashboard-changed": "dashboardChanged", "needs-build": "needsBuild", "needs-restart": "needsRestart",
  built: "built", "catalog-changed": "catalogChanged", "mcp-call": "mcpCall",
};

export function listen(apiBase, handlers, more = []) {
  if (typeof EventSource !== "function") return () => {};
  const source = new EventSource(`${apiBase}/events`);
  const call = (name, data) => {
    try { handlers[name]?.(data); } catch (error) { console.error(error); }
  };
  for (const [event, name] of Object.entries(EVENTS)) {
    source.addEventListener(event, (message) => {
      let data = {};
      try { data = JSON.parse(message.data); } catch (_) { /* an empty event */ }
      call(name, data);
    });
  }
  for (const each of more) {
    source.addEventListener(each.name, (message) => {
      let data = {};
      try { data = JSON.parse(message.data); } catch (_) { /* an empty event */ }
      try { each.call(data); } catch (error) { console.error(error); }
    });
  }
  source.addEventListener("open", () => call("down", false));
  source.addEventListener("error", () => call("down", true));
  return () => source.close();
}
