---
description: Run a skeptical, evidence-first adversarial diff review with Gemini (read-only)
argument-hint: [--base <ref> or task tag] [focus]
---

Delegate a read-only adversarial diff review to the `baton-relay:ajan-yonetici` sub-agent:

$ARGUMENTS

- If reviewing repository changes (working tree or `--base <ref>`), use `baton incele [--base <ref>] [--odak "<focus>"] --rapor` (always read-only, sandboxed, `--serbest-cikti`; waits and prints the report automatically).
- If reviewing an existing baton task tag, run `baton diff <tag> --stat --denetle` for instant static findings and `baton incele --gorev <tag> [--odak "<focus>"] --rapor` for the read-only adversarial diff review.
- Focus on silent regressions, broken edge cases, relaxed tests (deleted assertions, widened tolerances, skips), scope creep, and security or secret issues. Require `file:line` evidence for every finding and do not modify files.
- When the sub-agent returns, present findings ranked by severity (high/medium/low) and mark unverified assumptions separately.
