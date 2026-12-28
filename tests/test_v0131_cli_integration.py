"""End-to-end CLI integration tests for Baton Relay v0.13.1 features."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import ajan
import baton
from baton import mesajlar

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_baton(
    args: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "baton", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )


def _base_env(tmp_path: Path, *, lang: str = "tr") -> dict[str, str]:
    env = dict(os.environ)
    prev_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{prev_pp}" if prev_pp else str(REPO_ROOT)
    )
    env["AJAN_DIZIN"] = str(tmp_path / "state")
    env["AJAN_DIL"] = lang
    env["AJAN_GUNCELLEME_KAPALI"] = "1"
    env["HOME"] = str(tmp_path / "home")
    env["USERPROFILE"] = str(tmp_path / "home")
    env["PYTHONUTF8"] = "1"
    (tmp_path / "home").mkdir(exist_ok=True)
    return env


def test_durum_istatistik_and_gecmis_cli_show_cache_gross_and_deduped_files(
    tmp_path: Path,
) -> None:
    """baton durum, istatistik, and gecmis display cache/gross tokens and deduped worktree file counts."""
    state = tmp_path / "state"
    tdir = state / "limo-C2"
    wt_dir = tdir / "worktree"
    wt_dir.mkdir(parents=True)

    meta = {
        "etiket": "limo-C2",
        "model": "auto",
        "durum": "bitti",
        "tur": 1,
        "sure_s": 500.0,
        "toplam_sure_s": 500.0,
        "baslangic_zamani": "2026-12-28T10:00:00",
        "worktree_path": str(wt_dir),
        "yaz": [str(wt_dir / "src")],
        "oku": [],
        "yazilan_dosyalar": [
            str(wt_dir / "src" / "a.py"),
            str(wt_dir / "src" / "b.py"),
            str(wt_dir / "tests" / "test_a.py"),
        ],
        "token_toplami": {
            "input_tokens": 478639,
            "output_tokens": 102435,
            "thinking_tokens": 55170,
            "cache_read_tokens": 7706086,
            "total_tokens": 581074,
        },
    }
    rapor_data = {
        "ozet": "Worktree implementation completed cleanly.",
        "degisen_dosyalar": ["src/a.py", "src/b.py", "tests/test_a.py"],
        "calistirilan_testler": ["pytest"],
        "acik_konular": [],
        "basarili": True,
    }
    (tdir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (tdir / "rapor.json").write_text(json.dumps(rapor_data), encoding="utf-8")

    env_tr = _base_env(tmp_path, lang="tr")
    env_en = _base_env(tmp_path, lang="en")

    # 1. baton durum (single task + JSON)
    r_dur = _run_baton(["durum", "limo-C2"], env=env_tr, cwd=tmp_path)
    assert r_dur.returncode == 0, r_dur.stderr
    assert "CACHE" in r_dur.stdout
    assert "7.71M" in r_dur.stdout
    assert "Token detayı:" in r_dur.stdout
    assert "8.29M" in r_dur.stdout

    r_dur_json = _run_baton(["durum", "limo-C2", "--json"], env=env_tr, cwd=tmp_path)
    assert r_dur_json.returncode == 0
    dj = json.loads(r_dur_json.stdout)
    assert dj["token"] == 581074
    assert dj["cache_read_token"] == 7706086
    assert dj["thinking_token"] == 55170
    assert dj["brut_token"] == 581074 + 7706086

    # 2. baton istatistik (TR & EN)
    r_st_tr = _run_baton(["istatistik", "--gun", "0"], env=env_tr, cwd=tmp_path)
    assert r_st_tr.returncode == 0
    assert "Token detayı:" in r_st_tr.stdout
    assert "7.71M" in r_st_tr.stdout
    assert "8.29M" in r_st_tr.stdout

    r_st_en = _run_baton(["stats", "--days", "0"], env=env_en, cwd=tmp_path)
    assert r_st_en.returncode == 0
    assert "Token breakdown:" in r_st_en.stdout
    assert "gross 8.29M" in r_st_en.stdout

    # 3. baton gecmis: deduped file count = 3 (NOT 6!) + cache/gross tokens
    r_hist = _run_baton(["gecmis", "--tumu", "--json"], env=env_tr, cwd=tmp_path)
    assert r_hist.returncode == 0
    hj = json.loads(r_hist.stdout)
    assert len(hj) == 1
    assert hj[0]["dosya_sayisi"] == 3
    assert hj[0]["cache_read_token"] == 7706086
    assert hj[0]["brut_token"] == 581074 + 7706086


def test_surum_cli_and_throttled_passive_update_notice(tmp_path: Path) -> None:
    """baton surum/version prints version + cached update notice and passive hook respects 24h throttle."""
    state = tmp_path / "state"
    state.mkdir(parents=True)
    cache_payload = {
        "checked_at": time.time(),
        "latest_version": "9.9.9",
        "tag": "v9.9.9",
        "url": "https://github.com/HSGunes/gemini-baton-for-claude-code/releases/tag/v9.9.9",
    }
    (state / "surum_cache.json").write_text(
        json.dumps(cache_payload), encoding="utf-8"
    )

    # 1. baton surum --json returns cached update info cleanly (0 network)
    env = _base_env(tmp_path, lang="tr")
    r_ver_j = _run_baton(["surum", "--json"], env=env, cwd=tmp_path)
    assert r_ver_j.returncode == 0, r_ver_j.stderr
    vj = json.loads(r_ver_j.stdout)
    assert vj["current_version"] == baton.__version__
    assert vj["latest_version"] == "9.9.9"
    assert vj["update_available"] is True

    # 2. baton version (human output) shows version + notice
    r_ver = _run_baton(["version"], env=_base_env(tmp_path, lang="en"), cwd=tmp_path)
    assert r_ver.returncode == 0
    assert f"baton {baton.__version__}" in r_ver.stdout
    assert "v9.9.9" in r_ver.stdout

    # 3. Passive update notice on `baton durum` fires ONCE when forced, never on --json, and throttles 2nd call
    env_live = _base_env(tmp_path, lang="tr")
    env_live.pop("AJAN_GUNCELLEME_KAPALI", None)
    env_live["AJAN_GUNCELLEME_ZORLA"] = "1"

    # --json must stay completely clean (no update notice on stderr or stdout)
    r_json = _run_baton(["durum", "--json"], env=env_live, cwd=tmp_path)
    assert r_json.returncode == 0
    assert "v9.9.9" not in r_json.stdout
    assert "v9.9.9" not in r_json.stderr

    # First human call prints one-line notice to stderr
    r_1 = _run_baton(["durum"], env=env_live, cwd=tmp_path)
    assert r_1.returncode == 0
    assert "v9.9.9" in r_1.stderr

    # Immediate second call is throttled by notified_at
    r_2 = _run_baton(["durum"], env=env_live, cwd=tmp_path)
    assert r_2.returncode == 0
    assert "v9.9.9" not in r_2.stderr


def test_v0131_i18n_parity_and_facade_exports() -> None:
    """TR and EN catalogs remain symmetric and ajan.py exposes v0.13.1 symbols."""
    assert set(mesajlar.MESSAGES["tr"].keys()) == set(mesajlar.MESSAGES["en"].keys())
    for sym in (
        "format_compact_tokens",
        "cmd_surum",
        "parse_version",
        "is_newer_version",
        "check_for_update",
        "format_update_notice",
        "maybe_notify_or_refresh",
    ):
        assert hasattr(ajan, sym), f"Missing ajan facade export: {sym}"
