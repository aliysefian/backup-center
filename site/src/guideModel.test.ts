import { describe, expect, it } from "vitest";
import cli from "../../docs/_cli.json";
import placeholders from "../../docs/_placeholders.json";
import { allCommands, commandProblems, configYaml, defaultsFor, docVars, errors, missing, parseDockerLabels, pathProblem, PROVIDERS, splitList, stages, TOOLKIT_VERSION, units, withProvider, type Inputs, type Provider } from "./guideModel";

const base = (p: Provider, o: Partial<Inputs> = {}): Inputs => ({ ...defaultsFor(p), prod_host: "prod.example.com", bc_ip: "203.0.113.10", ...o });
const ALL = PROVIDERS.map((p) => p.id);

describe("one source of truth", () => {
  it("the defaults come from the same placeholder file as the documentation, and the version matches the toolkit's", () => {
    expect(TOOLKIT_VERSION).toBe(placeholders.shared.toolkit_version);
    expect(defaultsFor("gitlab").source_id).toBe(placeholders.gitlab.source_id);
    expect(defaultsFor("postgresql").source_id).toBe(placeholders.postgresql.source_id);
  });
  it("unit names are derived from the configured source id and nothing else", () => {
    const i = base("gitlab", { source_id: "my-lab" });
    expect(units(i)).toEqual({ service: "backup-export-my-lab.service", timer: "backup-export-my-lab.timer", all_timers: "backup-export-my-lab.timer backup-export-retention.timer backup-export-status.timer" });
    expect(docVars(i)).toMatchObject({ unit_service: "backup-export-my-lab.service", unit_timer: "backup-export-my-lab.timer", source_id: "my-lab" });
  });
  it("changing the source id changes every dependent command and file, and no stale name survives", () => {
    for (const p of ALL) {
      const a = JSON.stringify(stages(base(p, { source_id: "alpha-one" })));
      const b = JSON.stringify(stages(base(p, { source_id: "beta-two" })));
      expect(a).toContain("alpha-one");
      expect(a).not.toContain("beta-two");
      expect(b).toContain("beta-two");
      expect(b).not.toContain("alpha-one");
      expect(b).toContain("backup-export-beta-two.timer");
    }
  });
  it("switching provider drops the other provider's names but keeps the servers", () => {
    const g = base("gitlab", { server_id: "my-server", prod_host: "h.example.com" });
    const pg = withProvider(g, "postgresql");
    expect(pg).toMatchObject({ server_id: "my-server", prod_host: "h.example.com", source_id: placeholders.postgresql.source_id, compose_project: placeholders.postgresql.compose_project });
    expect(JSON.stringify(stages(pg))).not.toContain(placeholders.gitlab.source_id);
  });
});

