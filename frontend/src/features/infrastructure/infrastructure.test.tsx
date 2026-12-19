import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Coverage, ExecutionDetail, InfraSummary } from "@/api/types";
import { CoverageChip, MethodText } from "./coverage";
import { SummaryCards } from "./SummaryCards";
import { toDraft, toPolicy } from "./PolicyDialog";
import { emptyDraft, stepErrors } from "../postgres/pgDraft";
import { composeErrors } from "../postgres/ComposeConfigForm";
import { GroupChips } from "../groups/status";
import { roleFor, suggest } from "@/pages/GroupEditorPage";
import { ExecutionTimeline } from "../applications/ExecutionTimeline";

const cov = (over: Partial<Coverage>): Coverage => ({ status: "protected", method: "postgresql_logical", by: [{ source_id: "pg", name: "PG backup", kind: "application", enabled: true }], notes: [], ...over }) as Coverage;

describe("coverage chips", () => {
  it.each([["protected", "Protected"], ["partially_protected", "Partially protected"], ["not_protected", "Not protected"], ["excluded", "Excluded"], ["unsupported", "Unsupported"], ["not_applicable", "No persistent data"]] as const)("%s", (status, label) => {
    render(<CoverageChip coverage={cov({ status })} />);
    expect(screen.getByText(label)).toBeInTheDocument();
  });
  it("is Unknown without data and names the method", () => {
    render(<><CoverageChip coverage={null} /><MethodText coverage={cov({})} /></>);
    expect(screen.getByText("Unknown")).toBeInTheDocument();
    expect(screen.getByText(/PostgreSQL logical backup/)).toBeInTheDocument();
  });
});

describe("summary cards", () => {
  const d = { totals: { registered_servers: 1, compose_projects: 2, postgres_instances: 1, databases: 5, excluded_databases: 1, database_coverage_percent: 75, protected_databases: 3, unprotected_databases: 1, partially_protected_projects: 1, stale_backups: 0, failed_sources: ["pg"] } } as unknown as InfraSummary;
  it("shows excluded separately and failures by name", () => {
    render(<SummaryCards d={d} />);
    expect(screen.getByText("75%")).toBeInTheDocument();
    expect(screen.getByText("1 intentionally excluded")).toBeInTheDocument();
    expect(screen.getByTestId("tile-unprotected-databases")).toHaveTextContent("1");
    expect(screen.getByTestId("tile-failed-backup-sources")).toHaveTextContent("pg");
  });
});

describe("server policy", () => {
  it("round-trips and omits empty limits", () => {
    const p = toPolicy(toDraft({ max_concurrent_backups: 2, window_start: "01:00", window_end: "05:00", defer_on_high_load: true } as never));
    expect(p).toMatchObject({ max_concurrent_backups: 2, window_start: "01:00", window_end: "05:00", defer_on_high_load: true });
    expect(toPolicy(toDraft({} as never))).toEqual({});
  });
});

describe("postgres wizard validation", () => {
  it("requires a server, valid id, a database choice and rejects overlap", () => {
    const d = emptyDraft();
    expect(Object.keys(stepErrors(0, d, false))).toEqual(expect.arrayContaining(["id", "name", "serverId"]));
    expect(stepErrors(3, d, false).databases).toMatch(/at least one/i);
    expect(stepErrors(3, { ...d, databases: ["a"], exclude_databases: ["a"] }, false).databases).toMatch(/both/);
    expect(stepErrors(3, { ...d, databases: ["a\nb"] }, false).databases).toMatch(/Invalid/);
    expect(stepErrors(3, { ...d, auto_include_new: true }, false)).toEqual({});
  });
  it("needs a password only for password auth and an absolute secret path", () => {
    const d = { ...emptyDraft(), username: "app" };
    expect(stepErrors(2, { ...d, auth: "password_file" }, false).password).toBeTruthy();
    expect(stepErrors(2, { ...d, auth: "password_file" }, true).password).toBeUndefined();
    expect(stepErrors(2, { ...d, auth: "container_file", container_password_file: "../x" }, false).container_password_file).toBeTruthy();
  });
});

describe("compose config form", () => {
  it("rejects directories and relative paths", () => {
    const base = { id: "c", name: "n", serverId: "s", project: "p", files: ["/srv/p/docker-compose.yml"], env: "", extra: "" };
    expect(composeErrors(base, false)).toEqual({});
    expect(Object.keys(composeErrors({ ...base, files: ["relative.yml"] }, false)).length).toBeGreaterThan(0);
  });
});

describe("groups", () => {
  it("chips show state, stale and verification-required", () => {
    render(<GroupChips g={{ protection: "PARTIALLY_PROTECTED", execution: "PARTIALLY_SUCCESSFUL", stale: true, verification_required: true }} />);
    for (const t of ["Partially protected", "Partially successful", "Stale", "Verification required"]) expect(screen.getByText(t)).toBeInTheDocument();
  });
  it("derives roles and suggests components from real coverage", () => {
    expect(roleFor("postgresql_logical", "application")).toBe("database");
    expect(roleFor("compose_config", "application")).toBe("compose_config");
    expect(roleFor("docker_volume", "files")).toBe("files");
    const c = { resources: { "cp/shop": cov({ method: "compose_config", by: [{ source_id: "cfg", name: "cfg", kind: "application", enabled: true }] }), "pg/ct/shop/db/x": cov({ by: [{ source_id: "pg", name: "pg", kind: "application", enabled: true }] }), "cp/other": cov({ by: [{ source_id: "zz", name: "zz", kind: "application", enabled: true }] }) } } as unknown as Parameters<typeof suggest>[0];
    const s = suggest(c, ["cp/shop", "pg/ct/shop"]);
    expect(s.map((x) => x.source_id)).toEqual(["pg", "cfg"]);
  });
});

describe("execution timeline components", () => {
  it("lists each database with its own state and pg_dump runs", () => {
    const names = ["preflight", "lock", "generate", "artifacts", "config", "transfer", "verify", "commit", "cleanup"] as const;
    const e = { execution_id: "e", job_id: "e", source_id: "pg", provider: "postgresql_logical", status: "running", stages: names.map((n) => ({ name: n, status: "pending", attempts: 0, reused: false, reuse_count: 0, duration_s: null, started_at: null, finished_at: null, retry_reason: null, error: null })), remote: { generation_runs: 1, exit_code: 0, launched_at: null, finished_at: null, quiesce_active: false, state: "running" }, artifacts: [], application: {}, remote_cleaned: false,
      components: [{ name: "a", kind: "database", generation: "generated", db_size_bytes: 1000, dump_bytes: 500, transfer: "completed", error: null, pg_dump_runs: 1 }, { name: "b", kind: "database", generation: "failed", db_size_bytes: null, dump_bytes: null, transfer: "n/a", error: { message: "permission denied" }, pg_dump_runs: 1 }] } as unknown as ExecutionDetail;
    render(<MemoryRouter><ExecutionTimeline execution={e} jobActive /></MemoryRouter>);
    expect(screen.getAllByTestId("execution-component")).toHaveLength(2);
    expect(screen.getByText("permission denied")).toBeInTheDocument();
  });
});
