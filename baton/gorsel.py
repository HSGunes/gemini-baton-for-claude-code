"""Nano Banana image studio support: inspection, brief generation, conversion, and atomic delivery."""

from __future__ import annotations

from datetime import datetime
import html
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
from typing import Any
from urllib.parse import quote as _url_quote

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

_VERSION_SUFFIX_RE = re.compile(r"(?:_v[0-9]+)+$")
_COMPARE_LABELS = ("A", "B", "C", "D", "E", "F")
_ASCII_TR_MAP = str.maketrans(
    {
        "ç": "c",
        "Ç": "C",
        "ğ": "g",
        "Ğ": "G",
        "ı": "i",
        "İ": "I",
        "ö": "o",
        "Ö": "O",
        "ş": "s",
        "Ş": "S",
        "ü": "u",
        "Ü": "U",
    }
)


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


def _version_path_exists(stem_with_ver: str, ext: str) -> bool:
    check_stem = _expand_user(stem_with_ver)
    if ext:
        return os.path.exists(f"{check_stem}{ext}")
    if os.path.exists(check_stem):
        return True
    return any(
        os.path.exists(f"{check_stem}{sib_ext}")
        for sib_ext in (".png", ".jpg", ".jpeg", ".webp")
    )


def resolve_revision_output_path(
    base_cikti: str,
    tur: int,
    *,
    overwrite: bool = False,
    explicit_cikti: str | None = None,
    is_dir: bool = False,
    etiket: str = "gorsel",
) -> tuple[str, bool]:
    """Resolve effective output path and directory flag for an image generation round."""
    _ = etiket
    if isinstance(explicit_cikti, str) and explicit_cikti.strip():
        raw_exp = explicit_cikti.strip()
        if "\x00" in raw_exp:
            raise ValueError(f"Invalid explicit output path: {explicit_cikti!r}")
        exp_abs = os.path.abspath(_expand_user(raw_exp))
        exp_is_dir = raw_exp.endswith(("/", os.sep)) or os.path.isdir(exp_abs)
        return exp_abs, exp_is_dir

    try:
        tur_int = int(tur)
    except (TypeError, ValueError):
        tur_int = 1

    if tur_int <= 1 or overwrite:
        return base_cikti, bool(is_dir)

    if is_dir:
        return base_cikti, True

    if not isinstance(base_cikti, str) or not base_cikti.strip():
        return base_cikti, False

    stem, raw_ext = os.path.splitext(base_cikti)
    if raw_ext.lower() in EXT_TO_FORMAT:
        root_stem = stem
        ext = raw_ext
    else:
        root_stem = base_cikti
        ext = ""

    dir_part = os.path.dirname(root_stem)
    base_name = os.path.basename(root_stem)
    stripped = _VERSION_SUFFIX_RE.sub("", base_name)
    clean_base = stripped if stripped else base_name
    clean_stem = os.path.join(dir_part, clean_base) if dir_part else clean_base

    ver = max(2, tur_int)
    while _version_path_exists(f"{clean_stem}_v{ver}", ext):
        ver += 1
    return f"{clean_stem}_v{ver}{ext}", False


def _pick_dir_version(
    directory: str, etiket: str, tur: int, count: int
) -> int:
    ver = max(2, int(tur))
    n = max(1, count)
    while True:
        collision = False
        for idx in range(n):
            stem = f"{etiket}_v{ver}" if idx == 0 else f"{etiket}_v{ver}_{idx + 1}"
            if any(
                os.path.exists(os.path.join(directory, f"{stem}{sib_ext}"))
                for sib_ext in (".png", ".jpg", ".jpeg", ".webp")
            ):
                collision = True
                break
        if not collision:
            return ver
        ver += 1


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

    hedef_format = _FORMAT_ALIASES.get(
        str(gorsel_cfg.get("format") or "otomatik").strip().lower(), "otomatik"
    )
    seffaf_requested = bool(gorsel_cfg.get("seffaf", False))

    raw_tur_cikti = gorsel_cfg.get("tur_cikti")
    explicit_cikti = (
        str(raw_tur_cikti).strip()
        if isinstance(raw_tur_cikti, str) and raw_tur_cikti.strip()
        else None
    )
    overwrite = bool(gorsel_cfg.get("uzerine_yaz", False))

    if tur > 1:
        base_raw = gorsel_cfg.get("orijinal_cikti") or gorsel_cfg.get("cikti")
    else:
        base_raw = gorsel_cfg.get("cikti")
    base_cikti_str = str(base_raw).strip() if base_raw is not None else ""
    base_is_dir = bool(gorsel_cfg.get("cikti_dizin_mi", False))

    if base_cikti_str:
        has_trailing_sep = base_cikti_str.endswith("/") or base_cikti_str.endswith(
            os.sep
        )
        base_abs = os.path.abspath(_expand_user(base_cikti_str))
        base_is_dir = base_is_dir or has_trailing_sep or os.path.isdir(base_abs)
    else:
        base_abs = ""

    if tur > 1:
        abs_cikti, is_dir_target = resolve_revision_output_path(
            base_abs,
            tur,
            overwrite=overwrite,
            explicit_cikti=explicit_cikti,
            is_dir=base_is_dir,
            etiket=etiket,
        )
    else:
        abs_cikti = base_abs
        is_dir_target = base_is_dir

    has_target = bool(abs_cikti)
    base_stem = ""
    user_ext = ""
    ext_fmt: str | None = None
    if has_target:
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
    use_dir_version = (
        has_target
        and is_dir_target
        and tur > 1
        and not overwrite
        and explicit_cikti is None
    )
    dir_ver = (
        _pick_dir_version(abs_cikti, etiket, tur, total_selected)
        if use_dir_version
        else 1
    )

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

        if not has_target:
            final_path = archive_path
        elif is_dir_target:
            desired_fmt = hedef_format if hedef_format != "otomatik" else src_fmt
            desired_ext = FORMAT_EXTENSIONS[desired_fmt]
            if use_dir_version:
                base_name = (
                    f"{etiket}_v{dir_ver}"
                    if idx == 0
                    else f"{etiket}_v{dir_ver}_{idx + 1}"
                )
            else:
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
            "orijinal_cikti": resolved_cikti,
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


