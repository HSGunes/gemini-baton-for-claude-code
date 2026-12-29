"""Unit tests for v0.14.0 Image Studio v2: versioned delivery and A/B comparison sheets."""

from __future__ import annotations

import os
from pathlib import Path
import struct
import subprocess
import sys
import zlib

import pytest

from baton import _platform, gorsel


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _make_real_png(
    width: int,
    height: int,
    *,
    color: tuple[int, ...] = (40, 120, 220),
    alpha: bool = False,
) -> bytes:
    """Create a genuinely decodable RGB or RGBA PNG using Python stdlib only."""
    sig = b"\x89PNG\r\n\x1a\n"
    color_type = 6 if alpha else 2
    ihdr = _png_chunk(
        b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    )
    if alpha:
        pixel = bytes(color[:4] if len(color) >= 4 else (*color[:3], 180))
    else:
        pixel = bytes(color[:3])
    row = b"\x00" + pixel * width
    raw = row * height
    idat = _png_chunk(b"IDAT", zlib.compress(raw))
    iend = _png_chunk(b"IEND", b"")
    return sig + ihdr + idat + iend


def _make_real_jpeg(
    path: Path, width: int = 96, height: int = 64, color: tuple[int, int, int] = (200, 90, 60)
) -> Path:
    """Write a real decodable JPEG if Pillow is available, else a valid JPEG header stub."""
    try:
        from PIL import Image  # type: ignore[import-not-found]

        img = Image.new("RGB", (width, height), color)
        img.save(str(path), format="JPEG", quality=85)
        return path
    except Exception:
        sof_payload = (
            struct.pack(">BHHB", 8, height, width, 3)
            + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
        )
        data = (
            b"\xff\xd8\xff\xc0"
            + struct.pack(">H", len(sof_payload) + 2)
            + sof_payload
            + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x00\xff\xd9"
        )
        path.write_bytes(data)
        return path


def _setup_brain_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, conv_id: str = "conv-v014"
) -> Path:
    data_dir = tmp_path / "agy_data"
    monkeypatch.setenv("BATON_AGY_DATA_DIR", str(data_dir))
    brain_dir = data_dir / "brain" / conv_id
    brain_dir.mkdir(parents=True, exist_ok=True)
    return brain_dir


# ---------------------------------------------------------------------------
# resolve_revision_output_path
# ---------------------------------------------------------------------------


def test_resolve_revision_output_path_round1_and_overwrite(tmp_path: Path) -> None:
    base = str(tmp_path / "logo.png")
    assert gorsel.resolve_revision_output_path(base, 1) == (base, False)
    assert gorsel.resolve_revision_output_path(base, 0) == (base, False)
    assert gorsel.resolve_revision_output_path(base, 2, overwrite=True) == (base, False)
    assert gorsel.resolve_revision_output_path(str(tmp_path), 2, overwrite=True, is_dir=True) == (
        str(tmp_path),
        True,
    )


def test_resolve_revision_output_path_versioning_and_stripping(tmp_path: Path) -> None:
    base = tmp_path / "logo.png"
    assert gorsel.resolve_revision_output_path(str(base), 2) == (
        str(tmp_path / "logo_v2.png"),
        False,
    )

    # Round 3 from already-versioned _v2 strips _v2 -> _v3 (NOT _v2_v3)
    v2 = tmp_path / "logo_v2.png"
    assert gorsel.resolve_revision_output_path(str(v2), 3) == (
        str(tmp_path / "logo_v3.png"),
        False,
    )

    # Chained _v2_v3 also collapses cleanly
    chained = tmp_path / "logo_v2_v3.png"
    assert gorsel.resolve_revision_output_path(str(chained), 4) == (
        str(tmp_path / "logo_v4.png"),
        False,
    )

    # Preserves relative path when relative input is given
    assert gorsel.resolve_revision_output_path("assets/hero.jpg", 2) == (
        os.path.join("assets", "hero_v2.jpg"),
        False,
    )


