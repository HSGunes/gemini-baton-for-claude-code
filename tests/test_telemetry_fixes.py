"""Gerçek kullanım telemetrisinden çıkan 4 iyileştirmenin testleri."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from typing import Any

from baton import doktor, rapor
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


def test_sandbox_workspace_listing_and_clean_gemini_md(tmp_path: Any) -> None:
    """Sandbox görevlerinde --oku dosya listesi GEMINI.md'ye eklenmeli; sahte list_dir ve --mode plan olmamalı."""
    data_dir = tmp_path / "media"
    (data_dir / "kareler").mkdir(parents=True)
    (data_dir / ".git").mkdir()
    (data_dir / "node_modules").mkdir()
    (data_dir / "a.jpg").write_text("img", encoding="utf-8")
    (data_dir / "kareler" / "01.jpg").write_text("img", encoding="utf-8")
    (data_dir / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    (data_dir / "node_modules" / "skip.js").write_text("x", encoding="utf-8")

    listing = rapor.build_workspace_listing([str(data_dir)], max_files=10, max_depth=3)
    assert "a.jpg" in listing
    assert "kareler/01.jpg" in listing
    assert ".git" not in listing
    assert "node_modules" not in listing

    # Varsayılan build_gemini_md sahte find_by_name/list_dir içermemeli ve kısa kalmalı
    md_default = rapor.build_gemini_md(["/src"], [], "İncele", kopru=True)
    assert "find_by_name" not in md_default
    assert "list_dir" not in md_default
    assert "dizin_listele" in md_default

    # baslat --oku ile sandbox görevinde GEMINI.md içinde Kapsam Dosyaları olmalı ve --mode plan geçilmemeli
    state = tmp_path / "st"
    state.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": []}}), encoding="utf-8")
    calls_log = tmp_path / "calls.log"
    fake_agy = tmp_path / "fake_agy.py"
    fake_agy.write_text(
        f"""#!/usr/bin/env python3
import json, sys
with open({repr(str(calls_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
print(json.dumps({{"event": "init", "conversation_id": "c-tel-1", "init": {{"model": "test"}}}}), flush=True)
print(json.dumps({{
    "event": "result",
    "result": {{
        "conversation_id": "c-tel-1",
        "status": "SUCCESS",
        "response": "ok",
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

    r = subprocess.run(
        [
            sys.executable,
            AJAN_PY,
            "baslat",
            "tel_ro",
            "-m",
            "Kareleri incele",
            "--oku",
            str(data_dir),
            "--serbest-cikti",
            "--bekle",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    assert r.returncode == 0, r.stderr
    gmd = (state / "tel_ro" / "GEMINI.md").read_text(encoding="utf-8")
    assert "## Kapsam Dosyaları" in gmd
    assert "kareler/01.jpg" in gmd
    assert "find_by_name" not in gmd
    calls = [json.loads(ln) for ln in calls_log.read_text(encoding="utf-8").splitlines()]
    run_call = next(c for c in calls if "-p" in c)
    assert "--mode" not in run_call


def test_scoped_dizin_listele_mcp_tool(tmp_path: Any) -> None:
    """dizin_listele MCP aracı görev --oku kapsamındaki dosyaları listelemeli, dış yolları reddetmeli."""
    state = tmp_path / "st"
    state.mkdir()
    db_path = baton_kopru.get_kopru_db_path(str(state))
    allowed = tmp_path / "allowed"
    (allowed / "sub").mkdir(parents=True)
    (allowed / "a.jpg").write_text("1", encoding="utf-8")
    (allowed / "sub" / "b.png").write_text("2", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("nope", encoding="utf-8")

    tdir = state / "t_list"
    tdir.mkdir()
    (tdir / "meta.json").write_text(
        json.dumps({"etiket": "t_list", "durum": "calisiyor", "yaz": [], "oku": [str(allowed)]}),
        encoding="utf-8",
    )

    # Varsayılan kökleri ve desen filtresini doğrula
    res_all, err_all = baton_kopru.handle_mcp_tool_call(
        "dizin_listele",
        {},
        db_path=db_path,
        rol="gemini",
        etiket="t_list",
        state_root=str(state),
    )
    assert err_all is False
    assert res_all["adet"] == 2
    assert any(p.endswith("a.jpg") for p in res_all["dosyalar"])
    assert any(p.endswith("b.png") for p in res_all["dosyalar"])

    res_jpg, err_jpg = baton_kopru.handle_mcp_tool_call(
        "dizin_listele",
        {"desen": "*.jpg"},
        db_path=db_path,
        rol="gemini",
        etiket="t_list",
        state_root=str(state),
    )
    assert err_jpg is False
    assert res_jpg["adet"] == 1 and res_jpg["dosyalar"][0].endswith("a.jpg")

    # Kapsam dışı dizin fail-closed reddedilmeli
    res_oob, err_oob = baton_kopru.handle_mcp_tool_call(
        "dizin_listele",
        {"dizin": str(outside)},
        db_path=db_path,
        rol="gemini",
        etiket="t_list",
        state_root=str(state),
    )
    assert err_oob is True
    assert res_oob.get("hata")


def test_answered_and_cancelled_qa_mirrors_marked_read(tmp_path: Any) -> None:
    """soru_yanitla, sorulari_iptal_et ve zaman_asimi sonrası soru/yanıt ayna mesajları okundu=1 olmalı."""
    state = tmp_path / "st"
    state.mkdir()
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": []}}), encoding="utf-8")
    db_path = baton_kopru.get_kopru_db_path(str(state))

    q1 = baton_kopru.soru_ac(db_path, etiket="t1", soru="Hangi dosya?")
    ans1 = baton_kopru.soru_yanitla(db_path, yanit="a.py", soru_id=q1["id"], etiket="t1")
    assert ans1 is not None and ans1["durum"] == "yanitlandi"

    q2 = baton_kopru.soru_ac(db_path, etiket="t2", soru="İptal olacak soru?")
    assert baton_kopru.sorulari_iptal_et(db_path, "t2") == 1
    assert q2["id"]

    q3 = baton_kopru.soru_ac(db_path, etiket="t3", soru="Zaman aşımı?")
    res3 = baton_kopru.soru_bekle(db_path, q3["id"], zaman_asimi=0.1, poll_interval=0.05)
    assert res3["durum"] == "zaman_asimi"

    # Denetim kayıtları mesajlar tablosunda durmalı ama unread_messages == 0 olmalı
    all_msgs = baton_kopru.mesajlari_oku(
        db_path, sadece_okunmamis=False, okundu_isaretle=False
    )
    assert len(all_msgs) == 4  # 3 soru + 1 yanıt
    assert all(m["okundu"] is True for m in all_msgs)

    d_rep = doktor.run_doktor_checks(str(state), str(settings))
    assert d_rep["kopru_db"]["unread_messages"] == 0
    assert d_rep["kopru_db"]["pending_questions"] == 0
