---
description: Bir uygulama veya inceleme işini Gemini alt ajanına devret (ajan); Claude doğrular
argument-hint: <amaç, ilgili yollar/kapsam, kabul ölçütleri veya doğrulama komutu>
---

Şu işi `baton-relay:ajan-yonetici` alt ajanına devret:

$ARGUMENTS

Alt ajanı çağırmadan önce gerekiyorsa kod tabanına kısaca bak ve ona net bir hedef brifi ver: amaç ve neden, dış sözleşme/kısıtlar, ilgili dosyalar/dizinler, kabul ölçütleri ve doğrulama komutu (uygulama yerine salt okunur inceleme/teşhisse `/baton-relay:incele` kullan veya bunu açıkça belirt). İç tasarımı satır satır dikte etme; Gemini'ye kodu okuyup temiz çözümü kuracak alan bırak. Ortak kararlar varsa `baton pano yaz` ile paylaş; canlı soru-cevap köprüsü varsayılan açıktır (`--kopru-yok` ile kapatılır). Alt ajan döndüğünde sonucunu kullanıcıya özetle; "BAŞARILI" diyorsa doğrulama çıktısını veya kanıtları göster, "İZİN GEREKLİ" diyorsa eksik izin kuralını kullanıcıya sor.
