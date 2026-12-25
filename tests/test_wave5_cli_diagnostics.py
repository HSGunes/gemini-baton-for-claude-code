"""Wave 5 tests for CLI, prompt generation, static audit, diagnostics, config, catalog, quota, and i18n parity."""

from __future__ import annotations

import json
import math
import os
import shutil
import stat
import string
import subprocess
import sys
import time
from typing import Any

import pytest

from baton import (
    denetle,
    doktor,
    istatistik,
    katalog,
    kota,
    mesajlar,
    ortam,
    rapor,
    yapilandirma,
)
import baton_kopru

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
AJAN_PY = os.path.join(REPO_ROOT, "ajan.py")


def _init_git_repo(repo_dir: Any) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", "main"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo_dir,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo_dir,
        check=True,
    )
    (repo_dir / "app.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    return str(repo_dir)


def _make_fake_agy(bin_dir: Any, calls_log: Any) -> str:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "fake_agy_w5.py"
    script.write_text(
        f"""#!/usr/bin/env python3
import json, sys
with open({repr(str(calls_log))}, "a", encoding="utf-8") as lf:
    lf.write(json.dumps(sys.argv[1:]) + "\\n")
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    sys.stdout.write(
        "gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)\\n"
        "gemini-3.8-flash-high\\tGemini 3.8 Flash (High)\\n"
    )
    sys.exit(0)
if len(sys.argv) >= 2 and sys.argv[1] == "usage":
    print(json.dumps({{"groups": [{{"name": "Gemini 5h", "remaining_fraction": 0.8}}]}}))
    sys.exit(0)
if len(sys.argv) >= 2 and sys.argv[1] == "conversations":
    print("OK")
    sys.exit(0)
print(json.dumps({{"event": "init", "conversation_id": "conv-w5-1", "init": {{"model": "test"}}}}), flush=True)
print(json.dumps({{
    "event": "result",
    "result": {{
        "conversation_id": "conv-w5-1",
        "status": "SUCCESS",
        "response": json.dumps({{
            "ozet": "w5_ok",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": True,
        }}),
        "duration_seconds": 0.1,
    }},
}}), flush=True)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def _run_baton(
    args: list[str],
    env: dict[str, str],
    cwd: str | None = None,
    timeout: float = 20.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, AJAN_PY, *args],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# 1. rapor.py: GEMINI.md, build_workspace_listing, get_last_error_from_log
# ---------------------------------------------------------------------------


def test_build_gemini_md_dizin_listele_read_scope_and_sandbox_komut(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No yaz and no oku -> omit dizin_listele hint in both TR and EN
    monkeypatch.setenv("AJAN_DIL", "tr")
    md_tr_nodir = rapor.build_gemini_md([], [], "Soruyu yanıtla", kopru=True)
    assert "claude_sor" in md_tr_nodir
    assert "dizin_listele" not in md_tr_nodir

    monkeypatch.setenv("AJAN_DIL", "en")
    md_en_nodir = rapor.build_gemini_md([], [], "Answer question", kopru=True)
    assert "claude_sor" in md_en_nodir
    assert "dizin_listele" not in md_en_nodir

    # With oku_list and empty workspace_listing -> emits Read scope / Okuma kapsamı + dizin_listele
    md_en_oku = rapor.build_gemini_md(
        [], [], "Inspect", oku_list=["/repo/docs"], kopru=True
    )
    assert "- Read scope: /repo/docs." in md_en_oku
    assert "dizin_listele" in md_en_oku

    monkeypatch.setenv("AJAN_DIL", "tr")
    md_tr_oku = rapor.build_gemini_md(
        [], [], "İncele", oku_list=["/repo/docs"], kopru=True
    )
    assert "- Okuma kapsamı: /repo/docs." in md_tr_oku
    assert "dizin_listele" in md_tr_oku

    # When workspace_listing is non-empty, Read scope line is not duplicated
    md_with_listing = rapor.build_gemini_md(
        [],
        [],
        "İncele",
        oku_list=["/repo/docs"],
        workspace_listing="- `/repo/docs` (1 dosya):\n  - `a.md`",
    )
    assert "Okuma kapsamı:" not in md_with_listing
    assert "## Kapsam Dosyaları" in md_with_listing

    # CLI baslat with --sandbox AND --komut passes [] for komut_list to GEMINI.md
    state = tmp_path / "st"
    state.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"permissions": {"allow": ["command(pytest)"]}}),
        encoding="utf-8",
    )
    calls_log = tmp_path / "calls.log"
    fake_agy = _make_fake_agy(tmp_path / "bin", calls_log)
    env = dict(os.environ)
    env.update(
        {
            "AJAN_DIZIN": str(state),
            "AJAN_AYAR": str(settings),
            "AJAN_AGY": fake_agy,
            "AJAN_DIL": "tr",
            "AJAN_YAPILANDIRMA": "0",
        }
    )
    env.pop("BATON_DEPTH", None)
    r = _run_baton(
        [
            "baslat",
            "sbx_cmd",
            "-m",
            "Salt kontrol",
            "--komut",
            "pytest",
            "--sandbox",
            "--bekle",
        ],
        env=env,
    )
    assert r.returncode == 0, r.stderr
    gmd = (state / "sbx_cmd" / "GEMINI.md").read_text(encoding="utf-8")
    assert "İzinli komut yok (sandbox)" in gmd
    assert "İzinli komutlar (önek): pytest" not in gmd
    assert "dizin_listele" not in gmd


def test_build_workspace_listing_multidir_cap_and_depth_pruning(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AJAN_DIL", "en")
    dir_big = tmp_path / "dir_big"
    dir_small = tmp_path / "dir_small"
    dir_big.mkdir()
    dir_small.mkdir()
    for i in range(250):
        (dir_big / f"f_{i:03d}.txt").write_text("x", encoding="utf-8")
    (dir_small / "keep_me.py").write_text("y", encoding="utf-8")

    # Multi-dir budget must prevent dir_big from starving dir_small, and cap extra scan at 200+
    listing = rapor.build_workspace_listing(
        [str(dir_big), str(dir_small)], max_files=10, max_depth=3
    )
    assert "keep_me.py" in listing
    assert "(+200+ more)" in listing

    # Deep subdirs beyond max_depth are annotated
    deep_root = tmp_path / "deep"
    (deep_root / "a" / "b" / "c" / "hidden_deep").mkdir(parents=True)
    (deep_root / "top.py").write_text("1", encoding="utf-8")
    (deep_root / "a" / "b" / "c" / "hidden_deep" / "leaf.py").write_text(
        "2", encoding="utf-8"
    )
    deep_listing = rapor.build_workspace_listing(
        [str(deep_root)], max_files=20, max_depth=2
    )
    assert "top.py" in deep_listing
    assert "max_depth=2" in deep_listing
    assert "deeper subdirs omitted" in deep_listing


def test_get_last_error_from_log_non_utf8(tmp_path: Any) -> None:
    hata_log = tmp_path / "hata.log"
    hata_log.write_bytes(b"info line\nERROR: bad byte \xff\xfe here\n")
    err = rapor.get_last_error_from_log(str(hata_log))
    assert err is not None
    assert "ERROR:" in err
    assert "\ufffd" in err


# ---------------------------------------------------------------------------
# 2. doktor.py: legacy unsandboxed, corrupt kopru.db, orphans, MCP drift, stale cache, cache_only quota
# ---------------------------------------------------------------------------


def test_doktor_diagnostics_legacy_corrupt_db_orphans_mcp_stale_and_offline_quota(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    calls_log = tmp_path / "agy_calls.log"
    fake_agy = _make_fake_agy(tmp_path / "bin", calls_log)

    # 1. Legacy unsandboxed rules in both settings.json and ~/.gemini/config/config.json
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps(
            {
                "permissions": {
                    "allow": ["command(pytest)", "unsandboxed(command(make))"],
                    "ask": ["unsandboxed(write_file(/tmp))"],
                }
            }
        ),
        encoding="utf-8",
    )
    agy_cfg_path = fake_home / ".gemini" / "config" / "config.json"
    agy_cfg_path.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg_path.write_text(
        json.dumps({"permissions": {"deny": ["unsandboxed(command(rm))"]}}),
        encoding="utf-8",
    )

    # Stale models_cache.json (>24h)
    (state_dir / katalog.MODELS_CACHE_FILENAME).write_text(
        json.dumps(
            {
                "fetched_at": time.time() - (30 * 3600),
                "models": [{"id": "gemini-4-neon-xhigh", "ad": "Neon"}],
            }
        ),
        encoding="utf-8",
    )

    # Stale MCP script path drift
    mcp_cfg = fake_home / ".gemini" / "antigravity-cli" / "mcp_config.json"
    mcp_cfg.parent.mkdir(parents=True, exist_ok=True)
    mcp_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "baton": {
                        "command": sys.executable,
                        "args": ["/nonexistent/old_path/ajan.py", "mcp", "--rol", "gemini"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    # Orphaned pending question (dead task) vs live pending question (current PID)
    db_path = baton_kopru.get_kopru_db_path(str(state_dir))
    dead_dir = state_dir / "dead_task"
    dead_dir.mkdir()
    ortam.save_meta(
        str(dead_dir), {"etiket": "dead_task", "durum": "bitti", "pid": None}
    )
    live_dir = state_dir / "live_task"
    live_dir.mkdir()
    ortam.save_meta(
        str(live_dir),
        {"etiket": "live_task", "durum": "calisiyor", "pid": os.getpid()},
    )
    baton_kopru.soru_ac(db_path, etiket="dead_task", soru="Orphan?")
    baton_kopru.soru_ac(db_path, etiket="live_task", soru="Active?")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")
    monkeypatch.setenv("AJAN_DIL", "en")

    rep = doktor.run_doktor_checks(str(state_dir), str(settings_path))
    assert rep["ok"] is True
    assert rep["kopru_db"]["ok"] is True
    assert rep["kopru_db"]["pending_questions"] == 2
    assert len(rep["kopru_db"]["orphaned_questions"]) == 1
    assert rep["kopru_db"]["orphaned_questions"][0]["etiket"] == "dead_task"
    assert len(rep["legacy_unsandboxed_rules"]) == 2
    legacy_paths = {x["path"] for x in rep["legacy_unsandboxed_rules"]}
    assert str(settings_path) in legacy_paths
    assert str(agy_cfg_path) in legacy_paths
    assert rep["agy"]["cache_stale"] is True
    assert rep["mcp_agy"]["registered"] is True
    assert rep["mcp_agy"]["ok"] is False
    assert "/nonexistent/old_path/ajan.py" in rep["mcp_agy"]["stale_paths"]
    # Offline quota fetch: cache_only=True must NOT invoke `agy usage`
    assert rep["quota"] is None
    assert not calls_log.exists()

    # CLI output shows [WARN] lines with paths/rules
    env = dict(os.environ)
    env.update(
        {
            "HOME": str(fake_home),
            "AJAN_DIZIN": str(state_dir),
            "AJAN_AYAR": str(settings_path),
            "AJAN_AGY": fake_agy,
            "AJAN_YAPILANDIRMA": "0",
            "AJAN_DIL": "en",
        }
    )
    r_cli = _run_baton(["doktor"], env=env)
    assert r_cli.returncode == 0
    assert "[WARN] legacy unsandboxed rules" in r_cli.stdout
    assert "unsandboxed(command(make))" in r_cli.stdout
    assert "[WARN] models_cache: stale" in r_cli.stdout
    assert "[WARN] kopru_db: 1 orphaned pending question" in r_cli.stdout
    assert "[WARN] mcp_agy: stale command/script path" in r_cli.stdout

    # 2. Corrupt kopru.db -> db_ok=False, core_ok=False, CLI prints [ERR] and exits 1
    corrupt_state = tmp_path / "corrupt_state"
    corrupt_state.mkdir()
    (corrupt_state / "kopru.db").write_bytes(b"NOT A VALID SQLITE DATABASE FILE!!!")
    rep_bad = doktor.run_doktor_checks(str(corrupt_state), str(settings_path))
    assert rep_bad["kopru_db"]["ok"] is False
    assert rep_bad["kopru_db"]["error"]
    assert rep_bad["ok"] is False

    r_bad = _run_baton(
        ["doktor"], env=dict(env, AJAN_DIZIN=str(corrupt_state))
    )
    assert r_bad.returncode == 1
    assert "[ERR] kopru_db:" in r_bad.stdout

    # 3. Invalid JSON in ~/.gemini/config/config.json -> agy_config ok=False, core_ok=False
    agy_cfg_path.write_text("{corrupt json", encoding="utf-8")
    rep_bad_cfg = doktor.run_doktor_checks(str(state_dir), str(settings_path))
    assert rep_bad_cfg["agy_config"]["ok"] is False
    assert rep_bad_cfg["ok"] is False


# ---------------------------------------------------------------------------
# 3. denetle.py: secret regex tightening, broadened asserts, test file patterns
# ---------------------------------------------------------------------------


def test_denetle_secret_patterns_asserts_and_test_files(tmp_path: Any) -> None:
    # 1. All-lowercase kebab-case identifier `sk-navigation-container-top` is NOT flagged
    benign_diff = (
        "diff --git a/ui.css b/ui.css\n"
        "--- a/ui.css\n"
        "+++ b/ui.css\n"
        "@@ -1 +1,2 @@\n"
        " .app {}\n"
        "+.sk-navigation-container-top { display: flex; }\n"
    )
    aud_benign = denetle.audit_task_diff(
        {"etiket": "css", "yaz": [str(tmp_path)]},
        {
            "is_worktree": False,
            "repo_root": str(tmp_path),
            "files": ["ui.css"],
            "diff": benign_diff,
        },
    )
    assert not any(
        b["tur"] == "olasi_gizli_anahtar" for b in aud_benign["bulgular"]
    )

    # 2. Real sk-proj-..., sk_live_..., mixed-case sk-..., and ghp_... ARE flagged
    tok_proj = "sk-proj-" + "AbCdEf1234567890"
    tok_live = "sk_live_" + "1234567890AbCdEf"
    tok_mixed = "sk-" + "AbCd1234EfGh5678IjKl"
    tok_gh = "ghp_" + "1234567890AbCdEfGhIj"
    leak_diff = (
        "diff --git a/cfg.py b/cfg.py\n"
        "--- /dev/null\n"
        "+++ b/cfg.py\n"
        "@@ -0,0 +1,4 @@\n"
        f'+A = "{tok_proj}"\n'
        f'+B = "{tok_live}"\n'
        f'+C = "{tok_mixed}"\n'
        f'+D = "{tok_gh}"\n'
    )
    aud_leak = denetle.audit_task_diff(
        {"etiket": "sec", "yaz": [str(tmp_path)]},
        {
            "is_worktree": False,
            "repo_root": str(tmp_path),
            "files": ["cfg.py"],
            "diff": leak_diff,
        },
    )
    sec_hits = [
        b for b in aud_leak["bulgular"] if b["tur"] == "olasi_gizli_anahtar"
    ]
    assert len(sec_hits) == 4

    # 3. Broadened assert patterns (assertIsNotNone, mock.assert_called_once_with)
    relax_diff = (
        "diff --git a/test/suite.py b/test/suite.py\n"
        "--- a/test/suite.py\n"
        "+++ b/test/suite.py\n"
        "@@ -1,4 +1,2 @@\n"
        "-    self.assertIsNotNone(res)\n"
        "-    mock_fn.assert_called_once_with('a')\n"
        "+    pass\n"
    )
    aud_relax = denetle.audit_task_diff(
        {"etiket": "rel", "yaz": [str(tmp_path)]},
        {
            "is_worktree": False,
            "repo_root": str(tmp_path),
            "files": ["test/suite.py"],
            "diff": relax_diff,
        },
    )
    relax_hits = [
        b for b in aud_relax["bulgular"] if b["tur"] == "test_gevsetme"
    ]
    assert len(relax_hits) == 1
    assert "2" in relax_hits[0]["mesaj"]

    # 4. Broadened _is_test_file
    assert denetle._is_test_file("pkg/foo_test.go") is True
    assert denetle._is_test_file("crates/bar_test.rs") is True
    assert denetle._is_test_file("test/helper.py") is True
    assert denetle._is_test_file("web/__tests__/nav.tsx") is True
    assert denetle._is_test_file("src/app.go") is False


# ---------------------------------------------------------------------------
# 4. istatistik.py: word boundaries, primary-first, averages, claude cooldown
# ---------------------------------------------------------------------------


def test_istatistik_error_classification_averages_and_claude_cooldown(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Turkish "dizin_listele" is NOT izin_reddi; "line 429" is NOT model_kota; "utils.py" is NOT ag_hatasi
    t_dir = tmp_path / "t_err"
    t_dir.mkdir()
    assert (
        istatistik.classify_task_error(
            str(t_dir), {"durum": "hata", "hata": "dizin_listele failed"}
        )
        != "izin_reddi"
    )
    assert (
        istatistik.classify_task_error(
            str(t_dir),
            {"durum": "hata", "hata": "SyntaxError in foo.py line 429"},
        )
        != "model_kota"
    )
    assert (
        istatistik.classify_task_error(
            str(t_dir), {"durum": "hata", "hata": "app.py:429: ValueError"}
        )
        != "model_kota"
    )
    assert (
        istatistik.classify_task_error(
            str(t_dir), {"durum": "hata", "hata": "utils.py import failed"}
        )
        != "ag_hatasi"
    )
    # True positives still match
    assert (
        istatistik.classify_task_error(
            str(t_dir), {"durum": "hata", "hata": "Yazma için izin yok"}
        )
        == "izin_reddi"
    )
    assert (
        istatistik.classify_task_error(
            str(t_dir), {"durum": "hata", "hata": "HTTP 429 Too Many Requests"}
        )
        == "model_kota"
    )

    # meta["hata"] classified BEFORE rapor.json prose
    (t_dir / "rapor.json").write_text(
        json.dumps({"ozet": "token budget analysis", "basarili": False}),
        encoding="utf-8",
    )
    assert (
        istatistik.classify_task_error(
            str(t_dir), {"durum": "hata", "hata": "idle timeout 120s"}
        )
        == "zaman_asimi"
    )

    # 2. devredildi & calisiyor excluded from duration/model averages and error counts
    st_root = tmp_path / "stats_root"
    st_root.mkdir()
    for tag, meta in (
        (
            "done1",
            {
                "etiket": "done1",
                "durum": "bitti",
                "model": "neon",
                "tur": 2,
                "sure_s": 20.0,
                "token_toplami": {"total_tokens": 1000},
            },
        ),
        (
            "running1",
            {
                "etiket": "running1",
                "durum": "calisiyor",
                "pid": os.getpid(),
                "model": "neon",
                "tur": 1,
                "sure_s": 0.0,
                "token_toplami": {"total_tokens": 0},
            },
        ),
        (
            "stub1",
            {
                "etiket": "stub1",
                "durum": "devredildi",
                "worktree_path": "/tmp/wt",
            },
        ),
    ):
        td = st_root / tag
        td.mkdir()
        ortam.save_meta(str(td), meta)

    stats = istatistik.collect_stats(str(st_root), gun=0)
    assert stats["toplam"] == 3
    assert stats["tamamlanan"] == 1
    assert stats["basarili"] == 1
    assert stats["basari_orani"] == 100.0
    assert stats["ortalama_sure_s"] == 20.0
    assert stats["ortalama_tur"] == 2.0
    assert stats["hata_kategorileri"] == {}
    assert set(stats["modeller"].keys()) == {"neon"}
    assert stats["modeller"]["neon"]["gorev"] == 1
    assert stats["modeller"]["neon"]["ortalama_sure_s"] == 20.0
    assert stats["modeller"]["neon"]["ortalama_token"] == 1000.0

    # 3. collect_claude_agents 30s failure cooldown avoids repeated failing calls
    fail_log = tmp_path / "cl_fail.log"
    fail_cl = tmp_path / "fail_claude.py"
    fail_cl.write_text(
        f"""#!/usr/bin/env python3
import sys
with open({repr(str(fail_log))}, "a", encoding="utf-8") as f:
    f.write("called\\n")
sys.exit(1)
""",
        encoding="utf-8",
    )
    fail_cl.chmod(fail_cl.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("AJAN_CLAUDE", str(fail_cl))
    monkeypatch.setattr(istatistik, "_CLAUDE_AGENTS_CACHE", None)
    monkeypatch.setattr(istatistik, "_CLAUDE_AGENTS_FAIL_TS", {})

    assert istatistik.collect_claude_agents() == []
    assert istatistik.collect_claude_agents() == []
    assert istatistik.collect_claude_agents() == []
    assert len(fail_log.read_text(encoding="utf-8").splitlines()) == 1


# ---------------------------------------------------------------------------
# 5. yapilandirma.py: strict type validation, unknown keys, NaN/Inf, example file
# ---------------------------------------------------------------------------


def test_yapilandirma_strict_validation_and_example_config(
    tmp_path: Any,
) -> None:
    # examples/baton.example.json must pass 100%
    example_path = os.path.join(REPO_ROOT, "examples", "baton.example.json")
    _, loaded_example = yapilandirma.load_config_file(example_path)
    assert loaded_example["model"] == "neon-medium"
    assert loaded_example["worktree"] is True
    assert loaded_example["hareketsiz_sure"] == 360.0

    # String-for-list rejected
    with pytest.raises(ValueError, match="yaz"):
        yapilandirma.normalize_project_config({"yaz": "src"}, str(tmp_path))
    with pytest.raises(ValueError, match="oku"):
        yapilandirma.normalize_project_config({"oku": "docs"}, str(tmp_path))
    with pytest.raises(ValueError, match="komut"):
        yapilandirma.normalize_project_config({"komut": "pytest"}, str(tmp_path))

    # Non-bool for boolean keys rejected
    with pytest.raises(ValueError, match="worktree"):
        yapilandirma.normalize_project_config({"worktree": "true"}, str(tmp_path))
    with pytest.raises(ValueError, match="kopru"):
        yapilandirma.normalize_project_config({"kopru": 1}, str(tmp_path))
    with pytest.raises(ValueError, match="sunucu"):
        yapilandirma.normalize_project_config({"sunucu": "yes"}, str(tmp_path))

    # Non-string model/sure rejected
    with pytest.raises(ValueError, match="model"):
        yapilandirma.normalize_project_config({"model": 42}, str(tmp_path))
    with pytest.raises(ValueError, match="sure"):
        yapilandirma.normalize_project_config({"sure": 30}, str(tmp_path))

    # Unknown key rejected
    with pytest.raises(ValueError, match="unknown"):
        yapilandirma.normalize_project_config({"bogus_key": 1}, str(tmp_path))

    # Non-finite hareketsiz_sure rejected
    with pytest.raises(ValueError, match="hareketsiz_sure"):
        yapilandirma.normalize_project_config(
            {"hareketsiz_sure": math.nan}, str(tmp_path)
        )
    with pytest.raises(ValueError, match="hareketsiz_sure"):
        yapilandirma.normalize_project_config(
            {"hareketsiz_sure": math.inf}, str(tmp_path)
        )


# ---------------------------------------------------------------------------
# 6. cli.py: yonlendir, aktar, incele, temizle, effort warning, NaN/Inf CLI
# ---------------------------------------------------------------------------


def test_cli_yonlendir_aktar_temizle_effort_and_nonfinite_idle(
    tmp_path: Any,
) -> None:
    state = tmp_path / "st"
    state.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"permissions": {"allow": []}}), encoding="utf-8"
    )
    calls_log = tmp_path / "calls.log"
    fake_agy = _make_fake_agy(tmp_path / "bin", calls_log)
    repo = _init_git_repo(tmp_path / "repo")
    docs_dir = tmp_path / "repo" / "docs"
    docs_dir.mkdir()
    (docs_dir / "guide.md").write_text("# guide\n", encoding="utf-8")

    env = dict(os.environ)
    env.update(
        {
            "AJAN_DIZIN": str(state),
            "AJAN_AYAR": str(settings),
            "AJAN_AGY": fake_agy,
            "AJAN_DIL": "tr",
            "AJAN_YAPILANDIRMA": "0",
        }
    )
    env.pop("BATON_DEPTH", None)

    # 1. yonlendir rejects missing task and finished/dead task; accepts running live task
    r_miss = _run_baton(["yonlendir", "nonexistent", "-m", "hi"], env=env)
    assert r_miss.returncode == 1

    done_dir = state / "done_t"
    done_dir.mkdir()
    ortam.save_meta(str(done_dir), {"etiket": "done_t", "durum": "bitti"})
    r_done = _run_baton(["yonlendir", "done_t", "-m", "hi"], env=env)
    assert r_done.returncode == 1

    dead_dir = state / "dead_run"
    dead_dir.mkdir()
    ortam.save_meta(
        str(dead_dir), {"etiket": "dead_run", "durum": "calisiyor", "pid": 999999}
    )
    r_dead = _run_baton(["yonlendir", "dead_run", "-m", "hi"], env=env)
    assert r_dead.returncode == 1

    live_dir = state / "live_run"
    live_dir.mkdir()
    ortam.save_meta(
        str(live_dir),
        {"etiket": "live_run", "durum": "calisiyor", "pid": os.getpid()},
    )
    r_live = _run_baton(["yonlendir", "live_run", "-m", "pivot now"], env=env)
    assert r_live.returncode == 0, r_live.stderr
    steer_msgs = baton_kopru.mesajlari_oku(
        baton_kopru.get_kopru_db_path(str(state)),
        alici="gemini:live_run",
        sadece_okunmamis=True,
        okundu_isaretle=False,
    )
    assert any(
        m["konu"] == "yonlendir" and "pivot now" in m["icerik"]
        for m in steer_msgs
    )

    # 2. baslat rejects --hareketsiz-sure nan and inf
    r_nan = _run_baton(
        ["baslat", "nan_t", "-m", "x", "--hareketsiz-sure", "nan"], env=env
    )
    assert r_nan.returncode == 1
    r_inf = _run_baton(
        ["baslat", "inf_t", "-m", "x", "--hareketsiz-sure", "inf"], env=env
    )
    assert r_inf.returncode == 1

    # 3. .baton.json effort conflict warning fires even when effort comes from .baton.json
    (tmp_path / "repo" / ".baton.json").write_text(
        json.dumps({"effort": "low"}), encoding="utf-8"
    )
    env_cfg = dict(env)
    env_cfg.pop("AJAN_YAPILANDIRMA", None)
    r_eff = _run_baton(
        ["baslat", "eff_cfg", "-m", "check", "--model", "neon", "--bekle"],
        env=env_cfg,
        cwd=repo,
    )
    assert r_eff.returncode == 0, r_eff.stderr
    assert "uyumsuz" in r_eff.stderr.lower()
    (tmp_path / "repo" / ".baton.json").unlink()

    # 4. aktar rejects new_tag == etiket and remaps/strips stale worktree oku paths
    r_same = _run_baton(
        ["aktar", "done_t", "--yeni-etiket", "done_t"], env=env
    )
    assert r_same.returncode == 1

    stale_src = state / "stale_wt_src"
    stale_src.mkdir()
    stale_wt_docs = str(stale_src / "worktree" / "docs")
    stale_wt_gone = str(stale_src / "worktree" / "deleted_dir")
    ortam.save_meta(
        str(stale_src),
        {
            "etiket": "stale_wt_src",
            "durum": "bitti",
            "yaz": [],
            "orijinal_yaz": [],
            "oku": [stale_wt_docs, stale_wt_gone],
            "komut": [],
            "worktree_path": None,
            "worktree_repo_root": repo,
            "git_repo_root": repo,
            "worktree_uygulandi": True,
        },
    )
    r_ak = _run_baton(
        ["aktar", "stale_wt_src", "--yeni-etiket", "stale_wt_dst", "--bekle"],
        env=env,
    )
    assert r_ak.returncode == 0, r_ak.stderr
    dst_meta = ortam.load_meta(str(state / "stale_wt_dst"))
    assert dst_meta is not None
    assert str(docs_dir) in dst_meta["oku"]
    assert all("stale_wt_src/worktree" not in p for p in dst_meta["oku"])

    # 5. temizle skips already-stubbed devredildi entry while wt_referenced_elsewhere is true
    stub_src = state / "stub_src"
    (stub_src / "worktree").mkdir(parents=True)
    ortam.save_meta(
        str(stub_src),
        {
            "etiket": "stub_src",
            "durum": "devredildi",
            "worktree_path": str(stub_src / "worktree"),
            "worktree_repo_root": repo,
            "worktree_devredildi": "stub_dst",
        },
    )
    stub_dst = state / "stub_dst"
    stub_dst.mkdir()
    ortam.save_meta(
        str(stub_dst),
        {
            "etiket": "stub_dst",
            "durum": "calisiyor",
            "pid": os.getpid(),
            "worktree_path": str(stub_src / "worktree"),
        },
    )
    old_ts = time.time() - 10 * 86400
    os.utime(stub_src, (old_ts, old_ts))
    r_cln = _run_baton(["temizle", "--gun", "1", "--agy-temizleme"], env=env)
    assert r_cln.returncode == 0
    assert "stub_src" not in r_cln.stdout
    assert (stub_src / "worktree").is_dir()

    # Once successor is gone, temizle removes the old devredildi stub cleanly
    shutil.rmtree(stub_dst)
    r_cln2 = _run_baton(["temizle", "--gun", "1", "--agy-temizleme"], env=env)
    assert r_cln2.returncode == 0
    assert "stub_src" in r_cln2.stdout
    assert not stub_src.exists()


def test_cli_incele_ultrareview_gorev_and_json_modes(tmp_path: Any) -> None:
    state = tmp_path / "st"
    state.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"permissions": {"allow": []}}), encoding="utf-8"
    )
    calls_log = tmp_path / "agy_calls.log"
    fake_agy = _make_fake_agy(tmp_path / "bin", calls_log)
    cl_log = tmp_path / "cl_calls.log"
    fake_cl = tmp_path / "bin" / "fake_claude.py"
    fake_cl.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys
with open({repr(str(cl_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
print(json.dumps({{"findings": [{{"severity": "low", "msg": "ok"}}]}}))
""",
        encoding="utf-8",
    )
    fake_cl.chmod(fake_cl.stat().st_mode | stat.S_IEXEC)

    repo = _init_git_repo(tmp_path / "repo")
    (tmp_path / "repo" / "app.py").write_text("X = 2\n", encoding="utf-8")

    env = dict(os.environ)
    env.update(
        {
            "AJAN_DIZIN": str(state),
            "AJAN_AYAR": str(settings),
            "AJAN_AGY": fake_agy,
            "AJAN_CLAUDE": str(fake_cl),
            "AJAN_DIL": "tr",
            "AJAN_YAPILANDIRMA": "0",
        }
    )
    env.pop("BATON_DEPTH", None)

    # 1. --motor ultrareview --gorev on task WITHOUT worktree -> exits 1 cleanly, NEVER runs Gemini
    no_wt = state / "no_wt_task"
    no_wt.mkdir()
    ortam.save_meta(
        str(no_wt),
        {
            "etiket": "no_wt_task",
            "durum": "bitti",
            "git_repo_root": repo,
            "worktree_path": None,
        },
    )
    r_nowt = _run_baton(
        ["incele", "--motor", "ultrareview", "--gorev", "no_wt_task"],
        env=env,
    )
    assert r_nowt.returncode == 1
    assert not calls_log.exists()

    # 2. --motor ultrareview --gorev on task WITH worktree -> runs claude ultrareview in worktree
    wt_task = state / "wt_task"
    wt_task.mkdir()
    ortam.save_meta(
        str(wt_task),
        {
            "etiket": "wt_task",
            "durum": "bitti",
            "git_repo_root": repo,
            "worktree_path": repo,
            "git_base_sha": "HEAD",
        },
    )
    r_wt = _run_baton(
        [
            "incele",
            "--motor",
            "ultrareview",
            "--gorev",
            "wt_task",
            "--json",
        ],
        env=env,
    )
    assert r_wt.returncode == 0, r_wt.stderr
    assert json.loads(r_wt.stdout)["findings"][0]["msg"] == "ok"
    assert not calls_log.exists()

    # 3. --rapor --json produces pure valid JSON without status preamble
    r_rep_json = _run_baton(
        ["incele", "--dizin", repo, "--etiket", "rev_j1", "--rapor", "--json"],
        env=env,
    )
    assert r_rep_json.returncode == 0, r_rep_json.stderr
    j1 = json.loads(r_rep_json.stdout)
    assert j1["etiket"] == "rev_j1"

    # 4. --motor ikisi --json produces pure valid JSON without === banners
    r_dual_json = _run_baton(
        [
            "incele",
            "--dizin",
            repo,
            "--etiket",
            "rev_j2",
            "--motor",
            "ikisi",
            "--json",
        ],
        env=env,
    )
    assert r_dual_json.returncode == 0, r_dual_json.stderr
    assert "===" not in r_dual_json.stdout
    j2 = json.loads(r_dual_json.stdout)
    assert j2["gemini"]["etiket"] == "rev_j2"
    assert j2["ultrareview"]["sonuc"]["findings"][0]["msg"] == "ok"


# ---------------------------------------------------------------------------
# 7. katalog.py, kota.py, mesajlar.py
# ---------------------------------------------------------------------------


def test_katalog_newer_version_upgrades_legacy_alias_while_preserving_same_version() -> None:
    # Strictly higher version (v4 > v3.8) upgrades legacy alias "flash"
    upgraded_models = [
        {"id": "gemini-4-flash-high", "ad": "Gemini 4 Flash (High)"},
        {"id": "gemini-4-flash-medium", "ad": "Gemini 4 Flash (Medium)"},
        {"id": "gemini-4-argon-medium", "ad": "Gemini 4 Argon (Medium)"},
    ]
    assert (
        katalog.resolve_alias("flash", models=upgraded_models)
        == "gemini-4-flash-high"
    )
    assert (
        katalog.resolve_alias("flash-orta", models=upgraded_models)
        == "gemini-4-flash-medium"
    )
    # Same version (v4 == v4) preserves legacy target (test_ajan.py:2728 contract)
    assert (
        katalog.resolve_alias("argon", models=upgraded_models)
        == "gemini-4-argon-high"
    )


def test_kota_flat_weekly_group_mapping() -> None:
    parsed_en = kota._parse_usage_payload(
        {
            "groups": [
                {"name": "Gemini Weekly", "remaining_fraction": 0.72},
            ]
        }
    )
    assert parsed_en is not None
    assert parsed_en["gemini_weekly"] == 0.72
    assert parsed_en["gemini_5h"] is None

    parsed_tr = kota._parse_usage_payload(
        {
            "groups": [
                {"name": "Gemini Haftalık", "remaining_fraction": 0.65},
                {"name": "Gemini 5h", "remaining_fraction": 0.25},
            ]
        }
    )
    assert parsed_tr is not None
    assert parsed_tr["gemini_weekly"] == 0.65
    assert parsed_tr["gemini_5h"] == 0.25


def test_mesajlar_tr_en_key_type_and_placeholder_parity() -> None:
    tr_map = mesajlar.MESSAGES["tr"]
    en_map = mesajlar.MESSAGES["en"]
    assert set(tr_map.keys()) == set(en_map.keys())
    formatter = string.Formatter()
    for key in sorted(tr_map.keys()):
        tr_val = tr_map[key]
        en_val = en_map[key]
        assert type(tr_val) is type(en_val), f"type mismatch on key '{key}'"
        if isinstance(tr_val, str):
            tr_fields = {
                fn for _, fn, _, _ in formatter.parse(tr_val) if fn is not None
            }
            en_fields = {
                fn for _, fn, _, _ in formatter.parse(en_val) if fn is not None
            }
            assert tr_fields == en_fields, (
                f"placeholder mismatch on key '{key}': tr={tr_fields}, en={en_fields}"
            )
        elif isinstance(tr_val, list):
            assert len(tr_val) == len(en_val), f"list len mismatch on '{key}'"
