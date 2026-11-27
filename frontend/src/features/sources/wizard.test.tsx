import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { SourceWizard } from "./SourceWizard";
import { HostKeyDiscovery } from "./HostKeyDiscovery";
import { setCsrfToken } from "@/api/client";
import type { Source } from "@/api/types";
import { sourceFixture } from "../../../e2e/helpers";

const wrap = (ui: React.ReactElement) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter>{ui}</MemoryRouter>
  </QueryClientProvider>
);

let calls: { url: string; method: string; body: unknown; headers: Record<string, string> }[] = [];
beforeEach(() => {
  calls = [];
  setCsrfToken("csrf-1");
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ url, method, body, headers: (init?.headers ?? {}) as Record<string, string> });
      if (url.includes("discover-host-key")) {
        return new Response(JSON.stringify({ host: "h", port: 22, keys: [{ known_hosts_line: "h ssh-ed25519 AAAAKEY", fingerprint: "SHA256:abc", type: "ssh-ed25519", bits: 256 }] }), { status: 200 });
      }
      if (method === "PUT") return new Response(JSON.stringify(sourceFixture()), { status: 200 });
      return new Response("{}", { status: 200 });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

const source = () => sourceFixture() as unknown as Source;

describe("SourceWizard (edit mode)", () => {
  it("never renders stored secrets: shows chips and empty write-only fields", () => {
    render(wrap(<SourceWizard source={source()} />));
    expect(screen.getAllByText("stored ✓").length).toBeGreaterThanOrEqual(2);
    expect((screen.getByLabelText(/SSH private key/) as HTMLTextAreaElement).value).toBe("");
    expect((screen.getByLabelText(/Trusted host key/) as HTMLTextAreaElement).value).toBe("");
    expect(document.body.innerHTML).not.toMatch(/private_key_path|password_file/);
  });

  it("saves via PUT with CSRF header and without secret fields unless typed", async () => {
    const user = userEvent.setup();
    render(wrap(<SourceWizard source={source()} />));
    for (let i = 0; i < 5; i++) await user.click(screen.getByRole("button", { name: /^Next/ }));
    await user.click(screen.getByRole("button", { name: /Save changes/ }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    const put = calls.find((c) => c.method === "PUT")!;
    expect(put.url).toContain("/sources/prod-01");
    expect(put.headers["X-CSRF-Token"]).toBe("csrf-1");
    const body = put.body as Record<string, unknown>;
    expect(body).not.toHaveProperty("private_key");
    expect(body).not.toHaveProperty("known_hosts");
    expect(JSON.stringify(body)).not.toMatch(/private_key_path|known_hosts_path|password_file/);
  });

  it("sends a new private key when the user types one", async () => {
    const user = userEvent.setup();
    render(wrap(<SourceWizard source={source()} />));
    await user.type(screen.getByLabelText(/SSH private key/), "NEWKEY");
    for (let i = 0; i < 5; i++) await user.click(screen.getByRole("button", { name: /^Next/ }));
    await user.click(screen.getByRole("button", { name: /Save changes/ }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect((calls.find((c) => c.method === "PUT")!.body as { private_key: string }).private_key).toBe("NEWKEY\n");
  });
});

describe("SourceWizard (create mode) validation", () => {
  it("blocks Next with inline errors on step 1", async () => {
    const user = userEvent.setup();
    render(wrap(<SourceWizard />));
    await user.click(screen.getByRole("button", { name: /^Next/ }));
    expect((await screen.findAllByRole("alert")).length).toBeGreaterThan(0);
    expect(screen.getByText("Server Connection", { selector: "h2" })).toBeInTheDocument();
  });
});

describe("HostKeyDiscovery", () => {
  it("only allows using a key after the out-of-band verification checkbox is ticked", async () => {
    const user = userEvent.setup();
    const onUse = vi.fn();
    render(wrap(<HostKeyDiscovery host="h" port={22} onUse={onUse} />));
    await user.click(screen.getByRole("button", { name: /Discover host key/ }));
    const use = await screen.findByRole("button", { name: /Use this key/ });
    expect(screen.getByText("SHA256:abc")).toBeInTheDocument();
    expect(use).toBeDisabled();
    await user.click(use);
    expect(onUse).not.toHaveBeenCalled();
    await user.click(screen.getByRole("checkbox", { name: /verified this fingerprint out-of-band/ }));
    expect(use).toBeEnabled();
    await user.click(use);
    expect(onUse).toHaveBeenCalledWith("h ssh-ed25519 AAAAKEY");
  });
});
