"""Shared pytest fixtures isolating every test from host environment and caches."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from baton import istatistik, katalog

_CLEARED_ENV_VARS: tuple[str, ...] = (
    "AJAN_DIL",
    "AJAN_MODEL",
    "AJAN_AGY",
    "AJAN_CLAUDE",
    "AJAN_DIZIN",
    "AJAN_AYAR",
    "AJAN_KOPRU",
    "AJAN_SUNUCU",
    "AJAN_CANLI_GIRDI",
    "AJAN_EK_KURAL",
    "AJAN_KOTA_KONTROL",
    "AJAN_KOTA_UYARI",
    "BATON_DEPTH",
    "BATON_MAX_DEPTH",
    "BATON_CANLI_KOORDINATOR",
    "BATON_PROJE",
)


def _reset_caches() -> None:
    katalog._CATALOG_MEMO.clear()
    if hasattr(istatistik, "_CLAUDE_AGENTS_CACHE"):
        istatistik._CLAUDE_AGENTS_CACHE = None


@pytest.fixture(autouse=True)
def _isolate_host_env_and_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """Isolate every test from host AJAN_*/BATON_* env vars and module caches."""
    for name in _CLEARED_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AJAN_KOTA_KAPALI", "1")
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")
    _reset_caches()
    try:
        yield
    finally:
        _reset_caches()
