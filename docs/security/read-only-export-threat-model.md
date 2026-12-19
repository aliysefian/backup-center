# Read-only Backup Export: threat model

## Assets
1. Production data and availability (databases, containers, files).
2. Production credentials (database passwords, Docker access, administrator SSH).
3. Backup artifacts (confidential: they contain the data).
4. The integrity of the backup catalog in Backup Center.

## Assumption
Backup Center can be **fully compromised**: its SSH private keys, administrator accounts, database and worker. The production server
must stay safe under that assumption. The only controls that count are the ones **enforced on the production server**.

```mermaid
flowchart LR
  subgraph PROD[Production server: trust boundary]
    direction TB
    T[systemd timers] --> P[Backup producer: root-owned scripts]
    P --> S[(private staging 0700, root)]
    S -->|validate, checksum, atomic rename| E[(exports/ read-only for backup-export)]
    CR[(credentials 0700 root)] --> P
    SSHD[sshd: ChrootDirectory, internal-sftp -R] --> E
  end
  subgraph CENTRAL[Backup Center: untrusted for production]
    BC[worker with export key]
  end
  BC -->|SFTP only, key pinned, host key pinned| SSHD
  BC -. no shell, no docker, no write .-x P
```

## Attacker capabilities
Holds the export private key and can reach the SSH port (or spoof it if the host key were not pinned).

## What must fail (enforced twice: sshd and filesystem)
| Attack | Control on the server |
|---|---|
| Run a command | `ForceCommand internal-sftp -R`; `PermitTTY no`; shell is `/usr/sbin/nologin`; key has `restrict` |
| Docker or sudo | account is in no group; no sudoers entry; Docker socket unreachable from the chroot |
| Read credentials / staging | chroot contains only `exports/`; credentials and staging are outside it and `0700 root` |
| Escape the chroot | `ChrootDirectory` owned by root, not writable by group or other, whole path root-owned |
| Upload, delete, rename, mkdir, chmod, symlink | SFTP server started with `-R`; and the export tree is owned by root, mode 0755/0644, the export user has no write permission |
| Tunnels, agent, X11 | `DisableForwarding yes`, `AllowTcpForwarding no`, `PermitTunnel no`, `restrict` |
| Edit timers, scripts, config, authorized keys | all root-owned, outside the chroot; `AuthorizedKeysFile /etc/ssh/authorized_keys/%u` is root-owned |
| Trigger a backup | nothing listens; schedules are systemd timers; no inbound channel |
| Change retention | policy is in `/etc/backup-export/config.yaml`, root-owned; deletion is local and never driven by a central acknowledgement |
| Impersonate the server | strict host key checking with an administrator-approved key; a mismatch is a security event and is never retried |

## Local users on the production host
The published tree is `root:backup-export`, directories 0750 and files 0640: other local users, services and containers cannot read it (`backup-export doctor` fails if "other" has any access). The **producer** (root) and anyone with Docker access can of course read it; encryption (age) is the control for that.

## What an attacker can still do (residual risk, stated plainly)
* **Download every published artifact.** Read-only protects integrity, not confidentiality. Mitigation: optional source-side `age` encryption with a recovery key kept off Backup Center.
* Delete or alter the *central* copies if the central storage allows it. Read-only SFTP does not protect central storage: use the existing immutable/offsite repositories.
* Consume bandwidth and SFTP sessions (mitigate with `MaxSessions`, `MaxStartups`, network limits).
* Withhold or stop importing; production keeps generating and retaining, so the loss is bounded by local retention.
* Feed Backup Center hostile **manifests and file names** if the producer itself is compromised: manifests are untrusted input, validated and bounded on import. A compromised *producer* is out of scope: it already has Docker access.
* A checksum proves integrity of a transfer, not authenticity of the producer.

## Producer-side risks
The producer runs as root (or a user with Docker access) and Docker access is root-equivalent. It accepts no input from Backup Center; its configuration is local and root-owned. Database credentials never leave the host.

## Out of scope
A compromised production host; theft of the recovery key; physical access; a malicious administrator on the production server.

## Compromise scenario

```mermaid
sequenceDiagram
  actor A as Attacker with export key
  participant S as sshd (chroot, sftp -R)
  participant F as exports/ (root-owned)
  A->>S: ssh -t host /bin/sh
  S-->>A: refused (forced command)
  A->>S: sftp, put / rm / rename / mkdir / chmod / ln -s
  S-->>A: permission denied (read-only server and filesystem)
  A->>S: sftp, cd .. / get /etc/passwd
  S-->>A: confined to the chroot
  A->>S: ssh -L / -D / agent
  S-->>A: forwarding disabled
  A->>S: sftp get exports/postgresql/...
  S->>F: read
  F-->>A: data (RESIDUAL RISK: confidentiality)
```
