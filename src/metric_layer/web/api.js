// Calls the page's API under apiBase: /api in ml dev, /api/t/<tenant>/<env> in
// the cloud. Errors come back as ApiError with the server's message, code and
// request id (contracts.md 2.5.4), and go to the host's onError too. Each page
// makes its calls with its own signal: once the page is gone (another page, or
// unmount), its calls end quietly as code "aborted", without onError.

export class ApiError extends Error {
  constructor(status, body = {}) {
    super(body.error || `The server answered ${status}.`);
    this.status = status;
    this.code = body.code || null;
    this.file = body.file ?? null;
    this.line = body.line ?? null;
    this.suggestions = body.suggestions || [];
    this.path = body.path ?? null; // POST /open: the file an editor couldn't open
    this.requestId = body.requestId || null;
  }
}

const ABORTED = { error: "Stopped: the page changed.", code: "aborted" };

// createApi(settings)(signal) -> {get(path), post(path, body)}
export function createApi({ apiBase, headers, credentials, onError, unreachable, fetch: ask }) {
  const send = typeof ask === "function" ? ask : (url, init) => fetch(url, init); // the host's answers, or the network
  function report(error) {
    if (onError) {
      try { onError({ status: error.status, code: error.code, message: error.message }); } catch (_) { /* the host's problem */ }
    }
    return error;
  }

  async function call(method, path, body, signal) {
    const extra = typeof headers === "function" ? headers() : headers || {};
    const init = { method, credentials, signal, headers: { Accept: "application/json", ...extra } };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let response;
    let data = null;
    try {
      response = await send(apiBase + path, init);
      if ((response.headers.get("Content-Type") || "").includes("json")) data = await response.json().catch(() => null);
    } catch (_) {
      if (signal && signal.aborted) throw new ApiError(0, ABORTED);
      throw report(new ApiError(0, { error: unreachable, code: "unreachable" }));
    }
    if (signal && signal.aborted) throw new ApiError(0, ABORTED);
    if (!response.ok) throw report(new ApiError(response.status, data || { error: response.statusText || undefined }));
    if (data === null) {
      throw report(new ApiError(response.status, {
        error: "The server's answer wasn't JSON. Reload the page to try again.", code: "bad_response",
      }));
    }
    return data;
  }

  return (signal) => ({
    get: (path) => call("GET", path, undefined, signal),
    post: (path, body = {}) => call("POST", path, body, signal),
  });
}
