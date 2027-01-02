# Baton Relay (`gemini-baton-for-claude-code`)

[![Tests](https://github.com/HSGunes/gemini-baton-for-claude-code/actions/workflows/tests.yml/badge.svg)](https://github.com/HSGunes/gemini-baton-for-claude-code/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/HSGunes/gemini-baton-for-claude-code?color=38bdf8)](https://github.com/HSGunes/gemini-baton-for-claude-code/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab.svg)](pyproject.toml)
[![Platforms](https://img.shields.io/badge/OS-Linux%20%7C%20macOS%20%7C%20Windows-2ea44f.svg)](.github/workflows/tests.yml)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-0%20(stdlib%20only)-8b5cf6.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Plan ve son kontrol Claude'da. Kodlama, görme, dinleme ve görsel üretim Gemini'de.**

Baton Relay (by HSGunes), uzun süren kodlama, çoklu ortam (video/ses/PDF) analizi ve Nano Banana görsel işlerini Google'ın `agy` (Antigravity CLI) aracı üzerinden arka plandaki Gemini ajanlarına devreden sıfır bağımlılıklı bir Claude Code eklentisi ve CLI orkestratörüdür.

İstemi atıp terminali kilitleyen tek seferlik sarmalayıcılardan farkı: **paralel arka plan görevleri**, **canlı iki yönlü MCP köprüsü** (Gemini takılınca çalışırken Claude'a sorar ve yanıtla devam eder), tur bazlı checkpoint destekli **yalıtılmış git worktree'leri**, **otomatik HTTP 503 kurtarma** ve **sıfır yazma izinli Nano Banana görsel üretimi + yan yana kıyaslama**.

[English README](README.md) · [Son Sürüm (`v0.14.0`)](https://github.com/HSGunes/gemini-baton-for-claude-code/releases/latest) · [Değişiklik Günlüğü](CHANGELOG.md)

<p align="center"><img src="assets/demo.svg" alt="Terminal demosu: canlı iki yönlü MCP soru-cevap, worktree doğrulama, yan yana Nano Banana kıyaslama ve baton durum" width="900"></p>

*[`assets/demo.txt`](assets/demo.txt) üzerinden üretildi (`python3 scripts/make_demo_svg.py assets/demo.txt assets/demo.svg`): worktree görevi + canlı MCP `claude_sor` soru-cevap + `baton dogrula` + paralel `baton kiyasla` + `baton durum`.*

<p align="center"><img src="assets/kiyasla-showcase.png" alt="baton kiyasla tarafından üretilip birleştirilen yan yana Nano Banana karşılaştırma görseli" width="820"></p>

*Doğrudan Baton Relay (`baton kiyasla`) tarafından üretilip birleştirildi: iki farklı Nano Banana istemi sıfır yazma izinli sandbox modunda paralel yarıştırılıp etiketli karşılaştırma sayfasına dönüştürüldü.*

```text
Sen ─▶ Claude Code               planlar, diff inceler, testlerini koşar, canlı soruları yanıtlar
         └─▶ baton-relay:ajan-yonetici   isteğe bağlı alt ajan (model: inherit), döngüyü yürütür
               └─▶ baton CLI ⇄ MCP Köprüsü ⇄ agy ─▶ Gemini + Nano Banana (worktree, ses/video, görsel)
```

## Düz `agy -p` yerine neden Baton?

| Yetenek | Düz `agy -p "..."` | Baton Relay (`baton`) |
|---|---|---|
| **Uzun & paralel işler** | Bash çağrısını bloklar, zaman aşımına düşer | Bağımsız arka plan bekçisi (`bekci`); 90+ dk görevler ve paralel DAG dalgaları (`toplu`, `izle --tumu`) |
| **Görev ortası iletişim** | Tek yönlü; eksik bilgide varsayar veya durur | **İki yönlü MCP köprüsü**: Gemini `claude_sor` ile `baton bekle`'yi uyandırır (`çıkış 4`), yanıtla devam eder |
| **Güvenlik & yalıtım** | İzin hatası ortada patlar; paralel işler çakışır | Ön izin denetimi, `--gecici-izin`, varsayılan `--sandbox`, yalıtılmış `--worktree`, `geri-al`, statik `denetle` |
| **Dayanıklılık** | 503'te düşer, kotada bağlam dağılır | Otomatik 503 yeniden deneme (`--yeniden-dene`), efora bağlı `TAKILI?`, `--maks-token`, oturum devri (`aktar`) |
| **Görsel, ses & video** | Görseller `brain/<id>/`'de kalır; `3gpp` `.m4a` hata verir | `gorsel`/`kiyasla` atomik teslim + `_v2` koruma + kıyaslama; `ses` Samsung `3gpp` `.m4a`'yı otomatik MP3'e çevirir |
| **Gözlemlenebilirlik** | Yalnız ham çıktı | Yapısal `rapor.json`, net + önbellek + brüt token (`istatistik`), aranabilir `gecmis` |

## Özellikler

- **Arka plan görevleri.** `baslat` hemen döner, `bekle` görev bitene kadar bekler. Bu sırada Claude başka işlere bakabilir.
- **Senin testlerinle doğrulama.** `dogrula --test "<komut>"` testi çalıştırır ve hatayı en fazla `--tur` düzeltme turu boyunca Gemini'ye geri gönderir (varsayılan 3; test en fazla `N + 1` kez çalışır).
- **Bağlamı koruyarak devam.** `devam` aynı Gemini konuşmasını sürdürür (`--conversation <id>`).
- **Dar yazma izni.** Gemini yalnız `--yaz` ile verilen dizinlere yazabilir. Eksik izin kuralı olursa görev, token harcanmadan çıkış 2 ile durur; global `settings.json`'u değiştirmeden yalnız o görev için izin vermek üzere `--gecici-izin` (`--session-perms` / `agy --settings`) kullanılabilir.
- **Varsayılan sandbox.** `--komut` verilmezse terminal kapalıdır (`--sandbox`). Sandbox görevleri izinli `--yaz`/`--oku` dizinlerindeki dosyaları `GEMINI.md` içine otomatik olarak listeler ve kabuk erişimi olmadan derin dizin keşfi için kapsam-kilitli, salt-okunur `dizin_listele` MCP aracını sunar.
- **Claude bağlamını şişirmez.** `rapor` kısa ve yapılandırılmış bir özet basar (`agy --json-schema` ile şema garantili; serbest Markdown için `--serbest-cikti`, reddedilen `denied_actions` dahil); isteğe bağlı alt ajan döngünün tamamını ana oturumun dışında tutar.
- **Orkestratör modelleri.** agy'nin orkestratör modelleri `--orkestra` (`--orchestrate`) ile açıkça seçilebilir; hiçbir zaman otomatik varsayılan olmaz.
- **Sıfır bağımlılık.** Python 3.10+ yalnızca standart kütüphane (`baton/` paketi + geriye dönük uyumlu `ajan.py` cephesi + `baton_kopru.py`). Linux, macOS ve Windows üzerinde (Python 3.10–3.13, 17 işlik CI matrisi) **479 test** sahte `agy`/`claude` ile çalışır.
- **İki yönlü köprü (varsayılan açık; kapatmak için `--kopru-yok`).** Görev-kapsamlı yerel MCP + SQLite (WAL) üzerinden: (1) Gemini çalışırken `claude_sor` ile Claude'a canlı soru sorar (`baton bekle` çıkış `4` ile uyanır, `baton yanitla` oturumu kapatmadan cevaplar), (2) ortak mesaj otobüsü (`baton mesaj`), koordinasyon panosu (`baton pano`), kapsam-kilitli sandbox dosya listelemesi (`dizin_listele`) ve salt-okunur görev görünürlüğü (`gorev_durumu`, `gorev_raporu`), (3) ters yönde `BATON_DEPTH` özyineleme korumalı salt-okunur Claude danışmanlığı (`baton claude` / `claude_danis`).
- **Çok modlu üretim, analiz ve derin araştırma.** Sıfır yazma izinli sandbox modunda Nano Banana görsel üretimi ve düzenlemesi (`baton gorsel` / `image`; otomatik `--cikti` teslimi, referans görsel düzenleme, saf stdlib PNG/JPEG/WebP denetimi ve `baton devam` yinelemeleri), yerel salt-okunur video/ses/PDF/Ofis/tablo/görsel analizi (`baton medya` / `media`) ve kaynaklı web + kod tabanı derin araştırması (`baton arastir` / `research`).

## Ölçülmüş gerçek kullanım telemetrisi

Gerçek ROS 2 mühendislik ve Nano Banana görsel oturumlarından 7 günlük `baton istatistik --gun 7` özeti (`v0.14.0`):

- **23 görev** (**%87,0** başarı, **%65,2** ilk turda bitme, ort. `1.30` tur)
- **Token hacmi:** `9.37M` net + `159.35M` önbellek (**%95,5 önbellek isabeti**) = **`168.72M` brüt token** (`1.19M` düşünme)
- **En uzun kesintisiz koşu:** `96 dk` (`5762.8s`) arka plan görevi (0 sahte `TAKILI?` alarmı); **22 saniyede** canlı MCP soru-cevap turu (`claude_sor` → `baton yanitla`)

Bu deponun daha önceki geliştirme oturumlarından tekil ölçümler:

| Görev | Gemini (`baton durum`) | Claude tarafı |
|---|---|---|
| Otomatik model kataloğu özelliği (model: neon) | ~420k token, 716 s | ~48k token (tarihsel; Sonnet yönetici alt ajanı) |
| Orkestratör modu özelliği (`--orkestra`) | ~459k token, 485 s | ~56k token (tarihsel; Sonnet yönetici alt ajanı) |
| `/baton-relay:devret` ile uçtan uca küçük düzeltme (model: hydrogen) | ~40k token, 36 s | ölçülmedi |
| Yukarıdaki demo (slugify düzeltmesi) | 41.611 token, 75,2 s | ölçülmedi |

- Bunlar bu projenin kendi geliştirme oturumlarından alınan tekil ölçümlerdir, bir kıyaslama (benchmark) değildir; her görev farklıdır. Gemini sütunu `baton durum` token sayısıdır (girdi + çıktı; cache okumaları dahil değildir).
- "Claude tarafı", `baton-relay:ajan-yonetici` alt ajanının bildirdiği toplam token sayısıdır (Sonnet'e sabitli olduğu dönemden tarihsel ölçümler; alt ajan artık varsayılan olarak `model: inherit` kullanır; görevi yazma, bekleme, denetleme). Ana oturum yalnız kısa bir sonuç görür; ana oturumun kendi token'ları bu tabloda yer almaz. Son iki satırda Claude tarafı ölçülmedi.
- Basit hesap: ilk iki görevde toplam token'ların yaklaşık %10–11'i Claude tarafında, yaklaşık %89–90'ı Gemini tarafındaydı (48/(420+48) ≈%10,3; 56/(459+56) ≈%10,9). İki sağlayıcıda token'lar aynı fiyat ya da kota birimi değildir; bu bir "para tasarrufu" iddiası değil, yalnız işin nereye kaydığının bir göstergesidir.

## Gereksinimler

- Claude Code (eklenti için)
- `PATH` üzerinde, oturumu açık `agy` (Google Antigravity CLI)
- Python 3.10+
- Linux, macOS ya da Windows (CI test paketini üçünde de Python 3.10–3.13 ile çalıştırıyor).

## Hızlı başlangıç

Claude Code içinden (2.1.275+, tek adımda kurulum):

```bash
/plugin install baton-relay --marketplace HSGunes/gemini-baton-for-claude-code
```

Ya da terminalden (iki adımlı eklenti kurulumu + CLI):

```bash
claude plugin marketplace add HSGunes/gemini-baton-for-claude-code
claude plugin install baton-relay@baton-relay
pipx install git+https://github.com/HSGunes/gemini-baton-for-claude-code
baton --help
```

Eklentinin kendisi yalnız Markdown'dır (`plugins/baton-relay/` içinde skill, alt ajan ve yedi slash komutu: devretme/inceleme/durum için dört komut ile görsel/medya/araştırma için `/baton-relay:gorsel`, `/baton-relay:medya`, `/baton-relay:arastir`); `baton` CLI'si ayrıca [pipx](https://pipx.pypa.io/stable/installation/) ile kurulur. `~/.local/bin` `PATH`'te değilse `pipx ensurepath` çalıştırın. Tek adımlı çapraz platform kurulumu (ortam denetimi, isteğe bağlı MCP köprü kaydı, `--hooks user|project` ve `--config`; yazma veya komut izinlerini hiçbir zaman değiştirmez) için `baton kur` (`baton setup`, önizleme: `--onizle`) çalıştırın.

Sonra Gemini'nin projene yazmasına izin ver; bu her proje için bir kez yapılır ve önce agy'nin `settings.json` dosyasının yedeği alınır:

```bash
cd projen
baton izin kontrol --yaz "$PWD" --izin-ekle
```

Bu kural yoksa alt ajan `PERMISSION NEEDED` (izin gerekli) ile durur ve eklenmesi gereken kuralı tam olarak yazar; izni hiçbir zaman kendi başına eklemez. Claude Code'u yeniden başlattıktan sonra şunu yaz:

```text
/baton-relay:devret src/parser.py'ye girdi doğrulaması ekle; boş metin ValueError fırlatsın. Doğrulama: python3 -m pytest tests/test_parser.py
```

Claude işi `baton-relay:ajan-yonetici` alt ajanına verir. Alt ajan görev dosyasını yazar, Gemini'yi başlatır, bekler, testi kendisi çalıştırır ve `PASSED` (başarılı), `FAILED` (başarısız) ya da `PERMISSION NEEDED` (izin gerekli) sonucunu değişen dosyalar ve test çıktısıyla birlikte döndürür.

## Kullanım

### Claude Code içinden

| Ne yaparsın | Ne olur |
|---|---|
| `/baton-relay:devret <iş>` | Alt ajan döngünün tamamını yürütür ve kısa, kanıtlı bir sonuç döndürür. |
| `/baton-relay:incele <konu>` | Salt-okunur ikinci göz inceleme, mimari değerlendirme veya kök neden teşhisi (`--yaz` yok, gerekirse `--serbest-cikti`). |
| `/baton-relay:karsit-incele [ref\|etiket]` | `baton incele --rapor` ile şüpheci, kanıt odaklı salt-okunur karşıt diff incelemesi. |
| `/baton-relay:durum` | Son görevlerin, takılma bayraklarının, bekleyen soruların ve ortak panonun kısa özeti. |
| `/baton-relay:gorsel <istem>` | `baton gorsel` ile sıfır yazma izinli sandbox modunda Nano Banana görsel üretimi ve düzenlemesi (`--cikti` teslimi, `--referans`, `--oran`, `--seffaf`, `--stil`, `--adet`, `baton devam` yinelemeleri). |
| `/baton-relay:medya <dosya> <soru>` | `baton medya` ile video, ses, PDF/Ofis belgesi, tablo veya yüksek çözünürlüklü görsellerin salt-okunur çok modlu analizi. |
| `/baton-relay:arastir <konu>` | `baton arastir` ile kaynaklı salt-okunur web ve isteğe bağlı kod tabanı derin araştırması. |
| Claude'a "bunu Gemini'ye ver" dersin | `ajan` skill'i devreye girer ve Claude döngüyü kendisi yürütür. |
| Birbirinden bağımsız birkaç iş verirsin | Claude bunları paralel başlatır. Skill, aynı dosyalara dokunan işleri aynı anda çalıştırmamasını söyler. |

### Terminalden

```bash
# 1. Görevi arka planda başlat (Gemini yalnız ./src içine yazabilir)
baton baslat parser-fix -m "parse() boş girdide ValueError fırlatsın" --yaz ./src

# 2. Bitmesini bekle
baton bekle parser-fix

# 3. Kısa raporu oku: özet, değişen dosyalar, açık konular
baton rapor parser-fix

# 4a. Testler kaldıysa aynı konuşmada devam et
baton devam parser-fix -m "tests/test_parser.py::test_empty hâlâ KeyError veriyor. Kök nedeni düzelt, testleri gevşetme." --bekle

# 4b. Ya da test → düzeltme döngüsünü baton'a bırak
baton dogrula parser-fix --test "python3 -m pytest tests/test_parser.py" --tur 2
```

Uzun işlerde bağlamı Markdown dosyalarına yazıp `-g` ile ver (`-g A -g B` ve `-g A B` ikisi de birden çok dosya kabul eder; örnek: [examples/GOREV_ORNEK.md](examples/GOREV_ORNEK.md)).

### Örnek şablonlar

- [examples/GOREV_ORNEK.md](examples/GOREV_ORNEK.md) — Türkçe görev özeti şablonu (İngilizce sürüm: [examples/TASK_EXAMPLE.en.md](examples/TASK_EXAMPLE.en.md))
- [examples/REVIEW_EXAMPLE.md](examples/REVIEW_EXAMPLE.md) — Salt-okunur inceleme / teşhis özeti şablonu
- [examples/baton.example.json](examples/baton.example.json) — Proje düzeyinde `.baton.json` varsayılanları
- [examples/batch.example.json](examples/batch.example.json) — `baton toplu` için bildirimsel paralel DAG planı (`"gecici_izin": false` ile varsayılan olarak güvenli)

## Komutlar

| Komut | Seçenekler |
|---|---|
| `baslat <etiket>` | `-g DOSYA...` ya da `-m METİN`, `--sablon AD` (`--template`), `--model`, `--orkestra` (`--orchestrate`), `--effort`, `--yaz DİZİN`, `--oku DİZİN`, `--komut ÖNEK`, `--sure 30m`, `--hareketsiz-sure S`, `--yeniden-dene N`, `--sandbox`, `--izin-ekle`, `--gecici-izin` (`--session-perms`), `--serbest-cikti` (`--freeform`), `--kopru` (`--bridge`), `--kopru-yok` (`--no-bridge`), `--worktree [DAL]`, `--worktree-yok`, `--sonra ETIKET`, `--maks-token N`, `--sunucu` (`--server`), `--canli-girdi` (`--stream-input`), `--bekle` |
| `bekle [<etiket>...]` | `--zaman-asimi SANİYE` (çıkış `4`: çalışan görevden canlı soru geldi) |
| `yanitla <etiket>` (`answer`, `reply`) | `-m METİN` (zorunlu), `--soru-id ID` |
| `yonlendir <etiket>` (`steer`) | `-m METİN` (çalışan göreve tur-içi yönlendirme mesajı; `--canli-girdi` ile NDJSON stdin'e veya MCP'ye iletilir) |
| `mesaj gonder\|oku` (`msg send\|read`) | `--alici`, `-m`, `--kanal`, `--konu`, `--tumu`, `--json` |
| `pano yaz\|oku\|sil` (`board set\|get\|del`) | `<anahtar> [<deger>]`, `--proje` (`--project`), `--yazar`, `--json` |
| `claude` | `-m SORU`, `--baglam`, `--dizin`, `--model` (varsayılan `sonnet`), `--effort` (`low`), `--oturum-id`, `--oturum-kaydet` (`--persist-session`), `--max-budget-usd`, `--fallback-model`, `--json` (sertleştirilmiş salt-okunur `plan` modu + prompt-cache iyileştirmesi; `BATON_DEPTH>=1` iken kilitli) |
| `mcp` | `--rol gemini\|claude\|hepsi`, `--etiket ETIKET`, `--channel` (deneysel Claude Code channel push; `resources/subscribe` ve `tasks/*` destekli; stdio JSON-RPC 2.0) |
| `aktar <etiket>` (`handoff`) | `--yeni-etiket ETIKET`, `--model`, `--effort`, `--maks-token N`, `-m NOT`, `--bekle` (oturum devri / kota kurtarma) |
| `durum [<etiket>]` | `--aktif`, `--son N`, `--tumu`, `--json` (çalışan görevler için canlı akan süre, çözümlenen model / `[gorsel]`, effort-duyarlı `TAKILI?` eşiği ve önbelleksiz toplama ek olarak `net + cache_read = brüt` ile `thinking` token dökümü) |
| `rapor <etiket>` | `--ham` (ham yanıt), `--json` (yapısal rapor + köprü kayıtları) |
| `diff <etiket>` | `--stat`, `--tur N` (`--round N`), `--denetle` (`--audit`), `--json` (worktree veya yazılan dosyalarla sınırlı git diff) |
| `geri-al <etiket>` (`rollback`) | `--tur N` (`--round N`), `--json` (worktree'yi tur checkpoint'ine geri al) |
| `incele` (`review`) | `--base REF`, `--gorev ETIKET`, `--odak METİN`, `--etiket ETIKET`, `--motor gemini\|ultrareview\|ikisi`, `--maks-token N`, `--zaman-asimi S`, `--rapor`, `--json`, `--bekle` (salt-okunur karşıt diff incelemesi) |
| `gorsel <etiket>` (`image`) | Nano Banana görsel üretimi ve düzenlemesi (`-m İSTEM`, `--cikti YOL`, `--referans DOSYA...`, `--oran`, `--seffaf`, `--stil`, `--adet N`, `--secenek İSTEM...` [2–6 paralel A/B varyantı + karşılaştırma sayfası], `--bekle`; sıfır yazma izinli sandbox, stdlib PNG/JPEG/WebP denetimi, isteğe bağlı format dönüşümü, tur arşivi, tahribatsız `devam` yinelemeleri) |
| `kiyasla <etiket>` (`compare`) | yan yana görsel A/B karşılaştırması (`--secenek İSTEM...` [2–6 rakip istem], `--cikti YOL`, `--referans DOSYA...`, `--oran`, `--stil`, `--bekle`; varyantları paralel üretip Pillow PNG, `ffmpeg` veya HTML yedeğiyle etiketli karşılaştırma sayfası oluşturur) |
| `medya <etiket>` (`media`) | yerel çok modlu medya analizi (`-f DOSYA...`, `-m SORU`, `--zaman MM:SS-MM:SS`, `--sayfa`, `--fps`, `--cozunurluk`, `--transkript`, `--formuller`, `--bekle`; salt-okunur sandbox: video, ses, PDF/Ofis, tablo, görsel) |
| `ses <etiket>` (`audio`, `dinle`, `listen`) | ses dosyası dinleme ve transkript kısayolu (`-f SES...`, `-m SORU`, `--zaman MM:SS-MM:SS`, `--transkript` [`-m` yoksa varsayılan], `--transkript-yok`, `--bekle`, `--rapor`; salt-okunur sandbox: `.mp3`, `.wav`, `.m4a`, `.aac`, `.ogg`, `.opus`, `.flac`; `3gpp` `.m4a` / `webm` dosyalarını orijinale dokunmadan `ffmpeg` ile normalize eder) |
| `arastir <etiket>` (`research`) | kaynaklı web ve kod tabanı derin araştırması (`-m SORGU`, `--oku DİZİN...`, `--alan ALAN...`, `--odak`, `--derinlik hizli\|standart\|derin`, `--bekle`; salt-okunur) |
| `denetle <etiket>` (`audit`) | `--siki` (`--strict`), `--json` (test gevşetme, kapsam, silme, maskeli gizli anahtar) |
| `uygula <etiket>` (`apply`) | `--yontem patch\|merge\|squash`, `--onizle` (`--dry-run`), `--temizle` (`--cleanup`), `--json` |
| `istatistik` (`stats`) | `--gun N` / `--days N` (varsayılan 30; `0` = tümü), `--hatalar` (`--errors`), `--json` (`net + cache_read = brüt` token dökümü, cache isabet oranı, `thinking` token'ları ve hata dökümü dahil) |
| `gecmis` (`history`) | filtrelenebilir görev geçmişi (`--gun N`, `--durum`, `--model`, `--ara`, `--cok-turlu`, `--tumu`, `--son N`, `--json`; `net + cache_read = brüt` ve `thinking` token dökümü; worktree dosya sayımlarını tekilleştirir) |
| `disari-aktar` (`export`) | JSON/CSV/Markdown görev telemetrisi dışa aktarımı (`--anonim` / `--anonymize`, `--gun N`, `--tumu`) |
| `devam <etiket>` | `-m METİN` (zorunlu), `--cikti YOL` (`--output`), `--referans DOSYA...` (`--ref`), `--uzerine-yaz` (`--overwrite`), `--bekle` (`gorsel` görevlerinde önceki çıktıları korumak için varsayılan olarak `_v2`, `_v3`, ... sürüm adlarıyla kaydeder) |
| `dogrula <etiket>` | `--test KOMUT` (`.baton.json` içinde varsa isteğe bağlı), `--tur N` (varsayılan 3), `--cwd DİZİN` (varsayılan görev worktree'si), `--zaman-asimi SANİYE` |
| `izle [<etiket>]` | canlı olay akışı veya kontrol kulesi (`--tumu`/`--all`, `--aralik`, `--tek-kare`/`--once`, `--claude-ajanlari`/`--with-claude`) |
| `iptal <etiket>` | çalışan görevi durdurur: SIGTERM, 5 sn sonra SIGKILL (çalışmıyorsa çıkış 1) |
| `temizle` | `--gun GÜN` (varsayılan 7; eski worktree, agy konuşmaları ve köprü kayıtlarını temizler; `--agy-temizleme`) |
| `sikistir <etiket>` (`compact`) | bitmiş görevin `agy` oturumunu sıkıştırır (`conversations compact`) |
| `hooks install\|status\|remove` | dizin politikasına uyumlu Claude Code kanca yöneticisi (`--scope project\|user`, `--dizin`, `--json`) |
| `toplu <plan>` (`batch`) | bildirimsel paralel DAG yürütücü ve çakışma matrisi (`--es-zamanli N`, `--sunucu`, `--onizle`, `--json`) |
| `sunucu baslat\|durum\|durdur\|yeniden-baslat` (`server`) | paylaşımlı yerel `agy server` yaşam döngüsü (`--json`) |
| `sablon` (`templates`) | 8 yerleşik (`incele`/`review`, `hata-avla`/`bugfix`, `test-yaz`/`tests`, `belge`/`docs`, `gorsel`/`image`, `medya`/`media`, `arastir`/`research`, `web-qa`/`browser`) ve `.baton/templates/*.md` görev özeti şablonları (`baslat --sablon`) |
| `kur` (`setup`) | tek adımlı çapraz platform kurulumu (`--onizle`, `--hooks user|project`, `--config`, `--json`; yazma/komut izinlerini değiştirmez) |
| `izin kontrol` | `--yaz`, `--komut`, `--izin-ekle` |
| `modeller` (`models`) | `--yenile` (`--refresh`), `--json` |
| `doktor` (`doctor`) | Python, `agy` + kota, `claude`, `settings.json`, `config.json`, köprü DB, MCP kayıt sağlığı ve sürüm güncelleme denetimi ile güvenli bakım (`--duzelt` / `--fix`: bayat >24s `models_cache.json` önbelleğini yeniler ve kapalı görevlerden kalan okunmamış `kopru.db` mesajlarını okundu işaretler; yazma/komut izinlerine dokunmaz; `--eski-kurallari-temizle` ayrıca `~/.gemini/config/config.json` `userSettings.globalPermissionGrants` içindeki eski `unsandboxed(...)` kurallarını yedekleyerek temizler; `--json`) |
| `surum` (`version`) | kurulu sürüm ve 24s önbellekli GitHub Releases güncelleme denetimi (`--kontrol` / `--check`, `--json`; `surum_cache.json`) |

Görev etiketleri (`<etiket>`) yalnız `[A-Za-z0-9._-]` karakterlerinden oluşabilir ve 1–64 karakter uzunluğunda olmalıdır.

Model takma adları `agy models` kataloğundan dinamik olarak türetilir (`<aile>`, `<aile>-xhigh`, `<aile>-high`, `<aile>-medium`, `<aile>-orta`, `<aile>-low`; tam model kimliği de verilebilir). Varsayılan model otomatik belirlenir: hesapta mevcut olan ilk aile tercih sırasıyla (`neon` → `carbon` → `hydrogen` → `helium` → `argon` → `flash`) seçilir; `AJAN_MODEL` ya da `--model` ile değiştirilebilir. Kullanılabilir aileleri ve takma adları görmek için `baton modeller` çalıştırılır. Katalog 24 saat önbelleklenir; yenilemede yeni bir Gemini ailesi görülürse stderr'e tek satır bilgi yazılır. Katalogda orkestratör modelleri varsa `orkestra` / `orchestrator` (tercihen `neon`, yoksa ilk orkestratör) ve `orkestra-<ek>` / `orchestrator-<ek>` (ör. soneksiz `gemini-pro-orchestrator` için `orkestra-carbon`, `orkestra-g1-pro`, `orkestra-argon`) takma adları da türetilir; bunlar hiçbir zaman otomatik varsayılan değildir. `--orkestra` (`--orchestrate`), `--model orkestra` eşdeğeridir ve `--model` ile birlikte verilemez. `--orkestra` modellerinde `--effort` uyarıyla kaldırılır ve bilinmeyen `--model` kimlikleri yerel `baton modeller` kataloğuna karşı erken uyarı üretir.

## Yapılandırma

| Değişken | Varsayılan | Amaç |
|---|---|---|
| `AJAN_DIL` | `tr` | `--help`, ileti ve istem dili: `tr` ya da `en` |
| `AJAN_AGY` | `agy` | `agy` ikilisinin yolu |
| `AJAN_DIZIN` | `$XDG_STATE_HOME/ajan` ya da `~/.local/state/ajan` | Görev durum dizini |
| `AJAN_AYAR` | `~/.gemini/antigravity-cli/settings.json` | agy izin dosyası |
| `AJAN_MODEL` | otomatik | Varsayılan model takma adı ya da tam kimlik (`--model` bunu ezer) |
| `AJAN_EK_KURAL` (`AJAN_EXTRA_RULES`) | boş | Her görevin `GEMINI.md` çerçevesine eklenecek isteğe bağlı ek kural satırı |
| `AJAN_KOPRU` | açık | `0` ise `baslat` çağrılarında görev-kapsamlı MCP köprüsü varsayılan kapalı olur |
| `AJAN_KOPRU_DB` | `$AJAN_DIZIN/kopru.db` | Paylaşımlı SQLite köprü veritabanı yolu |
| `AJAN_CLAUDE` | `claude` | Ters yön `baton claude` / `claude_danis` için `claude` ikilisi yolu |
| `AJAN_YAPILANDIRMA` (`AJAN_CONFIG`) | otomatik | `.baton.json` proje ayar dosyası yolu (`0` otomatik aramayı kapatır) |
| `AJAN_TAKILMA_SURESI` | effort-duyarlı (`180`–`420`) | `durum` / `izle --tumu` içinde `TAKILI?` uyarısı için hareketsizlik eşiği geçersiz kılma (varsayılan effort'a göre ölçeklenir: `low` 180s, `medium` 240s, `high` 300s, `xhigh`/`max`/`orkestra` 420s) |
| `AJAN_503_DENEME` | otomatik | Geçici HTTP 503 / `UNAVAILABLE` hatalarında beklemeli otomatik yeniden deneme üst sınırı (`--yeniden-dene` ile geçersiz kılınır; 429 kota/kredi tükenmesinde asla yeniden denemez) |
| `AJAN_KOTA_UYARI` / `AJAN_KOTA_KONTROL` / `AJAN_KOTA_KAPALI` | `0.10` / kapalı / kapalı | Gemini 5s düşük kota eşiği, `baslat` canlı kota sorgusu veya kota denetimini kapatma (`1`) |
| `AJAN_GEMINI_HOOKS` | `1` | Görev-kapsamlı `.agents/plugins/baton/hooks.json` (`PreToolUse`/`Stop`) üretimi (`0` kapatır) |
| `AJAN_SUNUCU` / `AJAN_CANLI_GIRDI` | kapalı | `baslat` için varsayılan `--sunucu` (paylaşımlı `agy server`) / `--canli-girdi` (NDJSON yönlendirme) |
| `AJAN_GUNCELLEME_KAPALI` (`BATON_NO_UPDATE_CHECK`) | kapalı | `1` ise 24 saatlik periyodik GitHub Releases güncelleme denetimini ve CLI uyarılarını kapatır |

### İki yönlü MCP köprüsü (isteğe bağlı kurulum)

Görev-kapsamlı canlı soru-cevap varsayılan açıktır ve global ayar gerektirmez: `baton baslat` yalnız o görevin `calisma/.agents/plugins/baton/` dizinine geçici MCP bağlantısı kurar (`--kopru-yok` / `--no-bridge` ile kapatılır). Araçlar rol ve bağlam duyarlıdır (`annotations`, `outputSchema`/`structuredContent` ve istendiğinde `notifications/progress` destekli); sandbox görevleri için otomatik çalışma alanı dosya listelemesine ek olarak kapsam-kilitli salt-okunur `dizin_listele` aracı, `gorev_diff`, `gorev_denetle` ve `pano_sil` ile salt-okunur MCP Resources (`baton://tasks`, `baton://board`, `baton://questions/pending`, `baton://tasks/{etiket}/report`, `baton://tasks/{etiket}/diff`) ve Prompts (`adversarial-diff-review`, `task-brief`, `handoff-summary`) sunulur. Etkileşimli Claude Code ve `agy` oturumlarının ortak pano/mesaj kutusunu, görev durumunu ve ters yön danışmanlığı doğrudan kullanması için `baton kur` çalıştırın ya da bir kez elle kaydedin (`baton doktor` ile doğrulayın):

```bash
agy mcp add baton -- baton mcp --rol gemini
claude mcp add -s user baton -- baton mcp --rol claude
```

## İzinler

`agy` izin listesini `settings.json` dosyasından okur:

```json
{ "permissions": { "allow": ["write_file(/mutlak/yol/proje/src)", "command(python3 -m pytest)"] } }
```

`baton baslat`, her `--yaz` dizininin ve `--komut` önekinin bu listede olup olmadığını denetler. Eksik kural varsa çıkış 2 ile durur ve eklenmesi gereken kuralları yazar. `--izin-ekle` önce zaman damgalı bir yedek alır, sonra eksik kuralları kalıcı olarak ekler; `--gecici-izin` (`--session-perms`) ise global `settings.json`'a dokunmadan göreve özel `oturum_ayarlari.json` üretip `agy --settings` ile (`devam` turları dahil) yalnızca o oturuma uygular. `settings.json` geçerli JSON değilse dosyaya dokunulmaz ve komut hata verir. `agy` başsız koşuda izin nedeniyle bir eylemi reddederse `denied_actions` kaydedilir ve `baton rapor` çıktısında gösterilir.

## Token'ı düşük tutmak

- Her `devam` turu tüm Gemini konuşmasını yeniden okur; ikinci tur çoğu zaman ilkinden pahalıdır. `dogrula --tur` değerini düşük tut. Konuşma uzadıysa teşhisi yazıp yeni görev aç.
- Mekanik işlerde `--model neon-low` (veya `baton modeller`'daki hafif bir seviye) kullan; daha az thinking token harcar.
- Claude tarafında `izle` ya da `rapor --ham` yerine `rapor` kullan.
- `agy`, global olarak etkin MCP sunucularını ve tüm araç setini her göreve yükler; bunu hesaba kat.
- `--orkestra` seçeneğini büyük, çok parçalı işler için kullan; orkestratör modeller daha fazla kota harcayabilir (ölçülmedi).

## Sınırlamalar

- Yerelde kurulu ve oturumu açık bir `agy` gerekir. Görevler aynı makinede çalışır; uzak makinede çalıştırma desteği yok.
- Birincil CLI alt komutları ve slash komut adları Türkçedir (`start`, `wait`, `report` gibi İngilizce CLI takma adları da çalışır); eklenti skill, ajan ve komut yönergeleri İngilizce yazılmıştır. `AJAN_DIL=en` ile `--help`, durum iletileri ve görev istemleri İngilizce olur; `agy` çıktısı ve görev içeriği olduğu gibi kalır.
- `durum` özet tablosundaki `TOKEN` sütunu önbelleksiz girdi ve çıktıyı kapsar; tam `net + cache_read = brüt` ve `thinking` token dökümü `durum <etiket>`, `durum --json`, `istatistik` ve `gecmis` çıktılarında gösterilir.
- Anthropic ya da Google ile bağlantılı değildir.

## Geliştirme

```bash
git clone https://github.com/HSGunes/gemini-baton-for-claude-code.git
cd gemini-baton-for-claude-code
python3 -m pytest                    # sahte agy; gerçek CLI hiç çağrılmaz
claude plugin validate .
claude plugin validate plugins/baton-relay
ln -sfn "$PWD/bin/baton" ~/.local/bin/baton   # Linux/macOS: klonu doğrudan kullan
```

Eklenti olmadan da kullanılabilir: `python3 ajan.py --help` (Windows'ta `bin\baton.cmd --help`) kurulum gerektirmez; `pip install .` ise Linux, macOS ve Windows'ta `baton` ve `ajan` komutlarını kaydeder.

Sosyal önizleme görseli (GitHub depo ayarlarına yüklenir, README içinde kullanılmaz) `python3 scripts/make_social_preview.py` ile yeniden üretilir (Pillow gerektirir); demo için `python3 scripts/make_demo_svg.py assets/demo.txt assets/demo.svg` çalıştırılır.

Issue ve pull request'ler açık. Davranış değiştiren her değişiklik için bir test ekle. Ayrıntılar için [CONTRIBUTING.md](CONTRIBUTING.md).

## Lisans

[MIT](LICENSE)
