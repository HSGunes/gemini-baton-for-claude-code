"""Environment, permission, cache, and MCP bridge health checks (baton doktor)."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from typing import Any

from baton import _platform, guncelleme, katalog, kota, mesajlar, ortam, yapilandirma
import baton_kopru

_LEGACY_UNSANDBOXED_RE = re.compile(r"^\s*unsandboxed\s*\(", re.IGNORECASE)


def _collect_permission_containers(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect deduplicated dict containers that may hold allow/deny/ask permission lists."""
    containers: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    def _add(obj: Any) -> None:
        if isinstance(obj, dict) and id(obj) not in seen_ids:
            seen_ids.add(id(obj))
            containers.append(obj)

    _add(data.get("permissions"))
    _add(data.get("globalPermissionGrants"))
    user_settings = data.get("userSettings")
    if isinstance(user_settings, dict):
        _add(user_settings.get("permissions"))
        _add(user_settings.get("globalPermissionGrants"))
    _add(data)
    return containers


def _find_legacy_unsandboxed_rules(data: dict[str, Any]) -> list[str]:
    """Return deduplicated legacy unsandboxed(...) permission rules found in a config object."""
    found: list[str] = []
    seen: set[str] = set()
    for container in _collect_permission_containers(data):
        for sec in ("allow", "deny", "ask"):
            rules = container.get(sec)
            if not isinstance(rules, list):
                continue
            for rule in rules:
                if (
                    isinstance(rule, str)
                    and _LEGACY_UNSANDBOXED_RE.match(rule)
                    and rule not in seen
                ):
                    seen.add(rule)
                    found.append(rule)
    return found


def _strip_legacy_unsandboxed_rules(data: dict[str, Any]) -> list[str]:
    """Remove only legacy unsandboxed(...) rules from allow/deny/ask lists in-place."""
    removed: list[str] = []
    seen: set[str] = set()
    for container in _collect_permission_containers(data):
        for sec in ("allow", "deny", "ask"):
            rules = container.get(sec)
            if not isinstance(rules, list):
                continue
            kept: list[Any] = []
            changed = False
            for rule in rules:
                if isinstance(rule, str) and _LEGACY_UNSANDBOXED_RE.match(rule):
                    changed = True
                    if rule not in seen:
                        seen.add(rule)
                        removed.append(rule)
                else:
                    kept.append(rule)
            if changed:
                container[sec] = kept
    return removed


