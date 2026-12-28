"""Tests for v0.13.1 self-update module (baton/guncelleme.py) and doktor maintenance upgrades."""

from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.request

import pytest

import baton
from baton import doktor, guncelleme, katalog, ortam
import baton_kopru


class _FakeHTTPResponse:
    """Minimal context-manager response for mocking urllib.request.urlopen."""

    def __init__(self, payload: bytes | str) -> None:
        self._buf = (
            payload.encode("utf-8") if isinstance(payload, str) else payload
        )

    def read(self) -> bytes:
        return self._buf

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _make_fake_agy_script(bin_dir: Any) -> str:
    """Create a cross-platform .py fake agy executable for doktor tests."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "fake_agy_v0131.py"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


# ---------------------------------------------------------------------------
# 1. Version parsing and comparison (guncelleme.py)
# ---------------------------------------------------------------------------


def test_parse_version_prerelease_and_is_newer_version() -> None:
    assert guncelleme.parse_version("v0.13.1") == (0, 13, 1)
    assert guncelleme.parse_version("V0.13.1") == (0, 13, 1)
    assert guncelleme.parse_version("0.13.1") == (0, 13, 1)
    assert guncelleme.parse_version("  1.2.3  ") == (1, 2, 3)
    assert guncelleme.parse_version("1.2") == (1, 2)
    assert guncelleme.parse_version("v0.13.1-rc1") == (0, 13, 1)
    assert guncelleme.parse_version("0.13.1-beta.2+build.99") == (0, 13, 1)
    assert guncelleme.parse_version("0.13.1+build.7") == (0, 13, 1)

    for bad in ("", "   ", "v", "abc", "0.13.x", "1..2", "v0.13.1-", "0.13.1+"):
        assert guncelleme.parse_version(bad) is None
        assert guncelleme.is_prerelease(bad) is False

    assert guncelleme.is_prerelease("v0.13.1-rc1") is True
    assert guncelleme.is_prerelease("0.13.1-alpha.1+meta") is True
    assert guncelleme.is_prerelease("0.13.1+build") is False
    assert guncelleme.is_prerelease("v0.13.1") is False

    # Standard stable comparisons
    assert guncelleme.is_newer_version("v0.14.0", "0.13.1") is True
    assert guncelleme.is_newer_version("1.0.0", "0.99.99") is True
    assert guncelleme.is_newer_version("0.13.2", "v0.13.1") is True
    assert guncelleme.is_newer_version("1.2.1", "1.2") is True
    assert guncelleme.is_newer_version("1.2.0", "1.2") is False
    assert guncelleme.is_newer_version("0.13.1", "v0.13.1") is False
    assert guncelleme.is_newer_version("0.13.0", "0.13.1") is False

    # Prerelease rules
    assert guncelleme.is_newer_version("0.14.0-rc1", "0.13.1") is False
    assert guncelleme.is_newer_version("0.13.1", "0.13.1-rc1") is True
    assert guncelleme.is_newer_version("0.14.0", "0.13.1-rc1") is True
    assert guncelleme.is_newer_version("0.13.1-rc2", "0.13.1-rc1") is True
    assert guncelleme.is_newer_version("0.13.1-rc10", "0.13.1-rc2") is True
    assert guncelleme.is_newer_version("0.13.1-rc1", "0.13.1-rc2") is False
    assert guncelleme.is_newer_version("0.13.1-rc1", "0.13.1-rc1") is False
    assert guncelleme.is_newer_version("0.14.0-rc1", "0.13.1-rc1") is False

    # Malformed inputs never claim an update
    assert guncelleme.is_newer_version("not-a-ver", "0.13.1") is False
    assert guncelleme.is_newer_version("0.14.0", "not-a-ver") is False


def test_env_opt_out_and_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AJAN_GUNCELLEME_KAPALI", raising=False)
    monkeypatch.delenv("BATON_NO_UPDATE_CHECK", raising=False)
    monkeypatch.delenv("AJAN_GUNCELLEME_ZORLA", raising=False)
    monkeypatch.delenv("CI", raising=False)

    # PYTEST_CURRENT_TEST is set by pytest -> disabled by default
    assert guncelleme.is_update_check_disabled() is True

    # AJAN_GUNCELLEME_ZORLA=1 overrides PYTEST_CURRENT_TEST and CI
    monkeypatch.setenv("AJAN_GUNCELLEME_ZORLA", "1")
    monkeypatch.setenv("CI", "true")
    assert guncelleme.is_update_check_disabled() is False

    # Explicit opt-outs win even with AJAN_GUNCELLEME_ZORLA=1
    monkeypatch.setenv("AJAN_GUNCELLEME_KAPALI", "evet")
    assert guncelleme.is_update_check_disabled() is True
    monkeypatch.delenv("AJAN_GUNCELLEME_KAPALI")
    monkeypatch.setenv("BATON_NO_UPDATE_CHECK", "1")
    assert guncelleme.is_update_check_disabled() is True
    monkeypatch.delenv("BATON_NO_UPDATE_CHECK")

    # CI disables when not forced
    monkeypatch.delenv("AJAN_GUNCELLEME_ZORLA")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("CI", "1")
    assert guncelleme.is_update_check_disabled() is True
    monkeypatch.delenv("CI")
    assert guncelleme.is_update_check_disabled() is False

    # TTL parsing with fallback
    monkeypatch.delenv("AJAN_GUNCELLEME_TTL", raising=False)
    assert guncelleme.get_update_ttl() == float(guncelleme.DEFAULT_UPDATE_TTL)
    monkeypatch.setenv("AJAN_GUNCELLEME_TTL", "120.5")
    assert guncelleme.get_update_ttl() == 120.5
    for bad_ttl in ("0", "-5", "abc", "nan", "inf"):
        monkeypatch.setenv("AJAN_GUNCELLEME_TTL", bad_ttl)
        assert guncelleme.get_update_ttl() == float(guncelleme.DEFAULT_UPDATE_TTL)


# ---------------------------------------------------------------------------
# 2. Caching, GitHub fetch, offline fallback, opt-out (guncelleme.py)
# ---------------------------------------------------------------------------


def test_check_for_update_cache_hit_stale_refresh_offline_and_opt_out(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setenv("AJAN_GUNCELLEME_ZORLA", "1")
    monkeypatch.delenv("AJAN_GUNCELLEME_KAPALI", raising=False)
    monkeypatch.delenv("BATON_NO_UPDATE_CHECK", raising=False)

    # 1. Fresh cache hit -> ZERO network calls
    now = time.time()
    guncelleme.write_update_cache(
        str(state_dir),
        {
            "latest_version": "0.15.0",
            "tag": "v0.15.0",
            "url": "https://github.com/HSGunes/gemini-baton-for-claude-code/releases/tag/v0.15.0",
            "checked_at": now - 60,
        },
    )

    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Network must not be called on fresh cache hit")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    hit = guncelleme.check_for_update(str(state_dir), current_version="0.13.1")
    assert hit["cached"] is True
    assert hit["disabled"] is False
    assert hit["latest_version"] == "0.15.0"
    assert hit["update_available"] is True
    assert hit["error"] is None

    # 2. Stale cache -> triggers mocked urlopen, writes refreshed cache preserving notified_at
    guncelleme.write_update_cache(
        str(state_dir),
        {
            "latest_version": "0.14.0",
            "tag": "v0.14.0",
            "url": guncelleme.RELEASES_PAGE_URL,
            "checked_at": now - (guncelleme.DEFAULT_UPDATE_TTL + 500),
            "notified_at": now - 100,
        },
    )
    seen_reqs: list[urllib.request.Request] = []

    def _mock_urlopen_ok(req: urllib.request.Request, timeout: float = 0.0) -> _FakeHTTPResponse:
        seen_reqs.append(req)
        assert timeout > 0
        return _FakeHTTPResponse(
            json.dumps(
                {
                    "tag_name": "v0.16.0",
                    "html_url": "https://github.com/HSGunes/gemini-baton-for-claude-code/releases/tag/v0.16.0",
                    "published_at": "2026-12-28T10:00:00Z",
                    "prerelease": False,
                    "draft": False,
                }
            )
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen_ok)
    refreshed = guncelleme.check_for_update(
        str(state_dir), current_version="0.13.1"
    )
    assert len(seen_reqs) == 1
    headers_lower = {k.lower(): v for k, v in seen_reqs[0].header_items()}
    assert headers_lower["accept"] == "application/vnd.github+json"
    assert headers_lower["user-agent"].startswith("baton-relay/")
    assert refreshed["cached"] is False
    assert refreshed["latest_version"] == "0.16.0"
    assert refreshed["update_available"] is True
    assert refreshed["error"] is None
    saved = guncelleme.read_update_cache(str(state_dir))
    assert saved is not None
    assert saved["latest_version"] == "0.16.0"
    assert saved["notified_at"] == pytest.approx(now - 100)

    # 3. Draft release is ignored by fetch_latest_release
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=0.0: _FakeHTTPResponse(
            json.dumps({"tag_name": "v9.9.9", "draft": True, "prerelease": False})
        ),
    )
    assert guncelleme.fetch_latest_release() is None

    # 4. Offline / HTTP error preserves prior latest_version and stamps fresh checked_at
    stale_ts = time.time() - (guncelleme.DEFAULT_UPDATE_TTL + 1000)
    guncelleme.write_update_cache(
        str(state_dir),
        {
            "latest_version": "0.16.0",
            "tag": "v0.16.0",
            "url": "https://github.com/HSGunes/gemini-baton-for-claude-code/releases/tag/v0.16.0",
            "checked_at": stale_ts,
        },
    )

    def _mock_offline(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", _mock_offline)
    before_fail = time.time()
    offline_res = guncelleme.check_for_update(
        str(state_dir), current_version="0.13.1"
    )
    assert offline_res["error"] == "fetch_failed"
    assert offline_res["latest_version"] == "0.16.0"
    assert offline_res["update_available"] is True
    assert offline_res["checked_at"] >= before_fail

    # Subsequent check within TTL hits stamped cache with 0 network calls!
    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    after_offline = guncelleme.check_for_update(
        str(state_dir), current_version="0.13.1"
    )
    assert after_offline["cached"] is True
    assert after_offline["latest_version"] == "0.16.0"

    # 5. AJAN_GUNCELLEME_KAPALI=1 opt-out makes ZERO network calls even with stale cache
    guncelleme.write_update_cache(
        str(state_dir),
        {
            "latest_version": "0.16.0",
            "checked_at": stale_ts,
        },
    )
    monkeypatch.setenv("AJAN_GUNCELLEME_KAPALI", "1")
    opt_out = guncelleme.check_for_update(
        str(state_dir), current_version="0.13.1"
    )
    assert opt_out["disabled"] is True
    assert opt_out["latest_version"] == "0.16.0"
    assert opt_out["error"] is None

    # 6. Corrupt cache JSON is fail-open
    (state_dir / guncelleme.UPDATE_CACHE_FILENAME).write_text(
        "{not valid json", encoding="utf-8"
    )
    assert guncelleme.read_update_cache(str(state_dir)) is None

    # HTTP 500 error in fetch_latest_release returns None without raising
    def _mock_http_500(req: urllib.request.Request, timeout: float = 0.0) -> Any:
        raise urllib.error.HTTPError(
            guncelleme.GITHUB_RELEASES_LATEST_URL,
            500,
            "Server Error",
            {},
            io.BytesIO(b""),
        )

    monkeypatch.setattr(urllib.request, "urlopen", _mock_http_500)
    assert guncelleme.fetch_latest_release() is None


# ---------------------------------------------------------------------------
# 3. Passive CLI hook: throttling, background spawn, notices (guncelleme.py)
# ---------------------------------------------------------------------------


def test_maybe_notify_or_refresh_throttling_spawn_and_formatting(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.delenv("AJAN_GUNCELLEME_KAPALI", raising=False)
    monkeypatch.delenv("BATON_NO_UPDATE_CHECK", raising=False)

    popen_calls: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        popen_calls.append((cmd, kwargs))

        class _DummyProc:
            pid = 424242

        return _DummyProc()

    monkeypatch.setattr(subprocess, "Popen", _fake_popen)

    # 1. Disabled in pytest by default -> returns None, spawns nothing
    monkeypatch.delenv("AJAN_GUNCELLEME_ZORLA", raising=False)
    assert guncelleme.maybe_notify_or_refresh(str(state_dir), current_version="0.13.1") is None
    assert popen_calls == []

    # Enable checks for passive hook tests
    monkeypatch.setenv("AJAN_GUNCELLEME_ZORLA", "1")
    monkeypatch.setenv("AJAN_DIL", "tr")

    # 2. Missing cache -> returns None and spawns detached `_surum_kontrol`
    assert guncelleme.maybe_notify_or_refresh(str(state_dir), current_version="0.13.1") is None
    assert len(popen_calls) == 1
    cmd0, kw0 = popen_calls[0]
    assert cmd0 == [sys.executable, ortam.get_cli_entrypoint(), "_surum_kontrol"]
    assert kw0["stdin"] == subprocess.DEVNULL
    assert kw0["stdout"] == subprocess.DEVNULL
    assert kw0["stderr"] == subprocess.DEVNULL

    # 3. Fresh cache with newer version -> notifies once (TR), does NOT spawn refresh
    now = time.time()
    release_url = "https://github.com/HSGunes/gemini-baton-for-claude-code/releases/tag/v0.14.0"
    guncelleme.write_update_cache(
        str(state_dir),
        {
            "latest_version": "0.14.0",
            "url": release_url,
            "checked_at": now - 30,
        },
    )
    notice_tr = guncelleme.maybe_notify_or_refresh(
        str(state_dir), current_version="0.13.1"
    )
    assert notice_tr == (
        f"Bilgi: Yeni Baton sürümü mevcut: v0.14.0 (mevcut: v0.13.1) -> {release_url}"
    )
    assert len(popen_calls) == 1  # fresh cache -> no new spawn
    cache_after = guncelleme.read_update_cache(str(state_dir))
    assert cache_after is not None and "notified_at" in cache_after

    # 4. Immediate second call within TTL -> throttled (None), still no spawn
    assert guncelleme.maybe_notify_or_refresh(
        str(state_dir), current_version="0.13.1"
    ) is None
    assert len(popen_calls) == 1

    # 5. Stale cache + stale notified_at -> returns EN notice AND spawns refresh
    monkeypatch.setenv("AJAN_DIL", "en")
    stale_ts = now - (guncelleme.DEFAULT_UPDATE_TTL + 120)
    guncelleme.write_update_cache(
        str(state_dir),
        {
            "latest_version": "0.14.0",
            "url": release_url,
            "checked_at": stale_ts,
            "notified_at": stale_ts,
        },
    )
    notice_en = guncelleme.maybe_notify_or_refresh(
        str(state_dir), current_version="0.13.1"
    )
    assert notice_en == (
        f"Info: A newer Baton version is available: v0.14.0 (current: v0.13.1) -> {release_url}"
    )
    assert len(popen_calls) == 2

    # 6. Already up to date -> suppresses notice even when not previously notified
    guncelleme.write_update_cache(
        str(state_dir),
        {
            "latest_version": "0.13.1",
            "url": release_url,
            "checked_at": now - 10,
        },
    )
    assert guncelleme.maybe_notify_or_refresh(
        str(state_dir), current_version="0.13.1"
    ) is None
    assert len(popen_calls) == 2
    assert guncelleme.format_update_notice({"update_available": False}) is None


# ---------------------------------------------------------------------------
# 4. doktor.run_doktor_checks: baton_surum version check (offline in pytest)
# ---------------------------------------------------------------------------


def test_doktor_checks_baton_surum_ok_and_warn(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": []}}), encoding="utf-8"
    )
    fake_agy = _make_fake_agy_script(tmp_path / "bin")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_AYAR", str(settings_path))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")
    monkeypatch.delenv("AJAN_GUNCELLEME_ZORLA", raising=False)
    monkeypatch.setattr(baton, "__version__", "0.13.1")

    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("doktor must stay offline inside pytest")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)

    # 1. Up-to-date cached version -> status "ok" with "(güncel)" / "(up to date)"
    guncelleme.write_update_cache(
        str(state_dir),
        {
            "latest_version": "0.13.1",
            "url": guncelleme.RELEASES_PAGE_URL,
            "checked_at": time.time(),
        },
    )
    monkeypatch.setenv("AJAN_DIL", "tr")
    rep_tr = doktor.run_doktor_checks(str(state_dir), str(settings_path))
    assert rep_tr["ok"] is True
    assert rep_tr["baton_surum"]["status"] == "ok"
    assert rep_tr["baton_surum"]["update_available"] is False
    assert "v0.13.1 (güncel)" in rep_tr["baton_surum"]["detail"]

    monkeypatch.setenv("AJAN_DIL", "en")
    rep_en = doktor.run_doktor_checks(str(state_dir), str(settings_path))
    assert rep_en["baton_surum"]["status"] == "ok"
    assert "v0.13.1 (up to date)" in rep_en["baton_surum"]["detail"]

    # 2. Cached newer release -> status "warn", core ok remains True, CLI prints [WARN]
    newer_url = "https://github.com/HSGunes/gemini-baton-for-claude-code/releases/tag/v0.14.0"
    guncelleme.write_update_cache(
        str(state_dir),
        {
            "latest_version": "0.14.0",
            "url": newer_url,
            "checked_at": time.time(),
        },
    )
    monkeypatch.setenv("AJAN_DIL", "tr")
    rep_warn_tr = doktor.run_doktor_checks(str(state_dir), str(settings_path))
    assert rep_warn_tr["ok"] is True
    assert rep_warn_tr["baton_surum"]["status"] == "warn"
    assert rep_warn_tr["baton_surum"]["update_available"] is True
    assert "v0.13.1 -> yeni sürüm: v0.14.0" in rep_warn_tr["baton_surum"]["detail"]
    assert newer_url in rep_warn_tr["baton_surum"]["detail"]

    with pytest.raises(SystemExit) as exc:
        doktor.cmd_doktor(
            argparse.Namespace(
                duzelt=False,
                onizle=False,
                eski_kurallari_temizle=False,
                json=False,
            )
        )
    assert exc.value.code == 0
    cli_out = capsys.readouterr().out
    assert "[WARN] baton: v0.13.1 -> yeni sürüm: v0.14.0" in cli_out


# ---------------------------------------------------------------------------
# 5. doktor.run_doktor_fix: stale models_cache & closed-task unread kopru.db
# ---------------------------------------------------------------------------


def test_doktor_fix_models_cache_mocked_and_closed_task_unread_cleanup(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    fake_agy = _make_fake_agy_script(tmp_path / "bin")

    # settings.json permissions MUST NEVER be mutated by doktor --duzelt
    settings_path = tmp_path / "settings.json"
    original_settings_text = (
        json.dumps(
            {
                "permissions": {
                    "allow": ["command(pytest)", "write_file(/tmp/safe)"]
                }
            },
            indent=2,
        )
        + "\n"
    )
    settings_path.write_text(original_settings_text, encoding="utf-8")

    # Stale models_cache.json (> 24h)
    cache_path = state_dir / katalog.MODELS_CACHE_FILENAME
    cache_path.write_text(
        json.dumps(
            {
                "fetched_at": time.time() - (katalog.MODELS_CACHE_TTL + 3600),
                "models": [{"id": "gemini-4-neon-xhigh", "ad": "Old Neon"}],
            }
        ),
        encoding="utf-8",
    )

    # Tasks in state_dir:
    # - finished_task (durum=bitti)
    # - errored_task (durum=hata)
    # - cancelled_task (durum=iptal)
    # - live_task (durum=calisiyor, alive PID = current process)
    # - missing_task (not present in state_dir at all)
    for tag, durum, pid in (
        ("finished_task", "bitti", None),
        ("errored_task", "hata", None),
        ("cancelled_task", "iptal", None),
        ("live_task", "calisiyor", os.getpid()),
    ):
        tdir = state_dir / tag
        tdir.mkdir()
        ortam.save_meta(
            str(tdir), {"etiket": tag, "durum": durum, "pid": pid}
        )

    db_path = baton_kopru.get_kopru_db_path(str(state_dir))

    # Stale unread messages that SHOULD be marked okundu=1:
    m_dead_chan = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="gemini:finished_task",
        icerik="Old steer on finished channel",
        kanal="finished_task",
        konu="yonlendir",
    )
    m_err_chan = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="gemini:errored_task",
        alici="claude",
        icerik="Error note on errored channel",
        kanal="errored_task",
    )
    m_missing_chan = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="gemini:missing_task",
        icerik="Orphaned channel message",
        kanal="missing_task",
    )
    m_genel_to_dead = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="gemini:cancelled_task",
        icerik="Message on genel addressed to cancelled task",
        kanal="genel",
    )

    # Unread messages that MUST STAY okundu=0:
    m_live_chan = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="gemini:live_task",
        icerik="Active task steer",
        kanal="live_task",
        konu="yonlendir",
    )
    m_genel_to_live = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="gemini:live_task",
        icerik="Genel message to live task",
        kanal="genel",
    )
    m_genel_broadcast_claude = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="system",
        alici="claude",
        icerik="General notice to claude",
        kanal="genel",
    )
    m_genel_from_dead_to_claude = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="gemini:finished_task",
        alici="claude",
        icerik="Summary broadcast to claude on genel",
        kanal="genel",
    )
    m_genel_hepsi = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="hepsi",
        icerik="Broadcast to all",
        kanal="genel",
    )

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_AYAR", str(settings_path))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")

    catalog_calls: list[bool] = []

    def _mock_load_catalog(refresh: bool = False) -> dict[str, Any]:
        catalog_calls.append(refresh)
        models = [
            {"id": "gemini-4-neon-xhigh", "ad": "Neon XHigh"},
            {"id": "gemini-4-carbon-high", "ad": "Carbon High"},
            {"id": "gemini-3.8-flash-high", "ad": "Flash High"},
        ]
        now_ts = time.time()
        ortam._atomic_write_json(
            ortam.get_state_root(),
            katalog.MODELS_CACHE_FILENAME,
            {"fetched_at": now_ts, "models": models},
        )
        return {"models": models, "kaynak": "agy", "fetched_at": now_ts}

    monkeypatch.setattr(katalog, "load_catalog", _mock_load_catalog)

    # 1. Dry-run previews BOTH stale models_cache and 4 closed-task unread messages, mutates NOTHING
    dry = doktor.run_doktor_fix(
        str(state_dir), str(settings_path), dry_run=True
    )
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["models_cache_status"] == "would_refresh"
    assert dry["models_cache_refreshed"] is False
    assert dry["stale_unread_messages_marked"] == 4
    assert catalog_calls == []
    assert settings_path.read_text(encoding="utf-8") == original_settings_text

    # Confirm human dry-run report mentions models_cache and stale unread count in TR & EN
    monkeypatch.setenv("AJAN_DIL", "tr")
    rep_dry_tr = doktor._format_doktor_fix_report(dry)
    assert "bayat models_cache" in rep_dry_tr
    assert "4" in rep_dry_tr
    monkeypatch.setenv("AJAN_DIL", "en")
    rep_dry_en = doktor._format_doktor_fix_report(dry)
    assert "models_cache" in rep_dry_en
    assert "4" in rep_dry_en

    # DB rows still all unread after dry-run
    conn = sqlite3.connect(db_path)
    try:
        unread_cnt = conn.execute(
            "SELECT COUNT(*) FROM mesajlar WHERE okundu = 0"
        ).fetchone()[0]
        assert unread_cnt == 9
    finally:
        conn.close()

    # 2. Apply mode refreshes models_cache via load_catalog and marks ONLY the 4 stale unread messages
    applied = doktor.run_doktor_fix(
        str(state_dir), str(settings_path), dry_run=False
    )
    assert applied["ok"] is True
    assert applied["dry_run"] is False
    assert applied["models_cache_refreshed"] is True
    assert applied["models_cache_status"] == "refreshed"
    assert applied["models_cache_count"] == 3
    assert applied["models_cache_error"] is None
    assert applied["stale_unread_messages_marked"] == 4
    assert catalog_calls == [True]
    assert applied["doktor"]["agy"]["cache_stale"] is False
    assert applied["doktor"]["agy"]["cached_models"] == 3
    assert settings_path.read_text(encoding="utf-8") == original_settings_text

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        status_by_id = {
            int(r["id"]): int(r["okundu"])
            for r in conn.execute("SELECT id, okundu FROM mesajlar").fetchall()
        }
    finally:
        conn.close()

    for m in (m_dead_chan, m_err_chan, m_missing_chan, m_genel_to_dead):
        assert status_by_id[m["id"]] == 1, f"Expected stale message {m['id']} marked read"

    for m in (
        m_live_chan,
        m_genel_to_live,
        m_genel_broadcast_claude,
        m_genel_from_dead_to_claude,
        m_genel_hepsi,
    ):
        assert status_by_id[m["id"]] == 0, f"Expected active/genel message {m['id']} kept unread"

    # 3. Second run is idempotent (0 stale messages, cache already fresh)
    again = doktor.run_doktor_fix(
        str(state_dir), str(settings_path), dry_run=False
    )
    assert again["stale_unread_messages_marked"] == 0
    assert again["models_cache_status"] == "fresh"
    assert catalog_calls == [True]
    assert settings_path.read_text(encoding="utf-8") == original_settings_text


def test_doktor_fix_models_cache_refresh_exception_is_fail_safe(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": ["command(pytest)"]}}),
        encoding="utf-8",
    )
    fake_agy = _make_fake_agy_script(tmp_path / "bin")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_AYAR", str(settings_path))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")

    def _boom(refresh: bool = False) -> dict[str, Any]:
        raise RuntimeError("simulated catalog crash")

    monkeypatch.setattr(katalog, "load_catalog", _boom)

    res = doktor.run_doktor_fix(str(state_dir), str(settings_path), dry_run=False)
    assert res["models_cache_refreshed"] is False
    assert res["models_cache_status"] == "failed"
    assert res["models_cache_error"] == "simulated catalog crash"
    assert res["doktor"]["ok"] is True
    txt = doktor._format_doktor_fix_report(res)
    assert "simulated catalog crash" in txt
