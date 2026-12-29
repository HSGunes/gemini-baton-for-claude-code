"""Tests for v0.14.0 doktor config.json userSettings.globalPermissionGrants fix & plugin docs."""

from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import stat
from typing import Any

import pytest

from baton import doktor

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = REPO_ROOT / "plugins" / "baton-relay"


def _make_fake_agy_script(bin_dir: Path) -> str:
    """Create a cross-platform .py fake agy executable for doktor tests."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "fake_agy_v014.py"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


# ---------------------------------------------------------------------------
# 1. Container collection, rule discovery, and in-place stripping unit tests
# ---------------------------------------------------------------------------


def test_collect_permission_containers_deduplicates_and_handles_invalid_shapes() -> None:
    shared_grants: dict[str, Any] = {"allow": ["unsandboxed(head)"]}
    data: dict[str, Any] = {
        "permissions": {"allow": ["command(pytest)"]},
        "globalPermissionGrants": shared_grants,
        "userSettings": {
            "permissions": {"deny": ["unsandboxed(rm)"]},
            "globalPermissionGrants": shared_grants,
            "gcpRegion": "us-central1",
        },
    }
    containers = doktor._collect_permission_containers(data)
    ids = [id(c) for c in containers]
    assert len(ids) == len(set(ids))
    assert data["permissions"] in containers
    assert shared_grants in containers
    assert data["userSettings"]["permissions"] in containers
    assert data in containers
    # userSettings itself is NOT a permission container
    assert data["userSettings"] not in containers

    # Malformed / non-dict values must be skipped gracefully
    malformed: dict[str, Any] = {
        "permissions": ["not-a-dict"],
        "globalPermissionGrants": None,
        "userSettings": "not-a-dict",
    }
    assert doktor._collect_permission_containers(malformed) == [malformed]


def test_find_and_strip_legacy_rules_across_all_supported_containers() -> None:
    payload: dict[str, Any] = {
        "version": 2,
        "allow": ["unsandboxed(root_cmd)", "command(echo ok)"],
        "permissions": {
            "allow": ["command(pytest)", "unsandboxed(head)"],
            "deny": ["unsandboxed(rm -rf)", "command(rm -rf /)"],
            "ask": ["unsandboxed(curl)", "write_file(/tmp/out)"],
        },
        "globalPermissionGrants": {
            "allow": ["unsandboxed(ps)", "command(git status)"],
            "deny": ["  UNSANDBOXED (kill)"],
            "ask": ["unsandboxed(find)"],
        },
        "userSettings": {
            "gcpRegion": "us-central1",
            "useAiCredits": True,
            "permissions": {
                "allow": ["unsandboxed(grep)", "read_file(/tmp/a)"],
                "deny": ["unsandboxed(rm -rf)"],
            },
            "globalPermissionGrants": {
                "allow": [
                    "unsandboxed(head)",
                    "unsandboxed(ps)",
                    "command(git diff)",
                ],
                "deny": ["unsandboxed(dd)", "command(dd)"],
                "ask": ["unsandboxed(sed)", "command(sed)"],
            },
        },
    }

    found = doktor._find_legacy_unsandboxed_rules(payload)
    assert set(found) == {
        "unsandboxed(root_cmd)",
        "unsandboxed(head)",
        "unsandboxed(rm -rf)",
        "unsandboxed(curl)",
        "unsandboxed(ps)",
        "  UNSANDBOXED (kill)",
        "unsandboxed(find)",
        "unsandboxed(grep)",
        "unsandboxed(dd)",
        "unsandboxed(sed)",
    }
    # Deduplicated: unsandboxed(head), unsandboxed(ps), unsandboxed(rm -rf) appear once each
    assert len(found) == 10

    working = copy.deepcopy(payload)
    removed = doktor._strip_legacy_unsandboxed_rules(working)
    assert removed == found
    # Second pass finds and strips nothing
    assert doktor._find_legacy_unsandboxed_rules(working) == []
    assert doktor._strip_legacy_unsandboxed_rules(working) == []

    # Verify ONLY unsandboxed(...) rules were removed — NEVER converted to command(...)
    assert working == {
        "version": 2,
        "allow": ["command(echo ok)"],
        "permissions": {
            "allow": ["command(pytest)"],
            "deny": ["command(rm -rf /)"],
            "ask": ["write_file(/tmp/out)"],
        },
        "globalPermissionGrants": {
            "allow": ["command(git status)"],
            "deny": [],
            "ask": [],
        },
        "userSettings": {
            "gcpRegion": "us-central1",
            "useAiCredits": True,
            "permissions": {
                "allow": ["read_file(/tmp/a)"],
                "deny": [],
            },
            "globalPermissionGrants": {
                "allow": ["command(git diff)"],
                "deny": ["command(dd)"],
                "ask": ["command(sed)"],
            },
        },
    }


def test_strip_legacy_rules_ignores_non_matching_and_non_string_entries() -> None:
    payload: dict[str, Any] = {
        "userSettings": {
            "globalPermissionGrants": {
                "allow": [
                    "command(git status)",
                    "command(unsandboxed)",
                    "write_file(/tmp/unsandboxed/file.txt)",
                    123,
                    None,
                ],
                "deny": "not-a-list",
            }
        }
    }
    snapshot = copy.deepcopy(payload)
    assert doktor._find_legacy_unsandboxed_rules(payload) == []
    assert doktor._strip_legacy_unsandboxed_rules(payload) == []
    assert payload == snapshot


# ---------------------------------------------------------------------------
# 2. End-to-end doktor check & fix against ~/.gemini/config/config.json
# ---------------------------------------------------------------------------


def test_doktor_detects_and_cleans_user_settings_global_permission_grants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    fake_agy = _make_fake_agy_script(tmp_path / "bin")

    settings_path = tmp_path / "settings.json"
    settings_initial = {"permissions": {"allow": ["command(pytest)"]}}
    settings_path.write_text(
        json.dumps(settings_initial, indent=2) + "\n", encoding="utf-8"
    )

    agy_cfg_path = fake_home / ".gemini" / "config" / "config.json"
    agy_cfg_path.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg_initial: dict[str, Any] = {
        "schemaVersion": 1,
        "userSettings": {
            "gcpRegion": "europe-west4",
            "useAiCredits": True,
            "selectedModel": "gemini-4-neon-xhigh",
            "nestedPrefs": {"compact": True, "theme": "dark"},
            "globalPermissionGrants": {
                "allow": [
                    "command(git status)",
                    "unsandboxed(head)",
                    "unsandboxed(ps)",
                    "unsandboxed(grep)",
                    "unsandboxed(find)",
                    "write_file(/tmp/safe_project)",
                ],
                "deny": ["command(rm -rf /)"],
                "ask": ["unsandboxed(curl)"],
            },
        },
    }
    agy_cfg_raw = json.dumps(agy_cfg_initial, indent=2) + "\n"
    agy_cfg_path.write_text(agy_cfg_raw, encoding="utf-8")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AJAN_DIZIN", str(state_dir))
    monkeypatch.setenv("AJAN_AYAR", str(settings_path))
    monkeypatch.setenv("AJAN_AGY", fake_agy)
    monkeypatch.setenv("AJAN_YAPILANDIRMA", "0")
    monkeypatch.setenv("AJAN_DIL", "en")

    expected_bad = [
        "unsandboxed(head)",
        "unsandboxed(ps)",
        "unsandboxed(grep)",
        "unsandboxed(find)",
        "unsandboxed(curl)",
    ]

    # 1. run_doktor_checks detects all legacy unsandboxed(...) rules inside userSettings.globalPermissionGrants
    report = doktor.run_doktor_checks(str(state_dir), str(settings_path))
    assert report["ok"] is True
    assert report["agy_config"]["exists"] is True
    assert report["agy_config"]["ok"] is True
    legacy = report["legacy_unsandboxed_rules"]
    assert len(legacy) == 1
    assert os.path.normpath(legacy[0]["path"]) == os.path.normpath(str(agy_cfg_path))
    assert legacy[0]["rules"] == expected_bad

    # CLI output surfaces the warning for config.json
    with pytest.raises(SystemExit) as exc_chk:
        doktor.cmd_doktor(
            argparse.Namespace(
                duzelt=False,
                onizle=False,
                eski_kurallari_temizle=False,
                json=False,
            )
        )
    assert exc_chk.value.code == 0
    chk_out = capsys.readouterr().out
    assert "[WARN] legacy unsandboxed rules" in chk_out
    assert "unsandboxed(head)" in chk_out
    assert "unsandboxed(find)" in chk_out

    # 2. Dry-run with clean_legacy_rules=True previews cleanup without touching disk or creating backups
    dry_res = doktor.run_doktor_fix(
        str(state_dir),
        str(settings_path),
        dry_run=True,
        clean_legacy_rules=True,
    )
    assert dry_res["ok"] is True
    assert dry_res["dry_run"] is True
    assert len(dry_res["legacy_rules_cleaned"]) == 1
    dry_item = dry_res["legacy_rules_cleaned"][0]
    assert dry_item["status"] == "would_clean"
    assert dry_item["backup"] is None
    assert dry_item["removed_rules"] == expected_bad
    assert agy_cfg_path.read_text(encoding="utf-8") == agy_cfg_raw
    assert list(agy_cfg_path.parent.glob("config.json.bak-*")) == []

    # 3. Real fix with clean_legacy_rules=False leaves config.json untouched
    no_clean_res = doktor.run_doktor_fix(
        str(state_dir),
        str(settings_path),
        dry_run=False,
        clean_legacy_rules=False,
    )
    assert no_clean_res["legacy_rules_cleaned"] == []
    assert len(no_clean_res["doktor"]["legacy_unsandboxed_rules"]) == 1
    assert agy_cfg_path.read_text(encoding="utf-8") == agy_cfg_raw
    assert list(agy_cfg_path.parent.glob("config.json.bak-*")) == []

    # 4. Real fix with clean_legacy_rules=True creates timestamped backup, atomically replaces file,
    #    removes ONLY unsandboxed(...) rules, never converts them to command(...), preserves all other data
    clean_res = doktor.run_doktor_fix(
        str(state_dir),
        str(settings_path),
        dry_run=False,
        clean_legacy_rules=True,
    )
    assert clean_res["ok"] is True
    assert clean_res["dry_run"] is False
    assert len(clean_res["legacy_rules_cleaned"]) == 1
    item = clean_res["legacy_rules_cleaned"][0]
    assert item["status"] == "cleaned"
    assert item["removed_rules"] == expected_bad
    backup_path = item["backup"]
    assert isinstance(backup_path, str) and os.path.isfile(backup_path)
    assert ".bak-" in os.path.basename(backup_path)
    # Backup holds the exact original payload
    assert json.loads(Path(backup_path).read_text(encoding="utf-8")) == agy_cfg_initial
    # No stray atomic temp files remain
    assert list(agy_cfg_path.parent.glob("*.tmp")) == []

    cleaned_cfg = json.loads(agy_cfg_path.read_text(encoding="utf-8"))
    assert cleaned_cfg == {
        "schemaVersion": 1,
        "userSettings": {
            "gcpRegion": "europe-west4",
            "useAiCredits": True,
            "selectedModel": "gemini-4-neon-xhigh",
            "nestedPrefs": {"compact": True, "theme": "dark"},
            "globalPermissionGrants": {
                "allow": [
                    "command(git status)",
                    "write_file(/tmp/safe_project)",
                ],
                "deny": ["command(rm -rf /)"],
                "ask": [],
            },
        },
    }
    # Explicitly verify none of the removed rules were converted into command(...)
    allow_after = cleaned_cfg["userSettings"]["globalPermissionGrants"]["allow"]
    for forbidden_cmd in (
        "command(head)",
        "command(ps)",
        "command(grep)",
        "command(find)",
    ):
        assert forbidden_cmd not in allow_after

    assert clean_res["doktor"]["legacy_unsandboxed_rules"] == []
    assert clean_res["doktor"]["ok"] is True
    # settings.json remained completely untouched
    assert json.loads(settings_path.read_text(encoding="utf-8")) == settings_initial

    # 5. Idempotent on 2nd run: nothing cleaned, no extra backup created, file unchanged
    backups_after_first = list(agy_cfg_path.parent.glob("config.json.bak-*"))
    assert len(backups_after_first) == 1
    second_res = doktor.run_doktor_fix(
        str(state_dir),
        str(settings_path),
        dry_run=False,
        clean_legacy_rules=True,
    )
    assert second_res["ok"] is True
    assert second_res["legacy_rules_cleaned"] == []
    assert second_res["doktor"]["legacy_unsandboxed_rules"] == []
    assert list(agy_cfg_path.parent.glob("config.json.bak-*")) == backups_after_first
    assert json.loads(agy_cfg_path.read_text(encoding="utf-8")) == cleaned_cfg


# ---------------------------------------------------------------------------
# 3. Plugin docs parity check for v0.14.0 gorsel / A/B compare & devam updates
# ---------------------------------------------------------------------------


def test_v014_plugin_docs_cover_non_destructive_devam_and_ab_compare() -> None:
    gorsel_md = (PLUGIN_DIR / "commands" / "gorsel.md").read_text(encoding="utf-8")
    skill_md = (PLUGIN_DIR / "skills" / "ajan" / "SKILL.md").read_text(encoding="utf-8")
    agent_md = (PLUGIN_DIR / "agents" / "ajan-yonetici.md").read_text(encoding="utf-8")

    # gorsel.md: non-destructive devam + side-by-side A/B compare
    for token in (
        "baton devam",
        "--cikti",
        "--referans",
        "--uzerine-yaz",
        "a_v2.png",
        "--secenek",
        "--karsilastirma",
        "baton kiyasla",
        "baton compare",
    ):
        assert token in gorsel_md, f"gorsel.md missing {token!r}"

    # SKILL.md & ajan-yonetici.md: concise A/B compare + auto _v2 devam notes
    for name, doc in (("SKILL.md", skill_md), ("ajan-yonetici.md", agent_md)):
        for token in (
            "--secenek",
            "baton kiyasla",
            "compare",
            "_v2",
            "--cikti",
            "--referans",
        ):
            assert token in doc, f"{name} missing {token!r}"
