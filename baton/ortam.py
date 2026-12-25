"""Environment paths, atomic JSON persistence, task validation, and PID tracking."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

from baton import izinler, mesajlar

ETIKET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def get_state_root() -> str:
    """Durum dizini kökünü döner ($AJAN_DIZIN, $XDG_STATE_HOME/ajan veya ~/.local/state/ajan)."""
    if "AJAN_DIZIN" in os.environ:
        return os.path.abspath(os.path.expanduser(os.environ["AJAN_DIZIN"]))
    xdg_state = os.environ.get("XDG_STATE_HOME")
    if xdg_state:
        return os.path.abspath(os.path.join(os.path.expanduser(xdg_state), "ajan"))
    return os.path.abspath(os.path.expanduser("~/.local/state/ajan"))


def get_settings_path() -> str:
    """Gemini settings.json yolunu döner ($AJAN_AYAR veya varsayılan ~/.gemini/antigravity-cli/settings.json)."""
    return os.path.abspath(
        os.path.expanduser(
            os.environ.get(
                "AJAN_AYAR",
                os.path.expanduser("~/.gemini/antigravity-cli/settings.json"),
            )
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


def get_stall_threshold() -> float:
    """Çalışan görevin 'TAKILI?' sayılacağı hareketsizlik eşiğini (saniye) döner."""
    raw = os.environ.get("AJAN_TAKILMA_SURESI", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return 180.0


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
    thr = threshold_s if threshold_s is not None else get_stall_threshold()
    return (idle_s >= thr), round(idle_s, 1)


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
    """Linux/macOS uyumlu advisory fcntl.flock bağlam yöneticisi."""
    parent = os.path.dirname(os.path.abspath(lock_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    if fcntl is None:
        yield
        return
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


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
        os.replace(tmp_path, target_path)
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
    if not pid or pid <= 0:
        return False
    try:
        wpid, _ = os.waitpid(pid, os.WNOHANG)
        if wpid == pid:
            return False
    except ChildProcessError:
        pass
    except OSError:
        pass

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    except OSError:
        return False

    stat_path = f"/proc/{pid}/stat"
    if os.path.isdir("/proc"):
        try:
            with open(stat_path, "r", encoding="utf-8", errors="replace") as f:
                stat_data = f.read()
            rparen = stat_data.rfind(")")
            if rparen != -1:
                after = stat_data[rparen + 1 :].lstrip()
                if after and after[0] in ("Z", "X"):
                    return False
        except OSError:
            pass
    else:
        try:
            proc = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            state = proc.stdout.strip()
            if state and state[0] == "Z":
                return False
        except Exception:
            pass
    return True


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
    real_root = os.path.realpath(root)
    task_dir = os.path.join(root, etiket)
    real_task = os.path.realpath(task_dir)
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
    if not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def _require_agy_binary() -> bool:
    """agy ikilisinin erişilebilir ve çalıştırılabilir olduğunu doğrular."""
    agy_bin = get_agy_binary()
    if not agy_bin or shutil.which(agy_bin) is None:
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
