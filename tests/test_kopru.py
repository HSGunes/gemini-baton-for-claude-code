"""
test_kopru.py - Claude <-> Gemini iki yönlü haberleşme köprüsü (baton_kopru)
birim ve entegrasyon testleri. Gerçek agy/claude ikilisi çağrılmaz.
"""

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
import baton_kopru

AJAN_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ajan.py"))


@pytest.fixture
def isolated_env(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state_dir = tmp_path / "state"
    settings_path = tmp_path / "settings.json"
    state_dir.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps({"permissions": {"allow": []}}), encoding="utf-8"
    )

    # Sahte agy (sleep + normal mod destekli)
    fake_agy = tmp_path / "fake_agy.py"
    fake_agy.write_text(
        """#!/usr/bin/env python3
import json, os, sys, time
mode = os.environ.get("FAKE_AGY_MODE", "success")
print(json.dumps({"event": "init", "conversation_id": "conv-kopru-1", "init": {"model": "test"}}), flush=True)
if mode == "sleep":
    time.sleep(float(os.environ.get("FAKE_AGY_SLEEP", "10")))
res = {
    "event": "result",
    "result": {
        "conversation_id": "conv-kopru-1",
        "status": "SUCCESS",
        "response": json.dumps({
            "ozet": "Tamam",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": True,
        }),
        "duration_seconds": 0.2,
    },
}
print(json.dumps(res), flush=True)
""",
        encoding="utf-8",
    )
    fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IEXEC)

    # Sahte claude (-p JSON yanıtı + argv kaydı)
    claude_log = tmp_path / "fake_claude.log"
    fake_claude = tmp_path / "fake_claude.py"
    fake_claude.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys
with open({repr(str(claude_log))}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "depth": os.environ.get("BATON_DEPTH"), "cwd": os.getcwd()}}) + "\\n")
if os.environ.get("FAKE_CLAUDE_FAIL") == "1":
    sys.stderr.write("claude error\\n")
    sys.exit(1)
