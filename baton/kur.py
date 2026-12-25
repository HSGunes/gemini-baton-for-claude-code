"""Cross-platform zero-friction onboarding for Baton Relay (baton kur / setup)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from typing import Any

from baton import _platform, doktor, hooks, mesajlar, ortam, yapilandirma
import baton_kopru

STARTER_CONFIG: dict[str, Any] = {
    "model": "neon",
    "worktree": True,
    "kopru": True,
    "hareketsiz_sure": 180,
}

_AGY_MCP_ADD_ARGS: tuple[str, ...] = (
    "mcp",
    "add",
    "baton",
    "--",
    "baton",
    "mcp",
    "--rol",
    "gemini",
)
_CLAUDE_MCP_ADD_ARGS: tuple[str, ...] = (
    "mcp",
    "add",
    "-s",
    "user",
    "baton",
    "--",
    "baton",
    "mcp",
    "--rol",
    "claude",
)
_MCP_SUBPROCESS_TIMEOUT = 15.0


def _atomic_write_json_file(target_path: str, data: dict[str, Any]) -> None:
    """Write JSON atomically with trailing newline via _platform.atomic_replace."""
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


def _configure_mcp_step(
    *,
    mcp_info: dict[str, Any],
    binary_name: str,
    display_bin: str,
    mcp_args: tuple[str, ...],
    dry_run: bool,
) -> dict[str, Any]:
    """Check or register the Baton MCP server for agy or claude."""
    planned_cmd = [display_bin, *mcp_args]
    hint = str(mcp_info.get("hint") or " ".join(planned_cmd))

    if mcp_info.get("registered") and mcp_info.get("ok"):
        return {
            "status": "already_ok",
            "config_path": mcp_info.get("config_path"),
            "command": None,
        }

    resolved_bin = (
        _platform.find_executable(binary_name) if binary_name else None
    )
    if not resolved_bin:
        return {
            "status": "skipped_missing_binary",
            "binary": binary_name,
            "command": planned_cmd,
            "hint": hint,
        }

    if dry_run:
        return {
            "status": "would_configure",
            "binary": resolved_bin,
            "command": planned_cmd,
            "hint": hint,
        }

    exec_cmd = [*_platform.resolve_exec_cmd(resolved_bin), *mcp_args]
    try:
        proc = subprocess.run(
            exec_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_MCP_SUBPROCESS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "failed",
            "binary": resolved_bin,
            "command": planned_cmd,
            "error": f"timeout after {int(_MCP_SUBPROCESS_TIMEOUT)}s",
            "hint": hint,
        }
    except OSError as e:
        return {
            "status": "failed",
            "binary": resolved_bin,
            "command": planned_cmd,
            "error": str(e),
            "hint": hint,
        }

    if proc.returncode == 0:
        return {
            "status": "configured",
            "binary": resolved_bin,
            "command": planned_cmd,
            "stdout": (proc.stdout or "").strip() or None,
        }

    err_detail = (proc.stderr or proc.stdout or "").strip() or (
        f"exit code {proc.returncode}"
    )
    return {
        "status": "failed",
        "binary": resolved_bin,
        "command": planned_cmd,
        "returncode": proc.returncode,
        "error": err_detail,
        "hint": hint,
    }


def _configure_hooks_step(
    *,
    hooks_scope: str | None,
    project_dir: str | None,
    dry_run: bool,
) -> dict[str, Any]:
    """Optionally preview or install Baton-managed Claude Code lifecycle hooks."""
    if not hooks_scope:
        return {"status": "skipped"}
    norm_scope = str(hooks_scope).strip().lower()
    if norm_scope not in ("user", "project"):
        return {
            "status": "failed",
            "scope": hooks_scope,
            "error": f"Unknown hooks scope: {hooks_scope}",
        }
    try:
        target_path = hooks.resolve_settings_path(
            norm_scope, project_dir=project_dir
        )
        if dry_run:
            st = hooks.status_hooks(target_path)
            if st.get("all_installed"):
                return {
                    "status": "already_ok",
                    "scope": norm_scope,
                    "path": st["path"],
                    "installed": list(st["installed"]),
                }
            return {
                "status": "would_install",
                "scope": norm_scope,
                "path": st["path"],
                "installed": list(st["installed"]),
                "missing": list(st["missing"]),
            }

        res = hooks.install_hooks(
            target_path, script_path=ortam.get_cli_entrypoint()
        )
        return {
            "status": "installed",
            "scope": norm_scope,
            "path": res["path"],
            "installed": list(res["installed"]),
        }
    except (ValueError, OSError) as e:
        return {
            "status": "failed",
            "scope": norm_scope,
            "error": str(e),
        }


def _configure_starter_config_step(
    *,
    init_config: bool,
    project_dir: str | None,
    dry_run: bool,
) -> dict[str, Any]:
    """Optionally create a safe starter .baton.json without ever overwriting existing files."""
    if not init_config:
        return {"status": "skipped"}

    base_dir = (
        os.path.abspath(ortam._expand_user(project_dir))
        if project_dir
        else os.path.abspath(os.getcwd())
    )
    cfg_path = os.path.join(base_dir, yapilandirma.CONFIG_FILENAME)
    if os.path.exists(cfg_path):
        return {
            "status": "already_exists",
            "path": cfg_path,
        }

    starter = dict(STARTER_CONFIG)
    try:
        yapilandirma.normalize_project_config(starter, base_dir)
    except ValueError as e:
        return {
            "status": "failed",
            "path": cfg_path,
            "error": str(e),
        }

    if dry_run:
        return {
            "status": "would_create",
            "path": cfg_path,
            "config": starter,
        }

    try:
        _atomic_write_json_file(cfg_path, starter)
    except OSError as e:
        return {
            "status": "failed",
            "path": cfg_path,
            "error": str(e),
        }

    return {
        "status": "created",
        "path": cfg_path,
        "config": starter,
    }


def run_setup(
    state_root: str,
    settings_path: str,
    *,
    dry_run: bool = False,
    hooks_scope: str | None = None,
    project_dir: str | None = None,
    init_config: bool = False,
) -> dict[str, Any]:
    """Run idempotent cross-platform Baton setup without touching settings.json permissions."""
    initial_doktor = doktor.run_doktor_checks(state_root, settings_path)
    steps: dict[str, dict[str, Any]] = {}

    steps["mcp_agy"] = _configure_mcp_step(
        mcp_info=initial_doktor.get("mcp_agy") or {},
        binary_name=ortam.get_agy_binary(),
        display_bin="agy",
        mcp_args=_AGY_MCP_ADD_ARGS,
        dry_run=dry_run,
    )
    steps["mcp_claude"] = _configure_mcp_step(
        mcp_info=initial_doktor.get("mcp_claude") or {},
        binary_name=baton_kopru.get_claude_binary(),
        display_bin="claude",
        mcp_args=_CLAUDE_MCP_ADD_ARGS,
        dry_run=dry_run,
    )
    steps["hooks"] = _configure_hooks_step(
        hooks_scope=hooks_scope,
        project_dir=project_dir,
        dry_run=dry_run,
    )
    steps["config"] = _configure_starter_config_step(
        init_config=init_config,
        project_dir=project_dir,
        dry_run=dry_run,
    )

    final_doktor = doktor.run_doktor_checks(state_root, settings_path)
    ok = all(step.get("status") != "failed" for step in steps.values())
    return {
        "ok": ok,
        "dry_run": bool(dry_run),
        "steps": steps,
        "doktor": final_doktor,
    }


def format_setup_report(result: dict[str, Any]) -> str:
    """Format a concise bilingual (TR/EN) human-readable setup summary."""
    is_en = mesajlar.get_lang() == "en"
    dry_run = bool(result.get("dry_run"))
    steps = result.get("steps") or {}
    lines: list[str] = []

    if dry_run:
        lines.append(
            "=== Baton Setup (dry-run) ==="
            if is_en
            else "=== Baton Kurulum (önizleme) ==="
        )
    else:
        lines.append("=== Baton Setup ===" if is_en else "=== Baton Kurulum ===")

    for key in ("mcp_agy", "mcp_claude"):
        step = steps.get(key) or {}
        st = step.get("status", "skipped")
        cmd_list = step.get("command")
        cmd_str = (
            _platform.format_shell_cmd(cmd_list)
            if isinstance(cmd_list, list) and cmd_list
            else ""
        )
        if st == "already_ok":
            cfg = step.get("config_path") or ""
            tail = f" ({cfg})" if cfg else ""
            lines.append(
                f"[OK] {key}: already registered{tail}"
                if is_en
                else f"[OK] {key}: zaten kayıtlı{tail}"
            )
        elif st == "configured":
            lines.append(
                f"[OK] {key}: registered"
                if is_en
                else f"[OK] {key}: kaydedildi"
            )
        elif st == "would_configure":
            lines.append(
                f"[PLAN] {key}: would run `{cmd_str}`"
                if is_en
                else f"[PLAN] {key}: çalıştırılacak `{cmd_str}`"
            )
        elif st == "skipped_missing_binary":
            bin_name = step.get("binary") or key
            lines.append(
                f"[SKIP] {key}: binary not found ({bin_name})"
                if is_en
                else f"[ATLA] {key}: ikili bulunamadı ({bin_name})"
            )
        elif st == "failed":
            err = step.get("error") or "unknown error"
            hint = step.get("hint") or ""
            hint_tail = f" -> {hint}" if hint else ""
            lines.append(f"[ERR] {key}: {err}{hint_tail}")
        else:
            lines.append(
                f"[SKIP] {key}: skipped"
                if is_en
                else f"[ATLA] {key}: atlandı"
            )

    h_step = steps.get("hooks") or {}
    h_st = h_step.get("status", "skipped")
    h_path = h_step.get("path") or ""
    if h_st == "already_ok":
        lines.append(
            f"[OK] hooks: already installed ({h_path})"
            if is_en
            else f"[OK] hooks: zaten kurulu ({h_path})"
        )
    elif h_st == "installed":
        ev = ", ".join(h_step.get("installed") or [])
        lines.append(
            f"[OK] hooks: installed ({h_path}): {ev}"
            if is_en
            else f"[OK] hooks: kuruldu ({h_path}): {ev}"
        )
    elif h_st == "would_install":
        missing = ", ".join(h_step.get("missing") or [])
        lines.append(
            f"[PLAN] hooks: would install into {h_path} ({missing})"
            if is_en
            else f"[PLAN] hooks: kurulacak {h_path} ({missing})"
        )
    elif h_st == "failed":
        lines.append(f"[ERR] hooks: {h_step.get('error') or 'failed'}")
    else:
        lines.append(
            "[SKIP] hooks: not requested (use --hooks project|user)"
            if is_en
            else "[ATLA] hooks: istenmedi (--hooks project|user ile etkinleştirilebilir)"
        )

    c_step = steps.get("config") or {}
    c_st = c_step.get("status", "skipped")
    c_path = c_step.get("path") or ""
    if c_st == "already_exists":
        lines.append(
            f"[OK] config: already exists, kept untouched ({c_path})"
            if is_en
            else f"[OK] config: zaten var, dokunulmadı ({c_path})"
        )
    elif c_st == "created":
        lines.append(
            f"[OK] config: created starter config ({c_path})"
            if is_en
            else f"[OK] config: başlangıç yapılandırması oluşturuldu ({c_path})"
        )
    elif c_st == "would_create":
        lines.append(
            f"[PLAN] config: would create starter config ({c_path})"
            if is_en
            else f"[PLAN] config: başlangıç yapılandırması oluşturulacak ({c_path})"
        )
    elif c_st == "failed":
        lines.append(f"[ERR] config: {c_step.get('error') or 'failed'}")
    else:
        lines.append(
            "[SKIP] config: not requested (use --config to create .baton.json)"
            if is_en
            else "[ATLA] config: istenmedi (.baton.json için --config kullanın)"
        )

    dok = result.get("doktor") or {}
    dok_ok = bool(dok.get("ok"))
    if is_en:
        lines.append(
            f"Health check (doktor): {'OK' if dok_ok else 'NEEDS ATTENTION'} "
            "(settings.json permissions untouched)"
        )
    else:
        lines.append(
            f"Sağlık denetimi (doktor): {'OK' if dok_ok else 'DİKKAT GEREKTİRİR'} "
            "(settings.json izinlerine dokunulmadı)"
        )

    return "\n".join(lines)


def cmd_kur(args: argparse.Namespace) -> None:
    """Baton kurulum ve MCP/hooks/config ilk ayar komut işleyicisi."""
    state_root = ortam.get_state_root()
    settings_path = ortam.get_settings_path()
    dry_run = bool(getattr(args, "onizle", False))
    raw_hooks = getattr(args, "hooks", None)
    hooks_scope = (
        str(raw_hooks).strip()
        if isinstance(raw_hooks, str) and raw_hooks.strip()
        else None
    )
    init_config = bool(getattr(args, "config", False))
    raw_dir = getattr(args, "dizin", None)
    project_dir = (
        str(raw_dir).strip()
        if isinstance(raw_dir, str) and raw_dir.strip()
        else None
    )

    result = run_setup(
        state_root,
        settings_path,
        dry_run=dry_run,
        hooks_scope=hooks_scope,
        project_dir=project_dir,
        init_config=init_config,
    )
    if getattr(args, "json", False):
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(format_setup_report(result))
    sys.exit(0 if result["ok"] else 1)
