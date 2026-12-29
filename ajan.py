#!/usr/bin/env python3
"""
ajan - Gemini (agy CLI) üzerinde alt ajan orkestrasyon aracı.
`baton/` paketinin geriye dönük uyumlu cephesi (facade) ve CLI giriş noktası.
"""

from __future__ import annotations

import os
import subprocess
import sys
import types
from typing import Any

import baton
from baton import (
    arastir,
    bekci,
    cli,
    denetle,
    doktor,
    gecmis,
    gorsel,
    guncelleme,
    hooks,
    istatistik,
    izinler,
    katalog,
    kota,
    kur,
    medya,
    mesajlar,
    ortam,
    rapor,
    sablon,
    toplu,
    worktree,
    yapilandirma,
)
import baton_kopru

_MODULE_EXPORTS: list[tuple[types.ModuleType, tuple[str, ...]]] = [
    (baton, ("__version__",)),
    (mesajlar, ("get_lang", "MESSAGES", "tr")),
    (
        ortam,
        (
            "ETIKET_RE",
            "get_state_root",
            "get_settings_path",
            "get_agy_binary",
            "get_extra_rules",
            "EFFORT_STALL_THRESHOLDS",
            "resolve_task_effort",
            "get_stall_threshold",
            "get_live_duration_seconds",
            "get_task_idle_seconds",
            "is_task_stalled",
            "get_cli_entrypoint",
            "file_lock",
            "_atomic_write_json",
            "is_pid_alive",
            "gorev_canli",
            "effective_task_status",
            "validate_etiket",
            "require_task_dir",
            "_record_bekci_pid",
            "_append_dogrulama_record",
            "_is_izle_active",
            "save_meta",
            "load_meta",
            "_require_agy_binary",
            "_find_parallel_write_overlaps",
        ),
    ),
    (
        katalog,
        (
            "PREFERRED_FAMILIES",
            "LEVEL_ORDER",
            "LEGACY_ALIASES",
            "MODEL_ALIASES",
            "DEFAULT_MODEL",
            "BUILTIN_MODELS",
            "MODELS_CACHE_FILENAME",
            "MODELS_CACHE_TTL",
            "_CATALOG_MEMO_TTL",
            "_CATALOG_MEMO",
            "MODEL_ID_RE",
            "GEMINI_MODEL_RE",
            "ORCHESTRATOR_RE",
            "_ORCH_PAREN_RE",
            "_ANSI_ESCAPE_RE",
            "parse_models_output",
            "fetch_models_from_agy",
            "_parse_version_tuple",
            "families",
            "build_aliases",
            "orchestrators",
            "build_orchestrator_aliases",
            "_read_models_cache",
            "cached_catalog_models",
            "load_catalog",
            "resolve_alias",
            "default_model",
            "resolve_model",
        ),
    ),
    (
        izinler,
        (
            "path_covers",
            "check_permissions",
            "add_permissions",
            "build_session_settings",
        ),
    ),
    (
        rapor,
        (
            "RAPOR_KEYS",
            "RAPOR_JSON_SCHEMA",
            "_IDLE_WAIT_RE",
            "extract_file_path",
            "extract_command",
            "is_write_tool",
            "is_command_tool",
            "build_workspace_listing",
            "build_gemini_md",
            "extract_rapor",
            "_is_benign_stderr_status",
            "get_last_error_from_log",
            "extract_result_error",
            "extract_denied_actions",
            "is_invalid_model_error",
            "extract_dogrulama_ozet",
            "extract_dogrulama_kesit",
            "_decode_output",
        ),
    ),
    (
        bekci,
        (
            "is_transient_503_error",
            "get_503_retry_config",
            "run_dogrulama_komut",
            "run_bekci",
        ),
    ),
    (doktor, ("_has_mcp_server", "run_doktor_checks", "cmd_doktor")),
    (
        worktree,
        (
            "WORKTREE_AUTO",
            "find_git_root",
            "git_head_sha",
            "git_dirty_files",
            "resolve_repo_for_task",
            "make_worktree_branch_name",
            "create_worktree",
            "repair_worktree",
            "remove_worktree",
            "remap_paths_to_worktree",
            "collect_task_diff",
            "collect_repo_diff",
            "create_round_checkpoint",
            "collect_round_diff",
            "rollback_worktree_to_round",
            "apply_worktree",
        ),
    ),
    (
        denetle,
        (
            "audit_task_diff",
            "format_audit",
        ),
    ),
    (
        yapilandirma,
        (
            "CONFIG_FILENAME",
            "normalize_project_config",
            "load_config_file",
            "find_project_config",
        ),
    ),
    (
        istatistik,
        (
            "format_compact_tokens",
            "classify_task_error",
            "collect_stats",
            "format_stats",
            "collect_claude_agents",
            "collect_dashboard_snapshot",
            "render_dashboard_frame",
            "watch_all_tasks",
        ),
    ),
    (
        kota,
        (
            "QUOTA_CACHE_FILENAME",
            "QUOTA_CACHE_TTL",
            "get_quota_warn_threshold",
            "fetch_agy_quota",
            "format_quota_brief",
        ),
    ),
    (
        hooks,
        (
            "resolve_settings_path",
            "install_hooks",
            "status_hooks",
            "remove_hooks",
            "run_hook_event",
        ),
    ),
    (
        toplu,
        (
            "load_plan",
            "normalize_plan",
            "validate_plan",
            "run_batch_plan",
        ),
    ),
    (
        cli,
        (
            "cmd_baslat",
            "calistir_devam",
            "cmd_devam",
            "cmd_dogrula",
            "cmd_durum",
            "wait_for_tasks",
            "cmd_bekle",
            "_print_report_error_details",
            "cmd_rapor",
            "cmd_diff",
            "cmd_denetle",
            "cmd_geri_al",
            "cmd_incele",
            "cmd_uygula",
            "cmd_istatistik",
            "cmd_izle",
            "cmd_iptal",
            "cmd_temizle",
            "cmd_sikistir",
            "cmd_izin_kontrol",
            "cmd_modeller",
            "cmd_yanitla",
            "cmd_mesaj",
            "cmd_pano",
            "cmd_claude",
            "cmd_mcp",
            "cmd_aktar",
            "cmd_hooks",
            "cmd_hook_internal",
            "cmd_toplu",
            "cmd_sunucu",
            "cmd_yonlendir",
            "cmd_gorsel",
            "cmd_kiyasla",
            "cmd_medya",
            "cmd_ses",
            "cmd_arastir",
            "cmd_surum",
            "main",
        ),
    ),
    (
        kur,
        (
            "STARTER_CONFIG",
            "run_setup",
            "format_setup_report",
            "cmd_kur",
        ),
    ),
    (
        gecmis,
        (
            "collect_history",
            "render_history_table",
            "export_telemetry",
            "cmd_gecmis",
            "cmd_disari_aktar",
        ),
    ),
    (
        sablon,
        (
            "list_templates",
            "load_template",
            "apply_template",
            "cmd_sablon",
        ),
    ),
    (
        gorsel,
        (
            "inspect_image",
            "validate_aspect_ratio",
            "get_agy_brain_dir",
            "build_image_brief",
            "convert_image_format",
            "resolve_revision_output_path",
            "deliver_generated_images",
            "prepare_gorsel_config",
            "format_gorsel_summary",
            "build_comparison_sheet",
            "prepare_kiyasla_configs",
            "format_compare_summary",
        ),
    ),
    (
        medya,
        (
            "detect_audio_container_issue",
            "normalize_audio_files",
            "classify_media_file",
            "validate_time_range",
            "validate_page_range",
            "validate_fps",
            "validate_resolution",
            "build_media_brief",
            "prepare_medya_config",
            "prepare_ses_config",
        ),
    ),
    (
        arastir,
        (
            "normalize_domain",
            "build_research_brief",
            "prepare_arastir_config",
        ),
    ),
    (
        guncelleme,
        (
            "parse_version",
            "is_prerelease",
            "is_newer_version",
            "is_update_check_disabled",
            "read_update_cache",
            "write_update_cache",
            "fetch_latest_release",
            "check_for_update",
            "format_update_notice",
            "maybe_notify_or_refresh",
        ),
    ),
]

_SYMBOL_OWNERS: dict[str, types.ModuleType] = {}
for _mod, _names in _MODULE_EXPORTS:
    for _name in _names:
        globals()[_name] = getattr(_mod, _name)
        _SYMBOL_OWNERS[_name] = _mod

__all__ = [
    "os",
    "subprocess",
    "baton_kopru",
    *list(_SYMBOL_OWNERS.keys()),
]


class _AjanFacade(types.ModuleType):
    """Monkeypatch'lerin (`monkeypatch.setattr(ajan, ...)`) alt modüllere de yansımasını sağlar."""

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        owner = _SYMBOL_OWNERS.get(name)
        if owner is not None:
            setattr(owner, name, value)

    def __delattr__(self, name: str) -> None:
        super().__delattr__(name)
        owner = _SYMBOL_OWNERS.get(name)
        if owner is not None and hasattr(owner, name):
            delattr(owner, name)


if __name__ != "__main__" and __name__ in sys.modules:
    _facade = _AjanFacade(__name__, __doc__)
    _facade.__dict__.update(globals())
    sys.modules[__name__] = _facade


if __name__ == "__main__":
    cli.main()
