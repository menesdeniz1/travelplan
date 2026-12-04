# TravelPlan Yol Haritası v3

Aralık 2026 kod tabanı incelemesinin sonucu. `ROADMAP_V2.md` "tek kullanıcı, hesap ve barındırma yok" kapsamını anlatır; bu belge oradan "tam ürün"e giden yolu ve sıradaki işleri tanımlar.

## Bugünkü durum

| Katman | Durum |
|---|---|
| Rota motoru | Güçlü: bütçeli arama, kıl payı seçenekler, zengin tanılama. `route_engine` paketi: Faz 1'de ~3200 satırlık tek dosya davranış değişmeden alt modüllere bölündü (her biri ≤ 720 satır; harita `docs/ARCHITECTURE.md` §4). Tek motor: eski çok modlu yönlendirici ve planlayıcının eski yolu kaldırıldı; `/ara` ve klasik takibin çok modlu kısmı da rota motorunu (`TripPlanner.plan_trip`) kullanıyor (Faz 1). |
| Uçuş verisi | Tek kaynak Google Flights kazıması; günde 300 sayfa kotası, tek tarayıcı, yedek yok. |
| Kara yolu | RegioJet, FlixBus, Trenitalia, obilet belgesiz uçlar; ortak arayüz yok; statik tablo sabit ₺. |
| Takip ve Telegram | Çalışıyor; Faz 0'da uyarı kaybı senaryoları kapatıldı. |
| Sunucu | stdlib `http.server`, kimlik doğrulama yok, kazıma istek içinde senkron (1–3 dk). |
| Arayüz | `static/js/app.js` tek dosya ~3800 satır; mobil kırılım, URL'de durum ve arama iptali yok. |
| Test ve CI | 2337 test ~1 dakikada geçiyor; Node tabanlı tek frontend duman testi var. Tarayıcılı uçtan uca test, lint, tip denetimi, kapsam ölçümü yok. |

## Faz 0 — Stabilizasyon (tamamlandı)

Yapılanlar:
- Arayüz: tanımsız `formatObservedAt` eklendi (uçuş içeren her sonuç `ReferenceError` veriyordu).
- Sunucu: GET `/api/` için cross-site kontrolü; obilet sefer sağlayıcısı üretimde bağlandı; tarama hata verince 30 sn'de bir yeniden deneme düzeltildi; takip girdilerinde `NaN`/negatif sayı reddi.
- Uyarılar: fiyat bütçe üstüne çıkıp düşünce yeniden uyarı; Telegram başarısızsa sonraki taramada yeniden deneme (trip ve klasik yol); yeniden denemede tek web kaydı.
- Motor: fiyatı okunamayan uçuş 0 ₺ sayılmıyor, elenip uyarı veriliyor; Google sayfa süresi metriği doluyor.
- Yer adları: ~97 şehir/ülke adı; Girit, Sicilya, Sardunya, Korsika, Kanarya, Balear, Azorlar bölgeleri (`REGION_GROUPS`); tek ülkeli çok havalimanlı şehirler duraksız aramada 2 havalimanıyla aranıyor.
- Testler: golden testler gerçek `unrecorded_calls` sayacını okuyor; tur UI testi izlenen dosyayı ezmiyor.

Faz 0'dan kalan açıklar:
1. **Golden kasetler eksik.** `tests/golden/baseline.json` 490 kayıt eksiğini (ath_prg 110, ist_prg 57, prg_ist_via 294, lon_vie 29) taban olarak kabul ediyor. Kapatmak canlı yeniden kayıt gerektirir.
2. **Eşzamanlı tarama yarışı — kapatıldı.** Telegram bozukken çakışan taramalarda teslim edilmemiş fiyat artık "bildirildi" olarak geri yüklenmiyor, sonraki tarama Telegram'ı yeniden deniyor (`daemon_tracker.py` `_AlertClaim`; `tests/test_scan_race.py`).
3. ~~**Aktarmalı rotalarda bölge varışı.**~~ Kapatıldı: `next_day_queue` ertesi günkü ikinci uçuşu doğrudan kategoriyle aynı uçlarla (`endpoints`) arıyor; "Girit" için HER ve CHQ (`tests/test_next_day_region.py`).
4. **Uyarı tekilleştirme penceresi.** Yalnızca son 50 web kaydına bakıyor.
5. `include_multimodal: null` veya `""` artık `true` sayılıyor (`server_v2.py` `_flag_field`); istemci böyle göndermiyor ama sözleşme netleşmeli.
6. CI'da lint, kapsam ve tarayıcılı duman testi yok.

