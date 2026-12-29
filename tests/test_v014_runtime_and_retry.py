"""Tests for Baton Relay v0.14.0 runtime resilience, effort-aware stalls, live duration, and 503 auto-retry."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import textwrap
import threading
import time
from typing import Any

import pytest

from baton import bekci, istatistik, katalog, ortam


def _write_fake_agy(path: Path, body: str) -> str:
    """Write a cross-platform Python fake agy script (POSIX + Windows via .py)."""
    path.write_text(
        "#!/usr/bin/env python3\n" + textwrap.dedent(body), encoding="utf-8"
    )
    if os.name != "nt":
        path.chmod(0o755)
    return str(path)


# ---------------------------------------------------------------------------
# 1. Effort-aware stall thresholds (ortam.resolve_task_effort & get_stall_threshold)
# ---------------------------------------------------------------------------
def test_resolve_task_effort_and_stall_thresholds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AJAN_TAKILMA_SURESI", raising=False)

    # Zero-arg / None meta keeps 180.0s backwards compatibility
    assert ortam.resolve_task_effort(None) == ""
    assert ortam.get_stall_threshold() == 180.0
    assert ortam.get_stall_threshold(None) == 180.0

    # Explicit effort levels (including Turkish alias "orta" -> "medium")
    expected_efforts = [
        ("xhigh", "xhigh", 420.0),
        ("XHIGH", "xhigh", 420.0),
        ("max", "max", 420.0),
        ("high", "high", 300.0),
        ("medium", "medium", 240.0),
        ("orta", "medium", 240.0),
        ("low", "low", 180.0),
        ("none", "none", 180.0),
    ]
    for raw_eff, norm_eff, thr in expected_efforts:
        meta = {"effort": raw_eff, "model": "gemini-4-neon-low"}
        assert ortam.resolve_task_effort(meta) == norm_eff
        assert ortam.get_stall_threshold(meta) == thr

    # Orchestrator / orkestra variants always map to xhigh (420s)
    for orch in (
        "orkestra",
        "orkestra-neon",
        "ORCHESTRATOR",
        "gemini-pro-orchestrator-neon",
        "gemini-pro-orchestrator",
    ):
        assert ortam.resolve_task_effort({"model": orch}) == "xhigh"
        assert ortam.get_stall_threshold({"model": orch}) == 420.0
        assert ortam.resolve_task_effort({"cozulmus_model": orch}) == "xhigh"

    # Model suffix extraction & cozulmus_model priority over model
    assert (
        ortam.resolve_task_effort(
            {
                "cozulmus_model": "gemini-4-neon-xhigh",
                "model": "gemini-4-neon-low",
            }
        )
        == "xhigh"
    )
    assert (
        ortam.get_stall_threshold(
            {
                "cozulmus_model": "gemini-4-neon-xhigh",
                "model": "gemini-4-neon-low",
            }
        )
        == 420.0
    )
    assert ortam.resolve_task_effort({"model": "gemini-4-carbon-high"}) == "high"
    assert ortam.get_stall_threshold({"model": "gemini-4-carbon-high"}) == 300.0
    assert ortam.resolve_task_effort({"model": "neon-orta"}) == "medium"
    assert ortam.get_stall_threshold({"model": "neon-orta"}) == 240.0
    assert ortam.resolve_task_effort({"model": "gemini-4-neon-low"}) == "low"
    assert ortam.get_stall_threshold({"model": "gemini-4-neon-low"}) == 180.0
    assert ortam.resolve_task_effort({"model": "model-max"}) == "max"
    assert ortam.get_stall_threshold({"model": "model-max"}) == 420.0
    assert ortam.resolve_task_effort({"model": "model-none"}) == "none"
    assert ortam.get_stall_threshold({"model": "model-none"}) == 180.0

    # Unknown custom model without effort suffix -> "" -> 180.0s fallback
    assert ortam.resolve_task_effort({"model": "custom-endpoint"}) == ""
    assert ortam.get_stall_threshold({"model": "custom-endpoint"}) == 180.0

    # None / "" / "auto" resolves lazily via katalog.resolve_model(None)
    monkeypatch.setattr(
        katalog, "resolve_model", lambda _m=None: "gemini-4-neon-xhigh"
    )
    for auto_val in (None, "", "auto", "AUTO"):
        assert ortam.resolve_task_effort({"model": auto_val}) == "xhigh"
        assert ortam.get_stall_threshold({"model": auto_val}) == 420.0

    monkeypatch.setattr(
        katalog, "resolve_model", lambda _m=None: "gemini-4-carbon-high"
    )
    assert ortam.resolve_task_effort({"model": "auto"}) == "high"
    assert ortam.get_stall_threshold({"model": "auto"}) == 300.0

    # AJAN_TAKILMA_SURESI env var ALWAYS overrides everything when positive float
    monkeypatch.setenv("AJAN_TAKILMA_SURESI", "95.5")
    assert ortam.get_stall_threshold() == 95.5
    assert ortam.get_stall_threshold({"effort": "xhigh"}) == 95.5
    assert ortam.get_stall_threshold({"model": "orkestra"}) == 95.5

    # Invalid / non-positive env var is ignored
    monkeypatch.setenv("AJAN_TAKILMA_SURESI", "-10")
    assert ortam.get_stall_threshold({"effort": "xhigh"}) == 420.0
    monkeypatch.setenv("AJAN_TAKILMA_SURESI", "not-a-number")
    assert ortam.get_stall_threshold({"effort": "high"}) == 300.0


def test_is_task_stalled_respects_effort_thresholds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AJAN_TAKILMA_SURESI", raising=False)

    idle_ts = time.time() - 272.0
    idle_iso = datetime.fromtimestamp(idle_ts).isoformat()

    def _make_idle_task(name: str, extra: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
        tdir = tmp_path / name
        tdir.mkdir()
        olaylar = tdir / "olaylar.jsonl"
        olaylar.write_text('{"event":"init"}\n', encoding="utf-8")
        os.utime(olaylar, (idle_ts, idle_ts))
        meta = {
            "etiket": name,
            "durum": "calisiyor",
            "pid": os.getpid(),
            "baslangic_zamani": idle_iso,
            "son_adim": "thinking",
            **extra,
        }
        return tdir, meta

    # 272s idle on xhigh (420s limit) -> NOT stalled
    t_xhigh, m_xhigh = _make_idle_task(
        "t_xhigh", {"cozulmus_model": "gemini-4-neon-xhigh"}
    )
    stalled_x, idle_x = ortam.is_task_stalled(str(t_xhigh), m_xhigh)
    assert stalled_x is False
    assert 270.0 <= idle_x <= 285.0

    # 272s idle on high (300s limit) -> NOT stalled
    t_high, m_high = _make_idle_task("t_high", {"model": "gemini-4-carbon-high"})
    stalled_h, _ = ortam.is_task_stalled(str(t_high), m_high)
    assert stalled_h is False

    # 272s idle on medium (240s limit) -> stalled
    t_med, m_med = _make_idle_task("t_med", {"effort": "medium"})
    stalled_m, _ = ortam.is_task_stalled(str(t_med), m_med)
    assert stalled_m is True

    # 272s idle on low (180s limit) -> stalled
    t_low, m_low = _make_idle_task("t_low", {"model": "gemini-4-neon-low"})
    stalled_l, idle_l = ortam.is_task_stalled(str(t_low), m_low)
    assert stalled_l is True
    assert 270.0 <= idle_l <= 285.0

    # Env override forces stall even on xhigh
    monkeypatch.setenv("AJAN_TAKILMA_SURESI", "200")
    stalled_env, _ = ortam.is_task_stalled(str(t_xhigh), m_xhigh)
    assert stalled_env is True


# ---------------------------------------------------------------------------
# 2. Live duration (ortam.get_live_duration_seconds & dashboard snapshot)
# ---------------------------------------------------------------------------
def test_get_live_duration_seconds_and_dashboard_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AJAN_TAKILMA_SURESI", raising=False)

    # Running round 1 task started 45s ago (sure_s absent / 0)
    run_start = (datetime.now() - timedelta(seconds=45)).isoformat()
    running_r1 = {
        "etiket": "live_r1",
        "durum": "calisiyor",
        "pid": os.getpid(),
        "tur": 1,
        "baslangic_zamani": run_start,
        "turler": [],
    }
    cur_r1, tot_r1 = ortam.get_live_duration_seconds(running_r1)
    assert 43.0 <= cur_r1 <= 55.0
    assert cur_r1 == tot_r1

    # Running round 2 task accumulates prior round duration
    r2_start = (datetime.now() - timedelta(seconds=15)).isoformat()
    running_r2 = {
        "etiket": "live_r2",
        "durum": "calisiyor",
        "pid": os.getpid(),
        "tur": 2,
        "baslangic_zamani": r2_start,
        "turler": [{"tur": 1, "sure_s": 30.5}],
    }
    cur_r2, tot_r2 = ortam.get_live_duration_seconds(running_r2)
    assert 13.0 <= cur_r2 <= 25.0
    assert abs(tot_r2 - round(30.5 + cur_r2, 1)) <= 0.1

    # Finished task returns persisted sure_s and toplam_sure_s
    done_meta = {
        "etiket": "done_t",
        "durum": "bitti",
        "tur": 2,
        "sure_s": 12.34,
        "toplam_sure_s": 42.86,
        "baslangic_zamani": (datetime.now() - timedelta(hours=2)).isoformat(),
    }
    assert ortam.get_live_duration_seconds(done_meta) == (12.34, 42.86)

    done_no_tot = {"etiket": "done_1", "durum": "bitti", "sure_s": 7.77}
    assert ortam.get_live_duration_seconds(done_no_tot) == (7.77, 7.77)

    # Dashboard snapshot uses live ticking duration for running task instead of 0.0s
    state_root = tmp_path / "dash_state"
    (state_root / "live_r1").mkdir(parents=True)
    ortam.save_meta(
        str(state_root / "live_r1"),
        {**running_r1, "cozulmus_model": "gemini-4-neon-xhigh", "son_adim": "read_file x.py"},
    )
    (state_root / "done_t").mkdir(parents=True)
    ortam.save_meta(str(state_root / "done_t"), done_meta)

    snap = istatistik.collect_dashboard_snapshot(
        str(state_root), quota_cache_only=True
    )
    by_tag = {t["etiket"]: t for t in snap["gorevler"]}
    assert 43.0 <= by_tag["live_r1"]["sure_s"] <= 55.0
    assert by_tag["done_t"]["sure_s"] == 12.34

    frame = istatistik.render_dashboard_frame(snap, use_ansi=False)
    live_line = next(ln for ln in frame.splitlines() if "live_r1" in ln)
    assert "0.0s" not in live_line


# ---------------------------------------------------------------------------
# 3. Transient 503 detection, retry config, and internal 503 counting
# ---------------------------------------------------------------------------
def test_is_transient_503_error_and_retry_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Transient outages -> True
    for msg in (
        "HTTP 503 Service Unavailable",
        "ERROR: 503 UNAVAILABLE",
        '{"error":{"code":503,"status":"UNAVAILABLE","message":"busy"}}',
        "The service is temporarily unavailable",
        "Model is currently overloaded, please retry",
        "Insufficient capacity on backend cluster",
        "Please try again later",
        "502 Bad Gateway",
        "504 Gateway Timeout",
        "DEADLINE_EXCEEDED: upstream timed out",
        "Upstream returned status 503",
        "Backend server unavailable",
    ):
        assert bekci.is_transient_503_error(msg) is True, f"Expected True for: {msg}"

    # Permanent / billing / quota / auth / invalid-model / empty -> False
    for msg in (
        None,
        "",
        "   ",
        "429 AI credits balance is too low",
        "Error: AI credits exhausted",
        "Your credits balance has reached zero",
        "RESOURCE_EXHAUSTED: rate limit exceeded",
        "HTTP 429 Too Many Requests",
        "code 429: too many requests",
        "HTTP 429: service temporarily unavailable due to quota",
        "Invalid model: gemini-99",
        "INVALID_ARGUMENT: bad schema",
        "code 400 bad request",
        "code 401 unauthorized",
        "code 403 permission denied",
        "Quota limit exceeded for project",
        "FAILED_MODEL",
        "SyntaxError at line 5030",
    ):
        assert bekci.is_transient_503_error(msg) is False, f"Expected False for: {msg}"

    # get_503_retry_config defaults, clamping, meta override, and env parsing
    monkeypatch.delenv("AJAN_503_DENEME", raising=False)
    monkeypatch.delenv("AJAN_503_BEKLEME", raising=False)
    assert bekci.get_503_retry_config({}) == (2, [3.0, 8.0, 15.0, 20.0, 30.0])

    monkeypatch.setenv("AJAN_503_DENEME", "9")
    monkeypatch.setenv("AJAN_503_BEKLEME", "0.01, 0.02")
    assert bekci.get_503_retry_config({}) == (5, [0.01, 0.02])

    # meta["yeniden_dene"] overrides env (including explicit 0 to disable)
    assert bekci.get_503_retry_config({"yeniden_dene": 0}) == (0, [0.01, 0.02])
    assert bekci.get_503_retry_config({"yeniden_dene": 3}) == (3, [0.01, 0.02])
    assert bekci.get_503_retry_config({"yeniden_dene": 99}) == (5, [0.01, 0.02])

    # Invalid env falls back gracefully
    monkeypatch.setenv("AJAN_503_DENEME", "abc")
    monkeypatch.setenv("AJAN_503_BEKLEME", "-1,0.5")
    assert bekci.get_503_retry_config({}) == (2, [3.0, 8.0, 15.0, 20.0, 30.0])


def test_count_internal_503_deduplicates_step_deltas_and_rapor(
    tmp_path: Path,
) -> None:
    olaylar = tmp_path / "olaylar.jsonl"
    events = [
        {"event": "init", "conversation_id": "c1"},
        # 3 token deltas for step 2 with same 503 system_message -> counts as 1
        {
            "event": "step_update",
            "step_update": {
                "step_index": 2,
                "system_message": "Subagent hit HTTP 503 UNAVAILABLE, retrying",
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "step_index": 2,
                "system_message": "Subagent hit HTTP 503 UNAVAILABLE, retrying",
            },
        },
        {
            "event": "step_update",
            "step_update": {
                "step_index": 2,
                "error": "503 Service Unavailable",
            },
        },
        # Distinct step 5 with 503 -> counts as 2nd event
        {
            "event": "step_update",
            "step_update": {
                "step_index": 5,
                "error": "HTTP 503 UNAVAILABLE",
            },
        },
        # Top-level result error is NOT counted as internal 503
        {
            "event": "result",
            "result": {"status": "ERROR", "error": "503 UNAVAILABLE"},
        },
    ]
    olaylar.write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
    )

    rapor_dict = {
        "ozet": "Done after transient outage",
        "calistirilan_testler": ["pytest: recovered from HTTP 503"],
        "acik_konular": [],
    }
    assert (
        bekci._count_internal_503(
            str(olaylar), json.dumps(rapor_dict), rapor_dict
        )
        == 2
    )

    # Without olaylar, rapor mention is NOT double-counted with final_response JSON
    assert (
        bekci._count_internal_503("", json.dumps(rapor_dict), rapor_dict) == 1
    )

    # Free-form response without rapor mentions still detects internal 503
    assert (
        bekci._count_internal_503(
            "", "Completed. Subagent recovered from 503 UNAVAILABLE once.", None
        )
        == 1
    )

    # Normal text mentioning "capacity" or 429 credits does NOT false-positive
    assert (
        bekci._count_internal_503(
            "",
            "Increased queue capacity to 100.\n429 AI credits balance is too low.",
            {"calistirilan_testler": ["pytest ok"], "acik_konular": []},
        )
        == 0
    )


# ---------------------------------------------------------------------------
# 4. End-to-end bekci.run_bekci 503 auto-retry, 429 no-retry, and cancellation
# ---------------------------------------------------------------------------
def test_run_bekci_retries_503_twice_then_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_root = tmp_path / "state"
    task_dir = state_root / "retry_ok"
    task_dir.mkdir(parents=True)
    counter_file = tmp_path / "attempts.log"

    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_503.py",
        f"""
        import json, sys

        argv = sys.argv[1:]
        if argv and argv[0] == "models":
            print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
            sys.exit(0)

        log_path = {str(counter_file)!r}
        try:
            with open(log_path, "r", encoding="utf-8") as f:
                lines = [ln for ln in f.read().splitlines() if ln.strip()]
        except FileNotFoundError:
            lines = []
        attempt_no = len(lines) + 1
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({{"attempt": attempt_no, "argv": argv}}) + "\\n")

        if attempt_no == 1:
            print(json.dumps({{
                "event": "init",
                "conversation_id": "conv-aborted-1",
                "init": {{"model": "gemini-4-neon-xhigh"}},
            }}), flush=True)
            print(json.dumps({{
                "event": "result",
                "result": {{
                    "status": "ERROR",
                    "error": "HTTP 503 UNAVAILABLE: model overloaded",
                    "response": "",
                }},
            }}), flush=True)
            sys.exit(1)

        if attempt_no == 2:
            sys.stderr.write("ERROR: 503 UNAVAILABLE: Service temporarily unavailable\\n")
            sys.stderr.flush()
            sys.exit(1)

        rapor = {{
            "ozet": "Succeeded on 3rd attempt",
            "degisen_dosyalar": [],
            "calistirilan_testler": ["pytest ok"],
            "acik_konular": [],
            "basarili": True,
        }}
        print(json.dumps({{
            "event": "init",
            "conversation_id": "conv-success-3",
            "init": {{"model": "gemini-4-neon-xhigh"}},
        }}), flush=True)
        print(json.dumps({{
            "event": "result",
            "result": {{
                "conversation_id": "conv-success-3",
                "status": "SUCCESS",
                "response": json.dumps(rapor),
                "structured_output": rapor,
                "duration_seconds": 0.15,
            }},
        }}), flush=True)
        """,
    )

    ortam.save_meta(
        str(task_dir),
        {
            "etiket": "retry_ok",
            "durum": "calisiyor",
            "tur": 1,
            "turler": [],
            "yaz": [],
            "oku": [],
            "model": "neon",
            "serbest_cikti": False,
        },
    )

    monkeypatch.setenv("AJAN_DIZIN", str(state_root))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_503_DENEME", "2")
    monkeypatch.setenv("AJAN_503_BEKLEME", "0.01,0.02")
    monkeypatch.setenv("AJAN_DIL", "en")

    bekci.run_bekci("retry_ok")

    attempts = [
        json.loads(ln)
        for ln in counter_file.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    assert len(attempts) == 3
    # Round 1 fresh retries must NOT pass --conversation from an aborted attempt
    for rec in attempts:
        assert "--conversation" not in rec["argv"]

    meta = ortam.load_meta(str(task_dir))
    assert meta is not None
    assert meta["durum"] == "bitti"
    assert meta["cozulmus_model"] == "gemini-4-neon-xhigh"
    assert meta["conversation_id"] == "conv-success-3"
    assert meta["yeniden_deneme"]["baton_deneme"] == 2
    assert meta["yeniden_deneme"]["ic_503_sayisi"] == 0
    assert meta["yeniden_deneme"]["toplam"] == 2
    assert len(meta["yeniden_deneme"]["nedenler"]) == 2

    rapor_data = json.loads(
        (task_dir / "rapor.json").read_text(encoding="utf-8")
    )
    assert rapor_data["basarili"] is True
    assert rapor_data["yeniden_deneme"]["baton_deneme"] == 2
    assert rapor_data["yeniden_deneme"]["toplam"] == 2


def test_run_bekci_does_not_retry_429_ai_credits_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_root = tmp_path / "state"
    task_dir = state_root / "no_retry_429"
    task_dir.mkdir(parents=True)
    counter_file = tmp_path / "attempts_429.txt"

    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_429.py",
        f"""
        import json, sys

        argv = sys.argv[1:]
        if argv and argv[0] == "models":
            print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
            sys.exit(0)

        with open({str(counter_file)!r}, "a", encoding="utf-8") as f:
            f.write("1\\n")

        sys.stderr.write("ERROR: 429 AI credits balance is too low\\n")
        sys.stderr.flush()
        print(json.dumps({{
            "event": "result",
            "result": {{
                "status": "ERROR",
                "error": "429 AI credits balance is too low",
                "response": "",
            }},
        }}), flush=True)
        sys.exit(1)
        """,
    )

    ortam.save_meta(
        str(task_dir),
        {
            "etiket": "no_retry_429",
            "durum": "calisiyor",
            "tur": 1,
            "turler": [],
            "yaz": [],
            "oku": [],
            "model": "neon",
            "serbest_cikti": True,
        },
    )

    monkeypatch.setenv("AJAN_DIZIN", str(state_root))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_503_DENEME", "3")
    monkeypatch.setenv("AJAN_503_BEKLEME", "0.01,0.01,0.01")

    bekci.run_bekci("no_retry_429")

    # Failed on 1st try without retrying
    calls = [
        ln
        for ln in counter_file.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    assert len(calls) == 1

    meta = ortam.load_meta(str(task_dir))
    assert meta is not None
    assert meta["durum"] == "hata"
    assert "429" in str(meta.get("hata") or "")
    assert meta["cozulmus_model"] == "gemini-4-neon-xhigh"
    assert meta["yeniden_deneme"] == {
        "baton_deneme": 0,
        "ic_503_sayisi": 0,
        "toplam": 0,
        "nedenler": [],
    }

    rapor_data = json.loads(
        (task_dir / "rapor.json").read_text(encoding="utf-8")
    )
    assert "yeniden_deneme" not in rapor_data


def test_run_bekci_cancel_during_503_backoff_is_instant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_root = tmp_path / "state"
    task_dir = state_root / "cancel_backoff"
    task_dir.mkdir(parents=True)
    counter_file = tmp_path / "attempts_cancel.txt"

    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_cancel.py",
        f"""
        import sys
        argv = sys.argv[1:]
        if argv and argv[0] == "models":
            print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
            sys.exit(0)
        with open({str(counter_file)!r}, "a", encoding="utf-8") as f:
            f.write("1\\n")
        sys.stderr.write("ERROR: 503 UNAVAILABLE\\n")
        sys.stderr.flush()
        sys.exit(1)
        """,
    )

    ortam.save_meta(
        str(task_dir),
        {
            "etiket": "cancel_backoff",
            "durum": "calisiyor",
            "tur": 1,
            "turler": [],
            "yaz": [],
            "oku": [],
            "model": "neon",
            "serbest_cikti": True,
        },
    )

    monkeypatch.setenv("AJAN_DIZIN", str(state_root))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_503_DENEME", "2")
    monkeypatch.setenv("AJAN_503_BEKLEME", "5.0,5.0")

    def _cancel_soon() -> None:
        deadline = time.time() + 2.0
        while time.time() < deadline:
            cur = ortam.load_meta(str(task_dir))
            if cur and "503" in str(cur.get("son_adim") or ""):
                ortam.update_meta(
                    str(task_dir),
                    lambda m: m.__setitem__("durum", "iptal"),
                    preserve_cancelled=False,
                )
                return
            time.sleep(0.02)

    t = threading.Thread(target=_cancel_soon, daemon=True)
    t.start()
    t0 = time.monotonic()
    bekci.run_bekci("cancel_backoff")
    elapsed = time.monotonic() - t0
    t.join(timeout=1.0)

    assert elapsed < 2.0
    calls = [
        ln
        for ln in counter_file.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    assert len(calls) == 1
    meta = ortam.load_meta(str(task_dir))
    assert meta is not None
    assert meta["durum"] == "iptal"


def test_run_bekci_records_internal_503_recovery_in_meta_and_rapor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_root = tmp_path / "state"
    task_dir = state_root / "internal_503"
    task_dir.mkdir(parents=True)

    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_internal.py",
        """
        import json, sys
        argv = sys.argv[1:]
        if argv and argv[0] == "models":
            print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
            sys.exit(0)
        print(json.dumps({
            "event": "init",
            "conversation_id": "conv-int-1",
            "init": {"model": "gemini-4-neon-xhigh"},
        }), flush=True)
        for _ in range(3):
            print(json.dumps({
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "system_message": "Subagent hit 503 UNAVAILABLE and retried",
                },
            }), flush=True)
        rapor = {
            "ozet": "Completed after subagent retry",
            "degisen_dosyalar": [],
            "calistirilan_testler": ["pytest ok"],
            "acik_konular": ["Subagent recovered from HTTP 503 UNAVAILABLE"],
            "basarili": True,
        }
        print(json.dumps({
            "event": "result",
            "result": {
                "conversation_id": "conv-int-1",
                "status": "SUCCESS",
                "response": json.dumps(rapor),
                "structured_output": rapor,
                "duration_seconds": 0.2,
            },
        }), flush=True)
        """,
    )

    ortam.save_meta(
        str(task_dir),
        {
            "etiket": "internal_503",
            "durum": "calisiyor",
            "tur": 1,
            "turler": [],
            "yaz": [],
            "oku": [],
            "model": "auto",
            "serbest_cikti": False,
        },
    )

    monkeypatch.setenv("AJAN_DIZIN", str(state_root))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_503_DENEME", "2")
    monkeypatch.setenv("AJAN_503_BEKLEME", "0.01")

    bekci.run_bekci("internal_503")

    meta = ortam.load_meta(str(task_dir))
    assert meta is not None
    assert meta["durum"] == "bitti"
    assert meta["cozulmus_model"] == "gemini-4-neon-xhigh"
    assert meta["yeniden_deneme"] == {
        "baton_deneme": 0,
        "ic_503_sayisi": 1,
        "toplam": 1,
        "nedenler": [],
    }
    rapor_data = json.loads(
        (task_dir / "rapor.json").read_text(encoding="utf-8")
    )
    assert rapor_data["yeniden_deneme"]["ic_503_sayisi"] == 1
    assert rapor_data["yeniden_deneme"]["toplam"] == 1
