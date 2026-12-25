"""Directory-safe Claude Code hooks installer & event runner (baton hooks / _hook)."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from typing import Any

from baton import _platform, denetle, izinler, kota, ortam, worktree
import baton_kopru

MANAGED_FLAG = "--baton-managed"
HOOK_EVENTS: tuple[str, ...] = ("SessionStart", "SubagentStop", "PostToolUse")
_ARCHIVE_SUFFIX_RE = re.compile(r"\.\d{8}-\d{6}(?:-\d+)?$")
_SUBAGENT_RECENT_WINDOW_S = 180.0
_DEFAULT_STDIN_MAX_BYTES = 65536
_PRE_WRITE_STDIN_MAX_BYTES = 16 * 1024 * 1024


def _expand_user(path: str) -> str:
    if path == "~":
        return _platform.get_home_dir()
    if path.startswith("~/") or (os.sep != "/" and path.startswith(f"~{os.sep}")):
        return os.path.join(_platform.get_home_dir(), path[2:])
    return os.path.expanduser(path)


def resolve_settings_path(
    scope: str = "project",
    *,
    project_dir: str | None = None,
    user_home: str | None = None,
) -> str:
    """Resolve Claude Code settings path for 'project' or 'user' scope."""
    norm_scope = (scope or "project").strip().lower()
    if norm_scope == "user":
        base = (
            os.path.abspath(_expand_user(user_home))
            if user_home
            else os.path.abspath(_platform.get_home_dir())
        )
        return os.path.join(base, ".claude", "settings.json")
    if norm_scope == "project":
        base = (
            os.path.abspath(_expand_user(project_dir))
            if project_dir
            else os.getcwd()
        )
        return os.path.join(base, ".claude", "settings.local.json")
    raise ValueError(f"Unknown hooks scope: {scope}")


def _build_hook_command(script_path: str, event_slug: str) -> str:
    return _platform.format_shell_cmd(
        [
            sys.executable,
            os.path.abspath(script_path),
            "_hook",
            event_slug,
            MANAGED_FLAG,
        ]
    )


def _build_managed_entries(script_path: str) -> dict[str, dict[str, Any]]:
    return {
        "SessionStart": {
            "hooks": [
                {
                    "type": "command",
                    "command": _build_hook_command(script_path, "session-start"),
                    "timeout": 5,
                }
            ]
        },
        "SubagentStop": {
            "matcher": "(?:baton-relay:)?ajan-yonetici",
            "hooks": [
                {
                    "type": "command",
                    "command": _build_hook_command(script_path, "subagent-stop"),
                    "timeout": 15,
                }
            ],
        },
        "PostToolUse": {
            "matcher": "Bash",
            "hooks": [
                {
                    "type": "command",
                    "command": _build_hook_command(script_path, "post-bash"),
                    "async": True,
                    "timeout": 5,
                }
            ],
        },
    }


def _is_managed_hook_item(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    cmd = item.get("command")
    return isinstance(cmd, str) and "_hook" in cmd and MANAGED_FLAG in cmd


def _strip_managed_from_event_list(
    entries: Any,
) -> tuple[list[Any], int]:
    """Remove only Baton-managed hook items from an event list; preserve all user entries."""
    if not isinstance(entries, list):
        return [], 0
    cleaned: list[Any] = []
    removed = 0
    for group in entries:
        if not isinstance(group, dict):
            cleaned.append(group)
            continue
        inner = group.get("hooks")
        if not isinstance(inner, list):
            cleaned.append(group)
            continue
        kept_inner = []
        for item in inner:
            if _is_managed_hook_item(item):
                removed += 1
            else:
                kept_inner.append(item)
        if kept_inner:
            new_group = dict(group)
            new_group["hooks"] = kept_inner
            cleaned.append(new_group)
        elif not inner:
            cleaned.append(group)
    return cleaned, removed


def _read_settings_json(settings_path: str) -> dict[str, Any]:
    if not os.path.isfile(settings_path):
        return {}
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ValueError(f"Invalid settings JSON ({settings_path}): {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"Settings root must be a JSON object: {settings_path}")
    return data


def _atomic_write_settings(settings_path: str, data: dict[str, Any]) -> None:
    parent = os.path.dirname(os.path.abspath(settings_path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".settings.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        _platform.atomic_replace(tmp_path, settings_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def install_hooks(
    settings_path: str, *, script_path: str | None = None
) -> dict[str, Any]:
    """Idempotently install Baton-managed hooks into a Claude Code settings JSON file."""
    eff_script = os.path.abspath(script_path or ortam.get_cli_entrypoint())
    parent = os.path.dirname(os.path.abspath(settings_path))
    os.makedirs(parent, exist_ok=True)
    with ortam.file_lock(f"{settings_path}.lock"):
        data = _read_settings_json(settings_path)
        raw_hooks = data.get("hooks")
        if raw_hooks is None:
            hooks_map: dict[str, Any] = {}
        elif isinstance(raw_hooks, dict):
            hooks_map = dict(raw_hooks)
        else:
            raise ValueError(f"'hooks' field must be a JSON object: {settings_path}")

        managed = _build_managed_entries(eff_script)
        for event_name, entry in managed.items():
            kept, _ = _strip_managed_from_event_list(hooks_map.get(event_name, []))
            kept.append(entry)
            hooks_map[event_name] = kept

        data["hooks"] = hooks_map
        _atomic_write_settings(settings_path, data)
    return {
        "ok": True,
        "path": settings_path,
        "installed": list(HOOK_EVENTS),
    }


def status_hooks(settings_path: str) -> dict[str, Any]:
    """Inspect which Baton-managed hooks are installed in settings_path."""
    exists = os.path.isfile(settings_path)
    if not exists:
        return {
            "exists": False,
            "path": settings_path,
            "installed": [],
            "missing": list(HOOK_EVENTS),
            "all_installed": False,
        }
    data = _read_settings_json(settings_path)
    hooks_map = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    installed: list[str] = []
    missing: list[str] = []
    for event_name in HOOK_EVENTS:
        entries = hooks_map.get(event_name, [])
        found = False
        if isinstance(entries, list):
            for group in entries:
                if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                    if any(_is_managed_hook_item(it) for it in group["hooks"]):
                        found = True
                        break
        if found:
            installed.append(event_name)
        else:
            missing.append(event_name)
    return {
        "exists": True,
        "path": settings_path,
        "installed": installed,
        "missing": missing,
        "all_installed": len(missing) == 0,
    }


def remove_hooks(settings_path: str) -> dict[str, Any]:
    """Remove only Baton-managed hooks from settings_path; preserve all user hooks."""
    if not os.path.isfile(settings_path):
        return {"ok": True, "path": settings_path, "removed": 0}
    with ortam.file_lock(f"{settings_path}.lock"):
        if not os.path.isfile(settings_path):
            return {"ok": True, "path": settings_path, "removed": 0}
        data = _read_settings_json(settings_path)
        raw_hooks = data.get("hooks")
        if not isinstance(raw_hooks, dict):
            return {"ok": True, "path": settings_path, "removed": 0}

        hooks_map = dict(raw_hooks)
        total_removed = 0
        for event_name in list(hooks_map.keys()):
            kept, cnt = _strip_managed_from_event_list(hooks_map.get(event_name))
            total_removed += cnt
            if cnt > 0:
                if kept:
                    hooks_map[event_name] = kept
                else:
                    hooks_map.pop(event_name, None)

        if total_removed > 0:
            if hooks_map:
                data["hooks"] = hooks_map
            else:
                data.pop("hooks", None)
            _atomic_write_settings(settings_path, data)
    return {"ok": True, "path": settings_path, "removed": total_removed}


def _read_optional_stdin(
    stdin_text: str | None, *, max_bytes: int = _DEFAULT_STDIN_MAX_BYTES
) -> tuple[str, bool]:
    cap = max(1, int(max_bytes))
    if stdin_text is not None:
        if (
            len(stdin_text) > cap
            or len(stdin_text.encode("utf-8", errors="replace")) > cap
        ):
            return stdin_text[:cap], True
        return stdin_text, False
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return "", False
        data = sys.stdin.read(cap + 1)
    except Exception:
        return "", False
    if len(data) > cap or len(data.encode("utf-8", errors="replace")) > cap:
        return data[:cap], True
    return data, False


def _handle_session_start(state_root: str) -> tuple[int, str, str]:
    lines: list[str] = []
    running: list[str] = []
    if os.path.isdir(state_root):
        for entry in sorted(os.listdir(state_root)):
            if _ARCHIVE_SUFFIX_RE.search(entry):
                continue
            tdir = os.path.join(state_root, entry)
            if not os.path.isdir(tdir):
                continue
            meta = ortam.load_meta(tdir)
            if not meta:
                continue
            if ortam.effective_task_status(meta) == "calisiyor":
                running.append(entry)
    if running:
        lines.append(f"[baton] Active tasks ({len(running)}): {', '.join(running[:8])}")

    db_path = baton_kopru.get_kopru_db_path(state_root)
    if os.path.isfile(db_path):
        try:
            pending = baton_kopru.bekleyen_sorulari_getir(db_path)
            if pending:
                tags = sorted({str(q.get("etiket") or "-") for q in pending})
                lines.append(
                    f"[baton] Pending live questions ({len(pending)}): {', '.join(tags)}"
                )
        except Exception:
            pass

    q_info = kota.fetch_agy_quota(state_root, cache_only=True)
    if isinstance(q_info, dict):
        q_5h = q_info.get("gemini_5h")
        thresh = kota.get_quota_warn_threshold()
        if q_5h is not None and thresh > 0 and float(q_5h) < thresh:
            lines.append(
                f"[baton] Low Gemini quota: {kota.format_quota_brief(q_info)}"
            )

    return 0, ("\n".join(lines) + "\n" if lines else ""), ""


def _parse_hook_payload(payload_text: str) -> dict[str, Any] | None:
    if not payload_text or not payload_text.strip():
        return None
    try:
        obj = json.loads(payload_text)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def _extract_tags_from_payload(
    payload_obj: dict[str, Any] | None, state_root: str
) -> list[str]:
    if not isinstance(payload_obj, dict):
        return []
    found: list[str] = []
    for key in ("etiket", "tag", "task_tag"):
        val = payload_obj.get(key)
        if not isinstance(val, str) or not val.strip():
            continue
        cand = val.strip()
        try:
            ortam.validate_etiket(cand, state_root)
        except ValueError:
            continue
        if cand not in found:
            found.append(cand)
    return found


def _handle_subagent_stop(state_root: str, stdin_text: str) -> tuple[int, str, str]:
    if not os.path.isdir(state_root):
        return 0, "", ""
    payload_obj = _parse_hook_payload(stdin_text)
    if isinstance(payload_obj, dict) and payload_obj.get("stop_hook_active") is True:
        return 0, "", ""
    now = time.time()
    explicit_tags = _extract_tags_from_payload(payload_obj, state_root)
    candidates: list[tuple[str, str, dict[str, Any]]] = []

    if explicit_tags:
        for tag in explicit_tags:
            try:
                tdir = ortam.validate_etiket(tag, state_root)
            except ValueError:
                continue
            meta = ortam.load_meta(tdir) if os.path.isdir(tdir) else None
            if meta and ortam.effective_task_status(meta) != "calisiyor":
                candidates.append((tag, tdir, meta))
    else:
        for entry in sorted(os.listdir(state_root)):
            if _ARCHIVE_SUFFIX_RE.search(entry):
                continue
            tdir = os.path.join(state_root, entry)
            meta_path = os.path.join(tdir, "meta.json")
            if not os.path.isfile(meta_path):
                continue
            try:
                if (now - os.path.getmtime(meta_path)) > _SUBAGENT_RECENT_WINDOW_S:
                    continue
            except OSError:
                continue
            meta = ortam.load_meta(tdir)
            if not meta or ortam.effective_task_status(meta) == "calisiyor":
                continue
            candidates.append((entry, tdir, meta))

    high_warnings: list[str] = []
    for tag, tdir, meta in candidates:
        try:
            diff_res = worktree.collect_task_diff(meta, tdir, stat_only=False)
            if diff_res.get("error") or not diff_res.get("has_changes"):
                continue
            audit = denetle.audit_task_diff(meta, diff_res)
            for b in audit.get("bulgular") or []:
                if b.get("seviye") == "yuksek":
                    high_warnings.append(
                        f"[baton audit:{tag}] {b.get('tur')}: {b.get('mesaj')}"
                    )
        except Exception:
            continue

    if high_warnings:
        return 2, "", "\n".join(high_warnings) + "\n"
    return 0, "", ""


def _handle_post_bash(state_root: str) -> tuple[int, str, str]:
    db_path = baton_kopru.get_kopru_db_path(state_root)
    if not os.path.isfile(db_path):
        return 0, "", ""
    try:
        pending = baton_kopru.bekleyen_sorulari_getir(db_path)
    except Exception:
        return 0, "", ""
    if not pending:
        return 0, "", ""
    q = pending[0]
    tag = str(q.get("etiket") or "-")
    qid = str(q.get("id") or "")
    msg = (
        f"[baton] Live question pending ({len(pending)}) from '{tag}' "
        f"(id={qid}): baton yanitla {tag} -m \"...\"\n"
    )
    return 0, msg, ""


def _handle_gemini_pre_write(
    state_root: str,
    etiket: str,
    stdin_text: str,
    *,
    truncated: bool = False,
) -> tuple[int, str, str]:
    """Fail-closed scope & secret guard before Gemini writes/edits a file."""
    tag = (etiket or "").strip()
    label = tag or "unknown"
    try:
        if truncated:
            return (
                2,
                "",
                f"[baton-guard:{label}] Write payload exceeded stdin limit and was blocked.\n",
            )
        if not stdin_text or not stdin_text.strip():
            return (
                2,
                "",
                f"[baton-guard:{label}] Empty pre-write payload blocked (fail-closed).\n",
            )
        payload_obj = _parse_hook_payload(stdin_text)
        if not isinstance(payload_obj, dict):
            return (
                2,
                "",
                f"[baton-guard:{label}] Malformed pre-write JSON payload blocked (fail-closed).\n",
            )
        tool_in = (
            payload_obj.get("tool_input")
            if isinstance(payload_obj.get("tool_input"), dict)
            else payload_obj
        )

        if tag:
            try:
                tdir = ortam.validate_etiket(tag, state_root)
            except ValueError as e:
                return (
                    2,
                    "",
                    f"[baton-guard:{tag}] Invalid task tag blocked write: {e}\n",
                )
            meta = ortam.load_meta(tdir) if os.path.isdir(tdir) else None
            if not isinstance(meta, dict):
                return (
                    2,
                    "",
                    f"[baton-guard:{tag}] Task metadata missing/unreadable; write blocked.\n",
                )

            target_path = ""
            for k in ("Path", "path", "file_path", "TargetFile", "target_file"):
                v = tool_in.get(k)
                if isinstance(v, str) and v.strip():
                    target_path = v.strip()
                    break
            if not target_path:
                return (
                    2,
                    "",
                    f"[baton-guard:{tag}] Missing target path in write payload; blocked.\n",
                )
            if "\x00" in target_path:
                return (
                    2,
                    "",
                    f"[baton-guard:{tag}] Invalid NUL byte in target path; blocked.\n",
                )

            allowed_raw = meta.get("yaz") or []
            if not isinstance(allowed_raw, list):
                return (
                    2,
                    "",
                    f"[baton-guard:{tag}] Invalid --yaz metadata; write blocked.\n",
                )
            allowed_dirs: list[str] = []
            for d in allowed_raw:
                if isinstance(d, str) and d.strip():
                    if "\x00" in d:
                        return (
                            2,
                            "",
                            f"[baton-guard:{tag}] Invalid NUL byte in --yaz metadata; write blocked.\n",
                        )
                    allowed_dirs.append(
                        os.path.normcase(
                            os.path.realpath(
                                os.path.abspath(_expand_user(d.strip()))
                            )
                        )
                    )
            if not allowed_dirs:
                return (
                    2,
                    "",
                    f"[baton-guard:{tag}] Read-only task blocked write: {target_path}\n",
                )
            cand_real = os.path.normcase(
                os.path.realpath(os.path.abspath(_expand_user(target_path)))
            )
            if not any(izinler.path_covers(ad, cand_real) for ad in allowed_dirs):
                return (
                    2,
                    "",
                    f"[baton-guard:{tag}] Write outside --yaz scope blocked: {target_path}\n",
                )

        text_chunks: list[str] = []
        for ck in (
            "Content",
            "content",
            "Replacement",
            "replacement",
            "CodeContent",
            "new_string",
        ):
            cv = tool_in.get(ck)
            if isinstance(cv, str) and cv:
                text_chunks.append(cv)
        for ek in ("Edits", "edits"):
            edits_list = tool_in.get(ek)
            if isinstance(edits_list, list):
                for ed in edits_list:
                    if not isinstance(ed, dict):
                        continue
                    for rk in ("Replacement", "replacement", "new_string"):
                        rv = ed.get(rk)
                        if isinstance(rv, str) and rv:
                            text_chunks.append(rv)
        combined = "\n".join(text_chunks)
        if combined:
            for sec_label, pat in denetle._SECRET_PATTERNS:
                for m in pat.finditer(combined):
                    tok = m.group(1)
                    tok_low = tok.lower()
                    if any(pw in tok_low for pw in denetle._PLACEHOLDER_WORDS):
                        continue
                    return (
                        2,
                        "",
                        f"[baton-guard:{label}] Blocked possible {sec_label} secret in write payload.\n",
                    )
        return 0, "", ""
    except Exception as e:
        return (
            2,
            "",
            f"[baton-guard:{label}] Pre-write guard error (fail-closed): {e}\n",
        )


def _handle_gemini_stop(state_root: str, etiket: str) -> tuple[int, str, str]:
    """Run passive static audit on Gemini task stop (advisory by default, exit 2 when AJAN_GEMINI_STOP_STRICT=1)."""
    tag = (etiket or "").strip()
    if not tag:
        return 0, "", ""
    try:
        tdir = ortam.validate_etiket(tag, state_root)
    except ValueError:
        return 0, "", ""
    meta = ortam.load_meta(tdir) if os.path.isdir(tdir) else None
    if not meta:
        return 0, "", ""
    try:
        diff_res = worktree.collect_task_diff(meta, tdir, stat_only=False)
        if diff_res.get("error") or not diff_res.get("has_changes"):
            return 0, "", ""
        audit = denetle.audit_task_diff(meta, diff_res)
    except Exception:
        return 0, "", ""
    highs = [
        f"[baton-guard:{tag}] {b.get('tur')}: {b.get('mesaj')}"
        for b in (audit.get("bulgular") or [])
        if b.get("seviye") == "yuksek"
    ]
    if not highs:
        return 0, "", ""
    strict = os.environ.get("AJAN_GEMINI_STOP_STRICT", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    return (2 if strict else 0), "", "\n".join(highs) + "\n"


def run_hook_event(
    event: str,
    *,
    state_root: str | None = None,
    stdin_text: str | None = None,
    etiket: str = "",
) -> tuple[int, str, str]:
    """Execute a Baton-managed lifecycle hook (Claude Code or Gemini agy)."""
    eff_root = state_root or ortam.get_state_root()
    slug = (event or "").strip().lower()
    try:
        if slug == "session-start":
            return _handle_session_start(eff_root)
        if slug == "subagent-stop":
            payload, _ = _read_optional_stdin(stdin_text)
            return _handle_subagent_stop(eff_root, payload)
        if slug == "post-bash":
            return _handle_post_bash(eff_root)
        if slug == "gemini-pre-write":
            try:
                payload, truncated = _read_optional_stdin(
                    stdin_text, max_bytes=_PRE_WRITE_STDIN_MAX_BYTES
                )
                return _handle_gemini_pre_write(
                    eff_root, etiket, payload, truncated=truncated
                )
            except Exception as e:
                tag = (etiket or "").strip() or "unknown"
                return (
                    2,
                    "",
                    f"[baton-guard:{tag}] Pre-write guard error (fail-closed): {e}\n",
                )
        if slug == "gemini-stop":
            return _handle_gemini_stop(eff_root, etiket)
    except Exception:
        return 0, "", ""
    return 0, "", ""
