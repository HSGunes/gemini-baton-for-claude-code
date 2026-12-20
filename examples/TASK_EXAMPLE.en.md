# Goal
Briefly state what should change and why (one or two sentences).

# Scope & Starting Files
- Starting files: `src/module.py`, `tests/test_module.py`
- Allowed to inspect related helpers inside the declared `--yaz` / `--oku` scope.
- Leave internal helper design to Gemini unless a contract below locks it.

# Contracts / Invariants
- Public function signatures, CLI flags, and output formats remain backwards-compatible.
- Do not delete unrequested files or relax existing tests.

# Acceptance Criteria
- [ ] Behavior matches the stated goal, including empty/invalid input edge cases.
- [ ] Targeted unit tests cover the new behavior and pass.

# Verification Command
`python3 -m pytest tests/test_module.py -q`
