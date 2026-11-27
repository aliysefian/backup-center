import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, fieldErrors, request, setCsrfToken, setUnauthorizedHandler } from "./client";

function mockFetch(status: number, body: unknown, headers: Record<string, string> = {}) {
  const fn = vi.fn(async (..._a: unknown[]) => new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } }));
  vi.stubGlobal("fetch", fn);
  return fn;
}
const lastInit = (fn: { mock: { calls: unknown[][] } }) => (fn.mock.calls.at(-1) as unknown as [string, RequestInit])[1];

describe("api client", () => {
  beforeEach(() => {
    setCsrfToken("tok-123");
    setUnauthorizedHandler(null);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    setCsrfToken(null);
  });

  it("sends X-CSRF-Token on mutating requests only", async () => {
    const f = mockFetch(200, { ok: true });
    await api.post("/sources/x/run");
    expect((lastInit(f).headers as Record<string, string>)["X-CSRF-Token"]).toBe("tok-123");
    for (const m of ["put", "patch"] as const) {
      await api[m]("/x", {});
      expect((lastInit(f).headers as Record<string, string>)["X-CSRF-Token"]).toBe("tok-123");
    }
    await api.delete("/x");
    expect((lastInit(f).headers as Record<string, string>)["X-CSRF-Token"]).toBe("tok-123");
    await api.get("/dashboard");
    expect((lastInit(f).headers as Record<string, string>)["X-CSRF-Token"]).toBeUndefined();
  });

  it("uses same-origin credentials and the /api/v1 base with query params", async () => {
    const f = mockFetch(200, {});
    await api.get("/jobs", { page: 2, q: "", state: "FAILED", none: undefined });
    expect(f.mock.calls[0][0]).toBe("/api/v1/jobs?page=2&state=FAILED");
    expect(lastInit(f).credentials).toBe("same-origin");
  });

  it("maps the error envelope to ApiError with correlation id", async () => {
    mockFetch(409, { error: { code: "conflict", message: "a job is already active", correlation_id: "abc123", details: null } });
    const err = (await api.post("/sources/x/run").catch((e) => e)) as ApiError;
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(409);
    expect(err.code).toBe("conflict");
    expect(err.message).toBe("a job is already active");
    expect(err.correlationId).toBe("abc123");
  });

  it("falls back to the X-Correlation-ID header and a generic message for non-envelope errors", async () => {
    mockFetch(502, undefined, { "X-Correlation-ID": "hdr-1" });
    const err = (await api.get("/x").catch((e) => e)) as ApiError;
    expect(err.status).toBe(502);
    expect(err.correlationId).toBe("hdr-1");
    expect(err.message).toMatch(/502/);
  });

  it("invokes the unauthorized handler on 401 unless skipped", async () => {
    const h = vi.fn();
    setUnauthorizedHandler(h);
    mockFetch(401, { error: { code: "unauthenticated", message: "not authenticated", correlation_id: "c" } });
    await api.get("/dashboard").catch(() => undefined);
    expect(h).toHaveBeenCalledTimes(1);
    await request("/auth/me", { skipAuthRedirect: true }).catch(() => undefined);
    expect(h).toHaveBeenCalledTimes(1);
  });

  it("maps network failures to a status 0 error", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("failed"))));
    const err = (await api.get("/x").catch((e) => e)) as ApiError;
    expect(err.status).toBe(0);
    expect(err.code).toBe("network_error");
  });

  it("returns undefined for 204", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));
    await expect(api.delete("/sources/x")).resolves.toBeUndefined();
  });

  it("extracts field errors from validation details", () => {
    const e = new ApiError(422, { code: "validation_error", message: "bad", details: [{ loc: ["body", "config", "ssh", "host"], msg: "invalid host" }] });
    expect(fieldErrors(e)).toEqual({ "ssh.host": "invalid host" });
    expect(fieldErrors(new Error("x"))).toEqual({});
  });
});
