"""Background supervisor process (run_bekci) and verification runner."""

from __future__ import annotations

from datetime import datetime
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable

from baton import _platform, gorsel, katalog, mesajlar, ortam, rapor, worktree
import baton_kopru

_ORIG_SUBPROCESS_RUN = subprocess.run


def _safe_nonneg_int(val: Any) -> int | None:
    """Convert val to a non-negative int, rejecting booleans and malformed values."""
    if val is None or isinstance(val, bool):
        return None
    try:
        iv = int(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return iv if iv >= 0 else None


def _get_child_pgid(pid: int) -> int:
    if hasattr(os, "getpgid"):
        try:
            return os.getpgid(pid)
        except OSError:
            return pid
    return pid


def _get_own_pgrp() -> int | None:
    if hasattr(os, "getpgrp"):
        try:
            return os.getpgrp()
        except OSError:
            return None
    return None


def _kill_process_group(proc: subprocess.Popen[Any]) -> None:
    """Terminate a detached child and its entire process group/tree."""
    if _platform._is_windows() or not hasattr(os, "killpg"):
        _platform.terminate_pid_tree(proc.pid, force=True, include_group=True)
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        return
    pgid = _get_child_pgid(proc.pid)
    own_pgrp = _get_own_pgrp()
    if pgid <= 0 or (own_pgrp is not None and pgid == own_pgrp):
        try:
            proc.kill()
        except OSError:
            pass
        return
    _platform.terminate_pgid(pgid, force=False)
    deadline = time.time() + 0.5
    while time.time() < deadline:
        proc.poll()
        if not _platform.is_pgid_alive(pgid):
            return
        time.sleep(0.03)
    _platform.terminate_pgid(pgid, force=True)


def _mark_steer_message_read(
    db_path: str, msg_id: int, okuyucu: str
) -> None:
    """Mark a delivered steering message read using baton_kopru (with SQLite fallback)."""
    mark_fn = getattr(baton_kopru, "mesajlari_okundu_isaretle", None)
    if callable(mark_fn):
        mark_fn(db_path, [msg_id], okuyucu=okuyucu)
        return
    with baton_kopru._db_conn(db_path, write=True) as conn:
        if okuyucu:
            conn.execute(
                "INSERT OR IGNORE INTO mesaj_okuma (mesaj_id, okuyucu) VALUES (?, ?)",
                (msg_id, okuyucu),
            )
            conn.execute(
                "UPDATE mesajlar SET okundu = 1 WHERE id = ? AND alici = ?",
                (msg_id, okuyucu),
            )
        else:
            conn.execute(
                "UPDATE mesajlar SET okundu = 1 WHERE id = ?",
                (msg_id,),
            )


def run_dogrulama_komut(
    komut: str,
    cwd: str | None = None,
    zaman_asimi: float | None = None,
) -> tuple[int, str]:
    """Doğrulama komutunu çalıştırır ve (çıkış_kodu, birleşik_çıktı) döner."""
    try:
        if subprocess.run is not _ORIG_SUBPROCESS_RUN:
            proc = subprocess.run(
                komut,
                shell=True,
                cwd=cwd,
                timeout=zaman_asimi,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                **_platform.popen_detached_kwargs(),
            )
            return proc.returncode, proc.stdout or ""

        popen_proc = subprocess.Popen(
            komut,
            shell=True,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **_platform.popen_detached_kwargs(),
        )
        try:
            out_str, _ = popen_proc.communicate(timeout=zaman_asimi)
            return int(popen_proc.returncode or 0), out_str or ""
        except subprocess.TimeoutExpired as e:
            _kill_process_group(popen_proc)
            try:
                tail_out, tail_err = popen_proc.communicate(timeout=2.0)
            except Exception:
                tail_out, tail_err = "", ""
                try:
                    popen_proc.kill()
                    popen_proc.wait(timeout=1.0)
                except Exception:
                    pass
            out = rapor._decode_output(tail_out) or rapor._decode_output(e.stdout)
            err = rapor._decode_output(tail_err) or rapor._decode_output(e.stderr)
            if err:
                out = f"{out.rstrip(chr(10))}\n{err}" if out else err
            note = mesajlar.tr("verify_timeout", timeout=zaman_asimi)
            out = f"{out.rstrip(chr(10))}\n{note}" if out else note
            return 124, out
    except subprocess.TimeoutExpired as e:
        out = rapor._decode_output(e.stdout)
        err = rapor._decode_output(e.stderr)
        if err:
            out = f"{out.rstrip(chr(10))}\n{err}" if out else err
        note = mesajlar.tr("verify_timeout", timeout=zaman_asimi)
        out = f"{out.rstrip(chr(10))}\n{note}" if out else note
        return 124, out
    except Exception as e:
        return 1, mesajlar.tr("err_verify_cmd_exec", err=e)


def _append_prereq_context(
    task_dir: str, state_root: str, deps: list[str]
) -> None:
    """Append concise summaries of completed prerequisite tasks to GEMINI.md."""
    lines: list[str] = []
    for dep in deps:
        dep_dir = os.path.join(state_root, dep)
        rapor_path = os.path.join(dep_dir, "rapor.json")
        ozet = ""
        files: list[str] = []
        if os.path.isfile(rapor_path):
            try:
                with open(rapor_path, "r", encoding="utf-8") as rf:
                    rdata = json.load(rf)
                if isinstance(rdata, dict):
                    ozet = str(rdata.get("ozet") or "").strip()
                    raw_files = rdata.get("degisen_dosyalar")
                    if isinstance(raw_files, list):
                        files = [str(f) for f in raw_files[:10]]
            except Exception:
                pass
        file_txt = f" ({', '.join(files)})" if files else ""
        summary_txt = ozet[:300] if ozet else "-"
        lines.append(f"- {dep}: {summary_txt}{file_txt}")
    if not lines:
        return
    heading = (
        "\n## Prerequisite Tasks\n"
        if mesajlar.get_lang() == "en"
        else "\n## Önceki Görevler\n"
    )
    gemini_path = os.path.join(task_dir, "GEMINI.md")
    try:
        with open(gemini_path, "a", encoding="utf-8") as gf:
            gf.write(heading + "\n".join(lines) + "\n")
    except OSError:
        pass


def _wait_for_dependencies(
    state_root: str,
    task_dir: str,
    meta: dict[str, Any],
    deps: list[str],
    rapor_path: str,
    yanit_path: str,
) -> bool:
    """Block until prerequisite tasks succeed, or mark this task failed/cancelled."""
    wait_start = time.time()
    while True:
        latest = ortam.load_meta(task_dir)
        if latest and latest.get("durum") == "iptal":
            return False

        all_done = True
        for dep in deps:
            dep_dir = os.path.join(state_root, dep)
            dep_meta = ortam.load_meta(dep_dir)
            if dep_meta is None:
                dep_status = "kayip"
            else:
                dep_status = ortam.effective_task_status(dep_meta)
            if dep_status == "bitti":
                continue
            if dep_status in ("hata", "iptal", "kayip"):
                dep_err = mesajlar.tr(
                    "err_dep_failed", dep=dep, durum=dep_status
                )

                def _mark_dep_failed(
                    m: dict[str, Any], _err: str = dep_err
                ) -> None:
                    m["durum"] = "hata"
                    m["hata"] = _err
                    m["sonra_bekleniyor"] = False
                    m["son_adim"] = None

                updated = ortam.update_meta(
                    task_dir, _mark_dep_failed, preserve_cancelled=True
                )
                if updated is None:
                    _mark_dep_failed(meta)
                    ortam.save_meta(task_dir, meta)
                else:
                    meta.clear()
                    meta.update(updated)
                default_rapor = {
                    "ozet": dep_err,
                    "degisen_dosyalar": [],
                    "calistirilan_testler": [],
                    "acik_konular": [],
                    "basarili": False,
                }
                with open(rapor_path, "w", encoding="utf-8") as rf:
                    json.dump(default_rapor, rf, indent=2, ensure_ascii=False)
                with open(yanit_path, "w", encoding="utf-8") as yf:
                    yf.write("")
                return False
            all_done = False

        if all_done:
            break
        elapsed_w = time.time() - wait_start
        time.sleep(0.05 if elapsed_w < 1.0 else 0.2)

    _append_prereq_context(task_dir, state_root, deps)
    done_iso = datetime.now().isoformat()

    def _mark_deps_ready(m: dict[str, Any]) -> None:
        m["sonra_bekleniyor"] = False
        m["son_adim"] = None
        m["baslangic_zamani"] = done_iso

    updated_ready = ortam.update_meta(
        task_dir, _mark_deps_ready, preserve_cancelled=True
    )
    if updated_ready is not None:
        meta.clear()
        meta.update(updated_ready)
        if updated_ready.get("durum") == "iptal":
            return False
    else:
        _mark_deps_ready(meta)
        ortam.save_meta(task_dir, meta)
    return True


def run_bekci(etiket: str) -> None:
    """
    Arka planda çalışan bekçi süreç (`ajan _bekci ETIKET`).
    agy sürecini yönetir, stream-json çıktısını okur ve meta.json'u günceller.
    """
    state_root = ortam.get_state_root()
    task_dir = ortam.require_task_dir(etiket, state_root)
    meta = ortam.load_meta(task_dir)
    if not meta:
        sys.exit(1)

    calisma_dir = os.path.join(task_dir, "calisma")
    os.makedirs(calisma_dir, exist_ok=True)

    olaylar_path = os.path.join(task_dir, "olaylar.jsonl")
    hata_path = os.path.join(task_dir, "hata.log")
    yanit_path = os.path.join(task_dir, "yanit.md")
    rapor_path = os.path.join(task_dir, "rapor.json")
    kopru_db = baton_kopru.get_kopru_db_path(state_root)
    meta_lock = threading.Lock()

    def _sync_meta(
        patch_fn: Callable[[dict[str, Any]], None],
    ) -> dict[str, Any]:
        nonlocal meta
        with meta_lock:
            updated = ortam.update_meta(
                task_dir, patch_fn, preserve_cancelled=True
            )
            if updated is not None:
                meta = updated
            else:
                patch_fn(meta)
                ortam.save_meta(task_dir, meta)
            return meta

    start_time = time.time()
    bekci_pid_val = os.getpid()
    bekci_st_val = ortam._read_proc_starttime(bekci_pid_val)
    init_iso = datetime.now().isoformat()

    def _init_bekci_meta(m: dict[str, Any]) -> None:
        m["baslangic_zamani"] = init_iso
        m["bekci_pid"] = bekci_pid_val
        if bekci_st_val is not None:
            m["bekci_starttime"] = bekci_st_val
        else:
            m.pop("bekci_starttime", None)
        m["pid_starttime"] = None

    _sync_meta(_init_bekci_meta)
    if meta.get("durum") == "iptal":
        sys.exit(0)

    tur = meta.get("tur", 1)
    deps = meta.get("sonra")
    if tur == 1 and isinstance(deps, list) and deps:
        if not _wait_for_dependencies(
            state_root,
            task_dir,
            meta,
            [str(d) for d in deps],
            rapor_path,
            yanit_path,
        ):
            latest = ortam.load_meta(task_dir)
            sys.exit(0 if (latest and latest.get("durum") == "iptal") else 1)
        start_time = time.time()

    agy_bin = ortam.get_agy_binary()
    if tur == 1:
        pointer_prompt = mesajlar.tr("pointer_prompt_turn1")
    else:
        followup = meta.get("takip_mesaji", "")
        pointer_prompt = followup or mesajlar.tr("pointer_prompt_followup")

    agy_exec = _platform.resolve_exec_cmd(agy_bin)
    use_stream_input = bool(meta.get("canli_girdi"))
    if use_stream_input:
        cmd = [
            *agy_exec,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
        ]
    else:
        cmd = [
            *agy_exec,
            "-p",
            pointer_prompt,
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
        ]

    model_id = katalog.resolve_model(meta.get("model"))
    effort_val = str(meta.get("effort") or "").strip()
    m_tier = katalog.GEMINI_MODEL_RE.fullmatch(model_id)
    if katalog.ORCHESTRATOR_RE.fullmatch(model_id):
        # Orkestratör modellerinde agy --effort bayrağını reddeder; aktarma.
        effort_val = ""
    elif m_tier and effort_val:
        if m_tier.group(3) != effort_val:
            cand_id = katalog.resolve_model(f"{m_tier.group(2)}-{effort_val}")
            m_cand = katalog.GEMINI_MODEL_RE.fullmatch(cand_id)
            if m_cand and m_cand.group(3) == effort_val:
                model_id = cand_id
        # Seviye soneki taşıyan Gemini modellerinde ayrı --effort çakışır; aktarma.
        effort_val = ""
    cmd.extend(["--model", model_id])

    if effort_val:
        cmd.extend(["--effort", effort_val])

    # --add-dir listesi
    add_dirs: list[str] = []
    for d in meta.get("yaz", []) + meta.get("oku", []):
        abs_d = os.path.abspath(os.path.expanduser(d))
        if abs_d not in add_dirs:
            add_dirs.append(abs_d)
    for d in add_dirs:
        cmd.extend(["--add-dir", d])

    if meta.get("conversation_id"):
        cmd.extend(["--conversation", str(meta["conversation_id"])])

    if meta.get("sure"):
        cmd.extend(["--print-timeout", str(meta["sure"])])

    if meta.get("sandbox"):
        cmd.append("--sandbox")

    if meta.get("sunucu"):
        cmd.append("--server")

    oturum_ayarlari = meta.get("oturum_ayarlari")
    if oturum_ayarlari and os.path.isfile(str(oturum_ayarlari)):
        cmd.extend(["--settings", str(oturum_ayarlari)])

    if not meta.get("serbest_cikti"):
        rapor_sema = meta.get("rapor_sema")
        if rapor_sema and os.path.isfile(str(rapor_sema)):
            cmd.extend(["--json-schema", str(rapor_sema)])

    child_env = dict(os.environ)
    child_env["BATON_DEPTH"] = str(baton_kopru.get_depth() + 1)

    agy_proc: subprocess.Popen[str] | None = None
    agy_pgid: list[int | None] = [None]
    sigterm_received = [False]
    prev_sigterm = None

    def _on_sigterm(_signum: int, _frame: Any) -> None:
        sigterm_received[0] = True
        pg = agy_pgid[0]
        own_pgrp = _get_own_pgrp()
        if pg is not None and pg > 0 and (own_pgrp is None or pg != own_pgrp):
            try:
                _platform.terminate_pgid(pg, force=False)
                return
            except Exception:
                pass
        if agy_proc is not None and agy_proc.poll() is None:
            try:
                _platform.terminate_pid_tree(
                    agy_proc.pid, force=False, include_group=True
                )
            except Exception:
                try:
                    agy_proc.terminate()
                except Exception:
                    pass

    try:
        prev_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
    except Exception:
        prev_sigterm = None

    pre_meta = ortam.load_meta(task_dir)
    if sigterm_received[0] or (pre_meta and pre_meta.get("durum") == "iptal"):
        if prev_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except Exception:
                pass

        def _mark_pre_cancel(m: dict[str, Any]) -> None:
            m["durum"] = "iptal"
            m["sure_s"] = round(time.time() - start_time, 2)
            prev_total = sum(
                float(t.get("sure_s", 0.0)) for t in m.get("turler", [])
            )
            m["toplam_sure_s"] = round(prev_total + m["sure_s"], 2)

        _sync_meta(_mark_pre_cancel)
        try:
            baton_kopru.sorulari_iptal_et(kopru_db, etiket)
        except Exception:
            pass
        sys.exit(0)

    try:
        agy_proc = subprocess.Popen(
            cmd,
            cwd=calisma_dir,
            env=child_env,
            stdin=subprocess.PIPE if use_stream_input else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **_platform.popen_detached_kwargs(),
        )
    except Exception as e:
        if prev_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except Exception:
                pass
        with open(hata_path, "a", encoding="utf-8") as hf:
            hf.write(f"ERROR: agy başlatılamadı: {e}\n")
        spawn_err = f"agy başlatılamadı: {e}"
        spawn_elapsed = round(time.time() - start_time, 2)

        def _mark_spawn_err(m: dict[str, Any]) -> None:
            m["durum"] = "hata"
            m["hata"] = spawn_err
            m["sure_s"] = spawn_elapsed
            prev_total = sum(
                float(t.get("sure_s", 0.0)) for t in m.get("turler", [])
            )
            m["toplam_sure_s"] = round(prev_total + spawn_elapsed, 2)

        _sync_meta(_mark_spawn_err)

        default_rapor = {
            "ozet": "",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": False,
        }
        ortam._atomic_write_json(task_dir, "rapor.json", default_rapor)
        with open(yanit_path, "w", encoding="utf-8") as yf:
            yf.write("")
        try:
            baton_kopru.sorulari_iptal_et(kopru_db, etiket)
        except Exception:
            pass
        sys.exit(1)

    agy_pgid[0] = _get_child_pgid(agy_proc.pid)
    agy_starttime = ortam._read_proc_starttime(agy_proc.pid)

    def _record_agy_pid(m: dict[str, Any]) -> None:
        assert agy_proc is not None
        m["pid"] = agy_proc.pid
        if agy_starttime is not None:
            m["pid_starttime"] = agy_starttime
        else:
            m.pop("pid_starttime", None)

    _sync_meta(_record_agy_pid)

    hata_file: Any = None
    olaylar_file: Any = None
    stderr_thread: threading.Thread | None = None
    watchdog_thread: threading.Thread | None = None
    steer_thread: threading.Thread | None = None

    last_activity = [time.time()]
    bg_idle_wait = [False]
    idle_timed_out = [False]
    stop_watchdog = threading.Event()
    stdin_lock = threading.Lock()
    steer_stop = threading.Event()
    token_exceeded = [False]
    token_used_at_stop = [0]
    terminal_persisted = False
    unexpected_err: Exception | None = None

    def _close_stream_stdin() -> None:
        if not use_stream_input or agy_proc is None or agy_proc.stdin is None:
            return
        with stdin_lock:
            try:
                if not agy_proc.stdin.closed:
                    agy_proc.stdin.close()
            except OSError:
                pass

    def _terminate_agy_group() -> None:
        _close_stream_stdin()
        if agy_proc is None:
            return
        pg = agy_pgid[0]
        if pg is None:
            pg = _get_child_pgid(agy_proc.pid)
        own_pgrp = _get_own_pgrp()
        can_pg = pg is not None and pg > 0 and (own_pgrp is None or pg != own_pgrp)

        # Always signal agy_pgid even if agy_proc already exited so grandchildren
        # holding stdout/stderr open are also cleaned up.
        if can_pg:
            assert pg is not None
            try:
                _platform.terminate_pgid(pg, force=False)
            except Exception:
                if agy_proc.poll() is None:
                    try:
                        agy_proc.terminate()
                    except Exception:
                        pass
        elif agy_proc.poll() is None:
            try:
                agy_proc.terminate()
            except Exception:
                pass

        kill_deadline = time.time() + 1.5
        while time.time() < kill_deadline:
            proc_done = agy_proc.poll() is not None
            grp_done = (not can_pg) or (
                pg is not None and not _platform.is_pgid_alive(pg)
            )
            if proc_done and grp_done:
                break
            time.sleep(0.05)

        proc_alive = agy_proc.poll() is None
        grp_alive = can_pg and pg is not None and _platform.is_pgid_alive(pg)
        if proc_alive or grp_alive:
            if can_pg:
                assert pg is not None
                try:
                    _platform.terminate_pgid(pg, force=True)
                except Exception:
                    if agy_proc.poll() is None:
                        try:
                            agy_proc.kill()
                        except Exception:
                            pass
                if agy_proc.poll() is None:
                    try:
                        agy_proc.kill()
                    except Exception:
                        pass
            elif agy_proc.poll() is None:
                try:
                    agy_proc.kill()
                except Exception:
                    pass

    try:
        hata_file = open(hata_path, "a", encoding="utf-8")
        olaylar_file = open(olaylar_path, "a", encoding="utf-8")

        def read_stderr() -> None:
            assert agy_proc is not None
            assert agy_proc.stderr is not None
            for err_line in iter(agy_proc.stderr.readline, ""):
                last_activity[0] = time.time()
                if hata_file is not None and not hata_file.closed:
                    try:
                        hata_file.write(err_line)
                        hata_file.flush()
                    except OSError:
                        pass
                if rapor._is_benign_stderr_status(err_line):
                    bg_idle_wait[0] = True
                    step_txt = mesajlar.tr("step_waiting_bg")
                    _sync_meta(lambda m, st=step_txt: m.__setitem__("son_adim", st))

        stderr_thread = threading.Thread(target=read_stderr, daemon=True)
        stderr_thread.start()

        raw_idle = meta.get("hareketsiz_sure")
        idle_limit = (
            float(raw_idle)
            if isinstance(raw_idle, (int, float))
            and not isinstance(raw_idle, bool)
            and float(raw_idle) > 0
            else 0.0
        )

        def idle_watchdog() -> None:
            assert agy_proc is not None
            poll_s = min(0.2, max(0.05, idle_limit / 4.0))
            while not stop_watchdog.wait(poll_s):
                if agy_proc.poll() is not None:
                    break
                if bg_idle_wait[0]:
                    last_activity[0] = time.time()
                    continue
                if os.path.isfile(kopru_db) and baton_kopru.bekleyen_sorulari_getir(
                    kopru_db, etiket=etiket
                ):
                    last_activity[0] = time.time()
                    continue
                if (time.time() - last_activity[0]) >= idle_limit:
                    idle_timed_out[0] = True
                    _terminate_agy_group()
                    break

        if idle_limit > 0:
            watchdog_thread = threading.Thread(target=idle_watchdog, daemon=True)
            watchdog_thread.start()

        if use_stream_input and agy_proc.stdin is not None:
            init_ndjson = (
                json.dumps(
                    {
                        "type": "user",
                        "message": {"role": "user", "content": pointer_prompt},
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            try:
                with stdin_lock:
                    agy_proc.stdin.write(init_ndjson)
                    agy_proc.stdin.flush()
            except OSError:
                pass

            def _steer_loop() -> None:
                assert agy_proc is not None
                target_recipient = f"gemini:{etiket}"
                delivered_ids: set[int] = set()
                while not steer_stop.is_set():
                    if agy_proc.poll() is not None:
                        break
                    if os.path.isfile(kopru_db):
                        try:
                            msgs = baton_kopru.mesajlari_oku(
                                kopru_db,
                                alici=target_recipient,
                                sadece_okunmamis=True,
                                limit=50,
                                okundu_isaretle=False,
                                okuyucu=target_recipient,
                            )
                        except Exception:
                            msgs = []
                        for m in msgs:
                            konu = str(m.get("konu") or "").strip().lower()
                            if konu not in ("yonlendir", "steer"):
                                continue
                            msg_id = _safe_nonneg_int(m.get("id"))
                            if not msg_id or msg_id in delivered_ids:
                                continue
                            line_out = (
                                json.dumps(
                                    {
                                        "type": "user",
                                        "message": {
                                            "role": "user",
                                            "content": str(m.get("icerik") or ""),
                                        },
                                    },
                                    ensure_ascii=False,
                                )
                                + "\n"
                            )
                            written = False
                            with stdin_lock:
                                if agy_proc.stdin is None or agy_proc.stdin.closed:
                                    return
                                try:
                                    agy_proc.stdin.write(line_out)
                                    agy_proc.stdin.flush()
                                    written = True
                                except OSError:
                                    return
                            if written:
                                delivered_ids.add(msg_id)
                                try:
                                    _mark_steer_message_read(
                                        kopru_db, msg_id, target_recipient
                                    )
                                except Exception:
                                    pass
                    if steer_stop.wait(0.15):
                        break

            steer_thread = threading.Thread(target=_steer_loop, daemon=True)
            steer_thread.start()

        final_response = ""
        structured_output: dict[str, Any] | None = None
        result_status: Any = None
        result_duration: float | None = None
        result_error = ""
        raw_token_limit = meta.get("maks_token")
        token_limit = (
            int(raw_token_limit)
            if isinstance(raw_token_limit, (int, float))
            and not isinstance(raw_token_limit, bool)
            and int(raw_token_limit) > 0
            else 0
        )

        def _check_token_budget(cur_meta: dict[str, Any]) -> bool:
            if token_limit <= 0 or token_exceeded[0]:
                return False
            tt = cur_meta.get("token_toplami")
            if not isinstance(tt, dict):
                return False
            tot_field = _safe_nonneg_int(tt.get("total_tokens")) or 0
            io_sum = (_safe_nonneg_int(tt.get("input_tokens")) or 0) + (
                _safe_nonneg_int(tt.get("output_tokens")) or 0
            )
            cur_total = max(tot_field, io_sum)
            if cur_total > token_limit:
                token_exceeded[0] = True
                token_used_at_stop[0] = cur_total
                return True
            return False

        token_keys = (
            "input_tokens",
            "output_tokens",
            "thinking_tokens",
            "cache_read_tokens",
            "total_tokens",
        )
        raw_prev_tt = meta.get("token_toplami")
        prev_tt_dict = raw_prev_tt if isinstance(raw_prev_tt, dict) else {}
        prev_round_tokens: dict[str, int] = {
            k: (
                (_safe_nonneg_int(prev_tt_dict.get(k)) or 0)
                if (_safe_nonneg_int(meta.get("tur")) or 1) > 1
                else 0
            )
            for k in token_keys
        }
        step_usage_by_idx: dict[int, dict[str, int]] = {}
        round_usage_max: dict[str, int] = {k: 0 for k in token_keys}

        def _apply_round_tokens(target_meta: dict[str, Any]) -> bool:
            changed = False
            tt = target_meta.get("token_toplami")
            if not isinstance(tt, dict):
                tt = {}
                target_meta["token_toplami"] = tt
            for k in token_keys:
                step_sum = sum(u.get(k, 0) for u in step_usage_by_idx.values())
                round_val = max(step_sum, round_usage_max[k])
                new_val = prev_round_tokens[k] + round_val
                cur_val = _safe_nonneg_int(tt.get(k)) or 0
                if new_val != cur_val or (
                    k in ("input_tokens", "output_tokens", "total_tokens")
                    and k not in tt
                ):
                    tt[k] = new_val
                    changed = True
            io_fallback = (_safe_nonneg_int(tt.get("input_tokens")) or 0) + (
                _safe_nonneg_int(tt.get("output_tokens")) or 0
            )
            if (_safe_nonneg_int(tt.get("total_tokens")) or 0) == 0 and io_fallback > 0:
                tt["total_tokens"] = io_fallback
                changed = True
            return changed

        yazilan_dosyalar: list[str] = list(meta.get("yazilan_dosyalar", []))
        calistirilan_komutlar: list[str] = list(
            meta.get("calistirilan_komutlar", [])
        )
        reddedilen_eylemler: list[str] = list(meta.get("reddedilen_eylemler", []))

        if sigterm_received[0]:
            _terminate_agy_group()

        assert agy_proc.stdout is not None
        for line in iter(agy_proc.stdout.readline, ""):
            last_activity[0] = time.time()
            bg_idle_wait[0] = False
            olaylar_file.write(line)
            olaylar_file.flush()

            line_str = line.strip()
            if not line_str:
                continue

            try:
                ev = json.loads(line_str)
            except Exception:
                continue
            if not isinstance(ev, dict):
                continue

            event_type = ev.get("event")

            if event_type == "init":
                cid = ev.get("conversation_id")
                if isinstance(cid, str) and cid:
                    _sync_meta(
                        lambda m, c=cid: m.__setitem__("conversation_id", c)
                    )

            elif event_type == "step_update":
                su = ev.get("step_update")
                if not isinstance(su, dict):
                    continue
                raw_cid = su.get("conversation_id")
                cid = raw_cid if isinstance(raw_cid, str) and raw_cid else None
                step_index = su.get("step_index", 0)
                raw_tool_name = su.get("tool_name")
                tool_name = (
                    raw_tool_name
                    if isinstance(raw_tool_name, str) and raw_tool_name
                    else None
                )
                tool_info = su.get("tool_info")
                raw_params = (
                    tool_info.get("parameters")
                    if isinstance(tool_info, dict)
                    else None
                )
                params = raw_params if isinstance(raw_params, dict) else {}
                usage = su.get("usage")

                new_son_adim: str
                if tool_name:
                    if rapor.is_write_tool(tool_name):
                        p = rapor.extract_file_path(params)
                        if p and p not in yazilan_dosyalar:
                            yazilan_dosyalar.append(p)
                        detail = os.path.basename(p) if p else ""
                        new_son_adim = f"{tool_name} {detail}".strip()
                    elif rapor.is_command_tool(tool_name):
                        cmd_str = rapor.extract_command(params)
                        if cmd_str:
                            short_cmd = cmd_str.splitlines()[0].strip()[:160]
                            if (
                                short_cmd
                                and short_cmd not in calistirilan_komutlar
                            ):
                                calistirilan_komutlar.append(short_cmd)
                            detail = short_cmd.split()[0] if short_cmd else ""
                        else:
                            detail = ""
                        new_son_adim = f"{tool_name} {detail}".strip()
                    elif "mcp" in tool_name.lower():
                        mcp_tool = params.get("ToolName") or params.get(
                            "tool_name"
                        )
                        new_son_adim = (
                            f"mcp {str(mcp_tool).strip()}"
                            if mcp_tool and str(mcp_tool).strip()
                            else tool_name
                        )
                    else:
                        p = rapor.extract_file_path(params)
                        detail = os.path.basename(p) if p else ""
                        new_son_adim = f"{tool_name} {detail}".strip()
                elif su.get("step_type"):
                    new_son_adim = str(su.get("step_type"))
                else:
                    new_son_adim = f"adım {step_index}"

                usage_updated = False
                if isinstance(usage, dict):
                    s_idx = (
                        step_index
                        if isinstance(step_index, int)
                        and not isinstance(step_index, bool)
                        else 0
                    )
                    slot = step_usage_by_idx.setdefault(s_idx, {})
                    for k in token_keys:
                        u_val = _safe_nonneg_int(usage.get(k))
                        if u_val is not None:
                            slot[k] = max(slot.get(k, 0), u_val)
                            usage_updated = True

                def _apply_step_meta(
                    m: dict[str, Any],
                    _cid: str | None = cid,
                    _step: str = new_son_adim,
                    _has_usage: bool = usage_updated,
                ) -> None:
                    if _cid and not m.get("conversation_id"):
                        m["conversation_id"] = _cid
                    m["yazilan_dosyalar"] = list(yazilan_dosyalar)
                    m["calistirilan_komutlar"] = list(calistirilan_komutlar)
                    m["son_adim"] = _step
                    if _has_usage:
                        _apply_round_tokens(m)

                cur_meta = _sync_meta(_apply_step_meta)
                hit_budget = (
                    _check_token_budget(cur_meta) if usage_updated else False
                )
                if hit_budget:
                    stop_watchdog.set()
                    steer_stop.set()
                    _terminate_agy_group()
                    break

            elif event_type == "result":
                res = ev.get("result")
                if not isinstance(res, dict):
                    continue
                raw_cid = res.get("conversation_id")
                cid = raw_cid if isinstance(raw_cid, str) and raw_cid else None
                result_status = res.get("status")
                extracted_err = rapor.extract_result_error(res, ev)
                if extracted_err:
                    result_error = extracted_err
                raw_resp = res.get("response")
                if isinstance(raw_resp, str):
                    final_response = raw_resp
                elif raw_resp is not None:
                    final_response = str(raw_resp)
                else:
                    final_response = ""
                raw_so = res.get("structured_output")
                if isinstance(raw_so, dict):
                    structured_output = raw_so
                raw_dur = res.get("duration_seconds")
                if raw_dur is not None and not isinstance(raw_dur, bool):
                    try:
                        result_duration = float(raw_dur)
                    except (TypeError, ValueError):
                        pass
                usage = res.get("usage")
                denied = rapor.extract_denied_actions(res, ev)
                if denied:
                    for act in denied:
                        if act not in reddedilen_eylemler:
                            reddedilen_eylemler.append(act)

                usage_updated = False
                if isinstance(usage, dict):
                    for k in token_keys:
                        u_val = _safe_nonneg_int(usage.get(k))
                        if u_val is not None:
                            round_usage_max[k] = max(round_usage_max[k], u_val)
                            usage_updated = True

                def _apply_result_meta(
                    m: dict[str, Any],
                    _cid: str | None = cid,
                    _has_usage: bool = usage_updated,
                ) -> None:
                    if _cid:
                        m["conversation_id"] = _cid
                    if reddedilen_eylemler:
                        m["reddedilen_eylemler"] = list(reddedilen_eylemler)
                    if _has_usage:
                        _apply_round_tokens(m)

                cur_meta = _sync_meta(_apply_result_meta)
                hit_budget = (
                    _check_token_budget(cur_meta) if usage_updated else False
                )
                if hit_budget:
                    stop_watchdog.set()
                    steer_stop.set()
                    _terminate_agy_group()
                    break
                if use_stream_input:
                    # Stream-json modunda tur bittiğinde stdin'i kapatıp agy'nin temiz kapanmasını sağla
                    steer_stop.set()
                    _close_stream_stdin()

        steer_stop.set()
        _close_stream_stdin()
        if steer_thread is not None:
            steer_thread.join(timeout=1.5)
        agy_proc.wait()
        stop_watchdog.set()
        if watchdog_thread is not None:
            watchdog_thread.join(timeout=2.0)
        stderr_thread.join(timeout=2.0)
        if not stderr_thread.is_alive() and hata_file is not None:
            hata_file.close()
            hata_file = None
        if olaylar_file is not None:
            olaylar_file.close()
            olaylar_file = None

        if not final_response.strip() and structured_output:
            final_response = json.dumps(structured_output, ensure_ascii=False)

        # İptal kontrolü (dışarıdan iptal edilmiş veya SIGTERM alınmış olabilir)
        latest_meta = ortam.load_meta(task_dir)
        final_durum = "hata"
        final_hata: str | None = meta.get("hata")
        if sigterm_received[0] or (
            latest_meta and latest_meta.get("durum") == "iptal"
        ):
            final_durum = "iptal"
        elif token_exceeded[0]:
            final_durum = "hata"
            final_hata = mesajlar.tr(
                "err_token_budget",
                used=token_used_at_stop[0],
                limit=token_limit,
            )
        elif idle_timed_out[0]:
            final_durum = "hata"
            final_hata = mesajlar.tr("err_idle_timeout", seconds=idle_limit)
        else:
            if result_status == "SUCCESS" and final_response.strip():
                final_durum = "bitti"
            else:
                final_durum = "hata"
                if result_error:
                    try:
                        needs_nl = (
                            os.path.isfile(hata_path)
                            and os.path.getsize(hata_path) > 0
                        )
                        if needs_nl:
                            with open(hata_path, "rb") as hf_check:
                                hf_check.seek(-1, os.SEEK_END)
                                needs_nl = hf_check.read(1) != b"\n"
                        with open(hata_path, "a", encoding="utf-8") as hf:
                            if needs_nl:
                                hf.write("\n")
                            hf.write(result_error + "\n")
                    except OSError:
                        pass
                first_err_line = next(
                    (
                        ln.strip()
                        for ln in result_error.splitlines()
                        if ln.strip()
                    ),
                    "",
                )
                last_err = rapor.get_last_error_from_log(hata_path)
                if result_status and result_status != "SUCCESS":
                    if first_err_line:
                        final_hata = f"{result_status}: {first_err_line}"
                    else:
                        final_hata = str(result_status)
                elif first_err_line:
                    final_hata = first_err_line
                elif last_err:
                    final_hata = last_err
                elif agy_proc.returncode not in (0, None):
                    final_hata = f"agy çıkış kodu: {agy_proc.returncode}"
                elif not final_response.strip():
                    final_hata = "Boş yanıt döndü"
                else:
                    final_hata = "Bilinmeyen hata"

        elapsed = round(time.time() - start_time, 2)
        tur = meta.get("tur", 1)
        final_sure_s = (
            elapsed
            if tur > 1
            else (
                float(result_duration)
                if result_duration is not None
                else elapsed
            )
        )

        preserve_prior_output = (
            tur > 1
            and token_exceeded[0]
            and not final_response.strip()
            and os.path.isfile(yanit_path)
            and os.path.getsize(yanit_path) > 0
            and os.path.isfile(rapor_path)
        )
        if not preserve_prior_output:
            fd_y, tmp_y = tempfile.mkstemp(
                prefix=f"yanit.md.{os.getpid()}.", suffix=".tmp", dir=task_dir
            )
            try:
                with os.fdopen(fd_y, "w", encoding="utf-8") as yf:
                    yf.write(final_response)
                    yf.flush()
                    os.fsync(yf.fileno())
                _platform.atomic_replace(tmp_y, yanit_path)
            except Exception:
                if os.path.exists(tmp_y):
                    try:
                        os.unlink(tmp_y)
                    except OSError:
                        pass
                raise

            parsed_rapor = rapor.extract_rapor(
                final_response,
                yazilan_dosyalar,
                calistirilan_komutlar,
                structured_output=structured_output,
                reconcile_observed=True,
            )
            if reddedilen_eylemler:
                parsed_rapor["reddedilen_eylemler"] = list(reddedilen_eylemler)
            if token_exceeded[0] or (
                final_durum == "hata" and parsed_rapor.get("basarili") is None
            ):
                parsed_rapor["basarili"] = False

            ortam._atomic_write_json(task_dir, "rapor.json", parsed_rapor)

        gorsel_sonuc: dict[str, Any] | None = None
        if (
            not preserve_prior_output
            and final_durum == "bitti"
            and meta.get("gorev_tipi") == "gorsel"
        ):
            delivery_meta = ortam.load_meta(task_dir) or meta
            try:
                gorsel_sonuc = gorsel.deliver_generated_images(
                    task_dir,
                    delivery_meta,
                    parsed_rapor,
                    final_response,
                )
            except Exception as exc:
                gorsel_sonuc = {
                    "tur": int(meta.get("tur", 1)),
                    "teslim_edilen": [],
                    "uyarilar": [],
                    "hata": str(exc),
                }
            delivered_paths = [
                str(item["yol"])
                for item in (gorsel_sonuc.get("teslim_edilen") or [])
                if isinstance(item, dict) and item.get("yol")
            ]
            if delivered_paths:
                parsed_rapor["degisen_dosyalar"] = delivered_paths
                yazilan_dosyalar = list(delivered_paths)
            acik_list = parsed_rapor.setdefault("acik_konular", [])
            if not isinstance(acik_list, list):
                acik_list = []
                parsed_rapor["acik_konular"] = acik_list
            for warn_msg in gorsel_sonuc.get("uyarilar") or []:
                if warn_msg and str(warn_msg) not in acik_list:
                    acik_list.append(str(warn_msg))
            if not delivered_paths and gorsel_sonuc.get("hata"):
                err_txt = str(gorsel_sonuc["hata"])
                if err_txt not in acik_list:
                    acik_list.append(err_txt)
                if parsed_rapor.get("basarili") is True:
                    parsed_rapor["basarili"] = False
            ortam._atomic_write_json(task_dir, "rapor.json", parsed_rapor)

        new_cp: dict[str, Any] | None = None
        wt_cp_path = str(meta.get("worktree_path") or "")
        if wt_cp_path and os.path.isdir(wt_cp_path) and final_durum != "iptal":
            try:
                existing_cps = meta.get("checkpoints") or []
                active_cp = str(meta.get("aktif_checkpoint_sha") or "").strip()
                if active_cp:
                    parent_sha = active_cp
                elif existing_cps and isinstance(existing_cps[-1], dict):
                    parent_sha = str(existing_cps[-1].get("sha") or "")
                else:
                    parent_sha = str(meta.get("git_base_sha") or "HEAD")
                new_cp = worktree.create_round_checkpoint(
                    wt_cp_path, etiket, int(meta.get("tur", 1)), parent_sha
                )
            except Exception:
                new_cp = None

        def _finalize_meta(m: dict[str, Any]) -> None:
            m["durum"] = final_durum
            if final_durum == "hata":
                m["hata"] = final_hata
            m["sure_s"] = final_sure_s
            prev_total = sum(
                float(t.get("sure_s", 0.0)) for t in m.get("turler", [])
            )
            m["toplam_sure_s"] = round(prev_total + final_sure_s, 2)
            m["yazilan_dosyalar"] = list(yazilan_dosyalar)
            m["calistirilan_komutlar"] = list(calistirilan_komutlar)
            if reddedilen_eylemler:
                m["reddedilen_eylemler"] = list(reddedilen_eylemler)
            _apply_round_tokens(m)
            if new_cp is not None and m.get("durum") != "iptal":
                m.setdefault("checkpoints", []).append(new_cp)
                m["aktif_checkpoint_sha"] = new_cp["sha"]
            if gorsel_sonuc is not None:
                m["gorsel_sonuc"] = gorsel_sonuc
                m.setdefault("gorsel_gecmisi", []).append(gorsel_sonuc)

        _sync_meta(_finalize_meta)
        terminal_persisted = True
    except Exception as exc:
        unexpected_err = exc
        try:
            with open(hata_path, "a", encoding="utf-8") as hf:
                hf.write(f"ERROR: bekçi beklenmeyen hata: {exc}\n")
        except OSError:
            pass
        _terminate_agy_group()
    finally:
        stop_watchdog.set()
        steer_stop.set()
        _close_stream_stdin()
        pg_cur = agy_pgid[0]
        own_pgrp = _get_own_pgrp()
        grp_still_live = (
            pg_cur is not None
            and pg_cur > 0
            and (own_pgrp is None or pg_cur != own_pgrp)
            and _platform.is_pgid_alive(pg_cur)
        )
        if (
            unexpected_err is not None
            or sigterm_received[0]
            or token_exceeded[0]
            or idle_timed_out[0]
            or agy_proc.poll() is None
            or grp_still_live
        ):
            _terminate_agy_group()
        if agy_proc.poll() is None:
            try:
                agy_proc.wait(timeout=2.0)
            except Exception:
                pass
        if steer_thread is not None and steer_thread.is_alive():
            steer_thread.join(timeout=1.5)
        if watchdog_thread is not None and watchdog_thread.is_alive():
            watchdog_thread.join(timeout=1.5)
        if stderr_thread is not None and stderr_thread.is_alive():
            stderr_thread.join(timeout=1.5)
        for stream in (agy_proc.stdout, agy_proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        if olaylar_file is not None and not olaylar_file.closed:
            try:
                olaylar_file.close()
            except OSError:
                pass
        if (
            hata_file is not None
            and not hata_file.closed
            and (stderr_thread is None or not stderr_thread.is_alive())
        ):
            try:
                hata_file.close()
            except OSError:
                pass
        if prev_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except Exception:
                pass
        if not terminal_persisted:
            crash_elapsed = round(time.time() - start_time, 2)
            crash_msg = (
                f"bekçi beklenmeyen hata: {unexpected_err}"
                if unexpected_err is not None
                else "bekçi beklenmedik şekilde sonlandı"
            )

            def _persist_crash(m: dict[str, Any]) -> None:
                if sigterm_received[0]:
                    m["durum"] = "iptal"
                else:
                    m["durum"] = "hata"
                    m["hata"] = crash_msg
                m["sure_s"] = crash_elapsed
                prev_total = sum(
                    float(t.get("sure_s", 0.0)) for t in m.get("turler", [])
                )
                m["toplam_sure_s"] = round(prev_total + crash_elapsed, 2)

            try:
                _sync_meta(_persist_crash)
            except Exception:
                pass
            if not os.path.isfile(rapor_path):
                try:
                    ortam._atomic_write_json(
                        task_dir,
                        "rapor.json",
                        {
                            "ozet": crash_msg,
                            "degisen_dosyalar": [],
                            "calistirilan_testler": [],
                            "acik_konular": [],
                            "basarili": False,
                        },
                    )
                except Exception:
                    pass
            if not os.path.isfile(yanit_path):
                try:
                    with open(yanit_path, "w", encoding="utf-8") as yf:
                        yf.write("")
                except OSError:
                    pass
        try:
            baton_kopru.sorulari_iptal_et(kopru_db, etiket)
        except Exception:
            pass
        if unexpected_err is not None:
            sys.exit(1)
