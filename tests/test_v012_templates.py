"""Unit tests for v0.12.0 bilingual task templates (baton/sablon.py)."""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

import pytest

from baton import sablon


def test_list_templates_builtin_tr_and_en(tmp_path: Any) -> None:
    """Built-in catalog exposes all 8 templates with bilingual descriptions and metadata."""
    empty_proj = tmp_path / "empty_proj"
    empty_proj.mkdir()

    items_tr = sablon.list_templates(project_root=str(empty_proj), lang="tr")
    items_en = sablon.list_templates(project_root=str(empty_proj), lang="en")

    expected_names = [
        "incele",
        "hata-avla",
        "test-yaz",
        "belge",
        "gorsel",
        "medya",
        "arastir",
        "web-qa",
    ]
    assert [t["ad"] for t in items_tr] == expected_names
    assert [t["ad"] for t in items_en] == expected_names

    by_tr = {t["ad"]: t for t in items_tr}
    by_en = {t["ad"]: t for t in items_en}

    assert by_tr["incele"]["takma_ad"] == ["review"]
    assert by_tr["hata-avla"]["takma_ad"] == ["bugfix"]
    assert by_tr["test-yaz"]["takma_ad"] == ["tests"]
    assert by_tr["belge"]["takma_ad"] == ["docs"]
    assert by_tr["gorsel"]["takma_ad"] == ["image"]
    assert by_tr["medya"]["takma_ad"] == ["media"]
    assert by_tr["arastir"]["takma_ad"] == ["research"]
    assert by_tr["web-qa"]["takma_ad"] == ["browser"]

    assert by_tr["incele"]["default_readonly"] is True
    assert by_tr["incele"]["default_freeform"] is True
    assert by_tr["gorsel"]["default_readonly"] is True
    assert by_tr["gorsel"]["default_freeform"] is False
    for name in ("medya", "arastir", "web-qa"):
        assert by_tr[name]["default_readonly"] is True
        assert by_tr[name]["default_freeform"] is True
    for name in ("hata-avla", "test-yaz", "belge"):
        assert by_tr[name]["default_readonly"] is False
        assert by_tr[name]["default_freeform"] is False

    for name in expected_names:
        assert by_tr[name]["kaynak"] == "yerlesik"
        assert by_tr[name]["yol"] is None
        assert by_tr[name]["aciklama"]
        assert by_en[name]["aciklama"]
        assert by_tr[name]["aciklama"] != by_en[name]["aciklama"]


