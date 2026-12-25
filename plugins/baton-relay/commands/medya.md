---
description: Analyze video, audio, PDF/Office docs, spreadsheets, or images natively with Gemini (read-only)
argument-hint: -f <file...> [-m "<question>"] [--zaman MM:SS-MM:SS] [--sayfa 1-10] [--fps N] [--transkript] [--formuller]
---

Delegate the following native multimodal media analysis task to the `baton-relay:ajan-yonetici` sub-agent:

$ARGUMENTS

- Run `baton medya <tag> -f <file...> [-m "<question>"] [--zaman MM:SS-MM:SS] [--sayfa 1-10] [--fps N] [--transkript] [--formuller] --bekle` (English alias: `baton media`; for audio-only files `.mp3`/`.wav`/`.m4a`/`.aac`/`.ogg`/`.opus`/`.flac`, `baton ses` / `baton audio` is also available and enables `--transkript` by default when `-m` is omitted).
- Runs in read-only sandboxed mode (no file edits, no shell commands) with native multimodal inspection of video (`.mp4`/`.webm`), audio (`.mp3`/`.wav`/`.m4a`/`.ogg`/`.flac`), documents (`.pdf`/`.docx`/`.pptx`), spreadsheets (`.xlsx`/`.ods`), and images.
- Use `--zaman` / `--fps` / `--transkript` to focus long video or audio segments, `--sayfa` for large PDF/DOCX/PPTX documents, and `--formuller` when spreadsheet formulas matter.
- For follow-up questions on the same media file(s), prefer `baton devam <tag> -m "<follow-up question>"` so Gemini retains its prior analysis context.
- When it returns, present evidence-backed findings anchored by timestamps, page/slide numbers, or sheet/cell references.
