"""Tests for v0.12.0 onboarding (baton/kur.py) and safe doktor auto-fix (baton/doktor.py)."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import stat
import time
from typing import Any

import pytest

from baton import doktor, hooks, katalog, kur, ortam, yapilandirma
import baton_kopru


def _make_fake_agy(
    bin_dir: Any,
    calls_log: Any,
    *,
    fail_mcp_add: bool = False,
) -> str:
    """Create a cross-platform .py fake agy script supporting `mcp add` and `models`."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "fake_agy_v012.py"
    script.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys

with open({repr(str(calls_log))}, "a", encoding="utf-8") as lf:
    lf.write(json.dumps(sys.argv[1:]) + "\\n")

args = sys.argv[1:]
if len(args) >= 3 and args[0] == "mcp" and args[1] == "add":
    if {fail_mcp_add!r}:
        sys.stderr.write("simulated agy mcp add error\\n")
        sys.exit(1)
    name = args[2]
    sep_idx = args.index("--") if "--" in args else 3
    cmd_parts = args[sep_idx + 1:]
    home = os.environ.get("HOME") or os.path.expanduser("~")
    cfg_path = os.path.join(home, ".gemini", "antigravity-cli", "mcp_config.json")
    os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
    data = {{}}
    if os.path.isfile(cfg_path):
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    servers = data.setdefault("mcpServers", {{}})
    servers[name] = {{"command": cmd_parts[0], "args": cmd_parts[1:]}}
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"added {{name}}")
    sys.exit(0)

if len(args) >= 1 and args[0] == "models":
    sys.stdout.write(
        "gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)\\n"
        "gemini-3.8-flash-high\\tGemini 3.8 Flash (High)\\n"
    )
    sys.exit(0)

