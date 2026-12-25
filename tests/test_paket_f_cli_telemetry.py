"""Paket F testleri: kota preflight, agy --mode plan/compact/clean, claude_danis sertleştirme ve zengin istatistik."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from typing import Any

import pytest

from baton import doktor, istatistik, katalog, kota, rapor
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


def test_kota_preflight_cache_doktor_and_low_quota_warning(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """agy usage --json 60sn önbelleklenmeli; doktor ve baslat düşük kotada uyarı vermeli."""
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": []}}), encoding="utf-8")
    calls_log = tmp_path / "agy_calls.log"
    fake_agy = tmp_path / "fake_agy.py"
    fake_agy.write_text(
        f"""#!/usr/bin/env python3
import json, sys
with open({repr(str(calls_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if len(sys.argv) >= 2 and sys.argv[1] == "usage":
    print(json.dumps({{
        "command": {{
            "data": {{
                "groups": [
                    {{
                        "name": "Gemini Models",
                        "buckets": [
                            {{"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h", "remaining_fraction": 0.05, "reset_time": "2026-12-20T22:00:00Z"}},
                            {{"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 0.72, "reset_time": "2026-12-27T00:00:00Z"}},
                        ],
                    }}
                ]
            }}
        }}
    }}))
    sys.exit(0)
if len(sys.argv) >= 2 and sys.argv[1] == "conversations":
    print("OK")
    sys.exit(0)
print(json.dumps({{"event": "init", "conversation_id": "conv-f-1", "init": {{"model": "test"}}}}), flush=True)
print(json.dumps({{
    "event": "result",
    "result": {{
        "conversation_id": "conv-f-1",
        "status": "SUCCESS",
        "response": json.dumps({{"ozet": "ok", "degisen_dosyalar": [], "calistirilan_testler": [], "acik_konular": [], "basarili": True}}),
        "duration_seconds": 0.1,
    }},
}}), flush=True)
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    monkeypatch.setenv("AJAN_AGY", str(fake_agy))
    monkeypatch.delenv("AJAN_KOTA_KAPALI", raising=False)

    q1 = kota.fetch_agy_quota(str(state_dir))
    assert q1 is not None
    assert q1["gemini_5h"] == 0.05
    assert q1["gemini_weekly"] == 0.72
    assert "5h:5%" in kota.format_quota_brief(q1)

    # İkinci çağrı önbellekten dönmeli (ek usage çağrısı yapılmamalı)
    q2 = kota.fetch_agy_quota(str(state_dir))
    assert q2 == q1
    usage_calls = [
        json.loads(ln)
        for ln in calls_log.read_text(encoding="utf-8").splitlines()
        if json.loads(ln)[:1] == ["usage"]
    ]
    assert len(usage_calls) == 1

    # doktor raporu quota alanını içermeli
    d_rep = doktor.run_doktor_checks(str(state_dir), str(settings))
    assert d_rep["quota"]["gemini_5h"] == 0.05

    # baslat düşük kota uyarısı basmalı + --disable-slash-commands ile etkisiz --mode plan geçmemeli
    env = dict(os.environ)
    env["AJAN_DIZIN"] = str(state_dir)
    env["AJAN_AYAR"] = str(settings)
    env["AJAN_AGY"] = str(fake_agy)
    env["AJAN_DIL"] = "tr"
    env.pop("BATON_DEPTH", None)
    r_ro = subprocess.run(
        [sys.executable, AJAN_PY, "baslat", "ro_plan", "-m", "incele", "--oku", str(tmp_path), "--bekle"],
        env=env,
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    assert r_ro.returncode == 0, r_ro.stderr
    assert "kotası düşük" in r_ro.stderr
    all_calls = [json.loads(ln) for ln in calls_log.read_text(encoding="utf-8").splitlines()]
    run_call = next(c for c in all_calls if "-p" in c)
    assert "--mode" not in run_call

    # baton sikistir -> agy conversations compact conv-f-1 -y
    r_cmp = subprocess.run(
        [sys.executable, AJAN_PY, "sikistir", "ro_plan"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_cmp.returncode == 0, r_cmp.stderr
    all_calls2 = [json.loads(ln) for ln in calls_log.read_text(encoding="utf-8").splitlines()]
    assert ["conversations", "compact", "conv-f-1", "-y"] in all_calls2

    # baton temizle --gun 0 -> agy conversations clean conv-f-1 -y
    r_cln = subprocess.run(
        [sys.executable, AJAN_PY, "temizle", "--gun", "0"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_cln.returncode == 0
    all_calls3 = [json.loads(ln) for ln in calls_log.read_text(encoding="utf-8").splitlines()]
    assert ["conversations", "clean", "conv-f-1", "-y"] in all_calls3

    # Soğuk önbellekte AJAN_KOTA_KONTROL=1 canlı kota uyarısı vermeli
    cold_state = tmp_path / "cold_state"
    cold_state.mkdir()
    env_live = dict(env, AJAN_DIZIN=str(cold_state), AJAN_KOTA_KONTROL="1")
    r_cold = subprocess.run(
        [sys.executable, AJAN_PY, "baslat", "ro_cold", "-m", "incele", "--oku", str(tmp_path), "--bekle"],
        env=env_live,
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    assert r_cold.returncode == 0, r_cold.stderr
    assert "kotası düşük" in r_cold.stderr


def test_claude_danis_hardening_disjoint_add_dir_and_preamble_json(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """claude_danis sertleştirme bayrakları, ayrık dosya --add-dir ve preamble'lı JSON ayrıştırma."""
    d1 = tmp_path / "tree_a"
    d2 = tmp_path / "tree_b"
    d1.mkdir()
    d2.mkdir()
    f1 = d1 / "a.py"
    f2 = d2 / "b.py"
    f1.write_text("a=1\n", encoding="utf-8")
    f2.write_text("b=2\n", encoding="utf-8")

    cl_log = tmp_path / "cl.log"
    fake_cl = tmp_path / "fake_cl.py"
    fake_cl.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys
with open({repr(str(cl_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
print("warning: preamble line")
print(json.dumps({{"result": "HARDENED_OK", "session_id": "s-h1", "total_cost_usd": 0.02, "duration_ms": 120}}))
""",
        encoding="utf-8",
    )
    fake_cl.chmod(fake_cl.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("AJAN_CLAUDE", str(fake_cl))
    monkeypatch.delenv("BATON_DEPTH", raising=False)

    res = baton_kopru.claude_danis_calistir(
        soru="Check",
        dosyalar=[str(f1), str(f2)],
        max_budget_usd=0.25,
        fallback_model="haiku",
    )
    assert res["basarili"] is True
    assert res["yanit"] == "HARDENED_OK"
    assert res["cost_usd"] == 0.02

    call = json.loads(cl_log.read_text(encoding="utf-8").splitlines()[0])
    argv = call["argv"]
    for flag in ("--strict-mcp-config", "--safe-mode", "--restricted", "--no-session-persistence"):
        assert flag in argv
    assert argv[argv.index("--permission-prompts") + 1] == "none"
    assert argv[argv.index("--max-budget-usd") + 1] == "0.25"
    assert argv[argv.index("--fallback-model") + 1] == "haiku"
    assert "--bare" not in argv

    # Ayrık sistem dosyası ve tmp_path dosyalarında cwd kök dizin olmamalı, --add-dir eklenmeli
    sys_file = (
        os.path.join(
            os.environ.get("WINDIR", r"C:\Windows"),
            "System32",
            "drivers",
            "etc",
            "hosts",
        )
        if os.name == "nt"
        else "/etc/hosts"
    )
    cwd_inf, add_dirs = baton_kopru._infer_cwd_and_add_dirs([sys_file, str(f1)])
    assert cwd_inf is not None and os.path.dirname(cwd_inf) != cwd_inf
    assert len(add_dirs) == 1


def test_istatistik_cache_thinking_error_categories_and_helium_family(tmp_path: Any) -> None:
    """helium PREFERRED_FAMILIES'te olmalı; istatistik thinking/cache/stream_kesildi/ag_hatasi + display_name."""
    assert "helium" in katalog.PREFERRED_FAMILIES
    assert katalog.PREFERRED_FAMILIES.index("neon") < katalog.PREFERRED_FAMILIES.index("carbon")
    assert katalog.PREFERRED_FAMILIES.index("carbon") < katalog.PREFERRED_FAMILIES.index("hydrogen")

    # extract_denied_actions display_name desteği
    denied = rapor.extract_denied_actions(
        {"denied_actions": [{"action": "command", "display_name": "RunCommand"}]}
    )
    assert denied == ["command RunCommand"]

    # istatistik thinking/cache + stream_kesildi + ag_hatasi + rapor.json 429
    state = tmp_path / "st"
    state.mkdir()
    for tag, meta, rep, hlog in (
        (
            "t_ok",
            {"durum": "bitti", "tur": 1, "sure_s": 5.0, "token_toplami": {"input_tokens": 100, "thinking_tokens": 60, "cache_read_tokens": 900, "total_tokens": 200}},
            {"basarili": True},
            "",
        ),
        (
            "t_stream",
            {"durum": "hata", "hata": "ERROR", "tur": 1, "sure_s": 10.0, "token_toplami": {"total_tokens": 50}},
            {"basarili": False},
            "The stream was interrupted. Please continue.",
        ),
        (
            "t_net",
            {"durum": "hata", "hata": "TLS connection reset", "tur": 1, "sure_s": 3.0, "token_toplami": {"total_tokens": 10}},
            {"basarili": False},
            "",
        ),
        (
            "t_429_rep",
            {"durum": "bitti", "tur": 1, "sure_s": 4.0, "token_toplami": {"total_tokens": 20}},
            {"basarili": False, "acik_konular": ["HTTP 429 rate limit exceeded"]},
            "",
        ),
    ):
        td = state / tag
        td.mkdir()
        (td / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        (td / "rapor.json").write_text(json.dumps(rep), encoding="utf-8")
        if hlog:
            (td / "hata.log").write_text(hlog, encoding="utf-8")

    st = istatistik.collect_stats(str(state), gun=0)
    assert st["thinking_token_toplam"] == 60
    assert st["cache_read_token_toplam"] == 900
    assert st["cache_isabet_orani"] == 90.0
    assert st["hata_kategorileri"]["stream_kesildi"] == 1
    assert st["hata_kategorileri"]["ag_hatasi"] == 1
    assert st["hata_kategorileri"]["model_kota"] == 1
