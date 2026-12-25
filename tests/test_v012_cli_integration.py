"""End-to-end CLI integration tests for v0.12.0 features (kur, doktor --duzelt, gecmis, disari-aktar, sablon)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from typing import Any

from baton import ortam
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


def _make_fake_agy(bin_dir: Any) -> str:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "fake_agy.py"
    script.write_text(
        """#!/usr/bin/env python3
import json, sys
if len(sys.argv) >= 2 and sys.argv[1] == "mcp":
    print("mcp added ok")
    sys.exit(0)
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    print("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)")
    sys.exit(0)
print(json.dumps({"event": "init", "conversation_id": "conv-v012-1", "init": {"model": "test"}}), flush=True)
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": "conv-v012-1",
        "status": "SUCCESS",
        "response": "Review complete.",
        "duration_seconds": 0.1,
    },
}), flush=True)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def _run(args: list[str], env: dict[str, str], cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, AJAN_PY, *args],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=25.0,
    )


def test_v012_cli_kur_doktor_fix_gecmis_export_and_sablon_end_to_end(
    tmp_path: Any,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "app.py").write_text("X = 1\n", encoding="utf-8")
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": []}}), encoding="utf-8")
    fake_agy = _make_fake_agy(tmp_path / "bin")

    env = dict(os.environ)
    env.update(
        {
            "HOME": str(fake_home),
            "AJAN_DIZIN": str(state),
            "AJAN_AYAR": str(settings),
            "AJAN_AGY": fake_agy,
            "AJAN_CLAUDE": "/nonexistent/claude_v012",
            "AJAN_DIL": "tr",
            "AJAN_KOTA_KAPALI": "1",
            "AJAN_YAPILANDIRMA": "0",
        }
    )
    env.pop("BATON_DEPTH", None)

    # 1. baton kur --onizle --config --dizin PROJ --json
    r_kur_dry = _run(
        ["kur", "--onizle", "--config", "--dizin", str(proj), "--json"],
        env=env,
    )
    assert r_kur_dry.returncode == 0, r_kur_dry.stderr
    d_kur = json.loads(r_kur_dry.stdout)
    assert d_kur["dry_run"] is True
    assert d_kur["steps"]["config"]["status"] == "would_create"
    assert not (proj / ".baton.json").exists()

    # Real setup with --config creates .baton.json without touching settings.json permissions
    r_kur = _run(
        ["setup", "--config", "--dizin", str(proj), "--json"],
        env=dict(env, AJAN_DIL="en"),
    )
    assert r_kur.returncode == 0, r_kur.stderr
    assert (proj / ".baton.json").is_file()
    assert json.loads(settings.read_text(encoding="utf-8")) == {"permissions": {"allow": []}}

    # 2. baton sablon liste / goster + baslat --sablon review
    r_tpl_list = _run(["sablon", "liste", "--json"], env=env)
    assert r_tpl_list.returncode == 0, r_tpl_list.stderr
    tpl_names = {t["ad"] for t in json.loads(r_tpl_list.stdout)}
    assert {"incele", "hata-avla", "test-yaz", "belge"}.issubset(tpl_names)

    r_tpl_show = _run(["templates", "show", "review"], env=dict(env, AJAN_DIL="en"))
    assert r_tpl_show.returncode == 0, r_tpl_show.stderr
    assert "file:line" in r_tpl_show.stdout.lower()

    # Invalid template name rejected cleanly before creating task dir
    r_tpl_bad = _run(
        ["baslat", "bad_tpl", "--sablon", "../escape", "-m", "hi", "--oku", str(proj)],
        env=env,
    )
    assert r_tpl_bad.returncode == 1
    assert not (state / "bad_tpl").exists()

    # Valid --sablon review applies template + default_freeform + read-only
    r_start = _run(
        [
            "baslat",
            "rev_v012",
            "--sablon",
            "review",
            "-m",
            "Check app.py for subtle bugs",
            "--oku",
            str(proj),
            "--bekle",
        ],
        env=dict(env, AJAN_DIL="en"),
    )
    assert r_start.returncode == 0, r_start.stderr
    meta_rev = ortam.load_meta(str(state / "rev_v012"))
    assert meta_rev is not None
    assert meta_rev["yaz"] == []
    assert meta_rev["serbest_cikti"] is True
    gmd_rev = (state / "rev_v012" / "GEMINI.md").read_text(encoding="utf-8")
    assert "Check app.py for subtle bugs" in gmd_rev

    # 3. baton gecmis & disari-aktar (including --anonim CSV & MD)
    r_hist = _run(["gecmis", "--ara", "subtle bugs", "--json"], env=env)
    assert r_hist.returncode == 0, r_hist.stderr
    hist_rows = json.loads(r_hist.stdout)
    assert len(hist_rows) == 1 and hist_rows[0]["etiket"] == "rev_v012"

    csv_out = tmp_path / "out" / "telemetry.csv"
    r_exp = _run(
        ["disari-aktar", "--format", "csv", "--anonim", "-o", str(csv_out)],
        env=env,
    )
    assert r_exp.returncode == 0, r_exp.stderr
    csv_txt = csv_out.read_text(encoding="utf-8")
    assert "task-001" in csv_txt
    assert "rev_v012" not in csv_txt

    r_exp_md = _run(["export", "--format", "md", "--anonim"], env=dict(env, AJAN_DIL="en"))
    assert r_exp_md.returncode == 0, r_exp_md.stderr
    assert "task-001" in r_exp_md.stdout
    assert "rev_v012" not in r_exp_md.stdout

    # 4. baton doktor --duzelt cancels orphaned question & cleans mirrors
    db_path = baton_kopru.get_kopru_db_path(str(state))
    baton_kopru.soru_ac(db_path, etiket="rev_v012", soru="Orphaned Q?")
    r_fix = _run(["doktor", "--duzelt", "--json"], env=env)
    assert r_fix.returncode == 0, r_fix.stderr
    fix_data = json.loads(r_fix.stdout)
    assert fix_data["orphaned_questions_cancelled"] == 1
    assert fix_data["doktor"]["kopru_db"]["pending_questions"] == 0
