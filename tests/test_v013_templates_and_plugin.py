"""Unit and contract tests for v0.13.0 built-in templates and plugin UX updates."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from baton import sablon

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT / "plugins" / "baton-relay"


def _read_plugin_file(rel_path: str) -> str:
    return (PLUGIN_DIR / rel_path).read_text(encoding="utf-8")


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    lines = text.splitlines()
    assert lines and lines[0].strip() == "---", "Missing opening YAML frontmatter delimiter"
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    assert end_idx is not None, "Missing closing YAML frontmatter delimiter"
    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def test_v013_builtin_template_catalog_has_eight_templates(tmp_path: Any) -> None:
    """Built-in catalog preserves the 4 v0.12 templates and adds the 4 v0.13 templates."""
    empty_proj = tmp_path / "proj"
    empty_proj.mkdir()

    items_tr = sablon.list_templates(project_root=str(empty_proj), lang="tr")
    items_en = sablon.list_templates(project_root=str(empty_proj), lang="en")

    expected_order = [
        "incele",
        "hata-avla",
        "test-yaz",
        "belge",
        "gorsel",
        "medya",
        "arastir",
        "web-qa",
    ]
    assert [t["ad"] for t in items_tr] == expected_order
    assert [t["ad"] for t in items_en] == expected_order


@pytest.mark.parametrize(
    ("query", "canonical", "alias", "exp_ro", "exp_ff"),
    [
        ("gorsel", "gorsel", "image", True, False),
        ("image", "gorsel", "image", True, False),
        ("IMAGE", "gorsel", "image", True, False),
        ("medya", "medya", "media", True, True),
        ("media", "medya", "media", True, True),
        ("arastir", "arastir", "research", True, True),
        ("research", "arastir", "research", True, True),
        ("web-qa", "web-qa", "browser", True, True),
        ("browser", "web-qa", "browser", True, True),
    ],
)
def test_v013_new_templates_tr_en_aliases_defaults_and_content(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    canonical: str,
    alias: str,
    exp_ro: bool,
    exp_ff: bool,
) -> None:
    """All 4 new built-in templates resolve in TR+EN via canonical names and aliases."""
    proj = tmp_path / "proj"
    proj.mkdir(exist_ok=True)

    tpl_tr = sablon.load_template(query, project_root=str(proj), lang="tr")
    assert tpl_tr["ad"] == canonical
    assert tpl_tr["takma_ad"] == [alias]
    assert tpl_tr["kaynak"] == "yerlesik"
    assert tpl_tr["yol"] is None
    assert tpl_tr["default_readonly"] is exp_ro
    assert tpl_tr["default_freeform"] is exp_ff
    assert tpl_tr["aciklama"].strip()
    assert tpl_tr["icerik"].strip()

    monkeypatch.setenv("AJAN_DIL", "en")
    tpl_en = sablon.load_template(query, project_root=str(proj))
    assert tpl_en["ad"] == canonical
    assert tpl_en["takma_ad"] == [alias]
    assert tpl_en["default_readonly"] is exp_ro
    assert tpl_en["default_freeform"] is exp_ff
    assert tpl_en["aciklama"].strip()
    assert tpl_en["icerik"].strip()
    assert tpl_en["aciklama"] != tpl_tr["aciklama"]
    assert tpl_en["icerik"] != tpl_tr["icerik"]

    if canonical == "gorsel":
        for body in (tpl_tr["icerik"], tpl_en["icerik"]):
            assert "image-generator" in body
            assert "Nano Banana" in body
            assert "read_file" in body
            assert "degisen_dosyalar" in body
        assert "shell" in tpl_tr["icerik"].lower()
        assert "zero shell commands" in tpl_en["icerik"].lower()
    elif canonical == "medya":
        for body in (tpl_tr["icerik"], tpl_en["icerik"]):
            assert "read_file" in body
            assert ".mp4" in body
            assert ".mp3" in body
            assert ".pdf" in body
            assert ".xlsx" in body
        assert "zaman damgası" in tpl_tr["icerik"].lower()
        assert "timestamps" in tpl_en["icerik"].lower()
        assert "sayfa" in tpl_tr["icerik"].lower()
        assert "page" in tpl_en["icerik"].lower()
        assert "hücre" in tpl_tr["icerik"].lower()
        assert "cell" in tpl_en["icerik"].lower()
    elif canonical == "arastir":
        for body in (tpl_tr["icerik"], tpl_en["icerik"]):
            assert "search_web" in body
            assert "read_url_content" in body
            assert "research" in body
            assert "URL" in body
            assert "file:line" in body
        assert "salt-okunur" in tpl_tr["icerik"].lower()
        assert "read-only" in tpl_en["icerik"].lower()
    elif canonical == "web-qa":
        for body in (tpl_tr["icerik"], tpl_en["icerik"]):
            for tool in (
                "open_browser_url",
                "capture_browser_screenshot",
                "capture_browser_console_logs",
                "browser_list_network_requests",
                "browser_subagent",
            ):
                assert tool in body
        assert "KRİTİK" in tpl_tr["icerik"]
        assert "CRITICAL" in tpl_en["icerik"]
        assert "salt-okunur" in tpl_tr["icerik"].lower()
        assert "read-only" in tpl_en["icerik"].lower()


def test_v013_apply_template_override_and_cli_show(
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """apply_template, project override via alias, and cmd_sablon work for v0.13 templates."""
    combined_tr, info_tr = sablon.apply_template(
        "image", "Create a flat geometric app icon", project_root=str(tmp_path), lang="tr"
    )
    assert info_tr["ad"] == "gorsel"
    assert info_tr["default_readonly"] is True
    assert info_tr["default_freeform"] is False
    assert "## Görev Ayrıntısı\nCreate a flat geometric app icon" in combined_tr

    combined_en, info_en = sablon.apply_template(
        "browser", "Playtest http://localhost:3000/checkout", project_root=str(tmp_path), lang="en"
    )
    assert info_en["ad"] == "web-qa"
    assert info_en["default_readonly"] is True
    assert info_en["default_freeform"] is True
    assert "## Task Details\nPlaytest http://localhost:3000/checkout" in combined_en

    # Project override via English alias preserves canonical name, alias, and defaults
    tdir = tmp_path / ".baton" / "templates"
    tdir.mkdir(parents=True)
    (tdir / "media.md").write_text("# Team Media Audit\nCheck frame clarity.\n", encoding="utf-8")
    overridden = sablon.load_template("medya", project_root=str(tmp_path), lang="en")
    assert overridden["ad"] == "medya"
    assert overridden["kaynak"] == "proje"
    assert overridden["takma_ad"] == ["media"]
    assert overridden["default_readonly"] is True
    assert overridden["default_freeform"] is True
    assert "Team Media Audit" in overridden["icerik"]

    # CLI show --json works for new built-in templates
    sablon.cmd_sablon(
        argparse.Namespace(
            sablon_command="show", ad="research", json=True, dizin=str(tmp_path), lang="en"
        )
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["ad"] == "arastir"
    assert payload["default_readonly"] is True
    assert payload["default_freeform"] is True


@pytest.mark.parametrize(
    ("cmd_file", "cli_cmd", "required_tokens"),
    [
        (
            "commands/gorsel.md",
            "baton gorsel",
            [
                "baton-relay:ajan-yonetici",
                "$ARGUMENTS",
                "--cikti",
                "--referans",
                "--oran",
                "--seffaf",
                "--stil",
                "--adet",
                "--bekle",
                "settings.json",
                "baton devam",
            ],
        ),
        (
            "commands/medya.md",
            "baton medya",
            [
                "baton-relay:ajan-yonetici",
                "$ARGUMENTS",
                "-f",
                "--zaman",
                "--sayfa",
                "--fps",
                "--transkript",
                "--formuller",
                "--bekle",
                "baton devam",
                "read-only",
            ],
        ),
        (
            "commands/arastir.md",
            "baton arastir",
            [
                "baton-relay:ajan-yonetici",
                "$ARGUMENTS",
                "--oku",
                "--alan",
                "--odak",
                "--derinlik",
                "--bekle",
                "read-only",
                "file:line",
                "URL",
            ],
        ),
    ],
)
def test_v013_new_slash_commands_frontmatter_and_cli_contract(
    cmd_file: str,
    cli_cmd: str,
    required_tokens: list[str],
) -> None:
    """New slash commands have clean frontmatter and document the expected baton subcommands."""
    content = _read_plugin_file(cmd_file)
    meta, body = _parse_frontmatter(content)

    assert meta.get("description"), f"{cmd_file} missing frontmatter description"
    assert meta.get("argument-hint"), f"{cmd_file} missing frontmatter argument-hint"
    assert cli_cmd in body, f"{cmd_file} missing {cli_cmd!r}"
    for token in required_tokens:
        assert token in body, f"{cmd_file} missing required token {token!r}"


def test_v013_plugin_skill_agent_and_incele_docs_updated() -> None:
    """SKILL.md, ajan-yonetici.md, and incele.md document v0.13 commands, templates, and media."""
    skill_md = _read_plugin_file("skills/ajan/SKILL.md")
    agent_md = _read_plugin_file("agents/ajan-yonetici.md")
    incele_md = _read_plugin_file("commands/incele.md")

    skill_meta, _ = _parse_frontmatter(skill_md)
    skill_desc = skill_meta.get("description", "")
    for phrase in (
        "görsel üret",
        "nano banana",
        "generate image",
        "videoyu incele",
        "analyze video/audio/pdf",
    ):
        assert phrase in skill_desc, f"SKILL.md description missing trigger phrase {phrase!r}"

    for name, doc in (("SKILL.md", skill_md), ("ajan-yonetici.md", agent_md)):
        for token in (
            "baton gorsel",
            "/baton-relay:gorsel",
            "baton medya",
            "/baton-relay:medya",
            "baton arastir",
            "/baton-relay:arastir",
            "web-qa",
            "browser",
        ):
            assert token in doc, f"{name} missing v0.13 reference {token!r}"
        assert "read_file may omit video files" not in doc
        assert "over raw `.mp4`" not in doc

    assert "baton medya" in incele_md
    assert "/baton-relay:medya" in incele_md
    assert "baton arastir" in incele_md
    assert "web-qa" in incele_md
    assert "rather than raw `.mp4`" not in incele_md
