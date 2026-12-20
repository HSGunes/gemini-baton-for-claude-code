"""Paket E testleri: P0/P1 düzeltmeleri, artımlı token, MCP dayanıklılığı ve git/diff sınır durumları."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
from typing import Any

import pytest

from baton import denetle, rapor, worktree, yapilandirma
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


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
import json, os, sys, time
mode = os.environ.get("FAKE_AGY_MODE", "incremental")
argv_log = os.environ.get("FAKE_ARGV_LOG", "")
if argv_log:
    with open(argv_log, "a", encoding="utf-8") as f:
        f.write(json.dumps(sys.argv[1:]) + "\\n")
print(json.dumps({"event": "init", "conversation_id": "conv-e-1", "init": {"model": "test"}}), flush=True)
if mode == "incremental_budget":
    for idx in (1, 2, 3):
        print(json.dumps({
            "event": "step_update",
            "step_update": {
                "conversation_id": "conv-e-1",
                "step_index": idx,
                "state": "DONE",
                "step_type": "tool",
                "tool_name": "read_file",
                "usage": {"input_tokens": 150, "output_tokens": 100, "thinking_tokens": 40, "cache_read_tokens": 500, "total_tokens": 250},
            },
        }), flush=True)
        time.sleep(0.08)
    time.sleep(2.0)
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": "conv-e-1",
        "status": "SUCCESS",
        "response": json.dumps({
            "ozet": "Tamam",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": True,
        }),
        "usage": {"input_tokens": 100, "output_tokens": 50, "thinking_tokens": 20, "cache_read_tokens": 300, "total_tokens": 150},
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
    for k in ("BATON_DEPTH", "BATON_CANLI_KOORDINATOR", "AJAN_KOPRU", "AJAN_KOPRU_DB", "AJAN_YAPILANDIRMA"):
        env.pop(k, None)
    return env, state_dir, settings_path


def _run_baton(
    args: list[str], env: dict[str, str], cwd: Any = None, timeout: float = 20.0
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


def test_incremental_step_token_budget_and_tiered_effort_resolution(tmp_path: Any) -> None:
    """Adım-bazlı artımlı usage toplanıp canlı --maks-token'ı kesmeli; model+effort çakışması giderilmeli."""
    env, state_dir, _ = _setup_env(tmp_path / "tok_e")
    argv_log = tmp_path / "argv.log"

    # 1. Artımlı 3 adım × 250 = 750 > 400 -> 2. adımda (500 > 400) canlı kesilmeli
    r_cut = _run_baton(
        ["baslat", "inc_tok", "-m", "iş", "--maks-token", "400", "--bekle"],
        env=dict(env, FAKE_AGY_MODE="incremental_budget", FAKE_ARGV_LOG=str(argv_log)),
    )
    assert r_cut.returncode == 1
    meta = json.loads((state_dir / "inc_tok" / "meta.json").read_text(encoding="utf-8"))
    assert meta["durum"] == "hata"
    assert meta["token_toplami"]["total_tokens"] >= 500
    assert meta["token_toplami"]["thinking_tokens"] >= 80
    assert meta["token_toplami"]["cache_read_tokens"] >= 1000
    rap = json.loads((state_dir / "inc_tok" / "rapor.json").read_text(encoding="utf-8"))
    assert rap["basarili"] is False

    # 2. --model neon + --effort medium -> agy'ye gemini-4-neon-medium ve çakışan --effort yok
    argv_log.unlink()
    r_ef = _run_baton(
        ["baslat", "tier_ef", "-m", "iş", "--model", "neon", "--effort", "medium", "--bekle"],
        env=dict(env, FAKE_AGY_MODE="ok", FAKE_ARGV_LOG=str(argv_log)),
    )
    assert r_ef.returncode == 0, r_ef.stderr
    invocations = [
        json.loads(ln)
        for ln in argv_log.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    argv = next(a for a in invocations if "-p" in a)
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-medium"
    assert "--effort" not in argv


def test_mcp_null_byte_bad_types_channel_dedup_elicitation_decline_and_double_mcp(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP %00/tip hataları sunucuyu çökertmemeli; channel tekil+str(id); elicitation decline 180s beklememeli."""
    state_dir = tmp_path / "mcp_e"
    state_dir.mkdir()
    db_path = str(state_dir / "kopru.db")

    # 1. %00 URI ve geçersiz limit sunucuyu çökertmeden hata dönmeli
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"capabilities": {"elicitation": {}}}},
        {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "baton://tasks/foo%00bar/report"}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "mesajlari_oku", "arguments": {"limit": "not-int"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "ping"},
    ]
    in_buf = io.StringIO("\n".join(json.dumps(r) for r in reqs) + "\n")
    out_buf = io.StringIO()
    baton_kopru.run_mcp_server(db_path=db_path, rol="hepsi", stdin=in_buf, stdout=out_buf, state_root=str(state_dir))
    resps = [json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()]
    assert len(resps) == 4
    assert resps[1]["error"]["code"] == -32602
    assert resps[2]["result"]["isError"] is True
    assert resps[3]["result"] == {}

    # 2. --channel: soru_ac çift bildirim üretmemeli ve meta.id string olmalı + instructions <channel> içermeli
    init_ch = baton_kopru.handle_mcp_request(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        db_path=db_path,
        rol="claude",
        state_root=str(state_dir),
        channel=True,
    )
    assert '<channel source="baton-bridge"' in init_ch["result"]["instructions"]
    seen_q: set[str] = set()
    baton_kopru.soru_ac(db_path, etiket="ch1", soru="Tek bildirim?")
    baton_kopru.mesaj_gonder(db_path, gonderen="gemini:ch1", alici="claude", icerik="Selam")
    events, _ = baton_kopru._poll_channel_events(db_path, seen_q, 0, "claude")
    assert len(events) == 2
    msg_ev = next(e for e in events if e["meta"]["type"] == "message")
    assert isinstance(msg_ev["meta"]["id"], str)

    # 3. Elicitation decline 180s beklemeden anında durum='reddedildi' dönmeli
    monkeypatch.delenv("BATON_CANLI_KOORDINATOR", raising=False)
    monkeypatch.setenv("BATON_DEPTH", "0")
    el_reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"capabilities": {"elicitation": {}}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "claude_sor", "arguments": {"soru": "Onay?"}}},
        {"jsonrpc": "2.0", "id": "elicit-1", "result": {"action": "decline"}},
    ]
    in_el = io.StringIO("\n".join(json.dumps(r) for r in el_reqs) + "\n")
    out_el = io.StringIO()
    baton_kopru.run_mcp_server(db_path=db_path, rol="gemini", etiket="", stdin=in_el, stdout=out_el, state_root=str(state_dir))
    el_resps = [json.loads(ln) for ln in out_el.getvalue().splitlines() if ln.strip()]
    # Üst-düzey gemini elicitation desteklediğinde claude_sor görünür
    assert "claude_sor" in {t["name"] for t in el_resps[1]["result"]["tools"]}
    assert el_resps[3]["result"]["structuredContent"]["durum"] == "reddedildi"

    # 4. Delege derinliğinde etiketsiz global gemini MCP araçları boş döner (çift araç önlenir)
    monkeypatch.setenv("BATON_DEPTH", "1")
    assert baton_kopru._build_mcp_tools("gemini", etiket="") == []


def test_denetle_hunk_parser_paths_match_incele_untracked_and_config_validation(
    tmp_path: Any,
) -> None:
    """denetle ++ hunk satırında path bozmamalı, _paths_match .env'i korumalı, incele untracked içeriği almalı."""
    # 1. denetle hunk içi `++ ` satırı `+++ ` header olarak yorumlanmamalı
    tricky_diff = (
        "diff --git a/tests/test_x.py b/tests/test_x.py\n"
        "--- a/tests/test_x.py\n"
        "+++ b/tests/test_x.py\n"
        "@@ -1,3 +1,3 @@\n"
        "-    assert x == 1\n"
        "+++ /dev/null\n"
        "+    pass\n"
    )
    aud = denetle.audit_task_diff(
        {"etiket": "t", "yaz": [str(tmp_path)]},
        {"is_worktree": False, "repo_root": str(tmp_path), "files": ["tests/test_x.py"], "diff": tricky_diff},
    )
    assert any(b["tur"] == "test_gevsetme" for b in aud["bulgular"])

    # 2. _paths_match .env != env ve bare __init__.py başka paketi gizlememeli
    assert not rapor._paths_match(".env", "env")
    assert not rapor._paths_match("__init__.py", "/repo/pkg_b/__init__.py")
    assert rapor._paths_match("src/a.py", "/repo/src/a.py")

    # 3. collect_repo_diff untracked dosya içeriğini ve unborn repo staged dosyasını görmeli
    unborn = tmp_path / "unborn"
    unborn.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=unborn, check=True, capture_output=True)
    (unborn / "staged.py").write_text("SECRET_VAL = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "staged.py"], cwd=unborn, check=True)
    (unborn / "new_untracked.py").write_text("UNTRACKED_BODY = 99\n", encoding="utf-8")
    d_unborn = worktree.collect_repo_diff(str(unborn))
    assert d_unborn["has_changes"] is True
    assert "SECRET_VAL = 1" in d_unborn["diff"]
    assert "UNTRACKED_BODY = 99" in d_unborn["diff"]

    # 4. .baton.json geçersiz maks_token / hareketsiz_sure ValueError fırlatmalı
    with pytest.raises(ValueError):
        yapilandirma.normalize_project_config({"maks_token": 0}, str(tmp_path))
    with pytest.raises(ValueError):
        yapilandirma.normalize_project_config({"hareketsiz_sure": -5}, str(tmp_path))
