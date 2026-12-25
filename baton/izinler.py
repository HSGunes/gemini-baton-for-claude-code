"""Permission checks, atomic settings.json updates, and session settings."""

from __future__ import annotations

from datetime import datetime
import json
import os
import shutil
import tempfile
from typing import Any

from baton import _platform, mesajlar


def _expand_user(path: str) -> str:
    if path == "~":
        return _platform.get_home_dir()
    if path.startswith("~/") or (os.sep != "/" and path.startswith(f"~{os.sep}")):
        return os.path.join(_platform.get_home_dir(), path[2:])
    return os.path.expanduser(path)


def path_covers(parent: str, child: str) -> bool:
    """parent dizininin child yolunu kapsayıp kapsamadığını symlink'leri çözerek kontrol eder."""
    if (
        not isinstance(parent, str)
        or not isinstance(child, str)
        or not parent.strip()
        or not child.strip()
        or "\x00" in parent
        or "\x00" in child
    ):
        return False
    try:
        parent_real = os.path.normcase(
            os.path.realpath(os.path.abspath(_expand_user(parent.strip())))
        )
        child_real = os.path.normcase(
            os.path.realpath(os.path.abspath(_expand_user(child.strip())))
        )
        return os.path.commonpath([parent_real, child_real]) == parent_real
    except (ValueError, OSError):
        return False


def _extract_path_rule_inner(rule: str, prefix: str) -> str | None:
    """write_file(...) / unsandboxed(...) kuralından boş ve NUL olmayan iç yolu çıkarır."""
    if not isinstance(rule, str):
        return None
    full_prefix = f"{prefix}("
    if not (rule.startswith(full_prefix) and rule.endswith(")")):
        return None
    inner = rule[len(full_prefix) : -1].strip()
    if prefix == "unsandboxed":
        if inner.startswith("write_file(") and inner.endswith(")"):
            inner = inner[len("write_file(") : -1].strip()
        elif inner.startswith("command(") and inner.endswith(")"):
            return None
    if not inner or "\x00" in inner:
        return None
    return inner


def _find_missing_rules(
    yaz_dirs: list[str], komut_list: list[str], allow_rules: list[str]
) -> list[str]:
    """Verilen allow_rules listesine göre eksik write_file/command kurallarını döner."""
    str_rules = [r for r in allow_rules if isinstance(r, str)]
    missing: list[str] = []

    # Yazma dizinleri kontrolü
    for d in yaz_dirs:
        if not isinstance(d, str) or not d.strip() or "\x00" in d:
            continue
        abs_d = os.path.abspath(_expand_user(d.strip()))
        covered = False
        for rule in str_rules:
            inner = _extract_path_rule_inner(rule, "write_file")
            if inner is None:
                continue
            rule_p = os.path.abspath(_expand_user(inner))
            if path_covers(rule_p, abs_d):
                covered = True
                break
        if not covered:
            missing.append(f"write_file({abs_d})")

    # Komut önekleri kontrolü
    for cmd in komut_list:
        if not isinstance(cmd, str) or not cmd.strip():
            continue
        cmd_str = cmd.strip()
        cmd_rule = f"command({cmd_str})"
        if cmd_rule not in str_rules:
            missing.append(cmd_rule)

    return missing


def check_permissions(
    yaz_dirs: list[str], komut_list: list[str], settings_path: str
) -> list[str]:
    """
    settings.json dosyasını denetler, eksik izin kurallarını döner.
    write_file kuralı dizin ve alt yollarını kapsar.
    command kuralı birebir eşleşmelidir.
    """
    allow_rules: list[str] = []
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                raw_perms = data.get("permissions")
                if isinstance(raw_perms, dict):
                    raw_allow = raw_perms.get("allow")
                    if isinstance(raw_allow, list):
                        allow_rules = [r for r in raw_allow if isinstance(r, str)]
        except Exception:
            allow_rules = []

    return _find_missing_rules(yaz_dirs, komut_list, allow_rules)


