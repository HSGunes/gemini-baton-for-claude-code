"""Paket I testleri: Gemini-tarafı hooks.json, agy server, canlı NDJSON yönlendirme ve Claude 2.1.280 güçlendirmeleri."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from typing import Any

import pytest

from baton import hooks, istatistik
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


def _init_repo(repo: Any) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_gemini_hooks_json_strict_validate_and_pre_write_stop_guards(tmp_path: Any) -> None:
    """write_agy_bridge_plugin hooks.json üretmeli, agy plugin validate --strict geçmeli; gemini-pre-write kapsam/gizli anahtar bloklamalı."""
    pdir = baton_kopru.write_agy_bridge_plugin(
        str(tmp_path), AJAN_PY, "g_guard", str(tmp_path)
    )
    hooks_path = os.path.join(pdir, "hooks.json")
    assert os.path.isfile(hooks_path)
    hdata = json.loads(open(hooks_path, encoding="utf-8").read())
    assert "baton-guard" in hdata
    assert "PreToolUse" in hdata["baton-guard"]
    assert "Stop" in hdata["baton-guard"]

    real_agy = shutil.which("agy")
    if real_agy:
        val = subprocess.run(
            [real_agy, "plugin", "validate", "--strict", "--json", pdir],
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        assert val.returncode == 0, f"agy plugin validate --strict failed:\n{val.stdout}\n{val.stderr}"
        vjson = json.loads(val.stdout)
        assert vjson["components"]["hooks"] == 1
        assert vjson["components"]["mcpServers"] == 1

    # gemini-pre-write: kapsam içi temiz yazım -> 0; kapsam dışı -> 2; gizli anahtar -> 2; salt-okunur -> 2
    state = tmp_path / "st"
    state.mkdir()
    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    t_rw = state / "rw_task"
    t_rw.mkdir()
    (t_rw / "meta.json").write_text(
        json.dumps({"etiket": "rw_task", "durum": "calisiyor", "yaz": [str(allowed_dir)]}),
        encoding="utf-8",
    )

    rc_ok, _, _ = hooks.run_hook_event(
        "gemini-pre-write",
        state_root=str(state),
        etiket="rw_task",
        stdin_text=json.dumps(
            {"tool_input": {"Path": str(allowed_dir / "ok.py"), "Content": "x = 1\n"}}
        ),
    )
    assert rc_ok == 0

    rc_oob, _, err_oob = hooks.run_hook_event(
        "gemini-pre-write",
        state_root=str(state),
        etiket="rw_task",
        stdin_text=json.dumps(
            {"tool_input": {"Path": str(outside_dir / "bad.py"), "Content": "x = 1\n"}}
        ),
    )
    assert rc_oob == 2 and "outside --yaz scope" in err_oob

    rc_sec, _, err_sec = hooks.run_hook_event(
        "gemini-pre-write",
        state_root=str(state),
        etiket="rw_task",
        stdin_text=json.dumps(
            {
                "tool_input": {
                    "Path": str(allowed_dir / "sec.py"),
                    "Content": "K = 'AKIA1234567890ABCDEF'\n",
                }
            }
        ),
    )
    assert rc_sec == 2 and "secret" in err_sec.lower()

    t_ro = state / "ro_task"
    t_ro.mkdir()
    (t_ro / "meta.json").write_text(
        json.dumps({"etiket": "ro_task", "durum": "calisiyor", "yaz": []}),
        encoding="utf-8",
    )
    rc_ro, _, err_ro = hooks.run_hook_event(
        "gemini-pre-write",
        state_root=str(state),
        etiket="ro_task",
        stdin_text=json.dumps(
            {"tool_input": {"Path": str(allowed_dir / "x.py"), "Content": "x = 1"}}
        ),
    )
    assert rc_ro == 2 and "Read-only" in err_ro


def test_sunucu_server_flag_and_live_ndjson_stream_steering(tmp_path: Any) -> None:
    """baton sunucu, baslat --sunucu, toplu --sunucu ve --canli-girdi + baton yonlendir NDJSON akışı."""
    state = tmp_path / "st"
    state.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": []}}), encoding="utf-8")
    calls_log = tmp_path / "agy_calls.log"
    stdin_log = tmp_path / "agy_stdin.log"

    fake_agy = tmp_path / "fake_agy.py"
    fake_agy.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys
with open({repr(str(calls_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if len(sys.argv) >= 2 and sys.argv[1] == "server":
    sub = sys.argv[2] if len(sys.argv) >= 3 else "status"
    print(f"server {{sub}}: inactive" if sub == "status" else f"server {{sub}}: ok")
    sys.exit(0)
if "--input-format" in sys.argv:
    first = sys.stdin.readline()
    with open({repr(str(stdin_log))}, "a", encoding="utf-8") as sf:
        sf.write(first)
    print(json.dumps({{"event": "init", "conversation_id": "conv-stream-1", "init": {{"model": "test"}}}}), flush=True)
    print(json.dumps({{
        "event": "result",
        "result": {{
            "conversation_id": "conv-stream-1",
            "status": "SUCCESS",
            "response": json.dumps({{"ozet": "stream_ok", "degisen_dosyalar": [], "calistirilan_testler": [], "acik_konular": [], "basarili": True}}),
            "duration_seconds": 0.1,
        }},
    }}), flush=True)
    # Kalan EOF'a kadar oku
    rest = sys.stdin.read()
    if rest:
        with open({repr(str(stdin_log))}, "a", encoding="utf-8") as sf:
            sf.write(rest)
    sys.exit(0)
print(json.dumps({{"event": "init", "conversation_id": "conv-srv-1", "init": {{"model": "test"}}}}), flush=True)
print(json.dumps({{
    "event": "result",
    "result": {{
        "conversation_id": "conv-srv-1",
        "status": "SUCCESS",
        "response": json.dumps({{"ozet": "srv_ok", "degisen_dosyalar": [], "calistirilan_testler": [], "acik_konular": [], "basarili": True}}),
        "duration_seconds": 0.1,
    }},
}}), flush=True)
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    env = dict(os.environ)
    env["AJAN_DIZIN"] = str(state)
    env["AJAN_AYAR"] = str(settings)
    env["AJAN_AGY"] = str(fake_agy)
    env["AJAN_DIL"] = "tr"
    env.pop("BATON_DEPTH", None)

    # 1. baton sunucu durum --json
    r_srv = subprocess.run(
        [sys.executable, AJAN_PY, "sunucu", "durum", "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_srv.returncode == 0, r_srv.stderr
    srv_json = json.loads(r_srv.stdout)
    assert srv_json["ok"] is True and srv_json["alt_komut"] == "status"

    # 2. baton baslat --sunucu -> agy'ye --server geçmeli
    r_s = subprocess.run(
        [sys.executable, AJAN_PY, "baslat", "t_srv", "-m", "check", "--oku", str(tmp_path), "--sunucu", "--bekle"],
        env=env,
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    assert r_s.returncode == 0, r_s.stderr
    calls = [json.loads(ln) for ln in calls_log.read_text(encoding="utf-8").splitlines()]
    srv_run = next(c for c in calls if "-p" in c)
    assert "--server" in srv_run

    # 3. baton baslat --canli-girdi -> --input-format stream-json + NDJSON stdin
    r_st = subprocess.run(
        [sys.executable, AJAN_PY, "baslat", "t_stream", "-m", "stream work", "--oku", str(tmp_path), "--canli-girdi", "--bekle"],
        env=env,
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    assert r_st.returncode == 0, r_st.stderr
    calls2 = [json.loads(ln) for ln in calls_log.read_text(encoding="utf-8").splitlines()]
    assert any("--input-format" in c and "stream-json" in c for c in calls2)
    stdin_lines = [json.loads(ln) for ln in stdin_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert stdin_lines and stdin_lines[0]["type"] == "user"

    # 4. baton yonlendir -> kopru.db'ye konu=yonlendir mesajı yazar
    r_steer = subprocess.run(
        [sys.executable, AJAN_PY, "yonlendir", "t_stream", "-m", "Önceliği testlere ver"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_steer.returncode == 0, r_steer.stderr
    msgs = baton_kopru.mesajlari_oku(
        baton_kopru.get_kopru_db_path(str(state)),
        alici="gemini:t_stream",
        sadece_okunmamis=True,
        okundu_isaretle=False,
    )
    assert any(m["konu"] == "yonlendir" and "testlere" in m["icerik"] for m in msgs)


def test_claude_powerups_cache_flag_agents_dashboard_and_ultrareview_engine(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """claude_danis --exclude-dynamic-system-prompt-sections, izle --claude-ajanlari ve incele --motor ultrareview."""
    state = tmp_path / "st"
    state.mkdir()
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "app.py").write_text("X = 42\n", encoding="utf-8")

    cl_log = tmp_path / "cl.log"
    fake_cl = tmp_path / "fake_cl.py"
    fake_cl.write_text(
        f"""#!/usr/bin/env python3
