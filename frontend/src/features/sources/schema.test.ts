import { describe, expect, it } from "vitest";
import { buildSourceIn, defaultValues, FORBIDDEN_CONFIG_KEYS, fromSource, makeSourceSchema, newDatabase, newDirectory, remotePathError, sourceSchema, stepOfField, type SourceFormValues } from "./schema";
import { sourceFixture } from "../../../e2e/helpers";
import type { Source } from "@/api/types";

const valid = (over: Partial<SourceFormValues> = {}): SourceFormValues => ({
  ...defaultValues,
  id: "prod-01",
  name: "Prod",
  ssh: { ...defaultValues.ssh, host: "10.0.0.5", username: "backup" },
  private_key: "KEY",
  known_hosts: "10.0.0.5 ssh-ed25519 AAAA",
  directories: [{ ...newDirectory(), name: "media", remote_path: "/var/www/media/" }],
  ...over,
});
const issues = (v: SourceFormValues, editing = false) => {
  const r = makeSourceSchema(editing).safeParse(v);
  return r.success ? [] : r.error.issues.map((i) => `${i.path.join(".")}: ${i.message}`);
};

describe("source schema", () => {
  it("accepts a valid directory-only source", () => expect(sourceSchema.safeParse(valid()).success).toBe(true));
  it("rejects a bad id", () => expect(issues(valid({ id: "Bad ID!" })).join()).toMatch(/^id:/));
  it("rejects relative and '..' remote paths and root", () => {
    expect(remotePathError("var/www")).toBeTruthy();
    expect(remotePathError("/var/../etc")).toMatch(/\.\./);
    expect(remotePathError("/")).toBeTruthy();
    expect(remotePathError("/var/www/")).toBeNull();
    const v = valid({ directories: [{ ...newDirectory(), name: "a", remote_path: "relative/path" }] });
    expect(issues(v).join()).toContain("directories.0.remote_path");
  });
  it("requires docker container in docker mode", () => {
    const v = valid({ pgEnabled: true, pg: { ...defaultValues.pg, mode: "docker", username: "pg", docker_container: "", databases: [{ ...newDatabase(), name: "app" }] } });
    expect(issues(v).join()).toContain("pg.docker_container");
    expect(issues({ ...v, pg: { ...v.pg, docker_container: "db" } })).toEqual([]);
  });
  it("rejects duplicate directory and database names", () => {
    const d = { ...newDirectory(), name: "x", remote_path: "/a/" };
    expect(issues(valid({ directories: [d, d] })).join()).toContain("Duplicate directory name");
    const db = { ...newDatabase(), name: "app" };
    expect(issues(valid({ pgEnabled: true, pg: { ...defaultValues.pg, username: "pg", databases: [db, db] } })).join()).toContain("Duplicate database name");
  });
  it("rejects reserved directory name 'databases'", () => {
    expect(issues(valid({ directories: [{ ...newDirectory(), name: "databases", remote_path: "/a/" }] })).join()).toContain("reserved");
  });
  it("requires at least one database or directory", () => expect(issues(valid({ directories: [] })).join()).toContain("at least one"));
  it("validates time, timezone and retention", () => {
    expect(issues(valid({ schedule: { ...defaultValues.schedule, times: ["25:00"] } })).join()).toContain("schedule.times");
    expect(issues(valid({ schedule: { ...defaultValues.schedule, times: [] } })).join()).toContain("schedule.times");
    expect(issues(valid({ schedule: { ...defaultValues.schedule, times: ["03:00", "03:00"] } })).join()).toContain("Duplicate time");
    expect(issues(valid({ schedule: { ...defaultValues.schedule, times: ["03:00", "15:00"] } })).join()).not.toContain("schedule.times");
    expect(issues(valid({ schedule: { ...defaultValues.schedule, timezone: "Mars/Base" } })).join()).toContain("schedule.timezone");
    expect(issues(valid({ retention: { ...defaultValues.retention, daily: -1 } })).join()).toContain("retention.daily");
  });
  it("validates directory completeness checks and maps them to the API shape", () => {
    const dir = { ...newDirectory(), name: "media", remote_path: "/a/" };
    expect(issues(valid({ directories: [{ ...dir, exp_max_shrink_percent: "150" }] })).join()).toContain("exp_max_shrink_percent");
    expect(issues(valid({ directories: [{ ...dir, exp_min_files: "x" }] })).join()).toContain("exp_min_files");
    expect(issues(valid({ directories: [{ ...dir, exp_required_paths: "../etc" }] })).join()).toContain("exp_required_paths");
    expect(issues(valid({ directories: [{ ...dir, exp_min_files: "10", exp_required_paths: "uploads\n", exp_action: "fail" }] }))).toEqual([]);
  });
  it("validates recovery objectives and sends numbers or null", () => {
    expect(issues(valid({ objectives: { rpo_hours: "0", rto_minutes: "" } })).join()).toContain("objectives.rpo_hours");
    expect(issues(valid({ objectives: { rpo_hours: "", rto_minutes: "abc" } })).join()).toContain("objectives.rto_minutes");
    const body = buildSourceIn(valid({ objectives: { rpo_hours: "6", rto_minutes: "" } }) as SourceFormValues, { enabled: true });
    expect((body.config as Record<string, unknown>).objectives).toEqual({ rpo_hours: 6, rto_minutes: null });
  });
  it("hook commands must be absolute when the mode needs them", () => {
    const c = { ...defaultValues.consistency, mode: "write_freeze" as const, freeze_command: "freeze", unfreeze_command: "/bin/true" };
    expect(issues(valid({ consistency: c })).join()).toContain("absolute");
    expect(issues(valid({ consistency: { ...c, mode: "filesystem_snapshot", snapshot_command: "" } })).join()).toContain("snapshot");
  });
  it("secrets are required on create but optional when editing", () => {
    const v = valid({ private_key: "", known_hosts: "" });
    expect(issues(v).join()).toContain("private_key");
    expect(issues(v, true)).toEqual([]);
  });
});

