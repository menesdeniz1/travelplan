# Faz 2 veri kaynakları: doğrulama notu

Erişim tarihi: tüm kaynaklar için **2026-12-04**. Bu belge `docs/ROADMAP_V3.md` "Sıradaki adımlar" 4. maddesinin (Faz 2 hazırlığı) araştırma çıktısıdır. Kod değişikliği yok, API çağrısı yapılmadı, hesap açılmadı.

## Kaynak etiketleri (önce okuyun)

Bu oturumda sağlayıcı sitelerine doğrudan erişilemedi: `support.travelpayouts.com`, `www.travelpayouts.com`, `duffel.com`, `transitous.org`, `developers.amadeus.com`, `tequila.kiwi.com` sayfa okuyucuda DNS hatası verdi (oturumun ağ izin listesinde yoklar). Bu yüzden üç ayrı etiket kullanılıyor:

| Etiket | Anlamı | Güven |
|---|---|---|
| **B** | Birincil, doğrudan okundu: sağlayıcının kendi git deposu (`github.com/motis-project/motis` @ `e19a5cf`, 2026-11-18; `github.com/public-transport/transitous` @ `e08978e`, 2026-12-04; Transitous web sitesinin kaynağı `website/content/api.html` dahil). | Yüksek |
| **B-ö** | Birincil alan adı, ama sayfa okunamadı; değer, yalnız o alan adıyla sınırlanmış web aramasının sayfa özetinden geliyor. URL birincil, metin aracı bir özetten. | Orta: karar öncesi sayfa elle açılıp teyit edilmeli |
| **İ** | İkincil kaynak (yol haritasındaki mevcut cümleler dahil). | Düşük |

Bulunamayan ya da çelişkili değerler "doğrulanamadı" olarak yazıldı; tahmin yok.

## Özet

