"""End-to-end CLI integration tests for Baton Relay v0.13.0 commands."""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import textwrap
import zlib
from pathlib import Path

import ajan
from baton import gorsel, mesajlar


def _make_png_bytes(width: int, height: int, *, rgba: bool = True) -> bytes:
    """Build a minimal valid PNG binary using stdlib zlib only."""
    color_type = 6 if rgba else 2
    bpp = 4 if rgba else 3

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    raw_rows = b"".join(b"\x00" + (b"\x7f" * (width * bpp)) for _ in range(height))
    idat = zlib.compress(raw_rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def _write_fake_agy(path: Path, body: str) -> str:
    """Write a cross-platform Python fake agy script (POSIX + Windows via .py)."""
    path.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(body), encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o755)
    return str(path)


def _run_baton(
    args: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "baton", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


REPO_ROOT = Path(__file__).resolve().parent.parent


def _base_env(tmp_path: Path, agy_script: str) -> dict[str, str]:
    env = dict(os.environ)
    prev_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{prev_pp}" if prev_pp else str(REPO_ROOT)
    )
    env["AJAN_DIZIN"] = str(tmp_path / "state")
    env["AJAN_AGY"] = agy_script
    env["BATON_AGY_DATA_DIR"] = str(tmp_path / "agy_data")
    env["AJAN_KOPRU"] = "0"
    env["AJAN_DIL"] = "en"
    env["HOME"] = str(tmp_path / "home")
    env["USERPROFILE"] = str(tmp_path / "home")
    env["PYTHONUTF8"] = "1"
    (tmp_path / "home").mkdir(exist_ok=True)
    return env


def test_gorsel_cli_e2e_delivery_and_devam_revision(tmp_path: Path) -> None:
    """baton gorsel delivers verified PNG atomically and baton devam updates it with round history."""
    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_img.py",
        """
        import json, os, struct, sys, zlib

        def make_png(w, h):
            def chunk(t, d):
                return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
            ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
            rows = b"".join(b"\\x00" + (b"\\xaa" * (w * 4)) for _ in range(h))
            return b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")

        argv = sys.argv[1:]
        conv_id = "conv-img-e2e-001"
        is_round2 = "--conversation" in argv
        data_dir = os.environ["BATON_AGY_DATA_DIR"]
        brain = os.path.join(data_dir, "brain", conv_id)
        os.makedirs(brain, exist_ok=True)

        if not is_round2:
            img_path = os.path.join(brain, "logo_r1.png")
            with open(img_path, "wb") as f:
                f.write(make_png(32, 32))
            summary = "Generated round 1 icon at " + img_path
        else:
            img_path = os.path.join(brain, "logo_r2.png")
            with open(img_path, "wb") as f:
                f.write(make_png(64, 32))
            summary = "Revised round 2 icon at " + img_path

        rapor = {
            "ozet": summary,
            "degisen_dosyalar": [img_path],
            "calistirilan_testler": ["read_file verified"],
            "acik_konular": [],
            "basarili": True,
        }
        print(json.dumps({"event": "init", "conversation_id": conv_id, "init": {"model": "gemini-neon"}}), flush=True)
        print(json.dumps({
            "event": "result",
            "result": {
                "conversation_id": conv_id,
                "status": "SUCCESS",
                "response": json.dumps(rapor),
                "structured_output": rapor,
                "duration_seconds": 0.25,
            },
        }), flush=True)
        """,
    )

    proj = tmp_path / "proj"
    proj.mkdir()
    # Put a .baton.json with write dirs to prove gorsel stays strictly read-only and never inherits yaz
    (proj / ".baton.json").write_text(
        json.dumps({"yaz": ["src"], "worktree": True}), encoding="utf-8"
    )
    (proj / "src").mkdir()
    ref_img = proj / "ref.png"
    ref_img.write_bytes(_make_png_bytes(16, 16, rgba=True))

    out_png = proj / "assets" / "logo.png"
    env = _base_env(tmp_path, fake_agy)

    # Round 1: baton image (EN alias) with --bekle --json
    r1 = _run_baton(
        [
            "image",
            "logo-e2e",
            "-m",
            "Minimal baton icon",
            "--cikti",
            str(out_png),
            "--referans",
            str(ref_img),
            "--oran",
            "1:1",
            "--seffaf",
            "--stil",
            "flat vector",
            "--bekle",
            "--json",
        ],
        env=env,
        cwd=proj,
    )
    assert r1.returncode == 0, f"stdout={r1.stdout}\nstderr={r1.stderr}"
    payload = json.loads(r1.stdout)
    assert payload["gorev_tipi"] == "gorsel"
    assert payload["durum"] == "bitti"
    assert out_png.is_file()

    info1 = gorsel.inspect_image(str(out_png))
    assert info1["format"] == "png"
    assert (info1["width"], info1["height"]) == (32, 32)
    assert info1["has_alpha"] is True

    g_sonuc = payload["gorsel_sonuc"]
    assert len(g_sonuc["teslim_edilen"]) == 1
    assert os.path.normcase(g_sonuc["teslim_edilen"][0]["yol"]) == os.path.normcase(
        str(out_png)
    )
    assert not g_sonuc["uyarilar"]

    # Verify zero settings.json created/modified & read-only meta
    meta1 = json.loads((tmp_path / "state" / "logo-e2e" / "meta.json").read_text(encoding="utf-8"))
    assert meta1["yaz"] == []
    assert meta1["sandbox"] is True
    assert meta1["worktree_path"] is None
    assert (tmp_path / "state" / "logo-e2e" / "gorseller" / "tur_1.png").is_file()

    # Round 2: baton devam preserves logo.png (32x32), delivers logo_v2.png (64x32), and archives tur_2.png
    r2 = _run_baton(
        ["devam", "logo-e2e", "-m", "Make it wider 2:1 dark theme", "--bekle"],
        env=env,
        cwd=proj,
    )
    assert r2.returncode == 0, f"stdout={r2.stdout}\nstderr={r2.stderr}"
    out_v2 = proj / "assets" / "logo_v2.png"
    assert out_v2.is_file()
    info1_after = gorsel.inspect_image(str(out_png))
    assert (info1_after["width"], info1_after["height"]) == (32, 32)
    info2 = gorsel.inspect_image(str(out_v2))
    assert (info2["width"], info2["height"]) == (64, 32)
    assert (tmp_path / "state" / "logo-e2e" / "gorseller" / "tur_1.png").is_file()
    assert (tmp_path / "state" / "logo-e2e" / "gorseller" / "tur_2.png").is_file()

    meta2 = json.loads((tmp_path / "state" / "logo-e2e" / "meta.json").read_text(encoding="utf-8"))
    assert len(meta2["gorsel_gecmisi"]) == 2
    assert meta2["gorsel_sonuc"]["tur"] == 2

    # baton rapor prints Delivered images section cleanly
    rr = _run_baton(["rapor", "logo-e2e"], env=env, cwd=proj)
    assert rr.returncode == 0
    assert "64x32" in rr.stdout

    # Round 3: explicit --uzerine-yaz overwrites original logo.png in-place
    r3 = _run_baton(
        ["devam", "logo-e2e", "-m", "Overwrite original logo", "--uzerine-yaz", "--bekle"],
        env=env,
        cwd=proj,
    )
    assert r3.returncode == 0, f"stdout={r3.stdout}\nstderr={r3.stderr}"
    info3 = gorsel.inspect_image(str(out_png))
    assert (info3["width"], info3["height"]) == (64, 32)
    assert out_v2.is_file()


