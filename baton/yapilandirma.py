"""Optional project-level configuration loader (.baton.json)."""

from __future__ import annotations

import json
import math
import os
from typing import Any

from baton import _platform, izinler, worktree

CONFIG_FILENAME = ".baton.json"
VALID_EFFORTS = frozenset({"none", "low", "medium", "high", "xhigh", "max"})
KNOWN_KEYS = frozenset(
    {
        "model",
        "effort",
        "sure",
        "max_time",
        "hareketsiz_sure",
        "idle_timeout",
        "maks_token",
        "max_tokens",
        "worktree",
        "kopru",
        "bridge",
        "sunucu",
        "server",
        "ek_kural",
        "extra_rules",
        "dogrulama_komutu",
        "verify_cmd",
        "yaz",
        "write",
        "oku",
        "read",
        "komut",
        "allow_cmd",
    }
)


def _resolve_path_list(
    raw: Any, config_dir: str, boundary_dir: str, *, key_name: str = "yaz"
) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ValueError(f"invalid {key_name} (must be a list of path strings)")
    boundary_real = os.path.realpath(os.path.abspath(boundary_dir))
    out: list[str] = []
    for item in raw:
        if not item.strip():
            continue
        expanded = os.path.expanduser(item.strip())
        if os.path.isabs(expanded):
            candidate = os.path.abspath(expanded)
        else:
            candidate = os.path.abspath(os.path.join(config_dir, expanded))
        resolved = os.path.realpath(candidate)
        if not izinler.path_covers(boundary_real, resolved):
            raise ValueError(
                f"path '{item}' escapes config boundary '{boundary_real}'"
            )
        out.append(resolved)
    return out


def normalize_project_config(
    raw: dict[str, Any], config_dir: str
) -> dict[str, Any]:
    """Normalize .baton.json fields supporting both Turkish and English key names."""
    unknown = sorted(k for k in raw if k not in KNOWN_KEYS)
    if unknown:
        raise ValueError(f"unknown config key(s): {', '.join(unknown)}")

    cfg: dict[str, Any] = {}
    boundary_dir = worktree.find_git_root(config_dir) or config_dir

    model = raw.get("model")
    if model is not None:
        if not isinstance(model, str) or not model.strip():
            raise ValueError(
                f"invalid model '{model}' (must be a non-empty string)"
            )
        cfg["model"] = model.strip()

    effort = raw.get("effort")
    if effort is not None:
        if not isinstance(effort, str) or effort.strip() not in VALID_EFFORTS:
            raise ValueError(
                f"invalid effort '{effort}' (allowed: {', '.join(sorted(VALID_EFFORTS))})"
            )
        cfg["effort"] = effort.strip()

    sure = raw.get("sure", raw.get("max_time"))
    if sure is not None:
        if not isinstance(sure, str) or not sure.strip():
            raise ValueError(
                f"invalid sure '{sure}' (must be a non-empty string)"
            )
        cfg["sure"] = sure.strip()

    idle_raw = raw.get("hareketsiz_sure", raw.get("idle_timeout"))
    if idle_raw is not None:
        if (
            isinstance(idle_raw, bool)
            or not isinstance(idle_raw, (int, float))
            or not math.isfinite(float(idle_raw))
            or float(idle_raw) <= 0
        ):
            raise ValueError(
                f"invalid hareketsiz_sure '{idle_raw}' (must be a positive finite number)"
            )
        cfg["hareketsiz_sure"] = float(idle_raw)

    maks_token_raw = raw.get("maks_token", raw.get("max_tokens"))
    if maks_token_raw is not None:
        if (
            isinstance(maks_token_raw, bool)
            or not isinstance(maks_token_raw, int)
            or maks_token_raw <= 0
        ):
            raise ValueError(
                f"invalid maks_token '{maks_token_raw}' (must be a positive integer)"
            )
        cfg["maks_token"] = int(maks_token_raw)

    wt = raw.get("worktree")
    if wt is not None:
        if not isinstance(wt, bool):
            raise ValueError(f"invalid worktree '{wt}' (must be a boolean)")
        cfg["worktree"] = wt

    kopru = raw.get("kopru", raw.get("bridge"))
    if kopru is not None:
        if not isinstance(kopru, bool):
            raise ValueError(f"invalid kopru '{kopru}' (must be a boolean)")
        cfg["kopru"] = kopru

    sunucu = raw.get("sunucu", raw.get("server"))
    if sunucu is not None:
        if not isinstance(sunucu, bool):
            raise ValueError(f"invalid sunucu '{sunucu}' (must be a boolean)")
        cfg["sunucu"] = sunucu

    ek_raw = raw.get("ek_kural", raw.get("extra_rules"))
    if ek_raw is not None:
        if isinstance(ek_raw, str):
            if ek_raw.strip():
                cfg["ek_kural"] = ek_raw.strip()
        elif isinstance(ek_raw, list) and all(isinstance(x, str) for x in ek_raw):
            items = [x.strip() for x in ek_raw if x.strip()]
            if items:
                cfg["ek_kural"] = "\n".join(items)
        else:
            raise ValueError(
                f"invalid ek_kural '{ek_raw}' (must be a string or list of strings)"
            )

    verify_cmd = raw.get("dogrulama_komutu", raw.get("verify_cmd"))
    if verify_cmd is not None:
        if not isinstance(verify_cmd, str) or not verify_cmd.strip():
            raise ValueError(
                f"invalid dogrulama_komutu '{verify_cmd}' (must be a non-empty string)"
            )
        cfg["dogrulama_komutu"] = verify_cmd.strip()

    yaz_raw = raw.get("yaz", raw.get("write"))
    yaz_list = _resolve_path_list(
        yaz_raw, config_dir, boundary_dir, key_name="yaz"
    )
    if yaz_list:
        cfg["yaz"] = yaz_list

    oku_raw = raw.get("oku", raw.get("read"))
    oku_list = _resolve_path_list(
        oku_raw, config_dir, boundary_dir, key_name="oku"
    )
    if oku_list:
        cfg["oku"] = oku_list

    komut_raw = raw.get("komut", raw.get("allow_cmd"))
    if komut_raw is not None:
        if not isinstance(komut_raw, list) or not all(
            isinstance(c, str) for c in komut_raw
        ):
            raise ValueError("invalid komut (must be a list of strings)")
        komut_list = [c.strip() for c in komut_raw if c.strip()]
        if komut_list:
            cfg["komut"] = komut_list

    return cfg


