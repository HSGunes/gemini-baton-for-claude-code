"""Live Antigravity (agy) quota preflight & short-TTL cache (fail-open)."""

from __future__ import annotations

import json
import os
import subprocess
import time
from typing import Any

from baton import _platform, ortam

QUOTA_CACHE_FILENAME = ".kota_onbellek.json"
QUOTA_CACHE_TTL = 60.0
QUOTA_FAIL_COOLDOWN = 30.0
DEFAULT_QUOTA_WARN_THRESHOLD = 0.10
_FAILED_QUOTA_TS: dict[str, float] = {}


def get_quota_warn_threshold() -> float:
    """Return remaining-fraction warning threshold (0 disables warning)."""
    raw = os.environ.get("AJAN_KOTA_UYARI", "").strip()
    if not raw:
        return DEFAULT_QUOTA_WARN_THRESHOLD
    try:
        val = float(raw)
        return max(0.0, min(1.0, val))
    except ValueError:
        return DEFAULT_QUOTA_WARN_THRESHOLD


def _parse_usage_payload(raw: dict[str, Any]) -> dict[str, Any] | None:
    groups: Any = None
    cmd_obj = raw.get("command")
    if isinstance(cmd_obj, dict) and isinstance(cmd_obj.get("data"), dict):
        groups = cmd_obj["data"].get("groups")
    if groups is None and isinstance(raw.get("data"), dict):
        groups = raw["data"].get("groups")
    if groups is None:
        groups = raw.get("groups")
    if not isinstance(groups, list):
        return None

    gemini_5h: float | None = None
    gemini_5h_reset: str | None = None
    gemini_weekly: float | None = None
    gemini_weekly_reset: str | None = None
    parsed_groups: list[dict[str, Any]] = []

    for grp in groups:
        if not isinstance(grp, dict):
            continue
        name = str(grp.get("name") or grp.get("label") or grp.get("id") or "")
        name_low = name.lower()
        buckets = grp.get("buckets") or grp.get("windows") or grp.get("quotas")
        g_entry: dict[str, Any] = {"name": name}
        if isinstance(buckets, list):
            for b in buckets:
                if not isinstance(b, dict):
                    continue
                frac = b.get("remaining_fraction")
                if frac is None:
                    frac = b.get("remainingFraction")
                if not isinstance(frac, (int, float)) or isinstance(frac, bool):
                    continue
                win = str(b.get("window") or "").strip().lower()
                b_name = str(
                    b.get("id") or b.get("name") or win or ""
                ).lower()
                reset = b.get("reset_time") or b.get("resetTime")
                reset_str = str(reset) if reset else None
                is_5h = win == "5h" or (not win and ("5h" in b_name or "hour" in b_name))
                is_weekly = win in ("weekly", "7d") or (
                    not win and ("week" in b_name or "7d" in b_name)
                )
                if is_5h:
                    g_entry["5h"] = float(frac)
                    g_entry["5h_reset"] = reset_str
                    if "gemini" in name_low or "gemini" in b_name:
                        if gemini_5h is None or float(frac) < gemini_5h:
                            gemini_5h = float(frac)
                            gemini_5h_reset = reset_str
                elif is_weekly:
                    g_entry["weekly"] = float(frac)
                    g_entry["weekly_reset"] = reset_str
                    if "gemini" in name_low or "gemini" in b_name:
                        if gemini_weekly is None or float(frac) < gemini_weekly:
                            gemini_weekly = float(frac)
                            gemini_weekly_reset = reset_str
        else:
            frac = grp.get("remaining_fraction", grp.get("remainingFraction"))
            if isinstance(frac, (int, float)) and not isinstance(frac, bool):
                reset = grp.get("reset_time") or grp.get("resetTime")
                reset_str = str(reset) if reset else None
                g_entry["remaining_fraction"] = float(frac)
                g_entry["reset_time"] = reset_str
                win_low = str(grp.get("window") or "").strip().lower()
                is_flat_weekly = win_low in ("weekly", "7d") or any(
                    tok in name_low for tok in ("week", "hafta", "7d")
                )
                is_flat_5h = win_low == "5h" or any(
                    tok in name_low for tok in ("5h", "hour", "saat")
                )
                if "gemini" in name_low:
                    if is_flat_weekly and not is_flat_5h:
                        g_entry["weekly"] = float(frac)
                        g_entry["weekly_reset"] = reset_str
                        if gemini_weekly is None or float(frac) < gemini_weekly:
                            gemini_weekly = float(frac)
                            gemini_weekly_reset = reset_str
                    elif is_flat_5h or (not is_flat_weekly and gemini_5h is None):
                        g_entry["5h"] = float(frac)
                        g_entry["5h_reset"] = reset_str
                        if gemini_5h is None or float(frac) < gemini_5h:
                            gemini_5h = float(frac)
                            gemini_5h_reset = reset_str
        parsed_groups.append(g_entry)

    return {
        "gemini_5h": gemini_5h,
        "gemini_5h_reset": gemini_5h_reset,
        "gemini_weekly": gemini_weekly,
        "gemini_weekly_reset": gemini_weekly_reset,
        "groups": parsed_groups,
    }


