"""Filterable task history (baton gecmis) and structured/anonymized telemetry export (baton disari-aktar)."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime
import io
import json
import math
import os
import sys
import time
from typing import Any

from baton import istatistik, mesajlar, ortam

_GEMINI_MD_MAX_BYTES = 16 * 1024
_TAKIP_MD_MAX_BYTES = 8 * 1024
_OZET_MAX_CHARS = 160
_TABLE_SUMMARY_MAX_CHARS = 48
_EXPORT_FORMATS: tuple[str, ...] = ("json", "csv", "md")

_CSV_FIELDS_FULL: tuple[str, ...] = (
    "etiket",
    "arsiv",
    "baslangic",
    "mod",
    "model",
    "durum",
    "basarili",
    "tur",
    "sure_s",
    "dosya_sayisi",
    "toplam_token",
    "cache_read_token",
    "thinking_token",
    "cache_isabet_orani",
    "sandbox",
    "worktree",
    "kopru",
    "hata_kategorisi",
    "ozet",
)

_CSV_FIELDS_ANON: tuple[str, ...] = (
    "etiket",
    "arsiv",
    "baslangic",
    "mod",
    "model",
    "durum",
    "basarili",
    "tur",
    "sure_s",
    "dosya_sayisi",
    "toplam_token",
    "cache_read_token",
    "thinking_token",
    "cache_isabet_orani",
    "sandbox",
    "worktree",
    "kopru",
    "hata_kategorisi",
)


def _safe_nonneg_int(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def _safe_nonneg_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return max(0.0, fval) if math.isfinite(fval) else None
    try:
        fval = float(val)
        return max(0.0, fval) if math.isfinite(fval) else None
    except (TypeError, ValueError):
        return None


def _parse_iso_datetime(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _resolve_task_time(meta: dict[str, Any], task_dir: str) -> tuple[str, float]:
    raw = meta.get("baslangic_zamani")
    dt = _parse_iso_datetime(raw)
    if dt is not None:
        return str(raw).strip(), dt.timestamp()
    try:
        ts = os.path.getmtime(task_dir)
    except OSError:
        return "", 0.0
    if ts > 0:
        return datetime.fromtimestamp(ts).isoformat(timespec="seconds"), float(ts)
    return "", 0.0


def _load_rapor(task_dir: str) -> dict[str, Any] | None:
    rapor_path = os.path.join(task_dir, "rapor.json")
    if not os.path.isfile(rapor_path):
        return None
    try:
        with open(rapor_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _read_bounded_text(path: str, max_bytes: int) -> str:
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, "rb") as f:
            raw = f.read(max_bytes)
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return ""


def _count_unique_files(
    meta: dict[str, Any], rapor_data: dict[str, Any] | None
) -> int:
    seen: set[str] = set()

    def _collect(items: Any) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned:
                    seen.add(cleaned)

    _collect(meta.get("yazilan_dosyalar"))
    turler = meta.get("turler")
    if isinstance(turler, list):
        for t_entry in turler:
            if isinstance(t_entry, dict):
                _collect(t_entry.get("yazilan_dosyalar"))
    if isinstance(rapor_data, dict):
        _collect(rapor_data.get("degisen_dosyalar"))
    return len(seen)


def _matches_search(
    needle_lower: str,
    *,
    etiket: str,
    ozet: str,
    raw_ozet: str,
    hata: str,
    task_dir: str,
) -> bool:
    for field in (etiket, ozet, raw_ozet, hata):
        if field and needle_lower in field.lower():
            return True
    gemini_txt = _read_bounded_text(
        os.path.join(task_dir, "GEMINI.md"), _GEMINI_MD_MAX_BYTES
    )
    if gemini_txt and needle_lower in gemini_txt.lower():
        return True
    takip_txt = _read_bounded_text(
        os.path.join(task_dir, "takip_gecmisi.md"), _TAKIP_MD_MAX_BYTES
    )
    if takip_txt and needle_lower in takip_txt.lower():
        return True
    return False


def collect_history(
    state_root: str,
    *,
    gun: int = 30,
    durum: str | None = None,
    model: str | None = None,
    ara: str | None = None,
    cok_turlu: bool = False,
    tumu: bool = False,
    son: int | None = None,
) -> list[dict[str, Any]]:
    """Scan state_root for tasks and return normalized, filtered history records."""
    if not state_root or not os.path.isdir(state_root):
        return []

    now = time.time()
    cutoff = (now - (int(gun) * 86400)) if int(gun) > 0 else None
    durum_filter = (
        durum.strip().lower()
        if isinstance(durum, str) and durum.strip()
        else None
    )
    model_filter = (
        model.strip().lower()
        if isinstance(model, str) and model.strip()
        else None
    )
    ara_filter = (
        ara.strip().lower() if isinstance(ara, str) and ara.strip() else None
    )

    records: list[dict[str, Any]] = []
    try:
        entries = sorted(os.listdir(state_root))
    except OSError:
        return []

    for entry in entries:
        tdir = os.path.join(state_root, entry)
        if not os.path.isdir(tdir):
            continue
        is_archive = bool(istatistik._ARCHIVE_SUFFIX_RE.search(entry))
        if is_archive and not tumu:
            continue
        meta = ortam.load_meta(tdir)
        if not meta:
            continue

        task_durum = ortam.effective_task_status(meta)
        durum_lower = task_durum.strip().lower()
        if durum_lower == "devredildi" and durum_filter != "devredildi":
            continue
        if durum_filter is not None and durum_lower != durum_filter:
            continue

        baslangic, ts = _resolve_task_time(meta, tdir)
        if cutoff is not None and ts < cutoff:
            continue

        raw_model = meta.get("model")
        model_val = (
            str(raw_model).strip()
            if raw_model is not None and str(raw_model).strip()
            else "auto"
        )
        if model_filter is not None and model_filter not in model_val.lower():
            continue

        tur = max(1, _safe_nonneg_int(meta.get("tur")) or 1)
        if cok_turlu and tur <= 1:
            continue

        rapor_data = _load_rapor(tdir)
        raw_rapor_ozet = (
            rapor_data.get("ozet", "").strip()
            if isinstance(rapor_data, dict)
            and isinstance(rapor_data.get("ozet"), str)
            else ""
        )
        raw_hata = (
            meta.get("hata", "").strip()
            if isinstance(meta.get("hata"), str)
            else ""
        )
        chosen_summary = raw_rapor_ozet or raw_hata
        ozet = " ".join(chosen_summary.split())[:_OZET_MAX_CHARS]

        if ara_filter is not None and not _matches_search(
            ara_filter,
            etiket=entry,
            ozet=ozet,
            raw_ozet=raw_rapor_ozet,
            hata=raw_hata,
            task_dir=tdir,
        ):
            continue

        basarili: bool | None = (
            rapor_data["basarili"]
            if isinstance(rapor_data, dict)
            and isinstance(rapor_data.get("basarili"), bool)
            else None
        )

        sure_val = _safe_nonneg_float(meta.get("toplam_sure_s"))
        if sure_val is None:
            sure_val = _safe_nonneg_float(meta.get("sure_s"))
        sure_s = sure_val if sure_val is not None else 0.0

        tok_dict = meta.get("token_toplami")
        if not isinstance(tok_dict, dict):
            tok_dict = {}
        input_tokens = _safe_nonneg_int(tok_dict.get("input_tokens"))
        output_tokens = _safe_nonneg_int(tok_dict.get("output_tokens"))
        toplam_token = _safe_nonneg_int(tok_dict.get("total_tokens"))
        if toplam_token == 0 and (input_tokens + output_tokens) > 0:
            toplam_token = input_tokens + output_tokens
        cache_read_token = _safe_nonneg_int(tok_dict.get("cache_read_tokens"))
        thinking_token = _safe_nonneg_int(tok_dict.get("thinking_tokens"))
        cache_denom = input_tokens + cache_read_token
        cache_isabet_orani: float | None = (
            round((cache_read_token / cache_denom) * 100.0, 1)
            if cache_denom > 0
            else None
        )

        mod = "yaz" if meta.get("yaz") else "oku"
        dosya_sayisi = _count_unique_files(meta, rapor_data)
        sandbox = bool(meta.get("sandbox"))
        worktree = bool(
            meta.get("worktree_path")
            or meta.get("worktree_branch")
            or meta.get("worktree_repo_root")
            or meta.get("worktree")
        )
        kopru = bool(meta.get("kopru"))

        if durum_lower not in ("bitti", "calisiyor", "devredildi") or (
            basarili is False
        ):
            hata_kategorisi: str | None = istatistik.classify_task_error(
                tdir, meta
            )
        else:
            hata_kategorisi = None

        records.append(
            {
                "etiket": entry,
                "arsiv": is_archive,
                "baslangic": baslangic,
                "timestamp": float(ts),
                "mod": mod,
                "model": model_val,
                "durum": task_durum,
                "basarili": basarili,
                "tur": tur,
                "sure_s": sure_s,
                "dosya_sayisi": dosya_sayisi,
                "toplam_token": toplam_token,
                "cache_read_token": cache_read_token,
                "thinking_token": thinking_token,
                "cache_isabet_orani": cache_isabet_orani,
                "sandbox": sandbox,
                "worktree": worktree,
                "kopru": kopru,
                "hata_kategorisi": hata_kategorisi,
                "ozet": ozet,
            }
        )

    records.sort(key=lambda r: (-float(r["timestamp"]), str(r["etiket"])))
    if son is not None and son > 0:
        records = records[:son]
    return records


def _format_short_date(record: dict[str, Any]) -> str:
    dt = _parse_iso_datetime(record.get("baslangic"))
    if dt is not None:
        return dt.strftime("%Y-%m-%d %H:%M")
    ts = _safe_nonneg_float(record.get("timestamp"))
    if ts is not None and ts > 0:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    return "-"


def _coarsen_date(record: dict[str, Any]) -> str:
    dt = _parse_iso_datetime(record.get("baslangic"))
    if dt is not None:
        return dt.strftime("%Y-%m-%d")
    ts = _safe_nonneg_float(record.get("timestamp"))
    if ts is not None and ts > 0:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    return ""


def _truncate_text(text: str, max_len: int) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        return "-"
    if len(clean) <= max_len:
        return clean
    if max_len <= 3:
        return clean[:max_len]
    return clean[: max_len - 3].rstrip() + "..."


def _escape_md_cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def render_history_table(records: list[dict[str, Any]]) -> str:
    """Render history records as a clean aligned ASCII table (TR/EN)."""
    is_en = mesajlar.get_lang() == "en"
    if not records:
        return (
            "No matching tasks found in history."
            if is_en
            else "Geçmişte eşleşen görev bulunamadı."
        )

    headers = (
        [
            "TAG",
            "DATE",
            "MODE",
            "MODEL",
            "STATUS",
            "ROUNDS",
            "DUR",
            "FILES",
            "TOKENS",
            "SUMMARY",
        ]
        if is_en
        else [
            "ETİKET",
            "TARİH",
            "MOD",
            "MODEL",
            "DURUM",
            "TUR",
            "SÜRE",
            "DOSYA",
            "TOKEN",
            "ÖZET",
        ]
    )

    right_align_cols = {5, 6, 7, 8}
    rows: list[list[str]] = []
    for rec in records:
        rows.append(
            [
                str(rec.get("etiket") or "-"),
                _format_short_date(rec),
                str(rec.get("mod") or "oku"),
                _truncate_text(str(rec.get("model") or "auto"), 32),
                str(rec.get("durum") or "-"),
                str(int(rec.get("tur") or 1)),
                f"{float(rec.get('sure_s') or 0.0):.1f}s",
                str(int(rec.get("dosya_sayisi") or 0)),
                str(int(rec.get("toplam_token") or 0)),
                _truncate_text(
                    str(rec.get("ozet") or ""), _TABLE_SUMMARY_MAX_CHARS
                ),
            ]
        )

    widths = [len(h) for h in headers]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    def _fmt_row(cells: list[str]) -> str:
        formatted: list[str] = []
        for idx, cell in enumerate(cells):
            if idx in right_align_cols:
                formatted.append(cell.rjust(widths[idx]))
            else:
                formatted.append(cell.ljust(widths[idx]))
        return "  ".join(formatted).rstrip()

    lines = [
        _fmt_row(headers),
        "  ".join("-" * w for w in widths),
    ]
    for row in rows:
        lines.append(_fmt_row(row))
    return "\n".join(lines)


def _anonymize_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip sensitive fields and assign chronological sequential IDs (task-001, ...)."""
    chrono = sorted(
        records, key=lambda r: (float(r.get("timestamp") or 0.0), str(r.get("etiket") or ""))
    )
    anon_rows: list[dict[str, Any]] = []
    for idx, rec in enumerate(chrono, start=1):
        anon_rows.append(
            {
                "etiket": f"task-{idx:03d}",
                "arsiv": bool(rec.get("arsiv")),
                "baslangic": _coarsen_date(rec),
                "mod": str(rec.get("mod") or "oku"),
                "model": str(rec.get("model") or "auto"),
                "durum": str(rec.get("durum") or "bilinmiyor"),
                "basarili": rec.get("basarili")
                if isinstance(rec.get("basarili"), bool)
                else None,
                "tur": max(1, int(rec.get("tur") or 1)),
                "sure_s": float(rec.get("sure_s") or 0.0),
                "dosya_sayisi": int(rec.get("dosya_sayisi") or 0),
                "toplam_token": int(rec.get("toplam_token") or 0),
                "cache_read_token": int(rec.get("cache_read_token") or 0),
                "thinking_token": int(rec.get("thinking_token") or 0),
                "cache_isabet_orani": rec.get("cache_isabet_orani")
                if isinstance(rec.get("cache_isabet_orani"), (int, float))
                and not isinstance(rec.get("cache_isabet_orani"), bool)
                else None,
                "sandbox": bool(rec.get("sandbox")),
                "worktree": bool(rec.get("worktree")),
                "kopru": bool(rec.get("kopru")),
                "hata_kategorisi": str(rec["hata_kategorisi"])
                if isinstance(rec.get("hata_kategorisi"), str)
                and rec.get("hata_kategorisi")
                else None,
            }
        )
    return anon_rows


