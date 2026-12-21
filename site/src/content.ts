import architecture from "../../docs/ARCHITECTURE.md?raw";
import installation from "../../docs/INSTALLATION.md?raw";
import production from "../../docs/PRODUCTION_SETUP.md?raw";
import ssh from "../../docs/SSH_SETUP.md?raw";
import postgresql from "../../docs/POSTGRESQL_SETUP.md?raw";
import storage from "../../docs/STORAGE_CONFIGURATION.md?raw";
import backup from "../../docs/BACKUP_CONFIGURATION.md?raw";
import integrity from "../../docs/INTEGRITY_VERIFICATION.md?raw";
import restore from "../../docs/RESTORE_GUIDE.md?raw";
import recovery from "../../docs/DISASTER_RECOVERY.md?raw";
import security from "../../docs/SECURITY.md?raw";
import troubleshooting from "../../docs/TROUBLESHOOTING.md?raw";
import operations from "../../docs/OPERATIONS_RUNBOOK.md?raw";
import application from "../../docs/APPLICATION_AWARE_BACKUP.md?raw";
import tutorialExport from "../../docs/TUTORIAL_READ_ONLY_EXPORT.md?raw";
import readOnlyExport from "../../docs/READ_ONLY_EXPORT.md?raw";
import exportAudit from "../../docs/security/read-only-export-audit.md?raw";
import exportThreat from "../../docs/security/read-only-export-threat-model.md?raw";
import tutorial from "../../docs/TUTORIAL_INFRASTRUCTURE_POSTGRESQL.md?raw";
import infrastructure from "../../docs/INFRASTRUCTURE_AND_POSTGRESQL.md?raw";
import infrastructureAudit from "../../docs/infrastructure-discovery-audit.md?raw";
import applicationAudit from "../../docs/application-aware-backup-audit.md?raw";

export type DocGroup = "Start" | "Configure" | "Operate" | "Understand";

export interface DocPage {
  slug: string;
  title: string;
  summary: string;
  group: DocGroup;
  content: string;
}

export const docs: DocPage[] = [
  { slug: "installation", title: "Installation", summary: "Deploy a production or demo stack from a clean Linux host.", group: "Start", content: installation },
  { slug: "production-setup", title: "Production setup", summary: "TLS, reverse proxy, hardening, and go-live checks.", group: "Start", content: production },
  { slug: "ssh-setup", title: "SSH setup", summary: "Create a least-privilege account and pin host keys.", group: "Configure", content: ssh },
  { slug: "postgresql-setup", title: "PostgreSQL setup", summary: "Prepare backup roles and choose a database access mode.", group: "Configure", content: postgresql },
  { slug: "storage-configuration", title: "Storage", summary: "Lay out, protect, and monitor backup storage.", group: "Configure", content: storage },
  { slug: "backup-configuration", title: "Backup configuration", summary: "Reference for sources, schedules, verification, and retention.", group: "Configure", content: backup },
  { slug: "application-aware-backup", title: "Application-aware backups (GitLab)", summary: "Native GitLab backups: fields, stages, retry and resume, verification, restore.", group: "Configure", content: application },
  { slug: "tutorial-infrastructure-postgresql", title: "Tutorial: protect a Compose app with PostgreSQL", summary: "Step by step: discover, create the PostgreSQL backup, verify, group, schedule, recover.", group: "Start", content: tutorial },
  { slug: "tutorial-read-only-export", title: "Tutorial: Read-only Backup Export", summary: "Step by step, with diagrams: register, install, configure, schedule, verify, import, migrate.", group: "Start", content: tutorialExport },
  { slug: "infrastructure-postgresql", title: "Infrastructure, PostgreSQL and Backup Groups", summary: "Docker discovery, coverage, PostgreSQL logical backup, groups, scheduling, verification, recovery.", group: "Configure", content: infrastructure },
  { slug: "read-only-export", title: "Read-only Backup Export", summary: "The safest connection mode: the server makes its own backups, Backup Center only downloads them over read-only SFTP.", group: "Configure", content: readOnlyExport },
  { slug: "operations-runbook", title: "Operations runbook", summary: "Daily checks, rotations, upgrades, and maintenance.", group: "Operate", content: operations },
  { slug: "integrity-verification", title: "Integrity verification", summary: "Understand every verification level and result state.", group: "Operate", content: integrity },
  { slug: "restore-guide", title: "Restore guide", summary: "Export snapshots, run restore tests, and recover data.", group: "Operate", content: restore },
  { slug: "disaster-recovery", title: "Disaster recovery", summary: "Recover when Backup Center itself is unavailable.", group: "Operate", content: recovery },
  { slug: "troubleshooting", title: "Troubleshooting", summary: "Diagnose common deployment and backup failures.", group: "Operate", content: troubleshooting },
  { slug: "architecture", title: "Architecture", summary: "Components, durable jobs, storage, and design decisions.", group: "Understand", content: architecture },
  { slug: "application-aware-backup-audit", title: "Application-aware backup audit", summary: "Why live Docker backups restart, and how the design addresses it.", group: "Understand", content: applicationAudit },
  { slug: "infrastructure-discovery-audit", title: "Infrastructure discovery audit", summary: "Why a new PostgreSQL provider, and how discovery, groups and scheduling were designed.", group: "Understand", content: infrastructureAudit },
  { slug: "read-only-export-threat-model", title: "Read-only export threat model", summary: "What a fully compromised Backup Center can and cannot do to a production server.", group: "Understand", content: exportThreat },
  { slug: "read-only-export-audit", title: "Read-only export audit", summary: "What the codebase already provided, what conflicted with the request, and what was reused.", group: "Understand", content: exportAudit },
  { slug: "security", title: "Security", summary: "Threat model, secrets, access control, and network boundaries.", group: "Understand", content: security },
];

export const groups: DocGroup[] = ["Start", "Configure", "Operate", "Understand"];

export function headingId(children: unknown): string {
  return String(children)
    .toLowerCase()
    .replace(/[^a-z0-9\s_-]/g, "")
    .trim()
    .replace(/\s+/g, "-");
}
