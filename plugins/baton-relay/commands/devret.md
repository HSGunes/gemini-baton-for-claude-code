---
description: Delegate an implementation or review task to the Gemini sub-agent (baton/ajan); Claude verifies
argument-hint: <goal, relevant paths/scope, acceptance criteria, or verification command>
---

Delegate the following task to the `baton-relay:ajan-yonetici` sub-agent:

$ARGUMENTS

Before invoking the sub-agent, briefly inspect the codebase if needed and give it a clear goal brief: goal and rationale, external contracts/constraints, relevant files/directories, acceptance criteria, and verification command (for read-only review/diagnosis, use `/baton-relay:incele` or `/baton-relay:karsit-incele`, or state read-only explicitly). For follow-up iterations on an already-finished task on the same topic, prefer `baton devam <tag>` over opening a fresh task. Consider `--worktree` for parallel branch isolation and `--maks-token` when a token budget is desired. Do not dictate the internal design line by line — leave Gemini room to read the code and build a clean solution. Share cross-task decisions via `baton pano yaz` (prune stale entries with `baton pano sil`); the live MCP Q&A bridge is enabled by default (`--kopru-yok` disables it). When the sub-agent returns, summarize its result for the user: show verification output or evidence for "PASSED", and ask the user about missing rules for "PERMISSION NEEDED".
