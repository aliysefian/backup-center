#!/usr/bin/env python3
"""Generates docs/REF_CLI.md and docs/REF_ERROR_CODES.md from the real CLI parser and the error registry, so the reference can never describe a command
or a code that does not exist. `python3 tools/backup-export/gen_reference.py` rewrites them; the test suite fails when they are stale."""

from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from bexport import VERSION, errors  # noqa: E402

DOCS = ROOT.parents[1] / "docs"
EXIT = {"validate-config": "0 valid; 2 invalid configuration", "run": "0 published; 1 failed or refused; 75 transient (busy, timeout), safe to retry", "preflight": "0 no FAIL; 1 at least one FAIL",
        "probe-publish": "0 publication works here; 3 it does not (the error code is printed)", "retention": "0", "status": "0", "list": "0", "schedule": "0", "doctor": "0 no FAIL; 1 at least one FAIL", "render-systemd": "0"}  # fmt: skip
WHEN = {
    "validate-config": "After every edit of the configuration. Lists every source with its enabled state, so a disabled source is visible before anything runs.",
    "run": "To make an export now, by hand. Prefer `systemctl start --no-block backup-export-<source-id>.service` when you want the real systemd sandbox (what the timer will use).",
    "preflight": "Before the first run and after any change to units or mounts. Fails fast on what would fail at the END of a long backup, including publication inside the systemd sandbox.",
    "probe-publish": "Internal: the sandbox test calls it inside a transient unit. Safe to run by hand.",
    "retention": "Daily from its timer. `--dry-run` shows what would be deleted.",
    "status": "From its 15-minute timer; publishes the sanitized status documents Backup Center reads.",
    "list": "To see which exports are published.",
    "schedule": "To see the exact unit and timer names of every configured source and their state.",
    "doctor": "After installation, after an upgrade, and whenever something looks wrong. Grouped by area; `--source` narrows the source-specific checks.",
    "render-systemd": "After every change of the configuration that adds, removes or re-schedules a source. Prints the exact commands to enable the generated timers.",
}


def load_cli():
    loader = importlib.machinery.SourceFileLoader("bec", str(ROOT / "backup-export"))
    spec = importlib.util.spec_from_loader("bec", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def cli_reference() -> str:
    ap = load_cli().build_parser()
    out = [f"# CLI reference: `backup-export`\n", "> Generated from the real command-line parser of toolkit " + VERSION + " (`python3 tools/backup-export/gen_reference.py`). Every command below exists; nothing is described that the program does not accept.\n",
           "All commands run on the **PRODUCTION SERVER**, as root (`sudo`). The configuration file defaults to `/etc/backup-export/config.yaml` (override with `--config` or `BACKUP_EXPORT_CONFIG`).\n",
           f"```text\n{ap.format_help().strip()}\n```\n"]
    sub = next(a for a in ap._actions if isinstance(a, argparse._SubParsersAction))
    for name, p in sub.choices.items():
        out.append(f"## backup-export {name}\n")
        out.append(f"{WHEN[name]}\n")
        out.append(f"```text\n{p.format_help().strip()}\n```\n")
        out.append(f"Exit status: {EXIT[name]}.\n")
    return "\n".join(out)


def codes_reference() -> str:
    out = ["# Error codes\n", "> Generated from `bexport/errors.py`. The code is what appears in the journal, in `backup-export` output, and (as a sanitized category) in the status the server publishes to Backup Center. Each links to its section of the [troubleshooting center](TROUBLESHOOTING_EXPORT.md).\n",
           "| Code | Area | Meaning | Retry without changing anything |", "|---|---|---|---|"]
    for code, (area, meaning, retry) in errors.CODES.items():
        out.append(f"| [`{code}`](TROUBLESHOOTING_EXPORT.md#{code}) | {area} | {meaning} | {'yes' if retry else 'no: fix the cause first'} |")
    return "\n".join(out) + "\n"


def cli_json() -> str:
    import json

    ap = load_cli().build_parser()
    sub = next(a for a in ap._actions if isinstance(a, argparse._SubParsersAction))
    out = {}
    for name, p in sub.choices.items():
        flags = sorted({o for a in p._actions for o in a.option_strings if o.startswith("--") and o != "--help"})
        choices = {o: list(a.choices) for a in p._actions if a.choices for o in a.option_strings if o.startswith("--")}
        out[name] = {"flags": flags, "choices": choices}
    return json.dumps({"version": VERSION, "commands": out}, indent=1, sort_keys=True) + "\n"


FILES = {"REF_CLI.md": cli_reference, "REF_ERROR_CODES.md": codes_reference, "_cli.json": cli_json}

if __name__ == "__main__":
    for name, fn in FILES.items():
        (DOCS / name).write_text(fn())
        print("wrote", DOCS / name)
