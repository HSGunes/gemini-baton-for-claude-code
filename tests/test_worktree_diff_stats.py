"""Tests for baton/ modular facade, --worktree isolation, diff, istatistik, and izle --tumu."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from typing import Any

import pytest

import ajan
import baton
from baton import (
    bekci,
    cli,
    doktor,
    istatistik,
    izinler,
    katalog,
    mesajlar,
    ortam,
    rapor,
    worktree,
)
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


def _run_baton(
    args: list[str], env: dict[str, str], cwd: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, AJAN_PY, *args],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=15.0,
    )


def _init_git_repo(repo_dir: Any) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
        check=True,
        capture_output=True,
    )
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo_dir / "other.py").write_text("OTHER = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "initial"],
        check=True,
        capture_output=True,
    )
    return str(repo_dir)


def _make_fake_agy(bin_dir: Any) -> str:
    script = bin_dir / "fake_agy_wt.py"
    script.write_text(
        """#!/usr/bin/env python3
import json, os, sys, time
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    sys.stdout.write("gemini-4-neon-xhigh\\tGemini 4 Neon (XHigh)\\n")
    sys.exit(0)
conv_id = "conv-wt-1"
print(json.dumps({"event": "init", "conversation_id": conv_id, "init": {"model": "test"}}), flush=True)
if os.environ.get("FAKE_AGY_SLEEP"):
    time.sleep(float(os.environ["FAKE_AGY_SLEEP"]))
edit_rel = os.environ.get("FAKE_EDIT_REL")
if edit_rel:
    add_dirs = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == "--add-dir" and i + 1 < len(sys.argv)]
    if add_dirs:
        target = os.path.join(add_dirs[0], edit_rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            f.write(os.environ.get("FAKE_EDIT_CONTENT", "VALUE = 2\\n"))
        print(json.dumps({
            "event": "step_update",
            "step_update": {
                "conversation_id": conv_id,
                "step_index": 1,
                "state": "DONE",
                "step_type": "tool",
                "tool_name": "write_file",
                "tool_info": {"parameters": {"Path": target}},
                "usage": {"input_tokens": 50, "output_tokens": 20, "total_tokens": 70},
            },
        }), flush=True)
resp = json.dumps({
    "ozet": "ok",
    "degisen_dosyalar": [],
    "calistirilan_testler": [],
    "acik_konular": [],
    "basarili": True,
})
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": conv_id,
        "status": "SUCCESS",
        "response": resp,
        "duration_seconds": 0.5,
        "usage": {"input_tokens": 100, "output_tokens": 40, "total_tokens": 140},
    },
}), flush=True)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def _setup_env(tmp_path: Any, allow_rules: list[str] | None = None) -> tuple[dict[str, str], Any, Any]:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": allow_rules or []}}),
        encoding="utf-8",
    )
    agy_bin = _make_fake_agy(tmp_path)
    env = os.environ.copy()
    env.update(
        {
            "AJAN_DIZIN": str(state_dir),
            "AJAN_AYAR": str(settings_path),
            "AJAN_AGY": agy_bin,
            "AJAN_DIL": "tr",
            "AJAN_KOPRU": "0",
        }
    )
    return env, state_dir, settings_path


def test_baton_package_facade_and_monkeypatch_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert baton.__version__
    for mod in (bekci, cli, doktor, istatistik, izinler, katalog, mesajlar, ortam, rapor, worktree):
        assert mod is not None
    assert ajan._CATALOG_MEMO is katalog._CATALOG_MEMO
    assert ajan.MESSAGES is mesajlar.MESSAGES

    orig_fn = ortam.is_pid_alive
    sentinel = lambda pid: False  # noqa: E731
    monkeypatch.setattr(ajan, "is_pid_alive", sentinel)
    assert ortam.is_pid_alive is sentinel
    monkeypatch.undo()
    assert ortam.is_pid_alive is orig_fn