def _read_cache(cache_path: str) -> dict[str, Any] | None:
    if not os.path.isfile(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
        ts = float(data.get("ts", 0.0))
        if (time.time() - ts) > QUOTA_CACHE_TTL:
            return None
        payload = data.get("quota")
        return payload if isinstance(payload, dict) else None
    except Exception:
        return None


def fetch_agy_quota(
    state_root: str | None = None,
    *,
    force: bool = False,
    cache_only: bool = False,
    timeout: float = 5.0,
) -> dict[str, Any] | None:
    """Query `agy usage --json` with short cache; strictly fail-open (returns None on any error)."""
    if os.environ.get("AJAN_KOTA_KAPALI", "").strip().lower() in (
        "1",
        "true",
        "yes",
    ):
        return None
    cache_path = (
        os.path.join(state_root, QUOTA_CACHE_FILENAME) if state_root else ""
    )
    if cache_path and not force:
        cached = _read_cache(cache_path)
        if cached is not None:
            return cached
    if cache_only:
        return None

    agy_bin = ortam.get_agy_binary()
    fail_key = f"{state_root or ''}|{agy_bin}"
    if not force:
        last_fail = _FAILED_QUOTA_TS.get(fail_key)
        if last_fail is not None and (time.time() - last_fail) < QUOTA_FAIL_COOLDOWN:
            return None
    if not agy_bin or _platform.find_executable(agy_bin) is None:
        _FAILED_QUOTA_TS[fail_key] = time.time()
        return None
    try:
        proc = subprocess.run(
            [*_platform.resolve_exec_cmd(agy_bin), "usage", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.0, float(timeout)),
        )
    except Exception:
        _FAILED_QUOTA_TS[fail_key] = time.time()
        return None
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        _FAILED_QUOTA_TS[fail_key] = time.time()
        return None
    try:
        raw = json.loads(proc.stdout.strip())
    except ValueError:
        _FAILED_QUOTA_TS[fail_key] = time.time()
        return None
    if not isinstance(raw, dict):
        _FAILED_QUOTA_TS[fail_key] = time.time()
        return None
    parsed = _parse_usage_payload(raw)
    if parsed is None:
        _FAILED_QUOTA_TS[fail_key] = time.time()
        return None
    _FAILED_QUOTA_TS.pop(fail_key, None)
    if cache_path and state_root and os.path.isdir(state_root):
        try:
            ortam._atomic_write_json(
                state_root,
                QUOTA_CACHE_FILENAME,
                {"ts": time.time(), "quota": parsed},
            )
        except Exception:
            pass
    return parsed


def format_quota_brief(quota: dict[str, Any] | None) -> str:
    """Render a compact one-line quota summary (or empty string if unavailable)."""
    if not isinstance(quota, dict):
        return ""
    parts: list[str] = []
    if quota.get("gemini_5h") is not None:
        pct = round(float(quota["gemini_5h"]) * 100.0)
        parts.append(f"5h:{pct}%")
    if quota.get("gemini_weekly") is not None:
        pct_w = round(float(quota["gemini_weekly"]) * 100.0)
        parts.append(f"7d:{pct_w}%")
    if not parts:
        return ""
    return "Gemini " + " ".join(parts)
