"""Statistics aggregation (baton istatistik) and live control-tower view (baton izle --tumu)."""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
from typing import Any

from baton import _platform, kota, mesajlar, ortam
import baton_kopru

_ARCHIVE_SUFFIX_RE = re.compile(r"\.\d{8}-\d{6}(?:-\d+)?$")
_CLAUDE_AGENTS_CACHE: tuple[float, list[dict[str, Any]]] | None = None
_CLAUDE_AGENTS_TTL = 10.0
_CLAUDE_AGENTS_FAIL_TS: dict[str, float] = {}
_CLAUDE_AGENTS_FAIL_COOLDOWN = 30.0

_WORD_TLS_RE = re.compile(r"\btls\b")
_WORD_KOTA_RE = re.compile(r"\bkota\b")
_WORD_IZIN_RE = re.compile(r"\bizin\b")
_WORD_429_RE = re.compile(r"\b429\b")
_NON_HTTP_429_PREFIX_RE = re.compile(
    r"(?:(?:\b(?:line|sat[ıi]r|col(?:umn)?|sütun|sutun|pid|port|offset|byte)[\s:=#-]+)|(?:[\w.-]+\.[a-z]{1,6}:))\s*$"
)

_ANSI_RESET = "\033[0m"
_ANSI_BOLD = "\033[1m"
_ANSI_CYAN = "\033[36m"
_ANSI_GREEN = "\033[32m"
_ANSI_YELLOW = "\033[33m"
_ANSI_RED = "\033[31m"
_ANSI_MAGENTA = "\033[35m"


