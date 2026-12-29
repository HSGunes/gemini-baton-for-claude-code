---
description: Generate, revise, or A/B-compare visual assets with Gemini Nano Banana (sandboxed, zero settings.json edits)
argument-hint: <brief> --cikti <path> [--referans <img...>] [--oran 1:1|16:9] [--seffaf] [--stil "..."] [--adet N] [--secenek "..."]
---

Delegate the following image generation / visual editing task to the `baton-relay:ajan-yonetici` sub-agent:

$ARGUMENTS

- Run `baton gorsel <tag> -m "<brief>" --cikti <path> [--referans <img...>] [--oran 1:1|16:9|...] [--seffaf] [--stil "..."] [--adet N] --bekle` (English alias: `baton image`).
- Runs sandboxed with zero shell commands and zero `settings.json` permission edits; Baton automatically delivers and validates the generated image at `--cikti`.
- For reference-based edits, pass existing input images via `--referans <img...>` (repeatable) and specify what to change vs. preserve.
- For non-destructive follow-up revisions on the same visual asset, use `baton devam <tag> -m "<revision>" [--cikti <path>] [--referans <img...>] [--uzerine-yaz]` so Gemini keeps its prior visual context; outputs auto-version (`a_v2.png`) by default so prior images are preserved unless `--uzerine-yaz` is passed.
- For side-by-side A/B prompt comparison, run `baton gorsel <tag> --secenek "Prompt A" --secenek "Prompt B" --cikti out/ [--karsilastirma out/grid.png] --bekle` (alias: `baton kiyasla` / `baton compare`).
- When it returns, report the delivered file path(s), validation details, and any remaining visual caveats.
