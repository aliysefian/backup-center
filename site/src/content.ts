import d0 from "../../docs/START_WHAT_IS.md?raw";
import d1 from "../../docs/START_CHOOSE_ARCHITECTURE.md?raw";
import d2 from "../../docs/START_REQUIREMENTS.md?raw";
import d3 from "../../docs/START_QUICK_START.md?raw";
import d4 from "../../docs/START_PRODUCTION_CHECKLIST.md?raw";
import d5 from "../../docs/INSTALLATION.md?raw";
import d6 from "../../docs/PRODUCTION_SETUP.md?raw";
import d7 from "../../docs/TUTORIAL_GITLAB_READ_ONLY.md?raw";
import d8 from "../../docs/TUTORIAL_POSTGRESQL_READ_ONLY.md?raw";
import d9 from "../../docs/PROVIDER_STANDALONE_POSTGRESQL.md?raw";
import d10 from "../../docs/PROVIDER_MULTIPLE_APPS.md?raw";
import d11 from "../../docs/APPLICATION_AWARE_BACKUP.md?raw";
import d12 from "../../docs/INFRASTRUCTURE_AND_POSTGRESQL.md?raw";
import d13 from "../../docs/TUTORIAL_INFRASTRUCTURE_POSTGRESQL.md?raw";
import d14 from "../../docs/POSTGRESQL_SETUP.md?raw";
import d15 from "../../docs/SSH_SETUP.md?raw";
import d16 from "../../docs/TUTORIAL_READ_ONLY_EXPORT.md?raw";
import d17 from "../../docs/READ_ONLY_EXPORT.md?raw";
import d18 from "../../docs/RO_INSTALL_TOOLKIT.md?raw";
import d19 from "../../docs/RO_CONFIGURE_SOURCES.md?raw";
import d20 from "../../docs/RO_SSH_SFTP.md?raw";
import d21 from "../../docs/RO_SCHEDULING.md?raw";
import d22 from "../../docs/RO_IMPORT.md?raw";
import d23 from "../../docs/RO_VERIFY_RESTORE.md?raw";
import d24 from "../../docs/RO_UPGRADE.md?raw";
import d25 from "../../docs/RO_MIGRATE.md?raw";
import d26 from "../../docs/OPS_MONITORING.md?raw";
import d27 from "../../docs/OPS_STORAGE_RETENTION.md?raw";
import d28 from "../../docs/OPS_FAILED_BACKUP_RECOVERY.md?raw";
import d29 from "../../docs/OPS_DIAGNOSTICS.md?raw";
import d30 from "../../docs/OPS_INCIDENT_RESPONSE.md?raw";
import d31 from "../../docs/TROUBLESHOOTING_EXPORT.md?raw";
import d32 from "../../docs/OPERATIONS_RUNBOOK.md?raw";
import d33 from "../../docs/INTEGRITY_VERIFICATION.md?raw";
import d34 from "../../docs/RESTORE_GUIDE.md?raw";
import d35 from "../../docs/DISASTER_RECOVERY.md?raw";
import d36 from "../../docs/OFFSITE_STORAGE.md?raw";
import d37 from "../../docs/TROUBLESHOOTING.md?raw";
import d38 from "../../docs/UPGRADE_NOTES.md?raw";
import d39 from "../../docs/REF_CONFIG_SCHEMA.md?raw";
import d40 from "../../docs/REF_CLI.md?raw";
import d41 from "../../docs/REF_FILESYSTEM.md?raw";
import d42 from "../../docs/REF_SYSTEMD.md?raw";
import d43 from "../../docs/REF_ERROR_CODES.md?raw";
import d44 from "../../docs/REF_SECURITY_CONTROLS.md?raw";
import d45 from "../../docs/REF_LIMITATIONS.md?raw";
import d46 from "../../docs/BACKUP_CONFIGURATION.md?raw";
import d47 from "../../docs/STORAGE_CONFIGURATION.md?raw";
import d48 from "../../docs/SECURITY.md?raw";
import d49 from "../../docs/ARCHITECTURE.md?raw";
import d50 from "../../docs/security/read-only-export-threat-model.md?raw";
import d51 from "../../docs/security/read-only-export-audit.md?raw";
import d52 from "../../docs/application-aware-backup-audit.md?raw";
import d53 from "../../docs/infrastructure-discovery-audit.md?raw";

