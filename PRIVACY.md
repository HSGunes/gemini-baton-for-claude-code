# Privacy Policy — Baton Relay by HSGunes

**Last updated:** 2026-12-21

## Summary

Baton Relay (`baton-relay` Claude Code plugin and companion `baton` CLI) is an independent, open-source (MIT) tool by HSGunes. It has **no developer backend**, collects **no telemetry or analytics**, and transmits data **only when you explicitly hand off a task** through your own locally installed Google Antigravity CLI (`agy`).

## Data Handled by the Author

- **None.** The author does not operate any server, database, analytics, or logging endpoint for Baton Relay. Neither the plugin nor the `baton` CLI sends any data to HSGunes.

## Local Data Stored on Your Machine

When you run tasks, `baton` writes local state files on your machine:

- Task metadata, event streams, reports, and optional task-scoped settings under `$AJAN_DIZIN` (default `$XDG_STATE_HOME/ajan` or `~/.local/state/ajan`).
- Local SQLite bridge database (`$AJAN_DIZIN/kopru.db`) storing task-scoped messages, shared board notes, and live Q&A records on your machine only.
- Task brief Markdown files written by Claude under `<project>/.ajan/`.
- When you explicitly run `baton hooks install`, Baton adds managed lifecycle hook entries to `.claude/settings.local.json` (`--scope project`) or `~/.claude/settings.json` (`--scope user`), which can be cleanly removed at any time via `baton hooks remove`.

You have full control over these files and can remove old tasks with `baton temizle` or delete those directories at any time.

## Third-Party Processing (Google `agy` / Gemini)

Baton Relay's core function is delegating coding or read-only review tasks from Claude Code to Gemini via your own locally installed, signed-in `agy` CLI:

- Only the task prompt you initiate and files inside the directories explicitly passed via `--yaz` / `--oku` are exposed to `agy`.
- Data sent through `agy` is transmitted directly from your machine to Google under your own Google account and is governed by Google's applicable privacy policy and terms of service.
- `baton` enforces a fail-closed permission preflight (exit code `2` when required rules are missing) and runs `agy` in `--sandbox` mode by default unless command prefixes are explicitly permitted.

## Contact

- Support and questions: [GitHub Issues](https://github.com/HSGunes/gemini-baton-for-claude-code/issues)
- Security vulnerabilities: see [SECURITY.md](SECURITY.md)
