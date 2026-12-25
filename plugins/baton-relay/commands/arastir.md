---
description: Run grounded web and codebase read-only research with Gemini, citing URLs and file:line evidence
argument-hint: -m "<topic>" [--oku <dir...>] [--alan <domain...>] [--odak "..."] [--derinlik hizli|standart|derin]
---

Delegate the following read-only web + codebase research task to the `baton-relay:ajan-yonetici` sub-agent:

$ARGUMENTS

- Run `baton arastir <tag> -m "<topic>" [--oku <dir...>] [--alan <domain...>] [--odak "..."] [--derinlik hizli|standart|derin] --bekle` (English alias: `baton research`).
- Runs in read-only mode (no file modifications) with grounded citations: require direct URLs for external web claims and `file:line` references for codebase findings.
- Pass `--oku <dir...>` to cross-reference local project code, `--alan <domain...>` to prioritize authoritative domains, and `--derinlik` (`hizli`, `standart`, `derin`) to match investigation depth.
- For deeper follow-up questions on the same topic, prefer `baton devam <tag> -m "<follow-up>"` to retain gathered research context.
- When it returns, summarize verified findings with URL and `file:line` citations, separating unverified or conflicting claims clearly.