def test_resolve_revision_output_path_collision_skip(tmp_path: Path) -> None:
    base = tmp_path / "banner.png"
    (tmp_path / "banner_v2.png").write_bytes(_make_real_png(8, 8))
    (tmp_path / "banner_v3.png").write_bytes(_make_real_png(8, 8))

    resolved, is_dir = gorsel.resolve_revision_output_path(str(base), 2)
    assert (resolved, is_dir) == (str(tmp_path / "banner_v4.png"), False)

    # Extensionless stem checks sibling .png/.jpg/.jpeg/.webp collisions
    no_ext = tmp_path / "icon"
    (tmp_path / "icon_v2.webp").write_bytes(b"placeholder")
    (tmp_path / "icon_v3.jpg").write_bytes(b"placeholder")
    resolved_ne, is_dir_ne = gorsel.resolve_revision_output_path(str(no_ext), 2)
    assert (resolved_ne, is_dir_ne) == (str(tmp_path / "icon_v4"), False)


def test_resolve_revision_output_path_explicit_and_directory_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = str(tmp_path / "logo.png")
    out_dir = tmp_path / "exports"
    out_dir.mkdir()

    # Directory mode stays directory on tur > 1
    assert gorsel.resolve_revision_output_path(str(out_dir), 2, is_dir=True) == (
        str(out_dir),
        True,
    )

    # Explicit file path overrides round & is_dir
    exp_file = str(tmp_path / "custom" / "final.png")
    assert gorsel.resolve_revision_output_path(
        str(out_dir), 3, is_dir=True, explicit_cikti=exp_file
    ) == (os.path.abspath(exp_file), False)

    # Explicit existing directory detected as is_dir=True
    assert gorsel.resolve_revision_output_path(
        base, 2, is_dir=False, explicit_cikti=str(out_dir)
    ) == (os.path.abspath(str(out_dir)), True)

    # Explicit trailing slash detected as dir even if it does not exist yet
    new_dir = str(tmp_path / "fresh_dir") + "/"
    r_path, r_dir = gorsel.resolve_revision_output_path(
        base, 2, explicit_cikti=new_dir
    )
    assert r_path == os.path.abspath(str(tmp_path / "fresh_dir"))
    assert r_dir is True

    # Explicit tilde expansion uses _platform.get_home_dir()
    fake_home = tmp_path / "home_u"
    monkeypatch.setenv("HOME", str(fake_home))
    r_tilde, r_tilde_dir = gorsel.resolve_revision_output_path(
        base, 2, explicit_cikti="~/pics/final.png"
    )
    assert r_tilde == os.path.abspath(str(fake_home / "pics" / "final.png"))
    assert r_tilde_dir is False

    # Null byte in explicit_cikti rejected
    with pytest.raises(ValueError):
        gorsel.resolve_revision_output_path(base, 2, explicit_cikti="bad\x00.png")

    # Windows backslash trailing separator detection
    monkeypatch.setattr(os, "sep", "\\")
    _, win_is_dir = gorsel.resolve_revision_output_path(
        base, 2, explicit_cikti="win_out\\"
    )
    assert win_is_dir is True


# ---------------------------------------------------------------------------
# deliver_generated_images (non-destructive v0.14.0 rounds)
# ---------------------------------------------------------------------------


def test_deliver_round2_default_non_destructive_and_round3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_dir = _setup_brain_env(tmp_path, monkeypatch, "conv-ver")
    task_dir = tmp_path / "task_ver"
    task_dir.mkdir()
    out_file = tmp_path / "assets" / "logo.png"

    r1_img = brain_dir / "r1.png"
    r1_img.write_bytes(_make_real_png(64, 64, color=(200, 30, 30), alpha=True))
    meta_r1 = {
        "etiket": "logo",
        "tur": 1,
        "conversation_id": "conv-ver",
        "gorsel": {
            "cikti": str(out_file),
            "orijinal_cikti": str(out_file),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
        },
    }
    res1 = gorsel.deliver_generated_images(
        str(task_dir), meta_r1, rapor={"degisen_dosyalar": [str(r1_img)]}
    )
    assert res1["hata"] is None
    assert res1["teslim_edilen"][0]["yol"] == str(out_file)
    assert gorsel.inspect_image(str(out_file))["width"] == 64

    # Round 2 defaults to logo_v2.png, leaving logo.png untouched!
    r2_img = brain_dir / "r2.png"
    r2_img.write_bytes(_make_real_png(128, 128, color=(30, 200, 30), alpha=True))
    meta_r2 = dict(meta_r1, tur=2)
    res2 = gorsel.deliver_generated_images(
        str(task_dir), meta_r2, rapor={"degisen_dosyalar": [str(r2_img)]}
    )
    v2_file = tmp_path / "assets" / "logo_v2.png"
    assert res2["hata"] is None
    assert res2["teslim_edilen"][0]["yol"] == str(v2_file)
    assert gorsel.inspect_image(str(out_file))["width"] == 64
    assert gorsel.inspect_image(str(v2_file))["width"] == 128
    assert (task_dir / "gorseller" / "tur_1.png").is_file()
    assert (task_dir / "gorseller" / "tur_2.png").is_file()

    # Round 3 even if cikti was updated to logo_v2.png produces logo_v3.png
    r3_img = brain_dir / "r3.png"
    r3_img.write_bytes(_make_real_png(256, 256, color=(30, 30, 200), alpha=True))
    meta_r3 = {
        "etiket": "logo",
        "tur": 3,
        "conversation_id": "conv-ver",
        "gorsel": {
            "cikti": str(v2_file),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
        },
    }
    res3 = gorsel.deliver_generated_images(
        str(task_dir), meta_r3, rapor={"degisen_dosyalar": [str(r3_img)]}
    )
    v3_file = tmp_path / "assets" / "logo_v3.png"
    assert res3["hata"] is None
    assert res3["teslim_edilen"][0]["yol"] == str(v3_file)
    assert gorsel.inspect_image(str(v3_file))["width"] == 256
    assert gorsel.inspect_image(str(v2_file))["width"] == 128


