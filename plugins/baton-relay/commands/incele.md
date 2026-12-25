---
description: Delegate a read-only second-opinion review, architectural assessment, or root-cause diagnosis to Gemini
argument-hint: <topic to review, relevant dirs/files, focus questions>
---

Delegate the following read-only review / diagnosis task to the `baton-relay:ajan-yonetici` sub-agent:

$ARGUMENTS

- **Read-only mode**: omit `--yaz`, pass only `--oku <dir>`, and add `--serbest-cikti` (`--freeform`) when a free-form Markdown report is wanted (for git-diff adversarial reviews, prefer `/baton-relay:karsit-incele` / `baton incele`; for web+codebase research use `/baton-relay:arastir` / `baton arastir`; for interactive browser UI/console/network QA use `--sablon web-qa`; `baton doktor` checks environment health).
- **Continuity & media**: for a 2nd-pass review after fixes on the same review topic, prefer `baton devam <tag>` so Gemini retains its prior review context; for video (`.mp4`/`.webm`), audio, PDF/Office docs, spreadsheets, or images, use native multimodal analysis via `/baton-relay:medya` / `baton medya` (extracted frame sheets remain a helpful fallback for very long videos).
- Do not prescribe a fix in the brief; state the questions, relevant paths, and evidence expectations (file/line references, contradictions, or risk findings).
- Gemini must not modify any files. When it returns, summarize findings by severity and mark suspicious or unverified claims separately.
