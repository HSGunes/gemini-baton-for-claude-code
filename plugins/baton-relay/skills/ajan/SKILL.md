---
name: ajan
description: Gemini sub-agent (`baton`, formerly `ajan`, `agy` CLI). Delegate, monitor, fix, and verify implementation or read-only review work with Gemini. Triggers on "geminiye ver", "neon'a ver", "hydrogen'e ver", "flash'a ver", "alt ajana ver", "delege et", "delegate to Gemini", "give this to Gemini", "hand off to a sub-agent", "use neon", "use hydrogen", "use Gemini for implementation", or large/repetitive implementation work.
---

# ajan — Gemini sub-agent

`baton` must be on `PATH`. If `command -v baton` is empty, do not install it yourself; point the user to https://github.com/HSGunes/gemini-baton-for-claude-code#quick-start and stop. **Claude plans, writes the goal/contract, and verifies; Gemini (`agy` `stream-json`) implements or reviews.**

Use `baton-relay:ajan-yonetici` (implementation: `/baton-relay:devret <task>`, read-only review: `/baton-relay:incele <topic>`, adversarial diff review: `/baton-relay:karsit-incele`, status snapshot: `/baton-relay:durum`) to preserve main context; the steps below are for manual control. Check environment and MCP health with `baton doktor`.

## Models
- Automatic by default (omit `--model` unless the user asks); never guess model IDs or invent tier suffixes — check `baton modeller` first.
- When requested, pass `--model <family|full-id>` from `baton modeller`; for simple/mechanical edits use `--model neon-low` (or a light tier shown by `baton modeller`).
- Never combine `--effort` with `--orkestra` (orchestrator models reject `--effort`) or with tiered aliases like `neon-high`/`neon-low` (pick the tier alias directly, e.g. `--model neon-low`).
- If the default model hits quota or is invalid, pick another family from `baton modeller`.
- Use `--orkestra` only when the user asks for a large multi-part orchestrator run (not default).

## Workflow
1. **Brief** (`GOREV_X.md`): describe **"what"**, not "how" — goal/rationale, external contracts (API/CLI/backwards compatibility), starting files and scope, acceptance criteria, and any diagnosis. Leave internal design to Gemini; do not repeat the fixed frame or JSON schema that `baton` appends.
   - **Strictness**: lock the file list when parallel tasks share a directory or edits are surgical; for normal tasks allow necessary in-scope edits justified in the report; for read-only review/diagnosis state the question and evidence expectations without prescribing a fix. For visual/video reviews, prefer extracted frame sheets/images (`.jpg`/`.png`) over raw `.mp4` (`read_file` may omit video files), and do not strip file access just because a previous run waited for filenames (sandbox tasks auto-list workspace files and expose `dizin_listele`). Shared context: `-g COMMON.md -g GOREV_X.md` (see `examples/GOREV_ORNEK.md`).
2. **Start** (background): `baton baslat TAG -g GOREV_X.md --yaz DIR1 --yaz DIR2 [--oku DIR] [--worktree [BRANCH]] [--sonra DEP] [--hareketsiz-sure S] [--maks-token N] [--sunucu] [--model ...]`. Use `--worktree` to isolate parallel edits on separate git branches (`baton uygula TAG --onizle` previews conflicts; `baton diff TAG --tur N` and `baton geri-al TAG --tur N` inspect/rollback rounds; `temizle` removes and prunes old worktrees). Use `--sonra DEP` (`--after`) to wait for prerequisite tasks, `baton toplu <plan.json> [--onizle]` for declarative parallel DAG batches, and `baton incele [--base <ref> | --gorev TAG] [--motor gemini|ultrareview|ikisi] --rapor` for adversarial diff reviews. Optional repo defaults live in `.baton.json` (CLI flags always override; read-only `--oku` never inherits `yaz`). For read-only review omit `--yaz`, pass `--oku DIR`, and add `--serbest-cikti` (`--freeform`) for Markdown reports. The live MCP bridge (Q&A, shared board, messages) is on by default (`--kopru-yok` / `--no-bridge` disables it).
   - `TAG`: `[A-Za-z0-9._-]`, 1–64 chars; exit 3 if already running.
   - Exit 2 (missing permission): report the missing rule and stop; **never** pass `--izin-ekle` (`--add-perms`) or `--gecici-izin` (`--session-perms`) automatically (only after explicit user approval with narrow directories; `--gecici-izin` avoids modifying global `settings.json`).
   - `--komut "python3 -m pytest"`: only with a narrow prefix when needed; otherwise sandbox is enabled (`baton` informs Gemini that shell execution is off).