def load_config_file(path: str) -> tuple[str, dict[str, Any]]:
    """Load and validate a .baton.json file; raises ValueError on bad JSON/schema."""
    abs_path = os.path.abspath(os.path.expanduser(path))
    try:
        with open(abs_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        raise ValueError(f"{abs_path}: {e}") from e
    if not isinstance(raw, dict):
        raise ValueError(f"{abs_path}: root must be a JSON object")
    return abs_path, normalize_project_config(raw, os.path.dirname(abs_path))


def _is_owned_by_current_user(path: str) -> bool:
    if not hasattr(os, "getuid"):
        return True
    try:
        return os.stat(path).st_uid == os.getuid()
    except OSError:
        return False


def _walk_for_config(start_path: str) -> str | None:
    cur = worktree._nearest_existing_dir(start_path)
    if not cur:
        return None
    cur_real = os.path.realpath(cur)
    git_root = worktree.find_git_root(cur_real)
    home_real = os.path.realpath(_platform.get_home_dir())

    if git_root is not None:
        stop_dir: str | None = git_root
    elif izinler.path_covers(home_real, cur_real):
        stop_dir = home_real
    else:
        # Git dışı ve $HOME dışı dizinlerde /tmp veya / köküne tırmanma.
        candidate = os.path.join(cur_real, CONFIG_FILENAME)
        if os.path.isfile(candidate) and _is_owned_by_current_user(candidate):
            return candidate
        return None

    stop_norm = os.path.normcase(stop_dir)
    while True:
        candidate = os.path.join(cur_real, CONFIG_FILENAME)
        if os.path.isfile(candidate) and _is_owned_by_current_user(candidate):
            return candidate
        if os.path.normcase(cur_real) == stop_norm:
            return None
        parent = os.path.dirname(cur_real)
        if parent == cur_real:
            return None
        cur_real = parent


def find_project_config(
    start_paths: list[str] | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """Discover and load .baton.json respecting AJAN_YAPILANDIRMA / AJAN_CONFIG."""
    env_raw = os.environ.get("AJAN_YAPILANDIRMA")
    if env_raw is None:
        env_raw = os.environ.get("AJAN_CONFIG")
    if env_raw is not None:
        cleaned = env_raw.strip()
        if cleaned.lower() in ("0", "false", "no", "hayir"):
            return None, {}
        if cleaned:
            return load_config_file(cleaned)

    candidates = [*(start_paths or []), os.getcwd()]
    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        found = _walk_for_config(cand)
        if found:
            return load_config_file(found)
    return None, {}