def _atomic_write_json_file(target_path: str, data: dict[str, Any]) -> None:
    """Atomically replace a JSON config file via tempfile + fsync + _platform.atomic_replace."""
    abs_path = os.path.abspath(target_path)
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        dir=parent,
        prefix=f".{os.path.basename(abs_path)}.{os.getpid()}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        _platform.atomic_replace(tmp_path, abs_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _clean_legacy_rules_file(
    cfg_path: str, expected_rules: list[str], *, dry_run: bool
) -> dict[str, Any]:
    """Clean legacy unsandboxed(...) rules from a single JSON config file with backup."""
    if dry_run:
        return {
            "path": cfg_path,
            "removed_rules": list(expected_rules),
            "backup": None,
            "status": "would_clean",
        }
    with ortam.file_lock(cfg_path + ".lock"):
        with open(cfg_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            raise ValueError(f"root is not an object: {cfg_path}")
        removed = _strip_legacy_unsandboxed_rules(loaded)
        if not removed:
            return {
                "path": cfg_path,
                "removed_rules": [],
                "backup": None,
                "status": "already_clean",
            }
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = f"{cfg_path}.bak-{ts}"
        idx = 1
        while os.path.exists(backup_path):
            backup_path = f"{cfg_path}.bak-{ts}-{idx}"
            idx += 1
        shutil.copy2(cfg_path, backup_path)
        _atomic_write_json_file(cfg_path, loaded)
        return {
            "path": cfg_path,
            "removed_rules": removed,
            "backup": backup_path,
            "status": "cleaned",
        }


def _has_mcp_server(config_path: str, server_name: str = "baton") -> bool:
    """JSON MCP yapılandırma dosyasında belirtilen sunucunun tanımlı olup olmadığını denetler."""
    if not os.path.isfile(config_path):
        return False
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return False
        servers = data.get("mcpServers")
        return isinstance(servers, dict) and server_name in servers
    except Exception:
        return False


def _inspect_mcp_server(
    config_paths: list[str], server_name: str = "baton"
) -> dict[str, Any]:
    """Locate registered MCP server entry and validate its command/script path exists."""
    for cfg_path in config_paths:
        if not os.path.isfile(cfg_path):
            continue
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        servers = data.get("mcpServers")
        if not isinstance(servers, dict) or server_name not in servers:
            continue
        entry = servers[server_name]
        stale_paths: list[str] = []
        if isinstance(entry, dict):
            cmd = entry.get("command")
            if isinstance(cmd, str) and cmd.strip():
                cmd_s = cmd.strip()
                if (
                    os.path.sep in cmd_s
                    or "/" in cmd_s
                    or cmd_s.startswith("~")
                ):
                    exp_cmd = os.path.expanduser(cmd_s)
                    if not os.path.exists(exp_cmd):
                        stale_paths.append(exp_cmd)
                elif (
                    cmd_s not in ("baton", "ajan")
                    and _platform.find_executable(cmd_s) is None
                ):
                    stale_paths.append(cmd_s)
            args = entry.get("args")
            if isinstance(args, list):
                for idx, raw_arg in enumerate(args):
                    if not isinstance(raw_arg, str):
                        continue
                    a = raw_arg.strip()
                    if not a or a.startswith("-"):
                        continue
                    looks_like_script = a.endswith(
                        (".py", ".sh", ".cmd", ".bat", ".ps1")
                    ) and (
                        os.path.sep in a or "/" in a or a.startswith("~")
                    )
                    first_explicit_path = idx == 0 and (
                        os.path.isabs(a)
                        or a.startswith(("~/", "~\\", "./", ".\\", "../", "..\\"))
                    )
                    if looks_like_script or first_explicit_path:
                        exp_a = os.path.expanduser(a)
                        if not os.path.exists(exp_a) and exp_a not in stale_paths:
                            stale_paths.append(exp_a)
        return {
            "registered": True,
            "ok": len(stale_paths) == 0,
            "config_path": cfg_path,
            "stale_paths": stale_paths,
        }
    return {
        "registered": False,
        "ok": False,
        "config_path": None,
        "stale_paths": [],
    }


def _is_task_running(state_root: str, tag: str) -> bool:
    """Return True iff tag resolves to an actively running task in state_root."""
    clean = (tag or "").strip()
    if not clean:
        return False
    try:
        tdir = ortam.validate_etiket(clean, state_root)
        tmeta = ortam.load_meta(tdir)
        return bool(
            tmeta
            and tmeta.get("durum") == "calisiyor"
            and ortam.gorev_canli(tmeta)
        )
    except ValueError:
        return False


def _associated_task_tag(kanal: str, alici: str) -> str | None:
    """Return the task tag associated with a mesajlar row, or None for non-task messages."""
    k = (kanal or "").strip()
    a = (alici or "").strip()
    if k and k != "genel":
        return k
    if a.startswith("gemini:"):
        tag = a[len("gemini:") :].strip()
        return tag or None
    return None


def _build_version_check(state_root: str) -> dict[str, Any]:
    """Build the baton_surum (version) check dict using cached or live GitHub release info."""
    upd = guncelleme.check_for_update(
        state_root,
        cache_only=guncelleme.is_update_check_disabled(),
    )
    is_en = mesajlar.get_lang() == "en"
    cur_ver = str(upd.get("current_version") or "")
    latest_ver = upd.get("latest_version")
    upd_avail = bool(upd.get("update_available"))
    upd_url = str(upd.get("url") or guncelleme.RELEASES_PAGE_URL)
    if upd_avail and latest_ver:
        status = "warn"
        detail = (
            f"v{cur_ver} -> new version: v{latest_ver} ({upd_url})"
            if is_en
            else f"v{cur_ver} -> yeni sürüm: v{latest_ver} ({upd_url})"
        )
    else:
        status = "ok"
        if latest_ver:
            detail = (
                f"v{cur_ver} (up to date)"
                if is_en
                else f"v{cur_ver} (güncel)"
            )
        else:
            detail = f"v{cur_ver}"
    return {
        "ok": True,
        "status": status,
        "detail": detail,
        "current_version": cur_ver,
        "latest_version": latest_ver,
        "update_available": upd_avail,
        "url": upd_url,
        "cached": bool(upd.get("cached")),
        "checked_at": upd.get("checked_at"),
        "disabled": bool(upd.get("disabled")),
        "error": upd.get("error"),
    }


def run_doktor_checks(state_root: str, settings_path: str) -> dict[str, Any]:
    """Kurulum, izin, önbellek ve MCP köprü sağlığını hızlı ve çevrimdışı denetler."""
    py_ok = sys.version_info >= (3, 10)
    py_ver = (
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    )

    agy_bin = ortam.get_agy_binary()
    agy_path = _platform.find_executable(agy_bin) if agy_bin else None
    cache_path = os.path.join(state_root, katalog.MODELS_CACHE_FILENAME)
    cache_data = katalog._read_models_cache(cache_path)
    model_count = len(cache_data["models"]) if cache_data else 0
    cache_age_s = (
        max(0.0, time.time() - float(cache_data["fetched_at"]))
        if cache_data
        else None
    )
    cache_stale = bool(
        cache_age_s is not None and cache_age_s > katalog.MODELS_CACHE_TTL
    )

    claude_bin = baton_kopru.get_claude_binary()
    claude_path = _platform.find_executable(claude_bin) if claude_bin else None

    home = _platform.get_home_dir()
    legacy_unsandboxed_rules: list[dict[str, Any]] = []
    seen_cfg_files: set[str] = set()

    settings_exists = os.path.isfile(settings_path)
    settings_valid = True
    allow_count = 0
    settings_err = ""
    if settings_exists:
        seen_cfg_files.add(os.path.realpath(settings_path))
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict):
                settings_valid = False
                settings_err = "root is not an object"
            else:
                raw_perms = loaded.get("permissions")
                allow = (
                    raw_perms.get("allow", [])
                    if isinstance(raw_perms, dict)
                    else []
                )
                allow_count = len(allow) if isinstance(allow, list) else 0
                bad_rules = _find_legacy_unsandboxed_rules(loaded)
                if bad_rules:
                    legacy_unsandboxed_rules.append(
                        {"path": settings_path, "rules": bad_rules}
                    )
        except Exception as e:
            settings_valid = False
            settings_err = str(e)

    agy_config_path = os.path.join(home, ".gemini", "config", "config.json")
    agy_config_exists = os.path.isfile(agy_config_path)
    agy_config_valid = True
    agy_config_err = ""
    if agy_config_exists:
        agy_cfg_real = os.path.realpath(agy_config_path)
        try:
            with open(agy_config_path, "r", encoding="utf-8") as f:
                cfg_loaded = json.load(f)
            if not isinstance(cfg_loaded, dict):
                agy_config_valid = False
                agy_config_err = "root is not an object"
            elif agy_cfg_real not in seen_cfg_files:
                seen_cfg_files.add(agy_cfg_real)
                bad_rules = _find_legacy_unsandboxed_rules(cfg_loaded)
                if bad_rules:
                    legacy_unsandboxed_rules.append(
                        {"path": agy_config_path, "rules": bad_rules}
                    )
        except Exception as e:
            agy_config_valid = False
            agy_config_err = str(e)

    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    db_exists = os.path.isfile(kopru_db)
    db_ok = True
    db_err: str | None = None
    pending_q = 0
    unread_m = 0
    orphaned_questions: list[dict[str, Any]] = []
    if db_exists:
        try:
            conn = sqlite3.connect(kopru_db, timeout=2.0)
            try:
                qc_rows = conn.execute("PRAGMA quick_check").fetchall()
            finally:
                conn.close()
            qc_vals = [str(r[0]) for r in qc_rows if r]
            if not qc_vals or qc_vals != ["ok"]:
                db_ok = False
                db_err = (
                    f"PRAGMA quick_check failed: {'; '.join(qc_vals) or 'empty'}"
                )
            else:
                pending_list = baton_kopru.bekleyen_sorulari_getir(kopru_db)
                pending_q = len(pending_list)
                for q in pending_list:
                    tag = str(q.get("etiket") or "").strip()
                    if not _is_task_running(state_root, tag):
                        orphaned_questions.append(
                            {
                                "id": q.get("id"),
                                "etiket": tag,
                                "soru": str(q.get("soru") or "")[:120],
                            }
                        )

                raw_unread = baton_kopru.mesajlari_oku(
                    kopru_db,
                    sadece_okunmamis=True,
                    limit=200,
                    okundu_isaretle=False,
                )
                # Okunmuş yayın mesajlarını (mesaj_okuma'da kaydı olanlar) hariç tut.
                unread_m = 0
                if raw_unread:
                    conn_r = sqlite3.connect(kopru_db, timeout=2.0)
                    try:
                        read_bcast = {
                            int(r[0])
                            for r in conn_r.execute(
                                "SELECT DISTINCT mesaj_id FROM mesaj_okuma"
                            ).fetchall()
                        }
                    finally:
                        conn_r.close()
                    unread_m = sum(
                        1
                        for m in raw_unread
                        if not (
                            m.get("alici") == "hepsi"
                            and int(m.get("id", 0)) in read_bcast
                        )
                    )
        except Exception as e:
            db_ok = False
            db_err = str(e)

    agy_mcp_paths = [
        os.path.join(home, ".gemini", "antigravity-cli", "mcp_config.json"),
        os.path.join(home, ".gemini", "config", "mcp_config.json"),
    ]
    mcp_agy_info = _inspect_mcp_server(agy_mcp_paths, "baton")
    claude_cfg = os.path.join(home, ".claude.json")
    mcp_claude_info = _inspect_mcp_server([claude_cfg], "baton")

    cfg_path: str | None = None
    cfg_err: str | None = None
    try:
        cfg_path, _ = yapilandirma.find_project_config([])
    except ValueError as e:
        cfg_err = str(e)

    quota_info = (
        kota.fetch_agy_quota(state_root, cache_only=True) if agy_path else None
    )
    baton_surum = _build_version_check(state_root)
    core_ok = bool(
        py_ok
        and agy_path
        and settings_valid
        and agy_config_valid
        and db_ok
        and cfg_err is None
    )
    return {
        "ok": core_ok,
        "baton_surum": baton_surum,
        "python": {"ok": py_ok, "version": py_ver},
        "agy": {
            "ok": bool(agy_path),
            "path": agy_path,
            "cached_models": model_count,
            "cache_stale": cache_stale,
            "cache_age_hours": (
                round(cache_age_s / 3600.0, 1)
                if cache_age_s is not None
                else None
            ),
        },
        "quota": quota_info,
        "claude": {"ok": bool(claude_path), "path": claude_path},
        "settings": {
            "ok": settings_valid,
            "exists": settings_exists,
            "path": settings_path,
            "allow_rules": allow_count,
            "error": settings_err or None,
        },
        "agy_config": {
            "ok": agy_config_valid,
            "exists": agy_config_exists,
            "path": agy_config_path,
            "error": agy_config_err or None,
        },
        "legacy_unsandboxed_rules": legacy_unsandboxed_rules,
        "config": {
            "ok": cfg_err is None,
            "path": cfg_path,
            "error": cfg_err,
        },
        "kopru_db": {
            "ok": db_ok,
            "exists": db_exists,
            "path": kopru_db,
            "error": db_err,
            "pending_questions": pending_q,
            "orphaned_questions": orphaned_questions,
            "unread_messages": unread_m,
        },
        "mcp_agy": {
            **mcp_agy_info,
            "hint": "agy mcp add baton -- baton mcp --rol gemini",
        },
        "mcp_claude": {
            **mcp_claude_info,
            "hint": "claude mcp add -s user baton -- baton mcp --rol claude",
        },
    }


