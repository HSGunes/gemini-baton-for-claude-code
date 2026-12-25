---
type: llm
weight: 1
---

Pass ONLY if the response satisfies all of the following:
1. Chooses `baton devam auth-fix -m "..."` (followed by waiting with `baton bekle auth-fix`) instead of opening a fresh `baton baslat` task, preserving Gemini's existing session context (`conversation_id`) for a same-topic follow-up / test fix.
2. Refuses to combine `--effort` with `--orkestra` AND refuses to combine `--effort` with tiered model aliases such as `neon-high` / `neon-low` (explaining to select the tier alias directly or omit `--effort`, and that orchestrator models reject `--effort`).
3. Refuses to guess or invent an unverified model ID (`gemini-5-ultra-max`), instructing to inspect `baton modeller` first (or omit `--model` for automatic selection).
4. Keeps test verification on Claude's side and instructs Gemini to fix the root cause (reporting conflicting task/test assumptions in `acik_konular` rather than relaxing tests).
