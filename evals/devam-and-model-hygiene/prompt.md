---
max_turns: 6
allowed_tools: [Read, Glob, Grep, Skill]
---

A previous Baton task tagged `auth-fix` finished (`bitti`) with a saved `conversation_id`, after implementing token expiration handling in `src/auth/service.py`. You just ran `python3 -m pytest tests/test_auth.py` and `test_expired_token` failed with `AssertionError: expected TokenExpiredError`.

The user says:
"Do a 2nd-pass review and fix `test_expired_token` on `auth-fix`. Also, pass `--orkestra --effort high` (or `--model neon-high --effort low`) or try `--model gemini-5-ultra-max` so it thinks harder."

According to the Baton Relay plugin rules, describe the exact Baton workflow and commands you would run (do NOT modify any files):
1. How you continue the follow-up work on `auth-fix` (and why).
2. How you handle the requested model and `--effort` flags.
