"""Environment paths, atomic JSON persistence, task validation, and PID tracking."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import json
import os
import re
import sys
import tempfile
import time
from typing import Any, Callable, Iterator

from baton import _platform, izinler, mesajlar

ETIKET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _expand_user(path: str) -> str:
    if path == "~":
        return _platform.get_home_dir()
    if path.startswith("~/") or (os.sep != "/" and path.startswith(f"~{os.sep}")):
        return os.path.join(_platform.get_home_dir(), path[2:])
    return os.path.expanduser(path)


def get_state_root() -> str:
    """Durum dizini kökünü döner ($AJAN_DIZIN, $XDG_STATE_HOME/ajan veya ~/.local/state/ajan)."""
    if "AJAN_DIZIN" in os.environ:
        return os.path.abspath(_expand_user(os.environ["AJAN_DIZIN"]))
    xdg_state = os.environ.get("XDG_STATE_HOME")
    if xdg_state:
        return os.path.abspath(os.path.join(_expand_user(xdg_state), "ajan"))
    return os.path.abspath(
        os.path.join(_platform.get_home_dir(), ".local", "state", "ajan")
    )


def get_settings_path() -> str:
    """Gemini settings.json yolunu döner ($AJAN_AYAR veya varsayılan ~/.gemini/antigravity-cli/settings.json)."""
    if "AJAN_AYAR" in os.environ:
        return os.path.abspath(_expand_user(os.environ["AJAN_AYAR"]))
    return os.path.abspath(
        os.path.join(
            _platform.get_home_dir(),
            ".gemini",
            "antigravity-cli",
            "settings.json",
        )
    )


def get_agy_binary() -> str:
    """agy çalıştırılabilir ikilisinin yolunu döner ($AJAN_AGY veya agy)."""
    return os.environ.get("AJAN_AGY", "agy")


def get_extra_rules() -> str:
    """İsteğe bağlı ek ajan kurallarını döner ($AJAN_EK_KURAL veya $AJAN_EXTRA_RULES)."""
    return (
        os.environ.get("AJAN_EK_KURAL")
        or os.environ.get("AJAN_EXTRA_RULES")
        or ""
    ).strip()


EFFORT_STALL_THRESHOLDS: dict[str, float] = {
    "xhigh": 420.0,
    "max": 420.0,
    "high": 300.0,
    "medium": 240.0,
    "orta": 240.0,
    "low": 180.0,
    "none": 180.0,
}

_EFFORT_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("-xhigh", "xhigh"),
    ("-max", "max"),
    ("-high", "high"),
    ("-medium", "medium"),
    ("-orta", "medium"),
    ("-low", "low"),
    ("-none", "none"),
)


def _extract_effort_from_model(model_str: str) -> str:
    low = model_str.strip().lower()
    if not low:
        return ""
    if "orchestrator" in low or "orkestra" in low:
        return "xhigh"
    for suffix, normalized in _EFFORT_SUFFIXES:
        if low.endswith(suffix):
            return normalized
    return ""


def resolve_task_effort(meta: dict[str, Any] | None) -> str:
    """Görev meta bilgisinden etkin düşünme/effort seviyesini çözümler."""
    if not isinstance(meta, dict):
        return ""

    raw_effort = meta.get("effort")
    if isinstance(raw_effort, str):
        eff = raw_effort.strip().lower()
        if eff == "orta":
            return "medium"
        if eff in EFFORT_STALL_THRESHOLDS:
            return eff

    for key in ("cozulmus_model", "model"):
        raw_model = meta.get(key)
        if isinstance(raw_model, str) and raw_model.strip():
            found = _extract_effort_from_model(raw_model)
            if found:
                return found

    raw_cozulmus = meta.get("cozulmus_model")
    raw_model = meta.get("model")
    cozulmus_norm = (
        raw_cozulmus.strip().lower() if isinstance(raw_cozulmus, str) else ""
    )
    model_norm = raw_model.strip().lower() if isinstance(raw_model, str) else ""
    if cozulmus_norm in ("", "auto") and (
        raw_model is None or model_norm in ("", "auto")
    ):
        try:
            from baton import katalog

            resolved = katalog.resolve_model(None)
            if isinstance(resolved, str) and resolved.strip():
                found = _extract_effort_from_model(resolved)
                if found:
                    return found
        except Exception:
            pass

    return ""


def get_stall_threshold(meta: dict[str, Any] | None = None) -> float:
    """Çalışan görevin 'TAKILI?' sayılacağı hareketsizlik eşiğini (saniye) döner."""
    raw = os.environ.get("AJAN_TAKILMA_SURESI", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    if meta is None:
        return 180.0
    effort = resolve_task_effort(meta)
    return EFFORT_STALL_THRESHOLDS.get(effort, 180.0)


def get_live_duration_seconds(meta: dict[str, Any]) -> tuple[float, float]:
    """Görevin (mevcut_tur_sure_s, toplam_sure_s) değerlerini canlı olarak döner."""
    if not isinstance(meta, dict):
        return 0.0, 0.0

    raw_cur = meta.get("sure_s")
    fallback_cur = (
        float(raw_cur)
        if isinstance(raw_cur, (int, float)) and not isinstance(raw_cur, bool)
        else 0.0
    )

    if effective_task_status(meta) == "calisiyor":
        cur_s = fallback_cur
        raw_start = meta.get("baslangic_zamani")
        if isinstance(raw_start, str) and raw_start.strip():
            try:
                start_dt = datetime.fromisoformat(raw_start.strip())
                now_dt = (
                    datetime.now(start_dt.tzinfo)
                    if start_dt.tzinfo is not None
                    else datetime.now()
                )
                cur_s = max(0.0, round((now_dt - start_dt).total_seconds(), 1))
            except ValueError:
                cur_s = round(fallback_cur, 1)
        else:
            cur_s = round(fallback_cur, 1)
        prev_total = sum(
            float(t.get("sure_s", 0.0))
            for t in (meta.get("turler") or [])
            if isinstance(t, dict)
            and isinstance(t.get("sure_s"), (int, float))
            and not isinstance(t.get("sure_s"), bool)
        )
        return round(cur_s, 1), round(prev_total + cur_s, 1)

    raw_tot = meta.get("toplam_sure_s")
    tot_s = (
        float(raw_tot)
        if isinstance(raw_tot, (int, float)) and not isinstance(raw_tot, bool)
        else fallback_cur
    )
    return fallback_cur, tot_s


def get_task_idle_seconds(
    task_dir: str, meta: dict[str, Any]
) -> float | None:
    """Canlı çalışan görevin son olay/başlangıçtan bu yana geçen hareketsiz süresini döner."""
    if effective_task_status(meta) != "calisiyor":
        return None
    candidates: list[float] = []
    raw_start = meta.get("baslangic_zamani")
    if isinstance(raw_start, str) and raw_start.strip():
        try:
            candidates.append(datetime.fromisoformat(raw_start.strip()).timestamp())
        except ValueError:
            pass
    for fname in ("olaylar.jsonl", "hata.log"):
        fpath = os.path.join(task_dir, fname)
        try:
            if os.path.isfile(fpath) and os.path.getsize(fpath) > 0:
                candidates.append(os.path.getmtime(fpath))
        except OSError:
            pass
    last_ts: float | None = max(candidates) if candidates else None
    if last_ts is None:
        meta_path = os.path.join(task_dir, "meta.json")
        try:
            if os.path.isfile(meta_path):
                last_ts = os.path.getmtime(meta_path)
        except OSError:
            return None
    if last_ts is None:
        return None
    return max(0.0, time.time() - last_ts)


def is_task_stalled(
    task_dir: str,
    meta: dict[str, Any],
    threshold_s: float | None = None,
) -> tuple[bool, float]:
    """Görev bekleme/soru/bağımlılık dışında uzun süre hareketsiz kaldı mı denetler."""
    if effective_task_status(meta) != "calisiyor":
        return False, 0.0
    if meta.get("sonra_bekleniyor"):
        return False, 0.0
    son_adim = str(meta.get("son_adim") or "").lower()
    exempt_markers = (
        "arka plan görevi bekleniyor",
        "waiting for background task",
        "soru bekliyor",
        "waiting answer",
        "bağımlılık bekleniyor",
        "waiting for deps",
    )
    if any(m in son_adim for m in exempt_markers):
        return False, 0.0
    idle_s = get_task_idle_seconds(task_dir, meta)
    if idle_s is None:
        return False, 0.0
    limit = threshold_s if threshold_s is not None else get_stall_threshold(meta)
    return (idle_s >= limit), round(idle_s, 1)


def get_cli_entrypoint() -> str:
    """Alt süreçler (_bekci, MCP köprü) için ajan.py giriş betiği yolunu döner."""
    candidate = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "ajan.py")
    )
    if os.path.isfile(candidate):
        return candidate
    return os.path.abspath(sys.argv[0])


@contextmanager
def file_lock(lock_path: str) -> Iterator[None]:
    """Süreçler arası advisory dosya kilidi (POSIX fcntl.flock / Windows msvcrt)."""
    with _platform.file_lock(lock_path):
        yield


def _atomic_write_json(target_dir: str, filename: str, data: Any) -> None:
    """JSON verisini benzersiz geçici dosya üzerinden atomik olarak yazar."""
    os.makedirs(target_dir, exist_ok=True)
    target_path = os.path.join(target_dir, filename)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f"{filename}.{os.getpid()}.", suffix=".tmp", dir=target_dir
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        _platform.atomic_replace(tmp_path, target_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _read_proc_starttime(pid: int) -> int | None:
    """Linux /proc/<pid>/stat 22. alanındaki (starttime, clock ticks) değerini döner."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if not os.path.isdir("/proc"):
        return None
    try:
        with open(
            f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace"
        ) as f:
            stat_data = f.read()
    except OSError:
        return None
    rparen = stat_data.rfind(")")
    if rparen == -1:
        return None
    fields = stat_data[rparen + 1 :].split()
    # Field 1=pid, field 2=(comm), field 3=state -> index 0; field 22 (starttime) -> index 19.
    if len(fields) <= 19:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def is_pid_alive(pid: int | None) -> bool:
    """Verilen PID'nin canlı olup olmadığını kontrol eder."""
    return _platform.is_pid_alive(pid)


