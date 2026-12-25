"""Native Antigravity multimodal media analysis helpers (baton medya / media)."""

from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
from typing import Any

from baton import _platform, mesajlar

MEDIA_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "video": (".mp4", ".webm", ".mov"),
    "ses": (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".flac"),
    "belge": (".pdf", ".docx", ".doc", ".pptx", ".ppt", ".odt", ".odp"),
    "tablo": (".xlsx", ".xls", ".ods"),
    "gorsel": (".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif"),
}

EXTENSION_TO_KIND: dict[str, str] = {
    ext: kind
    for kind, exts in MEDIA_EXTENSIONS.items()
    for ext in exts
}

SUPPORTED_EXTENSIONS: tuple[str, ...] = tuple(EXTENSION_TO_KIND.keys())

RESOLUTION_ALIASES: dict[str, str] = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "dusuk": "low",
    "düşük": "low",
    "orta": "medium",
    "yuksek": "high",
    "yüksek": "high",
}

MAX_PAGE_SPAN = 100
MAX_FPS = 24.0

_HMS_RE = re.compile(r"^([0-9]+):([0-5][0-9]):([0-5][0-9])$")
_MS_RE = re.compile(r"^([0-9]+):([0-5][0-9])$")
_SEC_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)[sS]?$")
_PAGE_RANGE_RE = re.compile(r"^([0-9]+)(?:\s*-\s*([0-9]+))?$")

_KIND_LABELS: dict[str, dict[str, str]] = {
    "tr": {
        "video": "video",
        "ses": "ses",
        "belge": "belge",
        "tablo": "tablo",
        "gorsel": "görsel",
    },
    "en": {
        "video": "video",
        "ses": "audio",
        "belge": "document",
        "tablo": "spreadsheet",
        "gorsel": "image",
    },
}


def _resolve_lang(lang: str | None = None) -> str:
    """Resolve active language ('en' or 'tr')."""
    if lang is not None and str(lang).strip():
        return "en" if str(lang).strip().lower() == "en" else "tr"
    return mesajlar.get_lang()


def _expand_user(path: str) -> str:
    if path == "~":
        return _platform.get_home_dir()
    if path.startswith("~/") or (os.sep != "/" and path.startswith(f"~{os.sep}")):
        return os.path.join(_platform.get_home_dir(), path[2:])
    return os.path.expanduser(path)


def _format_supported_formats(lang: str) -> str:
    parts = [
        f"{_KIND_LABELS[lang][kind]} ({', '.join(exts)})"
        for kind, exts in MEDIA_EXTENSIONS.items()
    ]
    return "; ".join(parts)


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def _parse_time_token(token: str) -> tuple[float, str] | None:
    """Parse a single timestamp token (HH:MM:SS, MM:SS, or seconds[s])."""
    cleaned = token.strip()
    if not cleaned:
        return None
    m_hms = _HMS_RE.fullmatch(cleaned)
    if m_hms:
        hours, minutes, seconds = (
            int(m_hms.group(1)),
            int(m_hms.group(2)),
            int(m_hms.group(3)),
        )
        return float(hours * 3600 + minutes * 60 + seconds), cleaned
    m_ms = _MS_RE.fullmatch(cleaned)
    if m_ms:
        minutes, seconds = int(m_ms.group(1)), int(m_ms.group(2))
        return float(minutes * 60 + seconds), cleaned
    m_sec = _SEC_RE.fullmatch(cleaned)
    if m_sec:
        val = float(m_sec.group(1))
        if not math.isfinite(val):
            return None
        norm = cleaned[:-1] + "s" if cleaned.endswith(("s", "S")) else cleaned
        return val, norm
    return None


def _parse_time_range_ms(raw: str) -> tuple[int, int]:
    """Convert a validated time range string to (start_ms, end_ms)."""
    start_tok, end_tok = raw.split("-", 1)
    start_parsed = _parse_time_token(start_tok)
    end_parsed = _parse_time_token(end_tok)
    if start_parsed is None or end_parsed is None:
        raise ValueError(f"Invalid time range: '{raw}'")
    return int(round(start_parsed[0] * 1000)), int(round(end_parsed[0] * 1000))


def _parse_page_bounds(raw: str) -> tuple[int, int]:
    """Convert a validated page range string to 1-indexed (start_page, end_page)."""
    m = _PAGE_RANGE_RE.fullmatch(raw.strip())
    if not m:
        raise ValueError(f"Invalid page range: '{raw}'")
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) is not None else start
    return start, end


def _subprocess_no_window_kwargs() -> dict[str, Any]:
    if _platform.IS_WINDOWS and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def detect_audio_container_issue(path: str) -> str | None:
    """Detect audio files whose container header causes MIME sniffers to treat them as video.

    For example, Samsung/Android voice recorders write `.m4a` files with an ISO-BMFF
    `ftyp3gp4`/`ftyp3gp5` major brand (`video/3gpp`), which `read_file(AudioOptions)`
    rejects unless remuxed/transcoded to a clean audio container.
    """
    try:
        with open(path, "rb") as f:
            head = f.read(32)
    except OSError:
        return None
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12].lower()
        if brand.startswith((b"3gp", b"3g2")):
            return "video/3gpp"
    if len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    return None