Düşük öncelikli bilinen sorunlar: statik tablolar sabit ₺; tam hizmet havayollarında bagaj "kesin 0 ₺" sayılıyor. (Eski motorun uçuş süresini saat dilimi farkını yok sayarak hesaplaması sorunu, motor Faz 1'de kaldırılınca kapandı; rota motoru süreleri UTC anlarından hesaplar.)

## Ürün olmanın önündeki yapısal engeller

- **Veri kaynağı.** Google kazıması kullanım koşullarına aykırı ve tek IP'den günde 300 sayfayla çok kullanıcıyı taşımaz.
- **Resmi seçenekler daraldı.** Amadeus Self-Service 17 Temmuz 2026'da kapandı; Kiwi Tequila 2024'ten beri yalnızca davetle. Travelpayouts Data API önbellekli fiyat veriyor ve affiliate'lere açık (canlı arama API'si 50 bin aylık kullanıcı istiyor). Duffel kullandıkça öde: rezervasyon başına ücret, 1500:1 arama/rezervasyon oranının üstü ücretli. Bu rakamlar ikincil kaynaklardan; karar öncesi sağlayıcının kendi sayfasından doğrulanmalı.
- **Mimari.** Hesap yok, takipler tek kullanıcıya ait, zamanlayıcı süreç içinde, arama senkron.
- **Şema.** `price_try` gibi alanlar ve Türkçe metinler motora gömülü; çok para birimi ve çok dil için API sözleşmesi değişmeli. Faz 1'de fiyat "tutar + para birimi" modeline ekleyici olarak taşındı (`travel_engine/money.py`): bacaklarda özgün para birimindeki `price`, toplamlarda TRY `true_total` vb. eski `*_try` alanlarının yanında; arayüz ve Telegram henüz eski alanları okuyor, `*_try` alanlarının kaldırılması sonraki bir sürüme kaldı (`docs/ARCHITECTURE.md` §6.1). Türkçe metinler sürüyor.

## Ürün yönü

Üç yol: (A) en iyi self-hosted açık kaynak araç, (B) barındırılan niş ürün, (C) motoru API olarak satmak. Karar: A'yı bitir, Faz 2 kapısından geçerse B'ye geç; C için erken.

Niş: Türkiye çıkışlı Avrupa gezgini. Tek girişli Schengen kuralı, ₺ bazlı gerçek toplam maliyet, obilet ve Balkan kara geçişleri bir arada.

## Fazlar

Süreler kaba tahmindir.

| Faz | Süre | İçerik | Kapı |
|---|---|---|---|
| 0 Stabilizasyon | bitti | Yukarıda | Arayüzde arama uçtan uca çalışıyor |
| 1 Tek motor | 2–3 hafta | Eski motoru (`multimodal_router`) ve legacy planlayıcıyı kaldır; dört ayrı yer adı tablosunu tek sözlükte birleştir; uçuş ve kara kaynakları için ortak sağlayıcı arayüzü; fiyatı "tutar + para birimi" yap; `route_engine.py`'yi modüllere böl | Golden set skoru düşmüyor |
| 2 Veri kaynağı | 2–3 hafta | Travelpayouts ile aday eleme, Duffel ile canlı doğrulama denemesi; kara yolu için GTFS ve kendi MOTIS kurulumu | Lisanslı kaynakla golden set ≥ %90 ise B'ye geç, değilse A'da kal |
| 3 Servis | 4–6 hafta | Web framework, Postgres, iş kuyruğu, kısmi sonuç akışı, hesap, kullanıcı başına takip, yeniden denemeli bildirim | 10 beta kullanıcı |
| 4 Arayüz | 4 hafta | Mobil öncelikli yeniden yazım, paylaşılabilir URL, TR/EN, çok para birimi | — |
| 5 Gelir | sürekli | Affiliate yönlendirme, ücretli sık tarama, rota sayfaları | — |

## Fikir havuzu

- **Nereye gidebilirim?** Bütçe ve tarih ver, haritada seçenekleri gör (Tur Keşfi'nin genellemesi).
- **Yolda bedava şehir.** "Bratislava'da 4,5 saat serbest" bilgisini filtreye ve öneriye çevir.
- **Schengen gün sayacı** ve tek giriş vize denetimi.
- **Doğal dille arama.** Telegram'a "28'inde Atina'dan Prag'a, öğlene kadar" yaz, bot `/gezi` parametrelerine çevirsin.
- **Fiyat anomalisi alarmı.** `observations.db` zaten veri biriktiriyor.
- **Çok parçalı tur planlayıcı** (PLN-15).
- Ayrı bilet riski için aktarma koruması ya da sigorta yönlendirmesi.
- Plan paylaşma linki ve takvim dışa aktarma.
- Tren ile uçak karbon karşılaştırması.

## Çalışma kuralları

- Canlı kazıma yapan hiçbir şeyi testte ya da CI'da çalıştırma; kayıtlı veriyle (`TRAVELPLAN_REPLAY_DIR=tests/golden/<senaryo>`) çalış.
- `.env` dosyasını okuma, commit etme.
- Bir özelliğin "bitti" sayılması için onu gerçekten çalıştıran bir test gerekir; raporda "karşılandı" yazması yetmez (Faz 0'daki `formatObservedAt` hatası böyle kaçmıştı).
- Her değişiklikten sonra: `python -m pytest -q -p no:cacheprovider`.
