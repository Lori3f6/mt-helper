import { state } from "./state.js";

let requestHooks = {};
export function configureRequests(hooks) { requestHooks = hooks; }

export async function requestJson(url, options = {}) {
  const { allowNotFound = false, notifyErrors = true, ...fetchOptions } = options;
  let response;
  const method = String(fetchOptions.method || "GET").toUpperCase();
  const headers = { "Content-Type": "application/json", ...(fetchOptions.headers || {}) };
  if (state.auth.apiKey) headers["X-API-Key"] = state.auth.apiKey;
  if (state.auth.csrfToken && !["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers["X-CSRF-Token"] = state.auth.csrfToken;
  }
  try {
    response = await fetch(url, {
      ...fetchOptions,
      headers,
      credentials: "same-origin",
    });
  } catch (error) {
    if (notifyErrors) requestHooks.onError?.(error);
    if (error instanceof Error) error.notificationShown = true;
    throw error;
  }
  const data = await response.json().catch(() => ({}));
  if (allowNotFound && response.status === 404) return null;
  if (!response.ok) {
    if (response.status === 401 && data.auth_required) {
      state.auth.authenticated = false;
      state.auth.apiKey = "";
      state.auth.csrfToken = "";
      requestHooks.onAuthExpired?.();
    }
    const error = new Error(data.error || `请求失败（HTTP ${response.status}）`);
    error.status = response.status;
    error.retryAfter = Number(response.headers.get("Retry-After") || data.retry_after || 0);
    error.errorAt = data.error_at || "";
    error.traceId = data.trace_id || "";
    error.errorType = data.error_type || "";
    error.traceback = data.traceback || "";
    error.messageId = data.message_id || null;
    if (notifyErrors) requestHooks.onErrorMessage?.({
      id: error.messageId,
      severity: "error",
      title: `请求失败（HTTP ${response.status}）`,
      message: error.message,
      trace_id: error.traceId,
      error_type: error.errorType,
    });
    error.notificationShown = true;
    throw error;
  }
  return data;
}
