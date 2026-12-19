// Calls the page's API under apiBase: /api in ml dev, /api/t/<tenant>/<env> in
// the cloud. Errors come back as ApiError with the server's message, code and
// request id (contracts.md 2.5.4), and go to the host's onError too.

export class ApiError extends Error {
  constructor(status, body = {}) {
    super(body.error || `The server answered ${status}.`);
    this.status = status;
    this.code = body.code || null;
    this.file = body.file ?? null;
    this.line = body.line ?? null;
    this.suggestions = body.suggestions || [];
    this.requestId = body.requestId || null;
  }
}

export function createApi({ apiBase, headers, credentials, onError, unreachable }) {
  function report(error) {
    if (onError) {
      try { onError({ status: error.status, code: error.code, message: error.message }); } catch (_) { /* the host's problem */ }
    }
    return error;
  }

  async function call(method, path, body) {
    const extra = typeof headers === "function" ? headers() : headers || {};
    const init = { method, credentials, headers: { Accept: "application/json", ...extra } };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(apiBase + path, init);
    } catch (_) {
      throw report(new ApiError(0, { error: unreachable, code: "unreachable" }));
    }
    const json = (response.headers.get("Content-Type") || "").includes("json");
    const data = json ? await response.json().catch(() => null) : null;
    if (!response.ok) throw report(new ApiError(response.status, data || { error: response.statusText || undefined }));
    return data;
  }

  return { get: (path) => call("GET", path), post: (path, body = {}) => call("POST", path, body) };
}