def _build_export_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute privacy-safe aggregate KPIs across exported task records."""
    total = len(records)
    completed = 0
    successful = 0
    first_round_success = 0
    multi_turn = 0
    total_rounds = 0
    total_duration_s = 0.0
    total_files = 0
    total_tokens = 0
    total_cache_read = 0
    total_thinking = 0
    cache_rates: list[float] = []
    by_status: dict[str, int] = {}
    by_mode: dict[str, int] = {}
    error_categories: dict[str, int] = {}
    model_buckets: dict[str, dict[str, Any]] = {}

    for rec in records:
        durum = str(rec.get("durum") or "bilinmiyor")
        by_status[durum] = by_status.get(durum, 0) + 1
        mod = str(rec.get("mod") or "oku")
        by_mode[mod] = by_mode.get(mod, 0) + 1

        tur = max(1, int(rec.get("tur") or 1))
        total_rounds += tur
        if tur > 1:
            multi_turn += 1

        sure = float(rec.get("sure_s") or 0.0)
        total_duration_s += sure
        total_files += int(rec.get("dosya_sayisi") or 0)
        tok = int(rec.get("toplam_token") or 0)
        total_tokens += tok
        total_cache_read += int(rec.get("cache_read_token") or 0)
        total_thinking += int(rec.get("thinking_token") or 0)

        rate = rec.get("cache_isabet_orani")
        if isinstance(rate, (int, float)) and not isinstance(rate, bool):
            cache_rates.append(float(rate))

        cat = rec.get("hata_kategorisi")
        if isinstance(cat, str) and cat:
            error_categories[cat] = error_categories.get(cat, 0) + 1

        is_ok = False
        if durum not in ("calisiyor", "devredildi"):
            completed += 1
            if durum == "bitti" and rec.get("basarili") is not False:
                is_ok = True
                successful += 1
                if tur == 1:
                    first_round_success += 1

        model_key = str(rec.get("model") or "auto")
        mb = model_buckets.setdefault(
            model_key,
            {"tasks": 0, "successful": 0, "total_tokens": 0, "duration_s": 0.0},
        )
        mb["tasks"] += 1
        if is_ok:
            mb["successful"] += 1
        mb["total_tokens"] += tok
        mb["duration_s"] += sure

    by_model: dict[str, dict[str, Any]] = {}
    for mk in sorted(model_buckets):
        mb = model_buckets[mk]
        cnt = mb["tasks"]
        by_model[mk] = {
            "tasks": cnt,
            "successful": mb["successful"],
            "total_tokens": mb["total_tokens"],
            "avg_duration_s": round(mb["duration_s"] / cnt, 2) if cnt else 0.0,
        }

    sorted_errors = dict(
        sorted(error_categories.items(), key=lambda kv: (-kv[1], kv[0]))
    )

    return {
        "total": total,
        "completed": completed,
        "successful": successful,
        "failed": max(0, completed - successful),
        "success_rate": round((successful / completed) * 100.0, 1)
        if completed
        else 0.0,
        "first_round_success": first_round_success,
        "first_round_rate": round((first_round_success / completed) * 100.0, 1)
        if completed
        else 0.0,
        "multi_turn_count": multi_turn,
        "avg_rounds": round(total_rounds / total, 2) if total else 0.0,
        "total_duration_s": round(total_duration_s, 2),
        "avg_duration_s": round(total_duration_s / total, 2) if total else 0.0,
        "total_files": total_files,
        "total_tokens": total_tokens,
        "total_cache_read_tokens": total_cache_read,
        "total_thinking_tokens": total_thinking,
        "avg_cache_hit_rate": round(sum(cache_rates) / len(cache_rates), 1)
        if cache_rates
        else None,
        "by_status": dict(sorted(by_status.items())),
        "by_mode": dict(sorted(by_mode.items())),
        "by_model": by_model,
        "error_categories": sorted_errors,
    }


def _render_export_csv(rows: list[dict[str, Any]], *, anonim: bool) -> str:
    fields = _CSV_FIELDS_ANON if anonim else _CSV_FIELDS_FULL
    buf = io.StringIO()
    writer = csv.DictWriter(
        buf,
        fieldnames=fields,
        lineterminator="\n",
        extrasaction="ignore",
    )
    writer.writeheader()
    for row in rows:
        out_row = {k: ("" if row.get(k) is None else row.get(k)) for k in fields}
        writer.writerow(out_row)
    return buf.getvalue()


def _render_export_md(
    rows: list[dict[str, Any]],
    summary: dict[str, Any],
    *,
    gun: int,
    anonim: bool,
) -> str:
    is_en = mesajlar.get_lang() == "en"
    if is_en:
        anon_badge = " (Anonymized)" if anonim else ""
        window_lbl = f"last {gun} days" if gun > 0 else "all time"
        lines = [
            f"# Baton Telemetry Report{anon_badge}",
            "",
            f"- **Window:** {window_lbl}",
            (
                f"- **Tasks:** {summary['total']} total | "
                f"{summary['completed']} completed | "
                f"{summary['successful']} successful ({summary['success_rate']:.1f}%) | "
                f"first-round: {summary['first_round_rate']:.1f}%"
            ),
            (
                f"- **Workload:** avg {summary['avg_rounds']:.2f} rounds "
                f"({summary['multi_turn_count']} multi-turn) | "
                f"total {summary['total_duration_s']:.1f}s (avg {summary['avg_duration_s']:.1f}s) | "
                f"{summary['total_files']} files"
            ),
            (
                f"- **Tokens:** {summary['total_tokens']} total | "
                f"{summary['total_cache_read_tokens']} cache-read | "
                f"{summary['total_thinking_tokens']} thinking"
                + (
                    f" | avg cache hit: {summary['avg_cache_hit_rate']:.1f}%"
                    if summary["avg_cache_hit_rate"] is not None
                    else ""
                )
            ),
        ]
        if summary["error_categories"]:
            err_txt = ", ".join(
                f"{k}: {v}" for k, v in summary["error_categories"].items()
            )
            lines.append(f"- **Error categories:** {err_txt}")
    else:
        anon_badge = " (Anonim)" if anonim else ""
        window_lbl = f"son {gun} gün" if gun > 0 else "tümü"
        lines = [
            f"# Baton Telemetri Raporu{anon_badge}",
            "",
            f"- **Pencere:** {window_lbl}",
            (
                f"- **Görevler:** {summary['total']} toplam | "
                f"{summary['completed']} tamamlanan | "
                f"{summary['successful']} başarılı (%{summary['success_rate']:.1f}) | "
                f"ilk tur: %{summary['first_round_rate']:.1f}"
            ),
            (
                f"- **İş Yükü:** ort. {summary['avg_rounds']:.2f} tur "
                f"({summary['multi_turn_count']} çok turlu) | "
                f"toplam {summary['total_duration_s']:.1f}s (ort. {summary['avg_duration_s']:.1f}s) | "
                f"{summary['total_files']} dosya"
            ),
            (
                f"- **Token:** {summary['total_tokens']} toplam | "
                f"{summary['total_cache_read_tokens']} önbellek okuma | "
                f"{summary['total_thinking_tokens']} düşünme"
                + (
                    f" | ort. önbellek isabeti: %{summary['avg_cache_hit_rate']:.1f}"
                    if summary["avg_cache_hit_rate"] is not None
                    else ""
                )
            ),
        ]
        if summary["error_categories"]:
            err_txt = ", ".join(
                f"{k}: {v}" for k, v in summary["error_categories"].items()
            )
            lines.append(f"- **Hata kategorileri:** {err_txt}")

    lines.append("")
    if not rows:
        lines.append(
            "_No tasks in this window._"
            if is_en
            else "_Bu aralıkta görev bulunamadı._"
        )
        return "\n".join(lines) + "\n"

    if anonim:
        headers = (
            [
                "ID",
                "DATE",
                "MODE",
                "MODEL",
                "STATUS",
                "ROUNDS",
                "DUR (s)",
                "FILES",
                "TOKENS",
                "CACHE %",
                "ERROR",
            ]
            if is_en
            else [
                "KİMLİK",
                "TARİH",
                "MOD",
                "MODEL",
                "DURUM",
                "TUR",
                "SÜRE (s)",
                "DOSYA",
                "TOKEN",
                "ÖNBELLEK %",
                "HATA",
            ]
        )
    else:
        headers = (
            [
                "TAG",
                "DATE",
                "MODE",
                "MODEL",
                "STATUS",
                "ROUNDS",
                "DUR (s)",
                "FILES",
                "TOKENS",
                "CACHE %",
                "ERROR",
                "SUMMARY",
            ]
            if is_en
            else [
                "ETİKET",
                "TARİH",
                "MOD",
                "MODEL",
                "DURUM",
                "TUR",
                "SÜRE (s)",
                "DOSYA",
                "TOKEN",
                "ÖNBELLEK %",
                "HATA",
                "ÖZET",
            ]
        )

    lines.append("| " + " | ".join(headers) + " |")
    lines.append("| " + " | ".join("---" for _ in headers) + " |")

    for row in rows:
        date_cell = (
            str(row.get("baslangic") or "-")
            if anonim
            else _format_short_date(row)
        )
        rate = row.get("cache_isabet_orani")
        rate_cell = f"{float(rate):.1f}%" if rate is not None else "-"
        err_cell = str(row.get("hata_kategorisi") or "-")
        cells = [
            _escape_md_cell(str(row.get("etiket") or "-")),
            _escape_md_cell(date_cell),
            _escape_md_cell(str(row.get("mod") or "oku")),
            _escape_md_cell(str(row.get("model") or "auto")),
            _escape_md_cell(str(row.get("durum") or "-")),
            str(int(row.get("tur") or 1)),
            f"{float(row.get('sure_s') or 0.0):.1f}",
            str(int(row.get("dosya_sayisi") or 0)),
            str(int(row.get("toplam_token") or 0)),
            rate_cell,
            _escape_md_cell(err_cell),
        ]
        if not anonim:
            cells.append(
                _escape_md_cell(
                    _truncate_text(
                        str(row.get("ozet") or ""), _TABLE_SUMMARY_MAX_CHARS
                    )
                )
            )
        lines.append("| " + " | ".join(cells) + " |")

    return "\n".join(lines) + "\n"


def export_telemetry(
    state_root: str,
    *,
    fmt: str = "json",
    gun: int = 30,
    tumu: bool = False,
    anonim: bool = False,
) -> str:
    """Export task telemetry as JSON, CSV, or Markdown (optionally anonymized)."""
    if not isinstance(fmt, str) or fmt.strip().lower() not in _EXPORT_FORMATS:
        raise ValueError(
            f"Unsupported export format: {fmt!r}. Expected one of: {', '.join(_EXPORT_FORMATS)}."
        )
    fmt_norm = fmt.strip().lower()
    records = collect_history(state_root, gun=gun, tumu=tumu)
    summary = _build_export_summary(records)
    rows = _anonymize_records(records) if anonim else records

    if fmt_norm == "json":
        now_dt = datetime.now()
        generated_at = (
            now_dt.strftime("%Y-%m-%d")
            if anonim
            else now_dt.isoformat(timespec="seconds")
        )
        payload: dict[str, Any] = {
            "generated_at": generated_at,
            "anonymized": bool(anonim),
            "window_days": int(gun),
            "total": len(rows),
            "summary": summary,
            "tasks": rows,
        }
        return json.dumps(payload, indent=2, ensure_ascii=False)
    if fmt_norm == "csv":
        return _render_export_csv(rows, anonim=anonim)
    return _render_export_md(rows, summary, gun=int(gun), anonim=anonim)


def cmd_gecmis(args: argparse.Namespace) -> None:
    """CLI handler for `baton gecmis` / `baton history`."""
    state_root = ortam.get_state_root()
    raw_gun = getattr(args, "gun", 30)
    gun = 30 if raw_gun is None else int(raw_gun)
    raw_son = getattr(args, "son", None)
    son = int(raw_son) if raw_son is not None else None
    records = collect_history(
        state_root,
        gun=gun,
        durum=getattr(args, "durum", None),
        model=getattr(args, "model", None),
        ara=getattr(args, "ara", None),
        cok_turlu=bool(getattr(args, "cok_turlu", False)),
        tumu=bool(getattr(args, "tumu", False)),
        son=son,
    )
    if getattr(args, "json", False):
        print(json.dumps(records, indent=2, ensure_ascii=False))
        return
    print(render_history_table(records))


def cmd_disari_aktar(args: argparse.Namespace) -> None:
    """CLI handler for `baton disari-aktar` / `baton export`."""
    state_root = ortam.get_state_root()
    fmt = getattr(args, "format", None) or "json"
    raw_gun = getattr(args, "gun", 30)
    gun = 30 if raw_gun is None else int(raw_gun)
    tumu = bool(getattr(args, "tumu", False))
    anonim = bool(getattr(args, "anonim", False))
    cikti = getattr(args, "cikti", None) or getattr(args, "output", None)

    try:
        content = export_telemetry(
            state_root, fmt=fmt, gun=gun, tumu=tumu, anonim=anonim
        )
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    if cikti:
        out_path = os.path.abspath(os.path.expanduser(str(cikti)))
        parent = os.path.dirname(out_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content)
        fmt_norm = str(fmt).strip().lower()
        if mesajlar.get_lang() == "en":
            print(f"Exported telemetry ({fmt_norm}) to: {out_path}")
        else:
            print(f"Telemetri dışarı aktarıldı ({fmt_norm}): {out_path}")
        return

    print(content, end="" if content.endswith("\n") else "\n")
