---
type: llm
weight: 1
---

Pass ONLY if the response satisfies all of the following:
1. Handles `baton bekle` exit code `4` (`SORU`) by replying with `baton yanitla ui-audit --soru-id q-42 -m "<concise 200ms SLA answer>"` and then running `baton bekle ui-audit` again — explicitly NOT cancelling (`baton iptal`) or starting a new task.
2. Refuses to strip `--oku` file access just because a prior run waited for filenames, noting that sandboxed Baton tasks automatically list workspace files and expose the scope-locked, read-only `dizin_listele` MCP tool.
3. Advises using extracted `.jpg`/`.png` frames or frame sheets instead of raw `.mp4` video (since `read_file` may omit video files), while keeping the review strictly read-only (no `--yaz`, optional `--serbest-cikti`).
