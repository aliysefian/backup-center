import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";

const post = vi.fn(async (..._args: unknown[]) => ({ id: "recover-1" }));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => true }) }));
vi.mock("@/api/queries", () => ({
  useSources: () => ({ data: [{ id: "source-1", name: "Production" }] }),
  useSnapshots: () => ({ data: { items: [] } }),
}));
vi.mock("@/api/client", () => ({
  api: {
    get: async (path: string) => {
      if (path === "/offsite/repositories") return [{ id: "repo-1", name: "ParsPack copy", provider: "parspack", bucket: "private-bucket", endpoint: "https://s3.example.com", enabled: true, require_immutability: false, min_retention_days: 0, assignments: { "source-1": ["*"] }, capabilities: {}, last_checked_at: null }];
      if (path === "/offsite/jobs") return { items: [{ id: "job-1", repository_id: "repo-1", snapshot_id: "snap-1", state: "FAILED", bytes_done: 0, bytes_total: 100, attempts: 4, error: "ClientError", result: null }] };
      if (path === "/offsite/stats") return { "repo-1": { pending: 0, failed: 1, completed: 0, logical_bytes: 0, last_verification: null, last_restore_test: null } };
      if (path === "/offsite/recovery") return [];
      if (path.endsWith("/recovery-points")) return { items: [] };
      throw new Error(path);
    },
    post: (...args: unknown[]) => post(...args),
    patch: async () => ({}),
  },
  errorMessage: (e: unknown) => String(e),
}));

import OffsitePage from "./OffsitePage";

it("keeps failed replication and unknown immutability visible", async () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}><MemoryRouter><OffsitePage /></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText("ParsPack copy", { selector: "button" })).toBeInTheDocument();
  expect(screen.getByText("1 failed")).toBeInTheDocument();
  expect(screen.getByText("Immutability unverified")).toBeInTheDocument();
  expect(screen.getByText(/FAILED · 0 B/)).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /retry/i }));
  expect(post).toHaveBeenCalledWith("/offsite/jobs/job-1/retry");
});