1. **Amadeus Self-Service** 17 Temmuz 2026'da kapandı: doğrulandı (B-ö). Kurumsal (Enterprise) portal sürüyor.
2. **Travelpayouts canlı arama** için 50 bin aylık aktif kullanıcı şartı doğrulandı (B-ö); istisna yok, doğrulanmış güncel MAU isteniyor. Data API kayıtlı ortaklara token ile açık; ücret anılmıyor, ama ücretsiz olduğu açıkça yazılı görülmedi (doğrulanamadı, açık soru 2); veri son **48 saatte** Aviasales kullanıcılarının aramalarından önbellek, saklama 2–7 gün; `prices_for_dates` için **600 istek/dk** (B-ö).
3. **Duffel:** sipariş başına **3 $**, arama/sipariş oranı **1500:1** üstünde fazla arama başına **0,005 $** (B-ö). Sıfır sipariş 1 sayılıyor: rezervasyon yapmayan TravelPlan ayda 1500 ücretsiz sorgu (~75 motor araması) alır; Duffel kullanımı orana sınırlayabilir ve 24 saatte düzeltilmezse sözleşmeyi feshedebilir (B-ö). Canlı aramada varsayılan hız sınırı **10 istek / 60 sn** (B-ö) → motorun ~20 uçuş sorgusu tek aramada ≥ 2 dakika sürer.
4. **Kiwi Tequila:** "yalnız davetle" doğru, fakat "2024'ten beri" kısmı desteklenmiyor: Kiwi'nin duyurusu daha eski görünüyor (B-ö, tarih sayfadan okunamadı). Travelpayouts üzerinden Kiwi API'si de 50 bin MAU istiyor (B-ö).
5. **Transitous** yalnız açık kaynak **ve ticari olmayan** projelere açık; 24 saatte 720'den fazla `/plan` isteği koordinasyon gerektiriyor; sonuç: barındırılan ürün (B) Transitous'u kullanamaz, kendi MOTIS'ini çalıştırmak zorunda (B).
6. **MOTIS** MIT lisanslı; Transitous ile aynı API. TravelPlan'ın taban URL'si artık ayarlanabilir (`TransitousProvider(base_url=...)` ya da `TRAVELPLAN_TRANSITOUS_URL`); açık kalan: eski `/api/v1/plan` kullanılıyor (güncel: `/api/v6/plan`; `maxTransfers` anlamı v3'te değişti) (B).
7. **Öneri:** Faz 2'de Travelpayouts Data API'yi aday eleme/takvim kaynağı olarak hemen dene; Duffel'ı yalnız seçili adayları doğrulamak için, aylık 1500 sorgu bütçesiyle dene; kara yolunda Transitous'u yalnız A (self-hosted) için tut, B için bölgesel MOTIS kur. Golden kapısının 4 senaryolu ölçeği "%90"ı fiilen "4/4" yapıyor; kapı tanımı netleşmeli.

### Yol haritası düzeltmeleri (eski → yeni; lead uygulayacak)

1. "Ürün olmanın önündeki yapısal engeller", 2. madde:
   - **Eski:** "Kiwi Tequila 2024'ten beri yalnızca davetle."
   - **Yeni:** "Kiwi Tequila yeni ortaklıkları yalnızca davetle kabul ediyor (duyuru 2024'ten eski; kesin tarih doğrulanamadı); Travelpayouts üzerinden Kiwi API'si de 50 bin aylık aktif kullanıcı istiyor."
2. Aynı madde:
   - **Eski:** "Travelpayouts Data API önbellekli fiyat veriyor ve affiliate'lere açık (canlı arama API'si 50 bin aylık kullanıcı istiyor)."
   - **Yeni:** "Travelpayouts Data API kayıtlı ortaklara token ile açık (ücret anılmıyor; ücretsiz olduğu doğrulanamadı); fiyatlar Aviasales kullanıcılarının son 48 saatteki aramalarından önbellek (2–7 gün saklanıyor), `prices_for_dates` için 600 istek/dk. Canlı arama API'si doğrulanmış en az 50 bin aylık aktif kullanıcı istiyor, istisna yapılmıyor."
3. Aynı madde:
   - **Eski:** "Duffel kullandıkça öde: rezervasyon başına ücret, 1500:1 arama/rezervasyon oranının üstü ücretli. Bu rakamlar ikincil kaynaklardan; karar öncesi sağlayıcının kendi sayfasından doğrulanmalı."
   - **Yeni:** "Duffel kullandıkça öde: sipariş başına 3 $; arama/sipariş oranı 1500:1'in üstünde fazla arama başına 0,005 $ (sıfır sipariş 1 sayılır, yani rezervasyonsuz ayda 1500 ücretsiz sorgu); Duffel kullanımı bu orana sınırlayabilir. Canlı aramada varsayılan hız sınırı 10 istek/dk. Rakamlar Aralık 2026'da sağlayıcı alan adlarından (kısmen sayfa özetlerinden; elle teyit edilmeli) alındı, ayrıntı `docs/FAZ2_VERI_KAYNAKLARI.md`."
4. Aynı bölüme yeni madde:
   - **Yeni:** "**Kara yolu lisansı.** Transitous yalnız açık kaynak ve ticari olmayan projelere açık; günde 720'den fazla `/plan` isteği için ekiple koordinasyon gerekir. Barındırılan ürün (B) için kendi MOTIS kurulumu şart."
5. "Sıradaki adımlar" 4. madde:
   - **Eski:** "**Faz 2 hazırlığı (sahibin onayıyla):** Travelpayouts ve Duffel fiyat/limitlerini sağlayıcının kendi sayfasından doğrula; API anahtarlarını al."
   - **Yeni:** "**Faz 2 hazırlığı (sahibin onayıyla):** Fiyat/limitler sağlayıcı alan adlarından doğrulandı (`docs/FAZ2_VERI_KAYNAKLARI.md`; bazı değerler sayfa özetinden, sahip elle teyit etmeli). Kalan: Travelpayouts token ve Duffel test anahtarı al; golden kapısının ölçüsünü netleştir."

## Sağlayıcı başına doğrulama tabloları

Sütun "YH": yol haritasındaki cümleyle uyuşuyor mu (✓ uyuşuyor, ✗ çelişiyor, + yol haritasında yok, ? doğrulanamadı).

### 1. Travelpayouts (Aviasales Data API ve Flight Search API)

| İddia | Değer | Kaynak | Etiket | YH |
|---|---|---|---|---|
| Data API erişimi | "Access is allowed without restrictions, but you must have a token. It is available after signing up for the Travelpayouts platform." Eski SSS ayrıca Aviasales programına bağlanmayı ve ortaklık sözleşmesine uymayı şart koşuyor. | https://support.travelpayouts.com/hc/en-us/articles/203956083-Requirements-for-Aviasales-data-API-access ; https://support.travelpayouts.com/hc/en-us/articles/204529267-FAQ-about-Aviasales-API | B-ö | ✓ ("affiliate'lere açık") |
| Data API ücreti | Ücret anılmıyor; token ile kullanım. Açık bir fiyat sayfası bulunamadı. | aynı | B-ö | + (ücretsiz olduğu açıkça yazılı görülmedi: doğrulanamadı) |
| Hız sınırı | 14 Haziran 2024'ten beri dakika başına; `/v3/prices_for_dates` ve `/v3/grouped_prices` 600/dk; diğer veri uçları 300–600/dk; aşımda HTTP 429, `X-Rate-Limit-Remaining` / `X-Rate-Limit-Reset` başlıkları. Data API sayfasında bir yöntem için çelişkili "10 istek/sn" ibaresi var. | https://support.travelpayouts.com/hc/en-us/articles/4402565416594-API-rate-limits | B-ö | + |
| Uçlar | `/aviasales/v3/prices_for_dates` (belirli tarih/ay için en ucuz biletler; `/v1/city-directions`, `/v1/prices/cheap`, `/v1/prices/direct`, `/v2/prices/latest` yerine önerilen), `/aviasales/v3/grouped_prices` (`/v1/prices/calendar` ve `/v1/prices/monthly` yerine; aynı sayfada bir yerde "14 Mart 2022'den beri kullanımdan kalktı" diye de geçiyor: **çelişkili**). Eski `/v1/prices/calendar` ay içindeki her gün için en ucuz fiyat. GraphQL erişimi de var (60/dk). | https://support.travelpayouts.com/hc/en-us/articles/203956163-Aviasales-Data-API ; https://support.travelpayouts.com/hc/en-us/articles/4417975783314-Aviasales-GraphQL-for-access-to-Flights-Data-API | B-ö | + |
| İstek parametreleri | `origin`, `destination`, `departure_at` (ay `YYYY-MM` ya da tarih), `return_at` (tek yönde verilmez), `one_way`, `direct`, `currency` (varsayılan **RUB**), `token`. | Data API sayfası | B-ö | + |
| Yanıt alanları | Belgelenmiş olanlar (v3 "fiyat eğilimleri" bölümü): `price`, `transfers` (aktarma sayısı), `airline` (IATA), `flight_number`, `departure_at`, `return_at`, `expires_at`. `prices_for_dates` için tam şema, süre (`duration`) ve bağlantı (`link`) alanı **doğrulanamadı**. | Data API sayfası | B-ö | ? |
| Para birimi | İstekte `currency` parametresi; varsayılan RUB. TRY desteği **doğrulanamadı**. | Data API sayfası | B-ö | + |
| Tazelik | `prices_for_dates` ve `grouped_prices`: "found by Aviasales users in the last 48 hours". Genel: "The range of storing is from 2 to 7 days depending on the type of query." | Data API sayfası | B-ö | + |
| Kullanım koşulları | Eski SSS: her arama kullanıcı tarafından başlatılmalı; sonuçlar kullanıcıya tam gösterilmeli, her seçeneğin yanında "Book" düğmesi; sonuçların sitede 24 saat önbelleklenmesi öneriliyor. Rezervasyon bağlantısı Aviasales arama URL'si + ortak (deeplink) sarmalayıcıyla kuruluyor. Bu kuralların Data API'ye mi yalnız Search API'ye mi uygulandığı sayfadan net okunamadı. | FAQ; https://support.travelpayouts.com/hc/en-us/articles/5711895629714-Aviasales-affiliate-links | B-ö | + |
| Canlı arama (Flight Search API) şartı | En az **50 000 MAU**, "only based on current, confirmed MAU"; lansman öncesi projeler sayılmaz; "we do not make exceptions"; ekran görüntüsü ve site URL'si isteniyor. Daha düşük MAU'ya Data API öneriliyor. | https://support.travelpayouts.com/hc/en-us/articles/210995808-How-to-get-access-to-the-Aviasales-Search-API | B-ö | ✓ |
| Canlı arama hız sınırı | 1 Kasım 2025'ten itibaren yeni sürüm; varsayılan 100 istek/saat/kullanıcı IP'si. Yanıttaki tüm bağlantıları otomatik toplamak yasak. | https://support.travelpayouts.com/hc/en-us/articles/30565016140434-Aviasales-Flight-Search-API-real-time-and-multi-city-search | B-ö | + |

### 2. Duffel

| İddia | Değer | Kaynak | Etiket | YH |
|---|---|---|---|---|
| Sipariş ücreti | 3,00 $ / sipariş. (Duffel'ın eski blog yazısında 1 $, bir karşılaştırma sayfasında 4 AU$ geçiyor: fiyat sayfası esas alınmalı.) | https://duffel.com/pricing | B-ö | ✓ (rakam yol haritasında yok) |
| Arama ücreti | Arama/sipariş oranı ≤ 1500:1 ise ücretsiz; üstündeki her arama 0,005 $, aylık faturalanır. Örnek: 10 sipariş → 15 000 ücretsiz arama; 25 000 arama → 50 $. | https://duffel.com/pricing ; https://help.duffel.com/hc/en-gb/articles/4412912264466-What-is-Excess-Search | B-ö | ✓ |
| Oran ayrıntısı | Oran Flights ve Stays için ayrı hesaplanır; **sıfır sipariş 1 sayılır**; Duffel kullanımı orana sınırlayabilir, bildirimden sonra 24 saatte aramalar azaltılmazsa feshedebilir. | https://duffel.com/services-agreement | B-ö | + |
| Ödeme ücretleri | Duffel Payments için ayrı ücret var; tutar okunamadı. | https://help.duffel.com/hc/en-gb/articles/4408072905362-How-does-Duffel-Payments-pricing-work | B-ö | ? |
| Test modu | Test anahtarlarıyla yapılan isteklerde `live_mode: false`; test havayolu "Duffel Airways" (IATA `ZZ`). | https://duffel.com/docs/api/overview/test-mode ; https://duffel.com/docs/api/overview/test-mode/duffel-airways | B-ö | + |
| Offer Request isteği | `POST /air/offer_requests`; gövde `slices` (tek yön = 1 dilim; her dilimde kalkış, varış, tarih), `passengers`, isteğe bağlı `cabin_class` (`first`/`business`/`premium_economy`/`economy`); `supplier_timeout` varsayılan 20 sn; `max_connections` filtresi (0 ya da 1 öneriliyor). Toplu (batch) ve kısmi (partial) offer request çeşitleri var. Dilim içi tam alan adları (`origin`, `destination`, `departure_date`) sayfadan okunamadı: **doğrulanamadı**. | https://duffel.com/docs/api/offer-requests/create-offer-request ; https://duffel.com/docs/guides/following-search-best-practices | B-ö | + |
| Offer yanıtı | Offer Request nesnesi `slices`, `passengers` (her yolcuya `id`), `live_mode` ve teklifler; teklifte `total_amount` (metin, ör. "470.00") ve `total_currency` (ör. "GBP"), sahip havayolu. Segment saatleri, bagaj ve koşul alanlarının tam adları okunamadı. Arama fiyatı rezervasyonda garanti değil. | https://duffel.com/docs/guides/choosing-your-search-response-format ; https://duffel.com/docs/guides/getting-an-accurate-price-before-booking | B-ö | + |
| Hız sınırı | Canlı ortamda arama için varsayılan **10 istek / 60 sn**; genel sayfada örnek `ratelimit-limit: 60`, dönem 60 sn ve "haber vermeden değişebilir"; uçlara göre farklı; aşımda 429 ve `ratelimit-reset`. | https://help.duffel.com/hc/en-gb/articles/10229200096786-What-is-the-API-rate-limit ; https://duffel.com/docs/api/overview/response-handling/rate-limiting | B-ö | + |
| easyJet | Doğrudan bağlantı; 2021 duyurusu. | https://duffel.com/blog/easyjet-live-on-duffel ; https://duffel.com/flights/airlines | B-ö | + |
| Ryanair | Nisan 2026 "Duffel Cars" duyurusunda Duffel Flights ile erişilen havayolları arasında sayılıyor (toplam 500+ havayolu). Hangi kanal ve kısıtla, okunamadı. | https://duffel.com/blog/introducing-duffel-cars | B-ö | + |
| Pegasus | Travelport üzerinden. | https://duffel.com/flights/airlines/pegasus | B-ö | + |
| SunExpress | Travelport üzerinden; NDC sertifikalı listesinde. | https://duffel.com/flights/airlines/sunexpress ; https://duffel.com/ndc/airlines-and-ndc | B-ö | + |
| Turkish Airlines | Ayrı sayfası var; NDC listesinde. | https://duffel.com/flights/airlines/turkish-airlines | B-ö | + |
| AJet | Duffel'da ayrı sayfa bulunamadı: **doğrulanamadı** (THY kodu altında satılıp satılmadığı bilinmiyor). | — | — | ? |
| Wizz Air | Hiçbir Duffel sayfasında bulunamadı: **doğrulanamadı**. | — | — | ? |
| Havayolu erişimi | Çoğu havayolu kayıtta otomatik açılıyor, bazıları ayrı erişim talebi istiyor. | https://help.duffel.com/hc/en-gb/articles/360019644440-Which-airlines-can-I-book-with ; https://help.duffel.com/hc/en-gb/articles/4402097037586-Requesting-access-to-new-airlines | B-ö | + |
| "Yalnız arama/fiyat gösterme" kısıtı | Açık bir metaarama yasağı bulunamadı; ama Services Agreement platformu "search, book and manage" için tanımlıyor ve oran/fesih maddesi rezervasyonsuz kullanımı fiilen sınırlıyor. | https://duffel.com/services-agreement | B-ö | + (açık madde doğrulanamadı) |

### 3. Amadeus Self-Service ve Kiwi Tequila

| İddia | Değer | Kaynak | Etiket | YH |
|---|---|---|---|---|
| Amadeus Self-Service kapandı | "The self-service portal has been decommissioned on July 17th, this website is for Amadeus Enterprise API Portal only"; basın bülteninde "decommissioned in July 2026", Enterprise portal ve API'ler sürüyor. | https://developers.amadeus.com/faqApi?category=Self-Service+vs+Enterprise | B-ö | ✓ |
| Tequila davetle | "any new partnerships on the Tequila platform will be on an invitation only basis"; herkese açık API ve white-label erişimi kaldırıldı. Sayfanın arama dizinindeki yaşı ~1665 gün (≈ 2022 ortası) görünüyor; sayfadaki tarih okunamadı. | https://partners.kiwi.com/our-solutions/tequila/ | B-ö | ✗ ("2024'ten beri" desteklenmiyor) |
| Tequila çelişkili sinyal | Tequila belge sayfası ortakları affiliates@kiwi.com'a yönlendiriyor; bir ortak sayfasında hâlâ "Register now" düğmesi var (tarihsiz). | https://tequila.kiwi.com/portal/docs/tequila_api ; https://docs.kiwi.com/search-api/ | B-ö | ? |
| Kiwi via Travelpayouts | Kiwi.com API'si de 50 000 MAU istiyor: "We don't provide access to Projects with fewer MAU." | https://support.travelpayouts.com/hc/en-us/articles/360019237899-Kiwi-com-affiliate-program-API | B-ö | + |

### 4. Kara yolu: Transitous, MOTIS, GTFS

| İddia | Değer | Kaynak | Etiket | YH |
|---|---|---|---|---|
| Kimler kullanabilir | Hepsi birlikte: proje açık kaynak, ticari değil, kaynaklara hafif yük, kullanım politikasına uyuyor. Hizmet "best-effort"; herhangi bir tüketiciye her an kesilebilir. | https://transitous.org/api/ (kaynak: `transitous/website/content/api.html`) | B | + |
| Ticari kullanım | "Due to data source licences and resource prioritisation, commercial use is not allowed." Hayır kurumları istisna için yazabilir. | aynı | B | + (B yolu için engel) |
| Adil kullanım sınırı | "Many requests (> 720 requests / 24h) of type /plan, /one-to-many, /one-to-all, many users and automated requests" yüksek yük sayılıyor, koordinasyon (Matrix kanalı) isteniyor. Sayısal sert limit yok. Veriyi kazımak yerine tüm kaynak veri seti indirilebilir. | aynı; https://github.com/public-transport/transitous/wiki/Using-Transitous-data | B | + |
| User-Agent / atıf | Her istekte uygulama adı, sürümü, iletişim (e-posta ya da URL) içeren User-Agent; görünür yerde https://transitous.org/sources/ bağlantısı ve OSM atıf kurallarına uyum. TravelPlan `DEFAULT_USER_AGENT` ad + sürüm + depo URL'si içeriyor; atıf bağlantısı arayüzde var mı **doğrulanmadı** (bu görevin dışında). | aynı | B | + |
| Uç adresi | `https://api.transitous.org/api/`; staging ve iç sunucular uygulamalarca kullanılmamalı. "MOTIS 2 API" sunuluyor. | aynı | B | + |
| MOTIS lisansı ve veri | MIT. Girdi: tek OSM `osm.pbf`; birden çok GTFS/NeTEx (GTFS Flex, Fares v2 dahil); gerçek zamanlı GTFS-RT, SIRI; GBFS. Kurulum: `motis config my.osm.pbf gtfs.zip` → `motis import` → `motis server` (port 8080). Bir yıllık tarife bir aylıktan çok fazla RAM istemiyor. | https://github.com/motis-project/motis (README, `LICENSE`) | B | ✓ (Faz 2: "kendi MOTIS kurulumu") |
| MOTIS donanımı | README "planet-sized deployments on affordable hardware" diyor; **sayısal RAM/disk gereksinimi belgelerde yok: doğrulanamadı**. Yalnız üst sınır göstergesi: Transitous'un gezegen ölçekli besleme güncelleme servisi `MemoryHigh=140G`, `MemoryMax=150G` ile sınırlı (`ansible/roles/motis/templates/motis-update-feeds.service`); bölgesel kurulum bunun çok altında olmalı ama rakam yok. Yükseklik verisi (isteğe bağlı) ~350 GB. | MOTIS README, `docs/elevation-setup.md`; Transitous `ansible/` | B | ? |
| API sürümleri | MOTIS 2.x `/api/v1`…`/api/v6/plan` uçlarının hepsini GET ile sunuyor (`include/motis/motis_instance.h`); OpenAPI sürümü v6. v3'te `maxTransfers` düzeltildi: artık "aktarma sayısı", önceden toplu taşıma bacağı sayısı gibi davranıyordu. v2+ polyline hassasiyeti 6, v1'de 7. `transitModes` `RAIL,BUS,COACH` geçerli (`COACH` = uzun mesafe otobüs). | MOTIS `openapi.yaml` (başlık açıklaması, `Mode` şeması) | B | + |

**TravelPlan'ın `TransitousProvider`'ı kendi MOTIS'e yönlendirilebilir mi?** API aynı, yani istek ve yanıt şekli bakımından evet. **Güncelleme:** taban URL artık dışarıdan verilebiliyor (`base_url` kurucu parametresi ve `TRAVELPLAN_TRANSITOUS_URL`, `transitous_provider.py` `resolve_base_url`); aşağıdaki paragraf o değişiklikten önceki durumu anlatır ve yalnız `/api/v1/plan` ek bulgusu hâlâ geçerlidir. Değişiklikten önce taban URL dışarıdan verilemiyordu: `travel_engine/providers/transitous_provider.py` içinde `API_BASE = "https://api.transitous.org/api/v1"` modül sabiti; `PLAN_URL` ve `GEOCODE_URL` modül yüklenirken bundan türetiliyor; `TransitousProvider.__init__` (`timeout`, `cache_ttl`, `min_interval_secs`, `user_agent`, `airport_db`, `anchor_cache_path`) taban URL almıyor; üç çağrı yeri (`server_v2.py:266`, `scripts/golden_record.py:119`, `travel_engine/daemon_tracker.py:408`) parametresiz `TransitousProvider()` kuruyor. Kendi MOTIS'e geçmek küçük bir kod değişikliği ister (öneri, uygulanmadı): kurucuya `base_url` parametresi ve/veya bir ortam değişkeni; ayrıca `is_enabled` bayrağı ve "Transitous ekibiyle görüş" notu kendi sunucuda gereksiz. **Ek bulgu:** sağlayıcı `/api/v1/plan` kullanıyor; MOTIS belgesine göre v1'de `maxTransfers` eski anlamda (bacak sayısı). Sağlayıcı istemci tarafında da aktarma sayısını süzüyor (`_journey`, satır ~381), bu yüzden sunucu `maxTransfers=1`'i "1 bacak" diye yorumlarsa tek aktarmalı yolculuklar hiç dönmeyebilir. Canlıda doğrulanmadı; `/api/v6/plan`'a geçiş ayrı bir PR'da değerlendirilmeli (yanıt şeması v4/v5'te `displayName` ve mod adlarıyla değişti).

#### Hedef bölge GTFS durumu (Transitous besleme listesinden, `feeds/<ülke>.json` @ `e08978e`)

"Yayımcı" sütunu beslemenin URL'sine göre: **resmî** = operatörün/devletin kendi alanı; **topluluk** = üçüncü kişi tarafından üretilmiş ya da yeniden barındırılmış. Bir operatörün resmî açık veri sayfası okunamadığı için "topluluk" beslemeler için operatörün resmî yayını olup olmadığı **doğrulanamadı**.

| Ülke | Ulusal demiryolu | Uzun mesafe otobüs / diğer | Etiket |
|---|---|---|---|
| Türkiye | TCDD: topluluk (`github.com/yasinkaraaslan/tcdd-gtfs`, MIT) | FlixBus Türkiye: resmî (`gtfs.gis.flix.tech/gtfs_generic_turkey.zip`). Şehir içi 20+ besleme (İETT, Ankara, İzmir ESHOT…). Obilet'in sattığı yerli otobüs firmaları (Metro, Kamil Koç vb.) için besleme **yok**. | B |
| Yunanistan | Hellenic Train: topluluk yeniden barındırma (`jbb.ghsq.de`) + GTFS-RT konumdan türetilmiş | Yalnız Atina ve Selanik şehir içi (data.gov.gr, CC-BY-4.0). KTEL şehirlerarası otobüs **yok**. | B |
| Bulgaristan | BDZ: topluluk (`gtfs.livetransport.eu`, CC-BY-4.0) + GTFS-RT | Sofya resmî (CC-BY-4.0) + 12 şehir. Şehirlerarası otobüs **yok**. | B |
| Kuzey Makedonya | ŽRSM (`zr-north-macedonia`): Mobility Database `mdb-3461`, yayımcı okunamadı | Üsküp JSP, AD Galeb | B |
| Sırbistan | Srbijavoz: topluluk (`gitlab.com/vekejsn/gtfs-generators`) | Belgrad, Niş, Novi Sad + birkaç bölgesel firma (Lasta yok) | B |
| Arnavutluk | Demiryolu beslemesi **yok** | Tiran, Vlora, ShowMeBus | B |
| Karadağ | ŽPCG: Mobility Database `mdb-2377` (ODbL) | Podgorica | B |
| Bosna-Hersek | ŽFBiH: topluluk yeniden barındırma, **CC-BY-NC-SA-4.0 (ticari kullanım yok)**; ŽRS (Sırp Cumhuriyeti) beslemesi görülmedi | Centrotrans, Saraybosna, Mostar, livnobus… | B |
| Kosova | Trainkos: topluluk yeniden barındırma | — | B |
| Hırvatistan | HŽPP: resmî (`hzpp.hr`, CC0) + topluluk yedeği | 15+ şehir/firma | B |
| Slovenya | Ulusal NAP (`b2b.nap.si`, CC-BY-SA-4.0; demiryolu + otobüs) | 14 şehir | B |
| Romanya | CFR: data.gov.ro kaynaklı (Mobility Database `mdb-3236`, OGL-ROU-1.0) | 40+ şehir | B |
| Macaristan | MÁV ve GYSEV: topluluk yeniden barındırma (`jbb.ghsq.de`) + GTFS-RT | Volán bölgesel otobüsler, BKK | B |
| Avusturya | Demiryolu referans verisi: resmî (`data.mobilitaetsverbuende.at`, kendi kullanım koşulları) | Tüm eyalet birlikleri | B |
| Çekya | CZPTT (ulusal demiryolu): CC0, `motis.obehy.cz` üzerinden | PID (Prag), JDF birleşik otobüs | B |
| Slovakya | ZSSK (`zsr`), RegioJet SK | 20+ otobüs firması, Slovak Lines | B |
| İtalya | Trenitalia: BusOne vekil sunucusu (`proxy.busone.app`, kendi veri koşulları); Italo beslemesi görülmedi | 60+ bölgesel (Trenord, Cotral, ATM…) | B |
| Avrupa geneli | FlixBus (Transitland `f-u-flixbus` + resmî GTFS-RT), BlaBlaCar Bus, European Sleeper, Optima Express | — | B |

Lisans notu: Transitous'un "ticari kullanım yok" gerekçesi kısmen besleme lisansları; kendi MOTIS'inizde aynı beslemeleri kullanmak her beslemenin lisansına tek tek uymayı gerektirir (ör. ŽFBiH NC, BusOne ve Avusturya koşulları). Bu lisansların ticari kullanıma izin verip vermediği okunmadı.

### 5. Diğer lisanslı uçuş verisi seçenekleri

| Seçenek | Küçük ekibe açık mı | Kaynak | Etiket |
|---|---|---|---|
| Sabre Dev Studio (Bargain Finder Max) | CERT test ortamı ve "Try it Out" var; üretim için hesap temsilcisi, PCC, ticari koşullar ve BFM aktivasyonu şart. Self-servis üretim erişimi görülmedi. | https://developer.sabre.com/rest-api/bargain-finder-max ; https://developer.sabre.com/product-collection/new-to-sabre | B-ö |
| Travelport JSON Air API (v11) | Belgeler açık (`catalog/search/catalogproductofferings`, en çok 6 O&D, 9 yolcu); kimlik bilgisi/kayıt süreci sayfalarda bulunamadı: **doğrulanamadı**. | https://support.travelport.com/webhelp/JSONAPIs/Airv11/Content/Air11/Search/APIRef_Search.htm ; https://developer.travelport.com/apis/flights | B-ö |
| Amadeus Enterprise | Sürüyor; erişim koşulları okunamadı. | https://developers.amadeus.com/ | B-ö |

Sonuç: birincil kaynaklardan doğrulanabilen, küçük ekibe self-servis açık lisanslı **canlı** uçuş kaynağı yalnız Duffel. Travelpayouts Data API önbellekli fiyat sağlıyor, canlı değil.

## TravelPlan'a uyarlama

Motor bir aramada ~20 uçuş sorgusu yapıyor (görev tanımından; bu belgede ölçülmedi). Bugünkü Google kartının alanları: `airline`, `airports`, `times`, `duration`, `stops`, `stops_count`, `is_direct`, `layover_info`, `total_price`, `total_price_try`, `currency`, `trip_type`, `badge`, `observed_at`, `source`, `google_flights_url` (`travel_engine/providers/google_flights_provider.py`).

| Sağlayıcı | Sözleşme ve uç | Eksik kalan alanlar | Kota → arama bütçesi |
|---|---|---|---|
| Travelpayouts Data API | `FlightProvider.search_flights` ← `/aviasales/v3/prices_for_dates` (`departure_at=YYYY-MM-DD`, `one_way=true`, `currency=try` desteklenirse); isteğe bağlı `get_calendar_prices` ← `grouped_prices` (`group_by=departure_at`, `departure_at=YYYY-MM`) ya da ay parametreli `prices_for_dates`, ISO tarih → en düşük fiyat sözlüğü. | Varış saati ve süre (belgelenmiş değil), aktarma havalimanı ve süresi (`layover_info`; yalnız `transfers` sayısı var), bagaj, fiyatın kesinliği (48 saate kadar eski önbellek; `observed_at` yerine `expires_at`), havayolunun gerçekten o fiyata satıp satmadığı. Kullanıcıların aramadığı rota/tarihte sonuç hiç olmayabilir. | 600 istek/dk → teorik ~30 motor araması/dk; pratik sınır tazelik. Aday eleme ve takvim için uygun, nihai fiyat için değil. |
| Duffel | `FlightProvider.search_flights` ← `POST /air/offer_requests` (1 dilim, 1 yetişkin, `max_connections` 0/1, `supplier_timeout` < HTTP zaman aşımı); `total_amount` + `total_currency` → Money; `get_calendar_prices` yok (takvim için gün başına ayrı sorgu = pahalı). `search_concurrency()` 1 olmalı. | Bagaj ve koşullar teklif ayrıntısında olabilir (alan adları doğrulanamadı); Google'daki `badge` yok; Wizz ve AJet kapsamı doğrulanamadı; LCC'lerin bir kısmı Travelport üzerinden (Pegasus, SunExpress). | 10 istek/60 sn → 20 sorgu ≈ **2 dakika** (sunucu zaten senkron 1–3 dk); rezervasyonsuz ayda 1500 ücretsiz sorgu ≈ **75 motor araması/ay**; sonrası 20 × 0,005 $ = **0,10 $/arama** ve fesih riski. Yalnız Travelpayouts'un elediği 2–5 adayı doğrulamak için kullanılmalı. |
| Transitous (A yolu) | `GroundSource.search` (mevcut `TransitousProvider`). | Fiyat yok (`price_try=None`, bugünkü gibi). | > 720 `/plan`/24 saat koordinasyon ister; arama başına kaç `/plan` atıldığı bu belgede ölçülmedi. |
| Kendi MOTIS (B yolu) | Aynı `GroundSource`; `TRAVELPLAN_TRANSITOUS_URL` ya da `base_url` ile (hazır). | Fiyat yok; Yunanistan/Bulgaristan şehirlerarası otobüs ve yerli Türk otobüs firmaları beslemede yok (obilet kaynakları sürmeli). | Kendi donanımınızla sınırlı. |

## Faz 2 kapısının ölçümü

Bugünkü ölçü (`tests/golden/baseline.json`): 4 senaryo (`ath_prg`, `ist_prg`, `prg_ist_via`, `lon_vie`); senaryo "isabet" sayılırsa `budget_20_best == best_known`; skor = isabet / 4 (bugün 0,75; `lon_vie` kaçıyor). 4 senaryoda "%90" ancak 4/4 ile aşılır; yani kapı fiilen "her senaryoda Google ile bulunan en iyi fiyata ulaş" demek. Ayrıca `best_known` Google kazımasından geldiği için lisanslı kaynakla aynı fiyatı bulmak zaten zor olabilir (farklı satış kanalı, kur). Kapı tanımı netleşmeli (açık soru 1).

Önerilen ölçüm adımları (uygulama Faz 2 PR'larında):
1. Golden kasetleri tamamla (yol haritası adım 2); böylece Google tarafı eksiksiz.
2. `TravelpayoutsProvider` ve `DuffelProvider`'ı `replay.RecordReplayFlightProvider` ile kaydet: aynı 4 senaryo, aynı tarihler, `tests/golden/<senaryo>_tp/` gibi ayrı dizin. Duffel kaydı canlı anahtarla yapılmalı (test modunda yalnız "Duffel Airways" var, anlamlı fiyat yok). 4 senaryo × ~20 sorgu ≈ 80 sorgu: aylık 1500 ücretsiz sınırın içinde.
3. Her senaryo için: lisanslı kaynağın en iyi toplamı ile `best_known` arasındaki fark (₺ ve %) ve isabet; "isabet" eşiği olarak birebir eşitlik yerine tolerans (ör. %3) kararlaştırılmalı.

Sahibin yapması gerekenler:
- [ ] Travelpayouts hesabı aç, Aviasales programına bağlan, API token'ını al (profil sayfası). Token `.env`'e, repoya değil.
- [ ] Duffel hesabı aç; test ve canlı erişim anahtarı al. Canlı mod için ödeme/şirket bilgisi istenip istenmediği doğrulanamadı.
- [ ] Duffel'da Pegasus, SunExpress, Ryanair, easyJet, Wizz Air, AJet için erişim durumunu panelden kontrol et; gerekirse erişim talebi aç.
- [ ] Travelpayouts Data API'de `currency=try` desteğini ve `prices_for_dates` yanıt şemasını (süre, varış saati, bağlantı) bir token'la tek çağrıda doğrula.
- [ ] Bu belgedeki **B-ö** değerleri sayfaları elle açarak teyit et (özellikle Duffel fiyatı ve hız sınırı, Travelpayouts kullanım kuralları).
- [ ] Transitous'u A yolunda açık tutmak istiyorsan: Matrix kanalında beklenen `/plan` hacmini bildir; arayüze transitous.org/sources bağlantısını ekle.
- [ ] Ağ izin listesine (bu araştırma ortamı için) `support.travelpayouts.com`, `duffel.com`, `help.duffel.com`, `transitous.org` eklenirse sayfalar doğrudan okunabilir.

## Açık sorular / doğrulanamayanlar

1. Golden kapısında "%90" 4 senaryoda ne anlama geliyor; isabet için fiyat toleransı olacak mı?
2. Travelpayouts Data API: `prices_for_dates` tam yanıt şeması (varış saati, süre, `link`), TRY desteği, `grouped_prices`'ın güncel durumu (sayfa içinde çelişkili), "Book düğmesi / kullanıcı başlatmalı" kurallarının Data API'ye uygulanıp uygulanmadığı, açık ücretsizlik ifadesi.
3. Duffel: dilim alan adları, bagaj/koşul alanları, Wizz Air ve AJet kapsamı, rezervasyonsuz ("yalnız fiyat gösterme") kullanımın sözleşmeye açıkça uygun olup olmadığı, canlı moda geçiş şartları, ödeme ücretleri.
4. Kiwi Tequila davet politikasının başlangıç tarihi (sayfa yaşı ≈ 2022 gösteriyor, okunamadı).
5. MOTIS'in bölgesel (Türkiye + Balkanlar + Orta Avrupa + İtalya) kurulum için RAM/disk ihtiyacı: belgelerde sayı yok. **Kısmen ölçüldü (5 Aralık 2026):** yalnız Türkiye için içe aktarma 25 sn, tepe RAM 4,5 GB, disk 1,4 GB (`docs/MOTIS_KURULUM.md`); bölgenin tamamı hâlâ ölçülmedi.
6. TCDD, Hellenic Train, BDZ, Srbijavoz, MÁV beslemelerinin operatörün resmî yayını mı yoksa topluluk dönüşümü mü olduğu ve lisansları; Türkiye yerli otobüs firmaları, KTEL ve Bulgar şehirlerarası otobüsleri için hiç besleme bulunamadı.
7. ~~`TransitousProvider`'ın `/api/v1/plan` + `maxTransfers` kullanımı tek aktarmalı yolculukları kaçırıyor mu.~~ **Doğrulandı (5 Aralık 2026, canlı):** evet; v1 `maxTransfers=1` yalnız aktarmasız, `0` hiç sonuç döndürmüyor. Sağlayıcı `/api/v6/plan`'a geçirildi.
8. Arayüzde Transitous atıf bağlantısı var mı (bu görevde incelenmedi).
