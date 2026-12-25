"""Regression tests for Paket A fixes (catalog, security, MCP bridge, lifecycle, denetle, worktree)."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import threading
import time
from typing import Any

import pytest

import ajan
from baton import denetle, izinler, katalog, ortam, yapilandirma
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
        encoding="utf-8",
        errors="replace",
        timeout=20.0,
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
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "init"],
        check=True,
        capture_output=True,
    )
    return str(repo_dir)


def _make_fake_agy(bin_dir: Any) -> str:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "fake_agy_pa.py"
    script.write_text(
        """#!/usr/bin/env python3
import json, os, sys, time
if len(sys.argv) >= 2 and sys.argv[1] == "models":
    sys.stdout.write(
        "gemini-4-neon-xhigh\\tGemini Neon (XHigh)\\n"
        "gemini-4-neon-high\\tGemini Neon (High)\\n"
        "gemini-4-neon-medium\\tGemini Neon (Medium)\\n"
        "gemini-helium-xhigh\\tGemini Helium (XHigh)\\n"
        "gemini-helium-high\\tGemini Helium (High)\\n"
        "gemini-helium-medium\\tGemini Helium (Medium)\\n"
        "gemini-helium-low\\tGemini Helium (Low)\\n"
        "gemini-pro-orchestrator-neon\\tOrchestrator (Neon)\\n"
    )
    sys.exit(0)
conv_id = "conv-pa-1"
print(json.dumps({"event": "init", "conversation_id": conv_id, "init": {"model": "test"}}), flush=True)
log_path = os.environ.get("FAKE_ARGV_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as lf:
        lf.write(json.dumps({"argv": sys.argv[1:]}) + "\\n")
sleep_s = float(os.environ.get("FAKE_SLEEP_S", "0") or 0)
if sleep_s > 0:
    time.sleep(sleep_s)
resp = json.dumps({"ozet": "ok", "degisen_dosyalar": [], "calistirilan_testler": [], "acik_konular": [], "basarili": True})
print(json.dumps({"event": "result", "result": {"conversation_id": conv_id, "status": "SUCCESS", "response": resp, "duration_seconds": 0.1}}), flush=True)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


def _setup_env(
    tmp_path: Any, allow_rules: list[str] | None = None
) -> tuple[dict[str, str], Any, Any]:
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": allow_rules or []}}),
        encoding="utf-8",
    )
    agy_bin = _make_fake_agy(tmp_path / "bin")
    env = os.environ.copy()
    env.update(
        {
            "AJAN_DIZIN": str(state_dir),
            "AJAN_AYAR": str(settings_path),
            "AJAN_AGY": agy_bin,
            "AJAN_DIL": "tr",
            "AJAN_KOPRU": "0",
            "AJAN_YAPILANDIRMA": "0",
        }
    )
    return env, state_dir, settings_path