describe("generated commands are real", () => {
  it.each(ALL)("every backup-export command and flag generated for %s exists in the real CLI", (p) => {
    const cmds = stages(base(p)).flatMap(allCommands);
    expect(cmds.filter((c) => c.includes("backup-export ")).length).toBeGreaterThan(4);
    expect(commandProblems(cmds, cli)).toEqual([]);
  });
  it("the checker catches an invented command or flag", () => {
    expect(commandProblems(["sudo backup-export backup-now --fast", "sudo backup-export run --nope x"], cli)).toHaveLength(2);
  });
  it("no command ever shows a GitLab user a PostgreSQL role, credential or database", () => {
    const all = JSON.stringify(stages(base("gitlab")));
    expect(all).not.toMatch(/CREATE ROLE|pg_read_all_data|credential_ref|credentials\/|psql|databases:/);
  });
  it("PostgreSQL stages do include the role, the credential file in a root-only path, and no password value", () => {
    const all = JSON.stringify(stages(base("postgresql")));
    expect(all).toMatch(/pg_read_all_data/);
    expect(all).toContain("/etc/backup-export/credentials/shop-db");
    expect(all).not.toMatch(/PASSWORD '[^<]/);
  });
  it("scheduling is after the first run, and the first systemd start uses the derived unit", () => {
    const ids = stages(base("gitlab")).map((s) => s.id);
    expect(ids).toEqual(["provider", "servers", "deployment", "ssh", "install", "config", "validate", "run", "schedule", "import", "recovery"]);
    const sch = allCommands(stages(base("gitlab", { source_id: "gl-1" })).find((s) => s.id === "schedule")!).join("\n");
    expect(sch).toContain("systemctl enable --now backup-export-gl-1.timer backup-export-retention.timer backup-export-status.timer");
    expect(sch).toContain("systemctl start --no-block backup-export-gl-1.service");
    expect(sch).toContain("journalctl -u backup-export-gl-1.service -f");
  });
  it("every command is labelled with where it runs", () => {
    for (const p of ALL) for (const s of stages(base(p))) for (const b of s.blocks) if (b.kind === "commands" || b.kind === "yaml" || b.kind === "ui") expect(["PRODUCTION SERVER", "BACKUP CENTER SERVER", "BACKUP CENTER UI", "ADMIN WORKSTATION", "INSIDE CONTAINER"]).toContain(b.ctx);
  });
  it("the unsafe account hints are not hidden and the account is never created by hand", () => {
    const ssh = JSON.stringify(stages(base("gitlab")).find((s) => s.id === "ssh"));
    expect(ssh).toMatch(/installer creates the backup-export account itself/);
    expect(ssh).toMatch(/not in the docker group/);
    expect(ssh).not.toMatch(/useradd/);
  });
});

describe("configuration", () => {
  it("states enabled explicitly, lists databases explicitly and never embeds a password", () => {
    const y = configYaml(base("postgresql", { pg_databases: "a, b" }));
    expect(y).toContain("enabled: true");
    expect(y).toContain('databases: ["a", "b"]');
    expect(y).toContain("credential_ref: shop-db");
    expect(y).not.toMatch(/password:/i);
    expect(configYaml(base("postgresql", { enabled: false }))).toContain("enabled: false");
  });
  it("GitLab: no PostgreSQL keys, optional config paths, secrets only when chosen", () => {
    const y = configYaml(base("gitlab", { include_secrets: true, extra_gitlab: ["/etc/gitlab/ssl"] }));
    expect(y).toContain("config_files: [/etc/gitlab/gitlab.rb, /etc/gitlab/ssl]");
    expect(y).toContain("include_secrets: true");
    expect(y).not.toMatch(/username:|databases:|credential_ref/);
    expect(configYaml(base("gitlab"))).toContain("include_secrets: false");
  });
  it("standalone PostgreSQL uses the container name; files use the path", () => {
    expect(configYaml(base("postgresql-standalone", { container: "pg-main" }))).toMatch(/deployment: docker\n\s+container: pg-main/);
    expect(configYaml(base("files", { files_path: "/opt/a/b" }))).toContain("path: /opt/a/b");
  });
  it("custom schedules are written as given", () => {
    expect(configYaml(base("gitlab", { calendar: "custom", custom_calendar: "Mon *-*-* 01:00:00" }))).toContain('on_calendar: "Mon *-*-* 01:00:00"');
    expect(configYaml(base("gitlab", { calendar: "every6h" }))).toContain("expected_interval_hours: 6");
  });
});

describe("validation", () => {
  it.each(ALL)("accepts the defaults for %s", (p) => expect(errors(base(p))).toEqual({}));
  it("requires explicit databases", () => expect(errors(base("postgresql", { pg_databases: " , " })).pg_databases).toMatch(/explicitly/));
  it("refuses system secrets and broad paths", () => {
    for (const p of ["/etc/shadow", "/root/x", "/var", "relative", "/opt/../etc", "/var/run/docker.sock", "/home/u/.ssh/id_ed25519"]) expect(pathProblem(p), p).not.toBeNull();
    expect(pathProblem("/opt/app/media")).toBeNull();
  });
  it("rejects bad ids, hosts, addresses, ports and schedules", () => {
    const e = errors(base("gitlab", { server_id: "Bad Id", prod_host: "-x;rm", bc_ip: "not an ip", ssh_port: "99999", source_id: "has space", calendar: "custom", custom_calendar: "x;rm" }));
    expect(Object.keys(e)).toEqual(expect.arrayContaining(["server_id", "prod_host", "bc_ip", "ssh_port", "source_id", "custom_calendar"]));
  });
  it("reports what is still missing", () => expect(missing(defaultsFor("gitlab"))).toHaveLength(2));
});

describe("pasted output is parsed locally", () => {
  it("reads docker ps rows with Compose labels", () => {
    const rows = parseDockerLabels("gitlab-gitlab-1\tgitlab\tgitlab\tgitlab/gitlab-ee:17\nredis\t\tredis\tredis:7\n");
    expect(rows[0]).toEqual({ container: "gitlab-gitlab-1", project: "gitlab", service: "gitlab", image: "gitlab/gitlab-ee:17" });
    expect(parseDockerLabels("not output at all ;; rm -rf").length).toBe(0);
    expect(splitList("x, ,y\nz")).toEqual(["x", "y", "z"]);
  });
});
