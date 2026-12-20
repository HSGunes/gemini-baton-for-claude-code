"""Background supervisor process (run_bekci) and verification runner."""

from __future__ import annotations

from datetime import datetime
import json
import os
import subprocess
import sys
import threading
import time
from typing import Any

from baton import katalog, mesajlar, ortam, rapor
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

    agy_bin = ortam.get_agy_binary()

    tur = meta.get("tur", 1)
    if tur == 1:
        pointer_prompt = mesajlar.tr("pointer_prompt_turn1")
    else:
        followup = meta.get("takip_mesaji", "")
        pointer_prompt = followup or mesajlar.tr("pointer_prompt_followup")

    cmd = [
        agy_bin,
        "-p",
        pointer_prompt,
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
    ]

    model_id = katalog.resolve_model(meta.get("model"))
    cmd.extend(["--model", model_id])

    if meta.get("effort"):
        cmd.extend(["--effort", str(meta["effort"])])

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
    try:
        agy_proc = subprocess.Popen(
            cmd,
            cwd=calisma_dir,
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
    except Exception as e:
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

    def read_stderr() -> None:
        assert agy_proc is not None
        assert agy_proc.stderr is not None
        for err_line in iter(agy_proc.stderr.readline, ""):
            hata_file.write(err_line)
            hata_file.flush()
            if rapor._is_benign_stderr_status(err_line):
                with meta_lock:
                    meta["son_adim"] = mesajlar.tr("step_waiting_bg")
                    ortam.save_meta(task_dir, meta)

    stderr_thread = threading.Thread(target=read_stderr, daemon=True)
    stderr_thread.start()

    final_response = ""
    structured_output: dict[str, Any] | None = None
    result_status = None
    result_duration = None
    result_error = ""

    yazilan_dosyalar: list[str] = list(meta.get("yazilan_dosyalar", []))
    calistirilan_komutlar: list[str] = list(
        meta.get("calistirilan_komutlar", [])
    )
    reddedilen_eylemler: list[str] = list(meta.get("reddedilen_eylemler", []))

    assert agy_proc.stdout is not None
    for line in iter(agy_proc.stdout.readline, ""):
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
                if cid and not meta.get("conversation_id"):
                    meta["conversation_id"] = cid

                if tool_name:
                    if rapor.is_write_tool(tool_name):
                        p = rapor.extract_file_path(params)
                        if p and p not in yazilan_dosyalar:
                            yazilan_dosyalar.append(p)
                            meta["yazilan_dosyalar"] = yazilan_dosyalar
                        detail = os.path.basename(p) if p else ""
                        meta["son_adim"] = f"{tool_name} {detail}".strip()
                    elif rapor.is_command_tool(tool_name):
                        cmd_str = rapor.extract_command(params)
                        if cmd_str and cmd_str not in calistirilan_komutlar:
                            calistirilan_komutlar.append(cmd_str)
                            meta["calistirilan_komutlar"] = calistirilan_komutlar
                        detail = cmd_str.split()[0] if cmd_str else ""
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

                if isinstance(usage, dict):
                    for k in ["input_tokens", "output_tokens", "total_tokens"]:
                        if k in usage and usage[k] is not None:
                            meta["token_toplami"][k] = max(
                                meta["token_toplami"].get(k, 0), int(usage[k])
                            )

                ortam.save_meta(task_dir, meta)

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
                if isinstance(usage, dict):
                    for k in ["input_tokens", "output_tokens", "total_tokens"]:
                        if k in usage and usage[k] is not None:
                            meta["token_toplami"][k] = max(
                                meta["token_toplami"].get(k, 0), int(usage[k])
                            )

    agy_proc.wait()
    stderr_thread.join(timeout=2.0)
    hata_file.close()
    olaylar_file.close()

    if not final_response.strip() and structured_output:
        final_response = json.dumps(structured_output, ensure_ascii=False)

    # İptal kontrolü (dışarıdan iptal edilmiş olabilir)
    latest_meta = ortam.load_meta(task_dir)
    if latest_meta and latest_meta.get("durum") == "iptal":
        meta["durum"] = "iptal"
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

    with open(yanit_path, "w", encoding="utf-8") as yf:
        yf.write(final_response)

    parsed_rapor = rapor.extract_rapor(
        final_response,
        yazilan_dosyalar,
        calistirilan_komutlar,
        structured_output=structured_output,
    )
    if reddedilen_eylemler:
        parsed_rapor["reddedilen_eylemler"] = list(reddedilen_eylemler)
    if meta["durum"] == "hata" and parsed_rapor.get("basarili") is None:
        parsed_rapor["basarili"] = False

    with open(rapor_path, "w", encoding="utf-8") as rf:
        json.dump(parsed_rapor, rf, indent=2, ensure_ascii=False)
        rf.write("\n")

    ortam.save_meta(task_dir, meta)
    baton_kopru.sorulari_iptal_et(
        baton_kopru.get_kopru_db_path(state_root), etiket
    )