export type DocGroup = "Getting Started" | "Backup Providers" | "Read-only Export" | "Operations" | "Reference" | "Background";

export interface DocPage {
  slug: string;
  file: string;
  title: string;
  summary: string;
  group: DocGroup;
  content: string;
}

export const docs: DocPage[] = [
  { slug: "start-what-is", file: "START_WHAT_IS.md", title: "What is Backup Center?", summary: "What it does and the two ways it obtains backups.", group: "Getting Started", content: d0 },
  { slug: "start-choose-architecture", file: "START_CHOOSE_ARCHITECTURE.md", title: "Choose your backup architecture", summary: "Standard SSH or Read-only Backup Export, and how to decide.", group: "Getting Started", content: d1 },
  { slug: "start-requirements", file: "START_REQUIREMENTS.md", title: "System requirements", summary: "What each server needs.", group: "Getting Started", content: d2 },
  { slug: "start-quick-start", file: "START_QUICK_START.md", title: "Quick start", summary: "The shortest correct path for two servers.", group: "Getting Started", content: d3 },
  { slug: "start-production-checklist", file: "START_PRODUCTION_CHECKLIST.md", title: "Production deployment checklist", summary: "Tick before, during and after go-live.", group: "Getting Started", content: d4 },
  { slug: "installation", file: "INSTALLATION.md", title: "Install Backup Center", summary: "Deploy a production or demo stack from a clean Linux host.", group: "Getting Started", content: d5 },
  { slug: "production-setup", file: "PRODUCTION_SETUP.md", title: "Production setup", summary: "TLS, reverse proxy, hardening, and go-live checks.", group: "Getting Started", content: d6 },
  { slug: "tutorial-gitlab-read-only", file: "TUTORIAL_GITLAB_READ_ONLY.md", title: "GitLab (Docker Compose) tutorial", summary: "Two servers to a verified, scheduled GitLab backup, step by step.", group: "Backup Providers", content: d7 },
  { slug: "tutorial-postgresql-read-only", file: "TUTORIAL_POSTGRESQL_READ_ONLY.md", title: "PostgreSQL (Docker Compose) tutorial", summary: "Two servers to verified, scheduled PostgreSQL dumps, step by step.", group: "Backup Providers", content: d8 },
  { slug: "provider-standalone-postgresql", file: "PROVIDER_STANDALONE_POSTGRESQL.md", title: "Standalone PostgreSQL container", summary: "A container started with docker run, no Compose.", group: "Backup Providers", content: d9 },
  { slug: "provider-multiple-apps", file: "PROVIDER_MULTIPLE_APPS.md", title: "Several applications on one server", summary: "One configuration, many sources, unique units.", group: "Backup Providers", content: d10 },
  { slug: "application-aware-backup", file: "APPLICATION_AWARE_BACKUP.md", title: "GitLab over Standard SSH", summary: "Native GitLab backups run by Backup Center over SSH.", group: "Backup Providers", content: d11 },
  { slug: "infrastructure-and-postgresql", file: "INFRASTRUCTURE_AND_POSTGRESQL.md", title: "Infrastructure, PostgreSQL and groups (Standard SSH)", summary: "Docker discovery, coverage, PostgreSQL logical backup, groups.", group: "Backup Providers", content: d12 },
  { slug: "tutorial-infrastructure-postgresql", file: "TUTORIAL_INFRASTRUCTURE_POSTGRESQL.md", title: "Tutorial: Compose app with PostgreSQL (Standard SSH)", summary: "Discover, create the PostgreSQL backup, verify, group, schedule.", group: "Backup Providers", content: d13 },
  { slug: "postgresql-setup", file: "POSTGRESQL_SETUP.md", title: "PostgreSQL setup (Standard SSH)", summary: "Backup roles and database access modes.", group: "Backup Providers", content: d14 },
  { slug: "ssh-setup", file: "SSH_SETUP.md", title: "SSH setup (Standard SSH)", summary: "A least-privilege account and pinned host keys.", group: "Backup Providers", content: d15 },
  { slug: "tutorial-read-only-export", file: "TUTORIAL_READ_ONLY_EXPORT.md", title: "Start here", summary: "Pick the guide for what you back up.", group: "Read-only Export", content: d16 },
  { slug: "read-only-export", file: "READ_ONLY_EXPORT.md", title: "Architecture and security model", summary: "How the mode works and why a compromised Backup Center cannot hurt the server.", group: "Read-only Export", content: d17 },
  { slug: "ro-install-toolkit", file: "RO_INSTALL_TOOLKIT.md", title: "Install the toolkit", summary: "Get a verified package, install it, check the account.", group: "Read-only Export", content: d18 },
  { slug: "ro-configure-sources", file: "RO_CONFIGURE_SOURCES.md", title: "Configure backup sources", summary: "config.yaml, enabled vs failed, validation.", group: "Read-only Export", content: d19 },
  { slug: "ro-ssh-sftp", file: "RO_SSH_SFTP.md", title: "Configure SSH and SFTP", summary: "Client key vs host key, the restricted account, rotation.", group: "Read-only Export", content: d20 },
  { slug: "ro-scheduling", file: "RO_SCHEDULING.md", title: "Configure systemd scheduling", summary: "Units, timers, manual vs scheduled runs.", group: "Read-only Export", content: d21 },
  { slug: "ro-import", file: "RO_IMPORT.md", title: "Import backups", summary: "Discover, import, states, automatic imports, S3.", group: "Read-only Export", content: d22 },
  { slug: "ro-verify-restore", file: "RO_VERIFY_RESTORE.md", title: "Verify and restore", summary: "What each verification level proves; restore procedures.", group: "Read-only Export", content: d23 },
  { slug: "ro-upgrade", file: "RO_UPGRADE.md", title: "Upgrade existing installations", summary: "Toolkit, Backup Center, rollback, from 1.0.0.", group: "Read-only Export", content: d24 },
  { slug: "ro-migrate", file: "RO_MIGRATE.md", title: "Migrate from Standard SSH", summary: "Without a gap and without losing recovery points.", group: "Read-only Export", content: d25 },
  { slug: "ops-monitoring", file: "OPS_MONITORING.md", title: "Monitoring and backup health", summary: "Three separate questions and where to read each.", group: "Operations", content: d26 },
  { slug: "ops-storage-retention", file: "OPS_STORAGE_RETENTION.md", title: "Storage, disk usage and retention", summary: "Where the bytes are, cleanup, capacity calculator.", group: "Operations", content: d27 },
  { slug: "ops-failed-backup-recovery", file: "OPS_FAILED_BACKUP_RECOVERY.md", title: "Recover from a failed backup", summary: "What a failure leaves behind and how to retry.", group: "Operations", content: d28 },
  { slug: "ops-diagnostics", file: "OPS_DIAGNOSTICS.md", title: "Logs and diagnostics", summary: "The commands that answer the usual questions.", group: "Operations", content: d29 },
  { slug: "ops-incident-response", file: "OPS_INCIDENT_RESPONSE.md", title: "Security incident response", summary: "Suspected compromise of Backup Center or the server.", group: "Operations", content: d30 },
  { slug: "troubleshooting-export", file: "TROUBLESHOOTING_EXPORT.md", title: "Troubleshooting center", summary: "Every error by deployment stage, searchable.", group: "Operations", content: d31 },
  { slug: "operations-runbook", file: "OPERATIONS_RUNBOOK.md", title: "Operations runbook", summary: "Daily checks, rotations, upgrades, and maintenance.", group: "Operations", content: d32 },
  { slug: "integrity-verification", file: "INTEGRITY_VERIFICATION.md", title: "Integrity verification", summary: "Every verification level and result state.", group: "Operations", content: d33 },
  { slug: "restore-guide", file: "RESTORE_GUIDE.md", title: "Restore guide", summary: "Export snapshots, run restore tests, recover data.", group: "Operations", content: d34 },
  { slug: "disaster-recovery", file: "DISASTER_RECOVERY.md", title: "Disaster recovery", summary: "Recover when Backup Center itself is unavailable.", group: "Operations", content: d35 },
  { slug: "offsite-storage", file: "OFFSITE_STORAGE.md", title: "Offsite storage (S3)", summary: "Repositories, replication, retention.", group: "Operations", content: d36 },
  { slug: "troubleshooting", file: "TROUBLESHOOTING.md", title: "General troubleshooting", summary: "Deployment and backup failures outside the export mode.", group: "Operations", content: d37 },
  { slug: "upgrade-notes", file: "UPGRADE_NOTES.md", title: "Upgrade notes", summary: "Migrations, restore and rollback.", group: "Operations", content: d38 },
  { slug: "ref-config-schema", file: "REF_CONFIG_SCHEMA.md", title: "Configuration schema", summary: "Every key of /etc/backup-export/config.yaml.", group: "Reference", content: d39 },
  { slug: "ref-cli", file: "REF_CLI.md", title: "CLI commands", summary: "Generated from the real parser.", group: "Reference", content: d40 },
  { slug: "ref-filesystem", file: "REF_FILESYSTEM.md", title: "Filesystem layout", summary: "Paths, owners and modes on the production server.", group: "Reference", content: d41 },
  { slug: "ref-systemd", file: "REF_SYSTEMD.md", title: "systemd units", summary: "Names, sandbox, and why one writable path.", group: "Reference", content: d42 },
  { slug: "ref-error-codes", file: "REF_ERROR_CODES.md", title: "Error codes", summary: "Generated from the error registry.", group: "Reference", content: d43 },
  { slug: "ref-security-controls", file: "REF_SECURITY_CONTROLS.md", title: "Security controls", summary: "What is enforced, where, and how it is checked.", group: "Reference", content: d44 },
  { slug: "ref-limitations", file: "REF_LIMITATIONS.md", title: "Implementation limitations", summary: "What was and was not tested.", group: "Reference", content: d45 },
  { slug: "backup-configuration", file: "BACKUP_CONFIGURATION.md", title: "Backup configuration (sources)", summary: "Sources, schedules, verification and retention.", group: "Reference", content: d46 },
  { slug: "storage-configuration", file: "STORAGE_CONFIGURATION.md", title: "Storage configuration", summary: "Lay out, protect and monitor backup storage.", group: "Reference", content: d47 },
  { slug: "security", file: "SECURITY.md", title: "Security (platform)", summary: "Threat model, secrets, access control, network boundaries.", group: "Reference", content: d48 },
  { slug: "architecture", file: "ARCHITECTURE.md", title: "Architecture", summary: "Components, durable jobs, storage, design decisions.", group: "Background", content: d49 },
  { slug: "read-only-export-threat-model", file: "security/read-only-export-threat-model.md", title: "Read-only export threat model", summary: "What a compromised Backup Center can and cannot do.", group: "Background", content: d50 },
  { slug: "read-only-export-audit", file: "security/read-only-export-audit.md", title: "Read-only export audit", summary: "What the codebase provided and what was reused.", group: "Background", content: d51 },
  { slug: "application-aware-backup-audit", file: "application-aware-backup-audit.md", title: "Application-aware backup audit", summary: "Why live Docker backups restart.", group: "Background", content: d52 },
  { slug: "infrastructure-discovery-audit", file: "infrastructure-discovery-audit.md", title: "Infrastructure discovery audit", summary: "How discovery, groups and scheduling were designed.", group: "Background", content: d53 },
];

export const groups: DocGroup[] = ["Getting Started", "Backup Providers", "Read-only Export", "Operations", "Reference", "Background"];

export function headingId(children: unknown): string {
  return String(children)
    .toLowerCase()
    .replace(/[^a-z0-9\s_-]/g, "")
    .trim()
    .replace(/\s+/g, "-");
}
