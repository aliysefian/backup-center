from __future__ import annotations

from collections.abc import Callable

from .base import ApplicationBackupProvider

_PROVIDERS: dict[str, Callable[[], ApplicationBackupProvider]] = {}


def register(key: str, factory: Callable[[], ApplicationBackupProvider]) -> None:
    if key in _PROVIDERS:
        raise ValueError(f"application provider {key!r} already registered")
    _PROVIDERS[key] = factory


def get_provider(key: str) -> ApplicationBackupProvider:
    _load_builtin()
    try:
        return _PROVIDERS[key]()
    except KeyError:
        raise LookupError(f"unknown application provider {key!r}") from None


def provider_keys() -> list[str]:
    _load_builtin()
    return sorted(_PROVIDERS)


def _load_builtin() -> None:
    if "gitlab" not in _PROVIDERS:
        from .gitlab.provider import GitLabProvider

        register("gitlab", GitLabProvider)
    if "postgresql_logical" not in _PROVIDERS:
        from .postgresql.provider import PostgresLogicalProvider

        register("postgresql_logical", PostgresLogicalProvider)
    if "compose_config" not in _PROVIDERS:
        from .compose.provider import ComposeConfigProvider

        register("compose_config", ComposeConfigProvider)
    if "export_import" not in _PROVIDERS:
        from ..export.provider import ExportImportProvider

        register("export_import", ExportImportProvider)