def _resolve_grid_columns(count: int, columns: int | None) -> int:
    if columns is not None:
        if isinstance(columns, bool) or not isinstance(columns, int) or columns < 1:
            raise ValueError(f"Invalid columns value: {columns!r}")
        return min(columns, count)
    if count == 2:
        return 2
    if count == 3:
        return 3
    if count == 4:
        return 2
    return 3


def _load_pil_font(image_font_mod: Any, size: int) -> Any:
    font_candidates = (
        "DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "Arial.ttf",
        "segoeui.ttf",
    )
    truetype = getattr(image_font_mod, "truetype", None)
    if callable(truetype):
        for cand in font_candidates:
            try:
                return truetype(cand, size=size)
            except Exception:
                continue
    load_default = getattr(image_font_mod, "load_default", None)
    if callable(load_default):
        try:
            return load_default(size=size)
        except TypeError:
            return load_default()
    return None


def _measure_text_width(draw: Any, text: str, font: Any) -> float:
    textlength = getattr(draw, "textlength", None)
    if callable(textlength):
        try:
            return float(textlength(text, font=font))
        except Exception:
            pass
    if font is not None:
        getbbox = getattr(font, "getbbox", None)
        if callable(getbbox):
            try:
                bbox = getbbox(text)
                return float(bbox[2] - bbox[0])
            except Exception:
                pass
    return float(len(text) * 7)


def _truncate_text_to_width(
    draw: Any, text: str, font: Any, max_width: float
) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        return ""
    if _measure_text_width(draw, clean, font) <= max_width:
        return clean
    ellipsis = "..."
    lo = 0
    hi = len(clean)
    best = ellipsis
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = clean[:mid].rstrip() + ellipsis
        if _measure_text_width(draw, cand, font) <= max_width:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _wrap_text_to_width(
    draw: Any, text: str, font: Any, max_width: float, max_lines: int = 4
) -> list[str]:
    words = str(text or "").split()
    if not words:
        return []
    lines: list[str] = []
    cur = ""
    for idx, word in enumerate(words):
        trial = f"{cur} {word}".strip() if cur else word
        if _measure_text_width(draw, trial, font) <= max_width:
            cur = trial
            continue
        if cur:
            lines.append(cur)
            if len(lines) >= max_lines - 1:
                rest = " ".join(words[idx:])
                lines.append(_truncate_text_to_width(draw, rest, font, max_width))
                return lines
            cur = word
        else:
            lines.append(_truncate_text_to_width(draw, word, font, max_width))
            if len(lines) >= max_lines:
                return lines
            cur = ""
    if cur and len(lines) < max_lines:
        lines.append(_truncate_text_to_width(draw, cur, font, max_width))
    return lines


def _draw_text_safe(
    draw: Any,
    xy: tuple[int, int],
    text: str,
    fill: tuple[int, int, int],
    font: Any,
) -> None:
    try:
        draw.text(xy, text, fill=fill, font=font)
    except UnicodeEncodeError:
        ascii_safe = (
            text.translate(_ASCII_TR_MAP)
            .encode("latin-1", "replace")
            .decode("latin-1")
        )
        draw.text(xy, ascii_safe, fill=fill, font=font)


