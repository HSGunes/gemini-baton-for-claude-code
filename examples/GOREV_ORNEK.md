# Görev: Kullanıcı Kimlik Doğrulama Modülü Refaktörü

## 1. Amaç ve Neden
`src/auth/service.py` içindeki token doğrulama mantığı eski şifreleme yöntemini kullanıyor ve süre aşımı denetimi yapmıyor. Doğrulamayı güvenli standartlara geçirip süre aşımı kontrolü eklemek istiyoruz.

## 2. Dış Sözleşme ve Değişmez Kısıtlar
- `validate_token(token_str: str) -> AuthPayload` imzası ve dönüş tipi korunur.
- Geçersiz tokenlar `InvalidTokenError`, süresi dolmuş tokenlar `TokenExpiredError` fırlatmalıdır.
- Üçüncü taraf bağımlılık eklenmez; yalnızca Python standart kütüphanesi kullanılır.

## 3. Başlangıç Dosyaları ve Kapsam
- **Önce oku:** `src/auth/interfaces.py`, `src/auth/service.py`, `tests/test_auth.py`
- **Beklenen değişiklikler:** `src/auth/service.py`, `tests/test_auth.py`
  - İç yardımcı yapıları ve tasarım kararlarını kodu okuyarak en temiz biçimde kur.
  - İzinli dizin içinde zorunlu bir çağırıcı/export güncellemesi gerekirse yapıp raporda gerekçesini belirt.

## 4. Kabul Ölçütleri ve Doğrulama
1. Mevcut tüm `tests/test_auth.py` senaryoları geçmeye devam eder.
2. Süre aşımı ve geçersiz token uç durumları için en az 2 yeni birim testi eklenir.
3. Doğrulama komutu: `python3 -m pytest tests/test_auth.py`
