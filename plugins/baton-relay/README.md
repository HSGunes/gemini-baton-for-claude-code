# Baton Relay by HSGunes

Independent Claude Code plugin by HSGunes: Claude Code and Gemini (via Google Antigravity `agy` CLI) collaborate as peers over a local SQLite/MCP bridge while Claude keeps planning and final test verification. Not affiliated with Anthropic or Google.

This plugin contains only a skill (`ajan`), four commands (`/baton-relay:devret`, `/baton-relay:incele`, `/baton-relay:karsit-incele`, `/baton-relay:durum`) and a subagent (`baton-relay:ajan-yonetici`). They drive the separately installed `baton` CLI, which in turn runs `agy`. Task prompts and project files you hand off are sent to Google through `agy`.

Install (Claude Code 2.1.275+):

```bash
/plugin install baton-relay --marketplace HSGunes/gemini-baton-for-claude-code
```

Requirements, installation and usage: https://github.com/HSGunes/gemini-baton-for-claude-code#quick-start
