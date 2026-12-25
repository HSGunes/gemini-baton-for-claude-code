"""Nano Banana image studio support: inspection, brief generation, conversion, and atomic delivery."""

from __future__ import annotations

from datetime import datetime
import os
import re
import shutil
import struct
import subprocess
import tempfile
from typing import Any

from baton import _platform, izinler, mesajlar

SUPPORTED_IMAGE_FORMATS = ("png", "jpeg", "webp")
FORMAT_EXTENSIONS = {"png": ".png", "jpeg": ".jpg", "webp": ".webp"}
EXT_TO_FORMAT = {
    ".png": "png",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".webp": "webp",
}
KNOWN_ASPECT_RATIOS = (
    "1:1",
    "16:9",
    "9:16",
    "4:3",
    "3:4",
    "3:2",
    "2:3",
    "21:9",
)

_ASPECT_RATIO_RE = re.compile(r"^([1-9][0-9]?):([1-9][0-9]?)$")
_QUOTED_PATH_RE = re.compile(
    r"""(?P<q>["'`])(?P<p>(?:file://)?(?:[A-Za-z]:[\\/]|/)[^"'`\r\n]+?\.(?:png|jpe?g|webp))(?P=q)""",
    re.IGNORECASE,
)
_MD_LINK_PATH_RE = re.compile(
    r"""\((?P<p>(?:file://)?(?:[A-Za-z]:[\\/]|/)[^()\r\n]+?\.(?:png|jpe?g|webp))\)""",
    re.IGNORECASE,
)
_BARE_PATH_RE = re.compile(
    r"""(?<![A-Za-z0-9_])(?P<p>(?:file://)?(?:[A-Za-z]:[\\/]|/)[^\s"'`<>()\[\]{},;]+?\.(?:png|jpe?g|webp))(?=$|[\s"'`<>()\[\]{},;:!?]|\.(?=$|[\s"'`<>()\[\]{},;:!?]))""",
    re.IGNORECASE,
)

_FORMAT_ALIASES: dict[str, str] = {
    "otomatik": "otomatik",
    "auto": "otomatik",
    "png": "png",
    "jpeg": "jpeg",
    "jpg": "jpeg",
    "webp": "webp",
}


def _resolve_lang(lang: str | None) -> str:
    raw = (lang if lang is not None else mesajlar.get_lang()).strip().lower()
    return "en" if raw == "en" else "tr"


def _expand_user(path: str) -> str:
    if path == "~":
        return _platform.get_home_dir()
    if path.startswith("~/") or (
        os.sep != "/" and path.startswith(f"~{os.sep}")
    ):
        return os.path.join(_platform.get_home_dir(), path[2:])
    return os.path.expanduser(path)


def _subprocess_no_window_kwargs() -> dict[str, Any]:
    if _platform._is_windows():
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if flags:
            return {"creationflags": flags}
    return {}


def _inspect_png(f: Any, size_bytes: int) -> dict[str, Any]:
    width: int | None = None
    height: int | None = None
    has_alpha = False
    f.seek(8)
    ihdr_block = f.read(25)
    if len(ihdr_block) >= 18 and ihdr_block[4:8] == b"IHDR":
        ihdr_len = struct.unpack(">I", ihdr_block[0:4])[0]
        width, height = struct.unpack(">II", ihdr_block[8:16])
        color_type = ihdr_block[17]
        if color_type in (4, 6):
            has_alpha = True
        next_pos = 8 + 8 + ihdr_len + 4
        if next_pos <= size_bytes:
            f.seek(next_pos)
            while True:
                ch_hdr = f.read(8)
                if len(ch_hdr) < 8:
                    break
                ch_len, ch_type = struct.unpack(">I4s", ch_hdr)
                if ch_type == b"tRNS":
                    has_alpha = True
                if ch_type in (b"IDAT", b"IEND"):
                    break
                skip = ch_len + 4
                if f.tell() + skip > size_bytes:
                    break
                f.seek(skip, os.SEEK_CUR)
    return {
        "format": "png",
        "width": width,
        "height": height,
        "has_alpha": has_alpha,
        "size_bytes": size_bytes,
    }


def _inspect_jpeg(f: Any, size_bytes: int) -> dict[str, Any]:
    width: int | None = None
    height: int | None = None
    f.seek(2)
    while True:
        b = f.read(1)
        if not b or b[0] != 0xFF:
            break
        marker = -1
        while True:
            m = f.read(1)
            if not m:
                marker = -1
                break
            if m[0] != 0xFF:
                marker = m[0]
                break
        if marker <= 0:
            break
        if marker in (0xD9, 0xDA):  # EOI or SOS
            break
        if marker in (0x01, 0xD8) or (0xD0 <= marker <= 0xD7):
            continue
        len_bytes = f.read(2)
        if len(len_bytes) < 2:
            break
        seg_len = struct.unpack(">H", len_bytes)[0]
        if seg_len < 2:
            break
        payload_len = seg_len - 2
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if payload_len >= 5:
                sof = f.read(5)
                if len(sof) == 5:
                    _, height, width = struct.unpack(">BHH", sof)
            break
        if f.tell() + payload_len > size_bytes:
            break
        f.seek(payload_len, os.SEEK_CUR)
    return {
        "format": "jpeg",
        "width": width,
        "height": height,
        "has_alpha": False,
        "size_bytes": size_bytes,
    }