print(json.dumps({{
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "SAHTE_CLAUDE_YANIT",
    "session_id": "claude-sess-42",
    "total_cost_usd": 0.01,
}}))
""",
        encoding="utf-8",
    )
    fake_claude.chmod(fake_claude.stat().st_mode | stat.S_IEXEC)

    env = dict(os.environ)
    env["AJAN_DIZIN"] = str(state_dir)
    env["AJAN_AYAR"] = str(settings_path)
    env["AJAN_AGY"] = str(fake_agy)
    env["AJAN_CLAUDE"] = str(fake_claude)
    env["AJAN_DIL"] = "tr"
    for k in ("BATON_DEPTH", "BATON_MAX_DEPTH", "AJAN_KOPRU", "AJAN_KOPRU_DB"):
        env.pop(k, None)
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_AYAR", str(settings_path))
    monkeypatch.setenv("AJAN_AGY", str(fake_agy))
    monkeypatch.setenv("AJAN_CLAUDE", str(fake_claude))
    monkeypatch.setenv("AJAN_DIL", "tr")

    return {
        "env": env,
        "state_dir": state_dir,
        "db_path": str(state_dir / "kopru.db"),
        "claude_log": claude_log,
    }


def _run_baton(
    args: list[str], env: dict[str, str], timeout: float = 15.0
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, AJAN_PY, *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def test_mesaj_otobusu_ve_pano_cli(isolated_env: dict[str, Any]) -> None:
    """mesaj gonder/oku ve pano yaz/oku CLI komutları SQLite üstünden tutarlı çalışmalı."""
    env = isolated_env["env"]

    r1 = _run_baton(
        [
            "mesaj",
            "gonder",
            "--alici",
            "gemini",
            "--kanal",
            "gorev1",
            "--konu",
            "sozlesme",
            "-m",
            "API dönüşü dict kalsın",
        ],
        env=env,
    )
    assert r1.returncode == 0, r1.stderr
    assert "Mesaj gönderildi" in r1.stdout

    # Okunmamış mesajı oku (--json)
    r2 = _run_baton(["mesaj", "oku", "--alici", "gemini", "--json"], env=env)
    assert r2.returncode == 0
    msgs = json.loads(r2.stdout)
    assert len(msgs) == 1
    assert msgs[0]["icerik"] == "API dönüşü dict kalsın"
    assert msgs[0]["konu"] == "sozlesme"

    # İkinci okumada okunmamış kalmamış olmalı; --tumu yine gösterir
    r3 = _run_baton(["mesaj", "oku", "--alici", "gemini", "--json"], env=env)
    assert json.loads(r3.stdout) == []
    r4 = _run_baton(
        ["mesaj", "oku", "--alici", "gemini", "--tumu", "--json"], env=env
    )
    assert len(json.loads(r4.stdout)) == 1

    # Pano yaz/güncelle/oku (İngilizce takma adlarla birlikte)
    rp1 = _run_baton(["pano", "yaz", "api_v", "v1", "--yazar", "claude"], env=env)
    assert rp1.returncode == 0
    rp2 = _run_baton(["board", "set", "api_v", "v2", "--author", "gemini"], env=env)
    assert rp2.returncode == 0
    rp3 = _run_baton(["board", "get", "api_v", "--json"], env=env)
    assert rp3.returncode == 0
    entries = json.loads(rp3.stdout)
    assert len(entries) == 1
    assert entries[0]["deger"] == "v2"
    assert entries[0]["yazar"] == "gemini"


def test_canli_soru_cevap_bekle_cikis_4_ve_yanitla(
    isolated_env: dict[str, Any]
) -> None:
    """
    Çalışan görevden bekleyen soru açıldığında `baton bekle` çıkış 4 ile
    soruyu basmalı; `baton yanitla` yanıtı yazınca bekleyen `soru_ac_ve_bekle`
    kaldığı yerden uyanıp yanıtı almalı; görev başı soru sınırı uygulanmalı.
    """
    env = dict(isolated_env["env"], FAKE_AGY_MODE="sleep", FAKE_AGY_SLEEP="8")
    db_path = isolated_env["db_path"]

    # Görevi --kopru ile başlat (calisma/.agents/plugins/baton oluşur)
    r_start = _run_baton(
        ["baslat", "canli_g", "-m", "Görev", "--kopru"], env=env
    )
    assert r_start.returncode == 0, r_start.stderr
    plugin_dir = (
        isolated_env["state_dir"]
        / "canli_g"
        / "calisma"
        / ".agents"
        / "plugins"
        / "baton"
    )
    assert (plugin_dir / "plugin.json").is_file()
    mcp_cfg = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    assert "bridge" in mcp_cfg["mcpServers"]
    assert mcp_cfg["mcpServers"]["bridge"]["env"]["BATON_DEPTH"] == "1"
    assert "baton_bridge" in (
        isolated_env["state_dir"] / "canli_g" / "GEMINI.md"
    ).read_text(encoding="utf-8")

    # Arka planda Gemini'nin claude_sor çağrısını simüle et
    qa_result: dict[str, Any] = {}

    def ask_thread() -> None:
        qa_result["res"] = baton_kopru.soru_ac_ve_bekle(
            db_path,
            etiket="canli_g",
            soru="Fonksiyon async mi kalsın?",
            baglam="src/app.py:42",
            zaman_asimi=10.0,
            max_soru=2,
            poll_interval=0.05,
        )

    t = threading.Thread(target=ask_thread)
    t.start()

    # Soru DB'ye düşene kadar kısa bekle, sonra `baton bekle` çıkış 4 doğrulaması
    for _ in range(40):
        if baton_kopru.bekleyen_sorulari_getir(db_path, etiket="canli_g"):
            break
        time.sleep(0.05)

    r_wait = _run_baton(["bekle", "canli_g", "--zaman-asimi", "5"], env=env)
    assert r_wait.returncode == 4, (r_wait.stdout, r_wait.stderr)
    assert "SORU" in r_wait.stdout
    assert "Fonksiyon async mi kalsın?" in r_wait.stdout
    assert "baton yanitla canli_g" in r_wait.stdout

    # durum çıktısı da bekleyen soruyu göstermeli
    r_durum = _run_baton(["durum", "canli_g", "--json"], env=env)
    d_json = json.loads(r_durum.stdout)
    assert "bekleyen_soru" in d_json
    assert "SORU BEKLİYOR" in d_json["son_adim"]

    # Claude yanıtlasın -> ask_thread uyanır
    r_ans = _run_baton(
        ["yanitla", "canli_g", "-m", "Evet, async kalsın."], env=env
    )
    assert r_ans.returncode == 0, r_ans.stderr
    t.join(timeout=5.0)
    assert not t.is_alive()
    assert qa_result["res"]["durum"] == "yanitlandi"
    assert qa_result["res"]["yanit"] == "Evet, async kalsın."

    # 2. soru zaman aşımına düşsün, 3. soru kota sınırında (max_soru=2) reddedilsin
    r_to = baton_kopru.soru_ac_ve_bekle(
        db_path,
        etiket="canli_g",
        soru="2. soru",
        zaman_asimi=0.15,
        max_soru=2,
        poll_interval=0.05,
    )
    assert r_to["durum"] == "zaman_asimi"

    r_lim = baton_kopru.soru_ac_ve_bekle(
        db_path, etiket="canli_g", soru="3. soru", max_soru=2
    )
    assert r_lim["durum"] == "limit_asildi"

    # Görevi iptal edip temiz bitir
    _run_baton(["iptal", "canli_g"], env=env)


def test_ters_yon_claude_danis_ve_ozyineleme_kilidi(
    isolated_env: dict[str, Any], tmp_path: Any
) -> None:
    """
    `baton claude` salt-okunur (--permission-mode plan, sonnet) çağrı yapmalı,
    BATON_DEPTH=1 aktararak çocuk süreci kilitlemeli; BATON_DEPTH>=1 ortamında
    hem `baton claude` hem `baton baslat` özyinelemeyi reddetmelidir.
    """
    env = isolated_env["env"]
    work = tmp_path / "repo"
    work.mkdir()

    r_ok = _run_baton(
        [
            "claude",
            "-m",
            "Bu modülü bölelim mi?",
            "--dizin",
            str(work),
            "--json",
        ],
        env=env,
    )
    assert r_ok.returncode == 0, r_ok.stderr
    payload = json.loads(r_ok.stdout)
    assert payload["basarili"] is True
    assert payload["yanit"] == "SAHTE_CLAUDE_YANIT"
    assert payload["oturum_id"] == "claude-sess-42"

    # Sahte claude'a giden argümanlar ve derinlik kontrolü
    calls = [
        json.loads(ln)
        for ln in isolated_env["claude_log"].read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    assert len(calls) == 1
    argv = calls[0]["argv"]
    assert "--permission-mode" in argv
    assert argv[argv.index("--permission-mode") + 1] == "plan"
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob"
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert "--disable-slash-commands" in argv
    assert calls[0]["depth"] == "1"

    # Derinlik 1 iken hem `baton claude` hem `baton baslat` engellenmeli
    env_deep = dict(env, BATON_DEPTH="1")
    r_block_claude = _run_baton(["claude", "-m", "Tekrar sor"], env=env_deep)
    assert r_block_claude.returncode == 1
    assert "Özyineleme engellendi" in r_block_claude.stderr

    r_block_start = _run_baton(
        ["baslat", "ic_ice", "-m", "Yasak görev"], env=env_deep
    )
    assert r_block_start.returncode == 1
    assert "Özyineleme engellendi" in r_block_start.stderr
    assert not (isolated_env["state_dir"] / "ic_ice").exists()


def test_mcp_stdio_protokol_ve_araclar(isolated_env: dict[str, Any]) -> None:
    """`baton mcp` stdio JSON-RPC el sıkışması, tools/list ve araç çağrılarını doğru yürütmeli."""
    db_path = isolated_env["db_path"]

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "pano_yaz",
                "arguments": {"anahtar": "karar", "deger": "SQLite WAL"},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "pano_oku", "arguments": {"anahtar": "karar"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "claude_danis",
                "arguments": {"soru": "Mimari kontrol"},
            },
        },
    ]

    in_buf = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
    out_buf = io.StringIO()
    baton_kopru.run_mcp_server(
        db_path=db_path, rol="hepsi", etiket="test_mcp", stdin=in_buf, stdout=out_buf
    )

    responses = [
        json.loads(ln) for ln in out_buf.getvalue().splitlines() if ln.strip()
    ]
    assert len(responses) == 5  # notification yanıt üretmez
    assert responses[0]["result"]["serverInfo"]["name"] == "baton-bridge"

    tool_names = {t["name"] for t in responses[1]["result"]["tools"]}
    assert {
        "mesaj_gonder",
        "mesajlari_oku",
        "pano_yaz",
        "pano_oku",
        "sorulari_listele",
        "claude_sor",
        "soru_yanitla",
        "claude_danis",
    }.issubset(tool_names)

    pano_res = json.loads(responses[3]["result"]["content"][0]["text"])
    assert pano_res["adet"] == 1
    assert pano_res["kayitlar"][0]["deger"] == "SQLite WAL"

    danis_res = json.loads(responses[4]["result"]["content"][0]["text"])
    assert danis_res["basarili"] is True
    assert danis_res["yanit"] == "SAHTE_CLAUDE_YANIT"


def test_build_gemini_md_kopru_satiri(monkeypatch: pytest.MonkeyPatch) -> None:
    """kopru=True iken build_gemini_md TR ve EN için köprü rehberini eklemeli."""
    monkeypatch.setenv("AJAN_DIL", "tr")
    md_tr = ajan.build_gemini_md(["/src"], [], "G", kopru=True)
    assert "baton_bridge" in md_tr and "claude_sor" in md_tr
    assert "baton_bridge" not in ajan.build_gemini_md(["/src"], [], "G", kopru=False)

    monkeypatch.setenv("AJAN_DIL", "en")
    md_en = ajan.build_gemini_md(["/src"], [], "G", kopru=True)
    assert "baton_bridge" in md_en and "claude_sor" in md_en
    assert "max 3" not in md_en
    assert "en fazla 3" not in md_tr


def test_kopru_varsayilan_acik_ve_kopru_yok_bayragi(
    isolated_env: dict[str, Any]
) -> None:
    """
    `baslat` varsayılan olarak köprüyü açmalı; --kopru-yok/--no-bridge ve AJAN_KOPRU=0
    kapatmalı; --kopru ve --kopru-yok birlikte çıkış 1 vermelidir.
    """
    env = isolated_env["env"]
    state_dir = isolated_env["state_dir"]

    # 1. Varsayılan açık
    r_def = _run_baton(["baslat", "def_kopru", "-m", "Görev", "--bekle"], env=env)
    assert r_def.returncode == 0, r_def.stderr
    assert (
        state_dir / "def_kopru" / "calisma" / ".agents" / "plugins" / "baton" / "mcp_config.json"
    ).is_file()
    assert "baton_bridge" in (state_dir / "def_kopru" / "GEMINI.md").read_text(encoding="utf-8")

    # 2. --no-bridge ile kapalı
    r_off = _run_baton(
        ["start", "kapali_kopru", "-m", "Görev", "--no-bridge", "--wait"], env=env
    )
    assert r_off.returncode == 0, r_off.stderr
    assert not (
        state_dir / "kapali_kopru" / "calisma" / ".agents" / "plugins" / "baton"
    ).exists()
    assert "baton_bridge" not in (state_dir / "kapali_kopru" / "GEMINI.md").read_text(encoding="utf-8")

    # 3. AJAN_KOPRU=0 ile kapalı
    env_off = dict(env, AJAN_KOPRU="0")
    r_env_off = _run_baton(["baslat", "env_kopru_yok", "-m", "Görev", "--bekle"], env=env_off)
    assert r_env_off.returncode == 0, r_env_off.stderr
    assert not (
        state_dir / "env_kopru_yok" / "calisma" / ".agents" / "plugins" / "baton"
    ).exists()

    # 4. --kopru ve --kopru-yok çakışması -> çıkış 1, dizin oluşmaz
    r_conf = _run_baton(
        ["baslat", "cakis_kopru", "-m", "Görev", "--kopru", "--kopru-yok"], env=env
    )
    assert r_conf.returncode == 1
    assert "--kopru" in r_conf.stderr
    assert not (state_dir / "cakis_kopru").exists()


def test_paralel_yazma_ortusme_uyarisi(
    isolated_env: dict[str, Any], tmp_path: Any
) -> None:
    """Aynı --yaz dizinine paralel canlı görev açılınca stderr'de uyarı çıkmalı ama bloklamamalı."""
    work_dir = tmp_path / "shared_src"
    work_dir.mkdir()
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"permissions": {"allow": [f"write_file({work_dir})"]}}),
        encoding="utf-8",
    )
    env_sleep = dict(
        isolated_env["env"],
        AJAN_AYAR=str(settings_path),
        FAKE_AGY_MODE="sleep",
        FAKE_AGY_SLEEP="10",
    )

    r1 = _run_baton(
        ["baslat", "par_a", "-m", "A", "--yaz", str(work_dir)], env=env_sleep
    )
    assert r1.returncode == 0, r1.stderr

    r2 = _run_baton(
        ["baslat", "par_b", "-m", "B", "--yaz", str(work_dir)], env=env_sleep
    )
    assert r2.returncode == 0, r2.stderr
    assert "par_a" in r2.stderr
    assert "örtüşüyor" in r2.stderr or "overlaps" in r2.stderr

    _run_baton(["iptal", "par_a"], env=env_sleep)
    _run_baton(["iptal", "par_b"], env=env_sleep)


