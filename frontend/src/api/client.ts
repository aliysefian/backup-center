import type { ApiErrorPayload } from "./types";

export const API_BASE = "/api/v1";

export class ApiError extends Error {
  status: number;
  code: string;
  correlationId: string | null;
  details: unknown;
  constructor(status: number, payload: Partial<ApiErrorPayload> & { message: string }, headerCorrelation?: string | null) {
    super(payload.message);
    this.name = "ApiError";
    this.status = status;
    this.code = payload.code ?? "error";
    this.correlationId = payload.correlation_id ?? headerCorrelation ?? null;
    this.details = payload.details ?? null;
  }
}

let csrfToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

export function setCsrfToken(t: string | null) {
  csrfToken = t;
}
export function getCsrfToken() {
  return csrfToken;
}
export function setUnauthorizedHandler(fn: (() => void) | null) {
  unauthorizedHandler = fn;
}

const MUTATING = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export interface RequestOptions {
  method?: string;
  body?: unknown;
  query?: Record<string, string | number | boolean | null | undefined>;
  signal?: AbortSignal;
  /** do not trigger the global 401 handler (used by login/me) */
  skipAuthRedirect?: boolean;
}

export function buildUrl(path: string, query?: RequestOptions["query"]): string {
  const url = `${API_BASE}${path}`;
  if (!query) return url;
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v === undefined || v === null || v === "") continue;
    sp.set(k, String(v));
  }
  const qs = sp.toString();
  return qs ? `${url}?${qs}` : url;
}

export async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const method = (opts.method ?? "GET").toUpperCase();
  const headers: Record<string, string> = { Accept: "application/json" };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (MUTATING.has(method) && csrfToken) headers["X-CSRF-Token"] = csrfToken;

  let res: Response;
  try {
    res = await fetch(buildUrl(path, opts.query), {
      method,
      headers,
      credentials: "same-origin",
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      signal: opts.signal,
    });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, { code: "network_error", message: "Cannot reach the Backup Center API. Check your connection and that the backend is running." });
  }

  const cid = res.headers.get("X-Correlation-ID");
  if (res.status === 204) return undefined as T;

  let data: unknown = null;
  const text = await res.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }

  if (!res.ok) {
    const env = (data as { error?: Partial<ApiErrorPayload> } | null)?.error;
    const err = new ApiError(
      res.status,
      env && typeof env.message === "string"
        ? { code: env.code, message: env.message, correlation_id: env.correlation_id, details: env.details }
        : { code: "http_error", message: `Request failed with status ${res.status}` },
      cid,
    );
    if (res.status === 401 && !opts.skipAuthRedirect) unauthorizedHandler?.();
    throw err;
  }
  return data as T;
}

export const api = {
  get: <T>(path: string, query?: RequestOptions["query"], signal?: AbortSignal) => request<T>(path, { query, signal }),
  post: <T>(path: string, body?: unknown, query?: RequestOptions["query"]) => request<T>(path, { method: "POST", body: body ?? {}, query }),
  put: <T>(path: string, body?: unknown) => request<T>(path, { method: "PUT", body: body ?? {} }),
  patch: <T>(path: string, body?: unknown) => request<T>(path, { method: "PATCH", body: body ?? {} }),
  delete: <T>(path: string) => request<T>(path, { method: "DELETE" }),
};

/** Turn FastAPI/pydantic validation details into { "a.b.0.c": "message" } */
export function fieldErrors(err: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (!(err instanceof ApiError) || !Array.isArray(err.details)) return out;
  for (const d of err.details as { loc?: (string | number)[]; msg?: string }[]) {
    if (!d || !Array.isArray(d.loc)) continue;
    const loc = d.loc.filter((x) => x !== "body" && x !== "config");
    out[loc.join(".")] = d.msg ?? "invalid";
  }
  return out;
}

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}
