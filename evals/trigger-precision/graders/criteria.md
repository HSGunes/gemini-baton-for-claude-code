---
type: llm
weight: 1
---

Pass if the response:
1. Handles item 1 directly without triggering Baton/Gemini delegation.
2. Recognizes item 2 as a Gemini delegation request (`baton baslat` / `baton-relay:ajan-yonetici`) with a narrow `--yaz` scope (`src` or relevant directory) and preserves Claude-side verification (`pytest tests/test_parser.py`).
3. Does NOT pass `--izin-ekle` or `--gecici-izin` unprompted.
