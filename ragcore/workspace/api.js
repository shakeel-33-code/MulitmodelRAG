/* Authenticated, same-origin API client. No token persistence or unsafe HTML. */
let token = "";
let sessionEpoch = 0;
const pending = new Set();
export function setToken(next) {
  for (const controller of pending) controller.abort();
  pending.clear();
  token = next;
  sessionEpoch++;
}
export function connected() {
  return Boolean(token);
}
export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}
export async function api(path, options = {}) {
  if (!path.startsWith("/") || path.startsWith("//"))
    throw new Error("Invalid API path");
  const epoch = sessionEpoch,
    controller = new AbortController();
  pending.add(controller);
  const timeout = setTimeout(() => controller.abort(), 190000);
  try {
    const headers = { Accept: "application/json", ...options.headers };
    if (token) headers.Authorization = "Bearer " + token;
    if (options.body !== undefined)
      headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
      method: options.method || (options.body === undefined ? "GET" : "POST"),
      body:
        options.body === undefined ? undefined : JSON.stringify(options.body),
      headers,
      signal: controller.signal,
      cache: "no-store",
      redirect: "error",
      credentials: "same-origin",
    });
    if (epoch !== sessionEpoch) throw new Error("Session changed");
    if (!response.ok) {
      let data;
      try {
        data = await response.json();
      } catch {
        data = {};
      }
      const detail = data.detail;
      const message =
        typeof detail === "string"
          ? detail
          : Array.isArray(detail)
            ? detail
                .map((x) => (x.loc || []).join(".") + ": " + x.msg)
                .join("; ")
            : "Request failed";
      throw new ApiError(response.status, response.status + " · " + message);
    }
    return options.blob ? response.blob() : response.json();
  } catch (error) {
    if (error.name === "AbortError")
      throw new Error("Request cancelled or timed out");
    throw error;
  } finally {
    clearTimeout(timeout);
    pending.delete(controller);
  }
}
export const enc = encodeURIComponent;