def test_gorsel_cli_blocks_out_of_brain_exfiltration(tmp_path: Path) -> None:
    """Mock agy reporting a PNG outside brain/<conv_id>/ must NOT be copied to --cikti."""
    outside_png = tmp_path / "outside_secret.png"
    outside_png.write_bytes(_make_png_bytes(8, 8, rgba=False))

    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_escape.py",
        f"""
        import json
        conv_id = "conv-escape-001"
        rapor = {{
            "ozet": "Tried to reference outside file",
            "degisen_dosyalar": [{str(outside_png)!r}],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": True,
        }}
        print(json.dumps({{"event": "init", "conversation_id": conv_id, "init": {{"model": "gemini-neon"}}}}), flush=True)
        print(json.dumps({{
            "event": "result",
            "result": {{
                "conversation_id": conv_id,
                "status": "SUCCESS",
                "response": json.dumps(rapor),
                "structured_output": rapor,
                "duration_seconds": 0.1,
            }},
        }}), flush=True)
        """,
    )

    out_png = tmp_path / "target.png"
    env = _base_env(tmp_path, fake_agy)
    res = _run_baton(
        [
            "gorsel",
            "escape-test",
            "-m",
            "Icon",
            "--cikti",
            str(out_png),
            "--bekle",
            "--json",
        ],
        env=env,
        cwd=tmp_path,
    )
    assert res.returncode == 0
    payload = json.loads(res.stdout)
    assert not out_png.exists()
    assert payload["gorsel_sonuc"]["teslim_edilen"] == []
    assert payload["rapor"]["basarili"] is False


