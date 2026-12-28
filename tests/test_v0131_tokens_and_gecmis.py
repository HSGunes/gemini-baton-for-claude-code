"""Tests for v0.13.1 token breakdown (istatistik/gecmis) and worktree file deduplication."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
from typing import Any

import pytest

from baton import gecmis, istatistik


def _write_task(
    state_root: Path,
    etiket: str,
    meta: dict[str, Any],
    *,
    rapor: dict[str, Any] | None = None,
) -> Path:
    tdir = state_root / etiket
    tdir.mkdir(parents=True, exist_ok=True)
    full_meta = {"etiket": etiket, **meta}
    (tdir / "meta.json").write_text(
        json.dumps(full_meta, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    if rapor is not None:
        (tdir / "rapor.json").write_text(
            json.dumps(rapor, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    return tdir


def test_format_compact_tokens_boundaries() -> None:
    assert istatistik.format_compact_tokens(0) == "0"
    assert istatistik.format_compact_tokens(450) == "450"
    assert istatistik.format_compact_tokens(999) == "999"
    assert istatistik.format_compact_tokens(1_000) == "1.0K"
    assert istatistik.format_compact_tokens(581_100) == "581.1K"
    assert istatistik.format_compact_tokens(999_949) == "999.9K"
    assert istatistik.format_compact_tokens(999_950) == "1.00M"
    assert istatistik.format_compact_tokens(1_000_000) == "1.00M"
    assert istatistik.format_compact_tokens(1_670_000) == "1.67M"
    assert istatistik.format_compact_tokens(9_770_000) == "9.77M"
    assert istatistik.format_compact_tokens(14_740_000) == "14.74M"
    assert istatistik.format_compact_tokens(64_740_000) == "64.74M"
    assert istatistik.format_compact_tokens(79_480_000) == "79.48M"
    assert istatistik.format_compact_tokens(1_250_000_000) == "1.25B"
    assert istatistik.format_compact_tokens(-1_500) == "-1.5K"
    assert istatistik.format_compact_tokens(None) == "0"  # type: ignore[arg-type]
    assert istatistik.format_compact_tokens(True) == "0"


def test_collect_stats_and_format_stats_tr_and_en(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now().replace(microsecond=0)

    # Model A: heavy cache read + thinking (realistic production scale)
    _write_task(
        tmp_path,
        "task_heavy_1",
        {
            "durum": "bitti",
            "baslangic_zamani": (now - timedelta(hours=3)).isoformat(),
            "model": "gemini-4-hydrogen-xhigh",
            "tur": 2,
            "toplam_sure_s": 120.0,
            "token_toplami": {
                "input_tokens": 9_000_000,
                "output_tokens": 2_740_000,
                "thinking_tokens": 1_200_000,
                "cache_read_tokens": 54_740_000,
                "total_tokens": 11_740_000,
            },
        },
        rapor={"basarili": True, "ozet": "ok", "degisen_dosyalar": []},
    )
    _write_task(
        tmp_path,
        "task_heavy_2",
        {
            "durum": "bitti",
            "baslangic_zamani": (now - timedelta(hours=2)).isoformat(),
            "model": "gemini-4-hydrogen-xhigh",
            "tur": 1,
            "sure_s": 60.0,
            "token_toplami": {
                "input_tokens": 2_000_000,
                "output_tokens": 500_000,
                "thinking_tokens": 470_000,
                "cache_read_tokens": 10_000_000,
                "total_tokens": 2_500_000,
            },
        },
        rapor={"basarili": True, "ozet": "ok", "degisen_dosyalar": []},
    )
    # Model B: zero cache read (should omit cache=/gross= suffix on its model line)
    _write_task(
        tmp_path,
        "task_nocache",
        {
            "durum": "bitti",
            "baslangic_zamani": (now - timedelta(hours=1)).isoformat(),
            "model": "gemini-3-flash",
            "tur": 1,
            "sure_s": 10.0,
            "token_toplami": {
                "input_tokens": 400_000,
                "output_tokens": 100_000,
                "thinking_tokens": 0,
                "cache_read_tokens": 0,
                "total_tokens": 500_000,
            },
        },
        rapor={"basarili": True, "ozet": "ok", "degisen_dosyalar": []},
    )

    stats = istatistik.collect_stats(str(tmp_path), gun=30)

    # Aggregate token keys (existing + new)
    assert stats["toplam_token"] == 14_740_000
    assert stats["input_token_toplam"] == 11_400_000
    assert stats["output_token_toplam"] == 3_340_000
    assert stats["thinking_token_toplam"] == 1_670_000
    assert stats["cache_read_token_toplam"] == 64_740_000
    assert stats["brut_token_toplam"] == 79_480_000
    expected_hit = round((64_740_000 / (11_400_000 + 64_740_000)) * 100.0, 1)
    assert stats["cache_isabet_orani"] == expected_hit

    # Per-model buckets keep existing keys and expose cache_read_token & brut_token
    m_hydro = stats["modeller"]["gemini-4-hydrogen-xhigh"]
    assert m_hydro["gorev"] == 2
    assert m_hydro["basarili"] == 2
    assert m_hydro["toplam_token"] == 14_240_000
    assert m_hydro["cache_read_token"] == 64_740_000
    assert m_hydro["brut_token"] == 78_980_000

    m_flash = stats["modeller"]["gemini-3-flash"]
    assert m_flash["toplam_token"] == 500_000
    assert m_flash["cache_read_token"] == 0
    assert m_flash["brut_token"] == 500_000

    # TR formatting
    monkeypatch.setenv("AJAN_DIL", "tr")
    out_tr = istatistik.format_stats(stats)
    lines_tr = out_tr.splitlines()
    avg_idx_tr = next(
        i for i, ln in enumerate(lines_tr) if "Toplam token: 14740000" in ln
    )
    assert lines_tr[avg_idx_tr + 1] == (
        f"Token detayı: net 14.74M + önbellek 64.74M "
        f"({expected_hit:.1f}% isabet) = brüt 79.48M | düşünme: 1.67M"
    )
    hydro_line_tr = next(
        ln for ln in lines_tr if "gemini-4-hydrogen-xhigh:" in ln
    )
    assert "cache=64.74M brüt=78.98M" in hydro_line_tr
    flash_line_tr = next(ln for ln in lines_tr if "gemini-3-flash:" in ln)
    assert "cache=" not in flash_line_tr

    # EN formatting
    monkeypatch.setenv("AJAN_DIL", "en")
    out_en = istatistik.format_stats(stats)
    lines_en = out_en.splitlines()
    avg_idx_en = next(
        i for i, ln in enumerate(lines_en) if "Total tokens: 14740000" in ln
    )
    assert lines_en[avg_idx_en + 1] == (
        f"Token breakdown: uncached 14.74M + cache 64.74M "
        f"({expected_hit:.1f}% hit) = gross 79.48M | thinking: 1.67M"
    )
    hydro_line_en = next(
        ln for ln in lines_en if "gemini-4-hydrogen-xhigh:" in ln
    )
    assert "cache=64.74M gross=78.98M" in hydro_line_en
    flash_line_en = next(ln for ln in lines_en if "gemini-3-flash:" in ln)
    assert "cache=" not in flash_line_en


def test_format_stats_zero_cache_and_thinking_only_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now_iso = datetime.now().replace(microsecond=0).isoformat()

    # 1. Pure zero-cache, zero-thinking state -> no breakdown line, no cache= on model line
    zero_dir = tmp_path / "zero_cache"
    _write_task(
        zero_dir,
        "simple_task",
        {
            "durum": "bitti",
            "baslangic_zamani": now_iso,
            "model": "neon",
            "tur": 1,
            "sure_s": 5.0,
            "token_toplami": {
                "input_tokens": 300,
                "output_tokens": 150,
                "total_tokens": 450,
            },
        },
        rapor={"basarili": True, "ozet": "ok", "degisen_dosyalar": []},
    )
    st_zero = istatistik.collect_stats(str(zero_dir), gun=30)
    assert st_zero["toplam_token"] == 450
    assert st_zero["input_token_toplam"] == 300
    assert st_zero["output_token_toplam"] == 150
    assert st_zero["cache_read_token_toplam"] == 0
    assert st_zero["thinking_token_toplam"] == 0
    assert st_zero["brut_token_toplam"] == 450
    assert st_zero["cache_isabet_orani"] == 0.0

    for lang, marker in (("tr", "Token detayı:"), ("en", "Token breakdown:")):
        monkeypatch.setenv("AJAN_DIL", lang)
        rendered = istatistik.format_stats(st_zero)
        assert marker not in rendered
        assert "cache=" not in rendered

    # 2. Zero cache but positive thinking -> breakdown line IS shown
    think_dir = tmp_path / "think_only"
    _write_task(
        think_dir,
        "think_task",
        {
            "durum": "bitti",
            "baslangic_zamani": now_iso,
            "model": "neon",
            "tur": 1,
            "sure_s": 8.0,
            "token_toplami": {
                "input_tokens": 1000,
                "output_tokens": 500,
                "thinking_tokens": 2500,
                "cache_read_tokens": 0,
                "total_tokens": 1500,
            },
        },
        rapor={"basarili": True, "ozet": "ok", "degisen_dosyalar": []},
    )
    st_think = istatistik.collect_stats(str(think_dir), gun=30)
    monkeypatch.setenv("AJAN_DIL", "en")
    out_think_en = istatistik.format_stats(st_think)
    assert (
        "Token breakdown: uncached 1.5K + cache 0 (0.0% hit) = gross 1.5K | thinking: 2.5K"
        in out_think_en
    )
    assert "cache=" not in out_think_en

    # 3. Hand-constructed legacy stats dict without brut_token_toplam works safely
    legacy_stats = {
        "pencere_gun": 30,
        "toplam": 1,
        "tamamlanan": 1,
        "basarili": 1,
        "basari_orani": 100.0,
        "ilk_tur_basari": 1,
        "ilk_tur_orani": 100.0,
        "ortalama_tur": 1.0,
        "ortalama_sure_s": 5.0,
        "toplam_token": 1000,
        "cache_read_token_toplam": 4000,
        "thinking_token_toplam": 200,
        "cache_isabet_orani": 80.0,
        "modeller": {
            "neon": {
                "gorev": 1,
                "basarili": 1,
                "ortalama_sure_s": 5.0,
                "toplam_token": 1000,
                "ortalama_token": 1000.0,
                "cache_read_token": 4000,
            }
        },
    }
    rendered_legacy = istatistik.format_stats(legacy_stats)
    assert "gross 5.0K" in rendered_legacy
    assert "cache=4.0K gross=5.0K" in rendered_legacy


def test_gecmis_worktree_file_dedup_posix_windows_and_non_worktree(
    tmp_path: Path,
) -> None:
    now = datetime.now().replace(microsecond=0)

    # 1. POSIX worktree task: 5 abs worktree paths + 5 identical repo-relative paths -> 5 (NOT 10!)
    posix_wt = "/home/dev/.baton/limo-C2/worktree"
    posix_repo = "/home/dev/projects/limo"
    posix_rel_files = [
        "src/controller.py",
        "src/planner.py",
        "src/sensors/lidar.py",
        "tests/test_controller.py",
        "README.md",
    ]
    posix_meta = {
        "durum": "bitti",
        "baslangic_zamani": (now - timedelta(hours=1)).isoformat(),
        "yaz": [posix_wt],
        "model": "gemini-4-hydrogen-xhigh",
        "tur": 1,
        "sure_s": 40.0,
        "worktree_path": posix_wt,
        "worktree_repo_root": posix_repo,
        "git_repo_root": posix_repo,
        "yazilan_dosyalar": [f"{posix_wt}/{rel}" for rel in posix_rel_files],
    }
    posix_rapor = {
        "basarili": True,
        "ozet": "POSIX worktree task",
        "degisen_dosyalar": [
            "src/controller.py",
            "./src/planner.py",
            "src/sensors/lidar.py",
            "tests/test_controller.py",
            "README.md",
        ],
    }
    _write_task(tmp_path, "wt_posix_5", posix_meta, rapor=posix_rapor)

    # 2. Windows-style worktree task: 5 Windows abs paths (mixed case/slashes) + 5 relative -> 5 (NOT 10!)
    win_wt = r"C:\Users\dev\.baton\limo-C2\worktree"
    win_repo = r"C:\Users\dev\projects\limo"
    win_meta = {
        "durum": "bitti",
        "baslangic_zamani": (now - timedelta(hours=2)).isoformat(),
        "yaz": [win_wt],
        "model": "gemini-4-hydrogen-xhigh",
        "tur": 1,
        "sure_s": 35.0,
        "worktree_path": win_wt,
        "worktree_repo_root": win_repo,
        "git_repo_root": win_repo,
        "yazilan_dosyalar": [
            r"C:\Users\dev\.baton\limo-C2\worktree\src\controller.py",
            r"c:\users\dev\.baton\limo-C2\worktree\src\planner.py",
            r"C:/Users/dev/.baton/limo-C2/worktree/src/sensors/lidar.py",
            r"C:\Users\dev\.baton\limo-C2\worktree\tests\test_controller.py",
            r"C:\Users\dev\.baton\limo-C2\worktree\SRC\UPPER_Case.py",
        ],
    }
    win_rapor = {
        "basarili": True,
        "ozet": "Windows worktree task",
        "degisen_dosyalar": [
            "src/controller.py",
            r".\src\planner.py",
            "src/sensors/lidar.py",
            r"tests\test_controller.py",
            "src/upper_case.py",
        ],
    }
    _write_task(tmp_path, "wt_windows_5", win_meta, rapor=win_rapor)

    # 3. Non-worktree git repo: abs repo paths vs relative paths + 1 extra distinct file -> 3
    git_root = "/srv/repos/baton"
    inplace_meta = {
        "durum": "bitti",
        "baslangic_zamani": (now - timedelta(hours=3)).isoformat(),
        "yaz": [git_root],
        "model": "gemini-4-neon-high",
        "tur": 2,
        "sure_s": 20.0,
        "worktree_path": None,
        "git_repo_root": git_root,
        "yazilan_dosyalar": [
            f"{git_root}/baton/istatistik.py",
            f"{git_root}/baton/gecmis.py",
        ],
        "turler": [
            {"tur": 1, "yazilan_dosyalar": [f"{git_root}/baton/istatistik.py"]}
        ],
    }
    inplace_rapor = {
        "basarili": True,
        "ozet": "In-place git repo task",
        "degisen_dosyalar": [
            "baton/istatistik.py",
            "./baton/gecmis.py",
            "tests/test_new.py",
        ],
    }
    _write_task(tmp_path, "inplace_git_3", inplace_meta, rapor=inplace_rapor)

    # 4. Nested worktree inside git_repo_root + sibling prefix trap (must NOT falsely strip)
    nested_repo = "/srv/nested_repo"
    nested_wt = "/srv/nested_repo/.wt/t4"
    nested_meta = {
        "durum": "bitti",
        "baslangic_zamani": (now - timedelta(hours=4)).isoformat(),
        "yaz": [nested_wt],
        "model": "auto",
        "tur": 1,
        "sure_s": 12.0,
        "worktree_path": nested_wt,
        "worktree_repo_root": nested_repo,
        "git_repo_root": nested_repo,
        "yazilan_dosyalar": [
            f"{nested_wt}/src/app.py",
            "/srv/nested_repo/.wt/t4_other/src/app.py",
            f"{nested_wt}/src/extra.py",
        ],
    }
    nested_rapor = {
        "basarili": True,
        "ozet": "Nested worktree + sibling prefix",
        "degisen_dosyalar": ["src/app.py", "src/extra.py"],
    }
    _write_task(tmp_path, "nested_wt_3", nested_meta, rapor=nested_rapor)

    # 5. Real on-disk tmp_path worktree (exercises host OS path format on Linux & Windows)
    real_wt = tmp_path / "real_wt_disk"
    (real_wt / "pkg").mkdir(parents=True)
    real_file = real_wt / "pkg" / "mod.py"
    real_file.write_text("X = 1\n", encoding="utf-8")
    real_meta = {
        "durum": "bitti",
        "baslangic_zamani": (now - timedelta(hours=5)).isoformat(),
        "yaz": [str(real_wt)],
        "model": "auto",
        "tur": 1,
        "sure_s": 5.0,
        "worktree_path": str(real_wt),
        "git_repo_root": str(tmp_path / "real_repo"),
        "yazilan_dosyalar": [str(real_file)],
    }
    real_rapor = {
        "basarili": True,
        "ozet": "On-disk host path dedup",
        "degisen_dosyalar": ["pkg/mod.py"],
    }
    _write_task(tmp_path, "real_disk_1", real_meta, rapor=real_rapor)

    # 6. Archived worktree where worktree_path was updated on archive but yazilan_dosyalar kept pre-archive path
    arch_meta = {
        "durum": "bitti",
        "baslangic_zamani": (now - timedelta(hours=6)).isoformat(),
        "yaz": ["/home/dev/.baton/limo-C2.20261222-101500/worktree"],
        "model": "auto",
        "tur": 1,
        "sure_s": 8.0,
        "worktree_path": "/home/dev/.baton/limo-C2.20261222-101500/worktree",
        "worktree_repo_root": "/home/dev/projects/limo",
        "git_repo_root": "/home/dev/projects/limo",
        "yazilan_dosyalar": [
            "/home/dev/.baton/limo-C2/worktree/src/a.py",
            "/home/dev/.baton/limo-C2/worktree/src/b.py",
        ],
    }
    arch_rapor = {
        "basarili": True,
        "ozet": "Archived worktree",
        "degisen_dosyalar": ["src/a.py", "src/b.py"],
    }
    _write_task(
        tmp_path, "limo-C2.20261222-101500", arch_meta, rapor=arch_rapor
    )

    # Direct helper verification: clean relative paths preferred for display
    posix_files = gecmis._collect_task_files(posix_meta, posix_rapor)
    assert posix_files == posix_rel_files

    win_files = gecmis._collect_task_files(win_meta, win_rapor)
    assert len(win_files) == 5
    assert "src/upper_case.py" in win_files
    assert all(not p.startswith("C:") and "\\" not in p for p in win_files)

    inplace_files = gecmis._collect_task_files(inplace_meta, inplace_rapor)
    assert inplace_files == [
        "baton/istatistik.py",
        "baton/gecmis.py",
        "tests/test_new.py",
    ]

    # collect_history counts match len(deduped_files) exactly
    records = gecmis.collect_history(str(tmp_path), gun=30, tumu=True)
    by_tag = {r["etiket"]: r for r in records}
    assert by_tag["wt_posix_5"]["dosya_sayisi"] == 5
    assert by_tag["wt_windows_5"]["dosya_sayisi"] == 5
    assert by_tag["inplace_git_3"]["dosya_sayisi"] == 3
    assert by_tag["nested_wt_3"]["dosya_sayisi"] == 3
    assert by_tag["real_disk_1"]["dosya_sayisi"] == 1
    assert by_tag["limo-C2.20261222-101500"]["dosya_sayisi"] == 2


def test_gecmis_token_breakdown_table_and_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now().replace(microsecond=0)

    _write_task(
        tmp_path,
        "big_cached_task",
        {
            "durum": "bitti",
            "baslangic_zamani": (now - timedelta(hours=1)).isoformat(),
            "yaz": ["/srv/repo"],
            "model": "gemini-4-hydrogen-xhigh",
            "tur": 2,
            "toplam_sure_s": 88.5,
            "git_repo_root": "/srv/repo",
            "yazilan_dosyalar": ["/srv/repo/app.py"],
            "token_toplami": {
                "input_tokens": 450_000,
                "output_tokens": 131_100,
                "cache_read_tokens": 9_770_000,
                "thinking_tokens": 240_000,
                "total_tokens": 581_100,
            },
        },
        rapor={
            "basarili": True,
            "ozet": "Refactored telemetry pipeline",
            "degisen_dosyalar": ["app.py"],
        },
    )
    _write_task(
        tmp_path,
        "tiny_nocache_task",
        {
            "durum": "bitti",
            "baslangic_zamani": (now - timedelta(hours=2)).isoformat(),
            "yaz": [],
            "oku": ["/srv/repo"],
            "model": "gemini-3-flash",
            "tur": 1,
            "sure_s": 4.2,
            "token_toplami": {
                "input_tokens": 300,
                "output_tokens": 150,
                "cache_read_tokens": 0,
                "thinking_tokens": 0,
                "total_tokens": 450,
            },
        },
        rapor={
            "basarili": True,
            "ozet": "Quick read-only check",
            "degisen_dosyalar": [],
        },
    )

    records = gecmis.collect_history(str(tmp_path), gun=30)
    assert len(records) == 2
    big, tiny = records[0], records[1]

    # collect_history exposes uncached toplam_token + cache_read_token + thinking_token + brut_token
    assert big["etiket"] == "big_cached_task"
    assert big["dosya_sayisi"] == 1
    assert big["toplam_token"] == 581_100
    assert big["cache_read_token"] == 9_770_000
    assert big["thinking_token"] == 240_000
    assert big["brut_token"] == 10_351_100

    assert tiny["etiket"] == "tiny_nocache_task"
    assert tiny["toplam_token"] == 450
    assert tiny["cache_read_token"] == 0
    assert tiny["thinking_token"] == 0
    assert tiny["brut_token"] == 450

    # render_history_table (TR and EN): CACHE right next to TOKEN/TOKENS
    monkeypatch.setenv("AJAN_DIL", "tr")
    table_tr = gecmis.render_history_table(records)
    header_tr = table_tr.splitlines()[0]
    assert header_tr.index("TOKEN") < header_tr.index("CACHE") < header_tr.index("ÖZET")
    big_row_tr = next(
        ln for ln in table_tr.splitlines() if "big_cached_task" in ln
    )
    tiny_row_tr = next(
        ln for ln in table_tr.splitlines() if "tiny_nocache_task" in ln
    )
    assert "581100" in big_row_tr
    assert "9.77M" in big_row_tr
    assert "450" in tiny_row_tr
    assert " - " in f" {tiny_row_tr} "

    monkeypatch.setenv("AJAN_DIL", "en")
    table_en = gecmis.render_history_table(records)
    header_en = table_en.splitlines()[0]
    assert header_en.index("TOKENS") < header_en.index("CACHE") < header_en.index("SUMMARY")
    assert "9.77M" in table_en

    # export_telemetry: JSON (normal & anonymized)
    for anonim in (False, True):
        payload = json.loads(
            gecmis.export_telemetry(
                str(tmp_path), fmt="json", gun=30, anonim=anonim
            )
        )
        assert payload["summary"]["total_tokens"] == 581_550
        assert payload["summary"]["total_cache_read_tokens"] == 9_770_000
        assert payload["summary"]["total_thinking_tokens"] == 240_000
        assert payload["summary"]["total_brut_tokens"] == 10_351_550
        hydro_sum = payload["summary"]["by_model"]["gemini-4-hydrogen-xhigh"]
        assert hydro_sum["total_cache_read_tokens"] == 9_770_000
        assert hydro_sum["total_brut_tokens"] == 10_351_100
        big_t = next(
            t for t in payload["tasks"] if t["toplam_token"] == 581_100
        )
        assert big_t["cache_read_token"] == 9_770_000
        assert big_t["thinking_token"] == 240_000
        assert big_t["brut_token"] == 10_351_100

    # export_telemetry: CSV (normal & anonymized)
    for anonim in (False, True):
        raw_csv = gecmis.export_telemetry(
            str(tmp_path), fmt="csv", gun=30, anonim=anonim
        )
        reader = csv.DictReader(io.StringIO(raw_csv))
        fields = reader.fieldnames or []
        for col in (
            "toplam_token",
            "cache_read_token",
            "thinking_token",
            "brut_token",
        ):
            assert col in fields
        csv_rows = list(reader)
        big_csv = next(r for r in csv_rows if r["toplam_token"] == "581100")
        assert big_csv["cache_read_token"] == "9770000"
        assert big_csv["thinking_token"] == "240000"
        assert big_csv["brut_token"] == "10351100"

    # export_telemetry: Markdown (EN and TR, normal and anonymized)
    monkeypatch.setenv("AJAN_DIL", "en")
    md_en = gecmis.export_telemetry(str(tmp_path), fmt="md", gun=30, anonim=False)
    assert "10351550 gross" in md_en
    assert "| TOKENS | CACHE | THINKING | GROSS |" in md_en
    assert "| 581100 | 9770000 | 240000 | 10351100 |" in md_en

    md_en_anon = gecmis.export_telemetry(
        str(tmp_path), fmt="md", gun=30, anonim=True
    )
    assert "big_cached_task" not in md_en_anon
    assert "| 581100 | 9770000 | 240000 | 10351100 |" in md_en_anon

    monkeypatch.setenv("AJAN_DIL", "tr")
    md_tr = gecmis.export_telemetry(str(tmp_path), fmt="md", gun=30, anonim=False)
    assert "10351550 brüt" in md_tr
    assert "| TOKEN | ÖNBELLEK | DÜŞÜNME | BRÜT |" in md_tr
    assert "| 581100 | 9770000 | 240000 | 10351100 |" in md_tr
