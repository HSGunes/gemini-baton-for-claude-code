"""Unit tests for v0.13.0 multimodal media analysis (baton/medya.py) and grounded research (baton/arastir.py)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from baton import arastir, medya


# ---------------------------------------------------------------------------
# baton.medya: classify_media_file
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "expected_kind", "expected_ext"),
    [
        # video
        ("demo.mp4", "video", ".mp4"),
        ("capture.webm", "video", ".webm"),
        ("CLIP.MOV", "video", ".mov"),
        # ses (audio)
        ("meeting.mp3", "ses", ".mp3"),
        ("voice.wav", "ses", ".wav"),
        ("memo.m4a", "ses", ".m4a"),
        ("track.aac", "ses", ".aac"),
        ("call.ogg", "ses", ".ogg"),
        ("note.opus", "ses", ".opus"),
        ("STUDIO.FLAC", "ses", ".flac"),
        # belge (document)
        ("spec.pdf", "belge", ".pdf"),
        ("report.docx", "belge", ".docx"),
        ("legacy.doc", "belge", ".doc"),
        ("deck.pptx", "belge", ".pptx"),
        ("slides.ppt", "belge", ".ppt"),
        ("draft.odt", "belge", ".odt"),
        ("TALK.ODP", "belge", ".odp"),
        # tablo (spreadsheet)
        ("budget.xlsx", "tablo", ".xlsx"),
        ("ledger.xls", "tablo", ".xls"),
        ("METRICS.ODS", "tablo", ".ods"),
        # gorsel (image)
        ("screen.png", "gorsel", ".png"),
        ("photo.jpg", "gorsel", ".jpg"),
        ("diagram.jpeg", "gorsel", ".jpeg"),
        ("banner.webp", "gorsel", ".webp"),
        ("iphone.heic", "gorsel", ".heic"),
        ("SHOT.HEIF", "gorsel", ".heif"),
    ],
)
def test_classify_media_file_all_five_kinds(
    tmp_path: Path,
    filename: str,
    expected_kind: str,
    expected_ext: str,
) -> None:
    """All supported extensions across all 5 media kinds classify accurately (case-insensitive)."""
    fpath = tmp_path / filename
    payload = b"dummy-media-bytes-" + filename.encode("utf-8")
    fpath.write_bytes(payload)

    info = medya.classify_media_file(str(fpath))
    assert info["yol"] == os.path.abspath(str(fpath))
    assert info["tur"] == expected_kind
    assert info["uzanti"] == expected_ext
    assert info["boyut"] == len(payload)


def test_classify_media_file_expands_home_via_platform(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """~ paths honor HOME via _platform.get_home_dir() on all OSes."""
    monkeypatch.setenv("HOME", str(tmp_path))
    media_file = tmp_path / "clips" / "sample.mp4"
    media_file.parent.mkdir(parents=True)
    media_file.write_bytes(b"video-data")

    info = medya.classify_media_file("~/clips/sample.mp4")
    assert info["yol"] == os.path.abspath(str(media_file))
    assert info["tur"] == "video"
    assert info["uzanti"] == ".mp4"
    assert info["boyut"] == 10


def test_classify_media_file_rejects_missing_dir_and_unsupported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing paths, directories, blank paths, and unsupported extensions raise ValueError."""
    missing = tmp_path / "missing.mp4"
    with pytest.raises(ValueError, match="bulunamadı|not found"):
        medya.classify_media_file(str(missing))

    sub_dir = tmp_path / "folder.mp4"
    sub_dir.mkdir()
    with pytest.raises(ValueError, match="dizin|directory"):
        medya.classify_media_file(str(sub_dir))

    unsupported = tmp_path / "archive.zip"
    unsupported.write_bytes(b"PK\x03\x04")
    with pytest.raises(ValueError) as exc_info:
        medya.classify_media_file(str(unsupported))
    err_msg = str(exc_info.value)
    assert ".mp4" in err_msg
    assert ".pdf" in err_msg
    assert ".xlsx" in err_msg
    assert ".png" in err_msg
    assert ".mp3" in err_msg

    # Verify EN error message as well
    monkeypatch.setenv("AJAN_DIL", "en")
    with pytest.raises(ValueError, match="Unsupported media format"):
        medya.classify_media_file(str(unsupported))

    with pytest.raises(ValueError):
        medya.classify_media_file("   ")

    with pytest.raises(ValueError):
        medya.classify_media_file("bad\x00.mp4")


