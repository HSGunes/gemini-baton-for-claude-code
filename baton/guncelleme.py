"""Periodic, fail-open, zero-latency self-update check against GitHub Releases."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
from typing import Any
import urllib.request

import baton
from baton import _platform, mesajlar, ortam

GITHUB_RELEASES_LATEST_URL = (
    "https://api.github.com/repos/HSGunes/gemini-baton-for-claude-code/releases/latest"
)
RELEASES_PAGE_URL = (
    "https://github.com/HSGunes/gemini-baton-for-claude-code/releases/latest"
)
UPDATE_CACHE_FILENAME = "surum_cache.json"
DEFAULT_UPDATE_TTL = 86400
DEFAULT_TIMEOUT_S = 2.5

_VERSION_RE = re.compile(
    r"^\s*[vV]?(\d+(?:\.\d+)*)"
    r"(?:-([A-Za-z0-9][A-Za-z0-9.-]*))?"
    r"(?:\+([A-Za-z0-9][A-Za-z0-9.-]*))?\s*$"
)
_PRE_TOKEN_RE = re.compile(r"\d+|[A-Za-z]+")


def _clean_version_str(raw: str | None) -> str:
    if not isinstance(raw, str):
        return ""
    return raw.strip().lstrip("vV")


def _current_version(explicit: str | None = None) -> str:
    raw = (
        explicit
        if explicit is not None
        else getattr(baton, "__version__", "0.0.0")
    )
    cleaned = _clean_version_str(str(raw))
    return cleaned or "0.0.0"


def _as_finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    fval = float(val)
    return fval if math.isfinite(fval) else None


def parse_version(raw: str) -> tuple[int, ...] | None:
    """Parse version strings like 'v0.13.1', '0.13.1-rc1', or '1.2.3+build' into integer tuples."""
    if not isinstance(raw, str):
        return None
    match = _VERSION_RE.match(raw)
    if not match:
        return None
    try:
        return tuple(int(part) for part in match.group(1).split("."))
    except ValueError:
        return None


def is_prerelease(raw: str) -> bool:
    """Return True if raw is a valid version string with a '-' prerelease suffix."""
    if not isinstance(raw, str):
        return False
    match = _VERSION_RE.match(raw)
    return bool(match and match.group(2))


def _prerelease_key(raw: str) -> tuple[tuple[int, int | str], ...]:
    match = _VERSION_RE.match(raw)
    if not match or not match.group(2):
        return ()
    parts: list[tuple[int, int | str]] = []
    for seg in match.group(2).split("."):
        for tok in _PRE_TOKEN_RE.findall(seg):
            if tok.isdigit():
                parts.append((0, int(tok)))
            else:
                parts.append((1, tok.lower()))
    return tuple(parts)


def is_newer_version(latest: str, current: str) -> bool:
    """Return True iff latest is a newer version than current under release safety rules."""
    latest_tuple = parse_version(latest)
    current_tuple = parse_version(current)
    if latest_tuple is None or current_tuple is None:
        return False

    width = max(len(latest_tuple), len(current_tuple))
    latest_norm = latest_tuple + (0,) * (width - len(latest_tuple))
    current_norm = current_tuple + (0,) * (width - len(current_tuple))

    latest_pre = is_prerelease(latest)
    current_pre = is_prerelease(current)

    if latest_pre:
        if not current_pre or latest_norm != current_norm:
            return False
        return _prerelease_key(latest) > _prerelease_key(current)

    if latest_norm > current_norm:
        return True
    if latest_norm == current_norm and current_pre:
        return True
    return False


def is_update_check_disabled() -> bool:
    """Return True when update checks are opted out or suppressed in CI/pytest."""
    if os.environ.get("AJAN_GUNCELLEME_KAPALI", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "evet",
    ):
        return True
    if os.environ.get("BATON_NO_UPDATE_CHECK", "").strip().lower() in (
        "1",
        "true",
        "yes",
    ):
        return True

    forced = os.environ.get("AJAN_GUNCELLEME_ZORLA", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "evet",
    )
    if not forced:
        if os.environ.get("CI", "").strip().lower() in ("1", "true", "yes"):
            return True
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return True
    return False


def get_update_ttl() -> float:
    """Return update cache/notification TTL in seconds (AJAN_GUNCELLEME_TTL or 24h)."""
    raw = os.environ.get("AJAN_GUNCELLEME_TTL", "").strip()
    if raw:
        try:
            val = float(raw)
            if math.isfinite(val) and val > 0:
                return val
        except ValueError:
            pass
    return float(DEFAULT_UPDATE_TTL)


def read_update_cache(state_root: str) -> dict[str, Any] | None:
    """Read surum_cache.json from state_root; fail-open returning None if missing/corrupt."""
    if not state_root:
        return None
    cache_path = os.path.join(state_root, UPDATE_CACHE_FILENAME)
    if not os.path.isfile(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def write_update_cache(state_root: str, data: dict[str, Any]) -> None:
    """Atomically write surum_cache.json in state_root; fail-open on filesystem errors."""
    if not state_root or not isinstance(data, dict):
        return
    try:
        ortam._atomic_write_json(state_root, UPDATE_CACHE_FILENAME, data)
    except Exception:
        pass


def fetch_latest_release(
    *,
    url: str = GITHUB_RELEASES_LATEST_URL,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any] | None:
    """Fetch latest GitHub release metadata; strictly fail-open (never raises)."""
    try:
        cur_ver = _current_version()
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"baton-relay/{cur_ver}",
            },
        )
        eff_timeout = max(0.1, float(timeout))
        with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
            raw_bytes = resp.read()
        payload = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        if not isinstance(payload, dict):
            return None
        if payload.get("draft"):
            return None

        raw_tag = payload.get("tag_name")
        if not isinstance(raw_tag, str) or not raw_tag.strip():
            return None
        tag_name = raw_tag.strip()
        if parse_version(tag_name) is None:
            return None
        cleaned_ver = _clean_version_str(tag_name)

        raw_url = payload.get("html_url")
        release_url = (
            raw_url.strip()
            if isinstance(raw_url, str)
            and raw_url.strip().startswith(("https://", "http://"))
            else RELEASES_PAGE_URL
        )
        raw_pub = payload.get("published_at")
        published_at = (
            raw_pub.strip()
            if isinstance(raw_pub, str) and raw_pub.strip()
            else None
        )
        return {
            "latest_version": cleaned_ver,
            "tag": tag_name,
            "url": release_url,
            "published_at": published_at,
            "prerelease": bool(payload.get("prerelease", False)),
        }
    except Exception:
        return None


def _compute_update_available(
    latest_ver: str | None,
    current_ver: str,
    *,
    prerelease_flag: bool = False,
) -> bool:
    if not latest_ver:
        return False
    if prerelease_flag and not is_prerelease(latest_ver) and not is_prerelease(
        current_ver
    ):
        return False
    return is_newer_version(latest_ver, current_ver)


def _extract_cached_fields(
    cached_data: dict[str, Any] | None,
) -> tuple[str | None, str, float | None, bool, float | None]:
    if not isinstance(cached_data, dict):
        return None, RELEASES_PAGE_URL, None, False, None
    raw_latest = cached_data.get("latest_version")
    latest_ver = (
        _clean_version_str(raw_latest)
        if isinstance(raw_latest, str) and parse_version(raw_latest) is not None
        else None
    )
    raw_url = cached_data.get("url")
    release_url = (
        raw_url.strip()
        if isinstance(raw_url, str) and raw_url.strip()
        else RELEASES_PAGE_URL
    )
    checked_at = _as_finite_float(cached_data.get("checked_at"))
    prerelease_flag = bool(cached_data.get("prerelease", False))
    notified_at = _as_finite_float(cached_data.get("notified_at"))
    return latest_ver, release_url, checked_at, prerelease_flag, notified_at


def check_for_update(
    state_root: str,
    *,
    current_version: str | None = None,
    force: bool = False,
    cache_only: bool = False,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    """Check for a newer Baton Relay release with 24h caching and fail-open behavior."""
    cur_ver = _current_version(current_version)
    cached_data = read_update_cache(state_root)
    (
        cached_latest,
        cached_url,
        cached_checked_at,
        cached_prerelease,
        cached_notified_at,
    ) = _extract_cached_fields(cached_data)

    disabled = is_update_check_disabled()
    if not force and not cache_only and disabled:
        return {
            "current_version": cur_ver,
            "latest_version": cached_latest,
            "update_available": _compute_update_available(
                cached_latest, cur_ver, prerelease_flag=cached_prerelease
            ),
            "url": cached_url,
            "checked_at": cached_checked_at,
            "cached": cached_data is not None,
            "disabled": True,
            "error": None,
        }

    now = time.time()
    ttl = get_update_ttl()
    cache_fresh = (
        cached_data is not None
        and cached_checked_at is not None
        and (now - cached_checked_at) < ttl
    )
    if not force and cache_fresh:
        return {
            "current_version": cur_ver,
            "latest_version": cached_latest,
            "update_available": _compute_update_available(
                cached_latest, cur_ver, prerelease_flag=cached_prerelease
            ),
            "url": cached_url,
            "checked_at": cached_checked_at,
            "cached": True,
            "disabled": disabled,
            "error": None,
        }

    if cache_only:
        return {
            "current_version": cur_ver,
            "latest_version": cached_latest,
            "update_available": _compute_update_available(
                cached_latest, cur_ver, prerelease_flag=cached_prerelease
            ),
            "url": cached_url,
            "checked_at": cached_checked_at,
            "cached": cached_data is not None,
            "disabled": disabled,
            "error": None,
        }

    fetched = fetch_latest_release(timeout=timeout)
    if fetched is not None:
        latest_ver = fetched["latest_version"]
        release_url = fetched.get("url") or RELEASES_PAGE_URL
        pre_flag = bool(fetched.get("prerelease", False))
        payload: dict[str, Any] = {
            "latest_version": latest_ver,
            "tag": fetched.get("tag") or f"v{latest_ver}",
            "url": release_url,
            "published_at": fetched.get("published_at"),
            "prerelease": pre_flag,
            "checked_at": now,
        }
        if cached_notified_at is not None:
            payload["notified_at"] = cached_notified_at
        write_update_cache(state_root, payload)
        return {
            "current_version": cur_ver,
            "latest_version": latest_ver,
            "update_available": _compute_update_available(
                latest_ver, cur_ver, prerelease_flag=pre_flag
            ),
            "url": release_url,
            "checked_at": now,
            "cached": False,
            "disabled": False,
            "error": None,
        }

    # Transient network/HTTP failure: preserve any prior known release and stamp checked_at.
    fallback_payload: dict[str, Any] = {
        "latest_version": cached_latest,
        "tag": cached_data.get("tag") if isinstance(cached_data, dict) else None,
        "url": cached_url,
        "published_at": (
            cached_data.get("published_at")
            if isinstance(cached_data, dict)
            else None
        ),
        "prerelease": cached_prerelease,
        "checked_at": now,
        "last_error": "fetch_failed",
    }
    if cached_notified_at is not None:
        fallback_payload["notified_at"] = cached_notified_at
    write_update_cache(state_root, fallback_payload)
    return {
        "current_version": cur_ver,
        "latest_version": cached_latest,
        "update_available": _compute_update_available(
            cached_latest, cur_ver, prerelease_flag=cached_prerelease
        ),
        "url": cached_url,
        "checked_at": now,
        "cached": False,
        "disabled": False,
        "error": "fetch_failed",
    }


def format_update_notice(
    info: dict[str, Any], *, lang: str | None = None
) -> str | None:
    """Return a concise single-line TR/EN update notice when a newer version is available."""
    if not isinstance(info, dict) or not info.get("update_available"):
        return None
    latest = _clean_version_str(info.get("latest_version"))
    if not latest:
        return None
    current = _clean_version_str(info.get("current_version")) or _current_version()
    raw_url = info.get("url")
    url = (
        raw_url.strip()
        if isinstance(raw_url, str) and raw_url.strip()
        else RELEASES_PAGE_URL
    )
    eff_lang = (lang or mesajlar.get_lang()).strip().lower()
    if eff_lang == "en":
        return (
            f"Info: A newer Baton version is available: v{latest} "
            f"(current: v{current}) -> {url}"
        )
    return (
        f"Bilgi: Yeni Baton sürümü mevcut: v{latest} "
        f"(mevcut: v{current}) -> {url}"
    )


def maybe_notify_or_refresh(
    state_root: str,
    *,
    current_version: str | None = None,
    spawn_refresh: bool = True,
) -> str | None:
    """Zero-latency passive hook: notify at most once per TTL and refresh stale cache in background."""
    if is_update_check_disabled():
        return None

    cur_ver = _current_version(current_version)
    cached_data = read_update_cache(state_root)
    (
        cached_latest,
        cached_url,
        cached_checked_at,
        cached_prerelease,
        cached_notified_at,
    ) = _extract_cached_fields(cached_data)

    now = time.time()
    ttl = get_update_ttl()
    is_stale = (
        cached_data is None
        or cached_checked_at is None
        or (now - cached_checked_at) >= ttl
    )

    notice: str | None = None
    update_available = _compute_update_available(
        cached_latest, cur_ver, prerelease_flag=cached_prerelease
    )
    if update_available and cached_data is not None:
        can_notify = (
            cached_notified_at is None or (now - cached_notified_at) >= ttl
        )
        if can_notify:
            updated_cache = dict(cached_data)
            updated_cache["notified_at"] = now
            write_update_cache(state_root, updated_cache)
            notice = format_update_notice(
                {
                    "current_version": cur_ver,
                    "latest_version": cached_latest,
                    "update_available": True,
                    "url": cached_url,
                }
            )

    if is_stale and spawn_refresh:
        try:
            child_env = dict(os.environ)
            child_env["AJAN_DIZIN"] = os.path.abspath(state_root)
            subprocess.Popen(
                [sys.executable, ortam.get_cli_entrypoint(), "_surum_kontrol"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                env=child_env,
                **_platform.popen_detached_kwargs(),
            )
        except Exception:
            pass

    return notice