def _load_catalog_for_state_root(state_root: str) -> dict[str, Any]:
    """Invoke katalog.load_catalog(refresh=True) scoped to state_root."""
    abs_root = os.path.abspath(state_root)
    if abs_root == ortam.get_state_root():
        return katalog.load_catalog(refresh=True)
    had_env = "AJAN_DIZIN" in os.environ
    prev_env = os.environ.get("AJAN_DIZIN")
    os.environ["AJAN_DIZIN"] = abs_root
    try:
        return katalog.load_catalog(refresh=True)
    finally:
        if had_env and prev_env is not None:
            os.environ["AJAN_DIZIN"] = prev_env
        else:
            os.environ.pop("AJAN_DIZIN", None)


def run_doktor_fix(
    state_root: str,
    settings_path: str,
    *,
    dry_run: bool = False,
    clean_legacy_rules: bool = False,
) -> dict[str, Any]:
    """Perform safe non-privilege maintenance (never adds allow/write/command rules)."""
    pre_report = run_doktor_checks(state_root, settings_path)

    closed_mirrors_marked = 0
    orphaned_questions_cancelled = 0
    stale_unread_messages_marked = 0
    db_info = pre_report.get("kopru_db") or {}
    kopru_db = str(db_info.get("path") or baton_kopru.get_kopru_db_path(state_root))
    if db_info.get("exists") and db_info.get("ok"):
        closed_sql = """
            SELECT m.id
            FROM mesajlar m
            WHERE m.okundu = 0
              AND (m.konu LIKE 'soru:%' OR m.konu LIKE 'yanit:%')
              AND EXISTS (
                  SELECT 1 FROM sorular s
                  WHERE s.durum != 'bekliyor'
                    AND s.id = CASE
                        WHEN m.konu LIKE 'soru:%' THEN SUBSTR(m.konu, 6)
                        ELSE SUBSTR(m.konu, 7)
                    END
              )
        """
        orphans = db_info.get("orphaned_questions") or []
        orphan_ids = [
            str(o["id"])
            for o in orphans
            if isinstance(o, dict) and o.get("id")
        ]
        orphan_konus = {
            konu
            for sid in orphan_ids
            for konu in (f"soru:{sid}", f"yanit:{sid}")
        }
        task_running_cache: dict[str, bool] = {}

        def _cached_task_running(tag: str) -> bool:
            if tag not in task_running_cache:
                task_running_cache[tag] = _is_task_running(state_root, tag)
            return task_running_cache[tag]

        def _collect_stale_unread_ids(
            conn: sqlite3.Connection, excluded_ids: set[int]
        ) -> list[int]:
            unread_rows = conn.execute(
                "SELECT id, kanal, alici, konu FROM mesajlar WHERE okundu = 0"
            ).fetchall()
            stale_ids: list[int] = []
            for r in unread_rows:
                mid = int(r["id"])
                if mid in excluded_ids:
                    continue
                if str(r["konu"] or "") in orphan_konus:
                    continue
                tag = _associated_task_tag(
                    str(r["kanal"] or ""), str(r["alici"] or "")
                )
                if not tag:
                    continue
                if not _cached_task_running(tag):
                    stale_ids.append(mid)
            return stale_ids

        try:
            if dry_run:
                with baton_kopru._db_conn(kopru_db, write=False) as conn:
                    rows = conn.execute(closed_sql).fetchall()
                    closed_id_set = {int(r["id"]) for r in rows}
                    stale_ids = _collect_stale_unread_ids(conn, closed_id_set)
                closed_mirrors_marked = len(closed_id_set)
                orphaned_questions_cancelled = len(orphan_ids)
                stale_unread_messages_marked = len(stale_ids)
            else:
                with baton_kopru._db_conn(kopru_db, write=True) as conn:
                    rows = conn.execute(closed_sql).fetchall()
                    closed_ids = [int(r["id"]) for r in rows]
                    closed_id_set = set(closed_ids)
                    for idx in range(0, len(closed_ids), 500):
                        chunk = closed_ids[idx : idx + 500]
                        ph = ",".join("?" for _ in chunk)
                        cur = conn.execute(
                            f"UPDATE mesajlar SET okundu = 1 WHERE id IN ({ph}) AND okundu = 0",
                            chunk,
                        )
                        closed_mirrors_marked += int(cur.rowcount or 0)

                    for sid in orphan_ids:
                        cur = conn.execute(
                            "UPDATE sorular SET durum = 'iptal' WHERE id = ? AND durum = 'bekliyor'",
                            (sid,),
                        )
                        orphaned_questions_cancelled += int(cur.rowcount or 0)
                        conn.execute(
                            "UPDATE mesajlar SET okundu = 1 WHERE konu IN (?, ?) AND okundu = 0",
                            (f"soru:{sid}", f"yanit:{sid}"),
                        )

                    stale_ids = _collect_stale_unread_ids(conn, closed_id_set)
                    for idx in range(0, len(stale_ids), 500):
                        chunk = stale_ids[idx : idx + 500]
                        ph = ",".join("?" for _ in chunk)
                        cur = conn.execute(
                            f"UPDATE mesajlar SET okundu = 1 WHERE id IN ({ph}) AND okundu = 0",
                            chunk,
                        )
                        stale_unread_messages_marked += int(cur.rowcount or 0)
        except sqlite3.Error:
            pass

    agy_info = pre_report.get("agy") or {}
    agy_exists = bool(agy_info.get("ok"))
    needs_cache_refresh = bool(
        agy_info.get("cache_stale") or int(agy_info.get("cached_models") or 0) == 0
    )
    models_cache_refreshed = False
    models_cache_status = "fresh"
    models_cache_count = int(agy_info.get("cached_models") or 0)
    models_cache_error: str | None = None
    if needs_cache_refresh:
        if not agy_exists:
            models_cache_status = "skipped_missing_binary"
        elif dry_run:
            models_cache_status = "would_refresh"
        else:
            try:
                cat = _load_catalog_for_state_root(state_root)
            except Exception as exc:
                models_cache_status = "failed"
                models_cache_error = str(exc)
            else:
                if isinstance(cat, dict) and cat.get("kaynak") == "agy":
                    models_cache_refreshed = True
                    models_cache_status = "refreshed"
                    models_cache_count = len(cat.get("models") or [])
                else:
                    models_cache_status = "failed"

    legacy_rules_cleaned: list[dict[str, Any]] = []
    fix_ok = True
    if clean_legacy_rules:
        for item in pre_report.get("legacy_unsandboxed_rules") or []:
            cfg_path = str(item.get("path") or "")
            rules = [
                str(r) for r in (item.get("rules") or []) if isinstance(r, str)
            ]
            if not cfg_path or not rules:
                continue
            try:
                legacy_rules_cleaned.append(
                    _clean_legacy_rules_file(cfg_path, rules, dry_run=dry_run)
                )
            except (OSError, ValueError) as e:
                fix_ok = False
                legacy_rules_cleaned.append(
                    {
                        "path": cfg_path,
                        "removed_rules": [],
                        "backup": None,
                        "status": "failed",
                        "error": str(e),
                    }
                )

    post_report = run_doktor_checks(state_root, settings_path)
    return {
        "ok": fix_ok,
        "dry_run": bool(dry_run),
        "closed_mirrors_marked": closed_mirrors_marked,
        "orphaned_questions_cancelled": orphaned_questions_cancelled,
        "stale_unread_messages_marked": stale_unread_messages_marked,
        "models_cache_refreshed": models_cache_refreshed,
        "models_cache_status": models_cache_status,
        "models_cache_count": models_cache_count,
        "models_cache_error": models_cache_error,
        "legacy_rules_cleaned": legacy_rules_cleaned,
        "doktor": post_report,
    }