# ---------------------------------------------------------------------------
# baton.medya: validators
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("00:10-00:45", "00:10-00:45"),
        ("0:05-1:30", "0:05-1:30"),
        ("00:01:00-00:05:30", "00:01:00-00:05:30"),
        ("1:02:03 - 1:05:00", "1:02:03-1:05:00"),
        ("10-45", "10-45"),
        ("0-30", "0-30"),
        ("10s-45s", "10s-45s"),
        ("10S - 45S", "10s-45s"),
        ("0.5s-12.5s", "0.5s-12.5s"),
    ],
)
def test_validate_time_range_valid(raw: str | None, expected: str | None) -> None:
    assert medya.validate_time_range(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "10",
        "45-10",
        "30-30",
        "01:00-00:59",
        "01:00-01:00",
        "01:00:00-00:59:59",
        "00:60-01:00",
        "00:60:00-01:00:00",
        "00:00:60-00:01:00",
        "-5-10",
        "10-20-30",
        "abc-def",
        "10ms-45ms",
        "1:5-2:3",
    ],
)
def test_validate_time_range_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        medya.validate_time_range(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("1", "1"),
        ("5", "5"),
        ("1-10", "1-10"),
        (" 3 - 12 ", "3-12"),
        ("5-5", "5-5"),
        ("1-100", "1-100"),
        ("10-109", "10-109"),
    ],
)
def test_validate_page_range_valid(raw: str | None, expected: str | None) -> None:
    assert medya.validate_page_range(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "0",
        "0-5",
        "10-5",
        "1-101",
        "10-110",
        "-1-5",
        "1-2-3",
        "abc",
        "1.5-3",
        "1-",
        "-5",
    ],
)
def test_validate_page_range_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        medya.validate_page_range(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        (0.2, 0.2),
        (1, 1.0),
        (2.5, 2.5),
        (24, 24.0),
        ("0.5", 0.5),
        (" 24 ", 24.0),
    ],
)
def test_validate_fps_valid(raw: Any, expected: float | None) -> None:
    assert medya.validate_fps(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        0,
        0.0,
        -1,
        -0.5,
        24.01,
        25,
        float("nan"),
        float("inf"),
        float("-inf"),
        "nan",
        "inf",
        "-inf",
        "abc",
        True,
        False,
    ],
)
def test_validate_fps_invalid(raw: Any) -> None:
    with pytest.raises(ValueError):
        medya.validate_fps(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("low", "low"),
        ("LOW", "low"),
        ("medium", "medium"),
        ("Medium", "medium"),
        ("high", "high"),
        ("HIGH", "high"),
        ("dusuk", "low"),
        ("DUSUK", "low"),
        ("düşük", "low"),
        ("orta", "medium"),
        ("ORTA", "medium"),
        ("yuksek", "high"),
        ("YUKSEK", "high"),
        ("yüksek", "high"),
    ],
)
def test_validate_resolution_valid(raw: str | None, expected: str | None) -> None:
    assert medya.validate_resolution(raw) == expected


@pytest.mark.parametrize("raw", ["ultra", "4k", "med", "bad", "123"])
def test_validate_resolution_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        medya.validate_resolution(raw)


# ---------------------------------------------------------------------------
# baton.medya: build_media_brief & prepare_medya_config
# ---------------------------------------------------------------------------


