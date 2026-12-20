# Changelog

All notable changes to Baton Relay (`baton` / `ajan` CLI and `baton-relay` Claude Code plugin) are documented in this file.

## Unreleased (`feat/mcp-bridge` — targeting `v0.11.0`)

### Added
- **Two-way MCP bridge (`baton_kopru.py`):** Zero-dependency SQLite WAL + stdio JSON-RPC 2.0 MCP server (`baton mcp`), task-scoped auto-injected `.agents/plugins/baton/` plugin (enabled by default; `--kopru-yok` / `--no-bridge` or `AJAN_KOPRU=0` to disable), live mid-task Q&A (`baton bekle` exit `4` + `baton yanitla`), shared message bus (`baton mesaj`), coordination board (`baton pano`), read-only task visibility (`gorev_durumu`, `gorev_raporu`), and `BATON_DEPTH`-guarded read-only reverse advisory (`baton claude` / `claude_danis`).
- **Modular `baton/` package:** Split monolithic `ajan.py` into stdlib-only modules (`mesajlar`, `ortam`, `katalog`, `izinler`, `rapor`, `bekci`, `doktor`, `worktree`, `istatistik`, `denetle`, `yapilandirma`, `cli`) with a backwards-compatible `_AjanFacade` in `ajan.py`.
- **Git worktree isolation & safe apply:** `baslat --worktree [BRANCH]` (and `--worktree-yok` / `--no-worktree`), automatic cleanup in `temizle`, default `cwd` in `dogrula`, and `baton uygula` (`apply`) supporting `patch` (default), `merge`, `squash`, `--onizle` (`--dry-run`), and `--temizle` (`--cleanup`).
- **Task diff & static auditor:** `baton diff ETIKET [--stat] [--denetle] [--json]` and `baton denetle` (`audit`) `[--siki] [--json]` checking removed assertions, added skips, out-of-scope/read-only edits, deleted files, masked secret patterns, and large additions.
- **Project config (`.baton.json`):** Optional repository configuration (`model`, `effort`, `sure`, `hareketsiz_sure`, `worktree`, `kopru`, `ek_kural`, `dogrulama_komutu`, `yaz`, `oku`, `komut`) with strict CLI precedence and read-only safety; `dogrula` falls back to `dogrulama_komutu` when `--test` is omitted.
- **Analytics, error breakdown, stall detection & control tower:** `baton istatistik` (`stats`) `[--gun N] [--hatalar] [--json]`, `baton izle --tumu` (`watch --all`) `[--aralik S] [--tek-kare]`, `TAKILI?` / `STALLED?` detection in `durum` / `izle --tumu`, and `--hareketsiz-sure` (`--idle-timeout`) watchdog termination.
- **Task dependencies:** `baslat --sonra ETIKET` (`--after TAG`) with cycle/missing/self validation, automatic prerequisite summary injection into `GEMINI.md`, and fail-fast abort when prerequisites fail.
- **New plugin command & diagnostics:** `/baton-relay:incele` read-only review command and `baton doktor` (`doctor`) health check.
- **Paket B — MCP bridge DX & 2026 MCP protocol upgrade:** Safe `pano.proje` SQLite migration, project-scoped `pano yaz|oku` (`--proje`) + `pano sil` / `pano_sil` + stale board pruning in `kopru_temizle`; context-aware `gemini` MCP tool exposure (`claude_sor` / `claude_danis`), opportunistic `yeni_mesajlar` delivery, pre-injected peer context in `GEMINI.md`, clean `--serbest-cikti` prompts/reports, observed+reported file reconciliation in `extract_rapor`, optional `tasarim_notlari` + descriptions in `RAPOR_JSON_SCHEMA`, `claude_danis` `cwd` inference/`cost_usd`/`duration_ms`/`okundu=1` audit logs/EN prompts; MCP `initialize.instructions`, tool `annotations` + `outputSchema`/`structuredContent`, bilingual tool descriptions, `gorev_diff` (default `stat_only=true`) & `gorev_denetle` tools, MCP Resources (`baton://tasks`, `baton://board`, `baton://questions/pending`, `baton://tasks/{etiket}/report`, `baton://tasks/{etiket}/diff`), MCP Prompts (`adversarial-diff-review`, `task-brief`, `handoff-summary`), and `notifications/progress` heartbeats.
- **Paket C — Plugin modernization, adversarial diff review, token budget, and worktree checkpoints:** Added `/baton-relay:durum` and `/baton-relay:karsit-incele` commands, `disallowedTools`/`maxTurns`/`effort` frontmatter on `ajan-yonetici.md`, `examples/TASK_EXAMPLE.en.md`, `examples/REVIEW_EXAMPLE.md`, `examples/baton.example.json`; `baton incele` (`review`) read-only adversarial git-diff review CLI; live `--maks-token` (`--max-tokens`, also in `.baton.json`) budget enforcement + `token_butcesi` error category; and non-invasive per-round worktree checkpoints (`baton diff TAG --tur N`, `baton geri-al TAG --tur N`) using a temporary `GIT_INDEX_FILE`.

### Changed
- Translated `plugins/baton-relay/` Markdown instruction files (`agents/ajan-yonetici.md`, `skills/ajan/SKILL.md`, `commands/devret.md`, `commands/incele.md`) to concise English while keeping all Turkish + English trigger phrases and Turkish CLI default (`AJAN_DIL=tr`).
- Sped up the test suite with event-driven waits and adaptive polling; upgraded GitHub Actions workflow to `actions/checkout@v7`, `actions/setup-node@v7`, `pytest-xdist` (`-n auto`), and package import verification.

## 0.10.1
- Added `PRIVACY.md` and Anthropic directory listing URLs (`documentationUrl`, `supportUrl`, `privacyPolicyUrl`, `termsOfServiceUrl`) in `plugins/baton-relay/.claude-plugin/plugin.json`.

## 0.10.0
- Renamed plugin from `gemini-baton` to `baton-relay` (`Baton Relay by HSGunes`).
- Shifted prompts to goal/contract-focused delegation, generalized memory isolation (`AJAN_EK_KURAL` / `AJAN_EXTRA_RULES`), added `--disable-slash-commands`, `--json-schema` (`--serbest-cikti` / `--freeform`), and removed duplicate follow-up text from `GEMINI.md`.