def test_worktree_lifecycle_permissions_parallel_dogrula_and_cleanup(
    tmp_path: Any,
) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    non_git = tmp_path / "not_a_git_dir"
    non_git.mkdir()

    # 1. Non-git directory fails cleanly in TR and EN
    env_ng, _, _ = _setup_env(tmp_path / "ng", allow_rules=[f"write_file({non_git})"])
    for lang, expected in (("tr", "git deposu"), ("en", "git repository")):
        r_ng = _run_baton(
            ["baslat", "wt_ng", "-m", "hi", "--yaz", str(non_git), "--worktree"],
            env=dict(env_ng, AJAN_DIL=lang),
            cwd=str(non_git),
        )
        assert r_ng.returncode == 1
        assert expected in r_ng.stderr.lower()

    # 2. Missing write permission on original --yaz still returns exit 2
    env_no_perm, state_dir, settings_path = _setup_env(tmp_path / "wt", allow_rules=[])
    r_denied = _run_baton(
        ["baslat", "wt_perm", "-m", "hi", "--yaz", repo, "--worktree"],
        env=env_no_perm,
        cwd=repo,
    )
    assert r_denied.returncode == 2

    # 3. Grant permission on repo; launch two parallel --worktree tasks
    settings_path.write_text(
        json.dumps({"permissions": {"allow": [f"write_file({repo})"]}}),
        encoding="utf-8",
    )
    env_ok = dict(env_no_perm, FAKE_EDIT_REL="app.py", FAKE_EDIT_CONTENT="VALUE = 42\n")
    r1 = _run_baton(
        ["baslat", "wt_one", "-m", "edit", "--yaz", repo, "--worktree", "feat/wt-one", "--bekle"],
        env=env_ok,
        cwd=repo,
    )
    assert r1.returncode == 0, r1.stderr
    assert "Uyarı:" not in r1.stderr
    meta1 = ajan.load_meta(str(state_dir / "wt_one"))
    assert meta1 is not None
    wt1 = meta1["worktree_path"]
    assert meta1["worktree_branch"] == "feat/wt-one"
    assert os.path.isdir(wt1)
    assert meta1["yaz"] == [wt1]
    assert meta1["orijinal_yaz"] == [os.path.abspath(repo)]
    assert meta1["oturum_ayarlari"] and os.path.isfile(meta1["oturum_ayarlari"])

    # Original settings.json must NOT be polluted with the temp worktree path
    saved_allow = json.loads(settings_path.read_text(encoding="utf-8"))["permissions"]["allow"]
    assert saved_allow == [f"write_file({repo})"]

    # Main checkout stays untouched while worktree contains the edit
    assert (tmp_path / "repo" / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert open(os.path.join(wt1, "app.py"), encoding="utf-8").read() == "VALUE = 42\n"

    # Second task with auto branch name & concurrent overlap check produces no overlap warning
    env_sleep = dict(env_no_perm, FAKE_AGY_SLEEP="0.8")
    r2 = _run_baton(
        ["baslat", "wt_two", "-m", "sleep", "--yaz", repo, "--worktree"],
        env=env_sleep,
        cwd=repo,
    )
    assert r2.returncode == 0, r2.stderr
    r3 = _run_baton(
        ["baslat", "wt_three", "-m", "parallel", "--yaz", repo, "--worktree", "--bekle"],
        env=env_no_perm,
        cwd=repo,
    )
    assert r3.returncode == 0, r3.stderr
    assert "örtüşüyor" not in r3.stderr
    _run_baton(["bekle", "wt_two"], env=env_no_perm, cwd=repo)

    # 4. dogrula defaults cwd to task's worktree
    verify_cmd = f'{sys.executable} -c "import os; assert open(\'app.py\').read().strip() == \'VALUE = 42\'"'
    r_ver = _run_baton(["dogrula", "wt_one", "--test", verify_cmd], env=env_no_perm)
    assert r_ver.returncode == 0, r_ver.stdout + r_ver.stderr
    assert "DOGRULANDI" in r_ver.stdout

    # 5. diff shows worktree tracked edit + untracked file
    with open(os.path.join(wt1, "new_file.py"), "w", encoding="utf-8") as nf:
        nf.write("NEW = True\n")
    r_diff_stat = _run_baton(["diff", "wt_one", "--stat"], env=env_no_perm)
    assert r_diff_stat.returncode == 0
    assert "app.py" in r_diff_stat.stdout
    assert "new_file.py" in r_diff_stat.stdout
    r_diff_full = _run_baton(["diff", "wt_one", "--json"], env=env_no_perm)
    assert r_diff_full.returncode == 0
    d_json = json.loads(r_diff_full.stdout)
    assert d_json["is_worktree"] is True
    assert d_json["files"] == ["app.py", "new_file.py"]
    assert "-VALUE = 1" in d_json["diff"]
    assert "+VALUE = 42" in d_json["diff"]
    assert "+NEW = True" in d_json["diff"]

    # rapor includes worktree metadata
    r_rep = _run_baton(["rapor", "wt_one"], env=env_no_perm)
    assert "feat/wt-one" in r_rep.stdout
    r_rep_j = json.loads(_run_baton(["rapor", "wt_one", "--json"], env=env_no_perm).stdout)
    assert r_rep_j["worktree_branch"] == "feat/wt-one"

    # 6. temizle removes and prunes git worktree metadata
    old_ts = time.time() - (10 * 86400)
    os.utime(state_dir / "wt_one", (old_ts, old_ts))
    r_clean = _run_baton(["temizle", "--gun", "7"], env=env_no_perm)
    assert r_clean.returncode == 0
    assert not os.path.exists(wt1)
    wt_list = subprocess.run(
        ["git", "-C", repo, "worktree", "list"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert wt1 not in wt_list


def test_diff_in_place_scoped_and_non_git_error(tmp_path: Any) -> None:
    repo = _init_git_repo(tmp_path / "inplace")
    env, state_dir, _ = _setup_env(tmp_path / "ip_env", allow_rules=[f"write_file({repo})"])

    # Unrelated dirty file in the same repo must be ignored by scoped in-place diff
    (tmp_path / "inplace" / "other.py").write_text("OTHER = 999\n", encoding="utf-8")

    env_edit = dict(env, FAKE_EDIT_REL="app.py", FAKE_EDIT_CONTENT="VALUE = 7\n")
    r_start = _run_baton(
        ["baslat", "ip_task", "-m", "edit", "--yaz", repo, "--bekle"],
        env=env_edit,
        cwd=repo,
    )
    assert r_start.returncode == 0, r_start.stderr

    r_diff = _run_baton(["diff", "ip_task"], env=env)
    assert r_diff.returncode == 0
    assert "app.py" in r_diff.stdout
    assert "+VALUE = 7" in r_diff.stdout
    assert "other.py" not in r_diff.stdout

    # Task without git repo exits 1
    non_git_meta = {
        "etiket": "no_git",
        "durum": "bitti",
        "tur": 1,
        "git_repo_root": None,
        "worktree_path": None,
    }
    ajan.save_meta(str(state_dir / "no_git"), non_git_meta)
    r_err = _run_baton(["diff", "no_git"], env=env)
    assert r_err.returncode == 1
    assert "git" in r_err.stderr.lower()


def test_istatistik_metrics_window_and_bridge(tmp_path: Any) -> None:
    env, state_dir, _ = _setup_env(tmp_path / "st")
    now = time.time()

    def _seed(tag: str, meta: dict[str, Any], rapor_data: dict[str, Any] | None = None, age_days: float = 0.0) -> None:
        tdir = state_dir / tag
        tdir.mkdir(parents=True, exist_ok=True)
        ajan.save_meta(str(tdir), meta)
        if rapor_data is not None:
            (tdir / "rapor.json").write_text(json.dumps(rapor_data), encoding="utf-8")
        if age_days:
            ts = now - age_days * 86400
            os.utime(tdir, (ts, ts))

    _seed(
        "t1",
        {
            "etiket": "t1",
            "durum": "bitti",
            "model": "neon",
            "tur": 1,
            "sure_s": 10.0,
            "toplam_sure_s": 10.0,
            "token_toplami": {"total_tokens": 1000},
            "reddedilen_eylemler": ["command(rm -rf)"],
        },
        {"basarili": True},
    )
    _seed(
        "t2",
        {
            "etiket": "t2",
            "durum": "bitti",
            "model": "flash",
            "tur": 2,
            "sure_s": 20.0,
            "toplam_sure_s": 30.0,
            "token_toplami": {"total_tokens": 500},
            "reddedilen_eylemler": ["command(rm -rf)", "write_file(/etc/x)"],
        },
        {"basarili": True},
    )
    _seed(
        "t3",
        {
            "etiket": "t3",
            "durum": "hata",
            "model": "neon",
            "tur": 1,
            "sure_s": 5.0,
            "toplam_sure_s": 5.0,
            "token_toplami": {"total_tokens": 200},
        },
        {"basarili": False},
    )
    _seed(
        "t_old",
        {
            "etiket": "t_old",
            "durum": "bitti",
            "model": "old",
            "tur": 1,
            "sure_s": 99.0,
            "token_toplami": {"total_tokens": 9999},
        },
        {"basarili": True},
        age_days=45.0,
    )

    db_path = baton_kopru.get_kopru_db_path(str(state_dir))
    q = baton_kopru.soru_ac(db_path, etiket="t1", soru="Hangisi?")
    baton_kopru.soru_yanitla(db_path, yanit="İlki", soru_id=q["id"], etiket="t1")
    baton_kopru.mesaj_gonder(db_path, gonderen="claude", alici="gemini", icerik="not")

    r_json = _run_baton(["istatistik", "--gun", "30", "--json"], env=env)
    assert r_json.returncode == 0, r_json.stderr
    st = json.loads(r_json.stdout)
    assert st["toplam"] == 3
    assert st["tamamlanan"] == 3
    assert st["basarili"] == 2
    assert st["ilk_tur_basari"] == 1
    assert st["toplam_token"] == 1700
    assert st["modeller"]["neon"]["gorev"] == 2
    assert st["modeller"]["flash"]["gorev"] == 1
    assert st["en_cok_reddedilen"][0] == ["command(rm -rf)", 2]
    assert st["kopru"]["soru_yanitlanan"] == 1
    assert st["kopru"]["mesaj_toplam"] >= 1

    r_tr = _run_baton(["istatistik", "--gun", "30"], env=env)
    assert r_tr.returncode == 0
    assert "Baton İstatistikleri" in r_tr.stdout
    assert "command(rm -rf)" in r_tr.stdout

    r_en = _run_baton(["stats", "--days", "0"], env=dict(env, AJAN_DIL="en"))
    assert r_en.returncode == 0
    assert "Baton Stats" in r_en.stdout
    assert "old" in r_en.stdout


def test_izle_tumu_tek_kare_and_arg_validation(tmp_path: Any) -> None:
    env, state_dir, _ = _setup_env(tmp_path / "dash")
    tdir = state_dir / "active_job"
    tdir.mkdir(parents=True, exist_ok=True)
    ajan.save_meta(
        str(tdir),
        {
            "etiket": "active_job",
            "durum": "calisiyor",
            "pid": os.getpid(),
            "tur": 1,
            "sure_s": 12.3,
            "son_adim": "read_file app.py",
            "token_toplami": {"total_tokens": 321},
        },
    )
    db_path = baton_kopru.get_kopru_db_path(str(state_dir))
    q = baton_kopru.soru_ac(db_path, etiket="active_job", soru="API v2 mi?")
    baton_kopru.pano_yaz(db_path, anahtar="karar", deger="json", yazar="claude")

    r_tr = _run_baton(["izle", "--tumu", "--tek-kare"], env=env)
    assert r_tr.returncode == 0, r_tr.stderr
    assert "BATON KONTROL KULESİ" in r_tr.stdout
    assert "active_job" in r_tr.stdout
    assert q["id"] in r_tr.stdout
    assert "API v2 mi?" in r_tr.stdout
    assert "baton yanitla active_job" in r_tr.stdout
    assert "karar (claude): json" in r_tr.stdout

    r_en = _run_baton(["watch", "--all", "--once"], env=dict(env, AJAN_DIL="en"))
    assert r_en.returncode == 0
    assert "BATON CONTROL TOWER" in r_en.stdout

    # Mutually exclusive / missing args exit 1
    assert _run_baton(["izle"], env=env).returncode == 1
    assert _run_baton(["izle", "active_job", "--tumu"], env=env).returncode == 1
