"""Wave 5 verification tests for plugin bundle metadata, docs parity, evals, and examples."""

from __future__ import annotations

import json
import os
import shutil
import subprocess

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PLUGIN_DIR = os.path.join(REPO_ROOT, "plugins", "baton-relay")
ONE_STEP_INSTALL = (
    "/plugin install baton-relay --marketplace HSGunes/gemini-baton-for-claude-code"
)


def _read(rel_path: str) -> str:
    with open(os.path.join(REPO_ROOT, rel_path), encoding="utf-8") as fh:
        return fh.read()


def test_plugin_readme_has_one_step_marketplace_install() -> None:
    readme = _read("plugins/baton-relay/README.md")
    assert ONE_STEP_INSTALL in readme
    assert "Claude Code 2.1.275+" in readme


def test_skill_md_has_no_broken_relative_examples_link_and_has_cli_notes() -> None:
    skill_md = _read("plugins/baton-relay/skills/ajan/SKILL.md")
    assert "(see examples/" not in skill_md
    assert "(see `examples/" not in skill_md
    assert "examples/GOREV_ORNEK.md" not in skill_md
    assert (
        "https://github.com/HSGunes/gemini-baton-for-claude-code/tree/main/examples"
        in skill_md
    )
    assert "baton sunucu baslat|durum|durdur" in skill_md
    assert "--canli-girdi" in skill_md
    assert 'baton yonlendir TAG -m "<note>"' in skill_md


def test_agent_and_karsit_incele_cli_parity() -> None:
    agent_md = _read("plugins/baton-relay/agents/ajan-yonetici.md")
    karsit_md = _read("plugins/baton-relay/commands/karsit-incele.md")

    assert "[--motor gemini|ultrareview|ikisi]" in karsit_md
    assert "[--motor gemini|ultrareview|ikisi]" in agent_md
    assert "baton sunucu baslat|durum|durdur" in agent_md
    assert "--canli-girdi" in agent_md
    assert 'baton yonlendir TAG -m "<note>"' in agent_md


def test_all_five_evals_exist_at_repo_root_only() -> None:
    expected_cases = (
        "trigger-precision",
        "permission-fail-closed",
        "readonly-review",
        "devam-and-model-hygiene",
        "live-qa-and-sandbox-review",
    )
    assert not os.path.exists(os.path.join(PLUGIN_DIR, "evals"))

    evals_readme = _read("evals/README.md")
    assert "PERMISSION NEEDED" in evals_readme

    for case in expected_cases:
        prompt_path = os.path.join(REPO_ROOT, "evals", case, "prompt.md")
        criteria_path = os.path.join(
            REPO_ROOT, "evals", case, "graders", "criteria.md"
        )
        assert os.path.isfile(prompt_path), f"Missing {prompt_path}"
        assert os.path.isfile(criteria_path), f"Missing {criteria_path}"
        assert open(prompt_path, encoding="utf-8").read().strip()
        assert open(criteria_path, encoding="utf-8").read().strip()
        assert f"{case}/" in evals_readme

    devam_prompt = _read("evals/devam-and-model-hygiene/prompt.md")
    devam_criteria = _read("evals/devam-and-model-hygiene/graders/criteria.md")
    assert "auth-fix" in devam_prompt
    assert "baton devam" in devam_criteria
    assert "--orkestra" in devam_criteria
    assert "--effort" in devam_criteria
    assert "baton modeller" in devam_criteria

    live_prompt = _read("evals/live-qa-and-sandbox-review/prompt.md")
    live_criteria = _read("evals/live-qa-and-sandbox-review/graders/criteria.md")
    assert "SORU" in live_prompt
    assert "baton yanitla" in live_criteria
    assert "--oku" in live_criteria
    assert "dizin_listele" in live_criteria
    assert ".mp4" in live_criteria


def test_examples_batch_safe_by_default_and_all_templates_linked() -> None:
    raw = _read("examples/batch.example.json")
    assert '"gecici_izin": true' not in raw
    data = json.loads(raw)
    assert isinstance(data.get("gorevler"), list) and len(data["gorevler"]) >= 1
    for task in data["gorevler"]:
        assert task.get("gecici_izin") is not True

    all_examples = (
        "examples/TASK_EXAMPLE.en.md",
        "examples/GOREV_ORNEK.md",
        "examples/REVIEW_EXAMPLE.md",
        "examples/baton.example.json",
        "examples/batch.example.json",
    )
    for rel in all_examples:
        assert os.path.isfile(os.path.join(REPO_ROOT, rel)), f"Missing {rel}"

    readme_en = _read("README.md")
    readme_tr = _read("README.tr.md")
    for rel in all_examples:
        assert rel in readme_en, f"{rel} not linked in README.md"
        assert rel in readme_tr, f"{rel} not linked in README.tr.md"


def test_readmes_model_inherit_dizin_listele_and_parity() -> None:
    readme_en = _read("README.md")
    readme_tr = _read("README.tr.md")

    for text in (readme_en, readme_tr):
        assert "model: inherit" in text
        assert "dizin_listele" in text
        assert ONE_STEP_INSTALL in text
        assert "PASSED" in text
        assert "FAILED" in text
        assert "PERMISSION NEEDED" in text
        assert "134+" in text

    assert "optional Sonnet subagent" not in readme_en
    assert "130 tests" not in readme_en
    assert "four commands" in readme_en
    assert "<family>-xhigh" in readme_en
    assert "<family>-medium" in readme_en
    assert (
        "Subcommands, the skill and the subagent prompts are written in Turkish"
        not in readme_en
    )

    assert "isteğe bağlı Sonnet alt ajanı" not in readme_tr
    assert "130 test " not in readme_tr
    assert "dört komut" in readme_tr
    assert "<aile>-xhigh" in readme_tr
    assert "<aile>-medium" in readme_tr


def test_claude_plugin_validate_strict_no_advice() -> None:
    claude_bin = shutil.which("claude")
    if not claude_bin:
        return

    res = subprocess.run(
        [claude_bin, "plugin", "validate", "--strict", "--json", PLUGIN_DIR],
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    assert res.returncode == 0, f"validate failed:\n{res.stdout}\n{res.stderr}"

    payload = json.loads(res.stdout)
    assert payload.get("success") is True, payload
    assert payload.get("advice", []) == [], f"Unexpected advice: {payload.get('advice')}"
    directory = payload.get("directory") or {}
    assert directory.get("findings", []) == [], (
        f"Unexpected directory findings: {directory.get('findings')}"
    )