describe("payload builder", () => {
  it("never includes secret file paths and omits empty secrets", () => {
    const stored = sourceFixture() as unknown as Source;
    (stored.config.ssh as Record<string, unknown>).private_key_path = "/run/secrets/x";
    (stored.config.ssh as Record<string, unknown>).known_hosts_path = "/run/secrets/y";
    (stored.config.postgresql as unknown as Record<string, unknown>).password_file = "/run/secrets/z";
    const body = buildSourceIn(fromSource(stored), { enabled: true });
    const json = JSON.stringify(body);
    for (const k of FORBIDDEN_CONFIG_KEYS) expect(json).not.toContain(k);
    expect(body.private_key).toBeUndefined();
    expect(body.known_hosts).toBeUndefined();
    expect(body.postgres_password).toBeUndefined();
    expect((body.config.ssh as { strict_host_key_checking: boolean }).strict_host_key_checking).toBe(true);
  });
  it("sends secrets only when typed and preserves unknown stored fields", () => {
    const stored = sourceFixture() as unknown as Source;
    (stored.config.postgresql!.databases[0] as unknown as Record<string, unknown>).required_schemas = ["public"];
    const v = fromSource(stored);
    const body = buildSourceIn({ ...v, private_key: "NEWKEY", postgres_password: "pw" }, { enabled: false });
    expect(body.private_key).toBe("NEWKEY\n");
    expect(body.postgres_password).toBe("pw");
    expect(body.known_hosts).toBeUndefined();
    expect((body.config as { enabled: boolean }).enabled).toBe(false);
    const pg = body.config.postgresql as { databases: { required_schemas: string[] }[] };
    expect(pg.databases[0].required_schemas).toEqual(["public"]);
  });
  it("omits postgresql when disabled", () => {
    expect(buildSourceIn(valid(), { enabled: true }).config).not.toHaveProperty("postgresql");
  });
});

describe("stepOfField", () => {
  it("maps fields to steps", () => {
    expect(stepOfField("ssh.host")).toBe(0);
    expect(stepOfField("pg.databases.0.name")).toBe(1);
    expect(stepOfField("directories.0.name")).toBe(2);
    expect(stepOfField("schedule.times")).toBe(3);
    expect(stepOfField("retention.daily")).toBe(4);
  });
});

describe("docker section", () => {
  const docker = { ...defaultValues.docker, containers: "web\ndb" };
  it("is omitted unless enabled", () => expect(buildSourceIn(valid(), { enabled: true }).config.docker).toBeUndefined());
  it("builds the docker config from line lists", () => {
    const body = buildSourceIn(valid({ dockerEnabled: true, docker: { ...docker, consistency: "pause" } }), { enabled: true });
    expect(body.config.docker).toMatchObject({ containers: ["web", "db"], volumes: [], consistency: "pause", helper_image: "alpine" });
  });
  it("lets a source be docker-only", () => {
    expect(issues(valid({ directories: [], dockerEnabled: true, docker }))).toEqual([]);
  });
  it("rejects bad names, relative paths and pause without containers", () => {
    expect(issues(valid({ dockerEnabled: true, docker: { ...docker, containers: "web;rm" } })).join()).toContain("docker.containers");
    expect(issues(valid({ dockerEnabled: true, docker: { ...docker, compose_files: "rel.yml" } })).join()).toContain("docker.compose_files");
    expect(issues(valid({ dockerEnabled: true, docker: { ...docker, containers: "", volumes: "v", consistency: "stop" } })).join()).toContain("docker.consistency");
  });
});