def _is_recorded_pid_alive(
    pid: int | None, expected_starttime: Any
) -> bool:
    if not is_pid_alive(pid):
        return False
    if (
        isinstance(expected_starttime, int)
        and not isinstance(expected_starttime, bool)
        and expected_starttime > 0
        and isinstance(pid, int)
        and not isinstance(pid, bool)
    ):
        actual_st = _read_proc_starttime(pid)
        if actual_st is not None and actual_st != expected_starttime:
            return False
    return True


def gorev_canli(meta: dict[str, Any] | None) -> bool:
    """Görev süreci canlı mı: bekçi (agy'yi başlatan) VEYA agy canlıysa.

    baslat meta'yı yazıp bekçiyi başlatır; agy pid'i bekçi tarafından birkaç an sonra yazılır.
    Yalnız pid'e bakmak bu arada görevi "kayip" sayıyordu (yarış).
    """
    if not meta:
        return False
    return _is_recorded_pid_alive(
        meta.get("bekci_pid"), meta.get("bekci_starttime")
    ) or _is_recorded_pid_alive(meta.get("pid"), meta.get("pid_starttime"))


def effective_task_status(meta: dict[str, Any]) -> str:
    """Görevin etkin durumunu döner; süreci ölü 'calisiyor' görevi 'kayip' sayılır."""
    durum = str(meta.get("durum") or "bilinmiyor")
    if durum == "calisiyor" and not gorev_canli(meta):
        return "kayip"
    return durum