def _is_valid_mp3_bytes(path: str) -> bool:
    try:
        if os.path.getsize(path) <= 0:
            return False
        with open(path, "rb") as f:
            head = f.read(4)
    except OSError:
        return False
    if len(head) < 2:
        return False
    if head[:3] == b"ID3":
        return True
    return head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


def _sanitize_stem(path: str, idx: int) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    if not cleaned:
        cleaned = f"audio_{idx}"
    return cleaned[:48]


def normalize_audio_files(
    files: list[dict[str, Any]],
    *,
    staging_dir: str | None = None,
    lang: str | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Transcode mismatched-container audio files (e.g. Samsung 3gpp .m4a) into clean MP3.

    Never modifies the original user file; writes clean copies inside `staging_dir`
    when `ffmpeg` is available and returns `(updated_files, extra_oku_dirs, notices)`.
    """
    eff_lang = _resolve_lang(lang)
    updated: list[dict[str, Any]] = []
    extra_oku_dirs: list[str] = []
    notices: list[str] = []
    seen_extra: set[str] = set()

    for idx, item in enumerate(files, start=1):
        if item.get("tur") != "ses":
            updated.append(item)
            continue

        src_path = str(item["yol"])
        issue = detect_audio_container_issue(src_path)
        if not issue:
            updated.append(item)
            continue

        if not staging_dir:
            updated.append({**item, "kaynak_mime_sorunu": issue})
            continue

        ffmpeg_bin = _platform.find_executable("ffmpeg")
        base_name = os.path.basename(src_path)
        if not ffmpeg_bin:
            updated.append({**item, "kaynak_mime_sorunu": issue})
            if eff_lang == "en":
                notices.append(
                    f"Warning: '{base_name}' has a {issue} container header that AudioOptions "
                    "may reject, and `ffmpeg` was not found for automatic MP3 conversion."
                )
            else:
                notices.append(
                    f"Uyarı: '{base_name}' dosyası AudioOptions'ın reddedebileceği {issue} "
                    "kapsayıcı başlığı taşıyor; otomatik MP3 dönüşümü için `ffmpeg` bulunamadı."
                )
            continue

        staging_abs = os.path.abspath(staging_dir)
        os.makedirs(staging_abs, exist_ok=True)
        dst_name = f"{_sanitize_stem(src_path, idx)}_{idx}.mp3"
        dst_path = os.path.join(staging_abs, dst_name)
        fd, tmp_path = tempfile.mkstemp(
            prefix=f".baton_aud_{os.getpid()}_",
            suffix=".mp3",
            dir=staging_abs,
        )
        os.close(fd)
        converted_ok = False
        try:
            proc = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    src_path,
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "44100",
                    "-b:a",
                    "64k",
                    tmp_path,
                ],
                capture_output=True,
                text=True,
                timeout=180,
                **_subprocess_no_window_kwargs(),
            )
            if proc.returncode == 0 and _is_valid_mp3_bytes(tmp_path):
                _platform.atomic_replace(tmp_path, dst_path)
                converted_ok = True
        except (OSError, subprocess.TimeoutExpired):
            converted_ok = False
        finally:
            if not converted_ok and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        if converted_ok:
            new_size = os.path.getsize(dst_path)
            updated.append(
                {
                    "yol": dst_path,
                    "orijinal_yol": src_path,
                    "tur": "ses",
                    "uzanti": ".mp3",
                    "boyut": new_size,
                    "donusturuldu": True,
                    "kaynak_mime_sorunu": issue,
                }
            )
            key = os.path.normcase(staging_abs)
            if key not in seen_extra:
                seen_extra.add(key)
                extra_oku_dirs.append(staging_abs)
            if eff_lang == "en":
                notices.append(
                    f"Info: '{base_name}' had a {issue} container header; prepared a clean "
                    f"MP3 copy ({_format_size(new_size)}) for AudioOptions without modifying the original."
                )
            else:
                notices.append(
                    f"Bilgi: '{base_name}' dosyasında {issue} kapsayıcı başlığı algılandı; "
                    f"orijinale dokunmadan AudioOptions için temiz MP3 kopyası ({_format_size(new_size)}) hazırlandı."
                )
        else:
            updated.append({**item, "kaynak_mime_sorunu": issue})
            if eff_lang == "en":
                notices.append(
                    f"Warning: '{base_name}' has a {issue} container header and automatic "
                    "ffmpeg MP3 conversion failed; passing original file."
                )
            else:
                notices.append(
                    f"Uyarı: '{base_name}' dosyasında {issue} başlığı algılandı ancak otomatik "
                    "ffmpeg MP3 dönüşümü başarısız oldu; orijinal dosya iletiliyor."
                )

    return updated, extra_oku_dirs, notices


def classify_media_file(path: str) -> dict[str, Any]:
    """Resolve, verify, and classify a local media file by extension."""
    lang = _resolve_lang()
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        msg = (
            f"Invalid media file path: {path!r}"
            if lang == "en"
            else f"Geçersiz medya dosya yolu: {path!r}"
        )
        raise ValueError(msg)

    abs_path = os.path.abspath(_expand_user(path.strip()))
    if os.path.isdir(abs_path):
        msg = (
            f"Media path is a directory, not a file: {abs_path}"
            if lang == "en"
            else f"Medya yolu bir dizin, dosya değil: {abs_path}"
        )
        raise ValueError(msg)
    if not os.path.exists(abs_path):
        msg = (
            f"Media file not found: {abs_path}"
            if lang == "en"
            else f"Medya dosyası bulunamadı: {abs_path}"
        )
        raise ValueError(msg)
    if not os.path.isfile(abs_path):
        msg = (
            f"Media path is not a regular file: {abs_path}"
            if lang == "en"
            else f"Medya yolu normal bir dosya değil: {abs_path}"
        )
        raise ValueError(msg)

    _, raw_ext = os.path.splitext(abs_path)
    ext = raw_ext.lower()
    kind = EXTENSION_TO_KIND.get(ext)
    if not kind:
        supported = _format_supported_formats(lang)
        msg = (
            f"Unsupported media format '{ext or '(none)'}' for '{abs_path}'. "
            f"Supported formats: {supported}"
            if lang == "en"
            else f"Desteklenmeyen medya biçimi '{ext or '(yok)'}': '{abs_path}'. "
            f"Desteklenen biçimler: {supported}"
        )
        raise ValueError(msg)

    return {
        "yol": abs_path,
        "tur": kind,
        "uzanti": ext,
        "boyut": os.path.getsize(abs_path),
    }


def validate_time_range(raw: str | None) -> str | None:
    """Validate a time range (MM:SS-MM:SS, HH:MM:SS-HH:MM:SS, or 10-45 / 10s-45s)."""
    if raw is None:
        return None
    lang = _resolve_lang()
    if not isinstance(raw, str):
        msg = (
            f"Invalid time range: {raw!r}"
            if lang == "en"
            else f"Geçersiz zaman aralığı: {raw!r}"
        )
        raise ValueError(msg)
    cleaned = raw.strip()
    if not cleaned:
        return None
    parts = cleaned.split("-")
    if len(parts) != 2:
        msg = (
            f"Invalid time range '{raw}'. Expected MM:SS-MM:SS, HH:MM:SS-HH:MM:SS, or seconds (e.g. 10-45, 10s-45s)."
            if lang == "en"
            else f"Geçersiz zaman aralığı '{raw}'. Beklenen biçim: MM:SS-MM:SS, HH:MM:SS-HH:MM:SS veya saniye (ör. 10-45, 10s-45s)."
        )
        raise ValueError(msg)

    start_parsed = _parse_time_token(parts[0])
    end_parsed = _parse_time_token(parts[1])
    if start_parsed is None or end_parsed is None:
        msg = (
            f"Invalid time range '{raw}'. Expected MM:SS-MM:SS, HH:MM:SS-HH:MM:SS, or seconds (e.g. 10-45, 10s-45s)."
            if lang == "en"
            else f"Geçersiz zaman aralığı '{raw}'. Beklenen biçim: MM:SS-MM:SS, HH:MM:SS-HH:MM:SS veya saniye (ör. 10-45, 10s-45s)."
        )
        raise ValueError(msg)

    start_sec, start_norm = start_parsed
    end_sec, end_norm = end_parsed
    if start_sec >= end_sec:
        msg = (
            f"Invalid time range '{raw}': start time must be strictly less than end time."
            if lang == "en"
            else f"Geçersiz zaman aralığı '{raw}': başlangıç zamanı bitiş zamanından küçük olmalıdır."
        )
        raise ValueError(msg)

    return f"{start_norm}-{end_norm}"


def validate_page_range(raw: str | None) -> str | None:
    """Validate a 1-indexed page or inclusive page range (N or N-M, max span 100)."""
    if raw is None:
        return None
    lang = _resolve_lang()
    if not isinstance(raw, str):
        msg = (
            f"Invalid page range: {raw!r}"
            if lang == "en"
            else f"Geçersiz sayfa aralığı: {raw!r}"
        )
        raise ValueError(msg)
    cleaned = raw.strip()
    if not cleaned:
        return None
    m = _PAGE_RANGE_RE.fullmatch(cleaned)
    if not m:
        msg = (
            f"Invalid page range '{raw}'. Expected 1-indexed page N or N-M (e.g. 1, 1-10)."
            if lang == "en"
            else f"Geçersiz sayfa aralığı '{raw}'. Beklenen biçim: 1 tabanlı sayfa N veya N-M (ör. 1, 1-10)."
        )
        raise ValueError(msg)

    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) is not None else start
    if start < 1:
        msg = (
            f"Invalid page range '{raw}': page numbers are 1-indexed (must be >= 1)."
            if lang == "en"
            else f"Geçersiz sayfa aralığı '{raw}': sayfa numaraları 1 tabanlıdır (>= 1 olmalıdır)."
        )
        raise ValueError(msg)
    if start > end:
        msg = (
            f"Invalid page range '{raw}': start page ({start}) cannot exceed end page ({end})."
            if lang == "en"
            else f"Geçersiz sayfa aralığı '{raw}': başlangıç sayfası ({start}) bitiş sayfasından ({end}) büyük olamaz."
        )
        raise ValueError(msg)

    span = end - start + 1
    if span > MAX_PAGE_SPAN:
        msg = (
            f"Invalid page range '{raw}': span ({span} pages) exceeds maximum allowed ({MAX_PAGE_SPAN})."
            if lang == "en"
            else f"Geçersiz sayfa aralığı '{raw}': aralık ({span} sayfa) azami sınırı ({MAX_PAGE_SPAN}) aşıyor."
        )
        raise ValueError(msg)

    return f"{start}-{end}" if m.group(2) is not None else str(start)


def validate_fps(raw: float | int | str | None) -> float | None:
    """Validate sampling FPS (must be finite float in (0, 24])."""
    if raw is None:
        return None
    lang = _resolve_lang()
    if isinstance(raw, bool):
        msg = (
            f"Invalid FPS value: {raw!r}. Must be a number in (0, 24]."
            if lang == "en"
            else f"Geçersiz FPS değeri: {raw!r}. (0, 24] aralığında bir sayı olmalıdır."
        )
        raise ValueError(msg)
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return None
        try:
            val = float(cleaned)
        except ValueError as exc:
            msg = (
                f"Invalid FPS value '{raw}': must be a finite number in (0, 24]."
                if lang == "en"
                else f"Geçersiz FPS değeri '{raw}': (0, 24] aralığında sonlu bir sayı olmalıdır."
            )
            raise ValueError(msg) from exc
    elif isinstance(raw, (int, float)):
        val = float(raw)
    else:
        msg = (
            f"Invalid FPS value: {raw!r}. Must be a finite number in (0, 24]."
            if lang == "en"
            else f"Geçersiz FPS değeri: {raw!r}. (0, 24] aralığında sonlu bir sayı olmalıdır."
        )
        raise ValueError(msg)

    if not math.isfinite(val) or val <= 0.0 or val > MAX_FPS:
        msg = (
            f"Invalid FPS value '{raw}': must be finite and within (0, 24]."
            if lang == "en"
            else f"Geçersiz FPS değeri '{raw}': sonlu ve (0, 24] aralığında olmalıdır."
        )
        raise ValueError(msg)
    return val


def validate_resolution(raw: str | None) -> str | None:
    """Validate media detail resolution (low|medium|high or TR aliases dusuk|orta|yuksek)."""
    if raw is None:
        return None
    lang = _resolve_lang()
    if not isinstance(raw, str):
        msg = (
            f"Invalid resolution: {raw!r}. Expected low, medium, or high."
            if lang == "en"
            else f"Geçersiz çözünürlük: {raw!r}. Beklenen: low/dusuk, medium/orta veya high/yuksek."
        )
        raise ValueError(msg)
    cleaned = raw.strip().lower()
    if not cleaned:
        return None
    canonical = RESOLUTION_ALIASES.get(cleaned)
    if canonical is None:
        msg = (
            f"Invalid resolution '{raw}'. Expected one of: low, medium, high (or dusuk, orta, yuksek)."
            if lang == "en"
            else f"Geçersiz çözünürlük '{raw}'. Beklenen değerler: low/dusuk, medium/orta, high/yuksek."
        )
        raise ValueError(msg)
    return canonical


def _default_media_goal(
    kinds: list[str],
    *,
    transkript: bool,
    formuller: bool,
    lang: str,
) -> str:
    """Build a tailored default analysis goal based on detected media kind(s)."""
    kind_set = set(kinds)
    bullets: list[str] = []

    if lang == "en":
        if "video" in kind_set:
            if transkript:
                bullets.append(
                    "Produce a structured speech transcript and timeline of key visual events, "
                    "on-screen text/UI, and transitions with `MM:SS` timestamps."
                )
            else:
                bullets.append(
                    "Summarize the video timeline, key visual scenes, on-screen text/UI, and "
                    "spoken audio highlights with `MM:SS` timestamps."
                )
        if "ses" in kind_set:
            if transkript:
                bullets.append(
                    "Provide an accurate timestamped transcript (`MM:SS`), speaker shifts where "
                    "discernible, and a concise summary of key topics and audio cues."
                )
            else:
                bullets.append(
                    "Summarize spoken content, key topics, decisions, and notable audio events "
                    "with `MM:SS` timestamps."
                )
        if "belge" in kind_set:
            bullets.append(
                "Summarize document structure, core arguments, key figures, tables, and visual "
                "diagrams/slides with exact page numbers."
            )
        if "tablo" in kind_set:
            if formuller:
                bullets.append(
                    "Analyze workbook structure, key metrics, anomalies, and underlying cell "
                    "formulas/calculation dependencies with exact sheet and cell references."
                )
            else:
                bullets.append(
                    "Summarize workbook sheets, columns, key metrics, trends, and anomalies "
                    "with exact sheet and cell references."
                )
        if "gorsel" in kind_set:
            bullets.append(
                "Describe visual layout, legible text/labels, UI/diagram structure, and notable "
                "details or defects observed directly in the image(s)."
            )
        if len(kind_set) > 1:
            bullets.append(
                "Synthesize cross-file relationships, consistencies, and discrepancies across "
                "all provided media files."
            )
    else:
        if "video" in kind_set:
            if transkript:
                bullets.append(
                    "Konuşma transkriptini, önemli görsel sahneleri, ekrandaki metin/arayüz "
                    "öğelerini ve geçişleri `MM:SS` zaman damgalarıyla yapılandırılmış biçimde çıkar."
                )
            else:
                bullets.append(
                    "Videonun zaman çizelgesini, önemli görsel sahneleri, ekrandaki metin/arayüz "
                    "öğelerini ve sesli anlatımdaki ana noktaları `MM:SS` zaman damgalarıyla özetle."
                )
        if "ses" in kind_set:
            if transkript:
                bullets.append(
                    "`MM:SS` zaman damgalı ayrıntılı konuşma transkripti, ayırt edilebilen konuşmacı "
                    "geçişleri ve ana konuların kısa özetini üret."
                )
            else:
                bullets.append(
                    "Ses kaydındaki konuşma içeriğini, ana konuları, kararları ve dikkat çeken "
                    "ses olaylarını `MM:SS` zaman damgalarıyla özetle."
                )
        if "belge" in kind_set:
            bullets.append(
                "Belge yapısını, temel bulguları/argümanları, önemli sayıları, tabloları ve "
                "görsel diyagram/slaytları kesin sayfa numaralarıyla özetle."
            )
        if "tablo" in kind_set:
            if formuller:
                bullets.append(
                    "Çalışma kitabının yapısını, temel metrikleri, anormallikleri ve hücre "
                    "formüllerini/hesaplama bağımlılıklarını sayfa adı ve hücre referanslarıyla analiz et."
                )
            else:
                bullets.append(
                    "Çalışma kitabındaki sayfaları, sütunları, temel metrikleri, eğilimleri ve "
                    "anormallikleri sayfa adı ve hücre referanslarıyla özetle."
                )
        if "gorsel" in kind_set:
            bullets.append(
                "Görsel düzeni, okunabilir metin/etiketleri, arayüz/diyagram yapısını ve doğrudan "
                "gözlemlenen önemli ayrıntı veya kusurları açıkla."
            )
        if len(kind_set) > 1:
            bullets.append(
                "Verilen tüm medya dosyaları arasındaki ilişkileri, tutarlılıkları ve çelişkileri "
                "birleştirerek özetle."
            )

    return "\n".join(f"- {b}" for b in bullets)


def _build_read_file_instructions(
    kinds: list[str],
    *,
    zaman: str | None,
    sayfa: str | None,
    fps: float | None,
    cozunurluk: str | None,
    transkript: bool,
    formuller: bool,
    sayfa_adi: str | None,
    lang: str,
) -> list[str]:
    """Generate per-kind native Antigravity read_file multimodal tool instructions."""
    kind_set = set(kinds)
    lines: list[str] = []

    time_hint = ""
    if zaman:
        try:
            start_ms, end_ms = _parse_time_range_ms(zaman)
            time_hint = f" (`StartTime={start_ms}`, `EndTime={end_ms}` ms for `{zaman}`)"
        except ValueError:
            time_hint = f" (`{zaman}`)"

    page_hint = ""
    if sayfa:
        try:
            p_start, p_end = _parse_page_bounds(sayfa)
            page_hint = f" (`StartPage={p_start}`, `EndPage={p_end}`)"
        except ValueError:
            page_hint = f" (`{sayfa}`)"

    if lang == "en":
        lines.append(
            "- Inspect EVERY listed media file directly using Antigravity's native multimodal "
            "`read_file` tool. Do NOT skip binary/media files and do NOT claim you cannot read "
            "video, audio, PDF/Office documents, spreadsheets, or images—native `read_file` "
            "handles all of them."
        )
        if "video" in kind_set:
            layers = (
                '`["frames", "transcript"]` (add `"audio"` when tone/non-speech sound matters)'
                if transkript
                else '`["frames", "audio"]` (or add `"transcript"` for speech skimming)'
            )
            fps_part = f", `FPS={fps:g}`" if fps is not None else " (adjust `FPS` to cover the window within the frame cap)"
            res_part = f', `MediaResolution="{cozunurluk}"`' if cozunurluk else ""
            lines.append(
                f"- **Video (`VideoOptions`)**: Call `read_file` with `VideoOptions` using "
                f"`ContentLayers={layers}`{fps_part}{res_part}{time_hint}."
            )
        if "ses" in kind_set:
            tr_part = (
                " Transcribe spoken speech accurately with timestamps."
                if transkript
                else ""
            )
            lines.append(
                f"- **Audio (`AudioOptions`)**: Call `read_file` with `AudioOptions`"
                f"{time_hint} (read the full clip or coarse multi-second windows up to <=30 min; "
                "never slice audio into sub-second `<1s` chunks, which can fail with 400 "
                f"empty/malformed media errors).{tr_part}"
            )
        if "belge" in kind_set:
            res_part = f', `MediaResolution="{cozunurluk}"`' if cozunurluk else ""
            lines.append(
                f'- **Documents (`DocumentOptions`)**: Call `read_file` with `DocumentOptions` '
                f'using `ContentLayers=["page_image", "page_text"]`{res_part}{page_hint} '
                f"(use `page_image` for layout/charts/slides and `page_text` for exact text)."
            )
        if "tablo" in kind_set:
            layers = (
                '`["data", "formulas", "visual"]`'
                if formuller
                else '`["data", "visual"]` (add `"formulas"` if calculation logic matters)'
            )
            sheet_part = f' targeting sheet `{sayfa_adi}` (match its `SheetIndex`)' if sayfa_adi else ""
            res_part = f', `MediaResolution="{cozunurluk}"`' if cozunurluk else ""
            lines.append(
                f"- **Spreadsheets (`SpreadsheetOptions`)**: Call `read_file` with "
                f"`SpreadsheetOptions` using `ContentLayers={layers}`{sheet_part}{res_part} "
                f"(and `VisibleCells` for targeted ranges)."
            )
        if "gorsel" in kind_set:
            res_val = cozunurluk or "high"
            lines.append(
                f'- **Images (`ImageOptions`)**: Call `read_file` with `ImageOptions` '
                f'using `MediaResolution="{res_val}"`.'
            )
    else:
        lines.append(
            "- Listelenen HER medya dosyasını Antigravity'nin yerleşik çok kipli `read_file` "
            "aracıyla doğrudan incele. İkili (binary) medya dosyalarını ASLA atlama veya video, "
            "ses, PDF/Ofis belgesi, hesap tablosu ya da görselleri okuyamadığını iddia etme — "
            "yerleşik `read_file` tümünü doğrudan destekler."
        )
        if "video" in kind_set:
            layers = (
                '`["frames", "transcript"]` (ses tonu/ortam sesi gerekirse `"audio"` ekle)'
                if transkript
                else '`["frames", "audio"]` (konuşma taraması için `"transcript"` de kullanılabilir)'
            )
            fps_part = f", `FPS={fps:g}`" if fps is not None else " (kare sınırına göre uygun `FPS` seç)"
            res_part = f', `MediaResolution="{cozunurluk}"`' if cozunurluk else ""
            lines.append(
                f"- **Video (`VideoOptions`)**: `read_file` çağrısında `VideoOptions` kullan: "
                f"`ContentLayers={layers}`{fps_part}{res_part}{time_hint}."
            )
        if "ses" in kind_set:
            tr_part = (
                " Konuşmaları zaman damgalarıyla doğru biçimde metne dök."
                if transkript
                else ""
            )
            lines.append(
                f"- **Ses (`AudioOptions`)**: `read_file` çağrısında `AudioOptions` kullan"
                f"{time_hint} (klibi tek seferde veya çok saniyelik geniş pencerelerle en fazla "
                "30 dakikalık bloklarda oku; 1 saniyeden küçük `<1s` dilimlere bölme, boş/bozuk "
                f"medya 400 hatasına yol açabilir).{tr_part}"
            )
        if "belge" in kind_set:
            res_part = f', `MediaResolution="{cozunurluk}"`' if cozunurluk else ""
            lines.append(
                f'- **Belge (`DocumentOptions`)**: `read_file` çağrısında `DocumentOptions` kullan: '
                f'`ContentLayers=["page_image", "page_text"]`{res_part}{page_hint} '
                f"(düzen/grafik/slaytlar için `page_image`, kesin metin için `page_text`)."
            )
        if "tablo" in kind_set:
            layers = (
                '`["data", "formulas", "visual"]`'
                if formuller
                else '`["data", "visual"]` (hesaplama mantığı gerekirse `"formulas"` ekle)'
            )
            sheet_part = f" özellikle `{sayfa_adi}` sayfasını (ilgili `SheetIndex` ile) inceleyerek" if sayfa_adi else ""
            res_part = f', `MediaResolution="{cozunurluk}"`' if cozunurluk else ""
            lines.append(
                f"- **Hesap Tablosu (`SpreadsheetOptions`)**: `read_file` çağrısında "
                f"`SpreadsheetOptions` kullan: `ContentLayers={layers}`{sheet_part}{res_part} "
                f"(gerektiğinde `VisibleCells` ile hedefli hücre aralığı oku)."
            )
        if "gorsel" in kind_set:
            res_val = cozunurluk or "high"
            lines.append(
                f'- **Görsel (`ImageOptions`)**: `read_file` çağrısında `ImageOptions` kullan: '
                f'`MediaResolution="{res_val}"`.'
            )

    return lines


def build_media_brief(
    files: list[dict[str, Any]],
    *,
    prompt: str | None = None,
    zaman: str | None = None,
    sayfa: str | None = None,
    fps: float | None = None,
    cozunurluk: str | None = None,
    transkript: bool = False,
    formuller: bool = False,
    sayfa_adi: str | None = None,
    lang: str | None = None,
) -> str:
    """Build a bilingual (TR/EN) read-only multimodal media analysis brief."""
    eff_lang = _resolve_lang(lang)
    if not files:
        msg = (
            "At least one classified media file is required."
            if eff_lang == "en"
            else "En az bir sınıflandırılmış medya dosyası gereklidir."
        )
        raise ValueError(msg)

    kinds: list[str] = []
    file_lines: list[str] = []
    for item in files:
        yol = str(item["yol"])
        tur = str(item["tur"])
        boyut = int(item.get("boyut", 0))
        if tur not in kinds:
            kinds.append(tur)
        label = _KIND_LABELS[eff_lang].get(tur, tur)
        orig_yol = item.get("orijinal_yol")
        if orig_yol:
            if eff_lang == "en":
                file_lines.append(
                    f"- `{yol}` ({label}, {_format_size(boyut)}; clean MP3 copy of "
                    f"`{orig_yol}` — read this path with `read_file`)"
                )
            else:
                file_lines.append(
                    f"- `{yol}` ({label}, {_format_size(boyut)}; `{orig_yol}` dosyasının "
                    "temiz MP3 kopyası — `read_file` ile bu yolu oku)"
                )
        else:
            file_lines.append(f"- `{yol}` ({label}, {_format_size(boyut)})")

    clean_prompt = (prompt or "").strip()
    clean_sheet = (sayfa_adi or "").strip() or None

    option_lines: list[str] = []
    if eff_lang == "en":
        if zaman:
            option_lines.append(f"- Time window: `{zaman}`")
        if sayfa:
            option_lines.append(f"- Page range: `{sayfa}`")
        if fps is not None:
            option_lines.append(f"- Video sampling FPS: `{fps:g}`")
        if cozunurluk:
            option_lines.append(f"- Media resolution: `{cozunurluk}`")
        if transkript:
            option_lines.append("- Transcript mode: enabled (prioritize speech transcript)")
        if formuller:
            option_lines.append("- Spreadsheet formulas: enabled (inspect `formulas` layer)")
        if clean_sheet:
            option_lines.append(f"- Target sheet name: `{clean_sheet}`")
    else:
        if zaman:
            option_lines.append(f"- Zaman aralığı: `{zaman}`")
        if sayfa:
            option_lines.append(f"- Sayfa aralığı: `{sayfa}`")
        if fps is not None:
            option_lines.append(f"- Video örnekleme FPS: `{fps:g}`")
        if cozunurluk:
            option_lines.append(f"- Medya çözünürlüğü: `{cozunurluk}`")
        if transkript:
            option_lines.append("- Transkript modu: açık (konuşma dökümüne öncelik ver)")
        if formuller:
            option_lines.append("- Tablo formülleri: açık (`formulas` katmanını incele)")
        if clean_sheet:
            option_lines.append(f"- Hedef çalışma sayfası: `{clean_sheet}`")

    read_instructions = _build_read_file_instructions(
        kinds,
        zaman=zaman,
        sayfa=sayfa,
        fps=fps,
        cozunurluk=cozunurluk,
        transkript=transkript,
        formuller=formuller,
        sayfa_adi=clean_sheet,
        lang=eff_lang,
    )

    goal_body = (
        clean_prompt
        if clean_prompt
        else _default_media_goal(
            kinds,
            transkript=transkript,
            formuller=formuller,
            lang=eff_lang,
        )
    )

    if eff_lang == "en":
        sections = [
            "# Multimodal Media Analysis Task",
            "## Target Media Files\n" + "\n".join(file_lines),
            "## Analysis Goal\n" + goal_body,
        ]
        if option_lines:
            sections.append("## Active Inspection Options\n" + "\n".join(option_lines))
        sections.append(
            "## Native Multimodal Inspection (`read_file`)\n"
            + "\n".join(read_instructions)
        )
        sections.append(
            "## Scope, Evidence & Output Standards\n"
            "- **Read-only analysis**: Do NOT modify, create, or delete any files.\n"
            "- **Concrete evidence citations**: Anchor findings with `MM:SS` timestamps for "
            "video/audio, exact page numbers for documents, sheet/cell references (e.g. "
            "`Sheet1!B4`) for spreadsheets, and specific visual details/regions for images.\n"
            "- **Observed facts vs. inferences**: Clearly separate directly observed content "
            "from interpretations or hypotheses. If any segment, frame, text, or audio is "
            "unclear or unreadable, state that explicitly instead of guessing."
        )
    else:
        sections = [
            "# Çok Kipli Medya Analiz Görevi",
            "## Hedef Medya Dosyaları\n" + "\n".join(file_lines),
            "## Analiz Amacı\n" + goal_body,
        ]
        if option_lines:
            sections.append("## Etkin İnceleme Seçenekleri\n" + "\n".join(option_lines))
        sections.append(
            "## Yerleşik Çok Kipli İnceleme (`read_file`)\n"
            + "\n".join(read_instructions)
        )
        sections.append(
            "## Kapsam, Kanıt ve Çıktı Standartları\n"
            "- **Salt-okunur analiz**: Hiçbir dosyayı değiştirme, oluşturma veya silme.\n"
            "- **Somut kanıt atıfları**: Video/ses için `MM:SS` zaman damgaları, belgeler için "
            "kesin sayfa numaraları, hesap tabloları için sayfa/hücre referansları (ör. "
            "`Sayfa1!B4`) ve görseller için somut görsel ayrıntılar/bölgeler belirt.\n"
            "- **Gözlemlenen olgular ile çıkarımları ayır**: Doğrudan gözlemlenen içeriği "
            "yorum veya varsayımlardan açıkça ayır. Okunamayan veya belirsiz bir kesit, kare, "
            "metin ya da ses varsa tahmin yürütmek yerine bunu açıkça belirt."
        )

    return "\n\n".join(sections)


def prepare_medya_config(
    *,
    dosyalar: list[str],
    prompt: str | None = None,
    zaman: str | None = None,
    sayfa: str | None = None,
    fps: float | int | str | None = None,
    cozunurluk: str | None = None,
    transkript: bool = False,
    formuller: bool = False,
    sayfa_adi: str | None = None,
    serbest_cikti: bool = True,
    staging_dir: str | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Validate media inputs/options and return ready-to-run Baton task config."""
    eff_lang = _resolve_lang(lang)
    if not dosyalar or not isinstance(dosyalar, (list, tuple)):
        msg = (
            "At least one media file path is required."
            if eff_lang == "en"
            else "En az bir medya dosyası yolu gereklidir."
        )
        raise ValueError(msg)

    if sayfa_adi is not None and not isinstance(sayfa_adi, str):
        msg = (
            f"Invalid sheet name: {sayfa_adi!r}"
            if eff_lang == "en"
            else f"Geçersiz sayfa adı: {sayfa_adi!r}"
        )
        raise ValueError(msg)

    classified = [classify_media_file(path) for path in dosyalar]
    norm_zaman = validate_time_range(zaman)
    norm_sayfa = validate_page_range(sayfa)
    norm_fps = validate_fps(fps)
    norm_res = validate_resolution(cozunurluk)
    norm_sayfa_adi = (sayfa_adi or "").strip() or None

    classified, extra_oku_dirs, notices = normalize_audio_files(
        classified,
        staging_dir=staging_dir,
        lang=eff_lang,
    )

    oku_dirs: list[str] = []
    seen_dirs: set[str] = set()
    for item in classified:
        parent = os.path.dirname(item["yol"])
        key = os.path.normcase(os.path.abspath(parent))
        if key not in seen_dirs:
            seen_dirs.add(key)
            oku_dirs.append(parent)
        orig_yol = item.get("orijinal_yol")
        if orig_yol:
            orig_parent = os.path.dirname(str(orig_yol))
            orig_key = os.path.normcase(os.path.abspath(orig_parent))
            if orig_key not in seen_dirs:
                seen_dirs.add(orig_key)
                oku_dirs.append(orig_parent)
    for extra_d in extra_oku_dirs:
        key = os.path.normcase(os.path.abspath(extra_d))
        if key not in seen_dirs:
            seen_dirs.add(key)
            oku_dirs.append(extra_d)

    brief = build_media_brief(
        classified,
        prompt=prompt,
        zaman=norm_zaman,
        sayfa=norm_sayfa,
        fps=norm_fps,
        cozunurluk=norm_res,
        transkript=bool(transkript),
        formuller=bool(formuller),
        sayfa_adi=norm_sayfa_adi,
        lang=eff_lang,
    )

    return {
        "brief": brief,
        "oku_dirs": oku_dirs,
        "serbest_cikti": bool(serbest_cikti),
        "uyarilar": notices,
        "medya_ayarlar": {
            "dosyalar": classified,
            "zaman": norm_zaman,
            "sayfa": norm_sayfa,
            "fps": norm_fps,
            "cozunurluk": norm_res,
            "transkript": bool(transkript),
            "formuller": bool(formuller),
            "sayfa_adi": norm_sayfa_adi,
        },
    }


def prepare_ses_config(
    *,
    dosyalar: list[str],
    prompt: str | None = None,
    zaman: str | None = None,
    transkript: bool | None = None,
    serbest_cikti: bool = True,
    staging_dir: str | None = None,
    lang: str | None = None,
) -> dict[str, Any]:
    """Validate audio-only files and return ready-to-run Baton task config for `baton ses`."""
    eff_lang = _resolve_lang(lang)
    if not dosyalar or not isinstance(dosyalar, (list, tuple)):
        msg = (
            "At least one audio file path is required."
            if eff_lang == "en"
            else "En az bir ses dosyası yolu gereklidir."
        )
        raise ValueError(msg)

    audio_exts = ", ".join(MEDIA_EXTENSIONS["ses"])
    for path in dosyalar:
        info = classify_media_file(path)
        if info["tur"] != "ses":
            if eff_lang == "en":
                raise ValueError(
                    f"`baton ses`/`audio` only accepts audio files ({audio_exts}); "
                    f"got {info['tur']} ('{info['uzanti']}'). Use `baton medya` for other media types."
                )
            raise ValueError(
                f"`baton ses` yalnızca ses dosyalarını ({audio_exts}) kabul eder; "
                f"verilen tür: {info['tur']} ('{info['uzanti']}'). Diğer medya türleri için `baton medya` kullanın."
            )

    has_prompt = isinstance(prompt, str) and bool(prompt.strip())
    eff_transkript = (not has_prompt) if transkript is None else bool(transkript)
    return prepare_medya_config(
        dosyalar=list(dosyalar),
        prompt=prompt,
        zaman=zaman,
        transkript=eff_transkript,
        serbest_cikti=serbest_cikti,
        staging_dir=staging_dir,
        lang=eff_lang,
    )