def _compute_slot_dimensions(entries: list[dict[str, Any]]) -> tuple[int, int]:
    dims = [
        (int(e["genislik"]), int(e["yukseklik"]))
        for e in entries
        if e.get("_valid")
        and isinstance(e.get("genislik"), int)
        and isinstance(e.get("yukseklik"), int)
        and e["genislik"] > 0
        and e["yukseklik"] > 0
    ]
    if not dims:
        return 480, 320
    max_w = max(w for w, _ in dims)
    max_h = max(h for _, h in dims)
    limit = 768
    if max_w > limit or max_h > limit:
        scale = min(limit / max_w, limit / max_h)
        slot_w = max(360, int(round(max_w * scale)))
        slot_h = max(240, int(round(max_h * scale)))
    else:
        slot_w = max(360, min(limit, max_w))
        slot_h = max(240, min(limit, max_h))
    # Keep even dimensions for clean ffmpeg/PNG layout alignment
    slot_w += slot_w % 2
    slot_h += slot_h % 2
    return slot_w, slot_h


def _render_comparison_pillow(
    entries: list[dict[str, Any]],
    abs_out: str,
    *,
    cols: int,
    title: str | None,
    lang: str,
) -> tuple[bool, dict[str, Any] | None]:
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-not-found]
    except Exception:
        return False, None

    count = len(entries)
    rows = (count + cols - 1) // cols
    slot_w, slot_h = _compute_slot_dimensions(entries)
    outer_pad = 24
    gutter = 20
    card_pad = 12
    clean_title = (title or "").strip()
    title_h = 46 if clean_title else 0
    header_h = 54
    card_w = slot_w + 2 * card_pad
    card_h = header_h + slot_h + 2 * card_pad
    canvas_w = outer_pad * 2 + cols * card_w + (cols - 1) * gutter
    canvas_h = outer_pad * 2 + title_h + rows * card_h + (rows - 1) * gutter

    canvas_bg = (15, 23, 42)  # #0f172a
    card_bg = (30, 41, 59)  # #1e293b
    card_border = (51, 65, 85)  # #334155
    header_bg = (22, 32, 50)
    well_bg = (11, 18, 32)
    text_primary = (248, 250, 252)
    text_muted = (148, 163, 184)
    err_bg = (59, 17, 26)
    err_border = (239, 68, 68)
    err_text = (252, 165, 165)

    resampling = getattr(Image, "Resampling", Image)
    lanczos = getattr(resampling, "LANCZOS", getattr(Image, "BICUBIC", 3))

    title_font = _load_pil_font(ImageFont, 20)
    header_font = _load_pil_font(ImageFont, 15)
    meta_font = _load_pil_font(ImageFont, 12)

    tmp_path = ""
    try:
        canvas = Image.new("RGB", (canvas_w, canvas_h), canvas_bg)
        draw = ImageDraw.Draw(canvas)

        if clean_title:
            title_txt = _truncate_text_to_width(
                draw, clean_title, title_font, float(canvas_w - outer_pad * 2)
            )
            _draw_text_safe(draw, (outer_pad, outer_pad + 6), title_txt, text_primary, title_font)

        valid_decoded = 0
        had_valid_input = any(e.get("_valid") for e in entries)

        for idx, entry in enumerate(entries):
            r = idx // cols
            c = idx % cols
            x0 = outer_pad + c * (card_w + gutter)
            y0 = outer_pad + title_h + r * (card_h + gutter)
            x1 = x0 + card_w - 1
            y1 = y0 + card_h - 1

            is_valid = bool(entry.get("_valid"))
            img_path = entry.get("yol")
            tile_err = str(entry.get("hata") or "").strip()
            loaded_rgba: Any = None

            if is_valid and isinstance(img_path, str) and img_path:
                try:
                    with Image.open(img_path) as im:
                        im.load()
                        loaded_rgba = im.convert("RGBA")
                    valid_decoded += 1
                except Exception as exc:
                    is_valid = False
                    loaded_rgba = None
                    tile_err = tile_err or str(exc)

            border_col = card_border if is_valid else err_border
            bg_col = card_bg if is_valid else err_bg
            draw.rectangle([x0, y0, x1, y1], fill=bg_col, outline=border_col, width=2)

            # Header strip
            hdr_y1 = y0 + header_h
            draw.rectangle(
                [x0 + 2, y0 + 2, x1 - 2, hdr_y1],
                fill=header_bg if is_valid else (74, 21, 33),
            )
            draw.line([x0 + 2, hdr_y1, x1 - 2, hdr_y1], fill=border_col, width=1)

            lbl = str(entry.get("etiket") or "?")
            caption = str(entry.get("baslik") or entry.get("prompt") or "").strip()
            line1_raw = f"[{lbl}] {caption}".strip() if caption else f"[{lbl}]"
            line1 = _truncate_text_to_width(
                draw, line1_raw, header_font, float(card_w - 2 * card_pad)
            )
            _draw_text_safe(
                draw, (x0 + card_pad, y0 + 8), line1, text_primary, header_font
            )

            if is_valid:
                w_val = entry.get("genislik")
                h_val = entry.get("yukseklik")
                fmt_val = str(entry.get("format") or "").upper()
                dims = f"{w_val}x{h_val}" if (w_val and h_val) else ""
                meta_txt = " ".join(p for p in (dims, fmt_val) if p)
                _draw_text_safe(
                    draw, (x0 + card_pad, y0 + 30), meta_txt, text_muted, meta_font
                )
            else:
                err_badge = "ERROR" if lang == "en" else "HATA"
                _draw_text_safe(
                    draw, (x0 + card_pad, y0 + 30), err_badge, err_text, meta_font
                )

            slot_x = x0 + card_pad
            slot_y = hdr_y1 + card_pad

            if is_valid and loaded_rgba is not None:
                draw.rectangle(
                    [slot_x, slot_y, slot_x + slot_w - 1, slot_y + slot_h - 1],
                    fill=well_bg,
                )
                iw, ih = loaded_rgba.size
                if iw > 0 and ih > 0:
                    scale = min(slot_w / iw, slot_h / ih, 4.0)
                    new_w = max(1, min(slot_w, int(round(iw * scale))))
                    new_h = max(1, min(slot_h, int(round(ih * scale))))
                    if (new_w, new_h) != (iw, ih):
                        resized = loaded_rgba.resize((new_w, new_h), lanczos)
                    else:
                        resized = loaded_rgba
                    paste_x = slot_x + (slot_w - new_w) // 2
                    paste_y = slot_y + (slot_h - new_h) // 2
                    alpha_ch = resized.split()[3]
                    canvas.paste(resized.convert("RGB"), (paste_x, paste_y), mask=alpha_ch)
            else:
                draw.rectangle(
                    [slot_x, slot_y, slot_x + slot_w - 1, slot_y + slot_h - 1],
                    fill=(43, 13, 21),
                    outline=err_border,
                    width=1,
                )
                err_heading = "Failed to generate" if lang == "en" else "Üretilemedi"
                _draw_text_safe(
                    draw,
                    (slot_x + 16, slot_y + 24),
                    err_heading,
                    err_text,
                    header_font,
                )
                wrapped = _wrap_text_to_width(
                    draw,
                    tile_err or err_heading,
                    meta_font,
                    float(max(80, slot_w - 32)),
                    max_lines=6,
                )
                for line_idx, wline in enumerate(wrapped):
                    _draw_text_safe(
                        draw,
                        (slot_x + 16, slot_y + 52 + line_idx * 18),
                        wline,
                        err_text,
                        meta_font,
                    )

        if had_valid_input and valid_decoded == 0:
            return False, None

        dst_dir = os.path.dirname(abs_out) or "."
        fd, tmp_path = tempfile.mkstemp(
            prefix=f".baton_cmp_{os.getpid()}_",
            suffix=".png",
            dir=dst_dir,
        )
        os.close(fd)
        canvas.save(tmp_path, format="PNG")
        if not _finalize_converted_temp(tmp_path, abs_out, "png"):
            return False, None
        info = inspect_image(abs_out)
        return True, info
    except Exception:
        return False, None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            _unlink_quiet(tmp_path)


