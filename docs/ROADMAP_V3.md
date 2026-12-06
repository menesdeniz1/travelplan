# TravelPlan Yol Haritası v3

Aralık 2026 kod tabanı incelemesinin sonucu. `ROADMAP_V2.md` "tek kullanıcı, hesap ve barındırma yok" kapsamını anlatır; bu belge oradan "tam ürün"e giden yolu ve sıradaki işleri tanımlar.

## Bugünkü durum

| Katman | Durum |
|---|---|
| Rota motoru | Güçlü: bütçeli arama, kıl payı seçenekler, zengin tanılama. `route_engine` paketi: Faz 1'de ~3200 satırlık tek dosya davranış değişmeden alt modüllere bölündü (her biri ≤ 720 satır; harita `docs/ARCHITECTURE.md` §4). Tek motor: eski çok modlu yönlendirici ve planlayıcının eski yolu kaldırıldı; `/ara` ve klasik takibin çok modlu kısmı da rota motorunu (`TripPlanner.plan_trip`) kullanıyor (Faz 1). |
| Uçuş verisi | Tek kaynak Google Flights kazıması; günde 300 sayfa kotası, tek tarayıcı, yedek yok. Sayfalar arası 5–6 sn (`TRAVELPLAN_GOOGLE_MIN_INTERVAL`); 2 sn ile 4 Aralık 2026'da engel yendi. Kırılganlıklar aşağıda ("Google katmanı gözlemleri"). |
| Kara yolu | RegioJet, FlixBus, Trenitalia, obilet belgesiz uçlar; ortak arayüz var (`providers/base.py`, Faz 1): yeni kaynak `RailBusProvider(ground_sources=[...])` ile takılıyor; statik tablo sabit ₺. |
| Takip ve Telegram | Çalışıyor; Faz 0'da uyarı kaybı senaryoları kapatıldı. Gidiş-dönüş klasik takip de çok modlu kombinasyonları karşılaştırıyor; gönderim istisnasında talep bırakılıyor. |
| Sunucu | stdlib `http.server`, kimlik doğrulama yok, kazıma istek içinde senkron (1–3 dk). |
| Arayüz | `static/js/app.js` tek dosya ~3800 satır; mobil kırılım, URL'de durum ve arama iptali yok. |
| Test ve CI | ~2750 test ~1 dakikada geçiyor. CI her PR'da (yığın PR'lar dahil) çalışıyor: ruff lint (taban ve istisna yok), satır kapsamı kapısı (%88; ölçülen ~%90), headless Chromium'la tarayıcılı duman testi (`tests/test_browser_smoke.py`). Tip denetimi yok. |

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
4. ~~**Uyarı tekilleştirme penceresi.**~~ Kapatıldı: bekleyen anahtarlar `meta` tablosunda tutuluyor (`alert_dedupe:<key>`, 30 gün), 50 kayıtlık pencereden bağımsız. Bilinen sonuç: Telegram bozuk kaldığı sürece aynı anahtarın yeni fiyat düşüşleri ayrı web kaydı olarak yazılmıyor.
5. ~~`include_multimodal` sözleşmesi.~~ Kapatıldı: alan yoksa `true`; `true/false`, `"true"/"false"`, `"1"/"0"`, `1/0` kabul; diğer her değer (`null`, `""` dahil) 400. Diğer bayrak alanları (`cabin_bag`, `checked_bag`, `real_data_only`, `schengen_single_entry`) eski gevşek kuralda.
6. ~~CI'da lint, kapsam ve tarayıcılı duman testi yok.~~ Kapatıldı (`.github/workflows/tests.yml`, `ruff.toml`). Lint borcu tabanı da eritildi. Kalan: tip denetimi yok.