def _inspect_webp(f: Any, size_bytes: int) -> dict[str, Any]:
    width: int | None = None
    height: int | None = None
    has_alpha = False
    f.seek(12)
    while True:
        ch_hdr = f.read(8)
        if len(ch_hdr) < 8:
            break
        fourcc = ch_hdr[:4]
        ch_size = struct.unpack("<I", ch_hdr[4:8])[0]
        chunk_start = f.tell()
        if fourcc == b"VP8 ":
            payload = f.read(min(ch_size, 10))
            if (
                len(payload) >= 10
                and (payload[0] & 0x01) == 0
                and payload[3:6] == b"\x9d\x01\x2a"
            ):
                w_raw, h_raw = struct.unpack("<HH", payload[6:10])
                width = w_raw & 0x3FFF
                height = h_raw & 0x3FFF
            break
        if fourcc == b"VP8L":
            payload = f.read(min(ch_size, 5))
            if len(payload) >= 5 and payload[0] == 0x2F:
                bits = struct.unpack("<I", payload[1:5])[0]
                width = (bits & 0x3FFF) + 1
                height = ((bits >> 14) & 0x3FFF) + 1
                has_alpha = bool((bits >> 28) & 0x1)
            break
        if fourcc == b"VP8X":
            payload = f.read(min(ch_size, 10))
            if len(payload) >= 10:
                has_alpha = bool(payload[0] & 0x10)
                width = int.from_bytes(payload[4:7], "little") + 1
                height = int.from_bytes(payload[7:10], "little") + 1
            break
        padded = ch_size + (ch_size & 1)
        next_pos = chunk_start + padded
        if next_pos > size_bytes:
            break
        f.seek(next_pos)
    return {
        "format": "webp",
        "width": width,
        "height": height,
        "has_alpha": has_alpha,
        "size_bytes": size_bytes,
    }


def inspect_image(path: str) -> dict[str, Any]:
    """Inspect a PNG, JPEG, or WebP file via stdlib binary header parsing."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ValueError(f"Invalid image path: {path!r}")
    try:
        if not os.path.isfile(path):
            raise ValueError(f"Image file not found: {path}")
        size_bytes = os.path.getsize(path)
        with open(path, "rb") as f:
            header = f.read(12)
            if header.startswith(b"\x89PNG\r\n\x1a\n"):
                return _inspect_png(f, size_bytes)
            if header.startswith(b"\xff\xd8\xff"):
                return _inspect_jpeg(f, size_bytes)
            if (
                len(header) >= 12
                and header[:4] == b"RIFF"
                and header[8:12] == b"WEBP"
            ):
                return _inspect_webp(f, size_bytes)
    except ValueError:
        raise
    except OSError as e:
        raise ValueError(f"Could not read image file {path}: {e}") from e

    raise ValueError(f"Unsupported or invalid image magic bytes: {path}")


def validate_aspect_ratio(raw: str | None) -> str | None:
    """Validate aspect ratio string W:H with integers in 1..99, or return None."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"Invalid aspect ratio: {raw!r}")
    cleaned = raw.strip()
    if not cleaned:
        return None
    m = _ASPECT_RATIO_RE.fullmatch(cleaned)
    if not m:
        raise ValueError(
            f"Invalid aspect ratio '{raw}'. Expected W:H with integers 1..99 (e.g. 1:1, 16:9)."
        )
    return f"{int(m.group(1))}:{int(m.group(2))}"


def get_agy_brain_dir(conversation_id: str) -> str:
    """Return resolved Antigravity CLI brain directory for a validated conversation_id."""
    if not isinstance(conversation_id, str):
        raise ValueError("Invalid conversation_id: expected string.")
    cid = conversation_id.strip()
    if (
        not cid
        or cid in (".", "..")
        or ".." in cid
        or "/" in cid
        or "\\" in cid
        or "\x00" in cid
        or (os.sep and os.sep in cid)
        or (os.altsep and os.altsep in cid)
        or os.path.splitdrive(cid)[0]
        or ":" in cid
        or os.path.basename(cid) != cid
    ):
        raise ValueError(f"Invalid conversation_id: {conversation_id!r}")

    env_base = (
        (os.environ.get("BATON_AGY_DATA_DIR") or "").strip()
        or (os.environ.get("AGY_DATA_DIR") or "").strip()
    )
    if env_base:
        base_dir = os.path.abspath(_expand_user(env_base))
    else:
        base_dir = os.path.abspath(
            os.path.join(_platform.get_home_dir(), ".gemini", "antigravity-cli")
        )

    brain_root = os.path.realpath(os.path.abspath(os.path.join(base_dir, "brain")))
    target = os.path.realpath(os.path.abspath(os.path.join(brain_root, cid)))
    if not izinler.path_covers(brain_root, target) or os.path.normcase(
        target
    ) == os.path.normcase(brain_root):
        raise ValueError(
            f"conversation_id escapes brain directory: {conversation_id!r}"
        )
    return target


