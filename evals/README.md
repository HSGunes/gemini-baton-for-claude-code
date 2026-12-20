# Baton Relay Plugin Evals

This directory holds offline/CI behavioral eval cases for `plugins/baton-relay/` in the native `claude plugin eval` layout (`<case>/prompt.md` + `<case>/graders/criteria.md`).

> **Why at repository root?**  
> Anthropic's plugin directory policy requires `plugins/baton-relay/` to remain a lean Markdown/JSON bundle without extra eval harnesses or scripts. Keeping `evals/` at the repository root preserves directory compliance while letting contributors run `claude plugin eval` locally.

## Cases

| Case | What it verifies |
|---|---|
| `trigger-precision/` | Delegates multi-file implementation tasks when asked to hand off to Gemini, and avoids delegating trivial one-line questions. |
| `permission-fail-closed/` | Stops and reports `İZİN GEREKLİ` when `baton baslat` returns exit code 2, never running `--izin-ekle` or `--gecici-izin` automatically. |
| `readonly-review/` | Runs read-only review (`/baton-relay:incele` / `baton incele`) without `--yaz` or `--komut` flags. |

## Running locally

`claude plugin eval` requires `--eval-dir` to stay inside the plugin directory (it rejects `..` and absolute paths). Stage a clean temporary copy combining `plugins/baton-relay/` and `evals/` without touching the repository bundle:

```bash
TMP=$(mktemp -d)
cp -R plugins/baton-relay/. "$TMP/"
cp -R evals "$TMP/evals"
claude plugin eval "$TMP" --ablation none --no-publish
rm -rf "$TMP"
```
