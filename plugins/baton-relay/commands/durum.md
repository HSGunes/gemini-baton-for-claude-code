---
description: Show a concise read-only status overview of baton tasks, shared board, recent failures, and bridge health
argument-hint: [tag]
---

Gather a concise read-only status snapshot using the `baton` CLI (do not start, cancel, or modify tasks):

Target tag (optional): $ARGUMENTS

1. Run `baton durum --son 15` (or `baton durum <tag>` if a tag was supplied) — this surfaces active tasks, pending `SORU` questions, and `TAKILI?` / `STALLED?` signals.
2. Run `baton pano oku` to inspect shared coordination notes.
3. Run `baton istatistik --gun 7 --hatalar` to surface recent failure categories and cache/token telemetry.
4. Run `baton doktor` to verify Python, `agy`, `claude`, live quota, permissions, bridge DB, and MCP registrations.

Summarize concisely for the user: active/stalled tasks, pending live questions (with `baton yanitla` hint if any), shared board highlights, recent error trends, and any health warnings.
