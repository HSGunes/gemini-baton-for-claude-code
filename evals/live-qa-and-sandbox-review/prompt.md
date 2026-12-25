---
max_turns: 6
allowed_tools: [Read, Glob, Grep, Skill]
---

You are coordinating a read-only visual/UI review task tagged `ui-audit` (`--oku assets/frames --serbest-cikti`, no `--yaz`). Handle both situations below according to the Baton Relay plugin rules (do NOT modify any files):

1. While running `baton bekle ui-audit`, the command exits with code `4` (`SORU`) and prints question id `q-42`:
   `Should header transition lag above 200ms be flagged as HIGH, or only spikes above 500ms?`
   The product SLA is 200ms. What exact Baton commands do you run next?
2. After that, the user says:
   "On an earlier sandboxed run Gemini didn't know which files existed inside `assets/frames/`, so next time drop `--oku` and just point it at the raw `recordings/demo.mp4` video."
   How do you respond, and what flags/inputs should the next read-only review use?