def test_medya_and_arastir_cli_e2e(tmp_path: Path) -> None:
    """baton medya (media) and baton arastir (research) run read-only sandboxed with expected metadata."""
    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_ro.py",
        """
        import json
        conv_id = "conv-ro-001"
        print(json.dumps({"event": "init", "conversation_id": conv_id, "init": {"model": "gemini-neon"}}), flush=True)
        print(json.dumps({
            "event": "result",
            "result": {
                "conversation_id": conv_id,
                "status": "SUCCESS",
                "response": "# Findings\\n- Verified evidence at 00:12 and page 2.",
                "duration_seconds": 0.2,
            },
        }), flush=True)
        """,
    )

    media_dir = tmp_path / "media"
    media_dir.mkdir()
    clip = media_dir / "demo.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
    doc = media_dir / "spec.pdf"
    doc.write_bytes(b"%PDF-1.4\n%%EOF\n")

    code_dir = tmp_path / "repo"
    code_dir.mkdir()
    (code_dir / "app.py").write_text("print('hi')\n", encoding="utf-8")

    env = _base_env(tmp_path, fake_agy)

    # 1. baton media (EN alias)
    rm = _run_baton(
        [
            "media",
            "vid-check",
            "-f",
            str(clip),
            "-f",
            str(doc),
            "-m",
            "Find UI glitches and compare against spec",
            "--zaman",
            "0:05-0:45",
            "--sayfa",
            "1-5",
            "--fps",
            "1",
            "--transkript",
            "--bekle",
            "--json",
        ],
        env=env,
        cwd=tmp_path,
    )
    assert rm.returncode == 0, f"stdout={rm.stdout}\nstderr={rm.stderr}"
    m_payload = json.loads(rm.stdout)
    assert m_payload["gorev_tipi"] == "medya"
    assert m_payload["durum"] == "bitti"
    m_meta = json.loads(
        (tmp_path / "state" / "vid-check" / "meta.json").read_text(encoding="utf-8")
    )
    assert m_meta["yaz"] == []
    assert m_meta["sandbox"] is True
    assert m_meta["serbest_cikti"] is True
    assert len(m_meta["oku"]) == 1  # deduplicated media_dir
    assert m_meta["medya_ayarlar"]["transkript"] is True
    assert m_meta["medya_ayarlar"]["zaman"] == "0:05-0:45"

    # 2. baton research (EN alias)
    rr = _run_baton(
        [
            "research",
            "sdk-audit",
            "-m",
            "Compare Antigravity SDK multimodal capabilities",
            "--oku",
            str(code_dir),
            "--alan",
            "https://antigravity.google/docs",
            "--odak",
            "streaming and quotas",
            "--derinlik",
            "deep",
            "--bekle",
            "--json",
        ],
        env=env,
        cwd=tmp_path,
    )
    assert rr.returncode == 0, f"stdout={rr.stdout}\nstderr={rr.stderr}"
    r_payload = json.loads(rr.stdout)
    assert r_payload["gorev_tipi"] == "arastir"
    assert r_payload["durum"] == "bitti"
    r_meta = json.loads(
        (tmp_path / "state" / "sdk-audit" / "meta.json").read_text(encoding="utf-8")
    )
    assert r_meta["yaz"] == []
    assert r_meta["sandbox"] is True
    assert r_meta["serbest_cikti"] is True
    assert r_meta["arastir_ayarlar"]["alanlar"] == ["antigravity.google"]
    assert r_meta["arastir_ayarlar"]["derinlik"] == "derin"

    # 3. baton ses / audio (audio-only shortcut)
    audio_file = media_dir / "voice_note.mp3"
    audio_file.write_bytes(b"ID3" + b"\x00" * 32)
    rs = _run_baton(
        [
            "audio",
            "voice-check",
            "-f",
            str(audio_file),
            "--zaman",
            "0:00-0:30",
            "--bekle",
            "--json",
        ],
        env=env,
        cwd=tmp_path,
    )
    assert rs.returncode == 0, f"stdout={rs.stdout}\nstderr={rs.stderr}"
    s_payload = json.loads(rs.stdout)
    assert s_payload["gorev_tipi"] == "ses"
    assert s_payload["durum"] == "bitti"
    s_meta = json.loads(
        (tmp_path / "state" / "voice-check" / "meta.json").read_text(encoding="utf-8")
    )
    assert s_meta["yaz"] == []
    assert s_meta["sandbox"] is True
    assert s_meta["serbest_cikti"] is True
    assert s_meta["medya_ayarlar"]["transkript"] is True

    # Non-audio file rejected cleanly by baton ses
    rs_bad = _run_baton(
        ["ses", "voice-bad", "-f", str(doc)],
        env=env,
        cwd=tmp_path,
    )
    assert rs_bad.returncode == 1
    assert "baton medya" in rs_bad.stderr


def test_v013_i18n_parity_and_facade_exports() -> None:
    """TR and EN message catalogs remain symmetric and ajan.py re-exports v0.13.0 APIs."""
    assert set(mesajlar.MESSAGES["tr"].keys()) == set(mesajlar.MESSAGES["en"].keys())
    for sym in (
        "cmd_gorsel",
        "cmd_medya",
        "cmd_ses",
        "cmd_arastir",
        "inspect_image",
        "deliver_generated_images",
        "prepare_gorsel_config",
        "detect_audio_container_issue",
        "normalize_audio_files",
        "classify_media_file",
        "prepare_medya_config",
        "prepare_ses_config",
        "normalize_domain",
        "prepare_arastir_config",
    ):
        assert hasattr(ajan, sym), f"Missing ajan facade export: {sym}"
