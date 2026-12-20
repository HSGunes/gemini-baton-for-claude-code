---
name: ajan
description: Gemini alt ajanı (`baton`, eski adı `ajan`, `agy` CLI). Uygulama işini Gemini'ye devretmek, izlemek, düzeltmek ve doğrulamak için. Kullanıcı "geminiye ver", "neon'a ver", "hydrogen'e ver", "flash'a ver", "alt ajana ver", "delege et", "delegate to Gemini", "give this to Gemini", "hand off to a sub-agent", "use neon", "use hydrogen", "use Gemini for implementation" dediğinde veya büyük/tekrarlı uygulama işinde.
---

# ajan — Gemini alt ajanı

`baton` CLI'si `PATH`'te olmalı. `command -v baton` boşsa kendin kurmaya çalışma; kullanıcıya https://github.com/HSGunes/gemini-baton-for-claude-code#quick-start adresini göster ve dur. **Claude planlar, hedef/sözleşme yazar, doğrular; Gemini (`agy` `stream-json`) uygular veya inceler.**

Ana bağlamı korumak için `baton-relay:ajan-yonetici` (uygulama: `/baton-relay:devret <iş>`, salt okunur inceleme: `/baton-relay:incele <konu>`) kullan; aşağısı elle akış içindir. Ortam/MCP sağlığı için `baton doktor`.

## Modeller
- Varsayılan otomatik (kullanıcı istemedikçe `--model` verme); mevcut liste için `baton modeller`.
- Kullanıcı yeni/belirli model isterse `--model <aile|tam-kimlik>`; basit/mekanik işler için `--model neon-low` (veya `baton modeller` ile hesaptaki hafif seviye).
- Varsayılan model kotada veya geçersizse `baton modeller` ile başka bir aile seç.
- Büyük, çok parçalı işte kullanıcı isterse `--orkestra` kullan (varsayılan değildir).

## Akış
1. **Görev** (`GOREV_X.md`): "nasıl"ı değil **"ne"yi** yaz — amaç/neden, dış sözleşme (API/CLI/geriye dönük uyum), başlangıç dosyaları ve kapsam, kabul ölçütleri, varsa teşhis. İç tasarımı Gemini'ye bırak; `baton`'un zaten eklediği sabit kuralları ve JSON şablonunu tekrarlama.
   - **Sıkılık**: paralel görevler aynı dizindeyse veya cerrahi düzenlemedeyse dosya listesini kilitle; normal işlerde izinli dizin içi zorunlu yan değişiklikleri raporda gerekçelendirmesini iste; salt okunur inceleme/teşhiste peşin çözüm dayatma, soru ve kanıt beklentisi yaz. Ortak bağlam: `-g ORTAK.md -g GOREV_X.md` (ör. `examples/GOREV_ORNEK.md`).
2. **Başlat** (arka plan): `baton baslat ETIKET -g GOREV_X.md --yaz DIZIN1 --yaz DIZIN2 [--oku DIZIN] [--model ...]` (salt okunur inceleme için `--yaz` verme, yalnız `--oku DIZIN`; serbest Markdown rapor gerekiyorsa `--serbest-cikti`). Canlı MCP köprüsü (soru-cevap, ortak pano, mesaj kutusu) varsayılan açıktır (`--kopru-yok` / `--no-bridge` ile kapatılır).
   - `ETIKET`: `[A-Za-z0-9._-]`, 1–64 karakter; çalışıyorsa çıkış 3.
   - Çıkış 2 (izin eksik): eksik kuralı bildirip dur; `--izin-ekle` veya `--gecici-izin` asla otomatik kullanılmaz (yalnız kullanıcı açıkça onaylarsa dar dizinle; kalıcı `settings.json` değiştirmemek için `--gecici-izin` / `--session-perms` tercih edilebilir).
   - `--komut "python3 -m pytest"`: yalnız gerekirse dar önekle; yoksa sandbox açıktır (`baton` terminalin kapalı olduğunu Gemini'ye otomatik bildirir).
3. **Bekle**: Bash `run_in_background: true` ile `baton bekle ETIKET [ETIKET...]` (ön planda uzun bekleme yok). Çıkış 4 (`SORU`) gelirse `baton yanitla ETIKET --soru-id <ID> -m "<yanıt>"` ile yanıtlayıp tekrar bekle. Ortak pano/mesaj: `baton pano oku/yaz`, `baton mesaj oku/gonder`. Durum: `baton durum`.
4. **Denetle**: `baton rapor ETIKET` (yapısal: `--json`; salt okunur görevde gerekirse `--ham`) → diff oku → test/derlemeyi KENDİN çalıştır (rapor kanıt değil).
5. **Düzelt / kurtar**: `baton devam ETIKET -m "<kısa teşhis + hata özeti>. Kök nedeni düzelt; görev/test varsayımı çelişiyorsa acik_konular'da bildir."` + `baton bekle ETIKET` (arka planda), veya `baton dogrula ETIKET --test "<komut>" --tur 2` (`--tur N`: en fazla N düzeltme, N+1 test; varsayılan 3). Süreci kesilen (`kayip`) ancak `conversation_id` taşıyan görevler de `devam`/`dogrula` ile kaldığı yerden sürdürülebilir.
6. **İptal / temizlik**: `baton iptal ETIKET` (yalnız çalışan görevde, yoksa çıkış 1), `baton temizle --gun 7`.

## Kurallar ve token
- Kodu Gemini yazar (Claude kotasını korur); `ajan-yonetici` `sonnet`'te kalır (Opus yalnız kullanıcı isterse).
- `baton izle` kullanma; standart uygulama işinde tam `yanit.md` okuma, `baton rapor` kullan.
- Her `devam` tüm konuşmayı yeniden işler; `--tur` düşük tut, uzadıysa teşhisle yeni görev aç.
- Farklı dosyalara dokunan görevler paralel çalışabilir; aynı dosyaya dokunanlar paralel çalışmaz.
- Etkileşimli `agy` oturumuna dokunma; `--dangerously-skip-permissions` yasak (dar dizin/önek kullan).
- Test gevşetme (silinen assert, büyütülen eşik, skip) kontrolü yap.