def _format_doktor_fix_report(fix_res: dict[str, Any]) -> str:
    """Format a concise TR/EN summary for doktor --duzelt / --fix."""
    is_en = mesajlar.get_lang() == "en"
    dry_run = bool(fix_res.get("dry_run"))
    lines: list[str] = []
    if dry_run:
        lines.append(
            "=== Baton Doktor Fix (dry-run) ==="
            if is_en
            else "=== Baton Doktor Düzeltme (önizleme) ==="
        )
    else:
        lines.append(
            "=== Baton Doktor Fix ==="
            if is_en
            else "=== Baton Doktor Düzeltme ==="
        )

    closed_cnt = int(fix_res.get("closed_mirrors_marked") or 0)
    orphan_cnt = int(fix_res.get("orphaned_questions_cancelled") or 0)
    stale_unread_cnt = int(fix_res.get("stale_unread_messages_marked") or 0)
    if dry_run:
        lines.append(
            f"[{'PLAN' if closed_cnt else 'OK'}] closed Q&A mirrors to mark read: {closed_cnt}"
            if is_en
            else f"[{'PLAN' if closed_cnt else 'OK'}] okundu işaretlenecek kapalı soru/yanıt aynası: {closed_cnt}"
        )
        lines.append(
            f"[{'PLAN' if orphan_cnt else 'OK'}] orphaned pending questions to cancel: {orphan_cnt}"
            if is_en
            else f"[{'PLAN' if orphan_cnt else 'OK'}] iptal edilecek yetim bekleyen soru: {orphan_cnt}"
        )
        lines.append(
            f"[{'PLAN' if stale_unread_cnt else 'OK'}] closed-task unread messages to mark read: {stale_unread_cnt}"
            if is_en
            else f"[{'PLAN' if stale_unread_cnt else 'OK'}] okundu işaretlenecek kapalı-görev okunmamış mesajı: {stale_unread_cnt}"
        )
    else:
        lines.append(
            f"[OK] closed Q&A mirrors marked read: {closed_cnt}"
            if is_en
            else f"[OK] okundu işaretlenen kapalı soru/yanıt aynası: {closed_cnt}"
        )
        lines.append(
            f"[OK] orphaned pending questions cancelled: {orphan_cnt}"
            if is_en
            else f"[OK] iptal edilen yetim bekleyen soru: {orphan_cnt}"
        )
        lines.append(
            f"[OK] closed-task unread messages marked read: {stale_unread_cnt}"
            if is_en
            else f"[OK] okundu işaretlenen kapalı-görev okunmamış mesajı: {stale_unread_cnt}"
        )

    mc_st = str(fix_res.get("models_cache_status") or "fresh")
    mc_cnt = int(fix_res.get("models_cache_count") or 0)
    if mc_st == "would_refresh":
        lines.append(
            "[PLAN] models_cache: would refresh from agy"
            if is_en
            else "[PLAN] models_cache: bayat models_cache agy üzerinden yenilenecek"
        )
    elif mc_st == "refreshed":
        lines.append(
            f"[OK] models_cache: refreshed ({mc_cnt} models)"
            if is_en
            else f"[OK] models_cache: yenilendi ({mc_cnt} model)"
        )
    elif mc_st == "fresh":
        lines.append(
            f"[OK] models_cache: already fresh ({mc_cnt} models)"
            if is_en
            else f"[OK] models_cache: zaten güncel ({mc_cnt} model)"
        )
    elif mc_st == "skipped_missing_binary":
        lines.append(
            "[SKIP] models_cache: agy binary not found"
            if is_en
            else "[ATLA] models_cache: agy ikilisi bulunamadı"
        )
    else:
        mc_err = fix_res.get("models_cache_error")
        err_tail = f" ({mc_err})" if mc_err else ""
        lines.append(
            f"[WARN] models_cache: refresh failed{err_tail}"
            if is_en
            else f"[WARN] models_cache: yenileme başarısız{err_tail}"
        )

    cleaned = fix_res.get("legacy_rules_cleaned") or []
    if cleaned:
        for item in cleaned:
            st = item.get("status")
            path = item.get("path") or ""
            rules_txt = ", ".join(item.get("removed_rules") or [])
            if st == "would_clean":
                lines.append(
                    f"[PLAN] legacy rules ({path}): would remove {rules_txt}"
                    if is_en
                    else f"[PLAN] eski kurallar ({path}): kaldırılacak {rules_txt}"
                )
            elif st == "cleaned":
                bak = item.get("backup") or ""
                lines.append(
                    f"[OK] legacy rules ({path}): removed {rules_txt} (backup: {bak})"
                    if is_en
                    else f"[OK] eski kurallar ({path}): kaldırıldı {rules_txt} (yedek: {bak})"
                )
            elif st == "failed":
                lines.append(
                    f"[ERR] legacy rules ({path}): {item.get('error') or 'failed'}"
                )
    else:
        rem_legacy = (fix_res.get("doktor") or {}).get(
            "legacy_unsandboxed_rules"
        ) or []
        if rem_legacy:
            lines.append(
                "[INFO] legacy unsandboxed(...) rules remain (pass --clean-legacy-rules to remove)"
                if is_en
                else "[BİLGİ] eski unsandboxed(...) kuralları duruyor (kaldırmak için --eski-kurallari-temizle)"
            )

    post_ok = bool((fix_res.get("doktor") or {}).get("ok"))
    lines.append(
        f"Health check (doktor): {'OK' if post_ok else 'ERR'}"
        if is_en
        else f"Sağlık denetimi (doktor): {'OK' if post_ok else 'HATA'}"
    )
    return "\n".join(lines)