def build_image_brief(
    prompt: str,
    *,
    cikti: str | None = None,
    referanslar: list[str] | None = None,
    oran: str | None = None,
    seffaf: bool = False,
    stil: str | None = None,
    adet: int = 1,
    hedef_format: str = "otomatik",
    lang: str | None = None,
) -> str:
    """Build a concise bilingual brief instructing Gemini to use image-generator (Nano Banana)."""
    eff_lang = _resolve_lang(lang)
    prompt_clean = (prompt or "").strip()
    fmt_clean = (hedef_format or "otomatik").strip().lower()
    if fmt_clean == "auto":
        fmt_clean = "otomatik"
    elif fmt_clean == "jpg":
        fmt_clean = "jpeg"
    refs = [r for r in (referanslar or []) if isinstance(r, str) and r.strip()]
    stil_clean = (stil or "").strip()

    if eff_lang == "en":
        lines = [
            "# Image Generation Task (Nano Banana)",
            "",
            "## Request",
            prompt_clean,
            "",
            "## Specifications",
            f"- Variant count: {adet}",
        ]
        if oran:
            lines.append(f"- Aspect ratio: {oran}")
        if stil_clean:
            lines.append(f"- Style / art direction: {stil_clean}")
        if seffaf:
            lines.append(
                "- Transparent background: Yes — generate with a true alpha-channel transparent PNG background (no baked checkerboard or solid backdrop)."
            )
        if fmt_clean != "otomatik":
            lines.append(f"- Preferred format: {fmt_clean.upper()}")
        if refs:
            lines.append(
                "- Reference image(s) (inspect with read_file and pass to image-generator for editing or style consistency):"
            )
            for ref in refs:
                lines.append(f"  - {ref}")
        if cikti:
            lines.append(
                f"- Final delivery target (context only — do NOT write or copy here): {cikti}"
            )
        lines.extend(
            [
                "",
                "## Execution Instructions",
                "1. Invoke the built-in `image-generator` subagent (powered by Nano Banana) to generate or edit the requested visual asset(s).",
                "2. If `image-generator` fails with a transient HTTP 503 or capacity error, retry once.",
                "3. Visually inspect and verify every generated image file with `read_file` against the prompt, style, aspect ratio, and transparency requirements.",
                "4. CRITICAL: Do NOT run shell commands (`cp`, `mv`, etc.) and do NOT write or copy files directly. Baton verifies and delivers the final image file(s) atomically itself.",
                "5. Return the exact absolute saved image file path(s) returned by `image-generator` in `degisen_dosyalar` and `ozet`.",
            ]
        )
        return "\n".join(lines) + "\n"

    lines = [
        "# Görsel Üretim Görevi (Nano Banana)",
        "",
        "## İstek",
        prompt_clean,
        "",
        "## Özellikler",
        f"- Varyant adedi: {adet}",
    ]
    if oran:
        lines.append(f"- En-boy oranı: {oran}")
    if stil_clean:
        lines.append(f"- Stil / sanat yönü: {stil_clean}")
    if seffaf:
        lines.append(
            "- Şeffaf arka plan: Evet — gerçek alfa kanallı şeffaf PNG arka planı üret (dama tahtası veya düz arka plan boyama)."
        )
    if fmt_clean != "otomatik":
        lines.append(f"- Tercih edilen format: {fmt_clean.upper()}")
    if refs:
        lines.append(
            "- Referans görsel(ler) (`read_file` ile incele ve düzenleme/stil tutarlılığı için `image-generator`'a aktar):"
        )
        for ref in refs:
            lines.append(f"  - {ref}")
    if cikti:
        lines.append(
            f"- Nihai teslim hedefi (yalnızca bilgi amaçlı — buraya yazma/kopyalama): {cikti}"
        )
    lines.extend(
        [
            "",
            "## Uygulama Kuralları",
            "1. İstenen görseli/görselleri üretmek veya düzenlemek için yerleşik `image-generator` (Nano Banana) alt ajanını çağır.",
            "2. `image-generator` geçici HTTP 503 veya kapasite/yoğunluk hatası dönerse bir kez yeniden dene.",
            "3. Üretilen her görseli `read_file` ile görsel olarak inceleyip istek, stil, oran ve şeffaflık açısından doğrula.",
            "4. KRİTİK: Kesinlikle kabuk/shell komutu (`cp`, `mv` vb.) ÇALIŞTIRMA ve doğrudan dosya YAZMA veya KOPYALAMA. Baton nihai görsel dosyalarını atomik olarak doğrulayıp kendisi teslim eder.",
            "5. `image-generator` tarafından kaydedilen tam mutlak dosya yollarını raporunun `degisen_dosyalar` listesinde ve `ozet` alanında eksiksiz döndür.",
        ]
    )
    return "\n".join(lines) + "\n"


