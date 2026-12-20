"""Environment, permission, cache, and MCP bridge health checks (baton doktor)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from typing import Any

from baton import katalog, kota, mesajlar, ortam, yapilandirma
import baton_kopru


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


def run_doktor_checks(state_root: str, settings_path: str) -> dict[str, Any]:
    """Kurulum, izin, önbellek ve MCP köprü sağlığını hızlı ve çevrimdışı denetler."""
    py_ok = sys.version_info >= (3, 10)
    py_ver = (
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    )

    agy_bin = ortam.get_agy_binary()
    agy_path = shutil.which(agy_bin) if agy_bin else None
    cache_path = os.path.join(state_root, katalog.MODELS_CACHE_FILENAME)
    cache_data = katalog._read_models_cache(cache_path)
    model_count = len(cache_data["models"]) if cache_data else 0

    claude_bin = baton_kopru.get_claude_binary()
    claude_path = shutil.which(claude_bin) if claude_bin else None

    settings_exists = os.path.isfile(settings_path)
    settings_valid = True
    allow_count = 0
    settings_err = ""
    if settings_exists:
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
        except Exception as e:
            settings_valid = False
            settings_err = str(e)

    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    db_exists = os.path.isfile(kopru_db)
    pending_q = 0
    unread_m = 0
    if db_exists:
        try:
            pending_q = len(baton_kopru.bekleyen_sorulari_getir(kopru_db))
            raw_unread = baton_kopru.mesajlari_oku(
                kopru_db,
                sadece_okunmamis=True,
                limit=200,
                okundu_isaretle=False,
            )
            # Okunmuş yayın mesajlarını (mesaj_okuma'da kaydı olanlar) hariç tut.
            unread_m = 0
            if raw_unread:
                import sqlite3 as _sq

                with _sq.connect(kopru_db, timeout=2.0) as _c:
                    read_bcast = {
                        int(r[0])
                        for r in _c.execute(
                            "SELECT DISTINCT mesaj_id FROM mesaj_okuma"
                        ).fetchall()
                    }
                unread_m = sum(
                    1
                    for m in raw_unread
                    if not (
                        m.get("alici") == "hepsi"
                        and int(m.get("id", 0)) in read_bcast
                    )
                )
        except Exception:
            pass

    home = os.path.expanduser("~")
    agy_mcp_paths = [
        os.path.join(home, ".gemini", "antigravity-cli", "mcp_config.json"),
        os.path.join(home, ".gemini", "config", "mcp_config.json"),
    ]
    mcp_agy_ok = any(_has_mcp_server(p, "baton") for p in agy_mcp_paths)
    claude_cfg = os.path.join(home, ".claude.json")
    mcp_claude_ok = _has_mcp_server(claude_cfg, "baton")

    cfg_path: str | None = None
    cfg_err: str | None = None
    try:
        cfg_path, _ = yapilandirma.find_project_config([])
    except ValueError as e:
        cfg_err = str(e)

    quota_info = kota.fetch_agy_quota(state_root) if agy_path else None
    core_ok = bool(py_ok and agy_path and settings_valid and cfg_err is None)
    return {
        "ok": core_ok,
        "python": {"ok": py_ok, "version": py_ver},
        "agy": {
            "ok": bool(agy_path),
            "path": agy_path,
            "cached_models": model_count,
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
        "config": {
            "ok": cfg_err is None,
            "path": cfg_path,
            "error": cfg_err,
        },
        "kopru_db": {
            "exists": db_exists,
            "path": kopru_db,
            "pending_questions": pending_q,
            "unread_messages": unread_m,
        },
        "mcp_agy": {
            "ok": mcp_agy_ok,
            "hint": "agy mcp add baton -- baton mcp --rol gemini",
        },
        "mcp_claude": {
            "ok": mcp_claude_ok,
            "hint": "claude mcp add -s user baton -- baton mcp --rol claude",
        },
    }


def cmd_doktor(args: argparse.Namespace) -> None:
    """Kurulum, izin, önbellek ve MCP köprü sağlığını raporlar."""
    state_root = ortam.get_state_root()
    settings_path = ortam.get_settings_path()
    report = run_doktor_checks(state_root, settings_path)
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(0 if report["ok"] else 1)

    is_en = mesajlar.get_lang() == "en"

    def _mark(ok: bool) -> str:
        return "OK" if ok else "MISSING" if is_en else "EKSİK"

    print(
        f"[{'OK' if report['python']['ok'] else 'ERR'}] python: {report['python']['version']}"
    )
    agy_info = report["agy"]
    agy_tail = agy_info["path"] or (ortam.get_agy_binary() + " not found")
    print(
        f"[{_mark(agy_info['ok'])}] agy: {agy_tail} (cache: {agy_info['cached_models']})"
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
    db_info = report["kopru_db"]
    if is_en:
        print(
            f"[{'OK' if db_info['exists'] else 'NEW'}] kopru_db: {db_info['path']} "
            f"(pending questions: {db_info['pending_questions']}, unread: {db_info['unread_messages']})"
        )
    else:
        print(
            f"[{'OK' if db_info['exists'] else 'YENİ'}] kopru_db: {db_info['path']} "
            f"(bekleyen soru: {db_info['pending_questions']}, okunmamış mesaj: {db_info['unread_messages']})"
        )
    for key in ("mcp_agy", "mcp_claude"):
        info = report[key]
        if info["ok"]:
            print(f"[OK] {key}: registered" if is_en else f"[OK] {key}: kayıtlı")
        else:
            print(f"[{'OPT' if is_en else 'OPS'}] {key}: -> {info['hint']}")
    cfg_info = report.get("config") or {}
    if cfg_info.get("error"):
        print(f"[ERR] config: {cfg_info['error']}")
    elif cfg_info.get("path"):
        print(f"[OK] config: {cfg_info['path']}")
    sys.exit(0 if report["ok"] else 1)
