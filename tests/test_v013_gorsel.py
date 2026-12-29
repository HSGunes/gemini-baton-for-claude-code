"""Unit tests for baton.gorsel (Nano Banana image studio support)."""

from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
import zlib

import pytest

from baton import _platform, gorsel


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _make_png(
    width: int,
    height: int,
    *,
    color_type: int = 2,
    with_trns: bool = False,
) -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = _png_chunk(
        b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    )
    chunks = [sig, ihdr]
    if color_type == 3:
        chunks.append(_png_chunk(b"PLTE", b"\xff\x00\x00\x00\xff\x00"))
    if with_trns:
        trns_data = b"\x00\xff" if color_type == 3 else b"\x00\x00"
        chunks.append(_png_chunk(b"tRNS", trns_data))
    chunks.append(_png_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00")))
    chunks.append(_png_chunk(b"IEND", b""))
    return b"".join(chunks)


def _make_jpeg(
    width: int,
    height: int,
    *,
    sof_marker: int = 0xC0,
    with_app1_decoy: bool = True,
    fill_ff: bool = False,
) -> bytes:
    parts = [b"\xff\xd8"]
    if with_app1_decoy:
        # Embed a decoy SOF-like sequence inside APP1 to ensure segment skipping works.
        decoy = b"Exif\x00\x00\xff\xc0\x00\x0b\x08\x00\x01\x00\x01"
        parts.append(b"\xff\xe1" + struct.pack(">H", len(decoy) + 2) + decoy)
    if fill_ff:
        parts.append(b"\xff\xff\xff")
    sof_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    parts.append(
        b"\xff"
        + bytes([sof_marker])
        + struct.pack(">H", len(sof_payload) + 2)
        + sof_payload
    )
    parts.append(b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x00\xff\xd9")
    return b"".join(parts)


def _make_webp_vp8(width: int, height: int) -> bytes:
    payload = b"\x10\x00\x00\x9d\x01\x2a" + struct.pack("<HH", width, height) + b"\x00\x00"
    chunk = b"VP8 " + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _make_webp_vp8l(width: int, height: int, *, has_alpha: bool = False) -> bytes:
    bits = (
        ((width - 1) & 0x3FFF)
        | (((height - 1) & 0x3FFF) << 14)
        | ((1 if has_alpha else 0) << 28)
    )
    payload = b"\x2f" + struct.pack("<I", bits) + b"\x00\x00\x00"
    chunk = b"VP8L" + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _make_webp_vp8x(width: int, height: int, *, has_alpha: bool = False) -> bytes:
    flags = 0x10 if has_alpha else 0x00
    payload = (
        bytes([flags, 0, 0, 0])
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )
    chunk = b"VP8X" + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _setup_brain_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, conv_id: str = "conv-test-1"
) -> Path:
    data_dir = tmp_path / "agy_data"
    monkeypatch.setenv("BATON_AGY_DATA_DIR", str(data_dir))
    brain_dir = data_dir / "brain" / conv_id
    brain_dir.mkdir(parents=True, exist_ok=True)
    return brain_dir


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------


def test_public_constants() -> None:
    assert gorsel.SUPPORTED_IMAGE_FORMATS == ("png", "jpeg", "webp")
    assert gorsel.FORMAT_EXTENSIONS == {
        "png": ".png",
        "jpeg": ".jpg",
        "webp": ".webp",
    }
    assert gorsel.EXT_TO_FORMAT == {
        ".png": "png",
        ".jpg": "jpeg",
        ".jpeg": "jpeg",
        ".webp": "webp",
    }
    assert gorsel.KNOWN_ASPECT_RATIOS == (
        "1:1",
        "16:9",
        "9:16",
        "4:3",
        "3:4",
        "3:2",
        "2:3",
        "21:9",
    )


# ---------------------------------------------------------------------------
# inspect_image
# ---------------------------------------------------------------------------


def test_inspect_image_png_variants(tmp_path: Path) -> None:
    rgb_path = tmp_path / "rgb.png"
    rgb_bytes = _make_png(640, 480, color_type=2)
    rgb_path.write_bytes(rgb_bytes)
    assert gorsel.inspect_image(str(rgb_path)) == {
        "format": "png",
        "width": 640,
        "height": 480,
        "has_alpha": False,
        "size_bytes": len(rgb_bytes),
    }

    rgba_path = tmp_path / "rgba.png"
    rgba_bytes = _make_png(1024, 512, color_type=6)
    rgba_path.write_bytes(rgba_bytes)
    assert gorsel.inspect_image(str(rgba_path)) == {
        "format": "png",
        "width": 1024,
        "height": 512,
        "has_alpha": True,
        "size_bytes": len(rgba_bytes),
    }

    gray_a_path = tmp_path / "gray_alpha.png"
    gray_a_path.write_bytes(_make_png(128, 64, color_type=4))
    assert gorsel.inspect_image(str(gray_a_path))["has_alpha"] is True

    pal_opaque = tmp_path / "pal_opaque.png"
    pal_opaque.write_bytes(_make_png(32, 32, color_type=3, with_trns=False))
    assert gorsel.inspect_image(str(pal_opaque))["has_alpha"] is False

    pal_trns = tmp_path / "pal_trns.png"
    pal_trns.write_bytes(_make_png(32, 48, color_type=3, with_trns=True))
    info = gorsel.inspect_image(str(pal_trns))
    assert info["format"] == "png"
    assert info["width"] == 32
    assert info["height"] == 48
    assert info["has_alpha"] is True


def test_inspect_image_jpeg_sof0_and_sof2(tmp_path: Path) -> None:
    sof0_path = tmp_path / "baseline.jpg"
    sof0_bytes = _make_jpeg(1920, 1080, sof_marker=0xC0, with_app1_decoy=True, fill_ff=True)
    sof0_path.write_bytes(sof0_bytes)
    assert gorsel.inspect_image(str(sof0_path)) == {
        "format": "jpeg",
        "width": 1920,
        "height": 1080,
        "has_alpha": False,
        "size_bytes": len(sof0_bytes),
    }

    sof2_path = tmp_path / "progressive.jpeg"
    sof2_bytes = _make_jpeg(800, 1200, sof_marker=0xC2, with_app1_decoy=False)
    sof2_path.write_bytes(sof2_bytes)
    assert gorsel.inspect_image(str(sof2_path)) == {
        "format": "jpeg",
        "width": 800,
        "height": 1200,
        "has_alpha": False,
        "size_bytes": len(sof2_bytes),
    }


def test_inspect_image_webp_vp8_vp8l_vp8x(tmp_path: Path) -> None:
    vp8_path = tmp_path / "lossy.webp"
    vp8_bytes = _make_webp_vp8(1280, 720)
    vp8_path.write_bytes(vp8_bytes)
    assert gorsel.inspect_image(str(vp8_path)) == {
        "format": "webp",
        "width": 1280,
        "height": 720,
        "has_alpha": False,
        "size_bytes": len(vp8_bytes),
    }

    vp8l_no_a = tmp_path / "lossless_opaque.webp"
    vp8l_no_a.write_bytes(_make_webp_vp8l(512, 384, has_alpha=False))
    info_l0 = gorsel.inspect_image(str(vp8l_no_a))
    assert (info_l0["format"], info_l0["width"], info_l0["height"], info_l0["has_alpha"]) == (
        "webp",
        512,
        384,
        False,
    )

    vp8l_a = tmp_path / "lossless_alpha.webp"
    vp8l_a.write_bytes(_make_webp_vp8l(1024, 1024, has_alpha=True))
    info_l1 = gorsel.inspect_image(str(vp8l_a))
    assert (info_l1["format"], info_l1["width"], info_l1["height"], info_l1["has_alpha"]) == (
        "webp",
        1024,
        1024,
        True,
    )

    vp8x_no_a = tmp_path / "ext_opaque.webp"
    vp8x_no_a.write_bytes(_make_webp_vp8x(2560, 1440, has_alpha=False))
    info_x0 = gorsel.inspect_image(str(vp8x_no_a))
    assert (info_x0["format"], info_x0["width"], info_x0["height"], info_x0["has_alpha"]) == (
        "webp",
        2560,
        1440,
        False,
    )

    vp8x_a = tmp_path / "ext_alpha.webp"
    vp8x_a.write_bytes(_make_webp_vp8x(2048, 1024, has_alpha=True))
    info_x1 = gorsel.inspect_image(str(vp8x_a))
    assert (info_x1["format"], info_x1["width"], info_x1["height"], info_x1["has_alpha"]) == (
        "webp",
        2048,
        1024,
        True,
    )


def test_inspect_image_rejects_invalid_and_corrupt_files(tmp_path: Path) -> None:
    empty = tmp_path / "empty.png"
    empty.write_bytes(b"")
    text = tmp_path / "fake.png"
    text.write_text('{"error": "503 overloaded"}', encoding="utf-8")
    wav = tmp_path / "sound.webp"
    wav.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
    trunc = tmp_path / "trunc.png"
    trunc.write_bytes(b"\x89PNG")

    for bad in (
        str(empty),
        str(text),
        str(wav),
        str(trunc),
        str(tmp_path / "missing.png"),
        str(tmp_path),
        "",
        "bad\x00path.png",
    ):
        with pytest.raises(ValueError):
            gorsel.inspect_image(bad)


# ---------------------------------------------------------------------------
# validate_aspect_ratio & get_agy_brain_dir
# ---------------------------------------------------------------------------


def test_validate_aspect_ratio() -> None:
    assert gorsel.validate_aspect_ratio(None) is None
    assert gorsel.validate_aspect_ratio("") is None
    assert gorsel.validate_aspect_ratio("   ") is None
    for ratio in gorsel.KNOWN_ASPECT_RATIOS:
        assert gorsel.validate_aspect_ratio(ratio) == ratio
    assert gorsel.validate_aspect_ratio(" 16:9 ") == "16:9"
    assert gorsel.validate_aspect_ratio("1:99") == "1:99"
    assert gorsel.validate_aspect_ratio("99:1") == "99:1"

    for invalid in (
        "0:1",
        "1:0",
        "100:9",
        "16:100",
        "-16:9",
        "16/9",
        "16:9:1",
        "01:02",
        "square",
    ):
        with pytest.raises(ValueError):
            gorsel.validate_aspect_ratio(invalid)


def test_get_agy_brain_dir_env_precedence_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d1 = tmp_path / "baton_data"
    d2 = tmp_path / "agy_data"
    fake_home = tmp_path / "fake_home"

    monkeypatch.setenv("BATON_AGY_DATA_DIR", str(d1))
    monkeypatch.setenv("AGY_DATA_DIR", str(d2))
    assert gorsel.get_agy_brain_dir("abc-123") == os.path.realpath(
        os.path.join(str(d1), "brain", "abc-123")
    )

    monkeypatch.delenv("BATON_AGY_DATA_DIR")
    assert gorsel.get_agy_brain_dir("abc-123") == os.path.realpath(
        os.path.join(str(d2), "brain", "abc-123")
    )

    monkeypatch.delenv("AGY_DATA_DIR")
    monkeypatch.setenv("HOME", str(fake_home))
    assert gorsel.get_agy_brain_dir("abc-123") == os.path.realpath(
        os.path.join(str(fake_home), ".gemini", "antigravity-cli", "brain", "abc-123")
    )

    for bad_cid in ("", "  ", ".", "..", "../evil", "a/b", r"a\b", "bad\x00id", "C:evil"):
        with pytest.raises(ValueError):
            gorsel.get_agy_brain_dir(bad_cid)


# ---------------------------------------------------------------------------
# build_image_brief
# ---------------------------------------------------------------------------


def test_build_image_brief_tr_and_en() -> None:
    brief_tr = gorsel.build_image_brief(
        "Minimalist roket logosu",
        cikti="/proj/assets/logo.png",
        referanslar=["/proj/refs/sketch.png"],
        oran="1:1",
        seffaf=True,
        stil="flat vector",
        adet=2,
        hedef_format="png",
        lang="tr",
    )
    assert "image-generator" in brief_tr
    assert "Nano Banana" in brief_tr
    assert "Minimalist roket logosu" in brief_tr
    assert "/proj/refs/sketch.png" in brief_tr
    assert "1:1" in brief_tr
    assert "flat vector" in brief_tr
    assert "503" in brief_tr
    assert "read_file" in brief_tr
    assert "degisen_dosyalar" in brief_tr
    assert "ozet" in brief_tr
    assert "ÇALIŞTIRMA" in brief_tr
    assert "YAZMA" in brief_tr

    brief_en = gorsel.build_image_brief(
        "Minimalist rocket logo",
        cikti="/proj/assets/logo.png",
        referanslar=["/proj/refs/sketch.png"],
        oran="16:9",
        seffaf=True,
        stil="editorial illustration",
        adet=3,
        hedef_format="webp",
        lang="en",
    )
    assert "image-generator" in brief_en
    assert "Nano Banana" in brief_en
    assert "Minimalist rocket logo" in brief_en
    assert "/proj/refs/sketch.png" in brief_en
    assert "16:9" in brief_en
    assert "editorial illustration" in brief_en
    assert "WEBP" in brief_en
    assert "503" in brief_en
    assert "read_file" in brief_en
    assert "Do NOT run shell commands" in brief_en
    assert "do NOT write or copy files directly" in brief_en
    assert "degisen_dosyalar" in brief_en
    assert "ozet" in brief_en


# ---------------------------------------------------------------------------
# prepare_gorsel_config
# ---------------------------------------------------------------------------


def test_prepare_gorsel_config_valid_and_dedup(tmp_path: Path) -> None:
    ref_dir1 = tmp_path / "refs1"
    ref_dir2 = tmp_path / "refs2"
    ref_dir1.mkdir()
    ref_dir2.mkdir()
    r1 = ref_dir1 / "a.png"
    r2 = ref_dir1 / "b.png"
    r3 = ref_dir2 / "c.jpg"
    r1.write_bytes(_make_png(16, 16))
    r2.write_bytes(_make_png(16, 16))
    r3.write_bytes(_make_jpeg(16, 16))

    cfg = gorsel.prepare_gorsel_config(
        "hero-banner",
        prompt="Cyberpunk skyline at dusk",
        cikti="out/hero.png",
        referanslar=[str(r1), str(r2), str(r1), str(r3)],
        oran="16:9",
        seffaf=False,
        stil="cinematic",
        adet=2,
        hedef_format="JPG",
        cwd=str(tmp_path),
        lang="en",
    )
    assert len(cfg["oku_dirs"]) == 2
    assert os.path.normcase(cfg["oku_dirs"][0]) == os.path.normcase(str(ref_dir1))
    assert os.path.normcase(cfg["oku_dirs"][1]) == os.path.normcase(str(ref_dir2))
    ayar = cfg["gorsel_ayarlar"]
    assert len(ayar["referanslar"]) == 3
    assert ayar["format"] == "jpeg"
    assert ayar["oran"] == "16:9"
    assert ayar["adet"] == 2
    assert ayar["stil"] == "cinematic"
    assert ayar["seffaf"] is False
    assert ayar["cikti_dizin_mi"] is False
    assert ayar["cikti"] == os.path.abspath(os.path.join(str(tmp_path), "out", "hero.png"))

    # Default cikti when omitted
    cfg_default = gorsel.prepare_gorsel_config(
        "my-icon",
        prompt="App icon",
        hedef_format="auto",
        cwd=str(tmp_path),
    )
    assert cfg_default["gorsel_ayarlar"]["format"] == "otomatik"
    assert cfg_default["gorsel_ayarlar"]["cikti_dizin_mi"] is False
    assert cfg_default["gorsel_ayarlar"]["cikti"] == os.path.abspath(
        os.path.join(str(tmp_path), "my-icon")
    )

    # Trailing slash directory cikti
    cfg_dir_slash = gorsel.prepare_gorsel_config(
        "variants",
        prompt="Sticker pack",
        cikti="gallery/",
        cwd=str(tmp_path),
    )
    assert cfg_dir_slash["gorsel_ayarlar"]["cikti_dizin_mi"] is True

    # Existing directory cikti without trailing slash
    existing_dir = tmp_path / "existing_gallery"
    existing_dir.mkdir()
    cfg_existing_dir = gorsel.prepare_gorsel_config(
        "variants",
        prompt="Sticker pack",
        cikti=str(existing_dir),
        cwd=str(tmp_path),
    )
    assert cfg_existing_dir["gorsel_ayarlar"]["cikti_dizin_mi"] is True


def test_prepare_gorsel_config_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        gorsel.prepare_gorsel_config("t", prompt="   ", cwd=str(tmp_path))
    with pytest.raises(ValueError):
        gorsel.prepare_gorsel_config("t", prompt="ok", adet=0, cwd=str(tmp_path))
    with pytest.raises(ValueError):
        gorsel.prepare_gorsel_config("t", prompt="ok", adet=5, cwd=str(tmp_path))
    with pytest.raises(ValueError):
        gorsel.prepare_gorsel_config("t", prompt="ok", adet=True, cwd=str(tmp_path))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        gorsel.prepare_gorsel_config("t", prompt="ok", oran="0:16", cwd=str(tmp_path))
    with pytest.raises(ValueError):
        gorsel.prepare_gorsel_config("t", prompt="ok", hedef_format="gif", cwd=str(tmp_path))
    with pytest.raises(ValueError):
        gorsel.prepare_gorsel_config(
            "t",
            prompt="ok",
            referanslar=[str(tmp_path / "does_not_exist.png")],
            cwd=str(tmp_path),
        )
    with pytest.raises(ValueError):
        gorsel.prepare_gorsel_config(
            "t",
            prompt="ok",
            referanslar=[str(tmp_path)],
            cwd=str(tmp_path),
        )


# ---------------------------------------------------------------------------
# convert_image_format
# ---------------------------------------------------------------------------


def test_convert_image_format_cli_mock_and_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src.jpg"
    src.write_bytes(_make_jpeg(64, 64))
    dst = tmp_path / "out.png"

    # Disable Pillow so CLI path is exercised deterministically
    monkeypatch.setitem(sys.modules, "PIL", None)
    monkeypatch.setattr(_platform, "find_executable", lambda _name: None)
    ok, conv = gorsel.convert_image_format(str(src), str(dst), "png")
    assert (ok, conv) == (False, None)
    assert not dst.exists()

    # Mock ffmpeg as available and writing valid PNG to the last argv arg
    monkeypatch.setattr(
        _platform,
        "find_executable",
        lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    monkeypatch.setattr(_platform, "resolve_exec_cmd", lambda exe: [exe])

    def fake_run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        out_path = argv[-1]
        Path(out_path).write_bytes(_make_png(64, 64, color_type=2))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ok2, conv2 = gorsel.convert_image_format(str(src), str(dst), "png")
    assert (ok2, conv2) == (True, "ffmpeg")
    assert dst.is_file()
    assert gorsel.inspect_image(str(dst))["format"] == "png"

    # Verify sips is skipped for webp
    monkeypatch.setattr(
        _platform,
        "find_executable",
        lambda name: "/usr/bin/sips" if name == "sips" else None,
    )
    ok3, conv3 = gorsel.convert_image_format(str(src), str(tmp_path / "out.webp"), "webp")
    assert (ok3, conv3) == (False, None)

    # Verify fallback from failing magick -> succeeding ffmpeg and no leftover temp files
    conv_dir = tmp_path / "conv_clean"
    conv_dir.mkdir()
    dst_clean = conv_dir / "clean.png"
    called: list[str] = []
    monkeypatch.setattr(
        _platform,
        "find_executable",
        lambda name: f"/usr/bin/{name}" if name in ("magick", "ffmpeg") else None,
    )

    def fake_run_fallback(
        argv: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        called.append(argv[0])
        if "magick" in argv[0]:
            Path(argv[-1]).write_bytes(b"corrupt")
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        Path(argv[-1]).write_bytes(_make_png(64, 64, color_type=2))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run_fallback)
    ok4, conv4 = gorsel.convert_image_format(str(src), str(dst_clean), "png")
    assert (ok4, conv4) == (True, "ffmpeg")
    assert called == ["/usr/bin/magick", "/usr/bin/ffmpeg"]
    # No leftover temporary files in target directory
    assert [p.name for p in conv_dir.iterdir()] == ["clean.png"]


def test_convert_image_format_pillow_rgba_to_jpeg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pillow converter converts RGBA images to RGB before saving as JPEG."""
    import types

    src = tmp_path / "alpha.png"
    src.write_bytes(_make_png(48, 32, color_type=6))
    dst = tmp_path / "flat.jpg"

    saved_modes: list[str] = []

    class FakeImage:
        def __init__(self, mode: str, size: tuple[int, int]) -> None:
            self.mode = mode
            self.size = size
            self.info: dict[str, object] = {}

        def __enter__(self) -> FakeImage:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def convert(self, mode: str) -> FakeImage:
            return FakeImage(mode, self.size)

        def split(self) -> tuple[str, str, str, str]:
            return ("r", "g", "b", "a")

        def paste(self, _other: FakeImage, mask: object = None) -> None:
            assert mask == "a"

        def save(self, path: str, format: str = "", **_kwargs: object) -> None:
            saved_modes.append(self.mode)
            assert format == "JPEG"
            Path(path).write_bytes(_make_jpeg(self.size[0], self.size[1]))

    fake_pil = types.ModuleType("PIL")
    fake_image_mod = types.ModuleType("PIL.Image")
    fake_image_mod.open = lambda _p: FakeImage("RGBA", (48, 32))  # type: ignore[attr-defined]
    fake_image_mod.new = lambda mode, size, _color: FakeImage(mode, size)  # type: ignore[attr-defined]
    fake_pil.Image = fake_image_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "PIL", fake_pil)
    monkeypatch.setitem(sys.modules, "PIL.Image", fake_image_mod)

    ok, conv = gorsel.convert_image_format(str(src), str(dst), "jpeg")
    assert (ok, conv) == (True, "pillow")
    assert saved_modes == ["RGB"]
    assert gorsel.inspect_image(str(dst))["format"] == "jpeg"


def test_extract_image_paths_posix_and_windows() -> None:
    text = (
        r'Saved to `C:\Users\gunes\.gemini\antigravity-cli\brain\cid\hero.png` '
        r'and ![alt](file:///home/gunes/brain/cid/icon.webp) '
        r'plus /tmp/brain/cid/shot.jpeg.'
    )
    paths = gorsel._extract_image_paths_from_text(text)
    assert paths == [
        r"C:\Users\gunes\.gemini\antigravity-cli\brain\cid\hero.png",
        "/home/gunes/brain/cid/icon.webp",
        "/tmp/brain/cid/shot.jpeg",
    ]


def test_prepare_gorsel_config_os_sep_directory_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "sep", "\\")
    cfg = gorsel.prepare_gorsel_config(
        "win-test",
        prompt="Icon",
        cikti="out_dir\\",
        cwd=str(tmp_path),
    )
    assert cfg["gorsel_ayarlar"]["cikti_dizin_mi"] is True


# ---------------------------------------------------------------------------
# deliver_generated_images
# ---------------------------------------------------------------------------


def test_deliver_happy_path_file_and_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_dir = _setup_brain_env(tmp_path, monkeypatch, "conv-happy")
    img1 = brain_dir / "gen_1.png"
    img2 = brain_dir / "gen_2.jpg"
    img1.write_bytes(_make_png(512, 512, color_type=6))
    img2.write_bytes(_make_jpeg(800, 600))

    # 1. File target with extension
    task_dir = tmp_path / "task_file"
    task_dir.mkdir()
    out_file = tmp_path / "deliver" / "logo.png"
    meta = {
        "etiket": "logo-task",
        "tur": 1,
        "conversation_id": "conv-happy",
        "gorsel": {
            "cikti": str(out_file),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
            "seffaf": True,
        },
    }
    res = gorsel.deliver_generated_images(
        str(task_dir),
        meta,
        rapor={"degisen_dosyalar": [str(img1)], "ozet": "Generated logo"},
    )
    assert res["hata"] is None
    assert res["uyarilar"] == []
    assert res["tur"] == 1
    assert len(res["teslim_edilen"]) == 1
    item = res["teslim_edilen"][0]
    assert item["yol"] == str(out_file)
    assert Path(item["yol"]).is_file()
    assert item["arsiv_yol"] == str(task_dir / "gorseller" / "tur_1.png")
    assert Path(item["arsiv_yol"]).is_file()
    assert item["format"] == "png"
    assert (item["genislik"], item["yukseklik"]) == (512, 512)
    assert item["seffaf"] is True
    assert item["donusturuldu"] is False

    # 2. File target without extension dynamically appends true source extension
    out_no_ext = tmp_path / "deliver" / "banner"
    meta_jpg = {
        "etiket": "banner",
        "tur": 1,
        "conversation_id": "conv-happy",
        "gorsel": {
            "cikti": str(out_no_ext),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
        },
    }
    res_jpg = gorsel.deliver_generated_images(
        str(tmp_path / "task_jpg"),
        meta_jpg,
        rapor={"degisen_dosyalar": [str(img2)]},
    )
    assert res_jpg["hata"] is None
    assert res_jpg["teslim_edilen"][0]["yol"] == str(tmp_path / "deliver" / "banner.jpg")
    assert Path(res_jpg["teslim_edilen"][0]["yol"]).is_file()

    # 3. Directory target with multiple variants
    out_dir = tmp_path / "gallery"
    meta_dir = {
        "etiket": "pack",
        "tur": 1,
        "conversation_id": "conv-happy",
        "gorsel": {
            "cikti": str(out_dir),
            "cikti_dizin_mi": True,
            "adet": 2,
            "format": "otomatik",
        },
    }
    res_dir = gorsel.deliver_generated_images(
        str(tmp_path / "task_dir"),
        meta_dir,
        rapor={"degisen_dosyalar": [str(img1), str(img2)]},
    )
    assert res_dir["hata"] is None
    assert len(res_dir["teslim_edilen"]) == 2
    assert res_dir["teslim_edilen"][0]["yol"] == str(out_dir / "pack_1.png")
    assert res_dir["teslim_edilen"][1]["yol"] == str(out_dir / "pack_2.jpg")
    assert Path(res_dir["teslim_edilen"][0]["arsiv_yol"]).name == "tur_1_1.png"
    assert Path(res_dir["teslim_edilen"][1]["arsiv_yol"]).name == "tur_1_2.jpg"

    # 4. Single image to directory target uses <etiket>.<ext>
    single_dir = tmp_path / "single_gallery"
    meta_single_dir = {
        "etiket": "solo",
        "tur": 1,
        "conversation_id": "conv-happy",
        "gorsel": {
            "cikti": str(single_dir),
            "cikti_dizin_mi": True,
            "adet": 1,
            "format": "otomatik",
        },
    }
    res_sdir = gorsel.deliver_generated_images(
        str(tmp_path / "task_sdir"),
        meta_single_dir,
        rapor={"degisen_dosyalar": [str(img1)]},
    )
    assert res_sdir["teslim_edilen"][0]["yol"] == str(single_dir / "solo.png")

    # 5. Multiple variants to file target uses <stem>.<ext> and <stem>_2.<ext> + deduplication
    multi_file = tmp_path / "multi_file" / "hero.png"
    img1_b = brain_dir / "gen_1b.png"
    img1_b.write_bytes(_make_png(256, 256, color_type=2))
    meta_mfile = {
        "etiket": "hero",
        "tur": 1,
        "conversation_id": "conv-happy",
        "gorsel": {
            "cikti": str(multi_file),
            "cikti_dizin_mi": False,
            "adet": 2,
            "format": "otomatik",
        },
    }
    res_mfile = gorsel.deliver_generated_images(
        str(tmp_path / "task_mfile"),
        meta_mfile,
        rapor={
            "degisen_dosyalar": [str(img1), str(img1), str(img1_b)],
            "ozet": f"Also saw {img1}",
        },
    )
    assert [x["yol"] for x in res_mfile["teslim_edilen"]] == [
        str(tmp_path / "multi_file" / "hero.png"),
        str(tmp_path / "multi_file" / "hero_2.png"),
    ]

    # 6. Cap to 4 when adet is omitted and >4 images exist
    extra_imgs: list[str] = []
    for i in range(5):
        p = brain_dir / f"cap_{i}.png"
        p.write_bytes(_make_png(32, 32))
        extra_imgs.append(str(p))
    res_cap = gorsel.deliver_generated_images(
        str(tmp_path / "task_cap"),
        {
            "etiket": "cap",
            "tur": 1,
            "conversation_id": "conv-happy",
            "gorsel": {"cikti": str(tmp_path / "cap_out"), "cikti_dizin_mi": True},
        },
        rapor={"degisen_dosyalar": extra_imgs},
    )
    assert len(res_cap["teslim_edilen"]) == 4


def test_deliver_format_mismatch_converter_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_dir = _setup_brain_env(tmp_path, monkeypatch, "conv-conv")
    src_jpg = brain_dir / "photo.jpg"
    src_jpg.write_bytes(_make_jpeg(320, 240))

    # Case A: Mocked converter succeeds (JPEG -> PNG)
    def fake_convert(src: str, dst: str, fmt: str) -> tuple[bool, str | None]:
        assert fmt == "png"
        Path(dst).write_bytes(_make_png(320, 240, color_type=2))
        return True, "pillow"

    monkeypatch.setattr(gorsel, "convert_image_format", fake_convert)
    out_png = tmp_path / "converted" / "hero.png"
    meta = {
        "etiket": "hero",
        "tur": 1,
        "conversation_id": "conv-conv",
        "gorsel": {
            "cikti": str(out_png),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
        },
    }
    res_ok = gorsel.deliver_generated_images(
        str(tmp_path / "t_conv_ok"),
        meta,
        rapor={"degisen_dosyalar": [str(src_jpg)]},
    )
    assert res_ok["hata"] is None
    assert res_ok["uyarilar"] == []
    item = res_ok["teslim_edilen"][0]
    assert item["yol"] == str(out_png)
    assert item["format"] == "png"
    assert item["donusturuldu"] is True
    assert item["donusturucu"] == "pillow"

    # Case B: No converter available -> fallback preserves true extension (.jpg) + warning
    monkeypatch.setattr(gorsel, "convert_image_format", lambda _s, _d, _f: (False, None))
    out_png_fb = tmp_path / "fallback" / "hero.png"
    meta_fb = {
        "etiket": "hero",
        "tur": 1,
        "conversation_id": "conv-conv",
        "gorsel": {
            "cikti": str(out_png_fb),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
        },
    }
    res_fb = gorsel.deliver_generated_images(
        str(tmp_path / "t_conv_fb"),
        meta_fb,
        rapor={"degisen_dosyalar": [str(src_jpg)]},
    )
    assert res_fb["hata"] is None
    item_fb = res_fb["teslim_edilen"][0]
    expected_true_path = str(tmp_path / "fallback" / "hero.jpg")
    assert item_fb["yol"] == expected_true_path
    assert Path(expected_true_path).is_file()
    assert not out_png_fb.exists()
    assert item_fb["format"] == "jpeg"
    assert item_fb["donusturuldu"] is False
    assert item_fb["donusturucu"] is None
    assert len(res_fb["uyarilar"]) == 1
    assert ".jpg" in res_fb["uyarilar"][0]


def test_deliver_seffaf_warning_on_opaque_jpeg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_dir = _setup_brain_env(tmp_path, monkeypatch, "conv-alpha")
    src_jpg = brain_dir / "opaque.jpg"
    src_jpg.write_bytes(_make_jpeg(256, 256))
    out_jpg = tmp_path / "out" / "sticker.jpg"
    meta = {
        "etiket": "sticker",
        "tur": 1,
        "conversation_id": "conv-alpha",
        "gorsel": {
            "cikti": str(out_jpg),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
            "seffaf": True,
        },
    }
    res = gorsel.deliver_generated_images(
        str(tmp_path / "t_alpha"),
        meta,
        rapor={"degisen_dosyalar": [str(src_jpg)]},
    )
    assert res["hata"] is None
    assert res["teslim_edilen"][0]["seffaf"] is False
    assert any("--seffaf" in w for w in res["uyarilar"])


def test_deliver_multi_round_devam_archives_and_updates_cikti(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_dir = _setup_brain_env(tmp_path, monkeypatch, "conv-devam")
    task_dir = tmp_path / "task_devam"
    task_dir.mkdir()
    out_file = tmp_path / "assets" / "mascot.png"

    r1_img = brain_dir / "round1.png"
    r1_img.write_bytes(_make_png(512, 512, color_type=6))
    meta_r1 = {
        "etiket": "mascot",
        "tur": 1,
        "conversation_id": "conv-devam",
        "gorsel": {
            "cikti": str(out_file),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
        },
    }
    res1 = gorsel.deliver_generated_images(
        str(task_dir), meta_r1, rapor={"degisen_dosyalar": [str(r1_img)]}
    )
    assert res1["tur"] == 1
    assert gorsel.inspect_image(str(out_file))["width"] == 512
    assert (task_dir / "gorseller" / "tur_1.png").is_file()

    # Round 2 via baton devam (v0.14.0 default: non-destructive mascot_v2.png)
    r2_img = brain_dir / "round2.png"
    r2_img.write_bytes(_make_png(1024, 1024, color_type=6))
    meta_r2 = dict(meta_r1, tur=2)
    res2 = gorsel.deliver_generated_images(
        str(task_dir), meta_r2, rapor={"degisen_dosyalar": [str(r2_img)]}
    )
    out_v2 = tmp_path / "assets" / "mascot_v2.png"
    assert res2["tur"] == 2
    assert gorsel.inspect_image(str(out_file))["width"] == 512
    assert gorsel.inspect_image(str(out_v2))["width"] == 1024
    assert gorsel.inspect_image(str(task_dir / "gorseller" / "tur_1.png"))["width"] == 512
    assert gorsel.inspect_image(str(task_dir / "gorseller" / "tur_2.png"))["width"] == 1024

    # Round 3 with explicit uzerine_yaz=True overwrites original mascot.png
    r3_img = brain_dir / "round3.png"
    r3_img.write_bytes(_make_png(768, 768, color_type=6))
    meta_r3 = dict(
        meta_r1,
        tur=3,
        gorsel={**meta_r1["gorsel"], "uzerine_yaz": True},
    )
    res3 = gorsel.deliver_generated_images(
        str(task_dir), meta_r3, rapor={"degisen_dosyalar": [str(r3_img)]}
    )
    assert res3["tur"] == 3
    assert gorsel.inspect_image(str(out_file))["width"] == 768
    assert gorsel.inspect_image(str(out_v2))["width"] == 1024
    assert gorsel.inspect_image(str(task_dir / "gorseller" / "tur_3.png"))["width"] == 768


def test_deliver_security_boundary_rejects_outside_and_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_dir = _setup_brain_env(tmp_path, monkeypatch, "conv-sec")
    other_brain = tmp_path / "agy_data" / "brain" / "conv-other"
    other_brain.mkdir(parents=True, exist_ok=True)

    outside_img = tmp_path / "secret.png"
    outside_img.write_bytes(_make_png(100, 100))
    other_conv_img = other_brain / "other.png"
    other_conv_img.write_bytes(_make_png(100, 100))

    symlink_img = brain_dir / "escape.png"
    symlink_created = False
    try:
        os.symlink(str(outside_img), str(symlink_img))
        symlink_created = True
    except OSError:
        # Windows without symlink privilege
        symlink_created = False

    candidates = [str(outside_img), str(other_conv_img)]
    if symlink_created:
        candidates.append(str(symlink_img))

    out_file = tmp_path / "delivered" / "stolen.png"
    task_dir = tmp_path / "task_sec"
    task_dir.mkdir()
    meta = {
        "etiket": "sec",
        "tur": 1,
        "conversation_id": "conv-sec",
        "gorsel": {
            "cikti": str(out_file),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
        },
    }
    res = gorsel.deliver_generated_images(
        str(task_dir),
        meta,
        rapor={"degisen_dosyalar": candidates, "ozet": f"Saved at {outside_img}"},
        yanit_text=f"Image: {other_conv_img}",
    )
    assert res["teslim_edilen"] == []
    assert res["hata"] is not None
    assert not out_file.exists()
    assert len(res["uyarilar"]) >= 2

    # Ensure fallback scan ALSO rejects escaping symlink when degisen_dosyalar is empty
    if symlink_created:
        res_scan = gorsel.deliver_generated_images(str(task_dir), meta, rapor={})
        assert res_scan["teslim_edilen"] == []
        assert not out_file.exists()


def test_deliver_regex_extraction_and_fallback_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    brain_dir = _setup_brain_env(tmp_path, monkeypatch, "conv-fb")
    out_file = tmp_path / "out" / "extracted.png"

    # 1. Regex extraction from yanit_text (including trailing sentence period)
    img_text = brain_dir / "from_text.png"
    img_text.write_bytes(_make_png(400, 300))
    meta = {
        "etiket": "fb",
        "tur": 1,
        "conversation_id": "conv-fb",
        "gorsel": {
            "cikti": str(out_file),
            "cikti_dizin_mi": False,
            "adet": 1,
            "format": "otomatik",
        },
    }
    res_rx = gorsel.deliver_generated_images(
        str(tmp_path / "t_rx"),
        meta,
        rapor={"degisen_dosyalar": [], "ozet": "Done."},
        yanit_text=f"Generated asset saved to {img_text}.",
    )
    assert res_rx["hata"] is None
    assert len(res_rx["teslim_edilen"]) == 1
    assert res_rx["teslim_edilen"][0]["genislik"] == 400

    # 2. Fallback scan of brain_dir with mtime filtering by baslangic_zamani
    old_img = brain_dir / "old.png"
    old_img.write_bytes(_make_png(111, 111))
    old_ts = time.time() - 3600.0
    os.utime(old_img, (old_ts, old_ts))
    os.utime(img_text, (old_ts, old_ts))

    new_img = brain_dir / "sub" / "fresh.png"
    new_img.parent.mkdir(parents=True, exist_ok=True)
    new_img.write_bytes(_make_png(777, 555))

    meta_scan = dict(
        meta,
        baslangic_zamani=(datetime.now() - timedelta(seconds=10)).isoformat(),
    )
    out_scan = tmp_path / "out" / "scanned.png"
    meta_scan["gorsel"] = dict(meta["gorsel"], cikti=str(out_scan))
    res_scan = gorsel.deliver_generated_images(
        str(tmp_path / "t_scan"),
        meta_scan,
        rapor={"degisen_dosyalar": [], "ozet": "No paths listed"},
    )
    assert res_scan["hata"] is None
    assert len(res_scan["teslim_edilen"]) == 1
    assert res_scan["teslim_edilen"][0]["genislik"] == 777
    assert res_scan["teslim_edilen"][0]["yukseklik"] == 555

    # 3. Fallback when timestamp filter leaves none -> falls back to all valid images in brain_dir
    meta_future = dict(
        meta_scan,
        baslangic_zamani=(datetime.now() + timedelta(hours=1)).isoformat(),
    )
    res_future = gorsel.deliver_generated_images(
        str(tmp_path / "t_future"),
        meta_future,
        rapor={},
    )
    assert res_future["hata"] is None
    assert len(res_future["teslim_edilen"]) == 1


def test_deliver_missing_or_invalid_conversation_id(tmp_path: Path) -> None:
    task_dir = tmp_path / "t_nocid"
    task_dir.mkdir()
    res_missing = gorsel.deliver_generated_images(
        str(task_dir), {"tur": 1, "gorsel": {}}, rapor={}
    )
    assert res_missing["teslim_edilen"] == []
    assert res_missing["hata"] is not None

    res_bad = gorsel.deliver_generated_images(
        str(task_dir),
        {"tur": 1, "conversation_id": "../escape", "gorsel": {}},
        rapor={},
    )
    assert res_bad["teslim_edilen"] == []
    assert res_bad["hata"] is not None


# ---------------------------------------------------------------------------
# format_gorsel_summary
# ---------------------------------------------------------------------------


def test_format_gorsel_summary_tr_and_en() -> None:
    sonuc = {
        "tur": 2,
        "teslim_edilen": [
            {
                "yol": "/tmp/logo.png",
                "arsiv_yol": "/tmp/task/gorseller/tur_2.png",
                "kaynak": "/tmp/brain/c/logo.jpg",
                "format": "png",
                "genislik": 1024,
                "yukseklik": 1024,
                "seffaf": True,
                "boyut": 20480,
                "donusturuldu": True,
                "donusturucu": "pillow",
            }
        ],
        "uyarilar": ["Test warning"],
        "hata": None,
    }
    tr_lines = gorsel.format_gorsel_summary(sonuc, lang="tr")
    tr_joined = "\n".join(tr_lines)
    assert "Tur 2" in tr_joined
    assert "/tmp/logo.png" in tr_joined
    assert "1024x1024" in tr_joined
    assert "PNG" in tr_joined
    assert "şeffaf" in tr_joined
    assert "dönüştürüldü: pillow" in tr_joined
    assert "Uyarı: Test warning" in tr_joined

    en_lines = gorsel.format_gorsel_summary(sonuc, lang="en")
    en_joined = "\n".join(en_lines)
    assert "Round 2" in en_joined
    assert "alpha" in en_joined
    assert "converted: pillow" in en_joined
    assert "Warning: Test warning" in en_joined

    fail_lines = gorsel.format_gorsel_summary(
        {"tur": 1, "teslim_edilen": [], "uyarilar": [], "hata": "No images"},
        lang="en",
    )
    assert any("No images" in line for line in fail_lines)