def test_prepare_medya_config_deduplicates_oku_dirs_and_applies_flags(
    tmp_path: Path,
) -> None:
    """prepare_medya_config deduplicates parent dirs and wires all options into brief & config."""
    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_a.mkdir()
    dir_b.mkdir()

    vid = dir_a / "walkthrough.mp4"
    img = dir_a / "error.png"
    sheet = dir_b / "metrics.xlsx"
    doc = dir_b / "spec.pdf"
    vid.write_bytes(b"0" * 2048)
    img.write_bytes(b"1" * 512)
    sheet.write_bytes(b"2" * 4096)
    doc.write_bytes(b"3" * 8192)

    cfg = medya.prepare_medya_config(
        dosyalar=[str(vid), str(img), str(sheet), str(doc)],
        prompt="Identify the failure moment and cross-check spreadsheet formulas.",
        zaman="00:15-01:30",
        sayfa="2-10",
        fps=0.5,
        cozunurluk="yuksek",
        transkript=True,
        formuller=True,
        sayfa_adi="Summary",
        serbest_cikti=True,
        lang="en",
    )

    assert cfg["oku_dirs"] == [
        os.path.abspath(str(dir_a)),
        os.path.abspath(str(dir_b)),
    ]
    assert cfg["serbest_cikti"] is True

    settings = cfg["medya_ayarlar"]
    assert len(settings["dosyalar"]) == 4
    assert [d["tur"] for d in settings["dosyalar"]] == [
        "video",
        "gorsel",
        "tablo",
        "belge",
    ]
    assert settings["zaman"] == "00:15-01:30"
    assert settings["sayfa"] == "2-10"
    assert settings["fps"] == 0.5
    assert settings["cozunurluk"] == "high"
    assert settings["transkript"] is True
    assert settings["formuller"] is True
    assert settings["sayfa_adi"] == "Summary"

    brief = cfg["brief"]
    assert "Identify the failure moment and cross-check spreadsheet formulas." in brief
    assert os.path.abspath(str(vid)) in brief
    assert os.path.abspath(str(sheet)) in brief
    assert "read_file" in brief
    assert "VideoOptions" in brief
    assert "StartTime=15000" in brief
    assert "EndTime=90000" in brief
    assert "FPS=0.5" in brief
    assert "transcript" in brief
    assert "DocumentOptions" in brief
    assert "StartPage=2" in brief
    assert "EndPage=10" in brief
    assert "SpreadsheetOptions" in brief
    assert "formulas" in brief
    assert "Summary" in brief
    assert "ImageOptions" in brief
    assert 'MediaResolution="high"' in brief
    assert "Read-only" in brief
    assert "MM:SS" in brief


def test_prepare_medya_config_default_prompt_bilingual_tr_and_en(
    tmp_path: Path,
) -> None:
    """Omitting prompt generates sensible kind-tailored default goals in both TR and EN."""
    audio = tmp_path / "standup.mp3"
    audio.write_bytes(b"a" * 1500)

    cfg_tr = medya.prepare_medya_config(
        dosyalar=[str(audio)],
        transkript=True,
        lang="tr",
    )
    cfg_en = medya.prepare_medya_config(
        dosyalar=[str(audio)],
        transkript=True,
        lang="en",
    )

    brief_tr = cfg_tr["brief"]
    brief_en = cfg_en["brief"]
    assert brief_tr != brief_en

    # Turkish brief checks
    assert "Çok Kipli Medya Analiz Görevi" in brief_tr
    assert "AudioOptions" in brief_tr
    assert "transkript" in brief_tr.lower()
    assert "Salt-okunur" in brief_tr
    assert "read_file" in brief_tr

    # English brief checks
    assert "Multimodal Media Analysis Task" in brief_en
    assert "AudioOptions" in brief_en
    assert "transcript" in brief_en.lower()
    assert "Read-only" in brief_en
    assert "read_file" in brief_en


def test_prepare_medya_config_errors(tmp_path: Path) -> None:
    """Empty file list or invalid flags fail fast with ValueError."""
    with pytest.raises(ValueError):
        medya.prepare_medya_config(dosyalar=[])

    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")

    with pytest.raises(ValueError):
        medya.prepare_medya_config(dosyalar=[str(img)], fps=30)

    with pytest.raises(ValueError):
        medya.prepare_medya_config(dosyalar=[str(img)], zaman="02:00-01:00")

    with pytest.raises(ValueError):
        medya.prepare_medya_config(dosyalar=[str(img)], sayfa="1-200")

    with pytest.raises(ValueError):
        medya.prepare_medya_config(dosyalar=[str(img)], cozunurluk="extreme")


# ---------------------------------------------------------------------------
# baton.arastir: normalize_domain
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("docs.python.org", "docs.python.org"),
        ("HTTPS://Docs.Python.Org/3/library/os.html", "docs.python.org"),
        ("http://developer.mozilla.org/", "developer.mozilla.org"),
        ("https://github.com/org/repo?tab=readme#top", "github.com"),
        ("  PYPI.ORG/project/gemini-baton/  ", "pypi.org"),
        ("sub.domain-1.example.co.uk/docs", "sub.domain-1.example.co.uk"),
    ],
)
def test_normalize_domain_valid(raw: str, expected: str) -> None:
    assert arastir.normalize_domain(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "https://",
        "https:///example.com",
        "ftp://example.com",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "localhost",
        "bad domain.com",
        "https://bad domain.com/path",
        "example.com/foo bar",
        "example..com",
        "-example.com",
        "example-.com",
        "a.-b.com",
        ".example.com",
        "example.1",
        "example.c",
        "example.com:8080",
        "user@example.com",
        "example.com\nnewline",
    ],
)
def test_normalize_domain_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        arastir.normalize_domain(raw)