def test_deliver_round2_overwrite_and_explicit_tur_cikti(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_dir = _setup_brain_env(tmp_path, monkeypatch, "conv-ovr")
    task_dir = tmp_path / "task_ovr"
    task_dir.mkdir()
    out_file = tmp_path / "out" / "hero.png"

    r1_img = brain_dir / "r1.png"
    r1_img.write_bytes(_make_real_png(64, 64))
    meta_base = {
        "etiket": "hero",
        "tur": 1,
        "conversation_id": "conv-ovr",
        "gorsel": {
            "cikti": str(out_file),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
        },
    }
    gorsel.deliver_generated_images(
        str(task_dir), meta_base, rapor={"degisen_dosyalar": [str(r1_img)]}
    )
    assert gorsel.inspect_image(str(out_file))["width"] == 64

    # uzerine_yaz=True overwrites hero.png in place
    r2_img = brain_dir / "r2.png"
    r2_img.write_bytes(_make_real_png(160, 120))
    meta_ovr = {
        **meta_base,
        "tur": 2,
        "gorsel": {**meta_base["gorsel"], "uzerine_yaz": True},
    }
    res_ovr = gorsel.deliver_generated_images(
        str(task_dir), meta_ovr, rapor={"degisen_dosyalar": [str(r2_img)]}
    )
    assert res_ovr["teslim_edilen"][0]["yol"] == str(out_file)
    assert gorsel.inspect_image(str(out_file))["width"] == 160
    assert not (tmp_path / "out" / "hero_v2.png").exists()

    # tur_cikti overrides everything cleanly
    custom_out = tmp_path / "custom" / "approved.png"
    r3_img = brain_dir / "r3.png"
    r3_img.write_bytes(_make_real_png(200, 100))
    meta_exp = {
        **meta_base,
        "tur": 3,
        "gorsel": {**meta_base["gorsel"], "tur_cikti": str(custom_out)},
    }
    res_exp = gorsel.deliver_generated_images(
        str(task_dir), meta_exp, rapor={"degisen_dosyalar": [str(r3_img)]}
    )
    assert res_exp["teslim_edilen"][0]["yol"] == str(custom_out)
    assert gorsel.inspect_image(str(custom_out))["width"] == 200
    assert gorsel.inspect_image(str(out_file))["width"] == 160


def test_deliver_round2_directory_mode_versioned_and_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_dir = _setup_brain_env(tmp_path, monkeypatch, "conv-dir")
    task_dir = tmp_path / "task_dir"
    task_dir.mkdir()
    gallery = tmp_path / "gallery"

    img_a = brain_dir / "a.png"
    img_b = brain_dir / "b.png"
    img_a.write_bytes(_make_real_png(48, 48))
    img_b.write_bytes(_make_real_png(72, 72))

    # Round 1: gallery/sticker.png
    meta_r1 = {
        "etiket": "sticker",
        "tur": 1,
        "conversation_id": "conv-dir",
        "gorsel": {
            "cikti": str(gallery),
            "cikti_dizin_mi": True,
            "adet": 2,
            "format": "otomatik",
        },
    }
    res1 = gorsel.deliver_generated_images(
        str(task_dir), meta_r1, rapor={"degisen_dosyalar": [str(img_a)]}
    )
    assert res1["teslim_edilen"][0]["yol"] == str(gallery / "sticker.png")

    # Round 2 with 2 variants -> sticker_v2.png & sticker_v2_2.png
    meta_r2 = dict(meta_r1, tur=2)
    res2 = gorsel.deliver_generated_images(
        str(task_dir), meta_r2, rapor={"degisen_dosyalar": [str(img_a), str(img_b)]}
    )
    assert [x["yol"] for x in res2["teslim_edilen"]] == [
        str(gallery / "sticker_v2.png"),
        str(gallery / "sticker_v2_2.png"),
    ]
    assert (gallery / "sticker.png").is_file()

    # Another round 2 call collides with sticker_v2.png -> auto-bumps to sticker_v3.png
    res2_again = gorsel.deliver_generated_images(
        str(task_dir), meta_r2, rapor={"degisen_dosyalar": [str(img_b)]}
    )
    assert res2_again["teslim_edilen"][0]["yol"] == str(gallery / "sticker_v3.png")

    # Directory mode with uzerine_yaz=True overwrites sticker.png
    meta_r2_ovr = {
        **meta_r1,
        "tur": 2,
        "gorsel": {**meta_r1["gorsel"], "uzerine_yaz": True},
    }
    res2_ovr = gorsel.deliver_generated_images(
        str(task_dir), meta_r2_ovr, rapor={"degisen_dosyalar": [str(img_b)]}
    )
    assert res2_ovr["teslim_edilen"][0]["yol"] == str(gallery / "sticker.png")
    assert gorsel.inspect_image(str(gallery / "sticker.png"))["width"] == 72


# ---------------------------------------------------------------------------
# prepare_kiyasla_configs
# ---------------------------------------------------------------------------


def test_prepare_kiyasla_configs_validation_errors(tmp_path: Path) -> None:
    # Fewer than 2 options
    with pytest.raises(ValueError):
        gorsel.prepare_kiyasla_configs("cmp", secenekler=[], cwd=str(tmp_path))
    with pytest.raises(ValueError):
        gorsel.prepare_kiyasla_configs("cmp", secenekler=["only one"], cwd=str(tmp_path))

    # More than 6 options
    with pytest.raises(ValueError):
        gorsel.prepare_kiyasla_configs(
            "cmp", secenekler=[f"opt {i}" for i in range(7)], cwd=str(tmp_path)
        )

    # String passed instead of list
    with pytest.raises(ValueError):
        gorsel.prepare_kiyasla_configs(
            "cmp", secenekler="ab", cwd=str(tmp_path)  # type: ignore[arg-type]
        )

    # Empty option prompt
    with pytest.raises(ValueError):
        gorsel.prepare_kiyasla_configs(
            "cmp", secenekler=["Valid prompt", "   "], cwd=str(tmp_path)
        )

    # Invalid shared option forwarded to prepare_gorsel_config
    with pytest.raises(ValueError):
        gorsel.prepare_kiyasla_configs(
            "cmp",
            secenekler=["A prompt", "B prompt"],
            oran="0:1",
            cwd=str(tmp_path),
        )
    with pytest.raises(ValueError):
        gorsel.prepare_kiyasla_configs(
            "cmp",
            secenekler=["A prompt", "B prompt"],
            hedef_format="bmp",
            cwd=str(tmp_path),
        )
    with pytest.raises(ValueError):
        gorsel.prepare_kiyasla_configs(
            "cmp",
            secenekler=["A prompt", "B prompt"],
            referanslar=[str(tmp_path / "missing_ref.png")],
            cwd=str(tmp_path),
        )


def test_prepare_kiyasla_configs_paths_and_shared_options(tmp_path: Path) -> None:
    ref_img = tmp_path / "refs" / "sketch.png"
    ref_img.parent.mkdir()
    ref_img.write_bytes(_make_real_png(32, 32))

    # 1. Default cikti=None
    cfg_default = gorsel.prepare_kiyasla_configs(
        "logo-ab",
        secenekler=["Flat geometric fox", "Watercolor minimalist fox", "3D clay fox"],
        referanslar=[str(ref_img)],
        oran="1:1",
        seffaf=True,
        stil="minimalist",
        hedef_format="png",
        cwd=str(tmp_path),
        lang="en",
    )
    expected_dir = os.path.abspath(str(tmp_path / "logo-ab_kiyas"))
    assert cfg_default["cikti_dizin"] == expected_dir
    assert cfg_default["karsilastirma_yol"] == os.path.join(
        expected_dir, "logo-ab_karsilastirma.png"
    )
    assert [v["harf"] for v in cfg_default["varyantlar"]] == ["A", "B", "C"]
    assert [v["etiket"] for v in cfg_default["varyantlar"]] == [
        "logo-ab-A",
        "logo-ab-B",
        "logo-ab-C",
    ]
    for v in cfg_default["varyantlar"]:
        assert v["hedef_cikti"] == os.path.join(expected_dir, f"logo-ab_{v['harf']}.png")
        ayar = v["prepared"]["gorsel_ayarlar"]
        assert ayar["oran"] == "1:1"
        assert ayar["seffaf"] is True
        assert ayar["stil"] == "minimalist"
        assert ayar["format"] == "png"
        assert ayar["adet"] == 1
        assert ayar["referanslar"] == [str(ref_img)]
        assert v["prepared"]["oku_dirs"] == [str(ref_img.parent)]

    # 2. File cikti with image ext becomes karsilastirma_yol; variants go in parent dir
    cfg_file = gorsel.prepare_kiyasla_configs(
        "hero",
        secenekler=["Sunset", "Midnight"],
        cikti="out/grid.png",
        cwd=str(tmp_path),
    )
    assert cfg_file["cikti_dizin"] == os.path.abspath(str(tmp_path / "out"))
    assert cfg_file["karsilastirma_yol"] == os.path.abspath(str(tmp_path / "out" / "grid.png"))
    assert cfg_file["varyantlar"][0]["hedef_cikti"] == os.path.abspath(
        str(tmp_path / "out" / "hero_A")
    )

    # 3. Directory cikti without image ext + explicit karsilastirma override
    cfg_dir = gorsel.prepare_kiyasla_configs(
        "pack",
        secenekler=["Opt 1", "Opt 2", "Opt 3", "Opt 4", "Opt 5", "Opt 6"],
        cikti="boards/run1",
        karsilastirma="summary/sheet.png",
        cwd=str(tmp_path),
    )
    assert cfg_dir["cikti_dizin"] == os.path.abspath(str(tmp_path / "boards" / "run1"))
    assert cfg_dir["karsilastirma_yol"] == os.path.abspath(
        str(tmp_path / "summary" / "sheet.png")
    )
    assert [v["harf"] for v in cfg_dir["varyantlar"]] == ["A", "B", "C", "D", "E", "F"]


# ---------------------------------------------------------------------------
# build_comparison_sheet
# ---------------------------------------------------------------------------


def test_build_comparison_sheet_validation_errors(tmp_path: Path) -> None:
    out_png = str(tmp_path / "sheet.png")
    with pytest.raises(ValueError):
        gorsel.build_comparison_sheet([], out_png)
    with pytest.raises(ValueError):
        gorsel.build_comparison_sheet([{"etiket": "A", "yol": None}], out_png)
    with pytest.raises(ValueError):
        gorsel.build_comparison_sheet(
            [{"etiket": "A"}, {"etiket": "B"}], ""
        )
    with pytest.raises(ValueError):
        gorsel.build_comparison_sheet(
            [{"etiket": "A"}, {"etiket": "B"}], "bad\x00.png"
        )
    with pytest.raises(ValueError):
        gorsel.build_comparison_sheet(
            [{"etiket": "A"}, {"etiket": "B"}], out_png, columns=0
        )
    with pytest.raises(ValueError):
        gorsel.build_comparison_sheet(
            [{"etiket": "A"}, {"etiket": "B"}], out_png, columns=True  # type: ignore[arg-type]
        )


def test_build_comparison_sheet_pillow_2up_4up_and_partial_failure(
    tmp_path: Path,
) -> None:
    pytest.importorskip("PIL")

    img_a = tmp_path / "a.png"
    img_b = tmp_path / "b.jpg"
    img_c = tmp_path / "c.png"
    img_d = tmp_path / "d.png"
    img_a.write_bytes(_make_real_png(200, 150, color=(220, 60, 60), alpha=True))
    _make_real_jpeg(img_b, 150, 200, color=(60, 180, 90))
    img_c.write_bytes(_make_real_png(180, 180, color=(60, 90, 220)))
    img_d.write_bytes(_make_real_png(240, 120, color=(210, 180, 40)))

    # 2-up PNG + JPEG with Turkish title
    out_2up = tmp_path / "out2" / "cmp_2up.png"
    res2 = gorsel.build_comparison_sheet(
        [
            {"etiket": "A", "prompt": "Kırmızı şeffaf roket logosu", "yol": str(img_a)},
            {"etiket": "B", "prompt": "Yeşil düz vektör ikon", "yol": str(img_b)},
        ],
        str(out_2up),
        title="Logo Karşılaştırması — Şeffaf Öğeler",
        lang="tr",
    )
    assert res2["yol"] == str(out_2up)
    assert res2["format"] == "png"
    assert res2["yontem"] == "pillow"
    assert res2["uyarilar"] == []
    assert res2["boyut"] == out_2up.stat().st_size > 0
    info2 = gorsel.inspect_image(str(out_2up))
    assert info2["format"] == "png"
    assert res2["genislik"] == info2["width"]
    assert res2["yukseklik"] == info2["height"]
    assert res2["genislik"] > res2["yukseklik"]  # 2-up side-by-side is wider than tall
    assert res2["secenekler"][0]["format"] == "png"
    assert (res2["secenekler"][0]["genislik"], res2["secenekler"][0]["yukseklik"]) == (200, 150)
    assert res2["secenekler"][1]["format"] == "jpeg"
    assert (res2["secenekler"][1]["genislik"], res2["secenekler"][1]["yukseklik"]) == (150, 200)
    # No leftover temporary files
    assert [p.name for p in out_2up.parent.iterdir()] == ["cmp_2up.png"]

    # 4-up (2x2 grid)
    out_4up = tmp_path / "out4" / "cmp_4up.png"
    res4 = gorsel.build_comparison_sheet(
        [
            {"etiket": "A", "baslik": "Variant A", "yol": str(img_a)},
            {"etiket": "B", "baslik": "Variant B", "yol": str(img_b)},
            {"etiket": "C", "baslik": "Variant C", "yol": str(img_c)},
            {"etiket": "D", "baslik": "Variant D", "yol": str(img_d)},
        ],
        str(out_4up),
        lang="en",
    )
    assert res4["yontem"] == "pillow"
    assert res4["format"] == "png"
    assert res4["yukseklik"] > res2["yukseklik"]  # 2 rows taller than 1 row

    # Partial failure tile (one valid PNG, one None + error, one missing file)
    out_partial = tmp_path / "partial" / "cmp_partial.png"
    res_p = gorsel.build_comparison_sheet(
        [
            {"etiket": "A", "prompt": "Working variant", "yol": str(img_a)},
            {"etiket": "B", "prompt": "Overloaded variant", "yol": None, "hata": "HTTP 503 capacity"},
            {"etiket": "C", "prompt": "Missing file", "yol": str(tmp_path / "missing.png")},
        ],
        str(out_partial),
        lang="en",
    )
    assert res_p["yontem"] == "pillow"
    assert res_p["format"] == "png"
    assert gorsel.inspect_image(str(out_partial))["format"] == "png"
    assert res_p["secenekler"][0]["hata"] is None
    assert res_p["secenekler"][1]["hata"] == "HTTP 503 capacity"
    assert res_p["secenekler"][2]["hata"] is not None


def test_build_comparison_sheet_ffmpeg_fallback_mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    img_a = tmp_path / "a.png"
    img_b = tmp_path / "b.png"
    img_c = tmp_path / "c.png"
    img_d = tmp_path / "d.png"
    for p in (img_a, img_b, img_c, img_d):
        p.write_bytes(_make_real_png(64, 64))

    # Disable Pillow so ffmpeg fallback runs deterministically
    monkeypatch.setitem(sys.modules, "PIL", None)
    monkeypatch.setattr(
        _platform,
        "find_executable",
        lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    monkeypatch.setattr(_platform, "resolve_exec_cmd", lambda exe: [exe])

    captured_cmds: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        captured_cmds.append(list(argv))
        Path(argv[-1]).write_bytes(_make_real_png(720, 240))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)

    # 2-up uses hstack
    out2 = tmp_path / "ff2" / "sheet2.png"
    res2 = gorsel.build_comparison_sheet(
        [
            {"etiket": "A", "prompt": "One", "yol": str(img_a)},
            {"etiket": "B", "prompt": "Two", "yol": str(img_b)},
        ],
        str(out2),
        lang="en",
    )
    assert res2["yontem"] == "ffmpeg"
    assert res2["format"] == "png"
    assert res2["genislik"] == 720
    assert res2["yukseklik"] == 240
    assert res2["uyarilar"] == []
    fc2 = captured_cmds[-1][captured_cmds[-1].index("-filter_complex") + 1]
    assert "hstack=inputs=2" in fc2

    # 4-up with 1 failed entry (3 valid -> 1 row hstack, warning about omitted D)
    # and 4 valid -> 2x2 xstack
    out4 = tmp_path / "ff4" / "sheet4.png"
    res4 = gorsel.build_comparison_sheet(
        [
            {"etiket": "A", "prompt": "1", "yol": str(img_a)},
            {"etiket": "B", "prompt": "2", "yol": str(img_b)},
            {"etiket": "C", "prompt": "3", "yol": str(img_c)},
            {"etiket": "D", "prompt": "4", "yol": str(img_d)},
        ],
        str(out4),
        lang="en",
    )
    assert res4["yontem"] == "ffmpeg"
    fc4 = captured_cmds[-1][captured_cmds[-1].index("-filter_complex") + 1]
    assert "xstack=inputs=4" in fc4

    out_omit = tmp_path / "ff_omit" / "omit.png"
    res_omit = gorsel.build_comparison_sheet(
        [
            {"etiket": "A", "prompt": "1", "yol": str(img_a)},
            {"etiket": "B", "prompt": "2", "yol": None, "hata": "failed"},
            {"etiket": "C", "prompt": "3", "yol": str(img_c)},
        ],
        str(out_omit),
        lang="tr",
    )
    assert res_omit["yontem"] == "ffmpeg"
    assert any("B" in w for w in res_omit["uyarilar"])

    # When fewer than 2 valid images exist, ffmpeg is skipped and HTML fallback is used
    out_one_valid = tmp_path / "ff_one" / "only_one.png"
    res_one = gorsel.build_comparison_sheet(
        [
            {"etiket": "A", "prompt": "1", "yol": str(img_a)},
            {"etiket": "B", "prompt": "2", "yol": None, "hata": "failed"},
        ],
        str(out_one_valid),
        lang="en",
    )
    assert res_one["yontem"] == "html"
    assert res_one["format"] == "html"


def test_build_comparison_sheet_real_ffmpeg_if_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _platform.find_executable("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    img_a = tmp_path / "ra.png"
    img_b = tmp_path / "rb.png"
    img_c = tmp_path / "rc.png"
    img_d = tmp_path / "rd.png"
    img_a.write_bytes(_make_real_png(96, 64, color=(200, 40, 40), alpha=True))
    img_b.write_bytes(_make_real_png(64, 96, color=(40, 200, 40)))
    img_c.write_bytes(_make_real_png(80, 80, color=(40, 40, 200)))
    img_d.write_bytes(_make_real_png(120, 60, color=(220, 180, 40)))

    monkeypatch.setitem(sys.modules, "PIL", None)
    out = tmp_path / "real_ff" / "grid4.png"
    res = gorsel.build_comparison_sheet(
        [
            {"etiket": "A", "yol": str(img_a)},
            {"etiket": "B", "yol": str(img_b)},
            {"etiket": "C", "yol": str(img_c)},
            {"etiket": "D", "yol": str(img_d)},
        ],
        str(out),
        lang="en",
    )
    assert res["yontem"] == "ffmpeg"
    assert res["format"] == "png"
    info = gorsel.inspect_image(str(out))
    assert info["format"] == "png"
    assert info["width"] == res["genislik"] and info["width"] > 0
    assert info["height"] == res["yukseklik"] and info["height"] > 0


def test_build_comparison_sheet_html_fallback_and_escaping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    img_a = tmp_path / "cmp_html" / "a.png"
    img_a.parent.mkdir(parents=True)
    img_a.write_bytes(_make_real_png(80, 60))

    # Disable both Pillow and ffmpeg
    monkeypatch.setitem(sys.modules, "PIL", None)
    monkeypatch.setattr(_platform, "find_executable", lambda _name: None)

    out_png = tmp_path / "cmp_html" / "sheet.png"
    res = gorsel.build_comparison_sheet(
        [
            {
                "etiket": "A",
                "prompt": '<script>alert("xss")</script> & clean',
                "yol": str(img_a),
            },
            {
                "etiket": "B",
                "prompt": "Second option",
                "yol": None,
                "hata": '<b>Boom</b> "503"',
            },
        ],
        str(out_png),
        title='<img src=x onerror="evil()"> Title',
        lang="en",
    )

    expected_html = tmp_path / "cmp_html" / "sheet.html"
    assert res["yol"] == str(expected_html)
    assert res["format"] == "html"
    assert res["yontem"] == "html"
    assert res["genislik"] is None
    assert res["yukseklik"] is None
    assert res["boyut"] == expected_html.stat().st_size > 0
    assert any("HTML" in w for w in res["uyarilar"])
    assert not out_png.exists()

    html_text = expected_html.read_text(encoding="utf-8")
    assert "<script>" not in html_text
    assert 'onerror="evil()"' not in html_text
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_text
    assert "&lt;b&gt;Boom&lt;/b&gt; &quot;503&quot;" in html_text
    assert 'src="a.png"' in html_text

    # Cross-drive relpath ValueError (Windows) falls back cleanly to file:// URI
    def fake_relpath(_p: str, _start: str) -> str:
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr(os.path, "relpath", fake_relpath)
    res_tr = gorsel.build_comparison_sheet(
        [
            {"etiket": "A", "prompt": "Birinci", "yol": str(img_a)},
            {"etiket": "B", "prompt": "İkinci", "yol": None, "hata": "Hata"},
        ],
        str(tmp_path / "cmp_html" / "win_fallback.png"),
        lang="tr",
    )
    assert res_tr["yontem"] == "html"
    assert any("HTML" in w for w in res_tr["uyarilar"])
    win_html = Path(res_tr["yol"]).read_text(encoding="utf-8")
    assert "file://" in win_html


# ---------------------------------------------------------------------------
# format_compare_summary
# ---------------------------------------------------------------------------


def test_format_compare_summary_tr_and_en() -> None:
    sample = {
        "yol": "/tmp/kiyas/sheet.png",
        "format": "png",
        "genislik": 1024,
        "yukseklik": 512,
        "boyut": 12288,
        "yontem": "pillow",
        "secenekler": [
            {
                "etiket": "A",
                "yol": "/tmp/kiyas/logo_A.png",
                "format": "png",
                "genislik": 512,
                "yukseklik": 512,
                "hata": None,
            },
            {
                "etiket": "B",
                "yol": None,
                "format": None,
                "genislik": None,
                "yukseklik": None,
                "hata": "HTTP 503 overloaded",
            },
        ],
        "uyarilar": ["Test warning"],
    }

    tr_out = "\n".join(gorsel.format_compare_summary(sample, lang="tr"))
    assert "Karşılaştırma sayfası:" in tr_out
    assert "/tmp/kiyas/sheet.png" in tr_out
    assert "1024x512" in tr_out
    assert "pillow" in tr_out
    assert "[A] /tmp/kiyas/logo_A.png (512x512, PNG)" in tr_out
    assert "[B] HATA: HTTP 503 overloaded" in tr_out
    assert "Uyarı: Test warning" in tr_out

    en_out = "\n".join(gorsel.format_compare_summary(sample, lang="en"))
    assert "Comparison sheet:" in en_out
    assert "[B] ERROR: HTTP 503 overloaded" in en_out
    assert "Warning: Test warning" in en_out

    # HTML fallback result (None dimensions) renders without "None"
    html_res = {
        "yol": "/tmp/kiyas/sheet.html",
        "format": "html",
        "genislik": None,
        "yukseklik": None,
        "boyut": 2048,
        "yontem": "html",
        "secenekler": [],
        "uyarilar": ["HTML fallback"],
    }
    html_out = "\n".join(gorsel.format_compare_summary(html_res, lang="en"))
    assert "None" not in html_out
    assert "HTML" in html_out
    assert "html" in html_out

    assert gorsel.format_compare_summary(None) == []  # type: ignore[arg-type]