def _render_comparison_ffmpeg(
    valid_entries: list[dict[str, Any]],
    abs_out: str,
    *,
    columns: int | None,
) -> tuple[bool, dict[str, Any] | None]:
    if len(valid_entries) < 2:
        return False, None
    exe = _platform.find_executable("ffmpeg")
    if not exe:
        return False, None

    n = len(valid_entries)
    cols = _resolve_grid_columns(n, columns)
    rows = (n + cols - 1) // cols
    tile_w, tile_h = _compute_slot_dimensions(valid_entries)

    parts: list[str] = []
    for i in range(n):
        parts.append(
            f"[{i}:v]format=rgba,"
            f"scale={tile_w}:{tile_h}:force_original_aspect_ratio=decrease,"
            f"pad={tile_w}:{tile_h}:(ow-iw)/2:(oh-ih)/2:color=#0f172a,"
            f"setsar=1[v{i}]"
        )
    inputs_str = "".join(f"[v{i}]" for i in range(n))
    if rows == 1:
        parts.append(f"{inputs_str}hstack=inputs={n}[out]")
    else:
        layout = "|".join(
            f"{(i % cols) * tile_w}_{(i // cols) * tile_h}" for i in range(n)
        )
        parts.append(f"{inputs_str}xstack=inputs={n}:layout={layout}:fill=#0f172a[out]")
    filter_complex = ";".join(parts)

    prefix = _platform.resolve_exec_cmd(exe)
    dst_dir = os.path.dirname(abs_out) or "."
    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(
            prefix=f".baton_cmp_{os.getpid()}_",
            suffix=".png",
            dir=dst_dir,
        )
        os.close(fd)
        argv = [*prefix, "-y", "-loglevel", "error"]
        for entry in valid_entries:
            argv.extend(["-i", str(entry["yol"])])
        argv.extend(
            [
                "-filter_complex",
                filter_complex,
                "-map",
                "[out]",
                "-frames:v",
                "1",
                tmp_path,
            ]
        )
        proc = subprocess.run(
            argv,
            capture_output=True,
            timeout=90.0,
            **_subprocess_no_window_kwargs(),
        )
        if proc.returncode != 0:
            return False, None
        if not _finalize_converted_temp(tmp_path, abs_out, "png"):
            return False, None
        info = inspect_image(abs_out)
        return True, info
    except Exception:
        return False, None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            _unlink_quiet(tmp_path)