import json, sys
with open({repr(str(cl_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if len(sys.argv) >= 2 and sys.argv[1] == "agents":
    print(json.dumps([{{"sessionId": "s1", "name": "Build PR", "kind": "background", "status": "working", "cwd": "/work/app", "pid": 42}}]))
    sys.exit(0)
if len(sys.argv) >= 2 and sys.argv[1] == "ultrareview":
    print(json.dumps({{"findings": [{{"severity": "high", "file": "app.py", "message": "Check X=42"}}]}}))
    sys.exit(0)
print(json.dumps({{"result": "CACHE_OK", "session_id": "s-c1"}}))
""",
        encoding="utf-8",
    )
    fake_cl.chmod(fake_cl.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("AJAN_CLAUDE", str(fake_cl))
    monkeypatch.delenv("BATON_DEPTH", raising=False)
    istatistik._CLAUDE_AGENTS_CACHE = None

    # 1. claude_danis --exclude-dynamic-system-prompt-sections
    res = baton_kopru.claude_danis_calistir(soru="Check")
    assert res["basarili"] is True
    cl_calls = [json.loads(ln) for ln in cl_log.read_text(encoding="utf-8").splitlines()]
    assert "--exclude-dynamic-system-prompt-sections" in cl_calls[0]

    # 2. izle --tumu --tek-kare --claude-ajanlari
    env = dict(os.environ, AJAN_DIZIN=str(state), AJAN_CLAUDE=str(fake_cl), AJAN_DIL="tr")
    r_dash = subprocess.run(
        [sys.executable, AJAN_PY, "izle", "--tumu", "--tek-kare", "--claude-ajanlari"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_dash.returncode == 0, r_dash.stderr
    assert "CLAUDE AJANLARI" in r_dash.stdout
    assert "Build PR" in r_dash.stdout

    # 3. incele --motor ultrareview --json
    r_ur = subprocess.run(
        [sys.executable, AJAN_PY, "incele", "--dizin", str(repo), "--motor", "ultrareview", "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    assert r_ur.returncode == 0, r_ur.stderr
    ur_data = json.loads(r_ur.stdout)
    assert ur_data["findings"][0]["file"] == "app.py"
