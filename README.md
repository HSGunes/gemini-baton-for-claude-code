# Baton Relay (`gemini-baton-for-claude-code`)

[![Tests](https://github.com/HSGunes/gemini-baton-for-claude-code/actions/workflows/tests.yml/badge.svg)](https://github.com/HSGunes/gemini-baton-for-claude-code/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/HSGunes/gemini-baton-for-claude-code?color=38bdf8)](https://github.com/HSGunes/gemini-baton-for-claude-code/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab.svg)](pyproject.toml)
[![Platforms](https://img.shields.io/badge/OS-Linux%20%7C%20macOS%20%7C%20Windows-2ea44f.svg)](.github/workflows/tests.yml)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-0%20(stdlib%20only)-8b5cf6.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Claude plans & verifies. Gemini implements, sees, listens & generates.**

Baton Relay (by HSGunes) is a zero-dependency Claude Code plugin and CLI orchestrator that delegates long-running coding, multimodal analysis, and Nano Banana image tasks to Google's `agy` (Antigravity CLI) while Claude keeps the architecture, review, and final test check.

Unlike one-shot wrappers that fire a prompt and block your terminal, Baton manages **parallel background tasks**, a **live two-way MCP bridge** (Gemini asks Claude questions mid-run and resumes without losing context), **isolated git worktrees** with per-round checkpoints, **automatic HTTP 503 recovery**, and **zero-write-permission Nano Banana image generation & A/B comparison**.

[Türkçe README](README.tr.md) · [Latest Release (`v0.14.0`)](https://github.com/HSGunes/gemini-baton-for-claude-code/releases/latest) · [Changelog](CHANGELOG.md)

<p align="center"><img src="https://raw.githubusercontent.com/HSGunes/gemini-baton-for-claude-code/main/assets/demo.svg" alt="Terminal demo: live two-way MCP Q&A, worktree verification, side-by-side Nano Banana comparison, and baton durum status" width="900"></p>

*Animated from [`assets/demo.txt`](assets/demo.txt) (`python3 scripts/make_demo_svg.py assets/demo.txt assets/demo.svg`): worktree task + live MCP `claude_sor` Q&A + `baton dogrula` + parallel `baton kiyasla` + `baton durum`.*

<p align="center"><img src="https://raw.githubusercontent.com/HSGunes/gemini-baton-for-claude-code/main/assets/kiyasla-showcase.png" alt="Side-by-side Nano Banana comparison sheet generated and stitched by baton kiyasla" width="820"></p>

*Generated and stitched by Baton Relay itself (`baton kiyasla`): competing Nano Banana prompts raced in parallel in zero-permission sandbox mode and stitched into a labeled comparison sheet.*

```text
You ─▶ Claude Code               plans, reviews diffs, runs your tests, answers live questions
         └─▶ baton-relay:ajan-yonetici   optional subagent (model: inherit) running the loop
               └─▶ baton CLI ⇄ MCP Bridge ⇄ agy ─▶ Gemini + Nano Banana (worktrees, audio/video, images)
```

## Why Baton instead of raw `agy -p`?

| Capability | Raw `agy -p "..."` | Baton Relay (`baton`) |
|---|---|---|
| **Long & parallel runs** | Blocks Claude's Bash call & hits timeouts | Detached background supervisor (`bekci`); runs 90+ min jobs & parallel DAG waves (`toplu`, `izle --tumu`) |
| **Mid-task communication** | One-way pipe; guesses when blocked | **Two-way MCP bridge**: Gemini calls `claude_sor`, wakes `baton bekle` (`exit 4`), resumes with your answer |
| **Safety & code isolation** | Manual perms; parallel runs overwrite each other | Fail-closed permission preflight, `--gecici-izin`, default `--sandbox`, isolated `--worktree`, `geri-al`, static `denetle` |
| **Resilience & recovery** | Fails on 503; loses context on quota | Auto HTTP 503 retry (`--yeniden-dene`), effort-aware `STALLED?`, `--maks-token`, session handoff (`aktar`) |
| **Images, audio & video** | Artifacts buried in `brain/<id>/`; `3gpp` `.m4a` fails | `gorsel`/`kiyasla` atomic delivery + `_v2` protection + A/B sheet; `ses` auto-converts Samsung `3gpp` `.m4a` |
| **Telemetry** | Raw stdout only | Structured `rapor.json`, net + cache + gross token stats (`istatistik`), searchable `gecmis` |

## Features

- **Background tasks.** `baslat` returns immediately and `bekle` blocks until the task finishes, so Claude can do other work in the meantime.
- **Verification by your own tests.** `dogrula --test "<cmd>"` runs your command and sends failures back to Gemini for up to `--tur` fix rounds (default 3; tests run at most `N + 1` times).
- **Continue in context.** `devam` resumes the same Gemini conversation (`--conversation <id>`), so fixes keep the earlier context.
- **Narrow write access.** Gemini may only write to the `--yaz` directories. Missing rules stop the run with exit code 2 before any tokens are spent; pass `--gecici-izin` (`--session-perms`) to grant task-scoped rules via `agy --settings` without modifying global `settings.json`.
- **Sandboxed by default.** With no `--komut` prefixes the terminal is disabled (`--sandbox`). Sandbox tasks automatically inject a workspace file listing for allowed `--yaz`/`--oku` directories into `GEMINI.md` and expose the scope-locked, read-only `dizin_listele` MCP tool so Gemini can discover deeper files without shell access.
- **Context-friendly for Claude.** `rapor` prints a compact structured summary (enforced via `agy --json-schema`, disable with `--freeform`, including any `denied_actions` refused by `agy`), and the optional subagent keeps the whole loop out of your main session.
- **Orchestrator models.** agy's orchestrator models can be selected explicitly with `--orkestra` (`--orchestrate`); they are never selected automatically as the default.
- **Zero dependencies.** Python 3.10+ standard library only (`baton/` package + backwards-compatible `ajan.py` facade + `baton_kopru.py`), backed by **479 tests** running across Linux, macOS, and Windows (Python 3.10–3.13, 17-job CI matrix) against fake `agy`/`claude` binaries.
- **Two-way bridge (enabled by default; `--no-bridge` to disable).** Task-scoped local MCP + SQLite (WAL): (1) live mid-task Q&A (`claude_sor` wakes `baton bekle` with exit code `4`, `baton yanitla` unblocks Gemini without closing its session), (2) shared message bus (`baton mesaj`), coordination board (`baton pano`), scoped sandbox file listing (`dizin_listele`), and read-only task visibility (`gorev_durumu`, `gorev_raporu`), (3) reverse read-only Claude advisory (`baton claude` / `claude_danis`) guarded by `BATON_DEPTH` against recursion.
- **Multimodal & deep research workflows.** Zero-permission sandboxed Nano Banana image generation & editing (`baton gorsel` / `image` with automatic `--cikti` delivery, reference edits, pure-stdlib PNG/JPEG/WebP inspection, and `baton devam` revisions), native read-only multimodal analysis of video, audio, PDF/Office docs, spreadsheets, and images (`baton medya` / `media`), and grounded web + codebase research (`baton arastir` / `research`).

## Measured production telemetry

Real 7-day `baton istatistik --gun 7` snapshot from production ROS 2 engineering and Nano Banana image sessions (`v0.14.0`):

- **23 tasks** (`87.0%` success rate, `65.2%` first-round pass, avg `1.30` rounds)
- **Token volume:** `9.37M` uncached + `159.35M` prompt cache (**`95.5%` cache hit rate**) = **`168.72M` gross tokens** (`1.19M` thinking)
- **Longest uninterrupted run:** `96 min` (`5762.8s`) background task with zero false `STALLED?` alerts; **22-second** live MCP Q&A turn (`claude_sor` → `baton yanitla`)

Individual task measurements from earlier development sessions on this repository:

| Task | Gemini (`baton durum`) | Claude side |
|---|---|---|
| Automatic model catalog feature (model: neon) | ~420k tokens, 716 s | ~48k tokens (historical; Sonnet manager subagent) |
| Orchestrator mode feature (`--orkestra`) | ~459k tokens, 485 s | ~56k tokens (historical; Sonnet manager subagent) |
| End-to-end small fix via `/baton-relay:devret` (model: hydrogen) | ~40k tokens, 36 s | not measured |
| Demo above (slugify fix) | 41,611 tokens, 75.2 s | not measured |

- These are individual measurements from this project's own development sessions, not a benchmark; every task is different. The Gemini column is `baton durum` tokens (input + output; cache reads are not included).
- "Claude side" is the reported total token count of the `baton-relay:ajan-yonetici` subagent (historical measurements recorded while it was pinned to Sonnet; the subagent now defaults to `model: inherit`) covering writing the task, waiting, and checking. The main session only sees a short result; the main session's own tokens are not in this table. The Claude side was not measured for the last two rows.
- Simple math: in the first two tasks, about 10–11% of the combined tokens were on the Claude side and about 89–90% on Gemini (48/(420+48) ≈10.3%; 56/(459+56) ≈10.9%). Tokens are not the same price or quota unit across the two providers; this is not a "money saved" claim, just an indication of where the work shifts.

## Requirements

- Claude Code (for the plugin)
- Google Antigravity CLI `agy` on `PATH`, signed in
- Python 3.10+
- Linux, macOS, or Windows (CI runs the test suite on all three, Python 3.10–3.13).

## Quick start

Inside Claude Code (2.1.275+, one-step install):

```bash
/plugin install baton-relay --marketplace HSGunes/gemini-baton-for-claude-code
```

Or from your terminal (two-step plugin install + CLI):

```bash
claude plugin marketplace add HSGunes/gemini-baton-for-claude-code
claude plugin install baton-relay@baton-relay
pipx install git+https://github.com/HSGunes/gemini-baton-for-claude-code
export AJAN_DIL=en        # English messages (default: Turkish)
baton --help
```

The plugin itself is Markdown only (skill, subagent, and seven slash commands in `plugins/baton-relay/`: four commands for delegation/review/status plus `/baton-relay:gorsel`, `/baton-relay:medya`, and `/baton-relay:arastir`); the `baton` CLI is installed separately with [pipx](https://pipx.pypa.io/stable/installation/). If `~/.local/bin` is not on your `PATH`, run `pipx ensurepath`. For one-shot cross-platform onboarding (environment checks, optional MCP bridge registration, `--hooks user|project`, and `--config`; never mutates write or command permissions), run `baton kur` (`baton setup`; preview with `--onizle`).

Then allow Gemini to write inside your project, once per project (it backs up agy's `settings.json` first):

```bash
cd your-project
baton perms check --write "$PWD" --add-perms
```

Without this rule the subagent stops with `PERMISSION NEEDED` and tells you the exact rule to add; it never grants permissions on its own. Restart Claude Code, then ask:

```text
/baton-relay:devret Add input validation to src/parser.py so empty strings raise ValueError; verify with: python3 -m pytest tests/test_parser.py
```

Claude hands the task to the `baton-relay:ajan-yonetici` subagent. The subagent writes a task file, starts Gemini, waits, runs the test command itself and returns one of `PASSED`, `FAILED` or `PERMISSION NEEDED`, together with the changed files and the test output.

## Usage

### From Claude Code

| What you do | What happens |
|---|---|
| `/baton-relay:devret <task>` | The subagent runs the full loop and returns a short, evidence-backed result. |
| `/baton-relay:incele <topic>` | Read-only second-opinion review, architecture evaluation or root-cause diagnosis by Gemini (no `--yaz`, optional `--freeform`). |
| `/baton-relay:karsit-incele [ref\|tag]` | Skeptical, evidence-first read-only adversarial diff review via `baton incele --rapor`. |
| `/baton-relay:durum` | Compact status snapshot of recent tasks, stalled flags, pending questions, and shared board. |
| `/baton-relay:gorsel <prompt>` | Zero-permission sandboxed Nano Banana image generation & editing via `baton gorsel` (auto-delivers artifacts to `--cikti`, supports `--referans`, `--oran`, `--seffaf`, `--stil`, `--adet`, and `baton devam` revisions). |
| `/baton-relay:medya <file> <question>` | Read-only multimodal analysis of video, audio, PDF/Office docs, spreadsheets, or high-res images via `baton medya`. |
| `/baton-relay:arastir <topic>` | Grounded read-only web & optional codebase deep research via `baton arastir`. |
| Ask Claude to "give this to Gemini" | The `ajan` skill triggers and Claude drives the loop itself. |
| Ask for several independent tasks | Claude starts them in parallel. The skill tells Claude not to run tasks that touch the same files at the same time. |

### From the terminal

```bash
# 1. Start a task in the background (Gemini may write only to ./src)
baton baslat parser-fix -m "Make parse() raise ValueError on empty input" --yaz ./src

# 2. Wait until it finishes
baton bekle parser-fix

# 3. Read the compact report: summary, changed files, open issues
baton rapor parser-fix

# 4a. Tests failed? Continue in the same conversation
baton devam parser-fix -m "tests/test_parser.py::test_empty still fails with KeyError. Fix the root cause, do not relax tests." --bekle

# 4b. Or let baton run the test → fix loop
baton dogrula parser-fix --test "python3 -m pytest tests/test_parser.py" --tur 2
```

`baton durum` lists all tasks (example output with `AJAN_DIL=en`):

```text
TAG         MODEL     STATUS  VERIFY  ROUND  DURATION  LAST STEP       FILES  TOKENS
parser-fix  neon      bitti   -       1      84.2s     agent_response  1      243461
```

For longer tasks, put the context in Markdown files and pass them with `-g` (`-g A -g B` and `-g A B` both accept multiple files; see [examples/TASK_EXAMPLE.en.md](examples/TASK_EXAMPLE.en.md)).

### Example templates

- [examples/TASK_EXAMPLE.en.md](examples/TASK_EXAMPLE.en.md) — English task brief template (Turkish version: [examples/GOREV_ORNEK.md](examples/GOREV_ORNEK.md))
- [examples/REVIEW_EXAMPLE.md](examples/REVIEW_EXAMPLE.md) — Read-only review / diagnosis brief template
- [examples/baton.example.json](examples/baton.example.json) — Project-level `.baton.json` defaults
- [examples/batch.example.json](examples/batch.example.json) — Declarative parallel DAG plan for `baton toplu` (safe-by-default with `"gecici_izin": false`)

## Command reference

Subcommands are Turkish. The English meaning is in the second column.

| Command | Meaning | Key options |
|---|---|---|
| `baslat <tag>` | start | `-g FILE...` or `-m TEXT`, `--sablon NAME` (`--template`), `--model`, `--orkestra` (`--orchestrate`), `--effort`, `--yaz DIR`, `--oku DIR`, `--komut PREFIX`, `--sure 30m`, `--hareketsiz-sure S`, `--yeniden-dene N`, `--sandbox`, `--izin-ekle`, `--gecici-izin` (`--session-perms`), `--serbest-cikti` (`--freeform`), `--kopru` (`--bridge`), `--kopru-yok` (`--no-bridge`), `--worktree [BRANCH]`, `--worktree-yok`, `--sonra DEP`, `--maks-token N`, `--sunucu` (`--server`), `--canli-girdi` (`--stream-input`), `--bekle` |
| `bekle [<tag>...]` | wait | `--zaman-asimi SECONDS` (exit `4`: running task asked a live question) |
| `yanitla <tag>` | answer/reply | `-m TEXT` (required), `--soru-id ID` |
| `yonlendir <tag>` (`steer`) | mid-turn steering | `-m TEXT` (sends live steering note to `gemini:<tag>`, delivered over NDJSON with `--canli-girdi` or MCP) |
| `mesaj gonder\|oku` | msg send\|read | `--alici`, `-m`, `--kanal`, `--konu`, `--tumu`, `--json` |
| `pano yaz\|oku\|sil` | board set\|get\|del | `<key> [<value>]`, `--proje` (`--project`), `--yazar`, `--json` |
| `claude` | reverse advisory | `-m QUESTION`, `--baglam`, `--dizin`, `--model` (`sonnet`), `--effort` (`low`), `--oturum-id`, `--oturum-kaydet` (`--persist-session`), `--max-budget-usd`, `--fallback-model`, `--json` (hardened read-only `plan` mode + prompt-cache optimization; blocked when `BATON_DEPTH>=1`) |
| `mcp` | MCP stdio server | `--rol gemini\|claude\|hepsi`, `--etiket TAG`, `--channel` (experimental Claude Code channel push; supports `resources/subscribe` & `tasks/*`) |
| `aktar <tag>` (`handoff`) | session handoff / quota rescue | `--yeni-etiket TAG`, `--model`, `--effort`, `--maks-token N`, `-m NOTE`, `--bekle` |
| `durum [<tag>]` | status | `--aktif`, `--son N`, `--tumu`, `--json` (live ticking elapsed duration, resolved model / `[gorsel]`, effort-aware `STALLED?` thresholds, plus `net + cache_read = gross` & `thinking` tokens) |
| `rapor <tag>` | report | `--ham` (raw response), `--json` (structured report + bridge logs) |
| `diff <tag>` | task git diff | `--stat`, `--tur N` (`--round N`), `--denetle` (`--audit`), `--json` (scoped to worktree or written files) |
| `geri-al <tag>` (`rollback`) | roll back worktree round | `--tur N` (`--round N`), `--json` |
| `incele` (`review`) | adversarial git-diff review | `--base REF`, `--gorev TAG`, `--odak TEXT`, `--etiket TAG`, `--motor gemini\|ultrareview\|ikisi`, `--maks-token N`, `--zaman-asimi S`, `--rapor`, `--json`, `--bekle` (always read-only) |
| `gorsel <tag>` (`image`) | Nano Banana image generation & editing | `-m PROMPT`, `--cikti PATH`, `--referans FILE...`, `--oran RATIO`, `--seffaf`, `--stil STYLE`, `--adet N`, `--secenek PROMPT...` (2–6 parallel A/B variants + contact sheet), `--bekle` (zero-permission sandbox, stdlib PNG/JPEG/WebP inspection, optional format conversion, per-round archival, non-destructive `devam` revisions) |
| `kiyasla <tag>` (`compare`) | side-by-side image A/B comparison | `--secenek PROMPT...` (2–6 competing prompts), `--cikti PATH`, `--referans FILE...`, `--oran RATIO`, `--stil STYLE`, `--bekle` (runs variants in parallel and stitches a labeled comparison sheet via Pillow PNG, `ffmpeg`, or HTML fallback) |
| `medya <tag>` (`media`) | native multimodal media analysis | `-f FILE...`, `-m QUESTION`, `--zaman MM:SS-MM:SS`, `--sayfa RANGE`, `--fps N`, `--cozunurluk low\|medium\|high`, `--transkript`, `--formuller`, `--bekle` (read-only sandbox: video, audio, PDF/Office, spreadsheets, images) |
| `ses <tag>` (`audio`, `dinle`, `listen`) | audio-only listening & transcription | `-f AUDIO...`, `-m QUESTION`, `--zaman MM:SS-MM:SS`, `--transkript` (default when `-m` omitted), `--transkript-yok`, `--bekle`, `--rapor` (read-only sandbox: `.mp3`, `.wav`, `.m4a`, `.aac`, `.ogg`, `.opus`, `.flac`; auto-normalizes `3gpp` `.m4a` / `webm` via `ffmpeg` without modifying originals) |
| `arastir <tag>` (`research`) | grounded web & codebase research | `-m QUERY`, `--oku DIR...`, `--alan DOMAIN...`, `--odak TEXT`, `--derinlik hizli\|standart\|derin`, `--bekle` (read-only web search/URL synthesis + optional codebase context) |
| `denetle <tag>` (`audit`) | static diff audit | `--siki` (`--strict`), `--json` (relaxed tests, scope violations, deletions, masked secrets) |
| `uygula <tag>` (`apply`) | apply worktree changes | `--yontem patch\|merge\|squash`, `--onizle` (`--dry-run`), `--temizle` (`--cleanup`), `--json` |
| `istatistik` (`stats`) | task analytics | `--gun N` / `--days N` (default 30; `0` = all), `--hatalar` (`--errors`), `--json` (surfaces `net + cache_read = gross` token breakdown, cache hit rate, `thinking` tokens & error breakdown) |
| `gecmis` (`history`) | filterable task history | `--gun N`, `--durum STATUS`, `--model`, `--ara TEXT`, `--cok-turlu`, `--tumu`, `--son N`, `--json` (surfaces `net + cache_read = gross` & `thinking` token breakdown; deduplicates worktree file counts) |
| `disari-aktar` (`export`) | export task telemetry (JSON/CSV/Markdown) | `--anonim` (`--anonymize`), `--gun N`, `--tumu` |
| `devam <tag>` | continue | `-m TEXT` (required), `--cikti PATH` (`--output`), `--referans FILE...` (`--ref`), `--uzerine-yaz` (`--overwrite`), `--bekle` (for `gorsel` tasks, defaults to versioned filenames `_v2`, `_v3`, ... so prior outputs are never overwritten accidentally) |
| `dogrula <tag>` | verify loop | `--test CMD` (optional when set in `.baton.json`), `--tur N` (default 3), `--cwd DIR` (defaults to task worktree), `--zaman-asimi SECONDS` |
| `izle [<tag>]` | live event stream or dashboard | `--tumu` (`--all`), `--aralik` (`--interval`), `--tek-kare` (`--once`), `--claude-ajanlari` (`--with-claude`) |
| `iptal <tag>` | cancel running task (SIGTERM, then SIGKILL after 5 s; exit 1 if not running) | |
| `temizle` | delete old tasks, worktrees, agy sessions, and bridge rows | `--gun DAYS` (default 7), `--agy-temizleme` (`--keep-agy-sessions`) |
| `sikistir <tag>` (`compact`) | compact a finished task's `agy` session | |
| `hooks install\|status\|remove` | manage directory-safe Claude Code hooks | `--scope project\|user`, `--dizin DIR`, `--json` |
| `toplu <plan>` (`batch`) | declarative parallel DAG runner & conflict matrix | `--es-zamanli N` (`--concurrency`), `--sunucu` (`--server`), `--onizle` (`--dry-run`), `--json` |
| `sunucu baslat\|durum\|durdur\|yeniden-baslat` (`server`) | manage shared local `agy server` | `--json` |
| `sablon` (`templates`) | built-in & local brief templates | 8 built-in (`incele`/`review`, `hata-avla`/`bugfix`, `test-yaz`/`tests`, `belge`/`docs`, `gorsel`/`image`, `medya`/`media`, `arastir`/`research`, `web-qa`/`browser`) & `.baton/templates/*.md` (used with `baslat --sablon`) |
| `kur` (`setup`) | one-shot cross-platform onboarding | `--onizle`, `--hooks user|project`, `--config`, `--json` (never mutates write/command permissions) |
| `izin kontrol` | check permissions only | `--yaz`, `--komut`, `--izin-ekle` |
| `modeller` (`models`) | list available models and aliases | `--yenile` (`--refresh`), `--json` |
| `doktor` (`doctor`) | check & safely repair Python, `agy` + quota, `claude`, `settings.json`, `config.json`, bridge DB, MCP registrations, and release updates | `--duzelt` (`--fix`: refreshes stale >24h `models_cache.json` & marks stale unread `kopru.db` messages from closed tasks as read without mutating write/command permissions), `--eski-kurallari-temizle` (also strips legacy `unsandboxed(...)` entries in `~/.gemini/config/config.json` `userSettings.globalPermissionGrants` with backup), `--json` |
| `surum` (`version`) | installed version & cached GitHub Releases update check | `--kontrol` (`--check`), `--json` (fail-open 24h `surum_cache.json` cache) |

Task tags (`<tag>`) may only contain `[A-Za-z0-9._-]` and must be 1–64 characters long.

Model aliases are derived dynamically from the `agy models` catalog (`<family>`, `<family>-xhigh`, `<family>-high`, `<family>-medium`, `<family>-orta`, `<family>-low`, plus any full model ID). The default model is selected automatically from the first available family on your account in preference order (`neon` → `carbon` → `hydrogen` → `helium` → `argon` → `flash`), and can be overridden with `AJAN_MODEL` or `--model`. Run `baton modeller` to inspect available families and aliases. The catalog is cached for 24 hours; when a new Gemini family appears on refresh, a single-line notice is printed to stderr. If orchestrator models exist in the catalog, `orkestra` / `orchestrator` (preferring the `neon` orchestrator, otherwise the first listed) and `orkestra-<suffix>` / `orchestrator-<suffix>` aliases (e.g. `orkestra-carbon` for bare `gemini-pro-orchestrator`, `orkestra-g1-pro`, `orkestra-argon`) are also derived; they are never chosen automatically as the default. `--orkestra` (`--orchestrate`) is shorthand for `--model orkestra` and cannot be combined with `--model`. Note that `--effort` is stripped with a warning on `--orkestra` models, and unknown `--model` IDs emit an early warning against the local `baton modeller` catalog.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `AJAN_DIL` | `tr` | `--help`, message and prompt language: `tr` or `en` |
| `AJAN_AGY` | `agy` | Path to the `agy` binary |
| `AJAN_DIZIN` | `$XDG_STATE_HOME/ajan` or `~/.local/state/ajan` | Task state directory |
| `AJAN_AYAR` | `~/.gemini/antigravity-cli/settings.json` | agy permissions file |
| `AJAN_MODEL` | automatic | Default model alias or full model ID (overridden by `--model`) |
| `AJAN_EK_KURAL` (`AJAN_EXTRA_RULES`) | empty | Optional extra rule line appended to each task's `GEMINI.md` frame |
| `AJAN_KOPRU` | on | Set `0` to disable the task-scoped MCP bridge by default on `baslat` |
| `AJAN_YAPILANDIRMA` (`AJAN_CONFIG`) | auto | Path to `.baton.json` project config (`0` disables auto-discovery) |
| `AJAN_TAKILMA_SURESI` | effort-aware (`180`–`420`) | Override idle seconds before `durum` / `izle --tumu` flags a running task as `STALLED?` (default scales by effort: `low` 180s, `medium` 240s, `high` 300s, `xhigh`/`max`/`orkestra` 420s) |
| `AJAN_503_DENEME` | auto | Max Baton-managed auto-retries with backoff on transient HTTP 503 / `UNAVAILABLE` failures (overridden by `--yeniden-dene`; never retries 429 quota/credits exhaustion) |
| `AJAN_KOPRU_DB` | `$AJAN_DIZIN/kopru.db` | Shared SQLite bridge database path |
| `AJAN_CLAUDE` | `claude` | Path to the `claude` binary for reverse advisory (`baton claude` / `claude_danis`) |
| `AJAN_KOTA_UYARI` / `AJAN_KOTA_KONTROL` / `AJAN_KOTA_KAPALI` | `0.10` / off / off | Gemini 5h low-quota warning threshold, live preflight on `baslat`, or disable quota checks (`1`) |
| `AJAN_GEMINI_HOOKS` | `1` | Write Gemini-side portable `hooks.json` (`PreToolUse`/`Stop`) in task-scoped `.agents/plugins/baton/` (`0` disables) |
| `AJAN_SUNUCU` / `AJAN_CANLI_GIRDI` | off | Default `--sunucu` (shared `agy server`) / `--canli-girdi` (NDJSON live steering) on `baslat` |
| `AJAN_GUNCELLEME_KAPALI` (`BATON_NO_UPDATE_CHECK`) | off | Set `1` to disable periodic 24h GitHub Releases update checks and CLI update notices |

### Two-way MCP bridge (optional setup)

Task-scoped live Q&A is enabled by default and requires no global config: `baton baslat` injects a task-local MCP plugin under `calisma/.agents/plugins/baton/` (disable with `--no-bridge` / `--kopru-yok`). Tools are role- and context-aware (with `annotations`, `outputSchema`/`structuredContent`, and `notifications/progress` when requested), including `dizin_listele` (scoped read-only file listing for sandbox tasks alongside the auto-injected workspace listing), `gorev_diff`, `gorev_denetle`, and `pano_sil`, plus read-only MCP Resources (`baton://tasks`, `baton://board`, `baton://questions/pending`, `baton://tasks/{etiket}/report`, `baton://tasks/{etiket}/diff`) and Prompts (`adversarial-diff-review`, `task-brief`, `handoff-summary`). To let interactive Claude Code and `agy` sessions share the board/mailbox, task status, and reverse advisory directly, run `baton kur` or register manually once (verify with `baton doktor`):

```bash
agy mcp add baton -- baton mcp --rol gemini
claude mcp add -s user baton -- baton mcp --rol claude
```

## Permissions

`agy` reads its allow-list from `settings.json`:

```json
{ "permissions": { "allow": ["write_file(/abs/path/to/project/src)", "command(python3 -m pytest)"] } }
```

`baton baslat` checks that every `--yaz` directory and `--komut` prefix is covered. If one is missing, it exits with code 2 and prints the rules to add. `--izin-ekle` adds them permanently after taking a timestamped backup; `--gecici-izin` (`--session-perms`) instead writes a task-local `oturum_ayarlari.json` and passes it via `agy --settings` (including on `devam` rounds) without modifying global `settings.json`. If `settings.json` is not valid JSON, the file is left untouched and the command fails. If `agy` refuses any action during a headless run, `denied_actions` are stored and shown by `baton rapor`.

## Keeping token use down

- Every `devam` round re-reads the whole Gemini conversation, so a second round often costs more than the first. Keep `dogrula --tur` low, and when a conversation gets long, start a fresh task with a written diagnosis.
- Use `--model neon-low` (or another light tier from `baton modeller`) for mechanical tasks. It spends fewer thinking tokens.
- On the Claude side, prefer `rapor` over `izle` or `rapor --ham`.
- Note that `agy` loads your globally enabled MCP servers and its full tool set into every task.
- Reserve `--orkestra` for large, multi-part tasks; orchestrator models may consume more quota (not measured).

## Limitations

- Requires a local, signed-in `agy`. Tasks run on the same machine; there is no remote worker support.
- Primary CLI subcommands and slash-command slugs are Turkish (English CLI aliases such as `start`, `wait`, `report` also work), while the plugin skill, agent, and command instructions are written in English. Setting `AJAN_DIL=en` translates `--help`, status messages and task prompts; `agy` output and task contents stay as they are.
- The summary `TOKENS` column in `durum` covers uncached input and output; full `net + cache_read = gross` and `thinking` token breakdowns are shown in `durum <tag>`, `durum --json`, `istatistik`, and `gecmis`.
- Not affiliated with Anthropic or Google.

## Development

```bash
git clone https://github.com/HSGunes/gemini-baton-for-claude-code.git
cd gemini-baton-for-claude-code
python3 -m pytest                    # fake agy; never calls the real CLI
claude plugin validate .
claude plugin validate plugins/baton-relay
ln -sfn "$PWD/bin/baton" ~/.local/bin/baton   # Linux/macOS: use your clone directly
```

Without the plugin, `python3 ajan.py --help` (or `bin\baton.cmd --help` on Windows) works with no install, and `pip install .` registers the `baton` and `ajan` commands on Linux, macOS, and Windows.

The social preview image (uploaded in GitHub repository settings, not used in the README) is regenerated with `python3 scripts/make_social_preview.py` (requires Pillow); for the demo, run `python3 scripts/make_demo_svg.py assets/demo.txt assets/demo.svg`.

Issues and pull requests are welcome. Please include a test for behaviour changes. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