def _atomic_copy_file(src_path: str, dst_path: str) -> None:
    dst_abs = os.path.abspath(dst_path)
    dst_dir = os.path.dirname(dst_abs)
    if dst_dir:
        os.makedirs(dst_dir, exist_ok=True)
    if os.path.exists(dst_abs) and os.path.normcase(
        os.path.realpath(src_path)
    ) == os.path.normcase(os.path.realpath(dst_abs)):
        return
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".baton_img_{os.getpid()}_",
        suffix=".tmp",
        dir=dst_dir or ".",
    )
    try:
        with open(src_path, "rb") as src_f, os.fdopen(fd, "wb") as dst_f:
            shutil.copyfileobj(src_f, dst_f)
            dst_f.flush()
            os.fsync(dst_f.fileno())
        if not _platform.IS_WINDOWS:
            try:
                os.chmod(tmp_path, 0o644)
            except OSError:
                pass
        _platform.atomic_replace(tmp_path, dst_abs)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _make_conversion_temp_path(dst_dir: str, target_format: str) -> str:
    ext = FORMAT_EXTENSIONS[target_format]
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".baton_conv_{os.getpid()}_",
        suffix=ext,
        dir=dst_dir or ".",
    )
    os.close(fd)
    return tmp_path


def _unlink_quiet(path: str) -> None:
    if not path:
        return
    try:
        if os.path.exists(path):
            os.unlink(path)
    except OSError:
        pass


def _finalize_converted_temp(
    tmp_path: str, dst_path: str, target_format: str
) -> bool:
    try:
        tmp_info = inspect_image(tmp_path)
        if tmp_info.get("format") != target_format:
            _unlink_quiet(tmp_path)
            return False
        if not _platform.IS_WINDOWS:
            try:
                os.chmod(tmp_path, 0o644)
            except OSError:
                pass
        _platform.atomic_replace(tmp_path, dst_path)
        dst_info = inspect_image(dst_path)
        return dst_info.get("format") == target_format
    except Exception:
        _unlink_quiet(tmp_path)
        return False


def _convert_via_pillow(
    src_path: str, tmp_path: str, target_format: str
) -> bool:
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except Exception:
        return False

    try:
        with Image.open(src_path) as img:
            if target_format == "jpeg":
                has_trans = img.mode in ("RGBA", "LA") or (
                    img.mode == "P" and "transparency" in img.info
                )
                if has_trans:
                    rgba = img.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[3])
                    out_img = bg
                elif img.mode != "RGB":
                    out_img = img.convert("RGB")
                else:
                    out_img = img
                out_img.save(tmp_path, format="JPEG", quality=92)
            elif target_format == "png":
                img.save(tmp_path, format="PNG")
            elif target_format == "webp":
                img.save(tmp_path, format="WEBP", quality=90)
            else:
                return False
        return True
    except Exception:
        return False


def _convert_via_cli(
    binary_name: str,
    src_path: str,
    tmp_path: str,
    target_format: str,
) -> bool:
    if binary_name == "sips" and target_format not in ("png", "jpeg"):
        return False
    exe = _platform.find_executable(binary_name)
    if not exe:
        return False
    prefix = _platform.resolve_exec_cmd(exe)
    if binary_name == "magick":
        if target_format == "jpeg":
            argv = [
                *prefix,
                src_path,
                "-background",
                "white",
                "-alpha",
                "remove",
                "-alpha",
                "off",
                tmp_path,
            ]
        else:
            argv = [*prefix, src_path, tmp_path]
    elif binary_name == "ffmpeg":
        argv = [
            *prefix,
            "-y",
            "-loglevel",
            "error",
            "-i",
            src_path,
            "-frames:v",
            "1",
            tmp_path,
        ]
    elif binary_name == "sips":
        argv = [*prefix, "-s", "format", target_format, src_path, "--out", tmp_path]
    else:
        return False

    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            timeout=60.0,
            **_subprocess_no_window_kwargs(),
        )
        return proc.returncode == 0
    except Exception:
        return False


def convert_image_format(
    src_path: str, dst_path: str, target_format: str
) -> tuple[bool, str | None]:
    """Convert src_path to dst_path in target_format via Pillow, magick, ffmpeg, or sips."""
    fmt = _FORMAT_ALIASES.get(str(target_format or "").strip().lower(), "")
    if fmt not in SUPPORTED_IMAGE_FORMATS:
        return False, None
    if not src_path or not os.path.isfile(src_path):
        return False, None

    dst_abs = os.path.abspath(dst_path)
    dst_dir = os.path.dirname(dst_abs)
    try:
        if dst_dir:
            os.makedirs(dst_dir, exist_ok=True)
    except OSError:
        return False, None

    attempts: list[tuple[str, Any]] = [
        ("pillow", _convert_via_pillow),
        ("magick", lambda s, t, f: _convert_via_cli("magick", s, t, f)),
        ("ffmpeg", lambda s, t, f: _convert_via_cli("ffmpeg", s, t, f)),
        ("sips", lambda s, t, f: _convert_via_cli("sips", s, t, f)),
    ]

    for name, fn in attempts:
        tmp_path = ""
        try:
            tmp_path = _make_conversion_temp_path(dst_dir, fmt)
            if fn(src_path, tmp_path, fmt) and _finalize_converted_temp(
                tmp_path, dst_abs, fmt
            ):
                return True, name
        except Exception:
            pass
        finally:
            if tmp_path and os.path.exists(tmp_path):
                _unlink_quiet(tmp_path)

    return False, None