# ---------------------------------------------------------------------------
# baton.arastir: build_research_brief & prepare_arastir_config
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("alias", "expected"),
    [
        ("hizli", "hizli"),
        ("hızlı", "hizli"),
        ("quick", "hizli"),
        ("fast", "hizli"),
        ("FAST", "hizli"),
        ("standart", "standart"),
        ("standard", "standart"),
        ("derin", "derin"),
        ("deep", "derin"),
        ("DEEP", "derin"),
    ],
)
def test_prepare_arastir_config_depth_aliases(alias: str, expected: str) -> None:
    cfg = arastir.prepare_arastir_config(
        konu="Python 3.13 free-threaded GIL status",
        derinlik=alias,
    )
    assert cfg["arastir_ayarlar"]["derinlik"] == expected
    assert cfg["oku_dirs"] == []
    assert cfg["serbest_cikti"] is True


def test_prepare_arastir_config_full_options_tr_and_en(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """prepare_arastir_config expands/deduplicates oku_dirs, normalizes domains, and builds TR/EN briefs."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = tmp_path / "proj"
    repo.mkdir()
    spec = repo / "pyproject.toml"
    spec.write_text("[project]\nname = 'demo'\n", encoding="utf-8")

    cfg_tr = arastir.prepare_arastir_config(
        konu="SQLite WAL checkpoint performansı",
        oku_dirs=["~/proj", str(repo), str(spec)],
        alanlar=[
            "https://sqlite.org/wal.html",
            "DOCS.PYTHON.ORG/3/library/sqlite3.html",
            "sqlite.org",
        ],
        odak="Eşzamanlı okuyucu ve yazıcı kilit davranışları",
        derinlik="deep",
        serbest_cikti=False,
        lang="tr",
    )

    assert cfg_tr["serbest_cikti"] is False
    assert cfg_tr["oku_dirs"] == [
        os.path.abspath(str(repo)),
        os.path.abspath(str(spec)),
    ]
    assert cfg_tr["arastir_ayarlar"] == {
        "konu": "SQLite WAL checkpoint performansı",
        "alanlar": ["sqlite.org", "docs.python.org"],
        "odak": "Eşzamanlı okuyucu ve yazıcı kilit davranışları",
        "derinlik": "derin",
    }

    brief_tr = cfg_tr["brief"]
    assert "SQLite WAL checkpoint performansı" in brief_tr
    assert "sqlite.org" in brief_tr
    assert "docs.python.org" in brief_tr
    assert "Eşzamanlı okuyucu ve yazıcı kilit davranışları" in brief_tr
    assert "search_web" in brief_tr
    assert "read_url_content" in brief_tr
    assert "research" in brief_tr
    assert "file:line" in brief_tr
    assert "SIFIR dosya değişikliği" in brief_tr
    assert os.path.abspath(str(repo)) in brief_tr

    cfg_en = arastir.prepare_arastir_config(
        konu="SQLite WAL checkpoint performance",
        oku_dirs=[str(repo)],
        alanlar=["https://sqlite.org/wal.html"],
        odak="Concurrent reader/writer lock contention",
        derinlik="quick",
        lang="en",
    )
    brief_en = cfg_en["brief"]
    assert "Grounded Research Task (quick)" in brief_en
    assert "SQLite WAL checkpoint performance" in brief_en
    assert "Concurrent reader/writer lock contention" in brief_en
    assert "sqlite.org" in brief_en
    assert "search_web" in brief_en
    assert "read_url_content" in brief_en
    assert "ZERO file modifications" in brief_en
    assert "file:line" in brief_en


def test_prepare_arastir_config_validation_errors(tmp_path: Path) -> None:
    """Empty topic, invalid depth, invalid domain, and missing oku_dir raise ValueError."""
    with pytest.raises(ValueError):
        arastir.prepare_arastir_config(konu="")

    with pytest.raises(ValueError):
        arastir.prepare_arastir_config(konu="   ")

    with pytest.raises(ValueError):
        arastir.prepare_arastir_config(konu="Valid topic", derinlik="ultra")

    with pytest.raises(ValueError):
        arastir.prepare_arastir_config(
            konu="Valid topic",
            alanlar=["ftp://invalid.example.com"],
        )

    missing_dir = tmp_path / "does_not_exist"
    with pytest.raises(ValueError, match="bulunamadı|does not exist"):
        arastir.prepare_arastir_config(
            konu="Valid topic",
            oku_dirs=[str(missing_dir)],
        )

    with pytest.raises(ValueError):
        arastir.prepare_arastir_config(
            konu="Valid topic",
            oku_dirs=["bad\x00path"],
        )


def test_depth_aliases_constant_contract() -> None:
    """DEPTH_ALIASES exposes exact canonical mappings for TR and EN aliases."""
    assert arastir.DEPTH_ALIASES == {
        "hizli": "hizli",
        "quick": "hizli",
        "fast": "hizli",
        "standart": "standart",
        "standard": "standart",
        "derin": "derin",
        "deep": "derin",
    }


def test_build_media_brief_direct_default_goals_and_empty_error(
    tmp_path: Path,
) -> None:
    """build_media_brief handles multi-kind default prompts in TR/EN and rejects empty list."""
    with pytest.raises(ValueError):
        medya.build_media_brief([])

    files = [
        {"yol": str(tmp_path / "a.mp4"), "tur": "video", "uzanti": ".mp4", "boyut": 1024 * 1024 * 2},
        {"yol": str(tmp_path / "b.pdf"), "tur": "belge", "uzanti": ".pdf", "boyut": 1024 * 50},
        {"yol": str(tmp_path / "c.xlsx"), "tur": "tablo", "uzanti": ".xlsx", "boyut": 1024 * 12},
        {"yol": str(tmp_path / "d.png"), "tur": "gorsel", "uzanti": ".png", "boyut": 800},
    ]

    brief_en = medya.build_media_brief(files, formuller=True, lang="en")
    assert "2.0 MB" in brief_en
    assert "50.0 KB" in brief_en
    assert "800 B" in brief_en
    assert "VideoOptions" in brief_en
    assert "DocumentOptions" in brief_en
    assert "SpreadsheetOptions" in brief_en
    assert "ImageOptions" in brief_en
    assert "Synthesize cross-file relationships" in brief_en

    brief_tr = medya.build_media_brief(files, formuller=True, lang="tr")
    assert "tüm medya dosyaları arasındaki" in brief_tr
    assert "VideoOptions" in brief_tr
    assert "DocumentOptions" in brief_tr
    assert "SpreadsheetOptions" in brief_tr
    assert "ImageOptions" in brief_tr


def test_build_research_brief_distinct_depths_and_type_guards(
    tmp_path: Path,
) -> None:
    """build_research_brief tailors instructions per depth and guards string args."""
    briefs_en = {
        d: arastir.build_research_brief("WebGPU compute shaders", derinlik=d, lang="en")
        for d in ("hizli", "standart", "derin")
    }
    assert len(set(briefs_en.values())) == 3
    assert "(quick)" in briefs_en["hizli"]
    assert "(standard)" in briefs_en["standart"]
    assert "(deep)" in briefs_en["derin"]

    briefs_tr = {
        d: arastir.build_research_brief("WebGPU compute shaders", derinlik=d, lang="tr")
        for d in ("hizli", "standart", "derin")
    }
    assert len(set(briefs_tr.values())) == 3
    assert "(hızlı)" in briefs_tr["hizli"]
    assert "(standart)" in briefs_tr["standart"]
    assert "(derin)" in briefs_tr["derin"]

    with pytest.raises(ValueError):
        arastir.build_research_brief("   ")

    with pytest.raises(ValueError):
        medya.prepare_medya_config(dosyalar=str(tmp_path / "a.mp4"))  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        arastir.prepare_arastir_config(konu="Topic", alanlar="docs.python.org")  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        arastir.prepare_arastir_config(konu="Topic", oku_dirs=str(tmp_path))  # type: ignore[arg-type]


def test_expand_user_windows_backslash_style(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both medya and arastir _expand_user honor HOME with Windows separator."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(os, "sep", "\\")
    assert medya._expand_user("~") == str(tmp_path)
    assert arastir._expand_user("~") == str(tmp_path)
    assert medya._expand_user("~\\clip.mp4") == os.path.join(str(tmp_path), "clip.mp4")
    assert arastir._expand_user("~\\docs") == os.path.join(str(tmp_path), "docs")


def test_audio_brief_warns_against_subsecond_slicing_and_prepare_ses_config(
    tmp_path: Path,
) -> None:
    """AudioOptions briefs forbid <1s slices and prepare_ses_config validates audio-only files."""
    clip = tmp_path / "voice.mp3"
    clip.write_bytes(b"ID3" + b"\x00" * 32)
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")

    cfg_en = medya.prepare_ses_config(dosyalar=[str(clip)], lang="en")
    assert cfg_en["medya_ayarlar"]["transkript"] is True
    assert "<1s" in cfg_en["brief"]
    assert "AudioOptions" in cfg_en["brief"]

    cfg_tr = medya.prepare_ses_config(
        dosyalar=[str(clip)],
        prompt="Konuşmacının özetini çıkar",
        lang="tr",
    )
    assert cfg_tr["medya_ayarlar"]["transkript"] is False
    assert "<1s" in cfg_tr["brief"]
    assert "AudioOptions" in cfg_tr["brief"]

    cfg_tr_force = medya.prepare_ses_config(
        dosyalar=[str(clip)],
        prompt="Özetle",
        transkript=True,
        lang="tr",
    )
    assert cfg_tr_force["medya_ayarlar"]["transkript"] is True

    with pytest.raises(ValueError, match="baton medya"):
        medya.prepare_ses_config(dosyalar=[str(pdf)], lang="tr")

    with pytest.raises(ValueError, match="baton medya"):
        medya.prepare_ses_config(dosyalar=[str(pdf)], lang="en")

    with pytest.raises(ValueError):
        medya.prepare_ses_config(dosyalar=[], lang="en")


def test_detect_audio_container_issue_and_normalize_3gpp_m4a(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Samsung 3gpp .m4a and WebM-as-.m4a headers are detected and auto-converted cleanly."""
    samsung_m4a = tmp_path / "Ses 261215_161244.m4a"
    samsung_m4a.write_bytes(b"\x00\x00\x00\x18ftyp3gp4\x00\x00\x00\x003gp4isom")
    normal_m4a = tmp_path / "clean.m4a"
    normal_m4a.write_bytes(b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A isom")
    webm_m4a = tmp_path / "weird.m4a"
    webm_m4a.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 24)
    clean_mp3 = tmp_path / "ok.mp3"
    clean_mp3.write_bytes(b"ID3" + b"\x00" * 24)

    assert medya.detect_audio_container_issue(str(samsung_m4a)) == "video/3gpp"
    assert medya.detect_audio_container_issue(str(webm_m4a)) == "video/webm"
    assert medya.detect_audio_container_issue(str(normal_m4a)) is None
    assert medya.detect_audio_container_issue(str(clean_mp3)) is None

    staging = tmp_path / "staging"

    # 1. Missing ffmpeg: graceful warning without crashing or mutating original
    monkeypatch.setattr(medya._platform, "find_executable", lambda _name: None)
    cfg_no_ff = medya.prepare_ses_config(
        dosyalar=[str(samsung_m4a)],
        staging_dir=str(staging),
        lang="tr",
    )
    assert cfg_no_ff["medya_ayarlar"]["dosyalar"][0]["yol"] == str(samsung_m4a)
    assert cfg_no_ff["medya_ayarlar"]["dosyalar"][0]["kaynak_mime_sorunu"] == "video/3gpp"
    assert any("ffmpeg" in n for n in cfg_no_ff["uyarilar"])

    # 2. Available ffmpeg (mocked): writes valid MP3 inside staging_dir and updates brief + oku_dirs
    monkeypatch.setattr(
        medya._platform,
        "find_executable",
        lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )

    def _fake_ffmpeg(cmd: list[str], **_kwargs: Any) -> Any:
        out_path = cmd[-1]
        Path(out_path).write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" * 10)

        class _Res:
            returncode = 0

        return _Res()

    monkeypatch.setattr(medya.subprocess, "run", _fake_ffmpeg)
    cfg_conv = medya.prepare_ses_config(
        dosyalar=[str(samsung_m4a)],
        staging_dir=str(staging),
        lang="en",
    )
    conv_item = cfg_conv["medya_ayarlar"]["dosyalar"][0]
    assert conv_item["donusturuldu"] is True
    assert conv_item["uzanti"] == ".mp3"
    assert conv_item["orijinal_yol"] == str(samsung_m4a)
    assert Path(conv_item["yol"]).is_file()
    assert os.path.normcase(str(staging)) in {
        os.path.normcase(d) for d in cfg_conv["oku_dirs"]
    }
    assert "clean MP3 copy" in cfg_conv["brief"]
    assert conv_item["yol"] in cfg_conv["brief"]
    assert any("video/3gpp" in n for n in cfg_conv["uyarilar"])

