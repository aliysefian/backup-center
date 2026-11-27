import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { beforeEach, vi } from "vitest";

const validate = vi.fn();
const start = vi.fn();
let role = "admin";

vi.mock("@/lib/auth", () => ({
  useAuth: () => ({ can: (min: string) => ({ viewer: 1, operator: 2, admin: 3 })[role]! >= ({ viewer: 1, operator: 2, admin: 3 })[min]! }),
}));
vi.mock("@/api/queries", () => ({
  useSources: () => ({ isPending: false, isError: false, data: [{ id: "prod-01", name: "Production 01" }] }),
  useSnapshots: () => ({
    isPending: false,
    isError: false,
    data: { items: [{ id: "snap-1111", source_id: "prod-01", created_at: "2026-11-27T00:00:00Z", logical_size: 1000, file_count: 3, verification: { restore_test_status: "not_tested" } }] },
  }),
  useSnapshotFiles: () => ({ isPending: false, isError: false, data: { items: [], total: 0 } }),
  validateRecovery: (b: unknown) => validate(b),
  startRecovery: (b: unknown) => start(b),
}));

import { RecoveryWizard } from "./RecoveryWizard";

function setup() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <RecoveryWizard />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
const next = () => userEvent.click(screen.getByRole("button", { name: /next/i }));

async function toDestination() {
  await userEvent.click(screen.getByRole("radio", { name: /production 01/i }));
  await next();
  await userEvent.click(screen.getByRole("radio", { name: /snap-111/i }));
  await next();
  await next(); // whole snapshot
}

describe("RecoveryWizard", () => {
  beforeEach(() => {
    role = "admin";
    validate.mockReset();
    start.mockReset();
  });

  it("gates Next until a source is chosen", async () => {
    setup();
    expect(screen.getByRole("button", { name: /next/i })).toBeDisabled();
    await userEvent.click(screen.getByRole("radio", { name: /production 01/i }));
    expect(screen.getByRole("button", { name: /next/i })).toBeEnabled();
  });

  it("shows direct production restore as disabled and the restore-test disclaimer", async () => {
    setup();
    await toDestination();
    expect(screen.getByRole("radio", { name: /direct production restore/i })).toBeDisabled();
    expect(screen.getByText(/intentionally not available/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("radio", { name: /restore test/i }));
    expect(screen.getByTestId("restore-test-disclaimer")).toHaveTextContent(/not.*validate production roles, privileges or extensions/i);
  });

  it("blocks progress when validation fails and enables Execute only after ok", async () => {
    validate.mockResolvedValueOnce({ ok: false, issues: ["insufficient free space in the recovery directory"], files: 3, bytes: 10, free_bytes: 1, destination: "/b/recovery/<request-id>/" });
    setup();
    await toDestination();
    await next();
    await userEvent.click(screen.getByRole("button", { name: /validate selection/i }));
    expect(await screen.findByText(/insufficient free space/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /next/i })).toBeDisabled();

    validate.mockResolvedValueOnce({ ok: true, issues: [], files: 3, bytes: 10, free_bytes: 1e9, destination: "/b/recovery/<request-id>/" });
    await userEvent.click(screen.getByRole("button", { name: /validate again/i }));
    await waitFor(() => expect(screen.getByRole("button", { name: /next/i })).toBeEnabled());
    await next(); // review
    await next(); // execute
    expect(screen.getByRole("button", { name: /execute export/i })).toBeEnabled();
  });

  it("operators cannot choose export", async () => {
    role = "operator";
    setup();
    await toDestination();
    expect(screen.getByRole("radio", { name: /export to host recovery directory/i })).toBeDisabled();
    expect(screen.getByText(/exports require the admin role/i)).toBeInTheDocument();
  });

  it("viewers get no wizard", () => {
    role = "viewer";
    setup();
    expect(screen.getByText(/operator role required/i)).toBeInTheDocument();
  });
});
