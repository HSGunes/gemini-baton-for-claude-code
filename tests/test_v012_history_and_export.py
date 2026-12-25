"""Tests for v0.12.0 filterable task history (baton gecmis) and telemetry export (baton disari-aktar)."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import re
from typing import Any

import pytest

from baton import gecmis


def _write_task(
    state_root: Path,
    etiket: str,
    meta: dict[str, Any],
    *,
    rapor: dict[str, Any] | None = None,
    gemini_md: str | None = None,
    takip_md: str | None = None,
    hata_log: str | None = None,
) -> Path:
    tdir = state_root / etiket
    tdir.mkdir(parents=True, exist_ok=True)
    full_meta = {"etiket": etiket, **meta}
    (tdir / "meta.json").write_text(
        json.dumps(full_meta, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    if rapor is not None:
        (tdir / "rapor.json").write_text(
            json.dumps(rapor, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    if gemini_md is not None:
        (tdir / "GEMINI.md").write_text(gemini_md, encoding="utf-8")
    if takip_md is not None:
        (tdir / "takip_gecmisi.md").write_text(takip_md, encoding="utf-8")
    if hata_log is not None:
        (tdir / "hata.log").write_text(hata_log, encoding="utf-8")
    return tdir


def _seed_realistic_tasks(state_root: Path) -> dict[str, str]:
    """Seed coding, read-only, multi-turn, failed, archived, and devredildi tasks."""
    now = datetime.now().replace(microsecond=0)
    ts_map = {
        "coding": (now - timedelta(hours=2)).isoformat(),
        "readonly": (now - timedelta(days=2)).isoformat(),
        "multiturn": (now - timedelta(days=5)).isoformat(),
        "failed": (now - timedelta(days=10)).isoformat(),
        "softfail": (now - timedelta(days=12)).isoformat(),
        "archived_recent": (now - timedelta(days=3)).isoformat(),
        "old_archived": (now - timedelta(days=60)).isoformat(),
        "handoff_stub": (now - timedelta(days=1)).isoformat(),
    }

    # 1. Coding task (newest, write mode, worktree, bridge, cache + thinking tokens)
    _write_task(
        state_root,
        "feat_oauth_pkce",
        {
            "durum": "bitti",
            "baslangic_zamani": ts_map["coding"],
            "yaz": ["/srv/repo/auth"],
            "oku": [],
            "model": "gemini-4-hydrogen-xhigh",
            "tur": 1,
            "sure_s": 42.5,
            "yazilan_dosyalar": ["/srv/repo/auth/pkce.py", "/srv/repo/auth/tokens.py"],
            "token_toplami": {
                "input_tokens": 1000,
                "output_tokens": 400,
                "cache_read_tokens": 9000,
                "thinking_tokens": 600,
                "total_tokens": 11000,
            },
            "sandbox": False,
            "worktree_path": "/tmp/wt/feat_oauth_pkce",
            "worktree_branch": "baton/feat_oauth_pkce",
            "kopru": True,
        },
        rapor={
            "basarili": True,
            "ozet": "Implemented OAuth2 PKCE | added unit tests, verified edge cases cleanly.",
            "degisen_dosyalar": [
                "/srv/repo/auth/pkce.py",  # duplicate with yazilan_dosyalar
                "/srv/repo/tests/test_pkce.py",  # new unique file
            ],
        },
        gemini_md="# Task\nImplement PKCE S256 verifier for login endpoint.\n",
    )

    # 2. Read-only task (sandbox=True, model=None -> auto, no cache tokens)
    _write_task(
        state_root,
        "audit_readonly",
        {
            "durum": "bitti",
            "baslangic_zamani": ts_map["readonly"],
            "yaz": [],
            "oku": ["/srv/repo/docs"],
            "model": None,
            "tur": 1,
            "sure_s": 11.2,
            "yazilan_dosyalar": [],
            "token_toplami": {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
            },
            "sandbox": True,
            "kopru": False,
        },
        rapor={
            "basarili": True,
            "ozet": "Reviewed architecture notes and listed migration risks.",
            "degisen_dosyalar": [],
        },
        gemini_md="# Read-only audit\nCheck SQLite WAL lock contention in bridge.\n",
    )

    # 3. Multi-turn task (tur=3, turler + takip_gecmisi.md, toplam_sure_s > sure_s)
    _write_task(
        state_root,
        "refactor_scheduler",
        {
            "durum": "bitti",
            "baslangic_zamani": ts_map["multiturn"],
            "yaz": ["/srv/repo/scheduler"],
            "model": "gemini-4-neon-high",
            "tur": 3,
            "sure_s": 18.0,
            "toplam_sure_s": 95.4,
            "yazilan_dosyalar": ["src/queue.py", "src/worker.py"],
            "turler": [
                {"tur": 1, "yazilan_dosyalar": ["src/queue.py", "src/retry.py"]},
                {"tur": 2, "yazilan_dosyalar": ["src/backoff.py", "src/worker.py"]},
            ],
            "token_toplami": {
                "input_tokens": 2500,
                "output_tokens": 1500,
                "cache_read_tokens": 7500,
                "thinking_tokens": 1200,
                "total_tokens": 12700,
            },
            "sandbox": False,
            "worktree_path": None,
            "kopru": True,
        },
        rapor={
            "basarili": True,
            "ozet": "Refactored scheduler retry loop with exponential jitter across 3 rounds.",
            "degisen_dosyalar": ["src/queue.py", "src/tests_sched.py"],
        },
        gemini_md="# Task\nRefactor job scheduler.\n",
        takip_md="## Round 2\nFix flaky exponential_jitter_ceiling assertion.\n\n## Round 3\nPolish docstrings.\n",
    )

    # 4. Failed task (durum=hata, no rapor.json -> ozet falls back to meta["hata"])
    _write_task(
        state_root,
        "broken_quota_run",
        {
            "durum": "hata",
            "baslangic_zamani": ts_map["failed"],
            "yaz": ["/srv/repo/payments"],
            "model": "gemini-4-hydrogen-low",
            "tur": 2,
            "sure_s": 24.0,
            "toplam_sure_s": 51.0,
            "yazilan_dosyalar": ["src/pay.py"],
            "token_toplami": {
                "input_tokens": 400,
                "output_tokens": 100,
                "cache_read_tokens": 100,
                "thinking_tokens": 50,
                "total_tokens": 650,
            },
            "sandbox": False,
            "kopru": True,
            "hata": "HTTP 429 rate limit exceeded while calling /srv/repo/payments/stripe.py",
        },
        gemini_md="# Task\nIntegrate Stripe webhooks.\n",
    )

    # 5. Completed with rapor.basarili=False (classified via classify_task_error)
    _write_task(
        state_root,
        "soft_timeout_fail",
        {
            "durum": "bitti",
            "baslangic_zamani": ts_map["softfail"],
            "yaz": [],
            "oku": ["/srv/repo/e2e"],
            "model": "gemini-4-carbon-medium",
            "tur": 1,
            "sure_s": 120.0,
            "yazilan_dosyalar": [],
            "token_toplami": {
                "input_tokens": 500,
                "output_tokens": 200,
                "cache_read_tokens": 0,
                "thinking_tokens": 0,
                "total_tokens": 700,
            },
            "sandbox": True,
            "kopru": False,
        },
        rapor={
            "basarili": False,
            "ozet": "E2E suite hit idle timeout before finishing browser checks.",
            "degisen_dosyalar": [],
        },
    )

    # 6. Recent archived task
    _write_task(
        state_root,
        "feat_oauth_pkce.20261222-101500",
        {
            "durum": "bitti",
            "baslangic_zamani": ts_map["archived_recent"],
            "yaz": ["/srv/repo/auth"],
            "model": "gemini-4-hydrogen-xhigh",
            "tur": 1,
            "sure_s": 15.0,
            "yazilan_dosyalar": ["src/old_attempt.py"],
            "token_toplami": {"input_tokens": 200, "output_tokens": 100, "total_tokens": 300},
            "sandbox": False,
            "kopru": False,
        },
        rapor={"basarili": True, "ozet": "Initial prototype attempt.", "degisen_dosyalar": []},
    )

    # 7. Old archived task (> 30 days)
    _write_task(
        state_root,
        "old.20261201-010101",
        {
            "durum": "bitti",
            "baslangic_zamani": ts_map["old_archived"],
            "yaz": [],
            "oku": ["/srv/legacy"],
            "model": "gemini-3-flash",
            "tur": 1,
            "sure_s": 5.5,
            "yazilan_dosyalar": [],
            "token_toplami": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
            "sandbox": True,
            "kopru": False,
        },
        rapor={"basarili": True, "ozet": "Ancient archived review.", "degisen_dosyalar": []},
    )

    # 8. Handoff stub (durum == "devredildi")
    _write_task(
        state_root,
        "migrated_stub",
        {
            "durum": "devredildi",
            "baslangic_zamani": ts_map["handoff_stub"],
            "yaz": ["/srv/repo/auth"],
            "model": "gemini-4-hydrogen-xhigh",
            "tur": 1,
            "sure_s": 3.0,
            "yazilan_dosyalar": [],
            "token_toplami": {"total_tokens": 0},
        },
    )

    # Non-task directory and stray file should be ignored cleanly
    (state_root / "not_a_task").mkdir()
    (state_root / "stray.txt").write_text("ignore me", encoding="utf-8")

    return ts_map


def test_collect_history_normalization_and_defaults(tmp_path: Path) -> None:
    _seed_realistic_tasks(tmp_path)

    records = gecmis.collect_history(str(tmp_path))
    tags = [r["etiket"] for r in records]
    # Default: newest-first, skips archives and devredildi stubs, gun=30
    assert tags == [
        "feat_oauth_pkce",
        "audit_readonly",
        "refactor_scheduler",
        "broken_quota_run",
        "soft_timeout_fail",
    ]

    by_tag = {r["etiket"]: r for r in records}

    coding = by_tag["feat_oauth_pkce"]
    assert coding["arsiv"] is False
    assert coding["mod"] == "yaz"
    assert coding["model"] == "gemini-4-hydrogen-xhigh"
    assert coding["durum"] == "bitti"
    assert coding["basarili"] is True
    assert coding["tur"] == 1
    assert coding["sure_s"] == 42.5
    # Unique across yazilan_dosyalar (2) + rapor.degisen_dosyalar (1 dup, 1 new) = 3
    assert coding["dosya_sayisi"] == 3
    assert coding["toplam_token"] == 11000
    assert coding["cache_read_token"] == 9000
    assert coding["thinking_token"] == 600
    assert coding["cache_isabet_orani"] == 90.0
    assert coding["sandbox"] is False
    assert coding["worktree"] is True
    assert coding["kopru"] is True
    assert coding["hata_kategorisi"] is None
    assert "OAuth2 PKCE" in coding["ozet"]

    ro = by_tag["audit_readonly"]
    assert ro["mod"] == "oku"
    assert ro["model"] == "auto"
    assert ro["sandbox"] is True
    assert ro["worktree"] is False
    assert ro["kopru"] is False
    assert ro["cache_isabet_orani"] is None
    assert ro["dosya_sayisi"] == 0

    mt = by_tag["refactor_scheduler"]
    assert mt["tur"] == 3
    assert mt["sure_s"] == 95.4  # prefers toplam_sure_s over sure_s
    # Unique files across meta.yazilan_dosyalar (queue, worker), turler (queue, retry, backoff, worker),
    # and rapor.degisen_dosyalar (queue, tests_sched) => 5 unique files
    assert mt["dosya_sayisi"] == 5
    assert mt["cache_isabet_orani"] == 75.0

    failed = by_tag["broken_quota_run"]
    assert failed["durum"] == "hata"
    assert failed["basarili"] is None
    assert failed["hata_kategorisi"] == "model_kota"
    assert "429 rate limit" in failed["ozet"]

    soft = by_tag["soft_timeout_fail"]
    assert soft["durum"] == "bitti"
    assert soft["basarili"] is False
    assert soft["hata_kategorisi"] == "zaman_asimi"
    assert soft["cache_isabet_orani"] == 0.0


def test_collect_history_filters_all_combinations(tmp_path: Path) -> None:
    _seed_realistic_tasks(tmp_path)

    # gun filter: last 4 days keeps coding (2h) & readonly (2d)
    recent = gecmis.collect_history(str(tmp_path), gun=4)
    assert [r["etiket"] for r in recent] == ["feat_oauth_pkce", "audit_readonly"]

    # tumu=True with gun=30 includes recent archive but excludes 60d-old archive
    with_arch_30 = gecmis.collect_history(str(tmp_path), gun=30, tumu=True)
    tags_30 = [r["etiket"] for r in with_arch_30]
    assert "feat_oauth_pkce.20261222-101500" in tags_30
    assert "old.20261201-010101" not in tags_30
    assert "migrated_stub" not in tags_30

    # tumu=True with gun=0 includes all time including 60d-old archive
    all_time = gecmis.collect_history(str(tmp_path), gun=0, tumu=True)
    by_tag_all = {r["etiket"]: r for r in all_time}
    assert "old.20261201-010101" in by_tag_all
    assert by_tag_all["old.20261201-010101"]["arsiv"] is True
    assert "migrated_stub" not in by_tag_all

    # durum exact match (case-insensitive)
    hata_only = gecmis.collect_history(str(tmp_path), durum="HATA")
    assert [r["etiket"] for r in hata_only] == ["broken_quota_run"]

    # durum="devredildi" explicitly surfaces handoff stubs
    stubs = gecmis.collect_history(str(tmp_path), durum="devredildi")
    assert [r["etiket"] for r in stubs] == ["migrated_stub"]
    assert stubs[0]["hata_kategorisi"] is None

    # model case-insensitive substring
    hydro = gecmis.collect_history(str(tmp_path), model="HYDROGEN")
    assert [r["etiket"] for r in hydro] == ["feat_oauth_pkce", "broken_quota_run"]
    auto_only = gecmis.collect_history(str(tmp_path), model="auto")
    assert [r["etiket"] for r in auto_only] == ["audit_readonly"]

    # cok_turlu=True keeps only tur > 1
    multi = gecmis.collect_history(str(tmp_path), cok_turlu=True)
    assert [r["etiket"] for r in multi] == ["refactor_scheduler", "broken_quota_run"]

    # ara matching GEMINI.md, takip_gecmisi.md, etiket, ozet, meta["hata"]
    assert [r["etiket"] for r in gecmis.collect_history(str(tmp_path), ara="S256 verifier")] == [
        "feat_oauth_pkce"
    ]
    assert [r["etiket"] for r in gecmis.collect_history(str(tmp_path), ara="WAL LOCK CONTENTION")] == [
        "audit_readonly"
    ]
    assert [
        r["etiket"]
        for r in gecmis.collect_history(str(tmp_path), ara="EXPONENTIAL_JITTER_CEILING")
    ] == ["refactor_scheduler"]
    assert [r["etiket"] for r in gecmis.collect_history(str(tmp_path), ara="stripe.py")] == [
        "broken_quota_run"
    ]

    # son limit
    top2 = gecmis.collect_history(str(tmp_path), son=2)
    assert [r["etiket"] for r in top2] == ["feat_oauth_pkce", "audit_readonly"]

    # Non-existent directory returns empty list
    assert gecmis.collect_history(str(tmp_path / "does_not_exist")) == []


def test_collect_history_bounded_search_and_long_ozet(tmp_path: Path) -> None:
    now_iso = datetime.now().replace(microsecond=0).isoformat()
    long_ozet = "A" * 240
    tdir = _write_task(
        tmp_path,
        "bounded_task",
        {
            "durum": "bitti",
            "baslangic_zamani": now_iso,
            "yaz": [],
            "model": "auto",
            "tur": 2,
            "sure_s": 5.0,
        },
        rapor={"basarili": True, "ozet": long_ozet, "degisen_dosyalar": []},
    )
    # Write binary invalid UTF-8 + >16 KiB GEMINI.md and >8 KiB takip_gecmisi.md
    (tdir / "GEMINI.md").write_bytes(
        b"EARLY_GEMINI_NEEDLE\xff\xfe" + (b"x" * (17 * 1024)) + b"BEYOND_16K_NEEDLE"
    )
    (tdir / "takip_gecmisi.md").write_bytes(
        b"EARLY_TAKIP_NEEDLE\xff" + (b"y" * (9 * 1024)) + b"BEYOND_8K_NEEDLE"
    )

    recs = gecmis.collect_history(str(tmp_path))
    assert len(recs) == 1
    assert len(recs[0]["ozet"]) == 160

    assert len(gecmis.collect_history(str(tmp_path), ara="early_gemini_needle")) == 1
    assert len(gecmis.collect_history(str(tmp_path), ara="beyond_16k_needle")) == 0
    assert len(gecmis.collect_history(str(tmp_path), ara="early_takip_needle")) == 1
    assert len(gecmis.collect_history(str(tmp_path), ara="beyond_8k_needle")) == 0


def test_render_history_table_tr_and_en(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_realistic_tasks(tmp_path)
    records = gecmis.collect_history(str(tmp_path))

    # TR headers
    monkeypatch.setenv("AJAN_DIL", "tr")
    table_tr = gecmis.render_history_table(records)
    lines_tr = table_tr.splitlines()
    assert "ETİKET" in lines_tr[0]
    assert "TARİH" in lines_tr[0]
    assert "MOD" in lines_tr[0]
    assert "DURUM" in lines_tr[0]
    assert "ÖZET" in lines_tr[0]
    assert set(lines_tr[1].replace(" ", "")) == {"-"}
    assert "feat_oauth_pkce" in table_tr
    assert "11000" in table_tr
    assert "42.5s" in table_tr
    # Truncated summary indicator for >48 char summary
    assert "..." in table_tr
    assert "Geçmişte eşleşen görev bulunamadı." in gecmis.render_history_table([])

    # EN headers
    monkeypatch.setenv("AJAN_DIL", "en")
    table_en = gecmis.render_history_table(records)
    lines_en = table_en.splitlines()
    assert "TAG" in lines_en[0]
    assert "DATE" in lines_en[0]
    assert "MODE" in lines_en[0]
    assert "STATUS" in lines_en[0]
    assert "ROUNDS" in lines_en[0]
    assert "SUMMARY" in lines_en[0]
    assert "No matching tasks found in history." in gecmis.render_history_table([])


def test_export_telemetry_json_csv_md_and_invalid_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_realistic_tasks(tmp_path)

    with pytest.raises(ValueError):
        gecmis.export_telemetry(str(tmp_path), fmt="xml")

    # JSON export
    raw_json = gecmis.export_telemetry(str(tmp_path), fmt="json", gun=30, tumu=False)
    payload = json.loads(raw_json)
    assert payload["anonymized"] is False
    assert payload["window_days"] == 30
    assert payload["total"] == 5
    assert len(payload["tasks"]) == 5
    assert payload["summary"]["completed"] == 5
    assert payload["summary"]["successful"] == 3
    assert payload["summary"]["failed"] == 2
    assert payload["summary"]["success_rate"] == 60.0
    assert payload["summary"]["first_round_success"] == 2
    assert payload["summary"]["multi_turn_count"] == 2
    assert payload["summary"]["total_files"] == 9  # 3 + 0 + 5 + 1 + 0
    assert payload["summary"]["total_tokens"] == 25050  # 11000 + 0 + 12700 + 650 + 700
    assert payload["summary"]["error_categories"] == {
        "model_kota": 1,
        "zaman_asimi": 1,
    }

    # CSV export (RFC-4180 parseable, preserves commas inside summary)
    raw_csv = gecmis.export_telemetry(str(tmp_path), fmt="csv", gun=30, tumu=False)
    assert "\r\n" not in raw_csv
    reader = csv.DictReader(io.StringIO(raw_csv))
    csv_rows = list(reader)
    assert len(csv_rows) == 5
    assert "ozet" in (reader.fieldnames or [])
    coding_row = next(r for r in csv_rows if r["etiket"] == "feat_oauth_pkce")
    assert coding_row["dosya_sayisi"] == "3"
    assert coding_row["toplam_token"] == "11000"
    assert "Implemented OAuth2 PKCE | added unit tests, verified" in coding_row["ozet"]

    # Markdown export (EN and TR, escapes pipe in summary)
    monkeypatch.setenv("AJAN_DIL", "en")
    raw_md_en = gecmis.export_telemetry(str(tmp_path), fmt="md", gun=30, tumu=False)
    assert "# Baton Telemetry Report" in raw_md_en
    assert "**Tasks:**" in raw_md_en
    assert "| TAG | DATE | MODE |" in raw_md_en
    assert "feat_oauth_pkce" in raw_md_en
    # Pipe inside feat_oauth_pkce summary must be escaped
    assert "\\|" in raw_md_en

    monkeypatch.setenv("AJAN_DIL", "tr")
    raw_md_tr = gecmis.export_telemetry(str(tmp_path), fmt="md", gun=0, tumu=True)
    assert "# Baton Telemetri Raporu" in raw_md_tr
    assert "**Pencere:** tümü" in raw_md_tr
    assert "old.20261201-010101" in raw_md_tr


def test_export_telemetry_anonymization_proves_zero_leakage(tmp_path: Path) -> None:
    """Strict privacy check: NO secret tag, path, prompt, summary, raw error, or exact time leaks."""
    t1 = datetime(2026, 12, 10, 9, 14, 37)
    t2 = datetime(2026, 12, 15, 14, 27, 53)
    t3 = datetime(2026, 12, 20, 21, 43, 19)

    secret_canaries = [
        "secret_omega_billing",
        "secret_zebra_audit",
        "secret_phoenix_crash",
        "/home/alice/corp-secret-repo",
        "TOP_SECRET_PROMPT_CANARY_991",
        "FOLLOWUP_SECRET_CANARY_882",
        "SUMMARY_LEAK_CANARY_773",
        "CorpSecretApp",
        "RAW_ERROR_CANARY_664",
        "stripe_live_key_leak",
        "09:14",
        "14:27",
        "21:43",
        str(tmp_path),
    ]

    _write_task(
        tmp_path,
        "secret_omega_billing",
        {
            "durum": "bitti",
            "baslangic_zamani": t1.isoformat(),
            "yaz": ["/home/alice/corp-secret-repo/billing"],
            "model": "gemini-4-hydrogen-xhigh",
            "tur": 3,
            "sure_s": 12.0,
            "toplam_sure_s": 88.5,
            "yazilan_dosyalar": [
                "/home/alice/corp-secret-repo/billing/a.py",
                "/home/alice/corp-secret-repo/billing/b.py",
            ],
            "turler": [
                {"tur": 1, "yazilan_dosyalar": ["/home/alice/corp-secret-repo/billing/c.py"]}
            ],
            "token_toplami": {
                "input_tokens": 1000,
                "output_tokens": 500,
                "cache_read_tokens": 4000,
                "thinking_tokens": 300,
                "total_tokens": 5800,
            },
            "sandbox": False,
            "worktree_path": "/home/alice/corp-secret-repo/.wt/billing",
            "kopru": True,
        },
        rapor={
            "basarili": True,
            "ozet": "SUMMARY_LEAK_CANARY_773 for CorpSecretApp billing engine.",
            "degisen_dosyalar": ["/home/alice/corp-secret-repo/billing/d.py"],
        },
        gemini_md="TOP_SECRET_PROMPT_CANARY_991 do not leak\n",
        takip_md="## Round 2\nFOLLOWUP_SECRET_CANARY_882\n",
    )

    _write_task(
        tmp_path,
        "secret_zebra_audit.20261215-142753",
        {
            "durum": "bitti",
            "baslangic_zamani": t2.isoformat(),
            "yaz": [],
            "oku": ["/home/alice/corp-secret-repo/docs"],
            "model": "auto",
            "tur": 1,
            "sure_s": 7.5,
            "yazilan_dosyalar": [],
            "token_toplami": {"input_tokens": 200, "output_tokens": 100, "total_tokens": 300},
            "sandbox": True,
            "kopru": False,
        },
        rapor={"basarili": True, "ozet": "Reviewed CorpSecretApp secrets.", "degisen_dosyalar": []},
    )

    _write_task(
        tmp_path,
        "secret_phoenix_crash",
        {
            "durum": "hata",
            "baslangic_zamani": t3.isoformat(),
            "yaz": ["/home/alice/corp-secret-repo/pay"],
            "model": "gemini-4-neon-high",
            "tur": 2,
            "sure_s": 33.0,
            "yazilan_dosyalar": ["/home/alice/corp-secret-repo/pay/x.py"],
            "token_toplami": {
                "input_tokens": 300,
                "output_tokens": 50,
                "cache_read_tokens": 700,
                "thinking_tokens": 100,
                "total_tokens": 1150,
            },
            "sandbox": False,
            "kopru": True,
            "hata": "RAW_ERROR_CANARY_664 stripe_live_key_leak HTTP 429 rate limit exceeded",
        },
    )

    # Verify across ALL 3 formats
    for fmt in ("json", "csv", "md"):
        out = gecmis.export_telemetry(
            str(tmp_path), fmt=fmt, gun=0, tumu=True, anonim=True
        )
        for canary in secret_canaries:
            assert canary not in out, f"Leaked {canary!r} in anonymized {fmt} output!"

    # Detailed JSON structure & preserved numerical/categorical telemetry
    data = json.loads(
        gecmis.export_telemetry(str(tmp_path), fmt="json", gun=0, tumu=True, anonim=True)
    )
    assert data["anonymized"] is True
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["generated_at"])
    tasks = data["tasks"]
    assert [t["etiket"] for t in tasks] == ["task-001", "task-002", "task-003"]
    assert [t["baslangic"] for t in tasks] == ["2026-12-10", "2026-12-15", "2026-12-20"]

    for t in tasks:
        assert "ozet" not in t
        assert "timestamp" not in t

    # Task 1 (oldest -> task-001)
    assert tasks[0]["tur"] == 3
    assert tasks[0]["dosya_sayisi"] == 4
    assert tasks[0]["toplam_token"] == 5800
    assert tasks[0]["cache_read_token"] == 4000
    assert tasks[0]["thinking_token"] == 300
    assert tasks[0]["cache_isabet_orani"] == 80.0
    assert tasks[0]["worktree"] is True
    assert tasks[0]["kopru"] is True
    assert tasks[0]["arsiv"] is False
    assert tasks[0]["hata_kategorisi"] is None

    # Task 2 (archived -> task-002)
    assert tasks[1]["arsiv"] is True
    assert tasks[1]["mod"] == "oku"
    assert tasks[1]["sandbox"] is True

    # Task 3 (newest -> task-003, raw error stripped, category preserved)
    assert tasks[2]["durum"] == "hata"
    assert tasks[2]["hata_kategorisi"] == "model_kota"
    assert tasks[2]["dosya_sayisi"] == 1
    assert tasks[2]["toplam_token"] == 1150

    # Chronological ID stability: appending a newer task preserves task-001..003
    _write_task(
        tmp_path,
        "later_task_appended",
        {
            "durum": "bitti",
            "baslangic_zamani": datetime(2026, 12, 24, 8, 0, 0).isoformat(),
            "yaz": [],
            "model": "auto",
            "tur": 1,
            "sure_s": 2.0,
        },
    )
    data2 = json.loads(
        gecmis.export_telemetry(str(tmp_path), fmt="json", gun=0, tumu=True, anonim=True)
    )
    assert [t["etiket"] for t in data2["tasks"]] == [
        "task-001",
        "task-002",
        "task-003",
        "task-004",
    ]
    assert data2["tasks"][0]["toplam_token"] == 5800
    assert data2["tasks"][2]["hata_kategorisi"] == "model_kota"

    # CSV anonymized headers omit ozet
    csv_anon = gecmis.export_telemetry(
        str(tmp_path), fmt="csv", gun=0, tumu=True, anonim=True
    )
    csv_reader = csv.DictReader(io.StringIO(csv_anon))
    assert "ozet" not in (csv_reader.fieldnames or [])
    assert [r["etiket"] for r in csv_reader] == [
        "task-001",
        "task-002",
        "task-003",
        "task-004",
    ]


def test_cmd_gecmis_and_cmd_disari_aktar_cli_handlers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    state_dir = tmp_path / "state"
    _seed_realistic_tasks(state_dir)
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_DIL", "en")

    # cmd_gecmis table output
    gecmis.cmd_gecmis(
        argparse.Namespace(
            gun=30,
            durum=None,
            model=None,
            ara=None,
            cok_turlu=True,
            tumu=False,
            son=None,
            json=False,
        )
    )
    out_tbl = capsys.readouterr().out
    assert "TAG" in out_tbl
    assert "refactor_scheduler" in out_tbl
    assert "broken_quota_run" in out_tbl
    assert "audit_readonly" not in out_tbl

    # cmd_gecmis --json with gun=0 and tumu=True (verifies gun=0 is not treated as falsy!)
    gecmis.cmd_gecmis(
        argparse.Namespace(
            gun=0,
            durum=None,
            model=None,
            ara=None,
            cok_turlu=False,
            tumu=True,
            son=None,
            json=True,
        )
    )
    parsed = json.loads(capsys.readouterr().out)
    assert any(r["etiket"] == "old.20261201-010101" for r in parsed)

    # cmd_disari_aktar to stdout (csv)
    gecmis.cmd_disari_aktar(
        argparse.Namespace(
            format="csv",
            gun=30,
            tumu=False,
            anonim=False,
            cikti=None,
        )
    )
    csv_stdout = capsys.readouterr().out
    assert csv_stdout.startswith("etiket,arsiv,baslangic,")
    assert len(list(csv.DictReader(io.StringIO(csv_stdout)))) == 5

    # cmd_disari_aktar writing to -o FILE (nested non-existent parent dir)
    out_file = tmp_path / "nested" / "exports" / "telemetry.md"
    gecmis.cmd_disari_aktar(
        argparse.Namespace(
            format="md",
            gun=0,
            tumu=True,
            anonim=True,
            cikti=str(out_file),
        )
    )
    confirm = capsys.readouterr().out
    assert str(out_file) in confirm
    assert out_file.is_file()
    md_text = out_file.read_text(encoding="utf-8")
    assert "(Anonymized)" in md_text
    assert "task-001" in md_text
    assert "feat_oauth_pkce" not in md_text

    # Invalid format exits with code 1 and writes error to stderr
    with pytest.raises(SystemExit) as excinfo:
        gecmis.cmd_disari_aktar(
            argparse.Namespace(
                format="yaml",
                gun=30,
                tumu=False,
                anonim=False,
                cikti=None,
            )
        )
    assert excinfo.value.code == 1
    assert "Unsupported export format" in capsys.readouterr().err

    # TR confirmation message when writing to JSON file
    monkeypatch.setenv("AJAN_DIL", "tr")
    out_json = tmp_path / "out_tr.json"
    gecmis.cmd_disari_aktar(
        argparse.Namespace(
            format="json",
            gun=30,
            tumu=False,
            anonim=False,
            cikti=str(out_json),
        )
    )
    tr_confirm = capsys.readouterr().out
    assert "Telemetri dışarı aktarıldı (json)" in tr_confirm
    assert json.loads(out_json.read_text(encoding="utf-8"))["total"] == 5


def test_export_empty_state_and_utc_z_and_dead_pid(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()

    j_empty = json.loads(gecmis.export_telemetry(str(empty_dir), fmt="json"))
    assert j_empty["total"] == 0
    assert j_empty["tasks"] == []
    assert j_empty["summary"]["success_rate"] == 0.0
    assert j_empty["summary"]["avg_cache_hit_rate"] is None

    c_empty = gecmis.export_telemetry(str(empty_dir), fmt="csv")
    assert c_empty.startswith("etiket,arsiv,baslangic,")
    assert list(csv.DictReader(io.StringIO(c_empty))) == []

    m_empty = gecmis.export_telemetry(str(empty_dir), fmt="md")
    assert "görev bulunamadı" in m_empty

    # Dead PID task becomes 'kayip' with hata_kategorisi='surec_kayip' and UTC 'Z' parses on Py 3.10
    st = tmp_path / "st_edge"
    _write_task(
        st,
        "lost_proc",
        {
            "durum": "calisiyor",
            "pid": 99999999,
            "baslangic_zamani": "2026-12-24T12:30:00Z",
            "yaz": [],
            "model": "auto",
            "tur": 1,
            "sure_s": 10.0,
        },
    )
    recs = gecmis.collect_history(str(st), gun=0)
    assert len(recs) == 1
    assert recs[0]["durum"] == "kayip"
    assert recs[0]["hata_kategorisi"] == "surec_kayip"
    assert recs[0]["timestamp"] > 0

