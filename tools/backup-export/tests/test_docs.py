"""The documentation is checked against the implementation: commands exist, YAML examples validate, unit names come from configured ids, every command block says where it runs,
every error code has a troubleshooting section, internal links resolve, and the generated references are current. No documentation example is assumed to work: it is run through the real parser."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import re
import shlex
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT.parents[1] / "docs"
sys.path.insert(0, str(ROOT))
from bexport import VERSION, config, errors  # noqa: E402

CONTEXTS = {"PRODUCTION SERVER", "BACKUP CENTER SERVER", "BACKUP CENTER UI", "ADMIN WORKSTATION", "INSIDE CONTAINER"}
# the task-oriented set that must follow the labelling and naming rules
GUIDES = ["TUTORIAL_GITLAB_READ_ONLY.md", "TUTORIAL_POSTGRESQL_READ_ONLY.md", "PROVIDER_STANDALONE_POSTGRESQL.md", "PROVIDER_MULTIPLE_APPS.md", "RO_INSTALL_TOOLKIT.md", "RO_CONFIGURE_SOURCES.md",
          "RO_SSH_SFTP.md", "RO_SCHEDULING.md", "RO_IMPORT.md", "RO_VERIFY_RESTORE.md", "RO_UPGRADE.md", "RO_MIGRATE.md", "OPS_MONITORING.md", "OPS_STORAGE_RETENTION.md", "OPS_FAILED_BACKUP_RECOVERY.md",
          "OPS_DIAGNOSTICS.md", "OPS_INCIDENT_RESPONSE.md", "TROUBLESHOOTING_EXPORT.md", "REF_SYSTEMD.md", "REF_FILESYSTEM.md", "START_QUICK_START.md"]
TUTORIALS = ["TUTORIAL_GITLAB_READ_ONLY.md", "TUTORIAL_POSTGRESQL_READ_ONLY.md", "PROVIDER_STANDALONE_POSTGRESQL.md", "PROVIDER_MULTIPLE_APPS.md", "RO_INSTALL_TOOLKIT.md", "RO_CONFIGURE_SOURCES.md",
             "RO_SSH_SFTP.md", "RO_SCHEDULING.md", "RO_UPGRADE.md", "OPS_FAILED_BACKUP_RECOVERY.md", "OPS_STORAGE_RETENTION.md"]
FENCE = re.compile(r"^```(\S*)[ \t]*(.*)$")


def blocks(text: str):
    """(language, info, body) of every fenced block."""
    out, cur, lang, info = [], None, "", ""
    for ln in text.splitlines():
        m = FENCE.match(ln)
        if cur is None and m and ln.startswith("```") and (m.group(1) or ln.strip() == "```" or True):
            if ln.strip() == "```":
                cur, lang, info = [], "", ""
            else:
                cur, lang, info = [], m.group(1), m.group(2)
        elif cur is not None and ln.strip() == "```":
            out.append((lang, info, "\n".join(cur)))
            cur = None
        elif cur is not None:
            cur.append(ln)
    return out


def placeholders(provider: str) -> dict[str, str]:
    d = json.loads((DOCS / "_placeholders.json").read_text())
    v = {**d["shared"], **d.get(provider, {})}
    v["unit_service"] = f"backup-export-{v.get('source_id', '')}.service"
    v["unit_timer"] = f"backup-export-{v.get('source_id', '')}.timer"
    return v


def provider_of(text: str) -> str:
    m = re.match(r"<!-- provider: (\w+) -->", text)
    return m.group(1) if m else "gitlab"


def substitute(text: str, vals: dict[str, str]) -> str:
    return re.sub(r"\{\{([a-z_]+)\}\}", lambda m: vals.get(m.group(1), m.group(0)), text)


def heading_id(h: str) -> str:
    return re.sub(r"\s+", "-", re.sub(r"[^a-z0-9\s_-]", "", h.lower()).strip())


def load_cli():
    loader = importlib.machinery.SourceFileLoader("bec_docs", str(ROOT / "backup-export"))
    spec = importlib.util.spec_from_loader("bec_docs", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------------------------------------ generated references
def test_generated_references_are_current():
    sys.path.insert(0, str(ROOT))
    import gen_reference

    for name, fn in gen_reference.FILES.items():
        assert (DOCS / name).read_text() == fn(), f"{name} is stale: run `python3 tools/backup-export/gen_reference.py`"


def test_every_error_code_has_a_troubleshooting_section_and_a_row_in_the_reference():
    ts = (DOCS / "TROUBLESHOOTING_EXPORT.md").read_text()
    ids = {heading_id(m.group(1)) for m in re.finditer(r"^###\s+(.+)$", ts, re.MULTILINE)}
    ref = (DOCS / "REF_ERROR_CODES.md").read_text()
    for code in errors.CODES:
        assert code in ids, f"no troubleshooting section for {code}"
        assert f"`{code}`" in ref
    for must in ("disabled", "unknown_source", "config_invalid", "compose_project_not_found", "container_not_running", "publish_permission", "key_rejected", "hostkey_mismatch", "sftp_unreachable", "timer_unit_missing",
                 "service_failed", "publish_cross_mount", "low_disk", "busy", "checksum_mismatch", "no_exports_discovered", "import_lagging", "gitlab_version_mismatch"):
        assert must in ids, must
    for sec in re.finditer(r"^### ([a-z_]+)\n(.*?)(?=^### |\Z)", ts, re.MULTILINE | re.DOTALL):
        body = sec.group(2)
        for label in ("**You see:**", "**Meaning:**", "**Likely causes:**", "**Diagnose**", "**Safe fix:**", "**Success looks like:**", "**Retry needed:**", "Existing backup data affected"):
            assert label in body, f"{sec.group(1)} lacks {label}"


def test_the_cli_prints_a_link_that_resolves_to_a_section():
    for code in errors.CODES:
        assert errors.docs_url(code).endswith(f"troubleshooting-export?section={code}")


# ------------------------------------------------------------------------------------------------ commands exist
CMD = re.compile(r"^\s*(?:sudo\s+)?backup-export\b(.*)$")


def commands_in(text: str):
    for lang, info, body in blocks(text):
        if lang not in ("bash", "sh"):
            continue
        for ln in body.splitlines():
            ln = ln.split("   #")[0].rstrip()
            m = CMD.match(ln)
            if m:
                yield ln.strip(), m.group(1)


@pytest.mark.parametrize("doc", sorted(p.name for p in DOCS.glob("*.md") if "backup-export" in p.read_text()))
def test_every_backup_export_command_in_the_docs_is_a_real_command_with_real_flags(doc):
    text = (DOCS / doc).read_text()
    parser = load_cli().build_parser()
    vals = placeholders(provider_of(text))
    for full, rest in commands_in(substitute(text, vals)):
        rest = rest.split("&&")[0].split("|")[0].split(";")[0].strip()
        if not rest or "<" in rest.split()[0] or rest.startswith("--") and rest.split()[0] in ("--version",):
            continue
        toks = [t for t in shlex.split(rest, posix=True)]
        toks = [t.replace("<source-id>", "x").replace("<id>", "x") for t in toks]
        try:
            parser.parse_args(toks)
        except SystemExit as e:  # argparse already printed why
            assert e.code == 0, f"{doc}: `{full}` is not accepted by the real CLI"


# ------------------------------------------------------------------------------------------------ YAML validates
@pytest.mark.parametrize("doc", sorted(p.name for p in DOCS.glob("*.md")))
def test_every_toolkit_configuration_example_is_valid(doc):
    text = (DOCS / doc).read_text()
    vals = placeholders(provider_of(text))
    for lang, info, body in blocks(substitute(text, vals)):
        if lang != "yaml" or "version: 1" not in body or "server_id" not in body:
            continue
        cfg = config.parse(yaml.safe_load(body))
        assert cfg.source_ids(), f"{doc}: the example defines no source"
        if doc == "TUTORIAL_GITLAB_READ_ONLY.md":
            assert cfg.gitlab[0].enabled is True and cfg.gitlab[0].id == vals["source_id"]


# ------------------------------------------------------------------------------------------------ context labels and names
@pytest.mark.parametrize("doc", GUIDES)
def test_every_command_block_says_where_it_runs(doc):
    for lang, info, body in blocks((DOCS / doc).read_text()):
        if lang in ("bash", "sh", "yaml") and ("backup-export" in body or "docker" in body or "systemctl" in body or "sudo" in body or lang == "yaml"):
            m = re.match(r"^\[([A-Z ]+)(?::.*)?\]", info.strip())
            assert m and m.group(1) in CONTEXTS, f"{doc}: a {lang} block has no execution-context label: {body[:60]!r}"


@pytest.mark.parametrize("doc", TUTORIALS)
def test_unit_names_come_from_configured_ids_never_from_thin_air(doc):
    text = (DOCS / doc).read_text()
    own_ids = set(re.findall(r"\bid:\s*([a-z0-9][a-z0-9_-]*)", text)) | set(re.findall(r"\{id:\s*([a-z0-9][a-z0-9_-]*)", text))
    for lang, info, body in blocks(text):
        for name in re.findall(r"backup-export-([a-z0-9][a-z0-9-]*)\.(?:service|timer)", body):
            assert name in {"retention", "status"} or name in own_ids, f"{doc}: unit backup-export-{name} is not derived from an id declared in the same document"


def test_example_names_of_a_real_deployment_are_not_hardcoded_into_unrelated_steps():
    for doc in ("TUTORIAL_GITLAB_READ_ONLY.md", "TUTORIAL_POSTGRESQL_READ_ONLY.md", "RO_SCHEDULING.md", "RO_CONFIGURE_SOURCES.md", "RO_UPGRADE.md", "OPS_FAILED_BACKUP_RECOVERY.md"):
        t = (DOCS / doc).read_text()
        for bad in ("gitlab-ro", "gitlab-main", "shop-db", "gitlab-prod"):
            assert bad not in t, f"{doc} hardcodes {bad!r}: use the placeholders"


def test_the_placeholder_defaults_match_the_toolkit_version_and_are_valid_ids():
    d = json.loads((DOCS / "_placeholders.json").read_text())
    assert d["shared"]["toolkit_version"] == VERSION
    for k in ("gitlab", "postgresql", "files"):
        assert config.ID_RE.match(d[k]["source_id"]) and config.NAME_RE.match(d[k].get("compose_project", "x"))
    assert config.ID_RE.match(d["shared"]["server_id"])


# ------------------------------------------------------------------------------------------------ links
def all_docs() -> dict[str, Path]:
    out = {p.name: p for p in DOCS.glob("*.md")}
    out.update({p.name: p for p in (DOCS / "security").glob("*.md")})
    return out


@pytest.mark.parametrize("doc", GUIDES + ["TUTORIAL_READ_ONLY_EXPORT.md", "START_WHAT_IS.md", "START_CHOOSE_ARCHITECTURE.md", "START_REQUIREMENTS.md", "START_PRODUCTION_CHECKLIST.md", "REF_CONFIG_SCHEMA.md", "REF_SECURITY_CONTROLS.md",
                                "REF_LIMITATIONS.md", "REF_CLI.md", "REF_ERROR_CODES.md"])
def test_internal_links_and_anchors_resolve(doc):
    files = all_docs()
    text = (DOCS / doc).read_text()
    own_anchors = {heading_id(m.group(1)) for m in re.finditer(r"^#{1,6}\s+(.+)$", text, re.MULTILINE)}
    for lang, info, body in blocks(text):
        text = text.replace(body, "")  # links inside code are not links
    for m in re.finditer(r"\]\(([^)\s]+)\)", text):
        href = m.group(1)
        if href.startswith(("http", "mailto:")):
            continue
        if href.startswith("#"):
            assert href[1:] in own_anchors, f"{doc}: anchor {href} does not exist"
            continue
        fname, _, anchor = href.partition("#")
        base = fname.split("/")[-1]
        assert base in files, f"{doc}: link to {fname} does not exist"
        if anchor:
            target = files[base].read_text()
            anchors = {heading_id(h.group(1)) for h in re.finditer(r"^#{1,6}\s+(.+)$", target, re.MULTILINE)}
            assert anchor in anchors, f"{doc}: {fname}#{anchor} does not exist"


# ------------------------------------------------------------------------------------------------ schema coverage and site registration
def test_the_schema_reference_documents_every_configuration_key():
    src = (ROOT / "bexport" / "config.py").read_text()
    keys = set()
    for m in re.finditer(r"_only\([a-z]+, \{([^}]*)\}", src):
        keys |= set(re.findall(r'"([a-z_]+)"', m.group(1)))
    ref = (DOCS / "REF_CONFIG_SCHEMA.md").read_text()
    missing = sorted(k for k in keys if f"`{k}`" not in ref)
    assert not missing, f"keys of the schema not documented in REF_CONFIG_SCHEMA.md: {missing}"


def test_every_new_guide_is_registered_on_the_site_and_the_slug_matches_the_file_name():
    content = (ROOT.parents[1] / "site" / "src" / "content.ts").read_text()
    for name in GUIDES + ["TUTORIAL_READ_ONLY_EXPORT.md", "START_WHAT_IS.md", "START_CHOOSE_ARCHITECTURE.md", "START_REQUIREMENTS.md", "START_PRODUCTION_CHECKLIST.md", "REF_CONFIG_SCHEMA.md", "REF_SECURITY_CONTROLS.md", "REF_LIMITATIONS.md", "REF_CLI.md", "REF_ERROR_CODES.md"]:
        slug = name[:-3].lower().replace("_", "-")
        assert f'slug: "{slug}"' in content, f"{name} is not registered on the site as {slug}"
        assert f"/{name}?raw" in content


def test_the_docs_do_not_ask_for_secrets_in_places_that_are_stored_in_the_browser():
    guide = (ROOT.parents[1] / "site" / "src" / "guideModel.ts").read_text()
    assert "password" not in guide.lower().replace("passwords", "") or "never" in guide.lower()


def test_every_page_a_guide_links_to_is_registered_on_the_site():
    content = (ROOT.parents[1] / "site" / "src" / "content.ts").read_text()
    slugs = set(re.findall(r'slug: "([a-z0-9-]+)"', content))
    for doc in GUIDES + ["TUTORIAL_READ_ONLY_EXPORT.md", "START_WHAT_IS.md", "START_CHOOSE_ARCHITECTURE.md", "START_REQUIREMENTS.md", "START_PRODUCTION_CHECKLIST.md", "REF_CONFIG_SCHEMA.md", "REF_SECURITY_CONTROLS.md", "REF_LIMITATIONS.md", "REF_CLI.md", "REF_ERROR_CODES.md"]:
        text = (DOCS / doc).read_text()
        for lang, info, body in blocks(text):
            text = text.replace(body, "")
        for m in re.finditer(r"\]\(([A-Za-z0-9_./-]+\.md)(?:#[^)]*)?\)", text):
            slug = m.group(1).split("/")[-1][:-3].lower().replace("_", "-")
            assert slug in slugs, f"{doc} links to {m.group(1)} but the site has no page {slug}"


def test_every_markdown_page_of_the_docs_folder_is_on_the_site_or_deliberately_not():
    content = (ROOT.parents[1] / "site" / "src" / "content.ts").read_text()
    not_published = {"RELEASING.md", "phase-1-implementation-audit.md", "phase-1-implementation-report.md"}
    for p in list(DOCS.glob("*.md")) + list((DOCS / "security").glob("*.md")):
        if p.name in not_published:
            continue
        rel = p.relative_to(DOCS).as_posix()
        assert f'/docs/{rel}?raw' in content, f"{rel} is not registered on the documentation site"