def _image_href_for_html(img_path: str, html_dir: str) -> str:
    abs_img = os.path.abspath(img_path)
    try:
        rel = os.path.relpath(abs_img, html_dir)
        posix_rel = rel.replace(os.sep, "/")
        if os.altsep:
            posix_rel = posix_rel.replace(os.altsep, "/")
        return _url_quote(posix_rel, safe="/:@!$&'()*+,;=-._~")
    except ValueError:
        return Path(abs_img).as_uri()


def _render_comparison_html(
    entries: list[dict[str, Any]],
    abs_out: str,
    *,
    cols: int,
    title: str | None,
    lang: str,
) -> str:
    stem, _ = os.path.splitext(abs_out)
    html_path = f"{stem}.html"
    html_dir = os.path.dirname(html_path) or "."
    os.makedirs(html_dir, exist_ok=True)

    page_title = (title or "").strip() or (
        "Image Comparison" if lang == "en" else "Görsel Karşılaştırma"
    )
    esc_title = html.escape(page_title, quote=True)
    html_lang = "en" if lang == "en" else "tr"

    cards_html: list[str] = []
    for entry in entries:
        lbl = html.escape(str(entry.get("etiket") or "?"), quote=True)
        caption_raw = str(entry.get("baslik") or entry.get("prompt") or "").strip()
        esc_caption = html.escape(caption_raw, quote=True)
        is_valid = bool(entry.get("_valid"))
        img_path = entry.get("yol")
        if is_valid and isinstance(img_path, str) and img_path:
            href = html.escape(_image_href_for_html(img_path, html_dir), quote=True)
            w_val = entry.get("genislik")
            h_val = entry.get("yukseklik")
            fmt_val = str(entry.get("format") or "").upper()
            meta_parts = []
            if w_val and h_val:
                meta_parts.append(f"{w_val}x{h_val}")
            if fmt_val:
                meta_parts.append(fmt_val)
            meta_str = html.escape(" ".join(meta_parts), quote=True)
            alt_str = html.escape(f"[{entry.get('etiket')}] {caption_raw}".strip(), quote=True)
            cards_html.append(
                "    <article class=\"card\">\n"
                "      <header class=\"card-hdr\">\n"
                f"        <div class=\"card-title\"><span class=\"badge\">[{lbl}]</span> {esc_caption}</div>\n"
                f"        <div class=\"card-meta\">{meta_str}</div>\n"
                "      </header>\n"
                f"      <div class=\"card-body\"><a href=\"{href}\" target=\"_blank\" rel=\"noopener\"><img src=\"{href}\" alt=\"{alt_str}\" /></a></div>\n"
                "    </article>"
            )
        else:
            err_label = "ERROR" if lang == "en" else "HATA"
            err_msg = html.escape(
                str(
                    entry.get("hata")
                    or ("Image not generated" if lang == "en" else "Görsel üretilemedi")
                ),
                quote=True,
            )
            cards_html.append(
                "    <article class=\"card card-error\">\n"
                "      <header class=\"card-hdr\">\n"
                f"        <div class=\"card-title\"><span class=\"badge badge-err\">[{lbl}]</span> {esc_caption}</div>\n"
                f"        <div class=\"card-meta err-text\">{err_label}</div>\n"
                "      </header>\n"
                f"      <div class=\"card-body err-box\">{err_msg}</div>\n"
                "    </article>"
            )

    doc = (
        f"<!DOCTYPE html>\n"
        f"<html lang=\"{html_lang}\">\n"
        "<head>\n"
        "  <meta charset=\"utf-8\" />\n"
        "  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />\n"
        f"  <title>{esc_title}</title>\n"
        "  <style>\n"
        "    body { margin: 0; padding: 24px; background: #0f172a; color: #f8fafc; font-family: system-ui, -apple-system, sans-serif; }\n"
        "    h1 { margin: 0 0 20px; font-size: 20px; font-weight: 600; }\n"
        f"    .grid {{ display: grid; grid-template-columns: repeat({cols}, minmax(0, 1fr)); gap: 20px; }}\n"
        "    .card { background: #1e293b; border: 1px solid #334155; border-radius: 8px; overflow: hidden; display: flex; flex-direction: column; }\n"
        "    .card-error { background: #3b111a; border-color: #ef4444; }\n"
        "    .card-hdr { padding: 10px 14px; background: #162032; border-bottom: 1px solid #334155; }\n"
        "    .card-error .card-hdr { background: #4a1521; border-bottom-color: #ef4444; }\n"
        "    .card-title { font-size: 14px; font-weight: 600; word-break: break-word; }\n"
        "    .badge { color: #38bdf8; }\n"
        "    .badge-err, .err-text { color: #fca5a5; }\n"
        "    .card-meta { margin-top: 4px; font-size: 12px; color: #94a3b8; }\n"
        "    .card-body { padding: 12px; background: #0b1220; flex: 1; display: flex; align-items: center; justify-content: center; min-height: 200px; }\n"
        "    .card-body img { max-width: 100%; max-height: 768px; object-fit: contain; display: block; }\n"
        "    .err-box { background: #2b0d15; color: #fca5a5; font-size: 13px; text-align: center; word-break: break-word; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        f"  <h1>{esc_title}</h1>\n"
        "  <main class=\"grid\">\n"
        + "\n".join(cards_html)
        + "\n  </main>\n"
        "</body>\n"
        "</html>\n"
    )

    fd, tmp_path = tempfile.mkstemp(
        prefix=f".baton_cmp_{os.getpid()}_",
        suffix=".html",
        dir=html_dir,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(doc)
            f.flush()
            os.fsync(f.fileno())
        if not _platform.IS_WINDOWS:
            try:
                os.chmod(tmp_path, 0o644)
            except OSError:
                pass
        _platform.atomic_replace(tmp_path, html_path)
    except Exception:
        _unlink_quiet(tmp_path)
        raise
    return html_path


def build_comparison_sheet(
    entries: list[dict[str, Any]],
    output_path: str,
    *,
    title: str | None = None,
    columns: int | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Render a side-by-side comparison sheet (Pillow -> ffmpeg -> HTML fallback)."""
    eff_lang = _resolve_lang(lang)
    if not isinstance(entries, list) or len(entries) < 2:
        raise ValueError(
            "Comparison sheet requires at least 2 entries."
            if eff_lang == "en"
            else "Karşılaştırma sayfası için en az 2 seçenek gereklidir."
        )
    if not isinstance(output_path, str) or not output_path.strip() or "\x00" in output_path:
        raise ValueError(
            f"Invalid comparison output path: {output_path!r}"
            if eff_lang == "en"
            else f"Geçersiz karşılaştırma çıktı yolu: {output_path!r}"
        )

    cols = _resolve_grid_columns(len(entries), columns)
    abs_out = os.path.abspath(_expand_user(output_path.strip()))
    out_dir = os.path.dirname(abs_out)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(entries):
        if not isinstance(raw, dict):
            raise ValueError(
                f"Comparison entry at index {idx} must be a dict."
                if eff_lang == "en"
                else f"Karşılaştırma öğesi ({idx}) sözlük olmalıdır."
            )
        default_lbl = (
            _COMPARE_LABELS[idx] if idx < len(_COMPARE_LABELS) else str(idx + 1)
        )
        lbl = str(raw.get("etiket") or default_lbl).strip() or default_lbl
        prompt_val = str(raw.get("prompt") or "").strip()
        baslik_val = str(raw.get("baslik") or prompt_val).strip()
        raw_yol = raw.get("yol")
        yol_str = (
            os.path.abspath(_expand_user(raw_yol.strip()))
            if isinstance(raw_yol, str) and raw_yol.strip()
            else None
        )
        hata_str = str(raw.get("hata") or "").strip() or None
        fmt = raw.get("format")
        genislik = raw.get("genislik")
        yukseklik = raw.get("yukseklik")
        valid = False

        if yol_str:
            try:
                info = inspect_image(yol_str)
                fmt = info["format"]
                genislik = info["width"]
                yukseklik = info["height"]
                valid = True
            except ValueError as exc:
                valid = False
                if not hata_str:
                    hata_str = str(exc)
        else:
            if not hata_str:
                hata_str = (
                    "Image not generated"
                    if eff_lang == "en"
                    else "Görsel üretilemedi"
                )

        normalized.append(
            {
                "etiket": lbl,
                "baslik": baslik_val,
                "prompt": prompt_val or baslik_val,
                "yol": yol_str,
                "format": fmt,
                "genislik": genislik,
                "yukseklik": yukseklik,
                "hata": hata_str,
                "_valid": valid,
            }
        )

    public_entries = [
        {k: v for k, v in item.items() if not k.startswith("_")}
        for item in normalized
    ]
    uyarilar: list[str] = []

    # Renderer 1: Pillow
    ok_pil, pil_info = _render_comparison_pillow(
        normalized, abs_out, cols=cols, title=title, lang=eff_lang
    )
    if ok_pil and pil_info is not None:
        return {
            "yol": abs_out,
            "format": "png",
            "genislik": pil_info.get("width"),
            "yukseklik": pil_info.get("height"),
            "boyut": os.path.getsize(abs_out),
            "yontem": "pillow",
            "secenekler": public_entries,
            "uyarilar": uyarilar,
        }

    # Renderer 2: ffmpeg (requires >= 2 valid images)
    valid_entries = [e for e in normalized if e.get("_valid")]
    failed_labels = [e["etiket"] for e in normalized if not e.get("_valid")]
    ok_ff, ff_info = _render_comparison_ffmpeg(
        valid_entries, abs_out, columns=columns
    )
    if ok_ff and ff_info is not None:
        if failed_labels:
            joined = ", ".join(failed_labels)
            uyarilar.append(
                f"Failed variant(s) ({joined}) were omitted in ffmpeg comparison mode."
                if eff_lang == "en"
                else f"Başarısız seçenekler ({joined}) ffmpeg karşılaştırma modunda dışarıda bırakıldı."
            )
        return {
            "yol": abs_out,
            "format": "png",
            "genislik": ff_info.get("width"),
            "yukseklik": ff_info.get("height"),
            "boyut": os.path.getsize(abs_out),
            "yontem": "ffmpeg",
            "secenekler": public_entries,
            "uyarilar": uyarilar,
        }

    # Renderer 3: Zero-dependency HTML fallback
    html_path = _render_comparison_html(
        normalized, abs_out, cols=cols, title=title, lang=eff_lang
    )
    uyarilar.append(
        "Pillow and ffmpeg are unavailable; generated an HTML comparison page instead of a PNG sheet."
        if eff_lang == "en"
        else "Pillow ve ffmpeg kullanılamadığı için PNG yerine HTML karşılaştırma sayfası oluşturuldu."
    )
    return {
        "yol": html_path,
        "format": "html",
        "genislik": None,
        "yukseklik": None,
        "boyut": os.path.getsize(html_path),
        "yontem": "html",
        "secenekler": public_entries,
        "uyarilar": uyarilar,
    }


def prepare_kiyasla_configs(
    etiket: str,
    *,
    secenekler: list[str],
    cikti: str | None = None,
    karsilastirma: str | None = None,
    referanslar: list[str] | None = None,
    oran: str | None = None,
    seffaf: bool = False,
    stil: str | None = None,
    hedef_format: str = "otomatik",
    cwd: str | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Validate A/B comparison options (2..6) and prepare per-variant image configs."""
    eff_lang = _resolve_lang(lang)
    if (
        isinstance(secenekler, (str, bytes))
        or not isinstance(secenekler, (list, tuple))
        or not (2 <= len(secenekler) <= 6)
    ):
        raise ValueError(
            "Image comparison requires between 2 and 6 prompt options."
            if eff_lang == "en"
            else "Görsel karşılaştırma için 2 ile 6 arasında istem (seçenek) gereklidir."
        )

    cleaned_prompts: list[str] = []
    for idx, opt in enumerate(secenekler):
        if not isinstance(opt, str) or not opt.strip():
            lbl = _COMPARE_LABELS[idx]
            raise ValueError(
                f"Option {lbl} prompt cannot be empty."
                if eff_lang == "en"
                else f"Seçenek {lbl} istemi boş olamaz."
            )
        cleaned_prompts.append(opt.strip())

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

    base_cwd = (
        os.path.abspath(_expand_user(cwd))
        if isinstance(cwd, str) and cwd.strip()
        else os.getcwd()
    )
    etiket_name = str(etiket or "kiyas").strip() or "kiyas"

    implied_comp: str | None = None
    if cikti is None or not str(cikti).strip():
        out_dir = os.path.abspath(os.path.join(base_cwd, f"{etiket_name}_kiyas"))
    else:
        raw_cikti = str(cikti).strip()
        if "\x00" in raw_cikti:
            raise ValueError(
                f"Invalid output path: {cikti!r}"
                if eff_lang == "en"
                else f"Geçersiz çıktı yolu: {cikti!r}"
            )
        has_trailing_sep = raw_cikti.endswith("/") or raw_cikti.endswith(os.sep)
        exp_cikti = _expand_user(raw_cikti)
        abs_cikti = (
            os.path.abspath(exp_cikti)
            if os.path.isabs(exp_cikti)
            else os.path.abspath(os.path.join(base_cwd, exp_cikti))
        )
        _, raw_ext = os.path.splitext(abs_cikti)
        has_img_ext = raw_ext.lower() in EXT_TO_FORMAT
        if has_trailing_sep or os.path.isdir(abs_cikti) or not has_img_ext:
            out_dir = abs_cikti
        else:
            implied_comp = abs_cikti
            out_dir = os.path.dirname(abs_cikti) or base_cwd

    if karsilastirma is not None and str(karsilastirma).strip():
        raw_comp = str(karsilastirma).strip()
        if "\x00" in raw_comp:
            raise ValueError(
                f"Invalid comparison path: {karsilastirma!r}"
                if eff_lang == "en"
                else f"Geçersiz karşılaştırma yolu: {karsilastirma!r}"
            )
        comp_trailing = raw_comp.endswith("/") or raw_comp.endswith(os.sep)
        exp_comp = _expand_user(raw_comp)
        abs_comp = (
            os.path.abspath(exp_comp)
            if os.path.isabs(exp_comp)
            else os.path.abspath(os.path.join(base_cwd, exp_comp))
        )
        if comp_trailing or os.path.isdir(abs_comp):
            comp_path = os.path.join(abs_comp, f"{etiket_name}_karsilastirma.png")
        else:
            comp_path = abs_comp
    elif implied_comp is not None:
        comp_path = implied_comp
    else:
        comp_path = os.path.join(out_dir, f"{etiket_name}_karsilastirma.png")

    ext = FORMAT_EXTENSIONS.get(norm_fmt, "")
    varyantlar: list[dict[str, Any]] = []
    for idx, opt_prompt in enumerate(cleaned_prompts):
        lbl = _COMPARE_LABELS[idx]
        sub_tag = f"{etiket_name}-{lbl}"
        sub_out = os.path.join(out_dir, f"{etiket_name}_{lbl}{ext}")
        prepared = prepare_gorsel_config(
            sub_tag,
            prompt=opt_prompt,
            cikti=sub_out,
            referanslar=referanslar,
            oran=oran,
            seffaf=seffaf,
            stil=stil,
            adet=1,
            hedef_format=hedef_format,
            cwd=base_cwd,
            lang=eff_lang,
        )
        varyantlar.append(
            {
                "harf": lbl,
                "etiket": sub_tag,
                "prompt": opt_prompt,
                "hedef_cikti": sub_out,
                "prepared": prepared,
            }
        )

    return {
        "cikti_dizin": out_dir,
        "karsilastirma_yol": comp_path,
        "varyantlar": varyantlar,
    }


def format_compare_summary(
    result: dict[str, Any], lang: str | None = None
) -> list[str]:
    """Format a concise bilingual summary of a side-by-side image comparison sheet."""
    if not isinstance(result, dict):
        return []
    eff_lang = _resolve_lang(lang)
    yol = str(result.get("yol") or "")
    fmt = str(result.get("format") or "?").upper()
    w = result.get("genislik")
    h = result.get("yukseklik")
    boyut = result.get("boyut")
    yontem = str(result.get("yontem") or "?")
    secenekler = result.get("secenekler")
    items = secenekler if isinstance(secenekler, list) else []
    uyarilar = result.get("uyarilar")
    warnings = (
        [w_msg for w_msg in uyarilar if isinstance(w_msg, str) and w_msg.strip()]
        if isinstance(uyarilar, list)
        else []
    )

    lines: list[str] = []
    if yol:
        details: list[str] = []
        if w is not None and h is not None:
            details.append(f"{w}x{h}")
        details.append(fmt)
        if boyut is not None:
            details.append(_format_byte_size(boyut))
        details.append(yontem)
        label = (
            "Comparison sheet" if eff_lang == "en" else "Karşılaştırma sayfası"
        )
        lines.append(f"{label}: {yol} ({', '.join(details)})")

    for item in items:
        if not isinstance(item, dict):
            continue
        lbl = str(item.get("etiket") or item.get("harf") or "?")
        item_yol = str(item.get("yol") or "")
        item_err = str(item.get("hata") or "").strip()
        if item_yol and not item_err:
            v_details: list[str] = []
            iw = item.get("genislik")
            ih = item.get("yukseklik")
            if iw is not None and ih is not None:
                v_details.append(f"{iw}x{ih}")
            ifmt = str(item.get("format") or "").strip()
            if ifmt:
                v_details.append(ifmt.upper())
            suffix = f" ({', '.join(v_details)})" if v_details else ""
            lines.append(f"  [{lbl}] {item_yol}{suffix}")
        else:
            err_tag = "ERROR" if eff_lang == "en" else "HATA"
            err_txt = item_err or ("Failed" if eff_lang == "en" else "Başarısız")
            lines.append(f"  [{lbl}] {err_tag}: {err_txt}")

    for warn in warnings:
        prefix = "Warning" if eff_lang == "en" else "Uyarı"
        lines.append(f"  {prefix}: {warn}")

    return lines