3. **Wait**: run `baton bekle TAG [TAG...]` with Bash `run_in_background: true` (no long foreground blocking). On exit 4 (`SORU`), answer with `baton yanitla TAG --soru-id <ID> -m "<answer>"` and wait again. Shared board/messages/steering: `baton pano oku/yaz/sil`, `baton mesaj oku/gonder`, `baton yonlendir TAG -m "<note>"`. Status: `baton durum [--aktif | --son 15]` or `/baton-relay:durum`. Local lifecycle hooks (outside the plugin bundle): `baton hooks install|status|remove`.
4. **Audit**: `baton rapor TAG` (`--json` for structured output; `--ham` if needed for read-only reviews) -> `baton diff TAG --stat --denetle` (then full `baton diff TAG`, `baton diff TAG --tur N`, or `baton denetle TAG [--siki]`) -> run tests/builds YOURSELF (the report is not proof) -> apply verified worktree changes with `baton uygula TAG [--yontem patch|merge|squash] [--onizle] [--temizle]` (or roll back a round with `baton geri-al TAG --tur N`).
5. **Continue / fix / recover / hand off**: For same-topic follow-ups (2nd-pass review after fixes, iterative refinement, or test failures — typically up to ~3–4 rounds), prefer `baton devam TAG -m "<brief diagnosis / follow-up>. Fix the root cause; report conflicting task/test assumptions in acik_konular."` + `baton bekle TAG` (background) over starting a fresh `baton baslat` task so Gemini keeps its session context (`conversation_id`). Use `baton yonlendir TAG -m "<note>"` / `baton mesaj gonder` for mid-run steering, or `baton dogrula TAG --test "<cmd>" --tur 2` (`--tur N`: at most N fix rounds, N+1 test runs; default 3; defaults `cwd` to the task worktree when present). Interrupted (`kayip`) tasks with a `conversation_id` can also resume via `devam`/`dogrula`; open a fresh task or hand off with `baton aktar TAG [--model <alt>]` / compact with `baton sikistir TAG` when switching topic, after heavy multi-round bloat, or on quota/model failure.
6. **Cancel / clean / stats**: `baton iptal TAG` (running tasks only, else exit 1), `baton temizle --gun 7` (also removes old worktrees and bridge rows), `baton istatistik [--hatalar]` (`stats --errors`) for success, model, error-category, and denied-action metrics.

## Rules & Tokens
- Gemini writes the code (preserving Claude quota); `ajan-yonetici` stays on `sonnet` (use Opus only when requested).
- Do not run `baton izle` or `baton izle --tumu` from Claude tool calls (they are for interactive human terminals); use `baton rapor` instead of reading full `yanit.md` for standard implementation tasks.
- Prefer `baton devam` for same-topic follow-ups (typically up to 3–4 rounds) to keep session context; compact with `baton sikistir` or hand off via `baton aktar` / a fresh task only when rounds pile up or the topic changes.
- Tasks touching distinct files (or using `--worktree`) can run in parallel; avoid overlapping in-place writes.
- Never touch an interactive `agy` session; `--dangerously-skip-permissions` is forbidden (use narrow dirs/prefixes).
- Always check for relaxed tests (deleted asserts, widened thresholds, skips).