sys.exit(0)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def _make_fake_claude(
    bin_dir: Any,
    calls_log: Any,
    *,
    fail_mcp_add: bool = False,
) -> str:
    """Create a cross-platform .py fake claude script supporting `mcp add -s user`."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "fake_claude_v012.py"
    script.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys

with open({repr(str(calls_log))}, "a", encoding="utf-8") as lf:
    lf.write(json.dumps(sys.argv[1:]) + "\\n")

args = sys.argv[1:]
if len(args) >= 5 and args[0] == "mcp" and args[1] == "add":
    if {fail_mcp_add!r}:
        sys.stderr.write("simulated claude mcp add error\\n")
        sys.exit(1)
    sep_idx = args.index("--") if "--" in args else 5
    name = args[sep_idx - 1]
    cmd_parts = args[sep_idx + 1:]
    home = os.environ.get("HOME") or os.path.expanduser("~")
    cfg_path = os.path.join(home, ".claude.json")
    data = {{}}
    if os.path.isfile(cfg_path):
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    servers = data.setdefault("mcpServers", {{}})
    servers[name] = {{"command": cmd_parts[0], "args": cmd_parts[1:]}}
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"added {{name}}")
    sys.exit(0)

sys.exit(0)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


# ---------------------------------------------------------------------------
# 1. kur.py tests (baton kur / setup)
# ---------------------------------------------------------------------------


def test_starter_config_is_safe_and_valid(tmp_path: Any) -> None:
    assert kur.STARTER_CONFIG == {
        "model": "neon",
        "worktree": True,
        "kopru": True,
        "hareketsiz_sure": 180,
    }
    for forbidden in ("yaz", "write", "komut", "allow_cmd"):
        assert forbidden not in kur.STARTER_CONFIG
    normalized = yapilandirma.normalize_project_config(
        dict(kur.STARTER_CONFIG), str(tmp_path)
    )
    assert normalized["model"] == "neon"
    assert normalized["worktree"] is True
    assert normalized["kopru"] is True
    assert normalized["hareketsiz_sure"] == 180.0


def test_kur_run_setup_dry_run_real_idempotent_hooks_config_and_perms_untouched(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    proj_dir = tmp_path / "project"
    proj_dir.mkdir()

    settings_path = tmp_path / "settings.json"
    original_settings_text = json.dumps(
        {"permissions": {"allow": ["command(pytest)"]}}, indent=2
    ) + "\n"
    settings_path.write_text(original_settings_text, encoding="utf-8")

    agy_log = tmp_path / "agy_calls.log"
    claude_log = tmp_path / "claude_calls.log"
    fake_agy = _make_fake_agy(tmp_path / "bin", agy_log)
    fake_claude = _make_fake_claude(tmp_path / "bin", claude_log)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_AYAR", str(settings_path))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_CLAUDE", fake_claude)
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")

    # 1. Dry-run plans everything without executing or writing any files
    dry = kur.run_setup(
        str(state_dir),
        str(settings_path),
        dry_run=True,
        hooks_scope="project",
        project_dir=str(proj_dir),
        init_config=True,
    )
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["steps"]["mcp_agy"]["status"] == "would_configure"
    assert dry["steps"]["mcp_agy"]["command"] == [
        "agy",
        "mcp",
        "add",
        "baton",
        "--",
        "baton",
        "mcp",
        "--rol",
        "gemini",
    ]
    assert dry["steps"]["mcp_claude"]["status"] == "would_configure"
    assert dry["steps"]["mcp_claude"]["command"] == [
        "claude",
        "mcp",
        "add",
        "-s",
        "user",
        "baton",
        "--",
        "baton",
        "mcp",
        "--rol",
        "claude",
    ]
    assert dry["steps"]["hooks"]["status"] == "would_install"
    assert dry["steps"]["config"]["status"] == "would_create"
    assert not agy_log.exists()
    assert not claude_log.exists()
    assert not (proj_dir / ".baton.json").exists()
    assert not (proj_dir / ".claude" / "settings.local.json").exists()
    assert settings_path.read_text(encoding="utf-8") == original_settings_text

    # Bilingual report formatting check
    monkeypatch.setenv("AJAN_DIL", "en")
    rep_en = kur.format_setup_report(dry)
    assert "dry-run" in rep_en.lower()
    assert "mcp_agy" in rep_en
    assert "mcp_claude" in rep_en
    monkeypatch.setenv("AJAN_DIL", "tr")
    rep_tr = kur.format_setup_report(dry)
    assert "önizleme" in rep_tr.lower()
    assert "mcp_agy" in rep_tr

    # 2. Real setup registers both MCP servers, installs project hooks, creates starter .baton.json
    real = kur.run_setup(
        str(state_dir),
        str(settings_path),
        dry_run=False,
        hooks_scope="project",
        project_dir=str(proj_dir),
        init_config=True,
    )
    assert real["ok"] is True
    assert real["dry_run"] is False
    assert real["steps"]["mcp_agy"]["status"] == "configured"
    assert real["steps"]["mcp_claude"]["status"] == "configured"
    assert real["steps"]["hooks"]["status"] == "installed"
    assert real["steps"]["config"]["status"] == "created"
    assert real["doktor"]["mcp_agy"]["registered"] is True
    assert real["doktor"]["mcp_agy"]["ok"] is True
    assert real["doktor"]["mcp_claude"]["registered"] is True
    assert real["doktor"]["mcp_claude"]["ok"] is True

    # Verify exact arguments sent to fake scripts
    agy_calls = [
        json.loads(line)
        for line in agy_log.read_text(encoding="utf-8").splitlines()
    ]
    claude_calls = [
        json.loads(line)
        for line in claude_log.read_text(encoding="utf-8").splitlines()
    ]
    assert agy_calls == [
        ["mcp", "add", "baton", "--", "baton", "mcp", "--rol", "gemini"]
    ]
    assert claude_calls == [
        [
            "mcp",
            "add",
            "-s",
            "user",
            "baton",
            "--",
            "baton",
            "mcp",
            "--rol",
            "claude",
        ]
    ]

    # Verify project hooks installed
    hooks_path = hooks.resolve_settings_path("project", project_dir=str(proj_dir))
    hst = hooks.status_hooks(hooks_path)
    assert hst["all_installed"] is True

    # Verify starter .baton.json contents & validity & absence of yaz/komut
    cfg_file = proj_dir / ".baton.json"
    assert cfg_file.is_file()
    cfg_raw = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert cfg_raw == kur.STARTER_CONFIG
    assert "yaz" not in cfg_raw and "komut" not in cfg_raw
    _, validated = yapilandirma.load_config_file(str(cfg_file))
    assert validated["model"] == "neon"

    # Verify settings.json permissions remain 100% untouched
    assert settings_path.read_text(encoding="utf-8") == original_settings_text

    # 3. Customize .baton.json and verify idempotency + non-overwrite on second run
    custom_cfg = {"model": "flash", "worktree": False}
    cfg_file.write_text(json.dumps(custom_cfg, indent=2) + "\n", encoding="utf-8")

    dry_again = kur.run_setup(
        str(state_dir),
        str(settings_path),
        dry_run=True,
        hooks_scope="project",
        project_dir=str(proj_dir),
        init_config=True,
    )
    assert dry_again["ok"] is True
    assert dry_again["steps"]["mcp_agy"]["status"] == "already_ok"
    assert dry_again["steps"]["mcp_claude"]["status"] == "already_ok"
    assert dry_again["steps"]["hooks"]["status"] == "already_ok"
    assert dry_again["steps"]["config"]["status"] == "already_exists"

    real_again = kur.run_setup(
        str(state_dir),
        str(settings_path),
        dry_run=False,
        hooks_scope="project",
        project_dir=str(proj_dir),
        init_config=True,
    )
    assert real_again["ok"] is True
    assert real_again["steps"]["mcp_agy"]["status"] == "already_ok"
    assert real_again["steps"]["mcp_claude"]["status"] == "already_ok"
    assert real_again["steps"]["hooks"]["status"] == "installed"
    assert real_again["steps"]["config"]["status"] == "already_exists"
    # MCP commands must NOT have been re-run
    assert len(agy_log.read_text(encoding="utf-8").splitlines()) == 1
    assert len(claude_log.read_text(encoding="utf-8").splitlines()) == 1
    # Existing .baton.json must NOT have been overwritten
    assert json.loads(cfg_file.read_text(encoding="utf-8")) == custom_cfg
    # settings.json permissions still byte-for-byte untouched
    assert settings_path.read_text(encoding="utf-8") == original_settings_text


def test_kur_missing_binaries_failure_and_cmd_kur(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": []}}), encoding="utf-8"
    )

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_AYAR", str(settings_path))
    monkeypatch.setenv("AJAN_AGY", str(tmp_path / "missing_agy"))
    monkeypatch.setenv("AJAN_CLAUDE", str(tmp_path / "missing_claude"))
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")

    res = kur.run_setup(str(state_dir), str(settings_path))
    assert res["ok"] is True
    assert res["steps"]["mcp_agy"]["status"] == "skipped_missing_binary"
    assert res["steps"]["mcp_claude"]["status"] == "skipped_missing_binary"
    assert res["steps"]["hooks"]["status"] == "skipped"
    assert res["steps"]["config"]["status"] == "skipped"

    # cmd_kur JSON exit 0
    with pytest.raises(SystemExit) as exc_ok:
        kur.cmd_kur(
            argparse.Namespace(
                onizle=True, hooks=None, config=False, dizin=None, json=True
            )
        )
    assert exc_ok.value.code == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["ok"] is True
    assert parsed["dry_run"] is True

    # Failing agy mcp add -> status="failed", ok=False, cmd_kur exits 1
    fail_log = tmp_path / "fail_agy.log"
    fail_agy = _make_fake_agy(tmp_path / "fail_bin", fail_log, fail_mcp_add=True)
    monkeypatch.setenv("AJAN_AGY", fail_agy)
    with pytest.raises(SystemExit) as exc_fail:
        kur.cmd_kur(
            argparse.Namespace(
                onizle=False, hooks=None, config=False, dizin=None, json=False
            )
        )
    assert exc_fail.value.code == 1
    out_txt = capsys.readouterr().out
    assert "[ERR] mcp_agy:" in out_txt

    # --hooks user installs into $HOME/.claude/settings.json without touching Gemini settings.json
    monkeypatch.setenv("AJAN_AGY", str(tmp_path / "missing_agy"))
    before_settings = settings_path.read_text(encoding="utf-8")
    res_user_hooks = kur.run_setup(
        str(state_dir), str(settings_path), dry_run=False, hooks_scope="user"
    )
    assert res_user_hooks["ok"] is True
    assert res_user_hooks["steps"]["hooks"]["status"] == "installed"
    user_hooks_path = hooks.resolve_settings_path("user")
    assert hooks.status_hooks(user_hooks_path)["all_installed"] is True
    assert settings_path.read_text(encoding="utf-8") == before_settings


# ---------------------------------------------------------------------------
# 2. doktor.py tests (baton doktor --duzelt / --fix)
# ---------------------------------------------------------------------------


def test_doktor_fix_dry_run_and_real_maintenance(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    calls_log = tmp_path / "agy_calls.log"
    fake_agy = _make_fake_agy(tmp_path / "bin", calls_log)

    # Legacy unsandboxed(...) rules in BOTH settings.json and ~/.gemini/config/config.json
    settings_path = tmp_path / "settings.json"
    settings_initial = {
        "theme": "dark",
        "permissions": {
            "allow": [
                "command(pytest)",
                "write_file(/tmp/safe_dir)",
                "unsandboxed(command(make))",
            ],
            "ask": ["unsandboxed(write_file(/tmp/old))"],
        },
    }
    settings_path.write_text(
        json.dumps(settings_initial, indent=2) + "\n", encoding="utf-8"
    )
    agy_cfg_path = fake_home / ".gemini" / "config" / "config.json"
    agy_cfg_path.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg_initial = {
        "permissions": {
            "deny": ["command(rm -rf)", "unsandboxed(command(rm))"],
        }
    }
    agy_cfg_path.write_text(
        json.dumps(agy_cfg_initial, indent=2) + "\n", encoding="utf-8"
    )

    # Stale models_cache.json (>24h old)
    cache_path = state_dir / katalog.MODELS_CACHE_FILENAME
    cache_path.write_text(
        json.dumps(
            {
                "fetched_at": time.time() - (30 * 3600),
                "models": [{"id": "gemini-4-neon-xhigh", "ad": "Old Neon"}],
            }
        ),
        encoding="utf-8",
    )

    # Set up kopru.db:
    # - 1 answered question whose mirror rows (soru:% and yanit:%) were left unread (okundu=0)
    # - 1 normal non-Q&A unread message (must stay unread!)
    # - 1 orphaned pending question for a finished task (dead_task)
    # - 1 live pending question for a running task (live_task with current PID)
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

    q_closed = baton_kopru.soru_ac(db_path, etiket="dead_task", soru="Already answered?")
    baton_kopru.soru_yanitla(db_path, yanit="Yes", soru_id=q_closed["id"])
    # Simulate legacy unread mirrors for the closed Q&A
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE mesajlar SET okundu = 0 WHERE konu IN (?, ?)",
            (f"soru:{q_closed['id']}", f"yanit:{q_closed['id']}"),
        )
        conn.commit()
    finally:
        conn.close()

    normal_msg = baton_kopru.mesaj_gonder(
        db_path,
        gonderen="claude",
        alici="gemini",
        icerik="Keep this unread",
        konu="not",
    )
    q_orphan = baton_kopru.soru_ac(db_path, etiket="dead_task", soru="Orphan pending?")
    q_live = baton_kopru.soru_ac(db_path, etiket="live_task", soru="Live pending?")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")
    monkeypatch.setenv("AJAN_DIL", "en")

    # 1. Dry-run without clean_legacy_rules -> reports counts & plans, mutates NOTHING
    dry_res = doktor.run_doktor_fix(
        str(state_dir), str(settings_path), dry_run=True, clean_legacy_rules=False
    )
    assert dry_res["ok"] is True
    assert dry_res["dry_run"] is True
    assert dry_res["closed_mirrors_marked"] == 2
    assert dry_res["orphaned_questions_cancelled"] == 1
    assert dry_res["models_cache_refreshed"] is False
    assert dry_res["models_cache_status"] == "would_refresh"
    assert dry_res["legacy_rules_cleaned"] == []
    assert not calls_log.exists()
    # DB and files untouched
    assert len(baton_kopru.bekleyen_sorulari_getir(db_path)) == 2
    assert not list(tmp_path.glob("settings.json.bak-*"))
    assert json.loads(settings_path.read_text(encoding="utf-8")) == settings_initial

    # 2. Dry-run WITH clean_legacy_rules=True -> previews legacy removals without writing/backing up
    dry_leg = doktor.run_doktor_fix(
        str(state_dir), str(settings_path), dry_run=True, clean_legacy_rules=True
    )
    assert len(dry_leg["legacy_rules_cleaned"]) == 2
    assert all(x["status"] == "would_clean" for x in dry_leg["legacy_rules_cleaned"])
    assert all(x["backup"] is None for x in dry_leg["legacy_rules_cleaned"])
    assert not list(tmp_path.glob("settings.json.bak-*"))
    assert json.loads(settings_path.read_text(encoding="utf-8")) == settings_initial

    # 3. Real fix WITHOUT clean_legacy_rules -> fixes DB & refreshes cache, leaves legacy rules untouched
    fix_res = doktor.run_doktor_fix(
        str(state_dir), str(settings_path), dry_run=False, clean_legacy_rules=False
    )
    assert fix_res["ok"] is True
    assert fix_res["dry_run"] is False
    assert fix_res["closed_mirrors_marked"] == 2
    assert fix_res["orphaned_questions_cancelled"] == 1
    assert fix_res["models_cache_refreshed"] is True
    assert fix_res["models_cache_status"] == "refreshed"
    assert fix_res["models_cache_count"] == 2
    assert fix_res["legacy_rules_cleaned"] == []
    assert fix_res["doktor"]["agy"]["cache_stale"] is False
    assert fix_res["doktor"]["agy"]["cached_models"] == 2
    assert fix_res["doktor"]["kopru_db"]["orphaned_questions"] == []
    assert fix_res["doktor"]["kopru_db"]["pending_questions"] == 1
    assert len(fix_res["doktor"]["legacy_unsandboxed_rules"]) == 2

    # Check DB state precisely:
    # - closed Q&A mirrors are read (okundu=1)
    # - orphaned question is 'iptal' and its mirror is read (okundu=1)
    # - live question is STILL 'bekliyor' and its mirror is STILL unread (okundu=0)
    # - unrelated normal message is STILL unread (okundu=0)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        q_rows = {
            r["id"]: r["durum"]
            for r in conn.execute("SELECT id, durum FROM sorular").fetchall()
        }
        assert q_rows[q_closed["id"]] == "yanitlandi"
        assert q_rows[q_orphan["id"]] == "iptal"
        assert q_rows[q_live["id"]] == "bekliyor"

        m_by_konu = {
            r["konu"]: int(r["okundu"])
            for r in conn.execute("SELECT konu, okundu FROM mesajlar").fetchall()
        }
        assert m_by_konu[f"soru:{q_closed['id']}"] == 1
        assert m_by_konu[f"yanit:{q_closed['id']}"] == 1
        assert m_by_konu[f"soru:{q_orphan['id']}"] == 1
        assert m_by_konu[f"soru:{q_live['id']}"] == 0

        normal_row = conn.execute(
            "SELECT okundu FROM mesajlar WHERE id = ?", (normal_msg["id"],)
        ).fetchone()
        assert int(normal_row["okundu"]) == 0
    finally:
        conn.close()

    # Legacy config files MUST NOT have been touched yet
    assert json.loads(settings_path.read_text(encoding="utf-8")) == settings_initial
    assert json.loads(agy_cfg_path.read_text(encoding="utf-8")) == agy_cfg_initial
    assert not list(tmp_path.glob("settings.json.bak-*"))

    # 4. Real fix WITH clean_legacy_rules=True -> cleans legacy rules with backup, keeps valid rules, idempotent on DB/cache
    calls_before = len(calls_log.read_text(encoding="utf-8").splitlines())
    fix_leg = doktor.run_doktor_fix(
        str(state_dir), str(settings_path), dry_run=False, clean_legacy_rules=True
    )
    assert fix_leg["ok"] is True
    assert fix_leg["closed_mirrors_marked"] == 0
    assert fix_leg["orphaned_questions_cancelled"] == 0
    assert fix_leg["models_cache_refreshed"] is False
    assert fix_leg["models_cache_status"] == "fresh"
    # Must NOT have re-invoked agy models since cache is already fresh
    assert len(calls_log.read_text(encoding="utf-8").splitlines()) == calls_before

    cleaned = fix_leg["legacy_rules_cleaned"]
    assert len(cleaned) == 2
    by_path = {c["path"]: c for c in cleaned}
    assert set(by_path.keys()) == {str(settings_path), str(agy_cfg_path)}

    st_entry = by_path[str(settings_path)]
    assert st_entry["status"] == "cleaned"
    assert st_entry["backup"] and os.path.isfile(st_entry["backup"])
    assert set(st_entry["removed_rules"]) == {
        "unsandboxed(command(make))",
        "unsandboxed(write_file(/tmp/old))",
    }
    # Backup retains original file contents
    with open(st_entry["backup"], "r", encoding="utf-8") as bf:
        assert json.load(bf) == settings_initial
    # Updated settings.json preserves all non-legacy keys/rules and adds NO new rules
    updated_settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert updated_settings == {
        "theme": "dark",
        "permissions": {
            "allow": ["command(pytest)", "write_file(/tmp/safe_dir)"],
            "ask": [],
        },
    }

    cfg_entry = by_path[str(agy_cfg_path)]
    assert cfg_entry["status"] == "cleaned"
    assert cfg_entry["backup"] and os.path.isfile(cfg_entry["backup"])
    assert cfg_entry["removed_rules"] == ["unsandboxed(command(rm))"]
    assert json.loads(agy_cfg_path.read_text(encoding="utf-8")) == {
        "permissions": {"deny": ["command(rm -rf)"]}
    }

    assert fix_leg["doktor"]["legacy_unsandboxed_rules"] == []
    assert fix_leg["doktor"]["kopru_db"]["pending_questions"] == 1
    assert fix_leg["doktor"]["ok"] is True


def test_cmd_doktor_duzelt_json_text_and_corrupt_db_safety(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": ["command(pytest)"]}}),
        encoding="utf-8",
    )
    calls_log = tmp_path / "agy_calls.log"
    fake_agy = _make_fake_agy(tmp_path / "bin", calls_log)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_AYAR", str(settings_path))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")

    # 1. cmd_doktor --duzelt --onizle --json exits 0
    with pytest.raises(SystemExit) as exc1:
        doktor.cmd_doktor(
            argparse.Namespace(
                duzelt=True,
                onizle=True,
                eski_kurallari_temizle=False,
                json=True,
            )
        )
    assert exc1.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert payload["models_cache_status"] == "would_refresh"

    # 2. cmd_doktor --duzelt human summary in TR & EN
    monkeypatch.setenv("AJAN_DIL", "tr")
    with pytest.raises(SystemExit) as exc2:
        doktor.cmd_doktor(
            argparse.Namespace(
                duzelt=True,
                onizle=False,
                eski_kurallari_temizle=False,
                json=False,
            )
        )
    assert exc2.value.code == 0
    out_tr = capsys.readouterr().out
    assert "Doktor Düzeltme" in out_tr
    assert "yenilendi" in out_tr

    # 3. Corrupt kopru.db is safely skipped (no crash) and cmd_doktor exits 1
    corrupt_state = tmp_path / "corrupt_state"
    corrupt_state.mkdir()
    (corrupt_state / "kopru.db").write_bytes(b"CORRUPT_SQLITE_BYTES")
    monkeypatch.setenv("AJAN_DIZIN", str(corrupt_state))
    monkeypatch.setenv("AJAN_DIL", "en")
    with pytest.raises(SystemExit) as exc3:
        doktor.cmd_doktor(
            argparse.Namespace(
                duzelt=True,
                onizle=False,
                eski_kurallari_temizle=False,
                json=False,
            )
        )
    assert exc3.value.code == 1
    out_en = capsys.readouterr().out
    assert "Doktor Fix" in out_en
    assert "ERR" in out_en
