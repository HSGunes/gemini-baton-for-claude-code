# Read-Only Review Topic
State what to audit or diagnose (e.g., race conditions, migration safety, diff review). Do not prescribe a fix.

# Scope
- Files / directories to inspect (`--oku <dir>`, omit `--yaz`, pass `--serbest-cikti`).

# Questions & Focus Areas
1. Are there silent regressions, unhandled edge cases, or violated invariants?
2. Are any tests relaxed, skipped, or missing critical boundary assertions?
3. Are there security, path-traversal, or secret-handling risks?

# Evidence Expectations
- Rank findings by severity (`HIGH` / `MEDIUM` / `LOW`).
- Include concrete `file:line` references and explain failure scenarios.
- Mark unverified assumptions separately from confirmed defects.