def test_rapor_json_ve_kopru_ozeti(isolated_env: dict[str, Any]) -> None:
    """`rapor --json` rapor.json + köprü kayıtlarını vermeli; metin modunda kayıt varsa göstermeli."""
    env = isolated_env["env"]
    db_path = isolated_env["db_path"]

    # Köprü kaydı olmayan görev -> metin raporunda köprü başlığı olmamalı
    r1 = _run_baton(["baslat", "temiz_rep", "-m", "x", "--bekle"], env=env)
    assert r1.returncode == 0, r1.stderr
    r_txt_clean = _run_baton(["rapor", "temiz_rep"], env=env)
    assert "Köprü Soruları:" not in r_txt_clean.stdout
    assert "Köprü Mesajları:" not in r_txt_clean.stdout

    # Köprü sorusu ve mesajı olan görev -> metin + JSON çıktısında görünmeli
    q = baton_kopru.soru_ac(db_path, etiket="temiz_rep", soru="Tip ne olsun?")
    baton_kopru.soru_yanitla(db_path, yanit="str", soru_id=q["id"], etiket="temiz_rep")
    baton_kopru.mesaj_gonder(
        db_path,
        gonderen="gemini:temiz_rep",
        alici="claude",
        icerik="Arayüz güncellendi",
        kanal="temiz_rep",
    )

    r_txt = _run_baton(["rapor", "temiz_rep"], env=env)
    assert r_txt.returncode == 0
    assert "Köprü Soruları:" in r_txt.stdout
    assert "Tip ne olsun?" in r_txt.stdout
    assert "Köprü Mesajları:" in r_txt.stdout
    assert "Arayüz güncellendi" in r_txt.stdout

    r_json = _run_baton(["rapor", "temiz_rep", "--json"], env=env)
    assert r_json.returncode == 0
    payload = json.loads(r_json.stdout)
    assert payload["etiket"] == "temiz_rep"
    assert payload["rapor"]["basarili"] is True
    assert len(payload["kopru_sorulari"]) == 1
    assert len(payload["kopru_mesajlari"]) >= 1

    # rapor.json olmadan da --json düzgün dönmeli
    no_rep_dir = isolated_env["state_dir"] / "raporsuz_g"
    no_rep_dir.mkdir(parents=True, exist_ok=True)
    ajan.save_meta(str(no_rep_dir), {"etiket": "raporsuz_g", "durum": "calisiyor", "tur": 1})
    r_no_rep = _run_baton(["rapor", "raporsuz_g", "--json"], env=env)
    assert r_no_rep.returncode == 0
    assert json.loads(r_no_rep.stdout)["rapor"] is None