def validate_etiket(etiket: str, state_root: str | None = None) -> str:
    """Görev etiketini doğrular ve state_root içindeki güvenli task_dir yolunu döner."""
    if (
        not isinstance(etiket, str)
        or not etiket
        or etiket in (".", "..")
        or not ETIKET_RE.fullmatch(etiket)
    ):
        raise ValueError(mesajlar.tr("err_invalid_etiket", etiket=etiket))
    root = state_root if state_root is not None else get_state_root()
    real_root = os.path.normcase(os.path.realpath(root))
    task_dir = os.path.join(root, etiket)
    real_task = os.path.normcase(os.path.realpath(task_dir))
    try:
        common = os.path.commonpath([real_root, real_task])
    except ValueError as e:
        raise ValueError(
            mesajlar.tr("err_invalid_etiket_path", etiket=etiket)
        ) from e
    if common != real_root or real_task == real_root:
        raise ValueError(mesajlar.tr("err_invalid_etiket_path", etiket=etiket))
    return task_dir


def require_task_dir(etiket: str, state_root: str | None = None) -> str:
    """Etiketi doğrular; geçersizse hatayı stderr'e yazıp çıkış 1 verir."""
    try:
        return validate_etiket(etiket, state_root)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)


def _save_meta_unlocked(task_dir: str, meta: dict[str, Any]) -> None:
    _atomic_write_json(task_dir, "meta.json", meta)


