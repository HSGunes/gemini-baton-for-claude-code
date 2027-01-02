"""Release integrity tests for Baton Relay v0.14.0 metadata, workflows, and docs."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
from typing import Any

import ajan
import baton

REPO_ROOT = Path(__file__).resolve().parent.parent
EXPECTED_VERSION = "0.14.0"

EXPECTED_WHEEL_MODULES = [
    "ajan",
    "baton",
    "baton_kopru",
    "baton._platform",
    "baton.arastir",
    "baton.bekci",
    "baton.cli",
    "baton.denetle",
    "baton.doktor",
    "baton.gecmis",
    "baton.gorsel",
    "baton.guncelleme",
    "baton.hooks",
    "baton.istatistik",
    "baton.izinler",
    "baton.katalog",
    "baton.kota",
    "baton.kur",
    "baton.medya",
    "baton.mesajlar",
    "baton.ortam",
    "baton.rapor",
    "baton.sablon",
    "baton.toplu",
    "baton.worktree",
    "baton.yapilandirma",
]


def _read_text(rel_path: str) -> str:
    return (REPO_ROOT / rel_path).read_text(encoding="utf-8")


def _read_pyproject_version(pyproject_path: Path) -> str:
    try:
        import tomllib  # type: ignore[import-not-found]
    except ImportError:
        in_project = False
        for raw_line in pyproject_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith("["):
                in_project = line == "[project]"
                continue
            if in_project:
                match = re.match(r'^version\s*=\s*"([^"]+)"', line)
                if match:
                    return match.group(1)
        raise AssertionError(
            "Could not locate [project].version in pyproject.toml"
        ) from None
    with pyproject_path.open("rb") as fh:
        return str(tomllib.load(fh)["project"]["version"])


def _try_load_yaml(text: str) -> dict[Any, Any] | None:
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return None
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict), "Expected YAML workflow root mapping"
    return loaded


def _extract_modules_list(workflow_text: str) -> list[str]:
    match = re.search(r"modules\s*=\s*(\[[^\]]*\])", workflow_text, re.DOTALL)
    assert match, "Could not find `modules = [...]` in workflow file"
    parsed = ast.literal_eval(match.group(1))
    assert isinstance(parsed, list) and all(isinstance(x, str) for x in parsed)
    return parsed


def test_v012_version_consistency_and_changelog() -> None:
    pyproject_ver = _read_pyproject_version(REPO_ROOT / "pyproject.toml")
    plugin = json.loads(
        _read_text("plugins/baton-relay/.claude-plugin/plugin.json")
    )

    assert baton.__version__ == EXPECTED_VERSION
    assert ajan.__version__ == EXPECTED_VERSION
    assert pyproject_ver == EXPECTED_VERSION
    assert plugin["version"] == EXPECTED_VERSION

    changelog = _read_text("CHANGELOG.md")
    unreleased_match = re.search(r"^##\s+Unreleased\b", changelog, re.MULTILINE)
    release_match = re.search(
        rf"^##\s+\[?v?{re.escape(EXPECTED_VERSION)}\]?(?:\s|\(|$).*$",
        changelog,
        re.MULTILINE,
    )
    v0131_match = re.search(r"^##\s+0\.13\.1\b.*$", changelog, re.MULTILINE)
    v0130_match = re.search(r"^##\s+0\.13\.0\b.*$", changelog, re.MULTILINE)
    prev_release_match = re.search(r"^##\s+0\.12\.0\b.*$", changelog, re.MULTILINE)
    assert unreleased_match, "CHANGELOG.md must keep an `## Unreleased` header"
    assert release_match, f"CHANGELOG.md must contain `## {EXPECTED_VERSION}`"
    assert v0131_match, "CHANGELOG.md must preserve `## 0.13.1`"
    assert v0130_match, "CHANGELOG.md must preserve `## 0.13.0`"
    assert prev_release_match, "CHANGELOG.md must preserve `## 0.12.0`"
    assert (
        unreleased_match.start()
        < release_match.start()
        < v0131_match.start()
        < v0130_match.start()
        < prev_release_match.start()
    ), (
        f"`## Unreleased` must appear above `## {EXPECTED_VERSION}`, "
        "which must appear above `## 0.13.1`, `## 0.13.0`, and `## 0.12.0`"
    )

    def _section_body(match: re.Match[str]) -> str:
        section_start = match.end()
        next_heading = re.search(r"^##\s+", changelog[section_start:], re.MULTILINE)
        section_end = (
            section_start + next_heading.start() if next_heading else len(changelog)
        )
        return changelog[section_start:section_end].strip()

    section_body = _section_body(release_match)
    assert section_body
    for expected in (
        "### Added",
        "### Changed",
        "### Fixed",
        "baton devam",
        "--cikti",
        "--referans",
        "--uzerine-yaz",
        "baton kiyasla",
        "baton compare",
        "--secenek",
        "get_stall_threshold",
        "TAKILI?",
        "SÜRE",
        "[gorsel]",
        "UNAVAILABLE",
        "AJAN_503_DENEME",
        "--yeniden-dene",
        "globalPermissionGrants",
        "config.json",
    ):
        assert expected in section_body, (
            f"Missing {expected!r} in {EXPECTED_VERSION} CHANGELOG"
        )

    v0131_body = _section_body(v0131_match)
    assert v0131_body
    for expected in (
        "### Added",
        "### Changed",
        "### Fixed",
        "baton ses",
        "baton surum",
        "baton istatistik",
        "baton gecmis",
        "baton doktor",
        "cache_read_tokens",
        "AJAN_GUNCELLEME_KAPALI",
        "BATON_NO_UPDATE_CHECK",
        "ffmpeg",
        "baton.guncelleme",
    ):
        assert expected in v0131_body, f"Missing {expected!r} in 0.13.1 CHANGELOG"

    v0130_body = _section_body(v0130_match)
    assert v0130_body
    for expected in (
        "### Added",
        "baton gorsel",
        "baton medya",
        "baton arastir",
        "/baton-relay:gorsel",
        "/baton-relay:medya",
        "/baton-relay:arastir",
        "web-qa",
        "Nano Banana",
    ):
        assert expected in v0130_body, f"Missing {expected!r} in 0.13.0 CHANGELOG"


def test_release_workflow_triggers_build_and_publish() -> None:
    raw = _read_text(".github/workflows/release.yml")

    parsed = _try_load_yaml(raw)
    if parsed is not None:
        triggers = parsed.get("on") or parsed.get(True)
        assert isinstance(triggers, dict), "release.yml must define `on:` mapping"
        push_cfg = triggers.get("push")
        assert isinstance(push_cfg, dict), "release.yml must trigger on push"
        assert "v*" in (push_cfg.get("tags") or []), "release.yml must trigger on `v*` tags"
        assert "workflow_dispatch" in triggers, "release.yml must allow workflow_dispatch"

        perms = parsed.get("permissions") or {}
        assert perms.get("contents") == "write", (
            "release.yml must request `permissions: contents: write`"
        )

        jobs = parsed.get("jobs") or {}
        assert jobs, "release.yml must define at least one job"
        all_runs = "\n".join(
            str(step.get("run", ""))
            for job in jobs.values()
            if isinstance(job, dict)
            for step in (job.get("steps") or [])
            if isinstance(step, dict)
        )
        assert "python -m build" in all_runs
        assert "twine check" in all_runs
        assert "ruff check ." in all_runs
        assert "pytest" in all_runs
        assert "CHANGELOG.md" in all_runs
        assert "gh release create" in all_runs

        pypi_job = jobs.get("publish-pypi")
        assert isinstance(pypi_job, dict), "release.yml must define a `publish-pypi` job"
        assert pypi_job.get("needs") == "release"
        pypi_env = pypi_job.get("environment") or {}
        assert pypi_env.get("name") == "pypi"
        pypi_perms = pypi_job.get("permissions") or {}
        assert pypi_perms.get("id-token") == "write"
        pypi_uses = [
            str(step.get("uses", ""))
            for step in (pypi_job.get("steps") or [])
            if isinstance(step, dict)
        ]
        assert any("pypa/gh-action-pypi-publish" in u for u in pypi_uses)
    else:
        assert re.search(r"tags:\s*\n\s*-\s*['\"]?v\*['\"]?", raw)
        assert "workflow_dispatch:" in raw
        assert "contents: write" in raw
        assert "python -m build" in raw
        assert "twine check" in raw
        assert "pypa/gh-action-pypi-publish" in raw
        assert "id-token: write" in raw
        assert "ruff check ." in raw
        assert "CHANGELOG.md" in raw
        assert "gh release create" in raw

    assert "release_notes.md" in raw
    assert "GH_TOKEN:" in raw
    assert '"-I"' in raw
    assert f"v{EXPECTED_VERSION}" in raw

    modules = _extract_modules_list(raw)
    assert modules == EXPECTED_WHEEL_MODULES


def test_tests_workflow_covers_all_26_modules() -> None:
    raw = _read_text(".github/workflows/tests.yml")

    parsed = _try_load_yaml(raw)
    if parsed is not None:
        jobs = parsed.get("jobs") or {}
        assert "package" in jobs, "tests.yml must define a `package` job"

    modules = _extract_modules_list(raw)
    assert len(modules) == 26, f"Expected 26 verified modules, got {len(modules)}"
    assert len(modules) == len(set(modules)), "Duplicate modules in tests.yml"
    for required in (
        "baton.arastir",
        "baton.gecmis",
        "baton.gorsel",
        "baton.guncelleme",
        "baton.kur",
        "baton.medya",
        "baton.sablon",
    ):
        assert required in modules, f"Missing {required} in tests.yml package job"
    assert modules == EXPECTED_WHEEL_MODULES

    baton_submodules = [m for m in modules if m.startswith("baton.")]
    assert baton_submodules == sorted(baton_submodules), (
        "baton.* modules in tests.yml must remain sorted alphabetically"
    )


def test_docs_and_plugin_mention_v012_commands() -> None:
    readme_en = _read_text("README.md")
    readme_tr = _read_text("README.tr.md")
    skill_md = _read_text("plugins/baton-relay/skills/ajan/SKILL.md")
    agent_md = _read_text("plugins/baton-relay/agents/ajan-yonetici.md")

    for name, text in (
        ("README.md", readme_en),
        ("README.tr.md", readme_tr),
        ("SKILL.md", skill_md),
        ("ajan-yonetici.md", agent_md),
    ):
        for token in (
            "baton kur",
            "gecmis",
            "disari-aktar",
            "sablon",
            "--sablon",
            "--duzelt",
        ):
            assert token in text, f"{name} missing v0.12.0 reference {token!r}"

    for name, text in (("README.md", readme_en), ("README.tr.md", readme_tr)):
        for token in (
            "479",
            "--anonim",
            "setup",
            "history",
            "export",
            "templates",
            "baton gorsel",
            "baton medya",
            "baton arastir",
            "/baton-relay:gorsel",
            "/baton-relay:medya",
            "/baton-relay:arastir",
            "web-qa",
            "surum",
            "--kontrol",
            "--check",
            "AJAN_GUNCELLEME_KAPALI",
            "BATON_NO_UPDATE_CHECK",
            "cache_read",
            "models_cache.json",
            "kiyasla",
            "compare",
            "--secenek",
            "--uzerine-yaz",
            "--overwrite",
            "AJAN_503_DENEME",
            "--yeniden-dene",
            "globalPermissionGrants",
            "config.json",
        ):
            assert token in text, f"{name} missing {token!r}"

    plugin = json.loads(
        _read_text("plugins/baton-relay/.claude-plugin/plugin.json")
    )
    for cmd_path in (
        "./commands/gorsel.md",
        "./commands/medya.md",
        "./commands/arastir.md",
    ):
        assert cmd_path in plugin["commands"], f"plugin.json missing {cmd_path!r}"
    assert len(plugin["commands"]) == 7