def test_baton_doktor_ve_izole_home(
    isolated_env: dict[str, Any], tmp_path: Any
) -> None:
    """`baton doktor` izole HOME ile MCP, settings.json ve eksik agy durumlarını doğru raporlamalı."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = dict(isolated_env["env"], HOME=str(fake_home))

    # 1. MCP kayıtsız, çekirdek sağlıklı -> çıkış 0
    r1 = _run_baton(["doktor", "--json"], env=env)
    assert r1.returncode == 0, r1.stderr
    d1 = json.loads(r1.stdout)
    assert d1["ok"] is True
    assert d1["mcp_agy"]["ok"] is False
    assert d1["mcp_claude"]["ok"] is False

    # 2. MCP config dosyaları eklenince ok=True olmalı
    agy_cfg = fake_home / ".gemini" / "antigravity-cli" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg.write_text(json.dumps({"mcpServers": {"baton": {"command": "baton"}}}), encoding="utf-8")
    claude_cfg = fake_home / ".claude.json"
    claude_cfg.write_text(json.dumps({"mcpServers": {"baton": {"command": "baton"}}}), encoding="utf-8")

    r2 = _run_baton(["doctor", "--json"], env=env)
    assert r2.returncode == 0
    d2 = json.loads(r2.stdout)
    assert d2["mcp_agy"]["ok"] is True
    assert d2["mcp_claude"]["ok"] is True

    # 3. Bozuk settings.json -> çıkış 1
    bad_settings = tmp_path / "bad_settings.json"
    bad_settings.write_text("{broken", encoding="utf-8")
    r3 = _run_baton(["doktor", "--json"], env=dict(env, AJAN_AYAR=str(bad_settings)))
    assert r3.returncode == 1
    assert json.loads(r3.stdout)["settings"]["ok"] is False

    # 4. Eksik agy -> çıkış 1
    r4 = _run_baton(["doktor", "--json"], env=dict(env, AJAN_AGY="/nonexistent/agy_missing_xyz"))
    assert r4.returncode == 1
    assert json.loads(r4.stdout)["agy"]["ok"] is False


def test_mcp_gorev_durumu_ve_gorev_raporu_ve_dosyalar(
    isolated_env: dict[str, Any]
) -> None:
    """MCP gorev_durumu ve gorev_raporu araçları state_root'u okuyabilmeli; claude_danis dosyalar geçmeli."""
    env = isolated_env["env"]
    state_dir = isolated_env["state_dir"]
    db_path = isolated_env["db_path"]

    assert _run_baton(["baslat", "mcp_t1", "-m", "t", "--bekle"], env=env).returncode == 0

    st_res, st_err = baton_kopru.handle_mcp_tool_call(
        "gorev_durumu",
        {},
        db_path=db_path,
        rol="claude",
        state_root=str(state_dir),
    )
    assert not st_err
    assert any(g["etiket"] == "mcp_t1" for g in st_res["gorevler"])

    rep_res, rep_err = baton_kopru.handle_mcp_tool_call(
        "gorev_raporu",
        {"etiket": "mcp_t1"},
        db_path=db_path,
        rol="claude",
        state_root=str(state_dir),
    )
    assert not rep_err
    assert rep_res["rapor"]["basarili"] is True

    dan_res, dan_err = baton_kopru.handle_mcp_tool_call(
        "claude_danis",
        {"soru": "Kontrol et", "dosyalar": ["ajan.py", "baton_kopru.py"]},
        db_path=db_path,
        rol="gemini",
        state_root=str(state_dir),
    )
    assert not dan_err
    assert dan_res["basarili"] is True
    calls = [
        json.loads(ln)
        for ln in isolated_env["claude_log"].read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    assert "ajan.py, baton_kopru.py" in calls[-1]["argv"][calls[-1]["argv"].index("-p") + 1]


def test_extract_dogrulama_kesit() -> None:
    """Kısa çıktıyı aynen, uzun çıktıda baştaki hata bağlamı + son 30 satırı korumalı."""
    kisa = "\n".join(f"satir {i}" for i in range(20))
    assert ajan.extract_dogrulama_kesit(kisa) == kisa

    lines = [f"ok {i}" for i in range(100)]
    lines[10] = "FAILED test_kritik_hata"
    lines[11] = "AssertionError: beklenen 1, gelen 2"
    lines[99] = "1 failed, 99 passed"
    kesit = ajan.extract_dogrulama_kesit("\n".join(lines))
    assert "FAILED test_kritik_hata" in kesit
    assert "AssertionError: beklenen 1, gelen 2" in kesit
    assert "..." in kesit
    assert "1 failed, 99 passed" in kesit
    assert len(kesit.splitlines()) <= 46


def test_kopru_temizle_ve_run_bekci_mcp_adim(
    isolated_env: dict[str, Any], tmp_path: Any
) -> None:
    """
    kopru_temizle ve `baton temizle` eski okunmuş mesajları ve kapalı soruları silip
    okunmamış/bekleyen kayıtları korumalı; run_bekci MCP adımını 'mcp <ToolName>' yazmalıdır.
    """
    env = isolated_env["env"]
    db_path = isolated_env["db_path"]

    m_old = baton_kopru.mesaj_gonder(db_path, "claude", "gemini", "eski okunmus")
    m_unread = baton_kopru.mesaj_gonder(db_path, "claude", "gemini", "okunmamis")
    baton_kopru.mesajlari_oku(db_path, alici="gemini", sadece_okunmamis=True)
    # m_unread tekrar okunmamış olsun
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE mesajlar SET zaman = '2020-01-01T00:00:00' WHERE id = ?",
            (m_old["id"],),
        )
        conn.execute(
            "UPDATE mesajlar SET okundu = 0, zaman = '2020-01-01T00:00:00' WHERE id = ?",
            (m_unread["id"],),
        )
        conn.commit()

    q_closed = baton_kopru.soru_ac(db_path, etiket="old_t", soru="eski soru")
    baton_kopru.soru_yanitla(db_path, yanit="evet", soru_id=q_closed["id"], etiket="old_t")
    q_open = baton_kopru.soru_ac(db_path, etiket="open_t", soru="bekleyen soru")
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE sorular SET sorulma_zamani = '2020-01-01T00:00:00' WHERE id = ?",
            (q_closed["id"],),
        )
        conn.execute(
            "UPDATE sorular SET sorulma_zamani = '2020-01-01T00:00:00' WHERE id = ?",
            (q_open["id"],),
        )
        conn.commit()

    r_clean = _run_baton(["temizle", "--gun", "7"], env=env)
    assert r_clean.returncode == 0
    assert "temizlendi" in r_clean.stdout

    kalan_m = baton_kopru.mesajlari_oku(db_path, sadece_okunmamis=False, okundu_isaretle=False)
    kalan_ids = {m["id"] for m in kalan_m}
    assert m_old["id"] not in kalan_ids
    assert m_unread["id"] in kalan_ids
    # soru_ac/soru_yanitla tarafından açılan okunmamış bildirim mesajları da korunmalı
    assert {m["icerik"] for m in kalan_m} == {"okunmamis", "eski soru", "evet", "bekleyen soru"}
    kalan_q = baton_kopru.sorulari_listele(db_path, sadece_bekleyen=False)
    assert [q["id"] for q in kalan_q] == [q_open["id"]]

    # run_bekci call_mcp_tool -> son_adim = "mcp claude_sor"
    mcp_agy = tmp_path / "mcp_step_agy.py"
    mcp_agy.write_text(
        """#!/usr/bin/env python3
import json
print(json.dumps({"event": "init", "conversation_id": "conv-mcp-1", "init": {"model": "test"}}), flush=True)
print(json.dumps({
    "event": "step_update",
    "step_update": {
        "conversation_id": "conv-mcp-1",
        "step_index": 1,
        "state": "DONE",
        "step_type": "tool",
        "tool_name": "call_mcp_tool",
        "tool_info": {"parameters": {"ServerName": "baton_bridge", "ToolName": "claude_sor", "Arguments": {"soru": "x"}}},
    }
}), flush=True)
print(json.dumps({
    "event": "result",
    "result": {
        "conversation_id": "conv-mcp-1",
        "status": "SUCCESS",
        "response": json.dumps({"ozet": "ok", "degisen_dosyalar": [], "calistirilan_testler": [], "acik_konular": [], "basarili": True}),
        "duration_seconds": 0.1,
    }
}), flush=True)
""",
        encoding="utf-8",
    )
    mcp_agy.chmod(mcp_agy.stat().st_mode | stat.S_IEXEC)
    r_mcp = _run_baton(
        ["baslat", "mcp_adim", "-m", "t", "--bekle"],
        env=dict(env, AJAN_AGY=str(mcp_agy)),
    )
    assert r_mcp.returncode == 0, r_mcp.stderr
    meta = json.loads(
        (isolated_env["state_dir"] / "mcp_adim" / "meta.json").read_text(encoding="utf-8")
    )
    assert meta["son_adim"] == "mcp claude_sor"