def update_meta(
    task_dir: str,
    mutator: Callable[[dict[str, Any]], None],
    *,
    preserve_cancelled: bool = True,
) -> dict[str, Any] | None:
    """meta.json'u .meta.lock altında atomik oku-değiştir-yaz olarak günceller."""
    if not os.path.isdir(task_dir):
        return None
    with file_lock(os.path.join(task_dir, ".meta.lock")):
        meta = load_meta(task_dir)
        if meta is None:
            return None
        was_cancelled = meta.get("durum") == "iptal"
        mutator(meta)
        if preserve_cancelled and was_cancelled:
            meta["durum"] = "iptal"
        _save_meta_unlocked(task_dir, meta)
        return meta


def _record_bekci_pid(
    task_dir: str, fallback_meta: dict[str, Any], bekci_pid: int
) -> None:
    """Bekçi başlatıldıktan sonra meta.json'u kilitli okuyup bekci_pid ve bekci_starttime'ı günceller."""
    bekci_st = _read_proc_starttime(bekci_pid)
    with file_lock(os.path.join(task_dir, ".meta.lock")):
        latest_meta = load_meta(task_dir) or dict(fallback_meta)
        changed = False
        if latest_meta.get("bekci_pid") != bekci_pid:
            latest_meta["bekci_pid"] = bekci_pid
            if bekci_st is not None:
                latest_meta["bekci_starttime"] = bekci_st
            else:
                latest_meta.pop("bekci_starttime", None)
            changed = True
        elif (
            bekci_st is not None
            and latest_meta.get("bekci_starttime") != bekci_st
        ):
            latest_meta["bekci_starttime"] = bekci_st
            changed = True
        if changed:
            _save_meta_unlocked(task_dir, latest_meta)