def _normalize_extracted_path(raw: str) -> str:
    p = raw.strip()
    if p.lower().startswith("file://"):
        p = p[7:]
        # file:///C:/... -> C:/...
        if len(p) >= 3 and p[0] == "/" and p[1].isalpha() and p[2] == ":":
            p = p[1:]
    return p


def _extract_image_paths_from_text(text: str) -> list[str]:
    if not isinstance(text, str) or not text.strip():
        return []
    hits: list[tuple[int, int, str]] = []
    for priority, regex in enumerate(
        (_QUOTED_PATH_RE, _MD_LINK_PATH_RE, _BARE_PATH_RE)
    ):
        for match in regex.finditer(text):
            cand = _normalize_extracted_path(match.group("p"))
            if cand:
                hits.append((match.start("p"), priority, cand))
    hits.sort(key=lambda item: (item[0], item[1]))
    found: list[str] = []
    seen: set[str] = set()
    for _, _, cand in hits:
        if cand not in seen:
            seen.add(cand)
            found.append(cand)
    return found


def _parse_timestamp(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(s).timestamp()
        except ValueError:
            return None
    return None


def _scan_brain_dir_images(
    brain_dir: str, round_started_ts: float | None
) -> list[str]:
    if not os.path.isdir(brain_dir):
        return []
    valid_entries: list[tuple[float, str]] = []
    for root, _dirs, files in os.walk(brain_dir, followlinks=False):
        for fname in files:
            _, ext = os.path.splitext(fname)
            if ext.lower() not in EXT_TO_FORMAT:
                continue
            full_path = os.path.join(root, fname)
            if not izinler.path_covers(brain_dir, full_path):
                continue
            if not os.path.isfile(full_path):
                continue
            try:
                inspect_image(full_path)
                mtime = os.path.getmtime(full_path)
            except (ValueError, OSError):
                continue
            valid_entries.append((mtime, full_path))

    valid_entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    if round_started_ts is not None:
        cutoff = round_started_ts - 2.0
        recent = [p for mtime, p in valid_entries if mtime >= cutoff]
        if recent:
            return recent
    return [p for _, p in valid_entries]


def _deliver_single_image(
    *,
    src_path: str,
    src_info: dict[str, Any],
    desired_fmt: str,
    desired_path: str,
    fallback_path: str,
    uyarilar: list[str],
    lang: str,
) -> tuple[str, bool, str | None]:
    src_fmt = src_info["format"]
    if desired_fmt == src_fmt:
        _atomic_copy_file(src_path, desired_path)
        return desired_path, False, None

    ok, converter_name = convert_image_format(src_path, desired_path, desired_fmt)
    if ok:
        return desired_path, True, converter_name

    _atomic_copy_file(src_path, fallback_path)
    true_ext = FORMAT_EXTENSIONS[src_fmt]
    if lang == "en":
        uyarilar.append(
            f"Format conversion ({src_fmt} -> {desired_fmt}) failed because no local converter was available; preserved true source extension ({true_ext}) at {fallback_path}."
        )
    else:
        uyarilar.append(
            f"Format dönüştürme ({src_fmt} -> {desired_fmt}) için yerel dönüştürücü bulunamadı/başarısız oldu; gerçek kaynak uzantısı ({true_ext}) korunarak kaydedildi: {fallback_path}."
        )
    return fallback_path, False, None


def deliver_generated_images(
    task_dir: str,
    meta: dict[str, Any],
    rapor: dict[str, Any] | None = None,
    yanit_text: str = "",
) -> dict[str, Any]:
    """Verify, archive, optionally convert, and atomically deliver generated images."""
    lang = _resolve_lang(None)
    raw_tur = meta.get("tur", 1) if isinstance(meta, dict) else 1
    try:
        tur = int(raw_tur)
        if tur < 1:
            tur = 1
    except (TypeError, ValueError):
        tur = 1

    uyarilar: list[str] = []
    meta_dict = meta if isinstance(meta, dict) else {}
    rapor_dict = rapor if isinstance(rapor, dict) else {}

    raw_cfg = meta_dict.get("gorsel")
    if not isinstance(raw_cfg, dict):
        raw_cfg = meta_dict.get("gorsel_ayarlar")
    gorsel_cfg: dict[str, Any] = raw_cfg if isinstance(raw_cfg, dict) else {}

    conv_id = str(meta_dict.get("conversation_id") or "").strip()
    if not conv_id:
        msg = (
            "conversation_id is missing; cannot locate Antigravity brain directory for image delivery."
            if lang == "en"
            else "conversation_id eksik; görsel teslimi için Antigravity brain dizini bulunamadı."
        )
        uyarilar.append(msg)
        return {
            "tur": tur,
            "teslim_edilen": [],
            "uyarilar": uyarilar,
            "hata": msg,
        }

    try:
        brain_dir = get_agy_brain_dir(conv_id)
    except ValueError as e:
        msg = (
            f"Invalid conversation_id for image delivery: {e}"
            if lang == "en"
            else f"Görsel teslimi için geçersiz conversation_id: {e}"
        )
        uyarilar.append(msg)
        return {
            "tur": tur,
            "teslim_edilen": [],
            "uyarilar": uyarilar,
            "hata": msg,
        }

    raw_adet = gorsel_cfg.get("adet")
    if raw_adet is None:
        max_count = 4
    else:
        try:
            max_count = max(1, min(4, int(raw_adet)))
        except (TypeError, ValueError):
            max_count = 1

    # (a) Candidates from rapor.degisen_dosyalar
    explicit_candidates: list[str] = []
    for key in ("degisen_dosyalar", "changed_files"):
        raw_list = rapor_dict.get(key)
        if isinstance(raw_list, list):
            for item in raw_list:
                if isinstance(item, str) and item.strip():
                    explicit_candidates.append(
                        _normalize_extracted_path(item)
                    )

    # (b) Candidates extracted via regex from rapor.ozet / summary and yanit_text
    for key in ("ozet", "summary"):
        val = rapor_dict.get(key)
        if isinstance(val, str) and val.strip():
            explicit_candidates.extend(_extract_image_paths_from_text(val))
    if isinstance(yanit_text, str) and yanit_text.strip():
        explicit_candidates.extend(_extract_image_paths_from_text(yanit_text))

    selected: list[tuple[str, dict[str, Any]]] = []
    seen_keys: set[str] = set()

    def _accept_candidate(raw_cand: str, *, warn_outside: bool) -> None:
        if not isinstance(raw_cand, str) or not raw_cand.strip() or "\x00" in raw_cand:
            return
        cand = raw_cand.strip()
        if not os.path.isabs(cand):
            cand = os.path.join(brain_dir, cand)
        if not izinler.path_covers(brain_dir, cand):
            if warn_outside:
                if lang == "en":
                    uyarilar.append(
                        f"Ignored candidate outside session brain directory: {raw_cand}"
                    )
                else:
                    uyarilar.append(
                        f"Oturum brain dizini dışındaki aday yol güvenlik gereği reddedildi: {raw_cand}"
                    )
            return
        if not os.path.isfile(cand):
            return
        real_key = os.path.normcase(os.path.realpath(cand))
        if real_key in seen_keys:
            return
        try:
            info = inspect_image(cand)
        except ValueError:
            return
        seen_keys.add(real_key)
        selected.append((os.path.realpath(cand), info))

    for cand in explicit_candidates:
        if len(selected) >= max_count:
            break
        _accept_candidate(cand, warn_outside=True)

    # (c) Fallback scan of brain_dir
    if not selected:
        round_started_ts = _parse_timestamp(meta_dict.get("baslangic_zamani"))
        for cand in _scan_brain_dir_images(brain_dir, round_started_ts):
            if len(selected) >= max_count:
                break
            _accept_candidate(cand, warn_outside=False)

    if not selected:
        msg = (
            f"No valid generated image found inside {brain_dir}."
            if lang == "en"
            else f"{brain_dir} içinde geçerli üretilmiş görsel bulunamadı."
        )
        return {
            "tur": tur,
            "teslim_edilen": [],
            "uyarilar": uyarilar,
            "hata": msg,
        }

    etiket = (
        str(
            meta_dict.get("etiket")
            or os.path.basename(os.path.normpath(task_dir))
            or "gorsel"
        ).strip()
        or "gorsel"
    )
    arsiv_dir = os.path.join(task_dir, "gorseller")
    os.makedirs(arsiv_dir, exist_ok=True)

    cikti_raw = gorsel_cfg.get("cikti")
    cikti_str = str(cikti_raw).strip() if cikti_raw is not None else ""
    cikti_dizin_mi = bool(gorsel_cfg.get("cikti_dizin_mi"))
    hedef_format = _FORMAT_ALIASES.get(
        str(gorsel_cfg.get("format") or "otomatik").strip().lower(), "otomatik"
    )
    seffaf_requested = bool(gorsel_cfg.get("seffaf", False))

    is_dir_target = False
    abs_cikti = ""
    base_stem = ""
    user_ext = ""
    ext_fmt: str | None = None
    if cikti_str:
        has_trailing_sep = cikti_str.endswith("/") or cikti_str.endswith(os.sep)
        abs_cikti = os.path.abspath(_expand_user(cikti_str))
        is_dir_target = (
            cikti_dizin_mi or has_trailing_sep or os.path.isdir(abs_cikti)
        )
        if is_dir_target:
            os.makedirs(abs_cikti, exist_ok=True)
        else:
            parent_dir = os.path.dirname(abs_cikti)
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            stem, raw_ext = os.path.splitext(abs_cikti)
            ext_fmt = EXT_TO_FORMAT.get(raw_ext.lower())
            if ext_fmt is not None:
                base_stem = stem
                user_ext = raw_ext
            else:
                base_stem = abs_cikti
                user_ext = ""

    teslim_edilen: list[dict[str, Any]] = []
    total_selected = len(selected)

    for idx, (src_path, src_info) in enumerate(selected):
        src_fmt = src_info["format"]
        true_ext = FORMAT_EXTENSIONS[src_fmt]
        if total_selected == 1:
            archive_name = f"tur_{tur}{true_ext}"
        else:
            archive_name = f"tur_{tur}_{idx + 1}{true_ext}"
        archive_path = os.path.join(arsiv_dir, archive_name)
        _atomic_copy_file(src_path, archive_path)

        converted = False
        converter_name: str | None = None

        if not cikti_str:
            final_path = archive_path
        elif is_dir_target:
            desired_fmt = hedef_format if hedef_format != "otomatik" else src_fmt
            desired_ext = FORMAT_EXTENSIONS[desired_fmt]
            base_name = etiket if total_selected == 1 else f"{etiket}_{idx + 1}"
            desired_path = os.path.join(abs_cikti, f"{base_name}{desired_ext}")
            fallback_path = os.path.join(abs_cikti, f"{base_name}{true_ext}")
            final_path, converted, converter_name = _deliver_single_image(
                src_path=src_path,
                src_info=src_info,
                desired_fmt=desired_fmt,
                desired_path=desired_path,
                fallback_path=fallback_path,
                uyarilar=uyarilar,
                lang=lang,
            )
        else:
            if hedef_format != "otomatik":
                desired_fmt = hedef_format
            elif ext_fmt is not None:
                desired_fmt = ext_fmt
            else:
                desired_fmt = src_fmt

            desired_ext = (
                user_ext
                if (desired_fmt == ext_fmt and user_ext)
                else FORMAT_EXTENSIONS[desired_fmt]
            )
            stem_i = base_stem if idx == 0 else f"{base_stem}_{idx + 1}"
            desired_path = f"{stem_i}{desired_ext}"
            fallback_path = f"{stem_i}{true_ext}"
            final_path, converted, converter_name = _deliver_single_image(
                src_path=src_path,
                src_info=src_info,
                desired_fmt=desired_fmt,
                desired_path=desired_path,
                fallback_path=fallback_path,
                uyarilar=uyarilar,
                lang=lang,
            )

        final_info = inspect_image(final_path)
        if seffaf_requested and not final_info["has_alpha"]:
            if lang == "en":
                uyarilar.append(
                    f"Transparent background (--seffaf) was requested, but delivered image has no alpha channel: {final_path} ({final_info['format']})."
                )
            else:
                uyarilar.append(
                    f"Şeffaf arka plan (--seffaf) istendi ancak teslim edilen görselde alfa kanalı yok: {final_path} ({final_info['format']})."
                )

        teslim_edilen.append(
            {
                "yol": final_path,
                "arsiv_yol": archive_path,
                "kaynak": src_path,
                "format": final_info["format"],
                "genislik": final_info["width"],
                "yukseklik": final_info["height"],
                "seffaf": final_info["has_alpha"],
                "boyut": final_info["size_bytes"],
                "donusturuldu": converted,
                "donusturucu": converter_name,
            }
        )

    return {
        "tur": tur,
        "teslim_edilen": teslim_edilen,
        "uyarilar": uyarilar,
        "hata": None,
    }


def prepare_gorsel_config(
    etiket: str,
    *,
    prompt: str,
    cikti: str | None = None,
    referanslar: list[str] | None = None,
    oran: str | None = None,
    seffaf: bool = False,
    stil: str | None = None,
    adet: int = 1,
    hedef_format: str = "otomatik",
    cwd: str | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Validate image generation inputs and return brief, read dirs, and config dict."""
    eff_lang = _resolve_lang(lang)

    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError(
            "Image prompt cannot be empty."
            if eff_lang == "en"
            else "Görsel istemi (prompt) boş olamaz."
        )
    prompt_clean = prompt.strip()

    if isinstance(adet, bool) or not isinstance(adet, int) or not (1 <= adet <= 4):
        raise ValueError(
            f"Image count (adet) must be an integer between 1 and 4 (got {adet!r})."
            if eff_lang == "en"
            else f"Görsel adedi (adet) 1 ile 4 arasında bir tam sayı olmalıdır ({adet!r})."
        )

    if not isinstance(hedef_format, str):
        raise ValueError(
            f"Unsupported image format: {hedef_format!r}"
            if eff_lang == "en"
            else f"Desteklenmeyen görsel formatı: {hedef_format!r}"
        )
    norm_fmt = _FORMAT_ALIASES.get(hedef_format.strip().lower())
    if norm_fmt is None:
        raise ValueError(
            f"Unsupported image format '{hedef_format}'. Allowed: otomatik, auto, png, jpeg, jpg, webp."
            if eff_lang == "en"
            else f"Desteklenmeyen görsel formatı '{hedef_format}'. İzin verilenler: otomatik, auto, png, jpeg, jpg, webp."
        )

    norm_oran = validate_aspect_ratio(oran)

    if stil is not None and not isinstance(stil, str):
        raise ValueError(
            f"Invalid style value: {stil!r}"
            if eff_lang == "en"
            else f"Geçersiz stil değeri: {stil!r}"
        )
    norm_stil = (stil or "").strip() or None

    base_cwd = (
        os.path.abspath(_expand_user(cwd))
        if isinstance(cwd, str) and cwd.strip()
        else os.getcwd()
    )

    abs_refs: list[str] = []
    seen_refs: set[str] = set()
    oku_dirs: list[str] = []
    seen_dirs: set[str] = set()
    for raw_ref in referanslar or []:
        if not isinstance(raw_ref, str) or not raw_ref.strip() or "\x00" in raw_ref:
            raise ValueError(
                f"Invalid reference file path: {raw_ref!r}"
                if eff_lang == "en"
                else f"Geçersiz referans dosya yolu: {raw_ref!r}"
            )
        expanded_ref = _expand_user(raw_ref.strip())
        if not os.path.isabs(expanded_ref):
            abs_ref = os.path.abspath(os.path.join(base_cwd, expanded_ref))
        else:
            abs_ref = os.path.abspath(expanded_ref)
        if not os.path.isfile(abs_ref):
            raise ValueError(
                f"Reference image file not found: {abs_ref}"
                if eff_lang == "en"
                else f"Referans görsel dosyası bulunamadı: {abs_ref}"
            )
        ref_key = os.path.normcase(os.path.realpath(abs_ref))
        if ref_key not in seen_refs:
            seen_refs.add(ref_key)
            abs_refs.append(abs_ref)
        parent_dir = os.path.dirname(abs_ref)
        if parent_dir:
            dir_key = os.path.normcase(os.path.realpath(parent_dir))
            if dir_key not in seen_dirs:
                seen_dirs.add(dir_key)
                oku_dirs.append(parent_dir)

    if cikti is None or not str(cikti).strip():
        etiket_name = str(etiket or "gorsel").strip() or "gorsel"
        resolved_cikti = os.path.abspath(os.path.join(base_cwd, etiket_name))
        cikti_dizin_mi = False
    else:
        raw_cikti = str(cikti).strip()
        if "\x00" in raw_cikti:
            raise ValueError(
                f"Invalid output path: {cikti!r}"
                if eff_lang == "en"
                else f"Geçersiz çıktı yolu: {cikti!r}"
            )
        has_trailing_sep = raw_cikti.endswith("/") or raw_cikti.endswith(os.sep)
        expanded_cikti = _expand_user(raw_cikti)
        if not os.path.isabs(expanded_cikti):
            resolved_cikti = os.path.abspath(
                os.path.join(base_cwd, expanded_cikti)
            )
        else:
            resolved_cikti = os.path.abspath(expanded_cikti)
        cikti_dizin_mi = has_trailing_sep or os.path.isdir(resolved_cikti)

    brief = build_image_brief(
        prompt_clean,
        cikti=resolved_cikti,
        referanslar=abs_refs,
        oran=norm_oran,
        seffaf=bool(seffaf),
        stil=norm_stil,
        adet=adet,
        hedef_format=norm_fmt,
        lang=eff_lang,
    )

    return {
        "brief": brief,
        "oku_dirs": oku_dirs,
        "gorsel_ayarlar": {
            "cikti": resolved_cikti,
            "cikti_dizin_mi": cikti_dizin_mi,
            "referanslar": abs_refs,
            "oran": norm_oran,
            "seffaf": bool(seffaf),
            "stil": norm_stil,
            "adet": adet,
            "format": norm_fmt,
        },
    }


def _format_byte_size(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "?"
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def format_gorsel_summary(
    sonuc: dict[str, Any], lang: str | None = None
) -> list[str]:
    """Format a concise human-readable summary of image delivery results."""
    if not isinstance(sonuc, dict):
        return []
    eff_lang = _resolve_lang(lang)
    tur = sonuc.get("tur", 1)
    delivered = sonuc.get("teslim_edilen")
    items = delivered if isinstance(delivered, list) else []
    uyarilar = sonuc.get("uyarilar")
    warnings = [w for w in uyarilar if isinstance(w, str) and w.strip()] if isinstance(uyarilar, list) else []
    hata = sonuc.get("hata")

    lines: list[str] = []
    if items:
        header = (
            f"Delivered images (Round {tur}):"
            if eff_lang == "en"
            else f"Teslim edilen görseller (Tur {tur}):"
        )
        lines.append(header)
        for item in items:
            if not isinstance(item, dict):
                continue
            yol = str(item.get("yol") or "")
            w = item.get("genislik")
            h = item.get("yukseklik")
            dims = f"{w}x{h}" if (w is not None and h is not None) else "?x?"
            fmt = str(item.get("format") or "?").upper()
            is_alpha = bool(item.get("seffaf"))
            alpha_str = (
                ("alpha" if is_alpha else "opaque")
                if eff_lang == "en"
                else ("şeffaf" if is_alpha else "opak")
            )
            size_str = _format_byte_size(item.get("boyut"))
            details = [dims, fmt, alpha_str, size_str]
            if item.get("donusturuldu"):
                conv = item.get("donusturucu") or "?"
                details.append(
                    f"converted: {conv}"
                    if eff_lang == "en"
                    else f"dönüştürüldü: {conv}"
                )
            lines.append(f"  - {yol} ({', '.join(details)})")
    elif hata:
        lines.append(
            f"Image delivery failed (Round {tur}): {hata}"
            if eff_lang == "en"
            else f"Görsel teslim edilemedi (Tur {tur}): {hata}"
        )

    for warn in warnings:
        prefix = "Warning" if eff_lang == "en" else "Uyarı"
        lines.append(f"  {prefix}: {warn}")

    return lines
