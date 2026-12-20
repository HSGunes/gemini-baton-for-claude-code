"""Paket C testleri: eklenti modernizasyonu, baton incele, --maks-token ve tur checkpoint'leri."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from typing import Any

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _setup_env(base_dir: Any) -> tuple[dict[str, str], Any, Any]:
    state_dir = base_dir / "state"
    settings_path = base_dir / "settings.json"
    state_dir.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps({"permissions": {"allow": []}}), encoding="utf-8"
    )

    fake_agy = base_dir / "fake_agy.py"
    fake_agy.write_text(
        """#!/usr/bin/env python3
import json, os, time
mode = os.environ.get("FAKE_AGY_MODE", "success")
print(json.dumps({"event": "init", "conversation_id": "conv-c-1", "init": {"model": "test"}}), flush=True)
if mode == "token_heavy":
    print(json.dumps({
        "event": "step_update",
        "step_update": {
            "conversation_id": "conv-c-1",
            "step_index": 1,
            "step_type": "tool",
            "tool_name": "read_file",
            "usage": {"input_tokens": 600, "output_tokens": 700, "total_tokens": 1300},
        },
    }), flush=True)
    time.sleep(5)
elif mode == "wt_round":
    # Çalışma dizinindeki worktree'yi bul (AJAN_TEST_WT)
    wt = os.environ.get("AJAN_TEST_WT", "")
    marker = os.environ.get("AJAN_TEST_ROUND", "1")
    if wt:
        target = os.path.join(wt, "app.py")
        with open(target, "w", encoding="utf-8") as f:
            f.write(f"VERSION = {marker}\\n")
        if marker == "1":
            with open(os.path.join(wt, "r1_note.txt"), "w", encoding="utf-8") as f:
                f.write("round 1 untracked\\n")
        else:
            with open(os.path.join(wt, "r2_extra.txt"), "w", encoding="utf-8") as f:
                f.write("round 2 extra\\n")
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": "conv-c-1",
        "status": "SUCCESS",
        "response": json.dumps({
            "ozet": "Tamam",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": True,
        }),
        "duration_seconds": 0.1,
    },
}), flush=True)
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    env = dict(os.environ)
    env["AJAN_DIZIN"] = str(state_dir)
    env["AJAN_AYAR"] = str(settings_path)
    env["AJAN_AGY"] = str(fake_agy)
    env["AJAN_DIL"] = "tr"
    for k in ("BATON_DEPTH", "AJAN_KOPRU", "AJAN_KOPRU_DB", "AJAN_YAPILANDIRMA", "AJAN_CONFIG"):
        env.pop(k, None)
    return env, state_dir, settings_path


