"""Optional project-level configuration loader (.baton.json)."""

from __future__ import annotations

import json
import os
from typing import Any

from baton import worktree

CONFIG_FILENAME = ".baton.json"


def _resolve_path_list(raw: Any, config_dir: str) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            continue
        expanded = os.path.expanduser(item.strip())
        if os.path.isabs(expanded):
            out.append(os.path.abspath(expanded))
        else:
            out.append(os.path.abspath(os.path.join(config_dir, expanded)))
    return out


def normalize_project_config(
    raw: dict[str, Any], config_dir: str
) -> dict[str, Any]:
    """Normalize .baton.json fields supporting both Turkish and English key names."""
    cfg: dict[str, Any] = {}

    model = raw.get("model")
    if isinstance(model, str) and model.strip():
        cfg["model"] = model.strip()

    effort = raw.get("effort")
    if isinstance(effort, str) and effort.strip():
        cfg["effort"] = effort.strip()

    sure = raw.get("sure", raw.get("max_time"))
    if isinstance(sure, str) and sure.strip():
        cfg["sure"] = sure.strip()

    idle_raw = raw.get("hareketsiz_sure", raw.get("idle_timeout"))
    if isinstance(idle_raw, (int, float)) and not isinstance(idle_raw, bool):
        if float(idle_raw) > 0:
            cfg["hareketsiz_sure"] = float(idle_raw)

    wt = raw.get("worktree")
    if isinstance(wt, bool):
        cfg["worktree"] = wt

    kopru = raw.get("kopru", raw.get("bridge"))
    if isinstance(kopru, bool):
        cfg["kopru"] = kopru

    ek_raw = raw.get("ek_kural", raw.get("extra_rules"))
    if isinstance(ek_raw, str) and ek_raw.strip():
        cfg["ek_kural"] = ek_raw.strip()
    elif isinstance(ek_raw, list):
        items = [
            x.strip() for x in ek_raw if isinstance(x, str) and x.strip()
        ]
        if items:
            cfg["ek_kural"] = "\n".join(items)

    verify_cmd = raw.get("dogrulama_komutu", raw.get("verify_cmd"))
    if isinstance(verify_cmd, str) and verify_cmd.strip():
        cfg["dogrulama_komutu"] = verify_cmd.strip()

    yaz_raw = raw.get("yaz", raw.get("write"))
    yaz_list = _resolve_path_list(yaz_raw, config_dir)
    if yaz_list:
        cfg["yaz"] = yaz_list

    oku_raw = raw.get("oku", raw.get("read"))
    oku_list = _resolve_path_list(oku_raw, config_dir)
    if oku_list:
        cfg["oku"] = oku_list

    komut_raw = raw.get("komut", raw.get("allow_cmd"))
    if isinstance(komut_raw, list):
        komut_list = [
            c.strip() for c in komut_raw if isinstance(c, str) and c.strip()
        ]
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


def _walk_for_config(start_path: str) -> str | None:
    cur = worktree._nearest_existing_dir(start_path)
    if not cur:
        return None
    cur_real = os.path.realpath(cur)
    git_root = worktree.find_git_root(cur_real)
    home_real = os.path.realpath(os.path.expanduser("~"))
    stop_dir = git_root if git_root else None

    while True:
        candidate = os.path.join(cur_real, CONFIG_FILENAME)
        if os.path.isfile(candidate):
            return candidate
        if stop_dir is not None and cur_real == stop_dir:
            return None
        if stop_dir is None and cur_real == home_real:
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