def test_versionless_helium_catalog_aliases_effort_guard_and_credit_taxonomy(
    tmp_path: Any,
) -> None:
    env, state_dir, _ = _setup_env(tmp_path / "cat")
    models = [
        {"id": "gemini-4-neon-xhigh", "ad": "Gemini Neon (XHigh)"},
        {"id": "gemini-4-neon-medium", "ad": "Gemini Neon (Medium)"},
        {"id": "gemini-helium-xhigh", "ad": "Gemini Helium (XHigh)"},
        {"id": "gemini-helium-high", "ad": "Gemini Helium (High)"},
        {"id": "gemini-helium-medium", "ad": "Gemini Helium (Medium)"},
        {"id": "gemini-helium-low", "ad": "Gemini Helium (Low)"},
    ]
    aliases = katalog.build_aliases(models)
    assert aliases["helium"] == "gemini-helium-xhigh"
    assert aliases["helium-xhigh"] == "gemini-helium-xhigh"
    assert aliases["helium-high"] == "gemini-helium-high"
    assert aliases["helium-medium"] == "gemini-helium-medium"
    assert aliases["helium-orta"] == "gemini-helium-medium"
    assert aliases["helium-low"] == "gemini-helium-low"
    assert aliases["neon-xhigh"] == "gemini-4-neon-xhigh"
    assert aliases["neon-medium"] == "gemini-4-neon-medium"

    r_mod = _run_baton(["modeller", "--yenile"], env=env)
    assert r_mod.returncode == 0
    assert "  helium\n" in r_mod.stdout
    assert "(v)" not in r_mod.stdout

    # .baton.json invalid effort rejected; orchestrator ignores cfg effort
    cfg_bad = tmp_path / "bad.json"
    cfg_bad.write_text(json.dumps({"effort": "turbo"}), encoding="utf-8")
    with pytest.raises(ValueError, match="effort"):
        yapilandirma.load_config_file(str(cfg_bad))

    repo = _init_git_repo(tmp_path / "repo")
    (tmp_path / "repo" / ".baton.json").write_text(
        json.dumps({"effort": "low"}), encoding="utf-8"
    )
    argv_log = tmp_path / "argv.log"
    env_cfg = dict(env, FAKE_ARGV_LOG=str(argv_log))
    env_cfg.pop("AJAN_YAPILANDIRMA", None)

    r_ork = _run_baton(
        ["baslat", "ork_no_eff", "-m", "plan", "--orkestra", "--bekle"],
        env=env_cfg,
        cwd=repo,
    )
    assert r_ork.returncode == 0, r_ork.stderr
    argv = json.loads(argv_log.read_text(encoding="utf-8").splitlines()[0])["argv"]
    assert "--effort" not in argv

    # Explicit conflicting effort emits non-blocking warning
    r_warn = _run_baton(
        ["baslat", "ork_warn", "-m", "plan", "--orkestra", "--effort", "high", "--bekle"],
        env=env_cfg,
        cwd=repo,
    )
    assert r_warn.returncode == 0
    assert "uyumsuz" in r_warn.stderr.lower()

    # AI credit exhaustion classified as model_kota
    assert (
        ajan.classify_task_error(
            str(state_dir),
            {"durum": "hata", "hata": "Your AI credits balance is too low to continue."},
        )
        == "model_kota"
    )


def test_config_security_symlink_path_covers_session_settings_and_doktor(
    tmp_path: Any,
) -> None:
    repo = _init_git_repo(tmp_path / "sec_repo")
    outside = tmp_path / "outside"
    outside.mkdir()
    escape_link = tmp_path / "sec_repo" / "escape"
    escape_link.symlink_to(outside)

    # path_covers blocks symlink escape and allows valid ..hidden directory name
    assert not izinler.path_covers(repo, str(escape_link))
    hidden_dd = os.path.join(repo, "..hidden")
    os.makedirs(hidden_dd, exist_ok=True)
    assert izinler.path_covers(repo, hidden_dd)

    # .baton.json escaping yaz path is rejected
    bad_cfg = tmp_path / "sec_repo" / ".baton.json"
    bad_cfg.write_text(json.dumps({"yaz": [str(outside)]}), encoding="utf-8")
    with pytest.raises(ValueError, match="escapes"):
        yapilandirma.load_config_file(str(bad_cfg))

    # Read-only --oku does NOT inherit komut or worktree from .baton.json
    bad_cfg.write_text(
        json.dumps({"komut": ["python3"], "worktree": True, "yaz": ["."]}),
        encoding="utf-8",
    )
    env, state_dir, settings_path = _setup_env(
        tmp_path / "sec_env",
        allow_rules=[f"write_file({repo})", "command(python3)"],
    )
    env.pop("AJAN_YAPILANDIRMA", None)
    r_ro = _run_baton(
        ["baslat", "ro_safe", "-m", "inspect", "--oku", repo, "--bekle"],
        env=env,
        cwd=repo,
    )
    assert r_ro.returncode == 0, r_ro.stderr
    meta_ro = ajan.load_meta(str(state_dir / "ro_safe"))
    assert meta_ro is not None
    assert meta_ro["yaz"] == []
    assert meta_ro["komut"] == []
    assert meta_ro["sandbox"] is True
    assert meta_ro["worktree_path"] is None

    # build_session_settings preserves deny, handles null permissions, excludes main repo for worktree
    settings_null = tmp_path / "null_settings.json"
    settings_null.write_text(json.dumps({"permissions": None}), encoding="utf-8")
    assert izinler.build_session_settings([repo], [], str(settings_null)) == {
        "permissions": {"allow": [f"write_file({os.path.realpath(repo)})"]}
    }
    wt_dir = tmp_path / "wt_isolated"
    wt_dir.mkdir()
    settings_deny = tmp_path / "deny_settings.json"
    settings_deny.write_text(
        json.dumps(
            {
                "permissions": {
                    "allow": [f"write_file({repo})", "command(pytest)"],
                    "deny": ["command(rm -rf)"],
                }
            }
        ),
        encoding="utf-8",
    )
    sess = izinler.build_session_settings(
        [str(wt_dir)], [], str(settings_deny), exclude_write_dirs=[repo]
    )
    assert sess["permissions"]["deny"] == ["command(rm -rf)"]
    assert f"write_file({repo})" not in sess["permissions"]["allow"]
    assert f"write_file({os.path.realpath(str(wt_dir))})" in sess["permissions"]["allow"]

    # doktor exits 1 on corrupt .baton.json
    bad_cfg.write_text("{corrupt", encoding="utf-8")
    r_dok = _run_baton(["doktor"], env=env, cwd=repo)
    assert r_dok.returncode == 1
    assert "[ERR] config:" in r_dok.stdout
    assert settings_path.is_file()


