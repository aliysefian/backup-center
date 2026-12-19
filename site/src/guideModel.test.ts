import { describe, expect, it } from "vitest";
import { configYaml, defaults, errors, pathProblem, sourceIds, splitList, steps, type GuideInputs } from "./guideModel";

const base = (o: Partial<GuideInputs> = {}): GuideInputs => ({ ...defaults, host: "prod1.example.com", centerIp: "203.0.113.10", ...o });

describe("validation", () => {
  it("accepts the defaults", () => expect(errors(base())).toEqual({}));
  it("requires explicit databases and at least one source kind", () => {
    expect(errors(base({ pgDatabases: " , " })).pgDatabases).toMatch(/explicitly/);
    expect(errors(base({ wantPostgres: false })).what).toMatch(/at least one/);
  });
  it("refuses system secrets and broad paths", () => {
    for (const p of ["/etc/shadow", "/root/x", "/var", "relative", "/opt/../etc", "/var/run/docker.sock", "/home/u/.ssh/id_ed25519"]) expect(pathProblem(p), p).not.toBeNull();
    expect(pathProblem("/opt/app/media")).toBeNull();
  });
  it("rejects bad ids, hosts and addresses", () => {
    const e = errors(base({ serverId: "Bad Id", host: "-x;rm", centerIp: "not an ip" }));
    expect(Object.keys(e)).toEqual(expect.arrayContaining(["serverId", "host", "centerIp"]));
  });
  it("source ids must be unique", () => expect(errors(base({ wantFiles: true, filesId: "app-db" })).pgId).toMatch(/unique/));
});

describe("configuration", () => {
  it("lists databases explicitly and never embeds a password", () => {
    const y = configYaml(base({ pgDatabases: "a, b" }));
    expect(y).toContain('databases: ["a", "b"]');
    expect(y).toContain("credential_ref: app-db");
    expect(y).not.toMatch(/password:/i);
    expect(y).not.toMatch(/auto_include/);
  });
  it("only includes what was chosen and keeps GitLab off until reviewed", () => {
    const y = configYaml(base({ wantPostgres: false, wantGitlab: true, wantFiles: true }));
    expect(y).not.toContain("postgresql:");
    expect(y).toContain("enabled: false");
    expect(y).toContain("path: /opt/app/media");
    expect(sourceIds(base({ wantGitlab: true, wantFiles: true }))).toEqual(["app-db", "gitlab-production", "app-media"]);
  });
  it("escapes odd database names as JSON strings", () => {
    expect(configYaml(base({ pgDatabases: 'we"ird' }))).toContain('["we\\"ird"]');
    expect(splitList("x, ,y\nz")).toEqual(["x", "y", "z"]);
  });
});

describe("steps", () => {
  it("substitute the reader's values into the commands", () => {
    const s = steps(base());
    const all = s.flatMap((x) => x.commands ?? []).join("\n");
    expect(all).toContain("--from-ip 203.0.113.10");
    expect(all).toContain("backup-export run --source app-db");
    expect(all).toContain("backup-export-app-db.timer");
    expect(all).toContain("/etc/backup-export/credentials/app-db");
  });
  it("keeps a visible placeholder when the address is unknown, and never schedules before the doctor", () => {
    const s = steps(base({ centerIp: "" }));
    expect(s.flatMap((x) => x.commands ?? []).join("\n")).toContain("<BACKUP_CENTER_IP>");
    const ids = s.map((x) => x.id);
    expect(ids.indexOf("run")).toBeLessThan(ids.indexOf("schedule"));
    expect(ids.indexOf("schedule")).toBeLessThan(ids.indexOf("test"));
    expect(s.find((x) => x.id === "schedule")!.commands!.slice(-1)[0]).toBe("sudo backup-export doctor");
  });
  it("every step says what to expect or what to confirm, and where it happens", () => {
    for (const st of steps(base())) {
      expect(st.check.length).toBeGreaterThan(5);
      expect(["Backup Center", "Production server", "Both"]).toContain(st.where);
    }
  });
});
