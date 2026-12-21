# Install the toolkit

**Where:** PRODUCTION SERVER, as an administrator with `sudo`. **What it needs:** [requirements](START_REQUIREMENTS.md). **Downtime:** none; containers are not touched.

## 1. Get a package you can trust

There is no `curl | bash`. Either build the package from a reviewed checkout, or download a published release and check its checksum.

```bash [ADMIN WORKSTATION]
git clone https://github.com/aliysefian/backup-center && cd backup-center
git checkout export-v{{toolkit_version}}
bash tools/backup-export/release.sh dist       # dist/backup-export-{{toolkit_version}}.tar.gz and .sha256
scp dist/backup-export-{{toolkit_version}}.tar.gz* you@{{prod_host}}:/tmp/
```

The build is **reproducible**: the same sources give a byte-identical file, so a second machine's checksum can be compared. Releases are published for tags named `export-v<version>` by the `release-export` workflow; if none exists for your version yet, use the build above.

```bash [PRODUCTION SERVER]
cd /tmp
sha256sum -c backup-export-{{toolkit_version}}.tar.gz.sha256        # must print: OK
tar xzf backup-export-{{toolkit_version}}.tar.gz && cd backup-export-{{toolkit_version}}
```

## 2. Install

```bash [PRODUCTION SERVER]
sudo ./install.sh --pubkey-file /tmp/backup-center.pub --from-ip {{bc_ip}}
```

Options: `--pubkey-file FILE` (Backup Center's public key for this server, from the wizard), `--from-ip ADDRESS` (pins the key to Backup Center's address, recommended), `--no-reload` (do not reload sshd; do it yourself). Run it as often as you like: it is idempotent and never overwrites `/etc/backup-export/config.yaml`.

What it does, in order: checks the OS, dependencies and the `Include` line of `sshd_config`; **creates the `backup-export` account** (own group, no password, `/usr/sbin/nologin`, no extra groups); creates the directories with the right owners and modes; installs the toolkit root-owned; writes the example configuration only if none exists; installs the key as `restrict,from="…"`; validates `sshd -t` **before** reloading and restores the previous state if it fails; and prints `doctor`.

What it never does: schedule or start anything, stop or recreate containers, change administrator SSH access, or disable password logins for other users.

## 3. The account

You do **not** create the account yourself. It has no sudo, is not in the Docker group, has no shell, and is used only for restricted, read-only SFTP. The root-owned toolkit makes the backups; Backup Center only downloads.

```bash [PRODUCTION SERVER]
id backup-export
getent passwd backup-export
groups backup-export
sudo backup-export doctor
```

Expected: one group (its own), shell `/usr/sbin/nologin`, and no `[FAIL]`. A failure line names the fix; see [the account has a shell or privileged groups](TROUBLESHOOTING_EXPORT.md#privileged_account).

## 4. Uninstall

```bash [PRODUCTION SERVER]
sudo ./uninstall.sh                 # revokes the key first, removes units and the sshd drop-in; KEEPS exports and configuration
sudo ./uninstall.sh --purge-user    # also removes the account
sudo ./uninstall.sh --purge-data    # asks you to type DELETE, then removes exports and configuration
```

Next: [configure sources](RO_CONFIGURE_SOURCES.md).
