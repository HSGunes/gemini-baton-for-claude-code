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
from typing import Any

from baton import katalog, mesajlar, ortam, rapor, worktree
import baton_kopru


def run_dogrulama_komut(
    komut: str,
    cwd: str | None = None,
    zaman_asimi: float | None = None,
) -> tuple[int, str]:
    """Doğrulama komutunu çalıştırır ve (çıkış_kodu, birleşik_çıktı) döner."""
    try:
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
        )
        return proc.returncode, proc.stdout or ""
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
                meta["durum"] = "hata"
                meta["hata"] = mesajlar.tr(
                    "err_dep_failed", dep=dep, durum=dep_status
                )
                meta["sonra_bekleniyor"] = False
                meta["son_adim"] = None
                ortam.save_meta(task_dir, meta)
                default_rapor = {
                    "ozet": meta["hata"],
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
    meta["sonra_bekleniyor"] = False
    meta["son_adim"] = None
    meta["baslangic_zamani"] = datetime.now().isoformat()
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

    start_time = time.time()
    meta["baslangic_zamani"] = datetime.now().isoformat()
    meta["bekci_pid"] = os.getpid()
    ortam.save_meta(task_dir, meta)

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

    use_stream_input = bool(meta.get("canli_girdi"))
    if use_stream_input:
        cmd = [
            agy_bin,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
        ]
    else:
        cmd = [
            agy_bin,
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
    sigterm_received = [False]
    prev_sigterm = None

    def _on_sigterm(_signum: int, _frame: Any) -> None:
        sigterm_received[0] = True
        if agy_proc is not None and agy_proc.poll() is None:
            try:
                pgid = os.getpgid(agy_proc.pid)
                os.killpg(pgid, signal.SIGTERM)
            except Exception:
                try:
                    agy_proc.terminate()
                except Exception:
                    pass

    try:
        prev_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
    except Exception:
        prev_sigterm = None

    try:
        agy_proc = subprocess.Popen(
            cmd,
            cwd=calisma_dir,
            env=child_env,
            stdin=subprocess.PIPE if use_stream_input else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
    except Exception as e:
        if prev_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except Exception:
                pass
        with open(hata_path, "a", encoding="utf-8") as hf:
            hf.write(f"ERROR: agy başlatılamadı: {e}\n")
        meta["durum"] = "hata"
        meta["hata"] = f"agy başlatılamadı: {e}"
        meta["sure_s"] = round(time.time() - start_time, 2)
        prev_total = sum(
            float(t.get("sure_s", 0.0)) for t in meta.get("turler", [])
        )
        meta["toplam_sure_s"] = round(prev_total + meta["sure_s"], 2)
        ortam.save_meta(task_dir, meta)

        default_rapor = {
            "ozet": "",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": False,
        }
        with open(rapor_path, "w", encoding="utf-8") as rf:
            json.dump(default_rapor, rf, indent=2, ensure_ascii=False)
        with open(yanit_path, "w", encoding="utf-8") as yf:
            yf.write("")
        sys.exit(1)

    meta_lock = threading.Lock()
    with meta_lock:
        meta["pid"] = agy_proc.pid
        ortam.save_meta(task_dir, meta)

    hata_file = open(hata_path, "a", encoding="utf-8")
    olaylar_file = open(olaylar_path, "a", encoding="utf-8")

    last_activity = [time.time()]
    bg_idle_wait = [False]
    idle_timed_out = [False]
    stop_watchdog = threading.Event()
    kopru_db = baton_kopru.get_kopru_db_path(state_root)

    def read_stderr() -> None:
        assert agy_proc is not None
        assert agy_proc.stderr is not None
        for err_line in iter(agy_proc.stderr.readline, ""):
            last_activity[0] = time.time()
            hata_file.write(err_line)
            hata_file.flush()
            if rapor._is_benign_stderr_status(err_line):
                bg_idle_wait[0] = True
                with meta_lock:
                    meta["son_adim"] = mesajlar.tr("step_waiting_bg")
                    ortam.save_meta(task_dir, meta)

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
                try:
                    pgid = os.getpgid(agy_proc.pid)
                    os.killpg(pgid, signal.SIGTERM)
                except Exception:
                    try:
                        agy_proc.terminate()
                    except Exception:
                        pass
                kill_deadline = time.time() + 1.5
                while time.time() < kill_deadline and agy_proc.poll() is None:
                    time.sleep(0.05)
                if agy_proc.poll() is None:
                    try:
                        pgid = os.getpgid(agy_proc.pid)
                        os.killpg(pgid, signal.SIGKILL)
                    except Exception:
                        try:
                            agy_proc.kill()
                        except Exception:
                            pass
                break

    watchdog_thread: threading.Thread | None = None
    if idle_limit > 0:
        watchdog_thread = threading.Thread(target=idle_watchdog, daemon=True)
        watchdog_thread.start()

    stdin_lock = threading.Lock()
    steer_stop = threading.Event()
    steer_thread: threading.Thread | None = None

    def _close_stream_stdin() -> None:
        if not use_stream_input or agy_proc is None or agy_proc.stdin is None:
            return
        with stdin_lock:
            try:
                if not agy_proc.stdin.closed:
                    agy_proc.stdin.close()
            except OSError:
                pass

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
            while not steer_stop.wait(0.25):
                if agy_proc.poll() is not None:
                    break
                if not os.path.isfile(kopru_db):
                    continue
                try:
                    msgs = baton_kopru.mesajlari_oku(
                        kopru_db,
                        alici=target_recipient,
                        sadece_okunmamis=True,
                        limit=10,
                        okundu_isaretle=True,
                        okuyucu=target_recipient,
                    )
                except Exception:
                    continue
                for m in msgs:
                    if str(m.get("konu") or "").strip().lower() not in (
                        "yonlendir",
                        "steer",
                    ):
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
                    with stdin_lock:
                        if agy_proc.stdin is None or agy_proc.stdin.closed:
                            return
                        try:
                            agy_proc.stdin.write(line_out)
                            agy_proc.stdin.flush()
                        except OSError:
                            return

        steer_thread = threading.Thread(target=_steer_loop, daemon=True)
        steer_thread.start()

    final_response = ""
    structured_output: dict[str, Any] | None = None
    result_status = None
    result_duration = None
    result_error = ""
    raw_token_limit = meta.get("maks_token")
    token_limit = (
        int(raw_token_limit)
        if isinstance(raw_token_limit, (int, float))
        and not isinstance(raw_token_limit, bool)
        and int(raw_token_limit) > 0
        else 0
    )
    token_exceeded = [False]
    token_used_at_stop = [0]

    def _terminate_agy_group() -> None:
        assert agy_proc is not None
        if agy_proc.poll() is not None:
            return
        try:
            pgid = os.getpgid(agy_proc.pid)
            os.killpg(pgid, signal.SIGTERM)
        except Exception:
            try:
                agy_proc.terminate()
            except Exception:
                pass
        kill_deadline = time.time() + 1.5
        while time.time() < kill_deadline and agy_proc.poll() is None:
            time.sleep(0.05)
        if agy_proc.poll() is None:
            try:
                pgid = os.getpgid(agy_proc.pid)
                os.killpg(pgid, signal.SIGKILL)
            except Exception:
                try:
                    agy_proc.kill()
                except Exception:
                    pass

    def _check_token_budget() -> bool:
        if token_limit <= 0 or token_exceeded[0]:
            return False
        tt = meta.get("token_toplami") or {}
        tot_field = int(tt.get("total_tokens", 0) or 0)
        io_sum = int(tt.get("input_tokens", 0) or 0) + int(
            tt.get("output_tokens", 0) or 0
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
    prev_round_tokens: dict[str, int] = {
        k: (
            int((meta.get("token_toplami") or {}).get(k, 0) or 0)
            if int(meta.get("tur", 1)) > 1
            else 0
        )
        for k in token_keys
    }
    step_usage_by_idx: dict[int, dict[str, int]] = {}
    round_usage_max: dict[str, int] = {k: 0 for k in token_keys}

    def _apply_round_tokens() -> bool:
        changed = False
        tt = meta.setdefault("token_toplami", {})
        for k in token_keys:
            step_sum = sum(u.get(k, 0) for u in step_usage_by_idx.values())
            round_val = max(step_sum, round_usage_max[k])
            new_val = prev_round_tokens[k] + round_val
            if new_val != int(tt.get(k, 0) or 0) or (
                k in ("input_tokens", "output_tokens", "total_tokens")
                and k not in tt
            ):
                tt[k] = new_val
                changed = True
        io_fallback = int(tt.get("input_tokens", 0) or 0) + int(
            tt.get("output_tokens", 0) or 0
        )
        if int(tt.get("total_tokens", 0) or 0) == 0 and io_fallback > 0:
            tt["total_tokens"] = io_fallback
            changed = True
        return changed

    yazilan_dosyalar: list[str] = list(meta.get("yazilan_dosyalar", []))
    calistirilan_komutlar: list[str] = list(
        meta.get("calistirilan_komutlar", [])
    )
    reddedilen_eylemler: list[str] = list(meta.get("reddedilen_eylemler", []))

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

        event_type = ev.get("event")

        if event_type == "init":
            cid = ev.get("conversation_id")
            if cid:
                with meta_lock:
                    meta["conversation_id"] = cid
                    ortam.save_meta(task_dir, meta)

        elif event_type == "step_update":
            su = ev.get("step_update", {})
            cid = su.get("conversation_id")
            step_index = su.get("step_index", 0)
            tool_name = su.get("tool_name")
            tool_info = su.get("tool_info", {})
            params = (
                tool_info.get("parameters", {})
                if isinstance(tool_info, dict)
                else {}
            )
            usage = su.get("usage")

            with meta_lock:
                meta_dirty = False
                if cid and not meta.get("conversation_id"):
                    meta["conversation_id"] = cid
                    meta_dirty = True

                prev_son_adim = meta.get("son_adim")
                if tool_name:
                    if rapor.is_write_tool(tool_name):
                        p = rapor.extract_file_path(params)
                        if p and p not in yazilan_dosyalar:
                            yazilan_dosyalar.append(p)
                            meta["yazilan_dosyalar"] = yazilan_dosyalar
                            meta_dirty = True
                        detail = os.path.basename(p) if p else ""
                        meta["son_adim"] = f"{tool_name} {detail}".strip()
                    elif rapor.is_command_tool(tool_name):
                        cmd_str = rapor.extract_command(params)
                        if cmd_str:
                            short_cmd = cmd_str.splitlines()[0].strip()[:160]
                            if short_cmd and short_cmd not in calistirilan_komutlar:
                                calistirilan_komutlar.append(short_cmd)
                                meta["calistirilan_komutlar"] = calistirilan_komutlar
                                meta_dirty = True
                            detail = short_cmd.split()[0] if short_cmd else ""
                        else:
                            detail = ""
                        meta["son_adim"] = f"{tool_name} {detail}".strip()
                    elif "mcp" in tool_name.lower():
                        mcp_tool = (
                            params.get("ToolName") or params.get("tool_name")
                            if isinstance(params, dict)
                            else None
                        )
                        meta["son_adim"] = (
                            f"mcp {str(mcp_tool).strip()}"
                            if mcp_tool and str(mcp_tool).strip()
                            else tool_name
                        )
                    else:
                        p = rapor.extract_file_path(params)
                        detail = os.path.basename(p) if p else ""
                        meta["son_adim"] = f"{tool_name} {detail}".strip()
                elif su.get("step_type"):
                    meta["son_adim"] = str(su.get("step_type"))
                else:
                    meta["son_adim"] = f"adım {step_index}"

                if meta.get("son_adim") != prev_son_adim:
                    meta_dirty = True

                usage_updated = False
                if isinstance(usage, dict):
                    s_idx = int(step_index) if isinstance(step_index, int) else 0
                    slot = step_usage_by_idx.setdefault(s_idx, {})
                    for k in token_keys:
                        if k in usage and usage[k] is not None:
                            slot[k] = max(slot.get(k, 0), int(usage[k]))
                            usage_updated = True
                    if _apply_round_tokens():
                        meta_dirty = True

                if meta_dirty:
                    ortam.save_meta(task_dir, meta)
                hit_budget = _check_token_budget() if usage_updated else False
            if hit_budget:
                stop_watchdog.set()
                _terminate_agy_group()
                break

        elif event_type == "result":
            res = ev.get("result", {})
            cid = res.get("conversation_id")
            result_status = res.get("status")
            extracted_err = rapor.extract_result_error(res, ev)
            if extracted_err:
                result_error = extracted_err
            final_response = res.get("response", "") or ""
            raw_so = res.get("structured_output")
            if isinstance(raw_so, dict):
                structured_output = raw_so
            result_duration = res.get("duration_seconds")
            usage = res.get("usage")
            denied = rapor.extract_denied_actions(res, ev)
            with meta_lock:
                if cid:
                    meta["conversation_id"] = cid
                if denied:
                    for act in denied:
                        if act not in reddedilen_eylemler:
                            reddedilen_eylemler.append(act)
                    meta["reddedilen_eylemler"] = reddedilen_eylemler
                usage_updated = False
                if isinstance(usage, dict):
                    for k in token_keys:
                        if k in usage and usage[k] is not None:
                            round_usage_max[k] = max(
                                round_usage_max[k], int(usage[k])
                            )
                            usage_updated = True
                    _apply_round_tokens()
                hit_budget = _check_token_budget() if usage_updated else False
            if hit_budget:
                stop_watchdog.set()
                steer_stop.set()
                _close_stream_stdin()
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
    if not stderr_thread.is_alive():
        hata_file.close()
    olaylar_file.close()
    if prev_sigterm is not None:
        try:
            signal.signal(signal.SIGTERM, prev_sigterm)
        except Exception:
            pass

    if not final_response.strip() and structured_output:
        final_response = json.dumps(structured_output, ensure_ascii=False)

    # İptal kontrolü (dışarıdan iptal edilmiş veya SIGTERM alınmış olabilir)
    latest_meta = ortam.load_meta(task_dir)
    with meta_lock:
        if sigterm_received[0] or (latest_meta and latest_meta.get("durum") == "iptal"):
            meta["durum"] = "iptal"
        elif token_exceeded[0]:
            meta["durum"] = "hata"
            meta["hata"] = mesajlar.tr(
                "err_token_budget",
                used=token_used_at_stop[0],
                limit=token_limit,
            )
        elif idle_timed_out[0]:
            meta["durum"] = "hata"
            meta["hata"] = mesajlar.tr("err_idle_timeout", seconds=idle_limit)
        else:
            if result_status == "SUCCESS" and final_response.strip():
                meta["durum"] = "bitti"
            else:
                meta["durum"] = "hata"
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
                    (ln.strip() for ln in result_error.splitlines() if ln.strip()),
                    "",
                )
                last_err = rapor.get_last_error_from_log(hata_path)
                if result_status and result_status != "SUCCESS":
                    if first_err_line:
                        meta["hata"] = f"{result_status}: {first_err_line}"
                    else:
                        meta["hata"] = str(result_status)
                elif first_err_line:
                    meta["hata"] = first_err_line
                elif last_err:
                    meta["hata"] = last_err
                elif agy_proc.returncode not in (0, None):
                    meta["hata"] = f"agy çıkış kodu: {agy_proc.returncode}"
                elif not final_response.strip():
                    meta["hata"] = "Boş yanıt döndü"
                else:
                    meta["hata"] = "Bilinmeyen hata"

        elapsed = round(time.time() - start_time, 2)
        tur = meta.get("tur", 1)
        if tur > 1:
            meta["sure_s"] = elapsed
        else:
            meta["sure_s"] = (
                float(result_duration) if result_duration is not None else elapsed
            )

        prev_total = sum(
            float(t.get("sure_s", 0.0)) for t in meta.get("turler", [])
        )
        meta["toplam_sure_s"] = round(prev_total + meta["sure_s"], 2)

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
                os.replace(tmp_y, yanit_path)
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
                meta["durum"] == "hata" and parsed_rapor.get("basarili") is None
            ):
                parsed_rapor["basarili"] = False

            ortam._atomic_write_json(task_dir, "rapor.json", parsed_rapor)

        wt_cp_path = str(meta.get("worktree_path") or "")
        if wt_cp_path and os.path.isdir(wt_cp_path) and meta["durum"] != "iptal":
            try:
                existing_cps = meta.get("checkpoints") or []
                active_cp = str(meta.get("aktif_checkpoint_sha") or "").strip()
                if active_cp:
                    parent_sha = active_cp
                elif existing_cps and isinstance(existing_cps[-1], dict):
                    parent_sha = str(existing_cps[-1].get("sha") or "")
                else:
                    parent_sha = str(meta.get("git_base_sha") or "HEAD")
                cp = worktree.create_round_checkpoint(
                    wt_cp_path, etiket, int(meta.get("tur", 1)), parent_sha
                )
                if cp is not None:
                    meta.setdefault("checkpoints", []).append(cp)
                    meta["aktif_checkpoint_sha"] = cp["sha"]
            except Exception:
                pass

        ortam.save_meta(task_dir, meta)
    baton_kopru.sorulari_iptal_et(
        baton_kopru.get_kopru_db_path(state_root), etiket
    )