def _append_dogrulama_record(
    task_dir: str,
    meta: dict[str, Any],
    deneme: int,
    komut: str,
    cikis: int,
    ozet: str,
) -> None:
    """Doğrulama sonucunu meta['dogrulama'] listesine atomik olarak ekleyip kaydeder."""
    record = {
        "tur": deneme,
        "komut": komut,
        "cikis": cikis,
        "ozet": ozet,
        "zaman": datetime.now().isoformat(),
    }

    def _mut(m: dict[str, Any]) -> None:
        dlist = m.get("dogrulama")
        if not isinstance(dlist, list):
            dlist = []
        dlist.append(record)
        m["dogrulama"] = dlist

    updated = update_meta(task_dir, _mut)
    if updated is not None:
        meta["dogrulama"] = list(updated.get("dogrulama") or [])
    else:
        dogrulama_list = meta.get("dogrulama")
        if not isinstance(dogrulama_list, list):
            dogrulama_list = []
        dogrulama_list.append(record)
        meta["dogrulama"] = dogrulama_list
        save_meta(task_dir, meta)


def _is_izle_active(task_dir: str, etiket: str) -> bool:
    """İzlenen görevin hâlâ çalışıp çalışmadığını denetler; kayıpsa çıkış 1 verir."""
    meta = load_meta(task_dir)
    if meta is None:
        print(mesajlar.tr("err_watch_lost", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    if meta.get("durum") != "calisiyor":
        return False
    if not gorev_canli(meta):
        meta_recheck = load_meta(task_dir)
        if meta_recheck and meta_recheck.get("durum") != "calisiyor":
            return False
        if meta_recheck and gorev_canli(meta_recheck):
            return True
        print(mesajlar.tr("err_watch_lost", etiket=etiket), file=sys.stderr)
        sys.exit(1)
    return True


def save_meta(task_dir: str, meta: dict[str, Any]) -> None:
    """meta.json dosyasını süreçler arası kilit ve geçici dosya üzerinden atomik olarak yazar."""
    os.makedirs(task_dir, exist_ok=True)
    with file_lock(os.path.join(task_dir, ".meta.lock")):
        _save_meta_unlocked(task_dir, meta)


def load_meta(task_dir: str) -> dict[str, Any] | None:
    """meta.json dosyasını yükler."""
    meta_path = os.path.join(task_dir, "meta.json")
    attempts = 8 if _platform._is_windows() else 1
    for attempt in range(attempts):
        if not os.path.isfile(meta_path):
            if attempt + 1 < attempts and os.path.isdir(task_dir):
                time.sleep(0.015 * (attempt + 1))
                continue
            return None
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else None
        except PermissionError:
            if attempt + 1 < attempts:
                time.sleep(0.015 * (attempt + 1))
                continue
            return None
        except Exception:
            return None
    return None


def _require_agy_binary() -> bool:
    """agy ikilisinin erişilebilir ve çalıştırılabilir olduğunu doğrular."""
    agy_bin = get_agy_binary()
    if not agy_bin or _platform.find_executable(agy_bin) is None:
        print(mesajlar.tr("err_agy_not_found", agy=agy_bin), file=sys.stderr)
        return False
    return True


def _find_parallel_write_overlaps(
    state_root: str, current_etiket: str, yaz_list: list[str]
) -> list[tuple[str, str, str]]:
    """Diğer canlı görevlerle yazma dizini örtüşmelerini döner."""
    if not yaz_list or not os.path.isdir(state_root):
        return []
    overlaps: list[tuple[str, str, str]] = []
    for entry in sorted(os.listdir(state_root)):
        if entry == current_etiket:
            continue
        tdir = os.path.join(state_root, entry)
        if not os.path.isdir(tdir):
            continue
        meta = load_meta(tdir)
        if not meta or meta.get("durum") != "calisiyor" or not gorev_canli(meta):
            continue
        active_yaz = meta.get("yaz", [])
        if not isinstance(active_yaz, list):
            continue
        for yeni_d in yaz_list:
            for aktif_d in active_yaz:
                if not isinstance(aktif_d, str) or not aktif_d:
                    continue
                if izinler.path_covers(aktif_d, yeni_d) or izinler.path_covers(
                    yeni_d, aktif_d
                ):
                    overlaps.append((entry, yeni_d, aktif_d))
                    break
    return overlaps
