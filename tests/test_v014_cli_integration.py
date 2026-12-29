"""End-to-end CLI integration tests for Baton Relay v0.14.0."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import textwrap
import zlib

import ajan
from baton import gorsel, mesajlar

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_png_bytes(width: int, height: int, *, fill: int = 0x7F) -> bytes:
    """Build a minimal valid RGBA PNG binary using stdlib zlib only."""

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    row = b"\x00" + (bytes([fill, 0x40, 0xC0, 0xFF]) * width)
    idat = zlib.compress(row * height)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def _write_fake_agy(path: Path, body: str) -> str:
    path.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(body), encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o755)
    return str(path)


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
    env["AJAN_GUNCELLEME_KONTROL"] = "0"
    env["HOME"] = str(tmp_path / "home")
    env["USERPROFILE"] = str(tmp_path / "home")
    env["PYTHONUTF8"] = "1"
    (tmp_path / "home").mkdir(exist_ok=True)
    return env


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


def test_v014_devam_cikti_referans_and_non_destructive_v2(tmp_path: Path) -> None:
    """baton devam supports --cikti, --referans, --uzerine-yaz and non-destructive _v2 default."""
    counter_file = tmp_path / "round_counter.txt"
    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_devam.py",
        f"""
        import json, os, struct, sys, zlib

        if sys.argv[1:2] == ["models"]:
            sys.exit(0)

        def make_png(w, h):
            def chunk(t, d):
                return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
            ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
            rows = b"".join(b"\\x00" + (b"\\x88" * (w * 4)) for _ in range(h))
            return b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")

        counter_path = {str(counter_file)!r}
        n = 1
        if os.path.exists(counter_path):
            n = int(open(counter_path, encoding="utf-8").read().strip()) + 1
        with open(counter_path, "w", encoding="utf-8") as cf:
            cf.write(str(n))

        conv_id = "conv-devam-v014"
        brain = os.path.join(os.environ["BATON_AGY_DATA_DIR"], "brain", conv_id)
        os.makedirs(brain, exist_ok=True)
        w = 32 * n
        img_path = os.path.join(brain, f"poster_r{{n}}.png")
        with open(img_path, "wb") as f:
            f.write(make_png(w, 32))

        rapor = {{
            "ozet": f"Round {{n}} rendered at {{img_path}}",
            "degisen_dosyalar": [img_path],
            "calistirilan_testler": ["read_file ok"],
            "acik_konular": [],
            "basarili": True,
        }}
        print(json.dumps({{"event": "init", "conversation_id": conv_id, "init": {{"model": "gemini-3.5-pro-high"}}}}), flush=True)
        print(json.dumps({{
            "event": "result",
            "result": {{
                "conversation_id": conv_id,
                "status": "SUCCESS",
                "response": json.dumps(rapor),
                "structured_output": rapor,
                "duration_seconds": 0.2,
            }},
        }}), flush=True)
        """,
    )

    proj = tmp_path / "proj"
    proj.mkdir()
    extra_ref_dir = tmp_path / "extra_refs"
    extra_ref_dir.mkdir()
    extra_ref = extra_ref_dir / "palette.png"
    extra_ref.write_bytes(_make_png_bytes(16, 16))
    out_png = proj / "out" / "poster.png"
    env = _base_env(tmp_path, fake_agy)

    # Round 1
    r1 = _run_baton(
        ["gorsel", "poster-v14", "-m", "Initial poster", "-o", str(out_png), "--bekle"],
        env=env,
        cwd=proj,
    )
    assert r1.returncode == 0, f"stdout={r1.stdout}\nstderr={r1.stderr}"
    assert gorsel.inspect_image(str(out_png))["width"] == 32

    # Error path: missing --referans leaves meta untouched
    r_bad_ref = _run_baton(
        ["devam", "poster-v14", "-m", "Bad ref", "--referans", str(tmp_path / "missing.png")],
        env=env,
        cwd=proj,
    )
    assert r_bad_ref.returncode == 1
    assert "Reference file not found" in r_bad_ref.stderr

    # Round 2: default non-destructive _v2 + extra --referans auto-mounted in oku
    r2 = _run_baton(
        [
            "devam",
            "poster-v14",
            "-m",
            "Use palette colors",
            "--referans",
            str(extra_ref),
            "--bekle",
        ],
        env=env,
        cwd=proj,
    )
    assert r2.returncode == 0, f"stdout={r2.stdout}\nstderr={r2.stderr}"
    out_v2 = proj / "out" / "poster_v2.png"
    assert gorsel.inspect_image(str(out_png))["width"] == 32
    assert gorsel.inspect_image(str(out_v2))["width"] == 64
    assert "poster_v2.png" in r2.stdout

    meta2 = json.loads((tmp_path / "state" / "poster-v14" / "meta.json").read_text(encoding="utf-8"))
    assert any(
        os.path.normcase(os.path.abspath(d)) == os.path.normcase(str(extra_ref_dir))
        for d in meta2["oku"]
    )
    assert str(extra_ref) in meta2["takip_mesaji"]

    # Round 3: explicit --cikti overrides output path without touching poster.png or poster_v2.png
    custom_out = proj / "out" / "custom_final.png"
    r3 = _run_baton(
        [
            "devam",
            "poster-v14",
            "-m",
            "Custom named export",
            "--cikti",
            str(custom_out),
            "--bekle",
        ],
        env=env,
        cwd=proj,
    )
    assert r3.returncode == 0, f"stdout={r3.stdout}\nstderr={r3.stderr}"
    assert gorsel.inspect_image(str(custom_out))["width"] == 96
    assert gorsel.inspect_image(str(out_png))["width"] == 32
    assert gorsel.inspect_image(str(out_v2))["width"] == 64

    # Round 4: without --cikti, previous tur_cikti is cleared and auto-versions to poster_v4.png
    r4 = _run_baton(
        ["devam", "poster-v14", "-m", "Another revision", "--bekle"],
        env=env,
        cwd=proj,
    )
    assert r4.returncode == 0, f"stdout={r4.stdout}\nstderr={r4.stderr}"
    out_v4 = proj / "out" / "poster_v4.png"
    assert gorsel.inspect_image(str(out_v4))["width"] == 128
    assert gorsel.inspect_image(str(custom_out))["width"] == 96

    # Round 5: explicit --uzerine-yaz overwrites original poster.png
    r5 = _run_baton(
        ["devam", "poster-v14", "-m", "Finalize original", "--uzerine-yaz", "--bekle"],
        env=env,
        cwd=proj,
    )
    assert r5.returncode == 0, f"stdout={r5.stdout}\nstderr={r5.stderr}"
    assert gorsel.inspect_image(str(out_png))["width"] == 160


def test_v014_durum_live_duration_resolved_model_and_effort_stall(tmp_path: Path) -> None:
    """baton durum shows live elapsed duration, resolved model/[gorsel], and effort-aware stall."""
    env = _base_env(tmp_path, "agy")
    state_root = tmp_path / "state"
    state_root.mkdir(parents=True)

    # Task 1: running gorsel task with xhigh model idle 250s -> NOT stalled (threshold 420s), live sure >= 245s
    t1 = state_root / "img-live"
    t1.mkdir()
    started_250s = (datetime.now() - timedelta(seconds=250)).isoformat()
    (t1 / "meta.json").write_text(
        json.dumps(
            {
                "etiket": "img-live",
                "model": None,
                "cozulmus_model": "gemini-3.5-pro-xhigh",
                "gorev_tipi": "gorsel",
                "durum": "calisiyor",
                "baslangic_zamani": started_250s,
                "pid": os.getpid(),
                "bekci_pid": None,
                "tur": 1,
                "sure_s": 0.0,
                "son_adim": "image-generator",
                "yazilan_dosyalar": [],
                "token_toplami": {"total_tokens": 0},
            }
        ),
        encoding="utf-8",
    )

    # Task 2: running low-effort task idle 250s -> STALLED (threshold 180s)
    t2 = state_root / "low-stuck"
    t2.mkdir()
    (t2 / "meta.json").write_text(
        json.dumps(
            {
                "etiket": "low-stuck",
                "model": "gemini-3.5-flash-low",
                "cozulmus_model": "gemini-3.5-flash-low",
                "durum": "calisiyor",
                "baslangic_zamani": started_250s,
                "pid": os.getpid(),
                "bekci_pid": None,
                "tur": 1,
                "sure_s": 0.0,
                "son_adim": "read_file",
                "yazilan_dosyalar": [],
                "token_toplami": {"total_tokens": 0},
            }
        ),
        encoding="utf-8",
    )

    r_json = _run_baton(["durum", "--json"], env=env, cwd=tmp_path)
    assert r_json.returncode == 0, f"stderr={r_json.stderr}"
    items = {it["etiket"]: it for it in json.loads(r_json.stdout)}

    img_item = items["img-live"]
    assert img_item["model"] == "gemini-3.5-pro-xhigh [gorsel]"
    assert img_item["cozulmus_model"] == "gemini-3.5-pro-xhigh"
    assert img_item["gorev_tipi"] == "gorsel"
    assert img_item["sure"] >= 245.0
    assert img_item["takili"] is False

    low_item = items["low-stuck"]
    assert low_item["sure"] >= 245.0
    assert low_item["takili"] is True
    assert "STALLED?" in low_item["son_adim"]

    r_tbl = _run_baton(["durum"], env=env, cwd=tmp_path)
    assert r_tbl.returncode == 0
    assert "gemini-3.5-pro-xhigh [gorsel]" in r_tbl.stdout
    assert "0.0s" not in r_tbl.stdout


def test_v014_503_auto_retry_cli_and_rapor(tmp_path: Path) -> None:
    """Baton retries transient 503 automatically and reports retry counts in baton rapor."""
    attempt_file = tmp_path / "attempt_count.txt"
    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_503.py",
        f"""
        import json, os, sys

        if sys.argv[1:2] == ["models"]:
            sys.exit(0)

        path = {str(attempt_file)!r}
        n = 1
        if os.path.exists(path):
            n = int(open(path, encoding="utf-8").read().strip()) + 1
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(n))

        if n <= 2:
            print("HTTP 503 Service Unavailable: backend overloaded", file=sys.stderr, flush=True)
            sys.exit(1)

        rapor = {{
            "ozet": "Recovered cleanly on attempt 3",
            "degisen_dosyalar": [],
            "calistirilan_testler": [],
            "acik_konular": [],
            "basarili": True,
        }}
        print(json.dumps({{"event": "init", "conversation_id": "conv-retry-ok", "init": {{"model": "gemini-3.5-pro-high"}}}}), flush=True)
        print(json.dumps({{
            "event": "result",
            "result": {{
                "conversation_id": "conv-retry-ok",
                "status": "SUCCESS",
                "response": json.dumps(rapor),
                "structured_output": rapor,
                "duration_seconds": 0.15,
            }},
        }}), flush=True)
        """,
    )

    env = _base_env(tmp_path, fake_agy)
    env["AJAN_503_BEKLEME"] = "0.01,0.01"

    # Reject invalid retry count cleanly
    r_bad = _run_baton(
        ["baslat", "bad-retry", "-m", "noop", "--yeniden-dene", "9"],
        env=env,
        cwd=tmp_path,
    )
    assert r_bad.returncode == 1
    assert "--yeniden-dene" in r_bad.stderr

    r_run = _run_baton(
        ["baslat", "retry-e2e", "-m", "Recover after 503", "--yeniden-dene", "2", "--bekle"],
        env=env,
        cwd=tmp_path,
    )
    assert r_run.returncode == 0, f"stdout={r_run.stdout}\nstderr={r_run.stderr}"

    r_rep_json = _run_baton(["rapor", "retry-e2e", "--json"], env=env, cwd=tmp_path)
    assert r_rep_json.returncode == 0
    payload = json.loads(r_rep_json.stdout)
    assert payload["durum"] == "bitti"
    assert payload["cozulmus_model"] == "gemini-3.5-pro-high"
    assert payload["yeniden_deneme"]["baton_deneme"] == 2
    assert payload["yeniden_deneme"]["toplam"] == 2

    r_rep_txt = _run_baton(["rapor", "retry-e2e"], env=env, cwd=tmp_path)
    assert r_rep_txt.returncode == 0
    assert "503 Retries:" in r_rep_txt.stdout
    assert "Baton auto-retries: 2" in r_rep_txt.stdout


def test_v014_gorsel_secenek_and_kiyasla_side_by_side_e2e(tmp_path: Path) -> None:
    """baton gorsel --secenek and baton compare race prompts in parallel and stitch a sheet."""
    fake_agy = _write_fake_agy(
        tmp_path / "fake_agy_compare.py",
        """
        import hashlib, json, os, struct, sys, zlib

        if sys.argv[1:2] == ["models"]:
            sys.exit(0)

        def make_png(w, h, fill):
            def chunk(t, d):
                return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
            ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
            row = b"\\x00" + (bytes([fill, 80, 180, 255]) * w)
            return b"\\x89PNG\\r\\n\\x1a\\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(row * h)) + chunk(b"IEND", b"")

        gem_md = ""
        if os.path.isfile("GEMINI.md"):
            gem_md = open("GEMINI.md", encoding="utf-8").read()
        digest = hashlib.sha256(gem_md.encode("utf-8")).hexdigest()[:10]
        conv_id = f"conv-cmp-{digest}"
        brain = os.path.join(os.environ["BATON_AGY_DATA_DIR"], "brain", conv_id)
        os.makedirs(brain, exist_ok=True)
        w = 64 if "Minimal" in gem_md or "two" in gem_md else 48
        fill = 210 if w == 64 else 40
        img_path = os.path.join(brain, f"variant_{digest}.png")
        with open(img_path, "wb") as f:
            f.write(make_png(w, 48, fill))

        rapor = {
            "ozet": f"Variant created at {img_path}",
            "degisen_dosyalar": [img_path],
            "calistirilan_testler": ["read_file ok"],
            "acik_konular": [],
            "basarili": True,
        }
        print(json.dumps({"event": "init", "conversation_id": conv_id, "init": {"model": "gemini-3.5-pro-high"}}), flush=True)
        print(json.dumps({
            "event": "result",
            "result": {
                "conversation_id": conv_id,
                "status": "SUCCESS",
                "response": json.dumps(rapor),
                "structured_output": rapor,
                "duration_seconds": 0.15,
            },
        }), flush=True)
        """,
    )

    proj = tmp_path / "proj"
    proj.mkdir()
    env = _base_env(tmp_path, fake_agy)

    # Conflict check: -m and --secenek together fails cleanly
    r_conflict = _run_baton(
        [
            "gorsel",
            "bad-cmp",
            "-m",
            "Single prompt",
            "--secenek",
            "Opt A",
            "--secenek",
            "Opt B",
        ],
        env=env,
        cwd=proj,
    )
    assert r_conflict.returncode == 1
    assert "--secenek" in r_conflict.stderr

    # 1. baton gorsel --secenek ... --json
    out_dir = proj / "cmp_out"
    r_cmp = _run_baton(
        [
            "gorsel",
            "banner-ab",
            "--secenek",
            "Warm neon cyberpunk poster",
            "--secenek",
            "Minimal monochrome studio poster",
            "--cikti",
            str(out_dir) + os.sep,
            "--bekle",
            "--json",
        ],
        env=env,
        cwd=proj,
    )
    assert r_cmp.returncode == 0, f"stdout={r_cmp.stdout}\nstderr={r_cmp.stderr}"
    payload = json.loads(r_cmp.stdout)
    assert payload["etiket"] == "banner-ab"
    assert len(payload["varyantlar"]) == 2
    assert [v["harf"] for v in payload["varyantlar"]] == ["A", "B"]
    assert all(v["durum"] == "bitti" for v in payload["varyantlar"])
    for v in payload["varyantlar"]:
        assert v["yol"] and os.path.isfile(v["yol"])
    sheet = payload["karsilastirma"]
    assert os.path.isfile(sheet["yol"])
    assert sheet["yontem"] in ("pillow", "ffmpeg", "html")

    # 2. baton compare (EN alias of kiyasla) without explicit --bekle
    grid_path = proj / "grid_out.png"
    r_alias = _run_baton(
        [
            "compare",
            "icon-race",
            "--variant",
            "Style one bold badge",
            "--variant",
            "Style two geometric glyph",
            "--compare-out",
            str(grid_path),
        ],
        env=env,
        cwd=proj,
    )
    assert r_alias.returncode == 0, f"stdout={r_alias.stdout}\nstderr={r_alias.stderr}"
    assert "Comparison sheet:" in r_alias.stdout
    assert grid_path.is_file() or grid_path.with_suffix(".html").is_file()


def test_v014_i18n_parity_and_ajan_facade_exports() -> None:
    """TR/EN message keys stay in 1:1 parity and ajan facade exports all v0.14.0 symbols."""
    assert set(mesajlar.MESSAGES["tr"]) == set(mesajlar.MESSAGES["en"])
    for sym in (
        "EFFORT_STALL_THRESHOLDS",
        "resolve_task_effort",
        "get_live_duration_seconds",
        "is_transient_503_error",
        "get_503_retry_config",
        "resolve_revision_output_path",
        "build_comparison_sheet",
        "prepare_kiyasla_configs",
        "format_compare_summary",
        "cmd_kiyasla",
    ):
        assert hasattr(ajan, sym), f"Missing facade export: {sym}"
