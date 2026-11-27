import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "@/lib/auth";
import { getCsrfToken, setCsrfToken } from "@/api/client";
import { LoginPage } from "./LoginPage";

const user = { id: "1", username: "admin", role: "admin", active: true, must_change_password: false, last_login_at: null };

function setup(fetchImpl: (url: string, init?: RequestInit) => Response | Promise<Response>) {
  vi.stubGlobal("fetch", vi.fn(async (u: string, i?: RequestInit) => fetchImpl(u, i)));
  const qc = new QueryClient();
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/login"]}>
        <AuthProvider>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/" element={<div>home</div>} />
            <Route path="/change-password" element={<div>must change</div>} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const unauth = () => json(401, { error: { code: "unauthenticated", message: "not authenticated", correlation_id: "c0" } });

afterEach(() => {
  vi.unstubAllGlobals();
  setCsrfToken(null);
});

describe("login flow", () => {
  it("validates required fields client side", async () => {
    setup((u) => (u.endsWith("/auth/me") ? unauth() : json(500, {})));
    await userEvent.click(await screen.findByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("Username is required")).toBeInTheDocument();
    expect(screen.getByText("Password is required")).toBeInTheDocument();
  });

  it("logs in, stores the CSRF token in memory and navigates home", async () => {
    setup((u) => (u.endsWith("/auth/me") ? unauth() : json(200, { user, csrf_token: "csrf-1" })));
    await userEvent.type(await screen.findByLabelText("Username"), "admin");
    await userEvent.type(screen.getByLabelText("Password"), "s3cret-pass");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("home")).toBeInTheDocument();
    expect(getCsrfToken()).toBe("csrf-1");
  });

  it("forces the change-password screen when must_change_password is set", async () => {
    setup((u) => (u.endsWith("/auth/me") ? unauth() : json(200, { user: { ...user, must_change_password: true }, csrf_token: "c2" })));
    await userEvent.type(await screen.findByLabelText("Username"), "admin");
    await userEvent.type(screen.getByLabelText("Password"), "pw");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("must change")).toBeInTheDocument();
  });

  it("shows an actionable error with correlation id on bad credentials and clears the password", async () => {
    setup((u) => (u.endsWith("/auth/me") ? unauth() : json(401, { error: { code: "unauthenticated", message: "invalid credentials", correlation_id: "cid-77" } })));
    await userEvent.type(await screen.findByLabelText("Username"), "admin");
    await userEvent.type(screen.getByLabelText("Password"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("invalid credentials")).toBeInTheDocument();
    expect(screen.getByText("cid-77")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("Password")).toHaveValue(""));
  });

  it("does not render any default credentials", async () => {
    setup(() => unauth());
    await screen.findByLabelText("Username");
    expect(screen.getByLabelText("Username")).toHaveValue("");
    expect(document.body.textContent).not.toMatch(/default (user|pass)/i);
  });
});