def _run_baton(
    args: list[str], env: dict[str, str], cwd: Any = None, timeout: float = 25.0
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, AJAN_PY, *args],
        env=env,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _init_repo(repo: Any) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("VERSION = 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_plugin_modernization_and_examples() -> None:
    """Yeni plugin komutları, agent frontmatter alanları ve örnek şablonlar geçerli olmalı."""
    plugin_dir = os.path.join(REPO_ROOT, "plugins", "baton-relay")
    manifest = json.loads(
        open(os.path.join(plugin_dir, ".claude-plugin", "plugin.json"), encoding="utf-8").read()
    )
    assert "./commands/durum.md" in manifest["commands"]
    assert "./commands/karsit-incele.md" in manifest["commands"]
    assert os.path.isfile(os.path.join(plugin_dir, "commands", "durum.md"))
    assert os.path.isfile(os.path.join(plugin_dir, "commands", "karsit-incele.md"))

    agent_md = open(os.path.join(plugin_dir, "agents", "ajan-yonetici.md"), encoding="utf-8").read()
    assert "disallowedTools: Edit, NotebookEdit" in agent_md
    assert "maxTurns: 25" in agent_md
    assert "effort: medium" in agent_md
    assert "baton diff TAG --stat --denetle" in agent_md

    assert os.path.isfile(os.path.join(REPO_ROOT, "examples", "TASK_EXAMPLE.en.md"))
    assert os.path.isfile(os.path.join(REPO_ROOT, "examples", "REVIEW_EXAMPLE.md"))
    ex_cfg = json.loads(
        open(os.path.join(REPO_ROOT, "examples", "baton.example.json"), encoding="utf-8").read()
    )
    assert ex_cfg["maks_token"] > 0
    assert ex_cfg["worktree"] is True


def test_baton_incele_no_changes_invalid_ref_and_readonly_review(tmp_path: Any) -> None:
    """baton incele temiz depoda 0, geçersiz ref'te 1, diff varsa salt-okunur serbest inceleme açmalı."""
    env, state_dir, _ = _setup_env(tmp_path / "inc")
    repo = tmp_path / "repo"
    _init_repo(repo)

    # 1. Temiz repo -> çıkış 0
    r_clean = _run_baton(["incele", "--dizin", str(repo)], env=env)
    assert r_clean.returncode == 0
    assert "değişiklik bulunamadı" in r_clean.stdout

    # 2. Geçersiz --base -> çıkış 1
    r_bad = _run_baton(["incele", "--dizin", str(repo), "--base", "nope-ref-xyz"], env=env)
    assert r_bad.returncode == 1
    assert "Geçersiz git referansı" in r_bad.stderr

    # 3. Gerçek değişiklik -> salt-okunur, serbest_cikti, sandbox görev başlatır
    (repo / "app.py").write_text("VERSION = 42\n", encoding="utf-8")
    r_rev = _run_baton(
        ["incele", "--dizin", str(repo), "--etiket", "rev1", "--odak", "security", "--bekle"],
        env=env,
    )
    assert r_rev.returncode == 0, r_rev.stderr
    meta = json.loads((state_dir / "rev1" / "meta.json").read_text(encoding="utf-8"))
    assert meta["yaz"] == []
    assert meta["sandbox"] is True
    assert meta["serbest_cikti"] is True
    gmd = (state_dir / "rev1" / "GEMINI.md").read_text(encoding="utf-8")
    assert "security" in gmd
    assert "VERSION = 42" in gmd


def test_live_token_budget_stops_run_and_classifies_error(tmp_path: Any) -> None:
    """--maks-token (CLI ve .baton.json) bütçe aşılınca görevi kesip token_butcesi olarak sınıflamalı."""
    env, state_dir, _ = _setup_env(tmp_path / "tok")
    env_heavy = dict(env, FAKE_AGY_MODE="token_heavy")

    # 1. CLI --maks-token 500
    r = _run_baton(["baslat", "tok_g", "-m", "Ağır iş", "--maks-token", "500", "--bekle"], env=env_heavy)
    assert r.returncode == 1
    meta = json.loads((state_dir / "tok_g" / "meta.json").read_text(encoding="utf-8"))
    assert meta["durum"] == "hata"
    assert "Token bütçesi" in (meta.get("hata") or "")

    r_stats = _run_baton(["istatistik", "--hatalar", "--json"], env=env)
    assert r_stats.returncode == 0
    stats = json.loads(r_stats.stdout)
    assert stats["hata_kategorileri"]["token_butcesi"] == 1

    # 2. Geçersiz --maks-token 0 -> çıkış 1
    r_bad = _run_baton(["baslat", "tok_bad", "-m", "x", "--maks-token", "0"], env=env)
    assert r_bad.returncode == 1

    # 3. .baton.json içinden maks_token devralma
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".baton.json").write_text(json.dumps({"maks_token": 400}), encoding="utf-8")
    r_cfg = _run_baton(["baslat", "tok_cfg", "-m", "Cfg iş", "--oku", str(proj), "--bekle"], env=env_heavy, cwd=proj)
    assert r_cfg.returncode == 1
    meta_cfg = json.loads((state_dir / "tok_cfg" / "meta.json").read_text(encoding="utf-8"))
    assert meta_cfg["maks_token"] == 400
    assert meta_cfg["durum"] == "hata"