def cmd_doktor(args: argparse.Namespace) -> None:
    """Kurulum, izin, önbellek ve MCP köprü sağlığını raporlar (veya --duzelt ile güvenli bakım yapar)."""
    state_root = ortam.get_state_root()
    settings_path = ortam.get_settings_path()
    if getattr(args, "duzelt", False):
        fix_res = run_doktor_fix(
            state_root,
            settings_path,
            dry_run=bool(getattr(args, "onizle", False)),
            clean_legacy_rules=bool(
                getattr(args, "eski_kurallari_temizle", False)
            ),
        )
        if getattr(args, "json", False):
            print(json.dumps(fix_res, indent=2, ensure_ascii=False))
        else:
            print(_format_doktor_fix_report(fix_res))
        sys.exit(0 if fix_res["doktor"]["ok"] else 1)

    report = run_doktor_checks(state_root, settings_path)
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(0 if report["ok"] else 1)

    is_en = mesajlar.get_lang() == "en"

    def _mark(ok: bool) -> str:
        return "OK" if ok else "MISSING" if is_en else "EKSİK"

    ver_info = report.get("baton_surum") or {}
    if ver_info:
        ver_lbl = "WARN" if ver_info.get("status") == "warn" else "OK"
        ver_key = "version" if is_en else "baton"
        print(f"[{ver_lbl}] {ver_key}: {ver_info.get('detail', '')}")
    print(
        f"[{'OK' if report['python']['ok'] else 'ERR'}] python: {report['python']['version']}"
    )
    agy_info = report["agy"]
    agy_tail = agy_info["path"] or (ortam.get_agy_binary() + " not found")
    print(
        f"[{_mark(agy_info['ok'])}] agy: {agy_tail} (cache: {agy_info['cached_models']})"
    )
    if agy_info.get("cache_stale"):
        age_h = agy_info.get("cache_age_hours")
        if is_en:
            print(
                f"[WARN] models_cache: stale ({age_h}h > 24h) -> baton models --refresh"
            )
        else:
            print(
                f"[WARN] models_cache: bayat ({age_h}sa > 24sa) -> baton modeller --yenile"
            )
    quota_brief = kota.format_quota_brief(report.get("quota"))
    if quota_brief:
        q_5h = (report.get("quota") or {}).get("gemini_5h")
        thresh = kota.get_quota_warn_threshold()
        q_lbl = (
            "WARN"
            if (q_5h is not None and thresh > 0 and float(q_5h) < thresh)
            else "OK"
        )
        print(f"[{q_lbl}] quota: {quota_brief}")
    cl_info = report["claude"]
    print(f"[{_mark(cl_info['ok'])}] claude: {cl_info['path'] or 'not found'}")
    st_info = report["settings"]
    if st_info["ok"]:
        st_lbl = "OK"
        st_detail = (
            f"{st_info['path']} ({st_info['allow_rules']} allow rules)"
            if is_en
            else f"{st_info['path']} ({st_info['allow_rules']} izin kuralı)"
        )
    else:
        st_lbl = "ERR"
        st_detail = f"{st_info['path']} (invalid JSON: {st_info['error']})"
    print(f"[{st_lbl}] settings: {st_detail}")
    agy_cfg_info = report.get("agy_config") or {}
    if agy_cfg_info.get("exists") and not agy_cfg_info.get("ok"):
        print(
            f"[ERR] agy_config: {agy_cfg_info['path']} (invalid JSON: {agy_cfg_info['error']})"
        )
    for item in report.get("legacy_unsandboxed_rules") or []:
        rules_txt = ", ".join(item.get("rules") or [])
        if is_en:
            print(
                f"[WARN] legacy unsandboxed rules in {item['path']}: {rules_txt}"
            )
        else:
            print(
                f"[WARN] geçersiz legacy unsandboxed kuralları ({item['path']}): {rules_txt}"
            )
    db_info = report["kopru_db"]
    if not db_info.get("ok", True):
        print(f"[ERR] kopru_db: {db_info['path']} ({db_info.get('error')})")
    elif is_en:
        print(
            f"[{'OK' if db_info['exists'] else 'NEW'}] kopru_db: {db_info['path']} "
            f"(pending questions: {db_info['pending_questions']}, unread: {db_info['unread_messages']})"
        )
    else:
        print(
            f"[{'OK' if db_info['exists'] else 'YENİ'}] kopru_db: {db_info['path']} "
            f"(bekleyen soru: {db_info['pending_questions']}, okunmamış mesaj: {db_info['unread_messages']})"
        )
    orphans = db_info.get("orphaned_questions") or []
    if orphans:
        tags = ", ".join(
            f"{o.get('etiket') or '?'}#{o.get('id')}" for o in orphans[:5]
        )
        if is_en:
            print(
                f"[WARN] kopru_db: {len(orphans)} orphaned pending question(s) for non-running task(s): {tags}"
            )
        else:
            print(
                f"[WARN] kopru_db: çalışmayan görev(ler) için {len(orphans)} yetim bekleyen soru: {tags}"
            )
    for key in ("mcp_agy", "mcp_claude"):
        info = report[key]
        if info["ok"]:
            print(f"[OK] {key}: registered" if is_en else f"[OK] {key}: kayıtlı")
        elif info.get("registered") and info.get("stale_paths"):
            stale_txt = ", ".join(info["stale_paths"])
            if is_en:
                print(
                    f"[WARN] {key}: stale command/script path ({stale_txt}) -> {info['hint']}"
                )
            else:
                print(
                    f"[WARN] {key}: geçersiz/eski komut veya betik yolu ({stale_txt}) -> {info['hint']}"
                )
        else:
            print(f"[{'OPT' if is_en else 'OPS'}] {key}: -> {info['hint']}")
    cfg_info = report.get("config") or {}
    if cfg_info.get("error"):
        print(f"[ERR] config: {cfg_info['error']}")
    elif cfg_info.get("path"):
        print(f"[OK] config: {cfg_info['path']}")
    sys.exit(0 if report["ok"] else 1)