def test_list_templates_project_discovery_override_and_boundaries(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discover .baton/templates/*.md safely, honor overrides, and never climb to $HOME or /."""
    # 1. Direct non-git project discovery + built-in override precedence
    proj = tmp_path / "proj"
    tdir = proj / ".baton" / "templates"
    tdir.mkdir(parents=True)
    (tdir / "custom.md").write_text(
        "# Custom Security Check\nInspect auth boundaries carefully.\n",
        encoding="utf-8",
    )
    (tdir / "incele.md").write_text(
        "# Team Code Review\nVerify every public contract with file:line evidence.\n",
        encoding="utf-8",
    )
    # Invalid filename inside .baton/templates must be ignored cleanly
    (tdir / "-ignored.md").write_text("# Ignored\n", encoding="utf-8")
    (tdir / "notes.txt").write_text("not a template\n", encoding="utf-8")

    items = sablon.list_templates(project_root=str(proj), lang="tr")
    by_name = {t["ad"]: t for t in items}
    assert len(items) == 9
    assert "custom" in by_name
    assert by_name["custom"]["kaynak"] == "proje"
    assert by_name["custom"]["aciklama"] == "Custom Security Check"
    assert by_name["custom"]["yol"] == os.path.abspath(str(tdir / "custom.md"))
    assert by_name["custom"]["default_readonly"] is False
    assert by_name["custom"]["default_freeform"] is False

    # Override of built-in `incele` replaces built-in entry and preserves alias/defaults
    assert by_name["incele"]["kaynak"] == "proje"
    assert by_name["incele"]["takma_ad"] == ["review"]
    assert by_name["incele"]["default_readonly"] is True
    assert by_name["incele"]["default_freeform"] is True
    assert by_name["incele"]["yol"] == os.path.abspath(str(tdir / "incele.md"))

    # English alias also resolves to the project override
    loaded_via_alias = sablon.load_template("review", project_root=str(proj), lang="en")
    assert loaded_via_alias["ad"] == "incele"
    assert loaded_via_alias["kaynak"] == "proje"
    assert "Team Code Review" in loaded_via_alias["icerik"]

    # 2. Walking up inside a git repo from nested subdir discovers repo root templates
    #    and closer nested .baton/templates overrides outer repo root template
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".baton" / "templates").mkdir(parents=True)
    (repo / ".baton" / "templates" / "repo-only.md").write_text(
        "# Repo Template\nRoot level instructions.\n", encoding="utf-8"
    )
    (repo / ".baton" / "templates" / "shared.md").write_text(
        "# Outer Shared\nOuter body.\n", encoding="utf-8"
    )
    nested = repo / "src" / "pkg"
    (nested / ".baton" / "templates").mkdir(parents=True)
    (nested / ".baton" / "templates" / "shared.md").write_text(
        "# Inner Shared\nInner body.\n", encoding="utf-8"
    )

    nested_items = {t["ad"]: t for t in sablon.list_templates(project_root=str(nested))}
    assert "repo-only" in nested_items
    assert nested_items["repo-only"]["kaynak"] == "proje"
    assert nested_items["shared"]["aciklama"] == "Inner Shared"
    assert (
        sablon.load_template("shared", project_root=str(nested))["icerik"]
        == "# Inner Shared\nInner body."
    )

    # 3. Never climb to $HOME even when under $HOME without .git
    fake_home = tmp_path / "fake_home"
    (fake_home / ".baton" / "templates").mkdir(parents=True)
    (fake_home / ".baton" / "templates" / "home-leak.md").write_text(
        "# Should Not Leak\n", encoding="utf-8"
    )
    work_sub = fake_home / "work" / "app"
    work_sub.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))

    under_home = {t["ad"]: t for t in sablon.list_templates(project_root=str(work_sub))}
    assert "home-leak" not in under_home
    at_home = {t["ad"]: t for t in sablon.list_templates(project_root=str(fake_home))}
    assert "home-leak" not in at_home

    # 4. Never climb to filesystem root `/`
    at_root = sablon.list_templates(project_root="/")
    assert all(t["kaynak"] == "yerlesik" for t in at_root)

    # 5. Symlink escape outside project boundary is ignored
    outside_secret = tmp_path / "outside_secret.md"
    outside_secret.write_text("# Secret\nTOP_SECRET\n", encoding="utf-8")
    escape_link = tdir / "escape.md"
    escape_link.symlink_to(outside_secret)
    after_escape = {t["ad"]: t for t in sablon.list_templates(project_root=str(proj))}
    assert "escape" not in after_escape


@pytest.mark.parametrize(
    ("query", "canonical", "exp_ro", "exp_ff"),
    [
        ("incele", "incele", True, True),
        ("review", "incele", True, True),
        ("hata-avla", "hata-avla", False, False),
        ("bugfix", "hata-avla", False, False),
        ("test-yaz", "test-yaz", False, False),
        ("tests", "test-yaz", False, False),
        ("belge", "belge", False, False),
        ("docs", "belge", False, False),
    ],
)
def test_load_template_tr_and_en_aliases(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    canonical: str,
    exp_ro: bool,
    exp_ff: bool,
) -> None:
    """All built-in templates load via both TR canonical names and EN aliases."""
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir(exist_ok=True)

    tpl_tr = sablon.load_template(query, project_root=str(empty_dir), lang="tr")
    assert tpl_tr["ad"] == canonical
    assert tpl_tr["kaynak"] == "yerlesik"
    assert tpl_tr["yol"] is None
    assert tpl_tr["default_readonly"] is exp_ro
    assert tpl_tr["default_freeform"] is exp_ff
    assert tpl_tr["icerik"].strip()

    monkeypatch.setenv("AJAN_DIL", "en")
    tpl_en = sablon.load_template(query, project_root=str(empty_dir))
    assert tpl_en["ad"] == canonical
    assert tpl_en["icerik"] != tpl_tr["icerik"]

    if canonical == "incele":
        assert "dosya:satır" in tpl_tr["icerik"]
        assert "file:line" in tpl_en["icerik"]
    elif canonical in ("hata-avla", "belge"):
        assert "acik_konular" in tpl_tr["icerik"]
        assert "acik_konular" in tpl_en["icerik"]
    elif canonical == "test-yaz":
        assert "gevşetme" in tpl_tr["icerik"]
        assert "relax" in tpl_en["icerik"].lower()


@pytest.mark.parametrize(
    "bad_name",
    [
        "../secret",
        "..\\secret",
        "/etc/passwd",
        "-bad",
        ".hidden",
        "a/b",
        "a\\b",
        "foo..bar",
        "",
        "   ",
        "bad\nname",
        "x" * 49,
    ],
)
def test_load_template_rejects_invalid_and_traversal_names(
    tmp_path: Any,
    bad_name: str,
) -> None:
    """Path traversal, leading punctuation, slashes, and overly long names raise ValueError."""
    with pytest.raises(ValueError):
        sablon.load_template(bad_name, project_root=str(tmp_path))


def test_load_template_unknown_lists_available_names(tmp_path: Any) -> None:
    """Unknown valid template name raises ValueError listing available templates."""
    tdir = tmp_path / ".baton" / "templates"
    tdir.mkdir(parents=True)
    (tdir / "my-flow.md").write_text("# My Flow\nDetails.\n", encoding="utf-8")

    with pytest.raises(ValueError) as exc_info:
        sablon.load_template("does-not-exist", project_root=str(tmp_path), lang="en")
    msg = str(exc_info.value)
    for expected in ("incele", "review", "hata-avla", "test-yaz", "belge", "my-flow"):
        assert expected in msg


def test_apply_template_appended_details_placeholders_and_metadata(tmp_path: Any) -> None:
    """apply_template supports appended details, {{GOREV}}/{{TASK}} substitution, and metadata."""
    # 1. Built-in without placeholder appends localized details section
    combined_tr, info_tr = sablon.apply_template(
        "incele", "baton/cli.py incele", project_root=str(tmp_path), lang="tr"
    )
    assert "\n\n## Görev Ayrıntısı\nbaton/cli.py incele" in combined_tr
    assert info_tr["ad"] == "incele"
    assert info_tr["default_readonly"] is True
    assert info_tr["default_freeform"] is True

    combined_en, info_en = sablon.apply_template(
        "bugfix", "Fix empty config crash", project_root=str(tmp_path), lang="en"
    )
    assert "\n\n## Task Details\nFix empty config crash" in combined_en
    assert info_en["ad"] == "hata-avla"
    assert info_en["default_readonly"] is False
    assert info_en["default_freeform"] is False

    # Empty/whitespace task_text does not append an empty details section
    combined_empty, _ = sablon.apply_template(
        "review", "   \n  ", project_root=str(tmp_path), lang="en"
    )
    assert "## Task Details" not in combined_empty
    assert "## Görev Ayrıntısı" not in combined_empty

    # 2. Custom templates with {{GOREV}} and {{TASK}} placeholders + frontmatter metadata
    tdir = tmp_path / ".baton" / "templates"
    tdir.mkdir(parents=True)
    (tdir / "tr-ph.md").write_text(
        "---\n"
        "aciklama: Özel TR şablonu\n"
        "default_readonly: true\n"
        "---\n"
        "# Başlık\nHedef: {{GOREV}}\nSon.\n",
        encoding="utf-8",
    )
    (tdir / "en-ph.md").write_text(
        "# Title\nTarget:\n{{TASK}}\nEnd.\n",
        encoding="utf-8",
    )

    out_tr, meta_tr = sablon.apply_template(
        "tr-ph", r"Regex \1 kontrolü", project_root=str(tmp_path), lang="tr"
    )
    assert out_tr == "# Başlık\nHedef: Regex \\1 kontrolü\nSon."
    assert "{{GOREV}}" not in out_tr
    assert "## Görev Ayrıntısı" not in out_tr
    assert meta_tr["aciklama"] == "Özel TR şablonu"
    assert meta_tr["default_readonly"] is True
    assert meta_tr["default_freeform"] is False

    out_en, meta_en = sablon.apply_template(
        "en-ph", "Audit parser edge cases", project_root=str(tmp_path), lang="en"
    )
    assert out_en == "# Title\nTarget:\nAudit parser edge cases\nEnd."
    assert "{{TASK}}" not in out_en
    assert "## Task Details" not in out_en
    assert meta_en["kaynak"] == "proje"

    # Markdown starting with a horizontal rule `---` is not misparsed as frontmatter
    (tdir / "hr-plain.md").write_text(
        "---\nJust plain prose here.\n---\nMore body.\n",
        encoding="utf-8",
    )
    hr_tpl = sablon.load_template("hr-plain", project_root=str(tmp_path), lang="en")
    assert hr_tpl["icerik"].startswith("---\nJust plain prose here.")


def test_cmd_sablon_liste_goster_json_and_errors(
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cmd_sablon handles liste/list, goster/show, --json, and exits 1 on bad names."""
    tdir = tmp_path / ".baton" / "templates"
    tdir.mkdir(parents=True)
    (tdir / "custom.md").write_text("# Custom Tpl\nBody text.\n", encoding="utf-8")

    # 1. liste (formatted table, TR default + EN via AJAN_DIL)
    sablon.cmd_sablon(
        argparse.Namespace(sablon_command="liste", json=False, dizin=str(tmp_path))
    )
    out_table = capsys.readouterr().out
    assert "incele" in out_table
    assert "review" in out_table
    assert "custom" in out_table
    assert "proje" in out_table

    monkeypatch.setenv("AJAN_DIL", "en")
    sablon.cmd_sablon(
        argparse.Namespace(sablon_command="list", json=False, dizin=str(tmp_path))
    )
    out_table_en = capsys.readouterr().out
    assert "NAME" in out_table_en
    assert "project" in out_table_en
    assert "readonly, freeform" in out_table_en
    monkeypatch.delenv("AJAN_DIL", raising=False)

    # 2. list --json
    sablon.cmd_sablon(
        argparse.Namespace(sablon_command="list", json=True, dizin=str(tmp_path))
    )
    parsed_list = json.loads(capsys.readouterr().out)
    assert isinstance(parsed_list, list)
    assert {item["ad"] for item in parsed_list} == {
        "incele",
        "hata-avla",
        "test-yaz",
        "belge",
        "gorsel",
        "medya",
        "arastir",
        "web-qa",
        "custom",
    }

    # 3. goster (raw markdown)
    sablon.cmd_sablon(
        argparse.Namespace(
            sablon_command="goster", ad="custom", json=False, dizin=str(tmp_path)
        )
    )
    out_show = capsys.readouterr().out
    assert "# Custom Tpl" in out_show
    assert "Body text." in out_show

    # 4. show --json via English alias
    sablon.cmd_sablon(
        argparse.Namespace(
            sablon_command="show", ad="review", json=True, dizin=str(tmp_path)
        )
    )
    parsed_show = json.loads(capsys.readouterr().out)
    assert parsed_show["ad"] == "incele"
    assert parsed_show["default_readonly"] is True
    assert parsed_show["default_freeform"] is True
    assert parsed_show["icerik"]

    # 5. Unknown template -> exit 1 with stderr message
    with pytest.raises(SystemExit) as exc_unknown:
        sablon.cmd_sablon(
            argparse.Namespace(
                sablon_command="goster", ad="unknown-tpl", json=False, dizin=str(tmp_path)
            )
        )
    assert exc_unknown.value.code == 1
    err_unknown = capsys.readouterr().err
    assert "unknown-tpl" in err_unknown
    assert "incele" in err_unknown

    # 6. Invalid / traversal template name -> exit 1 with stderr message
    with pytest.raises(SystemExit) as exc_bad:
        sablon.cmd_sablon(
            argparse.Namespace(
                sablon_command="goster", ad="../secret", json=False, dizin=str(tmp_path)
            )
        )
    assert exc_bad.value.code == 1
    err_bad = capsys.readouterr().err
    assert "../secret" in err_bad