def test_mcp_bridge_role_auth_broadcast_routing_utf8_framing_and_timeout_race(
    tmp_path: Any,
) -> None:
    db_path = str(tmp_path / "kopru.db")

    # 1. Role authorization rejects soru_yanitla from gemini role
    _, is_err = baton_kopru.handle_mcp_tool_call(
        "soru_yanitla",
        {"yanit": "sahte"},
        db_path=db_path,
        rol="gemini",
        etiket="taskA",
    )
    assert is_err is True

    # 2. gemini:<etiket> inbox routing + broadcast read-isolation
    baton_kopru.mesaj_gonder(
        db_path, gonderen="claude", alici="gemini:taskA", icerik="özel A"
    )
    baton_kopru.mesaj_gonder(
        db_path, gonderen="claude", alici="hepsi", icerik="herkese"
    )
    res_a, err_a = baton_kopru.handle_mcp_tool_call(
        "mesajlari_oku", {}, db_path=db_path, rol="gemini", etiket="taskA"
    )
    assert err_a is False
    assert {m["icerik"] for m in res_a["mesajlar"]} == {"özel A", "herkese"}

    res_b, err_b = baton_kopru.handle_mcp_tool_call(
        "mesajlari_oku", {}, db_path=db_path, rol="gemini", etiket="taskB"
    )
    assert err_b is False
    assert [m["icerik"] for m in res_b["mesajlar"]] == ["herkese"]

    # Task A re-reading sees no unread
    res_a2, _ = baton_kopru.handle_mcp_tool_call(
        "mesajlari_oku", {}, db_path=db_path, rol="gemini", etiket="taskA"
    )
    assert res_a2["mesajlar"] == []

    # 3. soru_yanitla returns None if question already timed out
    q = baton_kopru.soru_ac(db_path, etiket="to_t", soru="çğıöşü?")
    baton_kopru.soru_bekle(db_path, q["id"], zaman_asimi=0.1, poll_interval=0.05)
    assert baton_kopru.soru_yanitla(db_path, yanit="geç", soru_id=q["id"]) is None

    # 4. UTF-8 Content-Length framing (multi-byte Turkish chars) mirrors framing
    req_obj = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {
            "name": "pano_yaz",
            "arguments": {"anahtar": "türkçe", "deger": "çğıöşüÇĞİÖŞÜ"},
        },
    }
    body_b = json.dumps(req_obj, ensure_ascii=False).encode("utf-8")
    in_bin = io.BytesIO(f"Content-Length: {len(body_b)}\r\n\r\n".encode("ascii") + body_b)
    out_bin = io.BytesIO()
    baton_kopru.run_mcp_server(db_path=db_path, rol="hepsi", stdin=in_bin, stdout=out_bin)
    raw_out = out_bin.getvalue()
    assert raw_out.startswith(b"Content-Length: ")
    hdr, payload_b = raw_out.split(b"\r\n\r\n", 1)
    assert int(hdr.split(b":", 1)[1].strip()) == len(payload_b)
    resp = json.loads(payload_b.decode("utf-8"))
    assert resp["id"] == 7
    assert "çğıöşüÇĞİÖŞÜ" in resp["result"]["content"][0]["text"]

    # Also works via StringIO text stream
    req_s = json.dumps(req_obj, ensure_ascii=False)
    in_txt = io.StringIO(f"Content-Length: {len(req_s.encode('utf-8'))}\r\n\r\n{req_s}")
    out_txt = io.StringIO()
    baton_kopru.run_mcp_server(db_path=db_path, rol="hepsi", stdin=in_txt, stdout=out_txt)
    assert out_txt.getvalue().startswith("Content-Length: ")

    # 5. Concurrent writes succeed cleanly without SQLITE_BUSY
    errs: list[Exception] = []

    def _writer(idx: int) -> None:
        try:
            for j in range(10):
                baton_kopru.mesaj_gonder(
                    db_path, gonderen="w", alici="claude", icerik=f"{idx}-{j}"
                )
        except Exception as exc:
            errs.append(exc)

    threads = [threading.Thread(target=_writer, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
    assert not errs


def test_lifecycle_dogrula_exit4_devam_guards_archive_bekle_denetle_and_turkish_worktree(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, state_dir, _ = _setup_env(tmp_path / "lc")

    # 1. cmd_dogrula propagates exit 4 when calistir_devam returns 4 (SORU)
    tdir = state_dir / "dq_t"
    tdir.mkdir(parents=True, exist_ok=True)
    ajan.save_meta(
        str(tdir),
        {"etiket": "dq_t", "durum": "bitti", "conversation_id": "c1", "tur": 1},
    )
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_AGY", env["AJAN_AGY"])
    orig_devam = ajan.calistir_devam
    monkeypatch.setattr(ajan, "calistir_devam", lambda *a, **kw: 4)
    args = type(
        "Args",
        (),
        {
            "etiket": "dq_t",
            "test": f'"{sys.executable}" -c "import sys; sys.exit(1)"',
            "tur": 2,
            "cwd": None,
            "zaman_asimi": 5,
        },
    )()
    with pytest.raises(SystemExit) as exc:
        ajan.cmd_dogrula(args)
    assert exc.value.code == 4

    # 2. calistir_devam enforces BATON_DEPTH and blocks applied/deleted worktree
    monkeypatch.setattr(ajan, "calistir_devam", orig_devam)
    monkeypatch.setenv("BATON_DEPTH", "1")
    assert ajan.calistir_devam("dq_t", "hi") == 1
    monkeypatch.delenv("BATON_DEPTH", raising=False)
    ajan.save_meta(
        str(tdir),
        {
            "etiket": "dq_t",
            "durum": "bitti",
            "conversation_id": "c1",
            "tur": 1,
            "worktree_repo_root": str(tmp_path),
            "worktree_path": None,
            "worktree_uygulandi": True,
        },
    )
    assert ajan.calistir_devam("dq_t", "hi") == 1

    # 3. Archived dead task does not poison arg-less `baton bekle`
    arch = state_dir / "old_dead.20261220-000001"
    arch.mkdir(parents=True, exist_ok=True)
    ajan.save_meta(
        str(arch), {"etiket": "old_dead", "durum": "calisiyor", "pid": 999999}
    )
    assert _run_baton(["bekle"], env=env).returncode == 0

    # 4. denetle avoids false positives on task-... / cursor.skip(10) and catches real keys
    real_g = "AIza" + "A" * 35
    real_gh = "github_pat_" + "B" * 32
    clean_diff = (
        "diff --git a/tests/test_x.py b/tests/test_x.py\n"
        "--- a/tests/test_x.py\n"
        "+++ b/tests/test_x.py\n"
        "@@ -1,2 +1,3 @@\n"
        "+NAME = 'task-orchestrator-integration-helper'\n"
        "+rows = cursor.skip(10)\n"
        " assert True\n"
    )
    aud_clean = denetle.audit_task_diff(
        {"etiket": "a", "yaz": [str(tmp_path)]},
        {"is_worktree": False, "repo_root": str(tmp_path), "files": ["tests/test_x.py"], "diff": clean_diff},
    )
    assert aud_clean["temiz"] is True

    leak_diff = (
        "diff --git a/cfg.py b/cfg.py\n"
        "--- /dev/null\n"
        "+++ b/cfg.py\n"
        "@@ -0,0 +1,2 @@\n"
        f"+G = '{real_g}'  # example comment\n"
        f"+H = '{real_gh}'\n"
    )
    aud_leak = denetle.audit_task_diff(
        {"etiket": "a", "yaz": [str(tmp_path)]},
        {"is_worktree": False, "repo_root": str(tmp_path), "files": ["cfg.py"], "diff": leak_diff},
    )
    secret_hits = [b for b in aud_leak["bulgular"] if b["tur"] == "olasi_gizli_anahtar"]
    assert len(secret_hits) == 2
    assert all(real_g not in b["mesaj"] and real_gh not in b["mesaj"] for b in secret_hits)

    # 5. Turkish filename in worktree diff/uygula + symlink escape refusal + no_changes cleanup
    repo = _init_git_repo(tmp_path / "tr_repo")
    env_wt, st_wt, _ = _setup_env(tmp_path / "tr_env", allow_rules=[f"write_file({repo})"])
    assert _run_baton(
        ["baslat", "tr_wt", "-m", "tr", "--yaz", repo, "--worktree", "--bekle"],
        env=env_wt,
        cwd=repo,
    ).returncode == 0
    meta_tr = ajan.load_meta(str(st_wt / "tr_wt"))
    assert meta_tr is not None
    wt_dir = meta_tr["worktree_path"]
    with open(os.path.join(wt_dir, "görev.py"), "w", encoding="utf-8") as tf:
        tf.write("TR = True\n")
    r_d = _run_baton(["diff", "tr_wt", "--json"], env=env_wt)
    assert "görev.py" in json.loads(r_d.stdout)["files"]
    r_a = _run_baton(["uygula", "tr_wt", "--temizle"], env=env_wt)
    assert r_a.returncode == 0, r_a.stderr
    assert (tmp_path / "tr_repo" / "görev.py").read_text(encoding="utf-8") == "TR = True\n"
    assert not os.path.exists(wt_dir)
    os.unlink(tmp_path / "tr_repo" / "görev.py")

    # Symlink escaping worktree refused before patch apply
    assert _run_baton(
        ["baslat", "sym_wt", "-m", "s", "--yaz", repo, "--worktree", "--bekle"],
        env=env_wt,
        cwd=repo,
    ).returncode == 0
    meta_sym = ajan.load_meta(str(st_wt / "sym_wt"))
    assert meta_sym is not None
    outside_target = tmp_path / "outside_target.txt"
    outside_target.write_text("SECRET\n", encoding="utf-8")
    os.symlink(str(outside_target), os.path.join(meta_sym["worktree_path"], "bad_link"))
    r_sym = _run_baton(["uygula", "sym_wt"], env=env_wt)
    assert r_sym.returncode == 1
    assert "escapes" in r_sym.stderr.lower()

    # no_changes + --temizle still cleans worktree
    assert _run_baton(
        ["baslat", "nc_wt", "-m", "n", "--yaz", repo, "--worktree", "--bekle"],
        env=env_wt,
        cwd=repo,
    ).returncode == 0
    meta_nc = ajan.load_meta(str(st_wt / "nc_wt"))
    assert meta_nc is not None
    nc_dir = meta_nc["worktree_path"]
    r_nc = _run_baton(["uygula", "nc_wt", "--temizle"], env=env_wt)
    assert r_nc.returncode == 0
    assert not os.path.exists(nc_dir)
    assert ortam.file_lock is not None
    assert time.time() > 0