Düşük öncelikli bilinen sorunlar: statik tablolar sabit ₺; tam hizmet havayollarında bagaj "kesin 0 ₺" sayılıyor. (Eski motorun uçuş süresini saat dilimi farkını yok sayarak hesaplaması sorunu, motor Faz 1'de kaldırılınca kapandı; rota motoru süreleri UTC anlarından hesaplar.)

## Faz 1 — Tek motor (tamamlandı)

Yapılanlar:
- **Yer adları:** dağınık şehir adı tabloları `airports.CITY_NAMES` sözlüğünde birleşti; diğer modüller (geo_clusters, tur keşfi, Google `CITY_MAP`, RegioJet/FlixBus/Trenitalia/obilet) ondan türüyor. `REGION_GROUPS` ve `METRO_GROUPS` aynı.
- **Sağlayıcı arayüzü:** `providers/base.py` (`FlightProvider`, `GroundSource`, `GroundProvider`, `FareHintSource`, `RouteScheduleSource`); `RailBusProvider` kaynakları tek tablo ve döngüyle çağırıyor.
- **Tek motor:** `multimodal_router` ve legacy planlayıcı silindi; `/ara` ve klasik takibin çok modlu kısmı `TripPlanner.plan_trip` kullanıyor. Klasik çok modlu kontrol 6 uçuş araması ve en fazla 1 aktarmayla sınırlı (gidiş-dönüşte yön başına).
- **Para modeli:** `money.py`; `*_try` alanlarının yanında `{"amount", "currency"}` eşleri (bacakta kaynağın özgün para birimi). Eski alanlar ve değerleri aynı.
- **Motor bölündü:** `route_engine.py` → `route_engine/` paketi (11 dosya, en büyüğü ~720 satır); önce/sonra arama çıktısı birebir aynı.
- Kapı: golden isabetleri ve eksik sayıları taban ile aynı; `tests/golden/` değişmedi.

Faz 1'den kalan açıklar:
1. **FlixBus sorgu adları canlıda doğrulanmadı.** Birleştirmeyle bazı yazımlar İngilizce ada çevrilip gönderiliyor (Firenze → Florence, Torino → Turin, Warszawa → Warsaw, Cracow → Krakow, Vitoria → Vitoria-Gasteiz, Cluj → Cluj-Napoca …). FlixBus'ın bu adları tanıdığı canlı çağrıyla denenmeli.
2. ~~**Gidiş-dönüş takipte çok modlu fırsat.**~~ Kapatıldı: klasik ve kurallı gidiş-dönüş takipte yan yol fiyatı yalnız en az bir yönü yan yol olan ve tüm bilet fiyatları bilinen kombinasyonlardan geliyor; bu kombinasyon planlayıcıda ilk 10 / yön başına 30 kesmelerinden önce seçiliyor (`plan["roundtrip"]["cheapest_side_combo"]`). Eski kuralla yazılmış `side` uyarı kaydı bir kereliğine temizleniyor.
3. ~~**Ertesi gün kuyruğu sırası.**~~ Kapatıldı: sıralama (tarih, uç) bloğu başına uygulanıyor.
4. **Çok uçlu bölgeler.** Aynı gün aktarmada bölgenin ikinci varış ucu, sonraki kalkış uçları ve üçüncü havalimanı (Girit: JSH, `CITY_TAIL_ENDS`) artık aranıyor (aktarma kuyruğunun sonunda; küçük bütçede ertesi gün kuyruğundan önce bütçe harcar). **Açık kalan:** (a) kara + aktarma zincirinde yalnız ilk yan aday deneniyor (`plan_auto` `first_o` / `first_d`); düzeltmesi tek havalimanlı aramaların kuyruğunu ve golden senaryolarını değiştirdiği için kasetler yeniden kaydedildikten sonra yapılmalı; (b) ülke kalkış/varışında aktarma merkezi listesi boş (ülke yerinin merkezi yok); (c) aktarmasız arama ve ertesi gün kuyruğu üçüncü havalimanını aramıyor.
5. **Uyarı gönderimi istisna atarsa** talep artık bırakılıyor ve sonraki tarama yeniden deniyor. **Açık kalan:** iki ayrı süreç (sunucu + `daemon_tracker --loop`) aynı veritabanında son yazan kazanır; Faz 3'te (Postgres, iş kuyruğu) çözülür.
6. ~~**Ölü kod.**~~ Silindi; sağlık kaydı testleri `search` yolu üzerinden yeniden yazıldı.
7. **Para modeli yarım:** arayüz ve Telegram hâlâ `*_try` okuyor; `cost_breakdown` kalemlerinin Money eşi yok; obilet "başlayan" fiyatının özgün birimi saklanmıyor. `*_try` alanları Faz 4'te (API v2) kaldırılabilir.
8. `DaemonTracker`, `FlightProvider` sözleşmesinde olmayan `_build_google_url` çağırıyor. (`_country_of` ve Google aktarma şehri tablosu merkez tablolara bağlandı; merkez tabloların bilmediği adlar küçük yerel istisna listelerinde.)
9. **`TransitousProvider`** taban URL'si artık ayarlanabilir (`base_url` parametresi, `TRAVELPLAN_TRANSITOUS_URL`). Plan ucu `/api/v6/plan`'a geçirildi (5 Aralık 2026, canlı yanıtla doğrulandı): v1 `maxTransfers=1` ile yalnız aktarmasız yolculuk döndürüyordu, v6 tek aktarmalıları da veriyor; yanıt biçimi aynı. Geocode `/api/v1/geocode`'da kaldı (v6'da yok). ~~**Açık kalan:** arayüzde transitous.org/sources atıf bağlantısı yok.~~ Yapıldı (5 Aralık 2026): gösterilen sonuçlarda en az bir Transitous bacağı (`source: "transitous"`) varsa gezi sonuçlarının ve uçuş aramasındaki kara yolu bölümünün altında tek satırlık atıf ("Toplu taşıma verisi: Transitous ve katkı veren kaynaklar", https://transitous.org/sources, yeni sekmede) görünür; yoksa görünmez (`tests/test_browser_smoke.py`).

## Google katmanı gözlemleri (4 Aralık 2026, canlı)

İstanbul → Berlin gidiş-dönüş aramasında ölçüldü; tek ölçüm, kesin kanıt değil.
- **Hız:** 2 sn aralıkla 70 saniyede 10 sayfadan sonra Google `/sorry` ile engelledi (15 dk bekleme). 5–6 sn aralıkla aynı arama 33 sayfa açtı, engel yok.
- **Hata sayfası:** engelsiz aramada 33 sayfanın 7'si yeniden yüklemeden sonra da "Maalesef bir sorun oluştu" ile bitti; o aramalar sonuçsuz. Nedeni bilinmiyor (yumuşak kısıtlama olabilir). Yeniden yükleme artık `google_budget`'tan düşüyor ve `reloads` sayacında.
- **Sorgu biçimi:** uygulama doğal dil sorgusu gönderiyor (`?q=one-way flights from … to …`); Google aynı girdiyi bazen sonuç sayfasına (`/search?tfs=…`), bazen keşif sayfasına (`/travel/explore`) çözüyor. Keşif sayfası `empty_page` sayılıyor.
- **Otomasyon izi:** bağlam `Chrome/122` kullanıcı aracısı veriyor, tarayıcının kendi marka bilgisi `HeadlessChrome 151`, `navigator.webdriver` açık. Bunları gizlemek bot tespitini atlatmak olur; bilinçli olarak yapılmadı. Kalıcı çözüm Faz 2.
- **Engel uyarısı:** engel ya da bekleme süresindeki red artık sonuç uyarılarında açıkça yazıyor (önceden "Hiçbir uçuş bulunamadı").
- **Açık:** Google Haritalar aramaları uçuş aramalarıyla aynı anda çalışıyor; ayrıştırılmadı.

## Aralık 2026 inceleme turu (tamamlandı)

Faz 1 sonrası bağımsız inceleme ve düzeltmeleri (#24–#26):
- `/ara` ve `/gezi` motor uyarılarını gösteriyor; bütçe mesajı bir kez.
- `cheapest_side_combo` tüm çiftleri kurmadan aynı sonucu buluyor.
- Doğrudan kategoride kendine arama (`HER→HER`) yok.
- Çok modlu bildirim cümlesi seçeneğin türüne göre.
- `fx`: USD, GBP, CHF, SEK, NOK, DKK, RON eklendi (Faz 2 kaynakları için ön koşul).
- Klasik takip gerçek planlayıcı + motor + maliyet zinciriyle uçtan uca sınanıyor (`tests/test_classic_watch_e2e.py`).

İncelemeden kalan, sahibin kararı gereken davranışlar:
1. Kurallı gidiş-dönüş takipte en ucuz çift direkt + direkt ise toplam için uyarı gitmiyor (yalnız tek yön direkt uyarısı).
2. Küçük arama bütçelerinde bölge blokları yan havalimanı aramalarının önüne geçiyor (İstanbul → Girit, bütçe 20: `side_extra` 10 → 4).
3. `route_engine` paketinde yalnız dört ad (`MAX_COMPLETE_CHAINS`, `NEAR_MISS_CHAIN_CAP`, `MAX_DFS_STATES`, `_coord_for_place`) paket üzerinden yamalanabiliyor; başka bir sabiti yamalayan test sessizce etkisiz kalır.

## Sıradaki adımlar

Sıra önemlidir; her adım ayrı PR.

**Optimizasyon işleri** (Aralık 2026 denetimi; on iş paketi, çoğu anahtar ya da onay gerektirmez ve Faz 2 kapısından önce yapılır): [OPTIMIZASYON_YOL_HARITASI.md](OPTIMIZASYON_YOL_HARITASI.md). İlk dördü doğruluk düzeltmesidir: altın ölçüt, sessiz kota reddi, özdeş aramanın tekilleştirilmesi, "ATH" yanlış çözülmesi. **Durum (5 Aralık 2026):** O-1…O-7 ve O-10 bitti; O-9'un kodu bitti (varsayılan kapalı, açmak yeniden kayıt ister); O-8 canlı denemesi yapıldı (10 sayfa) ama sonuçsuz kaldı: Google o gün projenin başsız tarayıcısına uçuş sonucu vermedi, aynı adres normal tarayıcıda çalışıyor. 6 Aralık'taki canlı gezi aramasında 20 uçuş aramasının 15'i yine hata verdi, yan rota çıkmadı. Canlı Google araması ve yeniden kayıt bu durum sürdükçe güvenilir değil; Faz 2'nin lisanslı kaynakları öncelik kazandı.

1. **FlixBus adlarını canlıda dene** (Faz 1 açığı 1; 5 dakikalık elle kontrol, sahibi yapar).
2. **Golden kasetleri tamamla** (Faz 0 açığı 1): canlı yeniden kayıtla 490 eksik kaydı kapat. Faz 2 kapısı golden set üzerinden ölçüldüğü için önce bu gerekir. Canlı kazıma gerektirir; sahibin onayıyla.
3. ~~**CI'ı sıkılaştır.**~~ Yapıldı.
4. **Faz 2 hazırlığı (sahibin onayıyla):** Fiyat/limitler sağlayıcı alan adlarından doğrulandı (`docs/FAZ2_VERI_KAYNAKLARI.md`; bazı değerler sayfa özetinden, sahip elle teyit etmeli). Kalan: Travelpayouts token ve Duffel test anahtarı al; golden kapısının ölçüsünü netleştir (4 senaryoyla "≥ %90" fiilen "4/4" demek; senaryo sayısı artırılmalı ya da kapı "taban skorundan düşük değil + N senaryoda eşit/ucuz fiyat" gibi yeniden tanımlanmalı).
5. **Faz 2** (ayrıntılı plan, iş paketleri ve kapı önerisi: [FAZ2_YOL_HARITASI.md](FAZ2_YOL_HARITASI.md))**:** `FlightProvider` arayüzüne uyan `TravelpayoutsProvider` (önbellekli fiyatla aday eleme/takvim) ve `DuffelProvider` (yalnız seçili adayların canlı doğrulaması; rezervasyonsuz ayda ~1500 sorgu ≈ 75 motor araması, 10 istek/dk); kara yolu için `GroundSource` olarak kendi MOTIS kurulumu (Faz 1 açığı 9 önce). Her biri kasetle kaydedilip golden sette Google ile karşılaştırılır.
6. **Faz 2 kapısı:** lisanslı kaynakla golden kapısı geçilirse B'ye (barındırılan ürün) geç; değilse A'da (self-hosted) kal.
7. **Kasetler yenilendikten sonra:** Faz 1 açığı 4a (kara + aktarma zincirinde ek adaylar) ve 4b (ülke uçlarında aktarma merkezi).

## Ürün olmanın önündeki yapısal engeller

- **Veri kaynağı.** Google kazıması kullanım koşullarına aykırı ve tek IP'den günde 300 sayfayla çok kullanıcıyı taşımaz.
- **Resmi seçenekler daraldı.** Amadeus Self-Service 17 Temmuz 2026'da kapandı; Kiwi Tequila yeni ortaklıkları yalnızca davetle kabul ediyor (duyuru 2024'ten eski; kesin tarih doğrulanamadı); Travelpayouts üzerinden Kiwi API'si de 50 bin aylık aktif kullanıcı istiyor. Travelpayouts Data API kayıtlı ortaklara token ile açık (ücret anılmıyor; ücretsiz olduğu doğrulanamadı); fiyatlar Aviasales kullanıcılarının son 48 saatteki aramalarından önbellek (2–7 gün saklanıyor), `prices_for_dates` için 600 istek/dk. Canlı arama API'si doğrulanmış en az 50 bin aylık aktif kullanıcı istiyor, istisna yapılmıyor. Duffel kullandıkça öde: sipariş başına 3 $; arama/sipariş oranı 1500:1'in üstünde fazla arama başına 0,005 $ (sıfır sipariş 1 sayılır, yani rezervasyonsuz ayda 1500 ücretsiz sorgu); Duffel kullanımı bu orana sınırlayabilir. Canlı aramada varsayılan hız sınırı 10 istek/dk. Rakamlar Aralık 2026'da sağlayıcı alan adlarından (kısmen sayfa özetlerinden) alındı, ayrıntı `docs/FAZ2_VERI_KAYNAKLARI.md`.
- **Kara yolu lisansı.** Transitous yalnız açık kaynak ve ticari olmayan projelere açık; günde 720'den fazla `/plan` isteği için ekiple koordinasyon gerekir. Barındırılan ürün (B) için kendi MOTIS kurulumu şart.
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
| 1 Tek motor | bitti | Eski motoru (`multimodal_router`) ve legacy planlayıcıyı kaldır; dört ayrı yer adı tablosunu tek sözlükte birleştir; uçuş ve kara kaynakları için ortak sağlayıcı arayüzü; fiyatı "tutar + para birimi" yap; `route_engine.py`'yi modüllere böl | Golden set skoru düşmüyor |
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
