# TravelPlan: Mimari

Bu belge, kodu ilk kez okuyan bir geliştiricinin sistemi anlaması için yazıldı. Güncel durum ve planlar [ROADMAP_V3.md](ROADMAP_V3.md) (kapsam tanımı [ROADMAP_V2.md](ROADMAP_V2.md); Ekim 2026'ya kadarki fazların geçmiş kaydı [ROADMAP.md](../ROADMAP.md)), kullanım ve kurulum [README.md](../README.md) içindedir. Burada yer alan sayılar ve eşikler kaynak koddan alınmıştır; kod değişirse bu belge de güncellenmelidir.

---

## 1. Bileşenler

```
 ┌──────────────────────────┐
 │ Tarayıcı (index.html)    │  tek sayfa; Leaflet haritası (unpkg)
 └────────────┬─────────────┘
              │ HTTP/JSON  (yalnız 127.0.0.1:8085)
 ┌────────────▼──────────────────────────────────────────────────────────┐
 │ server_v2.py  (ThreadingHTTPServer)                                   │
 │   TravelPlanAPIHandler: Host/Origin kontrolü, doğrulama, JSON yanıt   │
 │   iş parçacığı: tarama (ilk 10 sn sonra, 6 saatte bir)               │
 │   iş parçacığı: Telegram long polling (TelegramCommandBot)           │
 └──┬─────────────────────────────┬────────────────┬───────────────────┘
    │                             │                │
    ▼                             ▼                ▼
 TripPlanner ◄──────────────── DaemonTracker   PriceTracker / PriceHistory / AlertNotifier
 (tek arama girişi: HTTP,      (takip tarama,  (watches, price_history, alerts)
  /ara, /gezi, /tur, takip)     uyarılar)            │
    │                                                ▼
    ▼                                         ┌─────────────────────┐
 RouteEngine (tek motor)                      │ storage.Store       │
 (zincir araması)                             │ travelplan.db (WAL) │
    │                                         └─────────────────────┘
    ├──────────────────────┐
    ▼                      ▼
 GoogleFlightsProvider   RailBusProvider.find_ground
 (Playwright, L1/L2      ├─ LiveRailProvider (RegioJet, belgesiz JSON API)
  önbellek, slot,        ├─ FlixBusProvider  (sunucuda bağlı; belgesiz arama)
  sağlık)                ├─ TrenitaliaProvider (İtalya trenleri, fiyatlı)
    │                    ├─ TransitousProvider (isteğe bağlı açık tarife)
    ▼                    ├─ GoogleMapsTransitProvider (yedek, bütçeli)
 Chromium (tek sayfa     ├─ ObiletFromPrices (otobüs fiyat ipucu)
 işçisi)                 ├─ statik koridor tablosu (21 koridor, tahmini)
    │                    └─ mesafe tahmini (tahmini)
    ▼                           │
 flight_cache.db                ▼
 (SQLite WAL, L2 uçuş)   ground_cache.db (SQLite WAL, gün boyu önbellek)

SearchLog (search_log.db) ◄── GF araması ve TripPlanner (advisor)
DaemonTracker klasik takipte doğrudan uçuşu ayrıca GoogleFlightsProvider.search_flights ile arar.
fx.get_eur_try_rate (Frankfurter → open.er-api.com → sabit)
```

Tek bir süreç çalışır: sunucu. Telegram, tarama ve HTTP istekleri aynı süreçte farklı iş parçacıklarında yürür. Tarayıcı ve veritabanı erişimi bu iş parçacıklarının ortak kullandığı kaynaklardır ve kendi kilitlerine sahiptir (bkz. §12).

---

## 2. Modüller

| Modül | Sorumluluk |
| :--- | :--- |
| `server_v2.py` | HTTP uçları, parametre doğrulama (`_normalize_trip_query` ve yardımcıları), bileşenlerin oluşturulması, tarama iş parçacığı, Telegram başlatma. |
| `travel_engine/trip_planner.py` | Tek arama girişi (`plan_trip`): HTTP `/api/trip-search`, Telegram `/ara`, `/gezi`, `/tur` ve takip taraması (kurallı takip ve klasik takibin çok modlu kısmı) bunu kullanır. Rota motorunu çağırır, seçenekleri ortak biçime çevirir, esnek tarih, gidiş-dönüş ve al/bekle önerisini ekler. `route_engine` zorunludur (anahtar sözcükle verilir); verilmezse `ValueError`. |
| `travel_engine/route_engine/` | Zincir araması: aday havalimanları, arama bütçesi, DFS, maliyet ve risk, puanlama, rozetler. Paket; `travel_engine.route_engine` eski tek dosyanın bütün adlarını dışa aktarır. Alt modüller ve bağımlılık sırası §4'te. |
| `travel_engine/airports.py` | Havalimanı veritabanı (`airports.csv`, 707 satır, 53 ülke) ve şehir merkezleri (`city_centres.csv`, 426 satır; 10 büyük şehir referansa karşı test edilir, diğerleri doğrulanmadı). Çözümleme, mesafe, şehir ⇄ havalimanı grupları. Tek yer adı sözlüğü `CITY_NAMES` (kanonik İngilizce şehir adı → Türkçe ad ve diğer yazımlar) ve genel API'si `canonical_city`, `city_spellings`, `turkish_name`, `provider_name`, `airport_city_name` (havalimanının hizmet verdiği şehrin Türkçe adı; Google aktarma etiketi bundan türer); ülke adları `_COUNTRY_NAMES` (`country_names`). Şehir yazımı bilen her modül (`geo_clusters`, `tour_explore`, Google Flights `CITY_MAP`, RegioJet `TURKISH_ALIASES`, FlixBus, Trenitalia, obilet) bunu buradan türetir; sağlayıcıda yalnızca "kanonik ad → sağlayıcının beklediği ad" istisnaları kalır. `_AIRPORT_MUNICIPALITY` bir yerin havalimanının `airports.csv` belediye adını tutar (Frankfurt → "Frankfurt am Main"). |
| `travel_engine/geo_clusters.py` | 8 şehir kümesi (Prag, Viyana, Bratislava, Budapeşte, Münih, Berlin, Selanik, Atina) için havalimanı ve tren kümesi verisi. Kara yolu katmanı (`RailBusProvider`: `get_transit_connections`, `stations_for`, `is_country`) ve `GET /api/clusters` kullanır. `CITY_ALIASES` ve `COUNTRY_NAMES` `airports` sözlüğünden türetilir; ülke tablosu `REGISTRY_COUNTRIES`. |
| `travel_engine/costs.py` | Bagaj, transfer, otel tahmini; yolculuk maliyet dökümü; bağlantı ve yolculuk riski. |
| `travel_engine/roundtrip.py` | Gidiş ve dönüş seçeneklerinden kombinasyon üretimi (en fazla 30 × 30 aday); takiplerin yan yol fiyatı için `top_n` kesmesinden önce en ucuz yan yollu, bilet fiyatları bilinen kombinasyon (`cheapest_side_combo`; her yönde fiyatlı yan yol seçenekleri 30 aday kesmesine takılsa da aday olur, `combine_roundtrip` adayları değişmez) ve takiplerin ortak "bilet fiyatı bilinen" tanımı (`option_price`). |
| `travel_engine/flexdates.py` | Tarih genişletme (±gün) ve tarih başına en ucuz seçenek. |
| `travel_engine/advisor.py` | Geçmiş gözlemlerden al / bekle / belirsiz önerisi. |
| `travel_engine/journey_common.py` | Motordan bağımsız küçük yardımcılar: Google uçuş kartı saatlerini okuma (`extract_flight_times`, `extract_flight_day_offset`), gece penceresi (`_night_overlap_mins`, 00:00–06:00, en az 180 dk) ve sıralama cezası, varsayılan zaman değeri (150 ₺/saat), tren/otobüs operatörünün satış sitesi (`get_operator_booking_url`). Rota motoru ve planlayıcı kullanır. |
| `travel_engine/providers/base.py` | Sağlayıcı arayüzleri (`typing.Protocol`, `runtime_checkable`): `FlightProvider` (`search_flights`, `health_status`), `GroundSource` (tek kara kaynağı: `name`, `can_resolve`, `search`, `health_status`), `GroundProvider` (motorun kara yüzü: `find_ground`, `ground_distance_km`), obilet eklentileri için `FareHintSource` (`from_prices`) ve `RouteScheduleSource` (`departures`). Taban sınıf yoktur; üyeleri taşıyan her nesne uyar. `RouteEngine`, `TripPlanner`, `DaemonTracker` ve `TelegramCommandBot` kurucularındaki sağlayıcı parametreleri bu tiplerle işaretlidir. Ayrıntı §5. |
| `travel_engine/providers/google_flights_provider.py` | Google Flights kazıma, tarayıcı yönetimi, önbellek, sağlık, arama kaydı. |
| `travel_engine/providers/live_rail_provider.py` | RegioJet canlı tren ve otobüs verisi (`search`: sefer, fiyat, yer ve istasyon çözümleme). |
| `travel_engine/providers/flixbus_provider.py` | FlixBus otobüs verisi (belgesiz arama uçları). `server_v2.py` içinde `rail_provider`'a `bus_provider` olarak bağlıdır; daemon aynı örneği kullanır. |
| `travel_engine/providers/trenitalia_provider.py` | Trenitalia (İtalya trenleri, lefrecce.it), gerçek sefer saati ve fiyat. |
| `travel_engine/providers/transitous_provider.py` | Transitous (isteğe bağlı açık taşıma yönlendiricisi, `api.transitous.org`). |
| `travel_engine/providers/google_maps_transit_provider.py` | Google Haritalar (yedek tren ve otobüs sefer saatleri; bütçeli sayfa yükleme). |
| `travel_engine/providers/obilet_fares.py` | obilet otobüs fiyat ipuçları (operatör bazında "ından başlayan" fiyat). |
| `travel_engine/providers/rail_bus_provider.py` | Kara yolu kaynaklarının birleştirilmesi (`find_ground`), statik koridor tablosu, mesafe tahmini. |
| `travel_engine/flight_cache.py` | `flight_cache.db`: Google Flights ayrıştırılmış sonuçları ve takvim fiyatları için L2 kalıcı SQLite önbelleği. |
| `travel_engine/ground_cache.py` | `ground_cache.db`: Kara yolu yanıtları için gün bazlı kalıcı SQLite önbelleği. |
| `travel_engine/fx.py` | EUR→TRY (ve CZK/HUF/PLN→TRY) kurları. |
| `travel_engine/money.py` | `Money(amount, currency)` ve eski `*_try` alanlarının yanına Money alanlarını ekleyen yardımcılar (§6.1). |
| `travel_engine/storage.py` | SQLite erişimi, şema, eski JSON içe aktarma. |
| `travel_engine/tracker.py` | Takipler (`PriceTracker`). `TripWatch` modelini saklar. |
| `travel_engine/price_history.py` | Fiyat geçmişi ve ±3 günlük tarih matrisi. |
| `travel_engine/daemon_tracker.py` | Takipleri tarar, eşikleri kontrol eder, uyarı gönderir. Ayrıca `python daemon_tracker.py --once|--loop` ile bağımsız çalışır. |
| `travel_engine/notifier.py` | Uyarı kaydı (SQLite `alerts`), Telegram gönderimi, `config.json`. |
| `travel_engine/telegram_bot.py` | Telegram komutları (long polling) ve yanıt biçimleme. |
| `travel_engine/search_log.py` | `search_log.db`: her canlı arama kaydı, 180 gün ve 50.000 satır sınırı. |
| `static/index.html`, `static/css/app.css`, `static/js/app.js` | Arayüz. Sunucu yalnızca bu üç dosyayı, açık bir listeyle (`STATIC_FILES`), `Cache-Control: no-cache` ile sunar. |
| `docs/examples/plan.md` | Kabul örneği: eski seyahat planı ("Gidiş 2" senaryosu). Kod tarafından okunmaz. |

---

## 3. İstek akışı: `GET /api/trip-search`

```
Tarayıcı / Telegram (/gezi, /ara) / takip taraması
  │
  │ GET /api/trip-search?origin=Atina&destination=Prag&depart_dates=2026-10-28&arrive_by=2026-10-28T12:00 ...
  ▼
server_v2.TravelPlanAPIHandler.do_GET
  1. Host başlığı kontrolü                                  → 403 (yabancı Host)
  2. _validate_place, _normalize_trip_query                  → 400 (Türkçe mesaj; ör. tarih biçimi)
  3. aynı anda tek gezi araması (_trip_search_lock, beklemeden)  → 429 {"status":"error", "message": "Şu anda başka bir gezi araması sürüyor…", "error":"busy"}
  4. trip_planner.plan_trip(origin, destination, time_value_try_per_hour, **trip)
     exception                                               → 500 {"status":"error", ...}
     (kilit arama bitince, hata verse de bırakılır; Telegram ve takip taraması bu kilidi almaz)
  ▼
TripPlanner.plan_trip
  5. requested tarihler; flex_days > 0 ise _expand_flex_dates (en fazla 7 tarih)
  6. _search_one(giden) → _search_with_engine
       RouteEngine.search(...)  (aşağıda §4)
         └ Kara yolu (RegioJet, FlixBus, Trenitalia, Transitous, Google Maps, obilet, tablo, tahmin): find_ground (§5)
         └ uçuş: GoogleFlightsProvider.search_flights (§7)
       motor seçenekleri → ortak biçim (_map_engine_option: direct / side_route / multi_flight / via_*)
       include_side_routes=False → yalnız uçuş seçenekleri; ground tek bacaklar çıkarılır
       sonuç: options (cap'e kırpılmış), best/cheapest/fastest, best_direct/best_side_route,
              cheapest_direct/cheapest_side_route, warnings, budget_exhausted, flight_searches, candidates
  7. return_dates varsa: _search_one(dönüş) (yer değiştirmiş) → roundtrip.combine_roundtrip
     (roundtrip.combos, ilk 10) + roundtrip.cheapest_side_combo (tüm çiftler arasından; yoksa None)
  8. search_log varsa: advisor.advice_for_route(...)  → "advice" (hata olursa None; arama başarısız olmaz)
  9. flex_summary (flex_days > 0 ise)
  ▼
JSON yanıt (200): query, options, best_*, cheapest_*, fastest, searched_dates, flight_searches,
                  warnings, budget_exhausted, candidates, [flex], [roundtrip], [advice]
```

Önemli noktalar:
- Sunucu tarafında `max_stops`, `budget`, bagaj bayrakları ve kuralların hepsi `_normalize_trip_query` ile doğrulanır. Hatalı değerler 400 döner, arama başlamaz.
- `time_value_try_per_hour` varsayılanı 150; arayüz `readTimeValueSetting()` ile değeri tarayıcıda saklar (`localStorage`).
- `flight_searches`, motorun yaptığı `search_flights` çağrılarını sayar; motorun kendi (kalkış, varış, tarih) önbelleğinden gelen sorgular sayılmaz. Google sağlayıcısının 10 dk'lık önbelleği bu sayıyı değiştirmez.

---

## 4. Rota motoru (`route_engine/`)

Paketin `__init__.py` dosyasının başındaki docstring algoritmanın ayrıntılı tanımıdır; burada özet verilir.

Modül haritası (bağımlılık tek yönlü, yukarıdan aşağıya; Faz 1'de tek dosyadan davranış değişmeden bölündü):

| Alt modül | İçerik |
| :--- | :--- |
| `constants.py` | Eşikler, bütçe payları, uyarı ve rozet metinleri, `LCC_HUBS`, `CATEGORY_NAMES`; paket günlükçüsü (`travel_engine.route_engine` adıyla) ve `_package()`. |
| `timeutil.py` | Küçük metin yardımcıları, transfer etiketleri, saat dilimleri (UTC anları, yerel saat metni). |
| `helpers.py` | Durumsuz yardımcılar: yan aday puanı, seçenek anahtarları, kara bacağı fiyatı, `_supports_kwarg`; ertelemeli kuyruğun kaynak bağımsız `Link`, `reachable`, `lower_bound` yardımcıları (§4.2). |
| `models.py` | `_Place`, `_Flight`, `_Leg`, `_State`; uçuş kartı okuma (`_parse_flight`), bacak dökümü (`_serialise_leg`), `_FallbackCosts`. |
| `candidates.py` | `_CandidatesMixin`: yer çözümleme, yan ve uzak adaylar, hub seçimi, sabit duraklar (§4.1); bir adaya ya da aktarmaya ulaşılıp ulaşılmadığı (`defer_reason`, §4.2). |
| `planning.py` | `_PlanningMixin`: uçuş aramaları, takvim budaması, bütçe kategorileri ve kuyruklar (`plan_auto`, `plan_via`, `next_day_queue`), ertelenenlerin son geçişi (`run_deferred`) (§4.2). |
| `chains.py` | `_ChainsMixin`: transfer, kalış, kara bacakları, sıralama cezası ve zincir araması `dfs` (§4.3). |
| `run.py` | `_Run`: bir aramanın durumu (dataclass); yöntemleri yukarıdaki üç mixin'den gelir. |
| `options.py` | `_OptionsMixin` (RouteEngine): seçenek kurma, birleştirme, maliyet, puan, rozetler, kıl payı seçenekler, sonuç; iz toplamları, aday listeleri, Schengen kuralı (§4.4). |
| `engine.py` | `RouteEngine` ve `search`. |

Testlerin pakette yamaladığı adlar (`_coord_for_place`, `MAX_DFS_STATES`, `NEAR_MISS_CHAIN_CAP`, `MAX_COMPLETE_CHAINS`) kullanıldıkları yerde çağrı anında paketten okunur (`constants._package()`); `mock.patch("travel_engine.route_engine.<ad>")` bölmeden önceki gibi etkilidir. Paket yapısını `tests/test_route_engine_package.py` denetler (eski adlar, döngüsüz içe aktarma, alt modül başına en çok 1000 satır).

### 4.1 Çözümleme ve adaylar
- Kalkış ve varış yerleri `AirportDB` ile havalimanı listesine çözülür (havalimanı kodu, şehir, metro grubu veya ülke).
- **Kendi havalimanları:** yerin kendi havalimanları.
- **Yan yol adayları:** kendi havalimanlarından kara yoluyla ulaşılabilen havalimanları (`ground_reachable`). Ada havalimanları `FALLBACK_ISLAND_AIRPORTS` ile sınırlıdır.
  - Düşük maliyetli hub (`LCC_HUBS`, 28 havalimanı) veya arama kaydında geçmişi olan havalimanı olmalıdır.
  - Düz çizgi mesafesi yarıçap içinde ve yol mesafesi (`ground_distance_km`) yarıçapın 1,3 katını aşmamalıdır. LCC hub'ları en fazla 450 km yol mesafesine kadar kullanılabilir.
  - Puan: kendi havalimanı +10; büyük +3, orta +1; yakın LCC +4 (uzaksa +1); geçmiş +1; eksi yol km / 100. Kendi havalimanları en fazla 6, kalkış tarafı 4, varış tarafı 5 aday tutulur.
- **Hub'lar:** LCC hub'ları arasından, sapma oranı `(d(A,H)+d(H,B))/d(A,B)` en fazla 1,6 olanlar; en iyi 4 tanesi.

### 4.2 Arama bütçesi ve kategoriler
Her yeni `search_flights` çağrısı bütçeden düşer. Önbellekten dönen sorgular düşmez. Kategoriler sırayla planlanır:

| Kategori | Ne arar | Koşul | Bütçe payı |
| :--- | :--- | :--- | :--- |
| C1 direkt | kendi havalimanları arası, her gidiş tarihi | — | sınırsız |
| C2 | kendi havalimanı → LCC hedef yan yol | ara durak ≥ 1 | ≤ %40 (ilk geçiş) |
| C3 | LCC kalkış yan yolu → kendi hedef havalimanı | ara durak ≥ 1 | ≤ %15 |
| C4 | diğer yan yol çiftleri (en az bir ucu kendi değil) | ara durak ≥ 1 (tek uç yan yol); ≥ 2 (iki uç da yan yol) | ≤ %15 |
| C4b | uzak yan yol: bir uca en fazla 650 km yol mesafesindeki, kara bağlantısı bilinen LCC veya büyük havalimanları | ara durak ≥ 1 | ≤ %10 |
| C5 | hub zincirleri: A→H ve H→B (A veya B'nin birden çok arama ucu varsa, örn. bölge, her uç: önce her hub için ilk uçlar, sonra kuyruğun sonunda uç başına ayrı blok; bkz. aşağıda); kara + hub (yalnız ilk yan aday); hub→hub | ara durak ≥ 1 / 2 / 3 | kalanın tamamı (en az %20) |

- Politika: C1 hiç kısıtlanmaz. İlk geçişte C2–C4 kendi payları kadar harcar; C5 kalanı kullanır. İkinci geçiş, C2–C4'ten artanları aynı sırayla arar. Üçüncü geçiş yalnızca bütçe kaldıysa "ertesi gün ikinci uçuş" aramalarını yapar. Bu kuyruk her tarih içinde varış uçlarına göre dönüşümlüdür: her bağlantı havalimanı ilk ucunu almadan hiçbiri ikinci ucunu almaz.
- Her kategori içinde, SearchLog'da geçmiş en ucuz fiyatı bilinen çiftler önce gelir. Tarihler round-robin ile dönüşümlü dağıtılır. Fiyat sınırı bilinen aramalar (takvim, gözlem) kendi aralarında ucuzdan pahalıya dizilir; birden çok varış uçlu hedefte bu sıralama yalnızca uç bloğu içinde (C5'te uç başına, ertesi gün kuyruğunda tarih ve uç başına) yapılır, uç sırası bozulmaz.
- **Çok uçlu kalkış/varış (C5 kuyruğunun sonu, `hub_tail_blocks`):** ana C5 kuyruğu yalnız ilk kalkış ve ilk varış ucunu kullanır. Ardından, her biri ayrı blok olarak sırayla: (1) hub → sonraki varış uçları (uç başına); (2) sonraki kalkış uçları → hub (uç başına); (3) bölgenin `VIA_CITY_ENDS` (2) dışında kalan havalimanları, `CITY_TAIL_ENDS` (3) toplamına kadar (Girit: JSH): önce varış tarafı (kalkış uçları → JSH ve hub → JSH), sonra kalkış tarafı (JSH → varış uçları ve JSH → hub). Bu bloklar yalnız C5 etiketiyle, aynı gün ve yalnız `max_stops ≥ 1` iken aranır; C1 direkt kategorisi ve ertesi gün kuyruğu hâlâ yalnız ilk iki ucu kullanır, aktarmasız (`max_stops` 0) aramada üçüncü havalimanı aranmaz. Fiyat sınırı sıralaması blok içinde kalır, yani üçüncü havalimanı ucuz görünse de ilk uç aramalarının önüne geçmez. Üçüncü havalimanı kendisine aranmaz (JSH → Girit, Girit → Girit: JSH → JSH araması yok). Bütçe: bloklar C5 içinde C5'in kendi aramalarından sonra gelir, ama C5'in payı olmadığı için ilk (paylı) geçişte tamamen çalışır (`run_categories`). Yani bu bloklar C2–C4'ün ikinci geçişte arayacağı artan aramalardan, ertesi gün kuyruğundan ve `side_extra`'dan önce bütçe alır; küçük bütçede bunların yerine harcanabilir. Yeni ek aramalar tarih başına: sonraki her kalkış ucu için hub sayısı (≤ 4), üçüncü havalimanı için karşı uçların sayısı + hub sayısı (≤ 3 + 4); toplam en çok 17 (iki uç da birbirinden ≥ 50 km uzak üç havalimanlı bölge, 4 hub). **Bilinen açık (ülke ucu):** ülke yerinin merkezi (`center`) yoktur, bu yüzden kalkış veya varış ülkeyse `pick_hubs` boş döner (`candidates.py`): ülke kalkışında sonraki uç → hub araması hiç oluşmaz ve hub zinciri aranmaz (ör. "Türkiye → Prag" kuyruğu değişmedi); karşı uç Girit ise yalnız ülke uçları → JSH eklenir. Tek havalimanlı (ve iki havalimanlı varışlı) aramaların kuyrukları değişmez (`tests/test_engine_endpoint_gaps.py`).
- **Bilinen açık (kara + hub):** `max_stops ≥ 2` iken kara + hub zincirinde (yan aday → hub, hub → yan aday) yalnız ilk kendi olmayan yan aday aranır (`plan_auto`, `first_o` / `first_d`). Diğer adayları kuyruğun sonuna eklemek tek havalimanlı aramaların C5 kuyruğunu da değiştirir (golden senaryolar `max_stops` 2), bu yüzden yapılmadı.
- Bütçe dolunca `budget_exhausted=True` ve `BUDGET_WARNING` eklenir.
- **Google sayfa kotası (`google_budget`):** sağlayıcı kota reddini `stats()["budget_refused"]` (toplam) ve `stats()["budget_refused_by_priority"]` (öncelik adı → sayı; ret anındaki `get_current_priority()`) sayaçlarıyla bildirir. Kota önceliğe göre reddettiği için (arka plan `watch`/`prefetch` limitin %70'inde kesilir, `interactive` sürer) motor yalnız kendi çalıştığı önceliğin sayacına bakar (`quota_refusals`); öncelik başına sayaç vermeyen sağlayıcıda toplama, o da yoksa hiçbirine bakılmaz. Paralel aramalar planlama iş parçacığının bağlamıyla (önceliğiyle) çalışır. Bir uçuş araması grubunun (`run_batch`) ardından bu sayaç arttıysa (yalnız boş ve hatasız dönen aramalar sayılır; sayaç öncelik içinde süreç geneli olduğu için aynı öncelikteki başka bir aramanın reddi bu pencereye düşebilir) reddedilen aramalar motorun kendi bütçesine (`used`) geri verilir, `quota_refused` sayılır ve plan durur (`_QuotaStop`, `_BudgetStop` alt sınıfı): yeni uçuş araması atılmaz, o ana kadar bulunanlarla seçenekler yine kurulur. Sonuca `google_quota_warning(N)` eklenir; `BUDGET_WARNING` ve "bütçe nedeniyle taranamayan aramalar" notu eklenmez, `budget_exhausted` yanlış kalır. İzde `google_quota_refused`. `budget_refused` vermeyen sağlayıcıda davranış değişmez. Telegram `/ara` ve `/gezi` bu uyarıyı ilk sıraya alır.
- Takvim budaması: bir rotanın o günkü Google takvim fiyatı, şimdiye kadarki en iyi seçenek puanının 1,3 katını (`CALENDAR_PRUNE_MARGIN`) aşıyorsa o uçuş araması yapılmaz (C1'de uygulanmaz). Atlanan aramalar `pruned_searches` içinde sayılır.
- Yakın ama hacimsiz havalimanları (`side_extra`) ve ara durak yan havalimanları (`via_side`) yalnızca diğer kategorilerden sonra, artan bütçeyle aranır.

#### Ertelemeli kuyruk (O-9, varsayılan kapalı)
Anahtar: `RouteEngine(defer_queue=True)` ya da `TRAVELPLAN_DEFER_QUEUE=1` (`1`/`true`/`yes`; her aramada okunur, kurucu parametresi ortam değişkenini ezer). Kapalıyken plan eskisiyle aynı çağrıları aynı sırayla yapar (`tests/test_defer_queue.py`, eski `run_plan` kopyasıyla karşılaştırır). Varsayılanı açmak kasetlerin canlı yeniden kaydını bekler: sıra değişince kasetlerde olmayan sorgular çıkar.

Kuyruklar yine arama başlamadan kurulur; açıkken her sorgu sırası geldiğinde, o ana kadarki sonuçlarla yeniden değerlendirilir (`_Run.defer_reason`). Yalnız otomatik kipte; C1 direkt kategorisi ve sabit duraklı (`via_fixed`) aramalar ertelenmez.

| Neden | Koşul |
| :--- | :--- |
| `no_ground` | Sorgu, kalkış yerine kara yoluyla bağlanan bir adaydan (yan, ek ya da uzak) kalkıyor; zincir aramasının kalkıştan o adaya yaptığı kara sorguları o günün uçuşlarına yetişen bir sefer vermiyor ve adaya inen bir uçuş da yok. Tahmini (`estimate`) sefer de bağlantı sayılır. |
| `first_leg` | Sorgu bir aktarma havalimanından kalkıyor (hub; ertesi gün ikinci uçuşu) ve o havalimanına planlanan bütün ilk bacaklar (hangi günde olursa olsun) arandı (ya da takvimle budandı, ya da kendi adayına ulaşılamıyor) ama o günü besleyen bir uçuş yok. |
| `bound` | Sorgu bir aktarma havalimanından kalkıyor ve zincirinin alt sınırı (o günü besleyen en ucuz uçuş + bacağın takvim fiyatı) o anki en iyi puanın `DEFER_BOUND_MARGIN` (1,3; takvim budamasıyla aynı pay) katını aşıyor. |

- **Karar yalnız zincir aramasının da kullandığı bilgiye dayanır.**
  - *Hangi günü besler?* Bir uçuşun ya da kara seferinin hangi günün sorgusunu beslediğine, arandığı güne göre değil gerçek varış saatine göre, zincir aramasının kendi kuralıyla (`lookup_days`: vardığı yerel gün ve ertesi gün) karar verilir. 28'inde aranıp 23:00'te kalkan ve 29'unda inen bir ilk bacak, 30'undaki ikinci bacağı besler; alt sınıra giren erişim fiyatı da o günü besleyen bütün uçuşların en ucuzudur. Şehri üzerinden de girilen bir havalimanına (aday) bir gün daha tanınır: havalimanı → şehir transferi gece yarısını aşabilir.
  - *Kara sorguları.* `origin_link`, zincir aramasının ilk adımını (`take_ground`, kalkış yerinden) aynı kodla çalıştırır: aynı sorgular, aynı kalkış/varış hesabı; yalnız yanıt `_link_cache`'te bekler. Bu sorguların hepsini son zincir araması her kalkış günü için zaten yapar; yani erteleme sağlayıcıya **ek kara çağrısı yapmaz**, arama başına Google Maps sayfa bütçesinden (`maps_budget`) ek sayfa harcamaz, yalnız aynı sorguları öne çeker. Bütçe hepsine yetmiyorsa hangilerinin reddedileceği sıraya bağlı olduğundan değişebilir.
  - *Varış ucu için karar verilmez.* Bir zincirin aday → varış kara sorguları uçuşun iniş saatine bağlıdır (iniş günü + saat, ve ertesi gün); bu, uçuş aranmadan bilinmez. Önceden sormak zincir aramasının belki hiç yapmayacağı sağlayıcı çağrıları (Maps sayfaları) demektir ve "bağlantı yok" yine de kanıtlanamaz. Bu yüzden varış tarafı adayına giden uçuş sorgusu ertelenmez; alt sınıra da varıştan sonraki kara fiyatı girmez.
- **Erteleme budama değildir.** Ertelenen sorgu kendi geçişinde bütçe ve pay harcamaz; `side_extra`'dan sonraki son geçişte (`run_deferred`) ertelenme sırasıyla aranır, ardından ertesi gün kuyruğu bir kez daha kurulur (yalnız ana kategorilerin uçuşlarını sayarak, kapalı kipteki gibi). Bütçe sorgu sayısına yetiyorsa aranan küme kapalı kiple aynıdır; yalnız sıra değişir. Bütçe yetmezse ertelenenler "bütçe nedeniyle taranamayan aramalar" notunda kendi kategorileriyle görünür.
  - **Takvim budaması hariç:** son geçişte takvim budaması (`should_prune`) o anki en iyi puanla yeniden uygulanır. Kapalı kipte kendi sırasında aranan bir sorgu, açık kipte en iyi puan arada düştüyse bütçe bol olsa da budanabilir (o sorgu artık en iyi ya da en ucuz seçeneği veremez; muafiyet daha çok sayfa harcardı). Sayaç: `deferred_pruned`.
- Kararsız durumlar ertelemez: ilk bacak kuyrukta daha ilerideyse ya da fiyat bilinmiyorsa sorgu bugünkü gibi aranır. Paralel aramada ikinci bacak, ilk bacağının bulunduğu gruba alınmaz; önce o grup çalıştırılır.
- İki soru kaynak bağımsız yardımcılardadır (`helpers.py`; Google'a ya da bir sağlayıcıya özgü hiçbir şey içermezler): `reachable(links)` (bir bağlantı bir şey bulduysa `True`, hepsi sorulup boş döndüyse `False`, aksi hâlde `None`) ve `lower_bound(leg_price, access, egress)` (bilinmeyen parça 0 sayılır, sınır hiçbir zaman fazla vermez; motor `egress` vermez). Girdi `Link(known, count, price)` kayıtlarıdır.
- Öne çekilen kara yanıtları `ground_cache`'e yazılmaz (sıralama havuzları ondan kurulur, anahtara göre değişmemeli); `_link_cache`'te bekler ve zincir araması aynı anahtarı sorunca oraya taşınır, yani sağlayıcı bir kez sorulur.
- İz sayaçları (yalnız anahtar açıkken): `deferred_searches` = `deferred_searched_later` + `deferred_pruned` + `deferred_unsearched`; nedenine göre `deferred_no_ground`, `deferred_first_leg`, `deferred_bound`; `defer_ground_lookups` (öne çekilen kara sorgusu) ve `defer_ground_unused` (zincir aramasının sonradan sormadığı öne çekilmiş yanıt; 0 olmalı).
- Kasetlerle ölçerken: yeniden oynatma anahtarı kara sorgusunun saatini (`earliest_dep_time`) içermez; bir çiftin "bütün gün" sorgusuna akşam (18:00) sorgusunun kaydı dönebilir. O zaman adaya yalnız gece varılır ve adayın aynı günkü uçuşları kasette `no_ground` olur; canlıda böyle olmayabilir.
- Maliyet: `bound` denetimi `best_score()` çağırır (uçuş eklendikçe yeniden zincir araması). Kasetlerde arama başına en çok +0,4 sn (bütçe 20–40); `scripts/bench_engine.py`'nin yoğun yapay verisinde `auto1` 1,0 → 2,8 sn; `auto3` (üç tarih) değişmez (o veride `best_score()` hiç çağrılmıyor).

### 4.3 Zincir araması (DFS)
Adı DFS olarak kalsa da `dfs()` en iyi önce (öncelik kuyruğu, `heapq`) çalışır: kuyruğun anahtarı bilinen bacak fiyatları ile süre × zaman değerinin toplamıdır, yani nihai puanın alt sınırıdır. Bu yüzden sınıra ulaşıldığında görülen zincirler en iyi olanlardır.
Durum: konum (şehir veya havalimanı), zaman, bacaklar. Kurallar:
- **Şehirden uçuşa:** transfer (şehir → havalimanı) süresi + 120 dk. Zincir başlangıçta ise transfer geriye doğru planlanır (en geç kalkış).
- **Uçuştan sonra:** havalimanı → şehir transferi, ardından kara bacağı en az transfer + 30 dk sonra kalkar.
- **Ayrı biletli uçuş → uçuş:** aynı havalimanında en az 180 dk (`SEPARATE_TICKET_GAP_MINS`; durakta minimum kalış varsa en az o kadar), şehre çıkmadan. Otomatik kipte bağlantı havalimanı bir hub ya da kalışı olmayan bir varış tarafı yan adayıdır (`arrivals`, uçuşun indiği havalimanı düğümü). Kalışı olan yan adayda zincir şehre çıkar ve geri döner (transfer + kalış + transfer + 120 dk). Sabit duraklı kipte kalışı olmayan durağın havalimanında aynı kural geçerlidir. Bağlantı havalimanında ertesi gün kalkış yalnızca ikinci uçuş aramasının (`next_day_queue`) ya da sabit kipte kaydırılmış aramaların bulduğu uçuşlarla mümkündür.
- **Kara → kara** şehirde: en az 30 dk.
- **Minimum kalış** (`min_stay_mins`): belirtilen durakta bekleme bu değerden kısa olamaz; seçenekte `stopover` alanı taşınır.
- **Sabit duraklar** (`via_fixed`): her durak sırayla, kendi havalimanı kümesiyle ziyaret edilir. İki durak arasında tek ana bacak olur (`max_stops` 0). Tek bir uçuş bir durağın havalimanında aktarma yapıyorsa tek biletle o durağı geçer.
- **Gece yarısı:** uçuş zamanı `HH:MM+N` olabilir; varış kalkıştan önceyse ertesi gün sayılır.
- **Sınırlar:** en fazla 200.000 durum (`MAX_DFS_STATES`) ve 5.000 tamamlanmış zincir. Sınırlara ulaşılırsa `SEARCH_LIMIT_WARNING` eklenir.
- Her zincirde `arrive_by` ve `depart_after` tam zaman damgasıyla filtrelenir.

### 4.4 Seçenek, maliyet ve puan
- Her seçenek için: `cost_breakdown` (biletler, bagaj, transferler, otel, toplam, tahmin parçaları) ve `journey_risk` (düşük/orta/yüksek).
- **Gece beklemesi:** iki bacak arasında 00:00–06:00 ile en az 180 dk çakışma varsa `night_wait` işaretlenir ve bir otel gecesi eklenir.
- **Puan:** `gerçek toplam + saat × zaman değeri + (gece beklemesi: 1500 × zaman değeri / 150) + risk cezası` (düşük 0, orta 400, yüksek 1200 TL). Puan düşük olan daha iyidir.
- **Rozetler:** *Önerilen* (en düşük puan), *En Ucuz* (en düşük gerçek toplam), *En Hızlı* (en kısa süre), *Düşük Risk* (düşük risk ve puanı en iyinin %15 içinde).
- Aynı bacak dizisi birleştirilir.

---

## 5. Kara yolu kaynakları ve birleştirme (`rail_bus_provider.find_ground`)

Sıra:

```
find_ground(from, to, date, earliest_dep_time)
 1. Ülke adı ("Yunanistan", "GR") koordinatsız tek başına yer değildir → []
 2. Canlı kaynaklar (_live_found):
      a. RegioJet   (LiveRailProvider):   can_resolve kontrolü → search(...)  [source="live"]
      b. FlixBus    (FlixBusProvider):    sunucuda bağlı; şehir çözümleme → arama [source="flixbus"]
      c. Trenitalia (TrenitaliaProvider): İtalya trenleri, gerçek saat ve fiyat [source="trenitalia"]
      d. Transitous (TransitousProvider): TRAVELPLAN_TRANSITOUS=1 ise gerçek saat [source="transitous"]
      Kaynaklar eşzamanlı sorgulanır (LIVE_WORKERS=4), ground_cache.db ile önbelleklenir,
      birleştirilir (_merge_ground).
      → sonuç varsa obilet fiyat ipuçları eklenir (_attach_bus_from_prices) ve döner
 3. Yoksa Google Haritalar (yedek, GoogleMapsTransitProvider):
      Canlı kaynaklar boş dönerse; TRAVELPLAN_MAPS_BUDGET (varsayılan 4) sayfa bütçesiyle [source="google_maps"].
      Fiyat yalnızca Maps gösterirse gelir, aksi halde None.
      → sonuç varsa obilet fiyat ipuçları eklenir ve döner
 4. Yoksa statik tablo (_table_ground; 21 koridor)  [source="table", is_estimated=True]
 5. Yoksa mesafe tahmini (_estimate_ground)         [source="estimate", is_estimated=True]
     - yol mesafesi ≤ 700 km (ROAD_LIMIT_KM), en az 15 km
     - 06:00–20:00 arası 2 saatte bir kalkış
     - ücret: max(8 €, 0,07 €/km) ve TRY'ye çevrilir
     (allow_estimate=False ise 4 ve 5 atlanır)
 6. Sırala (kalkış saati), max_results ile kırp
```

### Sağlayıcı arayüzü (`providers/base.py`)

| Protocol | Kim uyar | Zorunlu üyeler | İsteğe bağlı (çağıran `getattr` ile yoklar) |
| :--- | :--- | :--- | :--- |
| `FlightProvider` | `GoogleFlightsProvider`, `replay.RecordReplayFlightProvider` | `search_flights(origin, destination, departure_date, return_date=None, trip_type=...) -> list[dict]`, `health_status() -> dict` | `search_concurrency()`, `stats()`, `get_calendar_prices(..., max_age_secs=None)` |
| `GroundSource` | `LiveRailProvider` (`name="live"`), `FlixBusProvider` (`"flixbus"`), `TrenitaliaProvider` (`"trenitalia"`), `TransitousProvider` (`"transitous"`), `GoogleMapsTransitProvider` (`"google_maps"`) | `name`, `can_resolve(place) -> bool`, `search(from_place, to_place, date_str, earliest_dep_time=None, *, from_coord=None, to_coord=None, max_results=...) -> list[ScheduledSegment] \| None`, `health_status() -> dict` | kaynağa özgü ek anahtarlar (`max_transfers`, RegioJet `modes`, Maps `budget`) |
| `GroundProvider` | `RailBusProvider`, `replay.RecordReplayGroundProvider` | `find_ground(...)`, `ground_distance_km(...)` | `find_ground` anahtarları `allow_estimate`, `maps_budget`; `find_ground_live`, `maps_budget_limit`, `stats()`, `sources_health()` |
| `FareHintSource` | `ObiletFromPrices` (`name="obilet"`) | `from_prices(from_place, to_place) -> dict`, `health_status()` | — |
| `RouteScheduleSource` | `ObiletScheduleProvider` (`name="obilet_page"`) | `departures(from_place, to_place, date_str=None)`, `health_status()` | — |

- `GroundSource.search` sözleşmesi: `[]` "kaynak yanıt verdi, sefer yok", `None` "yanıt yok" (yer çözülemedi, hatalı girdi, servis hatası, kapalı). Hiçbir zaman istisna fırlatmaz. Kullanmadığı parametreleri yok sayar (RegioJet, FlixBus ve Trenitalia koordinatları; `max_results=None` RegioJet (varsayılanı budur), FlixBus, Transitous ve Google Haritalar'da "sınır yok" demektir; tek sayfalı Trenitalia ucunda varsayılan 6'ya çevrilir).
- `name`, kaynağın bacaklarındaki `source` değeriyle aynıdır.
- `RailBusProvider` canlı kaynakları tek döngüde (`_live_sources` → `_call_source`) sorar. Her yerleşik kaynağın bir yuvası (`_LIVE_SLOTS`) vardır: kurucu özniteliği, bacak etiketi, önbellek anahtarı (RegioJet için `"regiojet"`), sağlık anahtarı, tek çağrı mı sayfalı mı, hangi anahtar sözcüklerin geçileceği. Bacak etiketi yuvadan gelir, nesnenin `name`'inden değil; böylece `name` taşımayan test sahteleri eskisi gibi çalışır ve kaynaklara giden argümanlar (dolayısıyla önbellek girdileri) değişmez.
- Kurucudaki `ground_sources=[...]` listesi yeni `GroundSource` nesnelerini Transitous'tan sonra ekler: tüm gün için tek çağrı (`earliest_dep_time=None`, `from_coord`/`to_coord`, `max_results=500`), bacaklar ve önbellek anahtarı kaynağın `name`'i ile, `sources_health()` içinde de `name` anahtarıyla. Yerleşik adlar (`live`, `regiojet`, `flixbus`, `trenitalia`, `transitous`, `google_maps`, `table`, `estimate`, `obilet`, `obilet_page`) ve tekrar eden adlar `ValueError` verir.
- Google Haritalar yedek kaynak olarak döngünün dışında kalır (yalnızca canlı kaynaklar boşsa, sayfa bütçesiyle ve kalkış saatine göre önbelleklenerek sorulur). obilet sefer sayfası yalnızca TR ⇄ GR/BG çiftlerinde sorulur. Yerin ülkesi (`_country_of`) sırayla havalimanından, `airports._city_table_country`'den (şehir merkezi tablosu, `CITY_NAMES` yazımlarıyla), yerel istisna tablosu `_LOCAL_PLACE_COUNTRIES`'ten (havalimanı ve şehir tablosunda olmayan Trakya kasabaları, "Burgaz", "Esenler") ve obilet rota adından gelir.

### Birleştirme kuralları (`_merge_ground`)
- Kaynaklar öncelik sırasıyla işlenir. İki segment **aynı servis** sayılır: aynı mod (tren/otobüs), kalkış farkı ≤ 5 dk ve varış farkı ≤ 10 dk.
- Farklı kaynaktan aynı servis gelirse `_prefers` kazanan seçer: önce gerçek ücret (tahmin olmayan), sonra daha ucuz.
- Aynı kaynak içindeki tekrarlar korunur.
- Sonuç kalkışa göre sıralanır ve `max_results` ile kırpılır. Kırpma sırasında her kaynaktan en az bir segment korunmaya çalışılır (`_with_source_diversity`).

### RegioJet (`live_rail_provider.py`)
- Belgesiz halka açık JSON API (`brn-ybus-pubapi.sa.cz`). Kimlik doğrulama yoktur. Zaman aşımı 8 sn.
- Konum listesi 24 saat önbellekte; hata durumunda 5 dk sonra yeniden denenir. Arama sonuçları 30 dk önbellekte.
- Tek giriş `search()`: RegioJet'in bildiği herhangi bir şehir (veya adıyla istasyon) çifti için çalışır. Eski istasyon koridoru yolu (`get_schedules`, `LIVE_CORRIDORS`, `REGIOJET_STATION_IDS`) ölü kod olarak kaldırıldı.
- DB HAFAS (`v6.db.transport.rest`) kapalıdır (503).
- Fiyatlar EUR olarak gelir; `price_eur` alanında saklanır, `price_try` `fx` ile çevrilir.

### FlixBus (`flixbus_provider.py`) — sunucuda bağlı
- Şehir çözümleme (`autocomplete/cities`, 7 gün önbellek), sefer arama (`search/service/v4/search`, 30 dk önbellek).
- İstekler arasında en az 1,5 sn bekleme var (`min_interval`, süreç genelinde). 403/429 gelirse 15 dk sessiz kalır. Bir yer en fazla 2 FlixBus şehrine çözülür.
- Yalnızca arama yapar; rezervasyon yapmaz.
- Sunucuda `server_v2.py` içinde `RailBusProvider(geo_registry, live_provider=LiveRailProvider(), bus_provider=FlixBusProvider(), ...)` ile bağlıdır. `DaemonTracker` bu `rail_provider` örneğini sunucudan alır.

### Trenitalia (`trenitalia_provider.py`)
- lefrecce.it'in belgesiz çözümleme ve çözüm uçları. Yalnızca arama yapılır.
- İtalya içi trenler için gerçek sefer saati ve, servis gösterdiğinde, gerçek EUR fiyatı alınır (`source="trenitalia"`).
- Engelleme durumunda (HTTP 403/429) 15 dakika soğuma süresi uygulanır.

### Google Haritalar (`google_maps_transit_provider.py`) — yedek kaynak
- Yalnızca canlı kaynakların (RegioJet, FlixBus, Trenitalia, Transitous) hiçbiri sonuç vermediğinde çağrılır.
- Yol tarifi sayfası Playwright tarayıcısı üzerinden okunur; her arama için en fazla `DEFAULT_MAPS_BUDGET = 4` (`TRAVELPLAN_MAPS_BUDGET`) sayfa yükleme bütçesi tanınır (`0` Maps'i kapatır). İki sayfa yüklemesi arasında en az 8 saniye beklenir.
- Gerçek sefer saatleri verir; fiyat yalnızca Maps gösterirse gelir, aksi halde `price_try` boş kalır (`price_is_estimated=False`).
- Bir engel sayfası (`/sorry/`) algılanırsa 30 dakika soğuma başlatılır.

### obilet otobüs fiyat ipucu (`obilet_fares.py`)
- obilet.com rota sayfasındaki operatör bazında "ından başlayan" fiyatı okur (`otobus-bileti/<kalkış>-<varış>`).
- Fiyatı bilinmeyen otobüs bacaklarına operatör eşleşmesiyle `price_from_try` ipucu olarak eklenir (`price_try` boş kalır; bu bağlantının gerçek bilet fiyatı değildir).

### Transitous (`transitous_provider.py`) — isteğe bağlı
- Açık topluluk taşıma yönlendiricisi (`api.transitous.org`). Varsayılan kapalıdır (`TRAVELPLAN_TRANSITOUS=1` ile açılır).
- Uçlar: `/v6/plan` (v3'ten beri `maxTransfers` aktarma sayısıdır; eski `/v1/plan` bir eksik sayıyor, tek aktarmalı yolculukları düşürüyordu) ve `/v1/geocode` (v6'da geocode yok).
- Taban adres (sürüm yolu olmadan, varsayılan `https://api.transitous.org/api`; verilen değerin sonundaki `/v1` kırpılır) kendi MOTIS kurulumuna yönlendirilebilir: `TransitousProvider(base_url=...)` ya da `TRAVELPLAN_TRANSITOUS_URL` (sağlayıcı kurulurken okunur; parametre ortam değişkenini ezer, boş değer verilmemiş sayılır, sondaki `/` kırpılır).
- Gerçek sefer saatleri sağlar; fiyat veride yoktur (`price_try` boş, "fiyat yok" olarak gösterilir).

### Statik tablo (`_corridors`)
21 koridor (tren ve bir otobüs hattı). Her koridor: `(ilk kalkış saati, sefer aralığı, süre dk, fiyat ₺, operatör, mod)`. Bunların tamamı tahmini veridir (`source="table"`).

### Seçenek bacaklarındaki kaynak alanları
Her kara bacağı `source` (`live`, `flixbus`, `trenitalia`, `transitous`, `google_maps`, `table`, `estimate`) ve `price_is_estimated` alanını taşır; `trip_planner` bunları seçenek bacaklarına aktarır. Arayüz ve Telegram kaynak etiketini gösterir; "Tahmini tarife" uyarısı bacağın `is_estimated` alanından gelir.

---

## 6. Maliyet ve risk (`costs.py`)

- **Bilet:** rota motorundaki her bacağın fiyatı; uçuşlar için havayolu bagaj politikası (düşük maliyetli / tam hizmet ayrımı) ve kabin/kayıtlı bagaj seçeneği.
- **Transfer:** havalimanı ⇄ şehir için süre ve fiyat; bilinen havalimanları tabloda, diğerleri mesafeden hesaplanır.
- **Otel:** gece beklemesi için şehir bazlı tahmin; tablo yoksa varsayılan değer.
- **Risk:** ayrı biletli bağlantılarda pay süresi, gece geçişi, son sefer ve tahmini bacak sayısı → düşük / orta / yüksek ve gerekçe listesi.
- Her değer `is_estimated` ile işaretlenir; arayüz "tahmini" etiketini bu bayraktan çıkarır.
- Tablolar modül başında elle girilmiş "kaba tahmin" değerleridir. Gözden geçirilmeleri gerekir.

### 6.1 Para modeli (`money.py`)

Fiyat "tutar + para birimi" olarak da taşınır. Geçiş ekleyicidir: eski `*_try` sayıları aynı değerle kalır; motorun iç hesabı (toplam, puan, sıralama, bütçe karşılaştırması, golden skorlar) yalnızca bu TRY sayılarını okur.

- `Money(amount, currency)`: değişmez; `amount` sonlu sayı (negatif olabilir, ör. fark), `currency` ISO 4217 üç büyük harf. `to_dict()` → `{"amount", "currency"}`, `from_dict`, `Money.try_(x)`. `to_try(money)` ve `convert(money, para_birimi)` `fx`'in bugünkü kurlarını kullanır (EUR, CZK, HUF, PLN, TRY; bilinmeyen birimde `None`); ağ çağrısı eklemez.
- Alanlar tek noktadan üretilir: `price_field`, `original_price`, `try_money`, `add_try_money`, `ensure_leg_price`, `ensure_flight_card_price`, `record_currency`.

| Sözlük | Eski alan | Yeni alan | Üreten |
| :--- | :--- | :--- | :--- |
| `ScheduledSegment.to_dict()` | `price_try`, `price_eur`, `price_from_try` | `price` (özgün birim), `price_from` (TRY) | `rail_bus_provider.ScheduledSegment` (`price`/`price_from` özellikleri, alanlardan türetilir) |
| Seçenek bacağı | `price_try`, `price_from_try` | `price` (özgün birim), `price_from` (TRY) | `route_engine._serialise_leg`; başka motordan gelen bacakta `trip_planner._with_station_names` |
| Seçenek | `total_try`, `true_total_try`, `total_lower_bound_try` | `total`, `true_total`, `total_lower_bound` (TRY) | `route_engine._option`, `trip_planner._map_engine_option` |
| Gidiş-dönüş kombinasyonu | `total_try` | `total` | `roundtrip.combine_roundtrip` |
| Esnek tarih (`flex.by_date`) | `best_true_total_try` | `best_true_total` | `flexdates.cheapest_by_date` |
| Tur keşfi satırı | `true_total_try`, `diff_vs_baseline_try` | `true_total`, `diff_vs_baseline` | `tour_explore.explore_tour` |
| Uçuş kartı | `total_price_try` (+ eski `currency: "TRY"`) | `total_price` | `google_flights_provider` (kart ve `_filter_and_rank`), `flight_cache.get_results`, `replay` |
| Fiyat matrisi | `max_saving_try` | `max_saving` | `price_history.get_date_matrix` |
| `/api/clusters` havalimanı | `avg_price_try` | `avg_price` | `server_v2` |
| Takip (`watches`) | `target_budget_try`, `direct_budget_try`, `latest_price`, … | `currency` (`"TRY"`) | `models.TripWatch` |
| Uyarı (`alerts`) | `current_price`, `target_budget`, `saving` | `currency` (`"TRY"`) | `notifier.send_alert`, `send_multimodal_alert` |
| Fiyat geçmişi noktası | `price` | `currency` (`"TRY"`) | `price_history.record_price` |

- **Değişmez:** `price` yoksa (`None`) `price_try` de `None`'dır. `price.currency == "TRY"` ise `price.amount == price_try`. Değilse `price_try`, fiyatın okunduğu andaki kurla çevrilmiş değerdir; para modeli onu yeniden çevirmez.
- **Özgün para birimi:** kara kaynakları euro fiyatı `price_eur` alanında tuttuğu için `price` buradan türetilir (`price_eur` varsa EUR, yoksa `price_try` → TRY). RegioJet, FlixBus, Trenitalia, Google Haritalar (€ gösterirse) ve mesafe tahmini EUR; statik tablo, obilet ve Google Flights TRY. Uçuş ve transfer bacakları TRY'dir. obilet sefer sayfası TRY dışı "başlayan" fiyatı TRY'ye çevirir; `price_from` bu yüzden hep TRY'dir.
- **Toplamlar** gösterim para birimindedir (TRY): farklı birimdeki bacaklar `price_try` üzerinden toplanır.
- **Eski kayıtlar:** `price` alanı olmayan önbellek (`ground_cache`, `flight_cache`) ve kaset kayıtları okunurken alan eldeki alanlardan türetilir. `currency` alanı olmayan takip, uyarı ve fiyat geçmişi kayıtları TRY sayılır (`record_currency`). Şema sürümü değişmedi; migrasyon yok.
- `cost_breakdown` kalemleri (`tickets`, `baggage`, `transfers`, `hotel`, `total`) `_try` soneki taşımaz, TRY'dir; değiştirilmedi. `rank_total_try` yalnızca sıralama değeridir, Money eşi yoktur.
- **Geçiş önerisi (karar değil):** arayüz ve Telegram yeni alanları okumaya geçtikten sonra bir sürüm boyunca iki alan birlikte yayınlanır; Faz 4'teki çok para birimli arayüzle birlikte `*_try` alanları API yanıtlarından kaldırılabilir (ör. API v2). Motorun iç TRY sayıları ve SQLite gövdelerindeki `*_try` alanları bundan ayrı, ancak tüm okuyucular Money'ye geçince kaldırılmalıdır.

---

## 7. Google Flights sağlayıcısı (`google_flights_provider.py`)

### 7.1 Arama akışı
1. Önbellek: `(origin, destination, date, return_date)` anahtarı; TTL 600 sn. Yalnızca boş olmayan sonuçlar önbelleğe alınır. Önbellek 100'ü geçince en eski 20 kayıt silinir.
1a. Süren aramaya katılma (O-3): önbellekte olmayan bir anahtar için süreç genelinde (bütün sağlayıcı örnekleri) aynı anda tek canlı arama yürür. İlk çağrı (öncü) önbelleğe bir kez daha bakar, sonra aşağıdaki adımları yürütür; aynı anahtarla gelenler onun bitmesini bekler (en çok `IN_FLIGHT_WAIT_SECS` = slot beklemesi + iş zaman aşımı + 60 sn; aşılırsa sayfa yüklemeden `error` "busy") ve sonucunu paylaşır: sayfa ve kota birimi bir kez harcanır. Bekleyen sonucu ne olursa olsun paylaşır (sonuçlar, `no_flights`, `blocked`, `wrong_place`, hata; öncü istisna attıysa boş liste ve `error`); kendi `last_search_status`'u öncününkinin kopyasıdır (`source: "in_flight"`); sayfa, sağlık, arama günlüğü kaydı yazmaz. Tek istisna kota reddidir (`budget_exhausted`): kota önceliğe göre karar verdiği ve motor ile takip reddi kendi önceliklerinin sayacından okuduğu için bekleyen kotaya kendi önceliğiyle yeniden sorar (ret de onun önceliğine sayılır). Kayıt yalnız arama sürerken haritada kalır; öncü bitince (hata da olsa) silinir.
2. Playwright yoksa `unavailable`; engel soğuması (`_blocked_until`) aktifse `blocked_cooldown`; Google sayfa kotası (`google_budget.take`) reddederse `budget_exhausted` (boş liste, önbelleğe alınmaz, `stats()["budget_refused"]` artar; motor ve takip bunu "uçuş yok"tan ayırır, §4.2 ve §9.2).
3. Tarayıcı slotu (`TRAVELPLAN_MAX_BROWSERS`, varsayılan 1). Slot 300 sn içinde alınamazsa `error` ("busy") ve 2. adımda alınan kota birimi geri verilir (`google_budget.refund`; ret sayaçlarına dokunmaz). Birim `take_at` ile alınır ve iade alındığı zamanı taşır: saatlik sayaçlardan yalnız birimin saati hâlâ geçerliyse, günlüklerden yalnız günü hâlâ geçerliyse düşülür (pencere sıfırlandıysa yeni pencerenin sayacına dokunulmaz). Birim slottan önce alınır ki kota reddi slot beklemeden hemen dönsün. Slot alındıktan sonra kalıcı önbelleğe bir kez daha bakılır (bu süreçteki özdeş aramalar 1a'da birleşir; bu bakış slot beklerken başka bir sürecin, ör. bağımsız `daemon_tracker.py --loop`, yazdığı sonucu yakalar); bulunursa slot bırakılır, birim geri verilir, sayfa yüklenmez.
4. Aralık: aramalar arasında en az `min_interval_secs` (2 sn), süreç genelinde paylaşılan bir zamanlayıcıyla.
5. İşçi (`_BrowserWorker`): tek bir Chromium süreci ve tek bir iş parçacığı. Her iş bu iş parçacığında sırayla çalışır (Playwright senkron API'si iş parçacığına bağlıdır). Tarayıcı ilk kullanımda açılır, 50 aramada bir yeniden başlatılır, 300 sn boşta kalınca kapanır, bağlantısı koparsa yeniden açılır. İş 180 sn içinde bitmezse `_WorkerTimeout`.
6. Sayfa okunur (`_scrape_page`): kartlar ayrıştırılır, `_filter_and_rank` aykırı değerleri ayıklar. Kart beklemesi (6 sn) boş biter ve sayfa metninde Google'ın geçici sonuç hatası ("Maalesef bir sorun oluştu" — canlıda görüldü; İngilizce "Something went wrong" varsayımdır, doğrulanmadı) varsa sayfa **bir kez** `page.reload` ile yenilenip kartlar yeniden beklenir. Yenileme Google'a giden gerçek ikinci bir istek olduğu için bir sayfa yüklemesi gibi sayılır: aramanın önceliğiyle bir `google_budget` birimi daha alır (paylaşılan tarayıcının iş parçacığında öncelik iş durumundan okunur) ve `page_loads` ile `reloads` sayaçlarını birer artırır. Kota birimi kalmadıysa yenileme yapılmaz, sayfa okunduğu haliyle kalır (ret kotanın `total_refused` sayacına yazılır, `stats()["budget_refused"]` artmaz). Yenileme aynı aramanın tarayıcı slotunda yürür, `min_interval_secs` aralığını beklemez; süresi aramanın sayfa süresine eklenir. Hata yenilemeden sonra da (ya da kota yenilemeyi reddettiği için) sürerse durum `error` olur (`no_flights` değil): önbelleğe alınmaz, engel soğumasını başlatmaz.
7. Sayfa sınıflandırılır (`classify_page`):

| Durum | Anlamı | Sağlık sayacı |
| :--- | :--- | :--- |
| `ok` | En az bir uçuş ayrıştırıldı | başarı |
| `no_flights` | "sonuç yok" metni | başarı |
| `parse_error` | Kart var, ayrıştırılamadı | hata |
| `empty_page` | Ne kart ne metin | hata |
| `blocked` | `/sorry/`, captcha, onay duvarı | hata + 15 dk soğuma |
| `error` | İstisna, slot zaman aşımı, meşgul; yenilemeden sonra da süren Google sonuç hatası sayfası | hata |
| `wrong_place` | Kartlar ayrıştırıldı ama Google başka bir yeri gösterdi (aşağıya bakın) | ne başarı ne hata |

- **Yanlış yer (`wrong_place`, `wrong_place_side`):** `ok` bir sayfada, Google'a üç harfli havalimanı kodu olarak gönderilen bir uç için (şehir/metro adıyla gönderilen uçlar denetlenmez) `airports` alanı okunabilen kartların yarısından fazlası (`WRONG_PLACE_SHARE` = 0,5) o tarafta başka bir havalimanındaysa durum `wrong_place` olur. Aynı metro grubunun (`METRO_GROUPS`, şehir kodu `CITY_CODES`) diğer havalimanı yanlış sayılmaz (BRU istendi, CRL geldi). Canlıda görüldü: "ATH" Belçika'daki Ath'a çözülüp kartlar BRU/CRL'ye gitti. Sonuç boş liste; bellek içi ve kalıcı önbelleğe yazılmaz (o sayfanın takvimi de), sonraki arama sayfayı yeniden okur; `stats()["wrong_place"]` artar; `last_search_status` ve arama günlüğü durumu taşır. `FAILURE_STATUSES`/`SUCCESS_STATUSES` dışındadır: sayfa doğru okunduğu için ardışık hata sayacını artırmaz (sağlayıcıyı sağlıksız göstermez), sorunun kaynağı sorgu biçimi olduğu için de başarı sayılmaz (`last_ok_at` değişmez). Arayüzün sağlık göstergesi bu durumu çalışıyor sayar. Motor sonucuna arama sayısıyla tek bir uyarı eklenir (`google_wrong_place_warning`). Sorgu biçimi ve yeniden deneme değişmedi (O-8, canlı doğrulama ister).
- **Kota sayaçları açılışta doldurulur (O-5):** `GoogleBudgetGovernor` sayaçları bellektedir. Sunucu açılışında (`server_v2._seed_google_budget`, yalnız `__main__`) arama günlüğünün `searches` tablosundan bu saatte ve bugün (yöneticinin kendi pencereleri: saat başı ve UTC gün başı) sayfa açan canlı aramalar sayılır (`SearchLog.google_flight_pages_since`: `unavailable`, `blocked_cooldown`, `budget_exhausted` ve "busy" ayrıntılı `error` satırları sayılmaz) ve sayaçlar en az bu değere çekilir. Günlükte öncelik olmadığı için yalnız toplam sayaçlar dolar (arka plan payı değil). Günlük yoksa ya da okunamazsa sayaçlar 0'dan başlar, hata fırlatılmaz. Yalnız Google Flights günlük satırları sayılır; kota birimi alan ama günlüğe girmeyen hata sayfası yenilemeleri (aynı satırın ikinci sayfası), Google Haritalar (Maps Transit) ve Otel sayfaları ile günlüğe yazmayan bağımsız takip sürecinin sayfaları sayılmaz. Bu yüzden doldurulan değer bir alt sınırdır: sayaçlar yeniden başlatma olmasaydı tutacakları değerin altında kalabilir. `search_runs.google_page_loads` (`google_page_loads_since`) yalnız `/api/trip-search` koşularını tuttuğu için kullanılmadı.

### 7.2 Engelleme ve tarayıcı kaynakları
- Görsel, font, medya ve izleme/reklam alan adlarına giden istekler engellenir.
- Tarayıcı başlatma argümanları disk ve GPU kullanımını azaltacak şekilde ayarlanmıştır.
- Bağlam ayarları: `tr-TR` yerel ayarı, sabit bir Chrome 122 kullanıcı aracısı.

### 7.3 Sağlık
- Sağlık durumu `consecutive_failures`, son başarı zamanı, son durum, son 20 durum ve son aramanın özetini tutar.
- `consecutive_failures >= 3` → `healthy: false`.
- Durum değiştiğinde (sağlıklıdan sorunluya veya tersi) `on_health_change` çağrılır. Sunucu bunu bir iş parçacığında çalıştırır ve `notifier.send_system_message` ile web uyarısı (tip `system`) ve Telegram mesajı gönderir.

---

## 8. Depolama

### 8.1 `travelplan.db` (SQLite, WAL)
Konum: `TRAVELPLAN_DB` veya eski JSON yolunun bulunduğu klasördeki `travelplan.db` (sunucuda repo kökü).

| Tablo | İçerik |
| :--- | :--- |
| `watches` | Takip kayıtları (JSON gövdeli): rota, bütçeler, `trip_query`, okumalar, son uyarı bilgisi. |
| `price_history` | Fiyat gözlemleri (JSON gövdeli). |
| `alerts` | Uyarılar (JSON gövdeli); en fazla 50 satır tutulur. |
| `meta` | `schema_version` (`1`), `migrated:<ad>` işaretleri ve bekleyen uyarı tekilleştirme kayıtları (`alert_dedupe:<anahtar>` → Telegram'a ulaşmamış web uyarısının kimliği; teslimde silinir, 30 günde süresi dolar). |

- `Store`: her işlem kendi bağlantısını açar ve kapatır (Windows'ta açık bağlantı dosya kilidi tutar). Yazmalar `BEGIN IMMEDIATE` ile yapılır; `busy_timeout` 10 sn.
- Aynı süreçteki iş parçacıkları `RLock` ile sıralanır; süreçler arası sıralama SQLite'a bırakılır.
- Eski JSON içe aktarma (`import_legacy_json`): tablo boşsa ve `migrated:<ad>` yoksa dosya okunur, satırlar eklenir, işaret yazılır (aynı işlemde) ve dosya `<ad>.migrated.bak` olarak yeniden adlandırılır. Tablo doluysa dosya yerinde kalır. `TRAVELPLAN_NO_MIGRATE=1` ise hiçbir şey yapılmaz.
- Durum geçişi `migrated:roundtrip_side_alert_reset` (`tracker.reset_roundtrip_side_alerts`, `PriceTracker.load` içinde, eski JSON içe aktarmadan sonra): `trip_query.return_dates` dolu takiplerin `last_trip_alert["side"]` kaydı bir kez silinir (eski kod buraya doğrudan + doğrudan ya da eksik toplam yazabiliyordu ve daha düşük bu değer yeni fiyattaki ilk uyarıyı bastırırdı). Tek yön ve klasik takipler ile `direct` kaydı değişmez. Silme ve işaret aynı işlemde yazılır; işaret varsa tekrar çalışmaz. Geçiş hata verirse işaret yazılmaz ve sonraki `load` yeniden dener; başarılı olduğunda temizlediği takiplerin bellekteki `side` kaydı da silinir, böylece arada belleğe alınmış eski kayıt `save` ile geri yazılmaz. `TRAVELPLAN_NO_MIGRATE` bu geçişi etkilemez (yalnız eski JSON dosyaları içindir).

### 8.2 `search_log.db` (SQLite)
- Konum: `TRAVELPLAN_SEARCH_LOG` veya repo kökü. `_LazySearchLog` dosyayı ilk kayıtta açar; yalnızca okuma dosyayı oluşturmaz.
- Her canlı arama bir satır yazar (rota, tarih, durum, en ucuz fiyat, kaynak).
- Temizlik: 180 günden eski satırlar silinir ve en fazla 50.000 satır kalır. En fazla günde bir kez çalışır; hata yazma işlemini başarısız kılmaz.
- Okuyanlar: `advisor` (al/bekle), rota motoru (geçmiş ucuz çiftleri öne alma, aday puanı).

### 8.3 `ground_cache.db` (SQLite, WAL)
- Konum: `TRAVELPLAN_GROUND_CACHE` veya repo kökü `ground_cache.db`. `"off"` (veya `0`, `none`, `false`, `no`) önbelleği kapatır. Test çalışmasında her sağlayıcı geçici dizinde izole dosya kullanır.
- Kara yolu yanıtları gün bazlı saklanır (RegioJet, FlixBus, Trenitalia, Transitous ve saat çapalı Google Haritalar).
- Dolu bir yanıt `TRAVELPLAN_GROUND_CACHE_TTL_SECS` (varsayılan 6 saat), boş yanıt `1 saat` önbellekte kalır; hata yanıtları saklanmaz.
- Temizlik: Yazma sırasında süresi dolanlar ve en fazla `TRAVELPLAN_GROUND_CACHE_MAX_ROWS` (varsayılan 5.000) satır sınırını aşan en eski kayıtlar silinir.

### 8.4 `flight_cache.db` (SQLite, WAL)
- Konum: `TRAVELPLAN_FLIGHT_CACHE` veya repo kökü `flight_cache.db`. `"off"` (veya `0`, `none`, `false`) önbelleği kapatır. Test çalışmasında geçici dizinde izole dosya kullanılır.
- Canlı Google Flights aramalarının ayrıştırılmış sonuçları (L2 önbellek) ve takvim fiyatları (rota bazlı).
- Dolu ("ok") uçuş yanıtları `TRAVELPLAN_FLIGHT_CACHE_TTL_SECS` (varsayılan 45 dk), boş ("no_flights") yanıtlar `10 dk` saklanır; engel veya ayrıştırma hataları saklanmaz.
- Temizlik: Yazma sırasında süresi dolanlar ve en fazla `TRAVELPLAN_FLIGHT_CACHE_MAX_ROWS` (varsayılan 5.000) satır sınırını aşan en eski kayıtlar silinir.

### 8.5 Diğer dosyalar
- `config.json`: Telegram token, chat ID, bildirim açık/kapalı (`notifier` yazar). Ortam değişkenleri ile birleştirilir; dosyadaki alanlar öncelikli.
- `logs/server.log`: sunucu günlüğü, 5 MB × 3 döndürme (yalnızca sunucu süreci).
- Eski JSON dosyaları (`watches.json`, `price_history.json`, `alerts.json`) içe aktarım sonrası `.migrated.bak` olur.

---

## 9. Takip, tarama ve uyarılar

### 9.1 Takip türleri
- **Klasik takip** (`trip_query` yok): `target_budget_try` ve `include_multimodal`. Doğrudan uçuş sağlayıcıdan (`search_flights`) taranır. `include_multimodal` açıksa çok modlu fırsat `TripPlanner.plan_trip` (rota motoru) ile yalnızca gidiş tarihi için aranır; çok modlu fiyat, kurallı takipteki yan yol fiyatıyla aynı alandır (en ucuz yan yol; bilet fiyatı bilinmeyen seçenek fiyatsız sayılır). Bu arama `CLASSIC_MM_FLIGHT_BUDGET = 6` uçuş araması ve `CLASSIC_MM_MAX_STOPS = 1` ara durakla sınırlıdır (Google kotası). Dönüş tarihi olan gidiş-dönüş takipte planlayıcı dönüş tarihini de arar (`return_dates`) ve çok modlu fiyat en ucuz gidiş + dönüş kombinasyonunun toplamıdır (doğrudan fiyat zaten gidiş-dönüş fiyatıdır). Kurallı gidiş-dönüş takipteki yan yol fiyatında olduğu gibi yalnızca en az bir tarafı yan yol (`ROUTE_SIDE_KINDS`) olan ve iki tarafının da bilet fiyatları bilinen kombinasyonlar sayılır; iki tarafın bilinmeyen ek masrafları uyarı notunda birleşir; uçuş arama sınırı her yönün aramasına ayrı uygulanır (en fazla 2 × 6), kombinasyon yoksa uyarı yoktur. Bu kombinasyon planlayıcının `top_n` (10) kesmesinden önce seçilen `roundtrip.cheapest_side_combo` alanından gelir (çok sayıda doğrudan çift varken ucuz ama uzun yan yollu kombinasyon `combos` listesine giremeyebilir); alanı olmayan plan sözlüklerinde `combos` süzülür. Uyarının aşama özeti "Gidiş-dönüş (gidiş + dönüş toplamı)" başlığıyla önce gidiş, sonra dönüş bacaklarını listeler. Planlayıcı verilmemişse çok modlu kısım atlanır ve süreç başına bir kez uyarı loglanır.
- **Kurallı takip** (`trip_query` var): `TRIP_QUERY_KEYS` içindeki anahtarlar `TripPlanner.plan_trip`'e iletilir. Doğrudan bütçesi (`direct_budget_try`) ve yan yol bütçesi (`target_budget_try`) ayrıdır. `return_dates` varsa yan yol bütçesi en ucuz gidiş + dönüş kombinasyonunun toplamıyla karşılaştırılır; yalnızca en az bir tarafı yan yol (`ROUTE_SIDE_KINDS`) olan ve iki tarafının da bilet fiyatları bilinen kombinasyonlar sayılır, iki tarafın bilinmeyen ek masrafları uyarı notunda birleşir. Kombinasyon klasik takipteki gibi `roundtrip.cheapest_side_combo` alanından gelir (alan yoksa `combos` süzülür). Böyle bir kombinasyon yoksa yan yol uyarısı yoktur (tek yön yan yola geri dönülmez). Doğrudan bütçesi yine en ucuz doğrudan seçenekle karşılaştırılır; taramanın `roundtrip_price` alanı her türden en ucuz kombinasyonun toplamını göstermeye devam eder.

### 9.2 Tarama
- `DaemonTracker.scan_watch`: planı alır, en ucuz doğrudan ve yan yol seçeneklerini bulur. Fiyat okumasını takip geçmişine ekler.
- **Uyarı kuralı (kurallı takip):** doğrudan fiyat ≤ doğrudan bütçe veya yan yol fiyatı ≤ yan yol bütçesi **ve** o kategorinin fiyatı son bildirilen fiyattan düşük ise bildirim gönderilir (`_should_alert`).
- **Uyarı kuralı (klasik takip):** doğrudan fiyat ≤ hedef bütçe ise uçuş uyarısı. Çok modlu: fiyat ≤ hedef bütçe veya (tasarruf = doğrudan fiyat − çok modlu fiyat > 1.000 ₺ ve çok modlu fiyat doğrudan fiyattan düşük). Koşul dışına çıkan fiyat son çok modlu uyarıyı sıfırlar (re-arm); Telegram gönderimi başarısızsa sonraki tarama yeniden dener (`_AlertClaim`).
- Uyarı gönderimi (`send_alert` / `send_multimodal_alert`) istisna atarsa bu, Telegram başarısızlığı gibi sayılır: talep bırakılır, son bildirilen fiyat teslim edilmiş son fiyata döner, istisna loglanır ve tarama sürer; sonraki tarama yeniden dener.
- Uyarılar `notifier` üzerinden hem `alerts` tablosuna hem (yapılandırılmışsa) Telegram'a gider. Telegram'a ulaşmamış bir uyarının yeniden denemesi (`dedupe_key`) ikinci web kaydı yazmaz; bekleyen anahtar `meta` tablosunda tutulduğu için bu, `alerts` tablosunun 50 satır sınırından bağımsızdır (uyarı pencereden düştüyse yalnızca Telegram yeniden denenir).
- **Kota durumu:** tarama Google sayfa kotası yüzünden yapılamadıysa durum `no_results` değil `quota` olur (`STATUS_QUOTA`) ve günlüğe uyarı yazılır. Kurallı takipte fiyatlı seçenek yoksa ve plan uyarılarında kota uyarısı (`is_google_quota_warning`) varsa; klasik takipte uçuş listesi boşsa ve sağlayıcının taramanın önceliğindeki (`watch`) ret sayacı arama sırasında arttıysa (başka önceliğin reddi `quota` yapmaz; kural motorla aynı, `quota_refusals`). Durum değerleri yalnız tarama sonucunda döner (arayüz yalnız `triggered` alanını okur).
- `scan_all_watches`: yalnızca aktif takipleri tarar; taramalar arasında 1 sn bekler. Önce `tracker.load(prune=True)` ile başka süreçte silinen takipleri düşürür.
- **Adil sıra (`_fair_order`, `_update_scan_queue`, O-5):** tarama sırası taramalar arasında tutulan bir kuyruktur. Bu süreçte ilk kez görülen takipler (kayıtlı sırayla) öne gelir. Taramadan sonra gerçekten taranan (kotanın reddetmediği) takipler tarama sırasıyla kuyruğun sonuna gider, reddedilen ve atlananlar önde kalır; ardından o taramada ilk taranan takip en sona alınır. Böylece (en az iki takipte) art arda iki tam taramada ilk taranan hiçbir zaman aynı olmaz, kota taramanın ortasında biterse reddedilen takipler sonraki taramada öne geçer ve her takip en çok takip sayısı kadar taramada başa gelir (kimse aç kalmaz). Yalnız tarama sırası değişir; takiplerin kalıcı sırası ve kimlikleri değişmez. Bilgi bellektedir (depoda takip başına son denetim zamanı yok): yeniden başlatmada ilk tarama kayıtlı sıradan başlar.

### 9.3 Zamanlama
- **Sunucu içi:** başlangıçtan 10 sn sonra, sonra her 6 saatte bir (`_run_daemon_worker`). Aktif takip yoksa tarama yapılmaz.
- **Hemen tarama:** yeni takip eklenince ve `POST /api/tracker/scan-now` ile.
- **Bağımsız süreç:** `python daemon_tracker.py --once` veya `--loop --interval 6`. Sunucu çalışırken bu kullanılırsa iki süreç aynı veritabanını paylaşır (SQLite kilitleriyle korunur).

---

## 10. Sağlık

`GET /api/health` (ve Telegram `/durum`) şunları döner:
- `flights`: Google Flights sağlık durumu (§7.3).
- `fx`: EUR/TRY kuru, kaynağı (`env`, `live`, `last-known`, `default`) ve canlı olup olmadığı.
- `watches`: aktif ve toplam takip sayısı.
- `search_log.recent`: son 10 arama.
- `resources`: tarayıcı çalışıyor mu, aktif sayfa sayısı, üst sınır, son aramadan beri sayı, süreç belleği (Windows'ta `GetProcessMemoryInfo`, diğer sistemlerde `ps`).
- `ground_sources`: kara yolu kaynaklarının sağlığı.

Kur kaynağı zinciri (`fx.get_eur_try_rate`): `TRAVELPLAN_EUR_TRY` → canlı (12 saat önbellek; Frankfurter, sonra open.er-api.com) → son bilinen canlı değer (`last-known`) → sabit 54. Başarısız yenileme 10 dk tekrar denenmez. Fonksiyon hata fırlatmaz.

---

## 11. Telegram (`telegram_bot.py`)

- Uzun yoklama (`getUpdates`, 25 sn). Hata olursa üssel bekleme ile yeniden dener (`run_forever`).
- Yalnızca `telegram_chat_id` ile eşleşen sohbetin mesajları işlenir; diğerleri sessizce yok sayılır. 10 dk'dan eski mesajlar yok sayılır.
- Komutlar:
  - `/ara`: rota motoru (`trip_planner.plan_trip`, `/gezi`'nin varsayılanlarıyla, tek tarih; isteğe bağlı `schengen` sözcüğü iletilir). Yanıt iki bölümlüdür: en ucuz direkt seçenek (havayolu, uçuş saati ve süresi, gerçek toplam, varsa Google Flights bağlantısı) ve yan rota önerileri (direkt olmayan seçenekler, en fazla 3, `/gezi` blok biçimi). Arama hata verirse bir kez yalnızca direkt seçeneklerle (`include_side_routes=False`) yeniden denenir ve yan rota bölümünde "Yan rota araması tamamlanamadı." yazar; o da hata verirse genel hata mesajı gider.
  - `/gezi`: rota motoru (`trip_planner.plan_trip`); `durak`, `bütçe`, `esnek`, `dönüş`, `bagajsız/valiz`, `üzerinden` ve `en geç` seçenekleri ayrıştırılır.
  - `/takip`: son `/ara` veya `/gezi` sorgusunu kullanarak kurallı takip oluşturur (`_last_queries` bellekte; yeniden başlatmada kaybolur).
  - `/tur`: tur keşfi (`tour_explore.explore_tour`).
  - `/liste`, `/sil <no>`, `/durum`, `/yardim`.
- Arama sırasında `_search_lock` tutulur; ikinci bir arama "meşgul" yanıtı alır (`is_busy`).
- Yanıtlar HTML olarak gönderilir; dinamik alanlar kaçırılır ve en fazla 80 karakterle sınırlanır. Mesaj 3.900 karakterde kesilir.

---

## 12. Eski yollar (legacy)

Bu yollar hâlâ çalışır ve testleri vardır; yeni geliştirme için kullanılmamalıdır. Eski çok modlu yönlendirici ve planlayıcının eski (legacy) yolu Faz 1'de kaldırıldı; `/ara` ve klasik takip artık rota motorunu kullanır.

| Yol | Ne kullanır | Durum |
| :--- | :--- | :--- |
| `GET /api/price-matrix` | `price_history` + Google takvim fiyatları | Arayüz kullanmaz; `live-flights` içindeki matris aynı mantığı kullanır. |
| `GET /api/clusters` | `geo_clusters` | Yalnızca JSON bilgi ucu; arayüz kullanmaz. Yanıt biçimi değişmedi. |

Eski motordan kalan ölü kod kaldırıldı: `RailBusProvider.find_ground_next` (gün kayması rota motorunda `take_ground` içinde yapılır), `get_hub_connections`, `get_schedules`; `LiveRailProvider.get_schedules` ve yalnız onun kullandığı `supports`, `LIVE_CORRIDORS`, `REGIOJET_STATION_IDS`, koridor önbelleği (`cache_ttl`); `replay.py` içindeki üç sarmalayıcı; `GeoClusterRegistry.resolve_via`, `get_transfer_buffer_mins`, `get_coordinates` ve yalnız onların okuduğu veri (`_airport_buffers`, `CITY_COORDINATES`, `CITY_AIRPORTS`, ülke havalimanı listeleri, küme havalimanlarının `avg_hotel_try` alanı). Golden kasetlerde bu çağrıların kaydı yoktu.

---

## 13. Eşzamanlılık, güvenlik ve hata toleransı

- **Sunucu:** `ThreadingHTTPServer`; her istek kendi iş parçacığında. `daemon_threads=True`. `/api/trip-search` aynı anda tek arama yürütür; ikincisi beklemeden 429 alır (§3). Gezi formu mesajı `message` alanından gösterir; canlı uçuş sayfasındaki çok modlu bölüm 429'da bu mesajı yazar (diğer hatalarda eskisi gibi gizlenir).
- **Özdeş uçuş araması:** aynı anahtarlı eşzamanlı `search_flights` çağrıları tek sayfa yükler (§7.1, 1a).
- **Host ve Origin:** GET ve POST'ta `Host` yalnızca `localhost`, `127.0.0.1`, `TRAVELPLAN_HOST` veya `TRAVELPLAN_ALLOWED_HOSTS` içindeki bir ad olmalıdır (DNS rebinding). POST'ta `Origin` yoksa (aynı kaynak veya curl) ya da bu adlardan biri ve sunucunun portuysa kabul edilir.
- **Statik dosyalar:** yalnızca `STATIC_FILES` içindeki beş yol sunulur. Dizin geçişi yapılamaz.
- **Gövde:** en fazla 1 MB, JSON nesnesi olmalıdır.
- **Hata toleransı:** kaynak hataları (`find_ground`, uçuş araması, kur) çağıranı düşürmez. Her kaynak `None` veya boş liste döner ve bir uyarı eklenir.
- **Google durumu süreç genelinde:** `_blocked_until`, `_next_launch_at` ve tarayıcı işçisi sınıf düzeyindedir; tüm `GoogleFlightsProvider` örnekleri (sunucu ve daemon) aynı tarayıcıyı ve soğumayı paylaşır.
- **Telegram token:** `config.json` içinde düz metin; `GET /api/settings/telegram` yalnızca maskeli döner.
- **XSS:** arayüzde dış veriler `escapeHtml` ile yazılır.

---

## 14. Testler

- Çalıştırma: `python -m pytest -q` (`pytest.ini` içinde `testpaths = tests`); `python -m unittest discover tests` de çalışır (aşağıdaki izolasyon notuna bakın).
- `tests/conftest.py`: oturum başında `TRAVELPLAN_DB`, `TRAVELPLAN_SEARCH_LOG` geçici dizine yönlendirilir ve `TRAVELPLAN_NO_MIGRATE=1` ayarlanır. Her test kendi `travelplan.db` dosyasını kullanır (autouse fixture). Bu sayede `server_v2`'nin import sırasında oluşturduğu bileşenler gerçek veriye dokunmaz.
- Ağ çağrıları: Google Flights, RegioJet, FlixBus ve kur çağrıları stub'lanır (`mock.patch`). `tests/fixtures/` altında kayıtlı yanıtlar (Google kart JSON'ları, RegioJet ve FlixBus örnekleri, kur verisi) kullanılır.
- Örnek testler: `test_route_engine*.py` (motor kuralları, bütçe, DFS), `test_trip_planner.py`, `test_server_*.py` (HTTP doğrulama, güvenlik), `test_storage.py` (göç ve eşzamanlılık), `test_telegram_bot.py`, `test_daemon_filters.py`, `test_google_flights_health.py`, `test_resource_limits.py`, `test_city_centres_data.py` (veri dosyası), `test_unittest_isolation.py` (unittest izolasyonu).
- CI: `.github/workflows/tests.yml`; `push` yalnız `main`, `pull_request` dal filtresi olmadan (yığın PR'lar dahil her PR). `concurrency` grubu PR numarası (yoksa ref) başına tek çalışma bırakır; yeni commit eskisinin çalışmasını iptal eder. Python 3.12. İşler:
  - `lint` (Ubuntu): `ruff check .` (yalnız lint, biçimlendirme yok). Kurallar `ruff.toml`: `E9`, `F63`, `F7`, `F82` (sözdizimi, tanımsız ad) ve `F` ailesinin geri kalanı. Taban ya da dosya bazında istisna yok: her bulgu lint işini kırar. ruff sürüm aralığı `requirements.txt`'den okunur.
  - `test` (Ubuntu ve Windows): `requirements.txt` kurulur. Ubuntu'da ayrıca `python -m playwright install --with-deps chromium` çalışır ve testler `TRAVELPLAN_REQUIRE_BROWSER=1` ile, `pytest-cov` kapsamıyla koşar (`--cov=travel_engine --cov=server_v2 --cov-fail-under=88`; eşik, eklendiği gün ölçülen %90,62'nin tam kısmının 2 puan altı: gerileme kapısı). Kapsam tablosu iş özetine (`$GITHUB_STEP_SUMMARY`) yazılır, `coverage.xml` `coverage-xml` adlı artifact olarak yüklenir. Windows kapsamsız `python -m pytest -q` çalıştırır. Kapsam seçenekleri `pytest.ini`'de değildir; yerelde `python -m pytest -q` kapsamsız çalışır, kapsam için aynı `--cov` seçenekleri elle verilir.
- Tarayıcılı duman testi: `tests/test_browser_smoke.py`. Gerçek `server_v2` sunucusu (`ThreadingTravelPlanServer` + `TravelPlanAPIHandler`) rastgele boş portta bir iş parçacığında, conftest'in geçici veritabanıyla açılır. Uçuş ve kara sağlayıcıları `RecordReplay*Provider` (replay kipi, arkasında canlı sağlayıcı yok) ile `tests/golden/ath_prg` kayıtlarından beslenir; `TripPlanner` → `RouteEngine` gerçek kodla çalışır (`trip_planner.plan_trip`'i hazır sözlükle yamamak yerine bu seçildi: motor ve arayüzün işlediği gerçek sonuç biçimi, ör. `observed_at`'lı uçuş bacakları, yolda kalır). Kur `TRAVELPLAN_EUR_TRY` ile sabitlenir; test süresince süreçten loopback dışına açılan soket reddedilip kaydedilir ve deneme varsa test başarısız olur. Headless Chromium sayfayı açar, Gezi Planı formunu (Atina → Prag, 2026-11-12) doldurup gönderir; konsolda `error` ya da `pageerror` olmamalı, `#tripResults .tp-card` kartları görünmeli ve ilk kartta fiyat okunmalı. Sayfanın harici varlıkları (Google Fonts, Chart.js, Leaflet) `route` ile boş betik/stil olarak stub'lanır, diğer harici istekler iptal edilir. Bir render yardımcısındaki `ReferenceError` (Faz 0 `formatObservedAt` hatası) `runTripSearch` içinde yakalanıp `console.error` ile yazıldığı ve kartlar yerine `.tp-error` göründüğü için bu testte kırmızıya döner. Python `playwright` paketi ya da açılabilen bir Chromium yoksa test atlanır; `TRAVELPLAN_REQUIRE_BROWSER=1` (CI) atlamayı hataya çevirir. `PLAYWRIGHT_CHROMIUM_EXECUTABLE`, paket sürümüne uyan tarayıcı kurulu değilse belirli bir Chromium ikilisini gösterir.
- Kayıtlı rota testleri: `tests/test_golden_routes.py`, `tests/golden/` altındaki dört senaryonun kayıtlı yanıtlarını `replay.py` ile ağa çıkmadan oynatır; puan `tests/golden/baseline.json` altına düşerse test başarısız olur.
- Test izolasyonu (unittest dahil): `travel_engine/storage.py` içindeki `is_test_run()` test çalıştırmasını giriş noktasından algılar (`unittest` veya `pytest`). `TRAVELPLAN_DB` ayarlı değilse veritabanı süreç başına geçici bir dizinde olur (her JSON yolu için ayrı dosya), arama günlüğü `server_v2.py` tarafından geçici dosyaya yönlendirilir ve eski JSON göçü kapanır. `TRAVELPLAN_DB` açıkça verilirse koruma kapalıdır. `tests/test_unittest_isolation.py` bunu alt süreçlerde test eder.

---

## 15. Yeni koridor, şehir veya havalimanı eklemek

1. **Havalimanı:** `travel_engine/data/airports.csv` (OurAirports biçimi; `iata,name,city,country,lat,lon,size`). Şehir merkezi gerekiyorsa `city_centres.csv`.
   **Şehir adı ve yazımları:** yalnızca `airports.py` içindeki `CITY_NAMES` sözlüğüne kanonik İngilizce adla bir satır ekleyin (`"Vienna": _n("Viyana", "Wien")`: önce Türkçe ad, sonra diğer yazımlar). Havalimanının `airports.csv` belediye adı şehir adından farklıysa `_AIRPORT_MUNICIPALITY`'ye ekleyin (anahtar kanonik ad ya da tek bir yazım). Bir yazım tek bir şehre ait olmalı (`tests/test_place_names_unified.py` denetler). Sağlayıcı şehri kanonik addan farklı bir adla tanıyorsa yalnızca o sağlayıcının istisna tablosuna ekleyin: RegioJet `_REGIOJET_NAMES` (hizmet verdiği şehirler `_REGIOJET_CITIES`), FlixBus `_FLIXBUS_NAMES`, Trenitalia `_TRENITALIA_NAMES`, obilet `_INTERNATIONAL_SLUGS`, Google yedeği `_GOOGLE_PLACES`. Türkçe ya da yerel yazımı sağlayıcıya tekrar yazmayın. Google aktarma etiketi (`google_flights_provider.airport_city`) `_DERIVED_LAYOVER_AIRPORTS` için `airports.airport_city_name`'den türer; yalnızca `airports.csv` dışındaki havalimanları ve şehir adından farklı etiketler (`"Londra Heathrow"`, `"Köln"`) `_LAYOVER_LABEL_EXCEPTIONS`'ta kalır. Kara yolu ülke tespitinin yerel istisnaları `rail_bus_provider._LOCAL_PLACE_COUNTRIES`'tedir (yalnızca havalimanı ve şehir merkezi tablosunda olmayan yerler).
2. **Şehir kümesi (`GET /api/clusters` ve kara yolu katmanının küme verisi için):** `GeoClusterRegistry._bootstrap_clusters`. Rota motoru kümeleri kullanmaz.
3. **Canlı RegioJet şehri:** `search()` RegioJet konum listesindeki her şehri ve istasyonu çözer; Türkçe ad için yalnızca `_REGIOJET_CITIES`'e (ve gerekirse `_REGIOJET_NAMES`'e) ekleyin.
4. **Statik tablo:** `rail_bus_provider.py` içinde `_corridors` sözlüğüne `(ilk kalkış, aralık, süre, fiyat, operatör, mod)` ekleyin. Bu veri tahmini sayılır.
5. **FlixBus'ı kapatmak veya değiştirmek:** `server_v2.py` içindeki `RailBusProvider(...)` çağrısından `bus_provider=` argümanını çıkarın ya da başka bir sağlayıcı verin. Testler (`test_ground_sources.py`) bu düzeni kapsar.
6. **Yeni kara kaynağı:** `travel_engine/providers/` altında `GroundSource` sözleşmesine (`providers/base.py`, §5) uyan bir sınıf yazın: yeni ve tek bir `name` (bacaklardaki `source` değeri olur), hiç istisna fırlatmayan `can_resolve(place)`, `search(from_place, to_place, date_str, earliest_dep_time=None, *, from_coord=None, to_coord=None, max_results=6)` (`[]` sefer yok, `None` yanıt yok) ve istek atmayan `health_status()`. Ağ çağrısını kurucuda yapmayın. Sonra `server_v2.py` içindeki `RailBusProvider(...)` çağrısına `ground_sources=[YeniKaynak()]` ekleyin; kaynak Transitous'tan sonra sorulur, gün boyu önbelleğe alınır, `_merge_ground` ile birleşir ve `sources_health()`'te görünür. Testte ağa çıkmayın: `tests/test_provider_interface.py` içindeki sahte kaynak örneğini izleyin ve sınıfı oradaki uygunluk testlerine ekleyin. Kaynak sayfalı yanıt veriyorsa ya da koordinatla çözümleme yapıyorsa `rail_bus_provider._LIVE_SLOTS` içine yeni bir yuva eklemek gerekir.
7. Test: `python -m pytest -q`.