def _safe_nonneg_int(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def format_compact_tokens(n: int) -> str:
    """Format a token count compactly (e.g., 450 -> '450', 581100 -> '581.1K', 79480000 -> '79.48M')."""
    if isinstance(n, bool) or n is None:
        val = 0
    else:
        try:
            val = int(n)
        except (TypeError, ValueError):
            val = 0
    if val < 0:
        return f"-{format_compact_tokens(-val)}"
    if val < 1_000:
        return str(val)
    if val < 1_000_000:
        scaled_k = val / 1_000.0
        if scaled_k >= 999.95:
            return f"{val / 1_000_000.0:.2f}M"
        return f"{scaled_k:.1f}K"
    if val < 1_000_000_000:
        scaled_m = val / 1_000_000.0
        if scaled_m >= 999.995:
            return f"{val / 1_000_000_000.0:.2f}B"
        return f"{scaled_m:.2f}M"
    return f"{val / 1_000_000_000.0:.2f}B"


def _parse_task_timestamp(meta: dict[str, Any], task_dir: str) -> float:
    raw = meta.get("baslangic_zamani")
    if isinstance(raw, str) and raw.strip():
        try:
            dt = datetime.fromisoformat(raw.strip())
            return dt.timestamp()
        except ValueError:
            pass
    try:
        return os.path.getmtime(task_dir)
    except OSError:
        return 0.0


def _read_rapor_basarili(task_dir: str) -> bool | None:
    rapor_path = os.path.join(task_dir, "rapor.json")
    if not os.path.isfile(rapor_path):
        return None
    try:
        with open(rapor_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("basarili"), bool):
            return data["basarili"]
    except Exception:
        pass
    return None


def _read_bridge_stats_readonly(db_path: str) -> dict[str, int]:
    """Query bridge counts read-only without creating kopru.db."""
    stats = {
        "soru_toplam": 0,
        "soru_bekleyen": 0,
        "soru_yanitlanan": 0,
        "mesaj_toplam": 0,
    }
    if not os.path.isfile(db_path):
        return stats
    try:
        db_uri = Path(os.path.abspath(db_path)).as_uri()
        conn = sqlite3.connect(f"{db_uri}?mode=ro", uri=True, timeout=2.0)
        try:
            cur = conn.execute(
                "SELECT durum, COUNT(*) FROM sorular GROUP BY durum"
            )
            for durum, cnt in cur.fetchall():
                stats["soru_toplam"] += int(cnt)
                if durum == "bekliyor":
                    stats["soru_bekleyen"] += int(cnt)
                elif durum == "yanitlandi":
                    stats["soru_yanitlanan"] += int(cnt)
            row = conn.execute("SELECT COUNT(*) FROM mesajlar").fetchone()
            if row:
                stats["mesaj_toplam"] = int(row[0])
        finally:
            conn.close()
    except Exception:
        pass
    return stats


def _has_http_429(text: str) -> bool:
    for m in _WORD_429_RE.finditer(text):
        prefix = text[max(0, m.start() - 32) : m.start()]
        if not _NON_HTTP_429_PREFIX_RE.search(prefix):
            return True
    return False


def _classify_error_text(text: str) -> str | None:
    if not text:
        return None
    if any(k in text for k in ("token bütçesi", "token budget")):
        return "token_butcesi"
    if any(
        k in text
        for k in (
            "stream was interrupted",
            "stream interrupted",
            "akış kesildi",
        )
    ):
        return "stream_kesildi"
    if _WORD_TLS_RE.search(text) or any(
        k in text
        for k in (
            "connection reset",
            "econnreset",
            "network error",
            "socket hang up",
        )
    ):
        return "ag_hatasi"
    if any(
        k in text
        for k in (
            "hareketsizlik",
            "idle timeout",
            "zaman aşımı",
            "timeout",
            "timed out",
        )
    ):
        return "zaman_asimi"
    if (
        _WORD_KOTA_RE.search(text)
        or _has_http_429(text)
        or any(
            k in text
            for k in (
                "invalid model",
                "quota",
                "rate limit",
                "resource_exhausted",
                "credits",
                "credit balance",
                "balance is too low",
            )
        )
    ):
        return "model_kota"
    if any(k in text for k in ("boş yanıt", "empty response")):
        return "bos_yanit"
    if _WORD_IZIN_RE.search(text) or any(
        k in text for k in ("permission", "denied")
    ):
        return "izin_reddi"
    if "agy çıkış kodu" in text or "exit code" in text:
        return "agy_cikis"
    return None


def classify_task_error(task_dir: str, meta: dict[str, Any]) -> str:
    """Classify a non-successful task outcome into a compact error category."""
    durum = ortam.effective_task_status(meta)
    if durum == "iptal":
        return "iptal"
    if durum == "kayip":
        return "surec_kayip"

    hata_txt = str(meta.get("hata") or "").strip().lower()
    primary_cat = _classify_error_text(hata_txt)
    if primary_cat is not None and primary_cat != "agy_cikis":
        return primary_cat

    hata_log = os.path.join(task_dir, "hata.log")
    if os.path.isfile(hata_log):
        try:
            with open(hata_log, "r", encoding="utf-8", errors="replace") as f:
                log_txt = f.read()[-2000:].lower()
            log_cat = _classify_error_text(log_txt)
            if log_cat is not None:
                return log_cat
        except OSError:
            pass

    if bool(meta.get("reddedilen_eylemler")):
        return "izin_reddi"
    if primary_cat is not None:
        return primary_cat

    rapor_parts: list[str] = []
    rapor_path = os.path.join(task_dir, "rapor.json")
    if os.path.isfile(rapor_path):
        try:
            with open(rapor_path, "r", encoding="utf-8") as rf:
                rdata = json.load(rf)
            if isinstance(rdata, dict):
                ozet = rdata.get("ozet")
                if isinstance(ozet, str) and ozet.strip():
                    rapor_parts.append(ozet.lower())
                acik = rdata.get("acik_konular")
                if isinstance(acik, list):
                    rapor_parts.extend(
                        str(a).lower() for a in acik if isinstance(a, str)
                    )
        except Exception:
            pass
    if rapor_parts:
        rapor_cat = _classify_error_text("\n".join(rapor_parts))
        if rapor_cat is not None:
            return rapor_cat
    return "diger"


def collect_stats(state_root: str, gun: int = 30) -> dict[str, Any]:
    """Aggregate task outcomes, model averages, error categories, denied actions, and bridge stats."""
    now = time.time()
    cutoff = (now - (gun * 86400)) if gun > 0 else None

    durumlar: Counter[str] = Counter()
    denied_counter: Counter[str] = Counter()
    error_counter: Counter[str] = Counter()
    recent_errors: list[tuple[float, dict[str, Any]]] = []
    model_buckets: dict[str, dict[str, Any]] = {}

    toplam = 0
    tamamlanan = 0
    basarili = 0
    ilk_tur_basari = 0
    tur_toplam = 0
    sure_toplam = 0.0
    token_toplam = 0
    input_token_toplam = 0
    output_token_toplam = 0
    thinking_token_toplam = 0
    cache_read_token_toplam = 0

    if os.path.isdir(state_root):
        for entry in sorted(os.listdir(state_root)):
            tdir = os.path.join(state_root, entry)
            if not os.path.isdir(tdir):
                continue
            meta = ortam.load_meta(tdir)
            if not meta:
                continue
            ts = _parse_task_timestamp(meta, tdir)
            if cutoff is not None and ts < cutoff:
                continue

            toplam += 1
            durum = ortam.effective_task_status(meta)
            durumlar[durum] += 1

            tur = int(meta.get("tur") or 1)

            sure_val = meta.get("toplam_sure_s")
            if not isinstance(sure_val, (int, float)):
                sure_val = meta.get("sure_s") or 0.0
            sure = float(sure_val)

            tok_dict = meta.get("token_toplami")
            if isinstance(tok_dict, dict):
                in_tok = _safe_nonneg_int(tok_dict.get("input_tokens"))
                out_tok = _safe_nonneg_int(tok_dict.get("output_tokens"))
                tok = _safe_nonneg_int(tok_dict.get("total_tokens"))
                if tok == 0 and (in_tok + out_tok) > 0:
                    tok = in_tok + out_tok
                think_tok = _safe_nonneg_int(tok_dict.get("thinking_tokens"))
                cache_tok = _safe_nonneg_int(tok_dict.get("cache_read_tokens"))
            else:
                in_tok = 0
                out_tok = 0
                tok = 0
                think_tok = 0
                cache_tok = 0
            token_toplam += tok
            input_token_toplam += in_tok
            output_token_toplam += out_tok
            thinking_token_toplam += think_tok
            cache_read_token_toplam += cache_tok

            is_ok = False
            is_completed = durum not in ("calisiyor", "devredildi")
            if is_completed:
                tamamlanan += 1
                tur_toplam += tur
                sure_toplam += sure
                rapor_ok = _read_rapor_basarili(tdir)
                if durum == "bitti" and rapor_ok is not False:
                    is_ok = True
                    basarili += 1
                    if tur == 1:
                        ilk_tur_basari += 1
                else:
                    cat = classify_task_error(tdir, meta)
                    error_counter[cat] += 1
                    recent_errors.append(
                        (
                            ts,
                            {
                                "etiket": entry,
                                "durum": durum,
                                "kategori": cat,
                                "model": str(meta.get("model") or "auto"),
                                "hata": str(meta.get("hata") or "")[:120],
                            },
                        )
                    )

                model_key = str(meta.get("model") or "auto")
                bucket = model_buckets.setdefault(
                    model_key,
                    {
                        "gorev": 0,
                        "basarili": 0,
                        "sure_toplam": 0.0,
                        "token_toplam": 0,
                        "cache_read_toplam": 0,
                    },
                )
                bucket["gorev"] += 1
                if is_ok:
                    bucket["basarili"] += 1
                bucket["sure_toplam"] += sure
                bucket["token_toplam"] += tok
                bucket["cache_read_toplam"] += cache_tok

            raw_denied = meta.get("reddedilen_eylemler")
            if isinstance(raw_denied, list):
                for act in raw_denied:
                    if isinstance(act, str) and act.strip():
                        denied_counter[act.strip()] += 1

    modeller: dict[str, dict[str, Any]] = {}
    for model_key in sorted(model_buckets):
        b = model_buckets[model_key]
        cnt = b["gorev"]
        modeller[model_key] = {
            "gorev": cnt,
            "basarili": b["basarili"],
            "ortalama_sure_s": round(b["sure_toplam"] / cnt, 2) if cnt else 0.0,
            "toplam_token": b["token_toplam"],
            "ortalama_token": round(b["token_toplam"] / cnt, 1) if cnt else 0.0,
            "cache_read_token": b["cache_read_toplam"],
            "brut_token": b["token_toplam"] + b["cache_read_toplam"],
        }

    kopru_stats = _read_bridge_stats_readonly(
        baton_kopru.get_kopru_db_path(state_root)
    )

    cache_denom = input_token_toplam + cache_read_token_toplam
    cache_hit_pct = (
        round((cache_read_token_toplam / cache_denom) * 100.0, 1)
        if cache_denom > 0
        else 0.0
    )

    recent_errors.sort(key=lambda pair: pair[0], reverse=True)
    return {
        "pencere_gun": gun,
        "toplam": toplam,
        "durumlar": dict(durumlar),
        "iptal_sayisi": int(durumlar.get("iptal", 0)),
        "tamamlanan": tamamlanan,
        "basarili": basarili,
        "basari_orani": round((basarili / tamamlanan) * 100.0, 1)
        if tamamlanan
        else 0.0,
        "ilk_tur_basari": ilk_tur_basari,
        "ilk_tur_orani": round((ilk_tur_basari / tamamlanan) * 100.0, 1)
        if tamamlanan
        else 0.0,
        "ortalama_tur": round(tur_toplam / tamamlanan, 2) if tamamlanan else 0.0,
        "ortalama_sure_s": round(sure_toplam / tamamlanan, 2) if tamamlanan else 0.0,
        "toplam_token": token_toplam,
        "input_token_toplam": input_token_toplam,
        "output_token_toplam": output_token_toplam,
        "thinking_token_toplam": thinking_token_toplam,
        "cache_read_token_toplam": cache_read_token_toplam,
        "brut_token_toplam": token_toplam + cache_read_token_toplam,
        "cache_isabet_orani": cache_hit_pct,
        "modeller": modeller,
        "hata_kategorileri": dict(error_counter.most_common()),
        "son_hatalar": [item for _, item in recent_errors[:10]],
        "en_cok_reddedilen": [
            [eylem, sayi] for eylem, sayi in denied_counter.most_common(10)
        ],
        "kopru": kopru_stats,
    }


def format_stats(stats: dict[str, Any], *, show_errors: bool = False) -> str:
    """Format collected statistics in TR or EN."""
    gun = int(stats.get("pencere_gun", 30))
    pencere = (
        mesajlar.tr("stats_window_days", gun=gun)
        if gun > 0
        else mesajlar.tr("stats_window_all")
    )
    lines = [mesajlar.tr("stats_title", pencere=pencere)]
    if stats.get("toplam", 0) == 0:
        lines.append(mesajlar.tr("stats_empty"))
        return "\n".join(lines)

    lines.append(
        mesajlar.tr(
            "stats_totals",
            toplam=stats["toplam"],
            tamamlanan=stats["tamamlanan"],
            basari_orani=stats["basari_orani"],
            basarili=stats["basarili"],
            ilk_tur_orani=stats["ilk_tur_orani"],
            ilk_tur_basari=stats["ilk_tur_basari"],
        )
    )
    lines.append(
        mesajlar.tr(
            "stats_avgs",
            ortalama_tur=stats["ortalama_tur"],
            ortalama_sure_s=stats["ortalama_sure_s"],
            toplam_token=stats["toplam_token"],
        )
    )

    is_en = mesajlar.get_lang() == "en"
    net_tok = _safe_nonneg_int(stats.get("toplam_token"))
    cache_tok = _safe_nonneg_int(stats.get("cache_read_token_toplam"))
    think_tok = _safe_nonneg_int(stats.get("thinking_token_toplam"))
    if cache_tok > 0 or think_tok > 0:
        raw_brut = stats.get("brut_token_toplam")
        brut_tok = (
            _safe_nonneg_int(raw_brut)
            if raw_brut is not None
            else net_tok + cache_tok
        )
        pct = float(stats.get("cache_isabet_orani") or 0.0)
        net_s = format_compact_tokens(net_tok)
        cache_s = format_compact_tokens(cache_tok)
        brut_s = format_compact_tokens(brut_tok)
        think_s = format_compact_tokens(think_tok)
        if is_en:
            lines.append(
                f"Token breakdown: uncached {net_s} + cache {cache_s} "
                f"({pct:.1f}% hit) = gross {brut_s} | thinking: {think_s}"
            )
        else:
            lines.append(
                f"Token detayı: net {net_s} + önbellek {cache_s} "
                f"({pct:.1f}% isabet) = brüt {brut_s} | düşünme: {think_s}"
            )

    modeller = stats.get("modeller") or {}
    if modeller:
        lines.append("")
        lines.append(mesajlar.tr("stats_models"))
        for model_key, info in modeller.items():
            model_line = (
                f"  - {model_key}: n={info['gorev']} ok={info['basarili']} "
                f"avg={info['ortalama_sure_s']:.1f}s tok={info['toplam_token']} "
                f"(avg={info['ortalama_token']:.0f})"
            )
            m_cache = _safe_nonneg_int(info.get("cache_read_token"))
            if m_cache > 0:
                m_raw_brut = info.get("brut_token")
                m_brut = (
                    _safe_nonneg_int(m_raw_brut)
                    if m_raw_brut is not None
                    else _safe_nonneg_int(info.get("toplam_token")) + m_cache
                )
                gross_lbl = "gross" if is_en else "brüt"
                model_line += (
                    f" cache={format_compact_tokens(m_cache)}"
                    f" {gross_lbl}={format_compact_tokens(m_brut)}"
                )
            lines.append(model_line)

    error_cats = stats.get("hata_kategorileri") or {}
    if error_cats:
        lines.append("")
        if show_errors:
            lines.append(mesajlar.tr("stats_errors"))
            for cat, cnt in error_cats.items():
                lines.append(f"  - {cat}: {cnt}")
            recent = stats.get("son_hatalar") or []
            if recent:
                lines.append("")
                lines.append(mesajlar.tr("stats_recent_errors"))
                for rec in recent:
                    tail = f" - {rec['hata']}" if rec.get("hata") else ""
                    lines.append(
                        f"  - [{rec['kategori']}] {rec['etiket']} ({rec['model']}, {rec['durum']}){tail}"
                    )
        else:
            compact = ", ".join(f"{cat}={cnt}" for cat, cnt in error_cats.items())
            lines.append(f"{mesajlar.tr('stats_errors')} {compact}")

    denied = stats.get("en_cok_reddedilen") or []
    if denied:
        lines.append("")
        lines.append(mesajlar.tr("stats_denied"))
        for eylem, sayi in denied:
            lines.append(f"  - ({sayi}x) {eylem}")

    kopru = stats.get("kopru") or {}
    if kopru.get("soru_toplam") or kopru.get("mesaj_toplam"):
        lines.append("")
        lines.append(
            mesajlar.tr(
                "stats_bridge",
                soru_toplam=kopru.get("soru_toplam", 0),
                soru_yanitlanan=kopru.get("soru_yanitlanan", 0),
                soru_bekleyen=kopru.get("soru_bekleyen", 0),
                mesaj_toplam=kopru.get("mesaj_toplam", 0),
            )
        )

    return "\n".join(lines)


def collect_claude_agents(
    *, timeout: float = 2.0, force: bool = False
) -> list[dict[str, Any]]:
    """Query `claude agents --json` fail-open with a short 10s cache and 30s failure cooldown."""
    global _CLAUDE_AGENTS_CACHE
    now = time.monotonic()
    if (
        not force
        and _CLAUDE_AGENTS_CACHE is not None
        and (now - _CLAUDE_AGENTS_CACHE[0]) < _CLAUDE_AGENTS_TTL
    ):
        return [dict(it) for it in _CLAUDE_AGENTS_CACHE[1]]
    cl_bin = baton_kopru.get_claude_binary()
    fail_key = str(cl_bin or "")
    if not force:
        last_fail = _CLAUDE_AGENTS_FAIL_TS.get(fail_key)
        if last_fail is not None and (now - last_fail) < _CLAUDE_AGENTS_FAIL_COOLDOWN:
            return []
    if not cl_bin or _platform.find_executable(cl_bin) is None:
        _CLAUDE_AGENTS_FAIL_TS[fail_key] = now
        return []
    try:
        proc = subprocess.run(
            [*_platform.resolve_exec_cmd(cl_bin), "agents", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(0.5, float(timeout)),
        )
    except Exception:
        _CLAUDE_AGENTS_FAIL_TS[fail_key] = now
        return []
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        _CLAUDE_AGENTS_FAIL_TS[fail_key] = now
        return []
    try:
        data = json.loads(proc.stdout.strip())
    except ValueError:
        _CLAUDE_AGENTS_FAIL_TS[fail_key] = now
        return []
    if not isinstance(data, list):
        _CLAUDE_AGENTS_FAIL_TS[fail_key] = now
        return []
    cleaned: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        cleaned.append(
            {
                "sessionId": str(item.get("sessionId") or ""),
                "name": str(item.get("name") or ""),
                "kind": str(item.get("kind") or ""),
                "status": str(item.get("status") or ""),
                "cwd": str(item.get("cwd") or ""),
                "pid": item.get("pid"),
            }
        )
    _CLAUDE_AGENTS_FAIL_TS.pop(fail_key, None)
    _CLAUDE_AGENTS_CACHE = (now, cleaned)
    return [dict(it) for it in cleaned]


def collect_dashboard_snapshot(
    state_root: str,
    *,
    max_tasks: int = 20,
    quota_cache_only: bool = False,
    include_claude_agents: bool = False,
) -> dict[str, Any]:
    """Collect a read-only snapshot of active/recent tasks, questions, and board."""
    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    db_exists = os.path.isfile(kopru_db)
    pending_questions = (
        baton_kopru.bekleyen_sorulari_getir(kopru_db) if db_exists else []
    )
    board_entries = baton_kopru.pano_oku(kopru_db)[:8] if db_exists else []

    pending_by_tag: dict[str, dict[str, Any]] = {}
    for q in pending_questions:
        tag = str(q.get("etiket") or "")
        if tag and tag not in pending_by_tag:
            pending_by_tag[tag] = q

    tasks: list[dict[str, Any]] = []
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
            durum = ortam.effective_task_status(meta)
            son_adim = str(meta.get("son_adim") or "-")
            stalled = False
            idle_s = 0.0
            if durum == "calisiyor" and entry in pending_by_tag:
                son_adim = mesajlar.tr(
                    "step_waiting_answer", soru_id=pending_by_tag[entry]["id"]
                )
            elif durum == "calisiyor":
                stalled, idle_s = ortam.is_task_stalled(tdir, meta)
                if stalled:
                    son_adim = mesajlar.tr("step_stalled", sn=int(idle_s))
            tok_dict = meta.get("token_toplami")
            tokens = (
                int(tok_dict.get("total_tokens") or 0)
                if isinstance(tok_dict, dict)
                else 0
            )
            cur_sure_s, toplam_sure_s = ortam.get_live_duration_seconds(meta)
            tasks.append(
                {
                    "etiket": entry,
                    "durum": durum,
                    "tur": int(meta.get("tur") or 1),
                    "sure_s": cur_sure_s,
                    "toplam_sure_s": toplam_sure_s,
                    "son_adim": son_adim,
                    "token": tokens,
                    "takili": stalled,
                    "hareketsiz_s": idle_s,
                    "ts": _parse_task_timestamp(meta, tdir),
                }
            )

    tasks.sort(
        key=lambda t: (0 if t["durum"] == "calisiyor" else 1, -t["ts"], t["etiket"])
    )
    aktif_sayisi = sum(1 for t in tasks if t["durum"] == "calisiyor")
    quota_brief = kota.format_quota_brief(
        kota.fetch_agy_quota(state_root, cache_only=quota_cache_only)
    )
    snap: dict[str, Any] = {
        "zaman": datetime.now().strftime("%H:%M:%S"),
        "aktif": aktif_sayisi,
        "kota": quota_brief,
        "gorevler": tasks[:max_tasks],
        "bekleyen_sorular": pending_questions,
        "pano": board_entries,
    }
    if include_claude_agents:
        snap["claude_ajanlari"] = collect_claude_agents()
    return snap


def _colorize(text: str, code: str, use_ansi: bool) -> str:
    return f"{code}{text}{_ANSI_RESET}" if use_ansi else text


def _status_color(durum: str) -> str:
    if durum == "bitti":
        return _ANSI_GREEN
    if durum == "calisiyor":
        return _ANSI_YELLOW
    if durum in ("hata", "kayip"):
        return _ANSI_RED
    return _ANSI_CYAN


def render_dashboard_frame(
    snapshot: dict[str, Any], *, use_ansi: bool = False
) -> str:
    """Render one frame of the multi-task control tower dashboard."""
    questions = snapshot.get("bekleyen_sorular") or []
    tasks = snapshot.get("gorevler") or []
    board = snapshot.get("pano") or []

    header = mesajlar.tr(
        "dash_title",
        zaman=snapshot.get("zaman", ""),
        aktif=snapshot.get("aktif", 0),
        soru=len(questions),
    )
    if snapshot.get("kota"):
        header = f"{header}  |  {snapshot['kota']}"
    lines = [_colorize(header, _ANSI_BOLD + _ANSI_CYAN, use_ansi), ""]

    lines.append(_colorize(mesajlar.tr("dash_tasks"), _ANSI_BOLD, use_ansi))
    if not tasks:
        lines.append(mesajlar.tr("dash_no_tasks"))
    else:
        headers = list(
            mesajlar.MESSAGES.get(mesajlar.get_lang(), mesajlar.MESSAGES["tr"])[
                "dash_headers"
            ]
        )
        rows = [
            [
                str(t["etiket"]),
                str(t["durum"]),
                str(t["tur"]),
                f"{float(t['sure_s']):.1f}s",
                str(t["son_adim"])[:40],
                str(t["token"]),
            ]
            for t in tasks
        ]
        widths = [len(h) for h in headers]
        for row in rows:
            for idx, cell in enumerate(row):
                widths[idx] = max(widths[idx], len(cell))
        lines.append(
            "  " + "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
        )
        lines.append("  " + "  ".join("-" * widths[i] for i in range(len(headers))))
        for t, row in zip(tasks, rows, strict=False):
            rendered_cells = [
                cell.ljust(widths[i]) for i, cell in enumerate(row)
            ]
            rendered_cells[1] = _colorize(
                rendered_cells[1], _status_color(str(t["durum"])), use_ansi
            )
            lines.append("  " + "  ".join(rendered_cells))

    lines.append("")
    lines.append(
        _colorize(mesajlar.tr("dash_questions"), _ANSI_BOLD + _ANSI_MAGENTA, use_ansi)
    )
    if not questions:
        lines.append(mesajlar.tr("dash_no_questions"))
    else:
        for q in questions:
            tag = q.get("etiket", "")
            qid = q.get("id", "")
            soru = q.get("soru", "")
            lines.append(
                f"  - [{tag}] {qid}: {soru}  "
                f'-> baton yanitla {tag} --soru-id {qid} -m "..."'
            )

    lines.append("")
    lines.append(_colorize(mesajlar.tr("dash_board"), _ANSI_BOLD, use_ansi))
    if not board:
        lines.append(mesajlar.tr("dash_no_board"))
    else:
        for item in board:
            lines.append(
                f"  - {item['anahtar']} ({item['yazar']}): {item['deger']}"
            )

    if "claude_ajanlari" in snapshot:
        cl_list = snapshot.get("claude_ajanlari") or []
        lines.append("")
        lines.append(
            _colorize(mesajlar.tr("dash_claude_agents"), _ANSI_BOLD + _ANSI_CYAN, use_ansi)
        )
        if not cl_list:
            lines.append(mesajlar.tr("dash_no_claude_agents"))
        else:
            for ag in cl_list[:8]:
                nm = ag.get("name") or ag.get("sessionId") or "-"
                kind = ag.get("kind") or "-"
                st = ag.get("status") or "-"
                cwd_b = os.path.basename(str(ag.get("cwd") or "").rstrip("/\\")) or "-"
                lines.append(f"  - [{kind}/{st}] {nm[:48]} ({cwd_b})")

    return "\n".join(lines)


def watch_all_tasks(
    state_root: str,
    *,
    aralik: float = 1.0,
    tek_kare: bool = False,
    include_claude_agents: bool = False,
) -> None:
    """Render the live control-tower view once or continuously until Ctrl+C."""
    use_ansi = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    if tek_kare:
        snap = collect_dashboard_snapshot(
            state_root, include_claude_agents=include_claude_agents
        )
        print(render_dashboard_frame(snap, use_ansi=use_ansi))
        return
    interval = max(0.2, float(aralik))
    last_live_quota = 0.0
    try:
        while True:
            now_m = time.monotonic()
            live_q = (last_live_quota == 0.0) or (
                (now_m - last_live_quota) >= kota.QUOTA_CACHE_TTL
            )
            if live_q:
                last_live_quota = now_m
            snap = collect_dashboard_snapshot(
                state_root,
                quota_cache_only=not live_q,
                include_claude_agents=include_claude_agents,
            )
            frame = render_dashboard_frame(snap, use_ansi=use_ansi)
            if use_ansi:
                sys.stdout.write("\033[2J\033[H")
            sys.stdout.write(frame + "\n")
            sys.stdout.flush()
            time.sleep(interval)
    except KeyboardInterrupt:
        print(mesajlar.tr("watching_stopped"))