def test_non_invasive_round_checkpoints_diff_tur_and_rollback(tmp_path: Any) -> None:
    """Worktree tur checkpoint'leri HEAD/index'i bozmadan diff --tur ve geri-al sağlamalı."""
    env, state_dir, _ = _setup_env(tmp_path / "cp")
    repo = tmp_path / "repo"
    _init_repo(repo)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    # Görevi --worktree --gecici-izin ile başlat (fake_agy yazacak)
    env_wt = dict(env, FAKE_AGY_MODE="wt_round", AJAN_TEST_ROUND="1")
    r1 = _run_baton(
        ["baslat", "cp_t", "-m", "R1", "--yaz", str(repo), "--worktree", "--gecici-izin"],
        env=env_wt,
    )
    assert r1.returncode == 0, r1.stderr
    # Bekçi tamamlanmadan önce worktree yolu meta'ya yazılmıştır; round 1'i sahte dosya düzenlemesiyle doğrula
    wt_path = state_dir / "cp_t" / "worktree"
    assert wt_path.is_dir()
    _run_baton(["bekle", "cp_t"], env=env_wt)

    # Tur 1 ve Tur 2 dosyalarını belirleyici biçimde oluşturup checkpoint mekanizmasını doğrula
    from baton import worktree as wt_mod

    meta = json.loads((state_dir / "cp_t" / "meta.json").read_text(encoding="utf-8"))
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=wt_path, text=True).strip() == base_sha

    (wt_path / "app.py").write_text("VERSION = 1\n", encoding="utf-8")
    (wt_path / "r1_note.txt").write_text("round 1 untracked\n", encoding="utf-8")
    cp1 = wt_mod.create_round_checkpoint(str(wt_path), "cp_t", 1, base_sha)
    assert cp1 is not None
    # Untracked dosya hâlâ untracked kalmalı!
    porcelain1 = subprocess.check_output(["git", "status", "--porcelain"], cwd=wt_path, text=True)
    assert "?? r1_note.txt" in porcelain1
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=wt_path, text=True).strip() == base_sha

    (wt_path / "app.py").write_text("VERSION = 2\n", encoding="utf-8")
    (wt_path / "r2_extra.txt").write_text("round 2 extra\n", encoding="utf-8")
    cp2 = wt_mod.create_round_checkpoint(str(wt_path), "cp_t", 2, cp1["sha"])
    assert cp2 is not None

    meta["checkpoints"] = [cp1, cp2]
    (state_dir / "cp_t" / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    # baton diff --tur 1 / --tur 2
    r_d1 = _run_baton(["diff", "cp_t", "--tur", "1"], env=env)
    assert r_d1.returncode == 0, r_d1.stderr
    assert "VERSION = 1" in r_d1.stdout
    assert "r1_note.txt" in r_d1.stdout

    r_d2 = _run_baton(["diff", "cp_t", "--tur", "2"], env=env)
    assert r_d2.returncode == 0, r_d2.stderr
    assert "VERSION = 2" in r_d2.stdout
    assert "r2_extra.txt" in r_d2.stdout

    # baton geri-al --tur 1 -> app.py VERSION=1, r1_note.txt korunur (untracked), r2_extra.txt silinir
    r_rb = _run_baton(["geri-al", "cp_t", "--tur", "1"], env=env)
    assert r_rb.returncode == 0, r_rb.stderr
    assert (wt_path / "app.py").read_text(encoding="utf-8") == "VERSION = 1\n"
    assert (wt_path / "r1_note.txt").is_file()
    assert not (wt_path / "r2_extra.txt").exists()
    porcelain_after = subprocess.check_output(["git", "status", "--porcelain"], cwd=wt_path, text=True)
    assert "?? r1_note.txt" in porcelain_after
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=wt_path, text=True).strip() == base_sha