def add_permissions(missing_rules: list[str], settings_path: str) -> str:
    """
    Eksik kuralları settings.json dosyasına atomik olarak ekler.
    Öncesinde settings.json.bak-<zaman> yedeği oluşturur.
    """
    settings_dir = os.path.dirname(os.path.abspath(settings_path))
    try:
        os.makedirs(settings_dir, exist_ok=True)
    except OSError as e:
        raise ValueError(
            mesajlar.tr("err_settings_write", path=settings_path, err=e)
        ) from e

    data: dict[str, Any] = {}
    backup_path = ""
    from baton import ortam

    with ortam.file_lock(settings_path + ".lock"):
        if os.path.isfile(settings_path):
            # Önce ayrıştır: okunamayan dosya asla ezilmez (kullanıcının diğer ayarları kaybolur).
            try:
                with open(settings_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
            except (OSError, ValueError) as e:
                raise ValueError(
                    mesajlar.tr("err_settings_parse", path=settings_path, err=e)
                ) from e
            if not isinstance(loaded, dict):
                raise ValueError(
                    mesajlar.tr(
                        "err_settings_parse",
                        path=settings_path,
                        err="root is not an object",
                    )
                )
            data = loaded
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_path = f"{settings_path}.bak-{ts}"
            i = 1
            while os.path.exists(backup_path):
                backup_path = f"{settings_path}.bak-{ts}-{i}"
                i += 1
            try:
                shutil.copy2(settings_path, backup_path)
            except OSError as e:
                raise ValueError(
                    mesajlar.tr("err_settings_write", path=settings_path, err=e)
                ) from e

        if "permissions" not in data or not isinstance(data["permissions"], dict):
            data["permissions"] = {}
        if "allow" not in data["permissions"] or not isinstance(
            data["permissions"]["allow"], list
        ):
            data["permissions"]["allow"] = []

        for rule in missing_rules:
            if rule not in data["permissions"]["allow"]:
                data["permissions"]["allow"].append(rule)

        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(
                prefix=f"settings.json.{os.getpid()}.",
                suffix=".tmp",
                dir=settings_dir,
            )
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            _platform.atomic_replace(tmp_path, settings_path)
        except OSError as e:
            if tmp_path:
                try:
                    if os.path.exists(tmp_path):
                        os.unlink(tmp_path)
                except OSError:
                    pass
            raise ValueError(
                mesajlar.tr("err_settings_write", path=settings_path, err=e)
            ) from e
        except Exception:
            if tmp_path:
                try:
                    if os.path.exists(tmp_path):
                        os.unlink(tmp_path)
                except OSError:
                    pass
            raise

    return backup_path


def build_session_settings(
    yaz_dirs: list[str],
    komut_list: list[str],
    settings_path: str,
    *,
    exclude_write_dirs: list[str] | None = None,
) -> dict[str, Any]:
    """
    settings.json'a dokunmadan, mevcut allow/deny kurallarını görevin eksik izinleriyle
    birleştirip agy --settings için oturumluk ayar sözlüğü üretir.
    """
    perms_dict: dict[str, Any] = {}
    allow_rules: list[str] = []
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
        except (OSError, ValueError) as e:
            raise ValueError(
                mesajlar.tr("err_settings_parse", path=settings_path, err=e)
            ) from e
        if not isinstance(loaded, dict):
            raise ValueError(
                mesajlar.tr(
                    "err_settings_parse",
                    path=settings_path,
                    err="root is not an object",
                )
            )
        raw_perms = loaded.get("permissions")
        if isinstance(raw_perms, dict):
            perms_dict = dict(raw_perms)
            raw_allow = perms_dict.get("allow")
            if isinstance(raw_allow, list):
                allow_rules = [r for r in raw_allow if isinstance(r, str)]

    excl_norm = [
        os.path.realpath(os.path.abspath(_expand_user(d.strip())))
        for d in (exclude_write_dirs or [])
        if isinstance(d, str) and d.strip() and "\x00" not in d
    ]
    if excl_norm:
        filtered: list[str] = []
        for rule in allow_rules:
            matched_excl = False
            for prefix in ("write_file", "unsandboxed"):
                rp = _extract_path_rule_inner(rule, prefix)
                if rp is not None and any(
                    path_covers(rp, ex) or path_covers(ex, rp)
                    for ex in excl_norm
                ):
                    matched_excl = True
                    break
            if matched_excl:
                continue
            filtered.append(rule)
        allow_rules = filtered

    missing = _find_missing_rules(yaz_dirs, komut_list, allow_rules)
    merged = list(allow_rules)
    for rule in missing:
        if rule not in merged:
            merged.append(rule)
    perms_dict["allow"] = merged
    return {"permissions": perms_dict}
