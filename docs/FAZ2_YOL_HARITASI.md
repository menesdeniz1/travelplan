# Faz 2 Yol Haritası — Veri kaynağı

Yazım tarihi: 4 Aralık 2026. Üst belge: [ROADMAP_V3.md](ROADMAP_V3.md). Dayanak araştırma: [FAZ2_VERI_KAYNAKLARI.md](FAZ2_VERI_KAYNAKLARI.md) (rakamların kaynağı ve "doğrulanamadı" işaretleri orada; burada tekrar edilmez).

## Amaç

Tek soruya ölçülmüş bir cevap vermek: **TravelPlan, Google Flights kazıması olmadan, lisanslı kaynaklarla yeterince iyi rota bulabiliyor mu?**

- Evet ise ürün yönü B'ye (barındırılan niş ürün) geçer ve Faz 3 başlar.
- Hayır ise A'da (self-hosted açık kaynak araç) kalınır; Google katmanı insan hızında, tek kullanıcılı haliyle sürer.

Faz 2 bir deneme fazıdır. Varsayılan uçuş kaynağı faz boyunca Google olarak kalır; yeni kaynaklar bayrak arkasında eklenir ve hiçbir mevcut davranış değişmez.

## Neden şimdi

- Google 5 Aralık 2026'da projenin başsız tarayıcısına hiç uçuş sonucu vermedi (10 sayfalık deneme); 6 Aralık'taki gezi aramasında 20 uçuş aramasının 15'i yine hata verdi ve yan rota bulunamadı. Geçici olup olmadığı bilinmiyor.
- Google 4 Aralık 2026'da 2 sn aralıkla 10 sayfada engelledi; 5–6 sn aralıkta 33 sayfanın 7'si hata sayfasında bitti. Tek kullanıcıya yeter, çok kullanıcıya yetmez.
- Otomasyon izini gizlemek bot tespitini atlatmaktır; yapılmayacak. Kalıcı çözüm yalnız lisanslı kaynaktır.
- Faz 1 bitti: `FlightProvider` / `GroundSource` arayüzleri, `Money` (tutar + para birimi), kayıt/tekrar altyapısı ve USD/GBP dahil kur desteği hazır. Yeni kaynak eklemek artık motoru değiştirmeyi gerektirmiyor.

## Mimari hedef

```
arama ──► Travelpayouts Data API (önbellekli, ucuz, 600 istek/dk)
            │  aday eleme + takvim: ~20 uçuş sorgusunun hepsi buraya
            ▼
          en umut verici 2–5 uçuş bacağı
            │
            ▼
          Duffel (canlı, pahalı: ayda ~1500 ücretsiz sorgu, 10 istek/dk)
            │  yalnız bu adayların güncel fiyatı
            ▼
          sonuç kartı: fiyat "canlı doğrulandı" ya da "önbellekli, X saat önce"

kara yolu: RegioJet / FlixBus / Trenitalia / obilet (bugünkü gibi)
           + Transitous (A yolu)  |  kendi MOTIS kurulumu (B yolu)
```

İki kural motorun bugünkü disiplininden gelir ve bozulmaz:

1. **Bilinmeyen fiyat uydurulmaz.** Önbellekli fiyat kesin fiyat gibi gösterilmez; kartta kaynağı ve yaşı yazar.
2. **Kota sessizce aşılmaz.** Duffel bütçesi biterse doğrulama atlanır, kart "önbellekli" kalır ve kullanıcıya söylenir.

## Kapı (öneri — sahibin onayı gerekir)

Bugünkü tanım ("golden set ≥ %90") 4 senaryoda fiilen "4/4" demek ve birebir fiyat eşitliği arıyor; farklı satış kanalında bu gerçekçi değil. Önerilen tanım:

| Ölçüt | Eşik |
|---|---|
| Senaryo sayısı | 4 → **12** (aşağıdaki liste) |
| İsabet | Lisanslı zincirin en iyi toplamı ≤ aynı gün Google ile bulunan en iyi toplam × **1,03** |
| Skor | İsabet / senaryo ≥ **%90** → 12 senaryoda en az **11** |
| Kapsam | Hiçbir senaryoda "sonuç yok" (Google sonuç bulduysa) |
| Süre | Motor araması ortanca ≤ **3 dk** (bugünkü senkron üst sınır) |
| Kota | Bir motor araması ≤ **5** Duffel sorgusu |

Önerilen ek senaryolar (nişe göre: Türkiye çıkışlı Avrupa, Balkan kara geçişi, düşük maliyetli havayolu ağırlıklı):

| # | Rota | Neyi sınar |
|---|---|---|
| 5 | İstanbul → Berlin | Pegasus/AJet/SunExpress kapsamı (4 Aralık'ta canlı arandı) |
| 6 | İstanbul → Budapeşte | Wizz Air kapsamı |
| 7 | İzmir → Viyana | İstanbul dışı çıkış, aktarmalı |
| 8 | Ankara → Münih | AJet, aktarma merkezi |
| 9 | İstanbul → Selanik → Atina | Kara + uçuş zinciri |
| 10 | Sofya → Roma | Yan havalimanı (kara ile başka ülkeden uçuş) |
| 11 | Antalya → Amsterdam | Sezon dışı, charter ağırlıklı hat |
| 12 | İstanbul → Girit | Bölge grubu (`REGION_GROUPS`), ada |

**Karşılaştırma aynı gün yapılmalı.** Lisanslı kaynaklar geçmiş tarih için fiyat vermez ve fiyat gün içinde değişir; bu yüzden Google ve lisanslı kasetler aynı gün, aynı ileri tarihler için kaydedilir. Bu, Google tarafında bir kez canlı kayıt gerektirir (12 senaryo × ~20 sayfa ≈ 240 sayfa; 5–6 sn aralıkla ~25 dk, günlük 300 sayfa kotasının içinde). Sahip bu kayda "şimdilik hayır" dedi; **F2-7 bu onay gelmeden başlamaz**, öncesindeki her iş onaysız yürür.

## Sahibin yapacakları (kod yazılmadan önce)

Ayrıntı ve bağlantılar: [FAZ2_VERI_KAYNAKLARI.md](FAZ2_VERI_KAYNAKLARI.md), "Sahibin yapması gerekenler".

| # | İş | Neyi açar |
|---|---|---|
| S1 | Travelpayouts hesabı + Aviasales programı + API token | F2-2, F2-3 |
| S2 | Duffel hesabı; test ve canlı anahtar | F2-4 (test anahtarı), F2-7 (canlı anahtar) |
| S3 | Duffel panelinde Pegasus, SunExpress, AJet, Wizz Air, Ryanair, easyJet erişimini kontrol et | Senaryo 5, 6, 8'in anlamlı olup olmadığı |
| S4 | Kapı tanımını onayla ya da değiştir | F2-7, F2-9 |
| S5 | Google ile aynı gün canlı kayda onay | F2-7 |
| S6 | Duffel'a rezervasyonsuz ("yalnız fiyat gösterme") kullanımı yazılı sor | B yolunun hukuki zemini; cevap olumsuzsa F2-9'da B elenir |

Anahtarlar yalnız `.env` içinde durur (`TRAVELPAYOUTS_TOKEN`, `DUFFEL_API_KEY`); repoya, kasete, günlüğe ve sohbete yazılmaz.

## İş paketleri

Her paket ayrı PR. "Bitti" ölçütü komutla doğrulanır. Canlı ağ çağrısı yapan hiçbir test CI'a girmez; yeni sağlayıcıların testleri kayıtlı yanıtla çalışır.

### F2-1 Transitous `/api/v6/plan` geçişi (tamamlandı, 5 Aralık 2026)

Sonuç: plan ucu v6'ya geçti; canlı karşılaştırmada v1 `maxTransfers=1` ile yalnız aktarmasız, v6 tek aktarmalı yolculukları da döndürdü; yanıt alanları aynı; geocode yalnız v1'de var. Taban URL artık sürüm yolu içermiyor (`…/api`; eski `/v1` son eki kırpılır). Arayüz atıf bağlantısı yapılmadı, açık kaldı.

- **Ön koşul:** yok (hemen başlanabilir).
- **İçerik:** `transitous_provider.py` `/api/v1/plan` yerine `/api/v6/plan` kullanır; `maxTransfers` v3'ten beri "aktarma sayısı" anlamına gelir, gönderilen değer buna göre düzeltilir; polyline hassasiyeti farkı (v1: 7, v2+: 6) ele alınır. Arayüze transitous.org/sources atıf bağlantısı eklenir (yoksa).
- **Bitti:** `python -m pytest -q tests/test_transitous_provider.py` geçer; yeni test v6 yanıt örneğini (sahibin elle aldığı tek gerçek yanıt, `tests/fixtures/`) ayrıştırır ve tek aktarmalı yolculuğun düşmediğini gösterir; golden skor 0,75'in altına inmez.
- **Risk:** v6 yanıt şeması v1'den farklı alan adları taşıyabilir; gerçek yanıt olmadan yazılmaz.

### F2-2 Travelpayouts şema keşfi (spike)

- **Ön koşul:** S1.
- **İçerik:** `scripts/spikes/travelpayouts_probe.py`: tek rota, tek tarih, `prices_for_dates` ve `grouped_prices`; yanıtı (token'sız) `scripts/spikes/` altına yazar. Cevaplanacak sorular: `currency=try` çalışıyor mu; varış saati, süre, `link` alanı var mı; `grouped_prices` yaşıyor mu; hiç aranmamış rotada ne dönüyor.
- **Bitti:** bulgular [FAZ2_VERI_KAYNAKLARI.md](FAZ2_VERI_KAYNAKLARI.md) açık soru 2'ye "doğrulandı" olarak işlenir.
- **Karar noktası:** yanıtta kalkış saati yoksa Travelpayouts yalnız takvim/eleme kaynağı olur, kart üretmez (F2-3 buna göre daralır).

### F2-3 `TravelpayoutsProvider`

- **Ön koşul:** F2-2.
- **İçerik:** `travel_engine/providers/travelpayouts_provider.py`, `FlightProvider` sözleşmesi: `search_flights` ← `prices_for_dates` (tek yön), `get_calendar_prices` ← ay sorgusu, `health_status`, `stats`, `search_concurrency()`. Kart alanları Google kartıyla aynı adlarda; eksik olan (aktarma havalimanı, bagaj) `None` kalır, uydurulmaz. Fiyat `Money` olarak; TRY yoksa `fx` ile çevrilir. Kartta `source="travelpayouts"`, `price_status="cached"`, `observed_at` yanıtın bulunma zamanı. 429'da `X-Rate-Limit-Reset` kadar bekler; token yoksa sağlayıcı "yapılandırılmamış" der, istek atmaz.
- **Bitti:** `python -m pytest -q tests/test_travelpayouts_provider.py` (kayıtlı yanıtlarla: normal, boş, 429, token yok, bozuk JSON); `isinstance(provider, FlightProvider)` testi; `python -m ruff check .` temiz.

### F2-4 `DuffelProvider`

- **Ön koşul:** S2 (test anahtarı yeter).
- **İçerik:** `travel_engine/providers/duffel_provider.py`: `search_flights` ← `POST /air/offer_requests` (1 dilim, 1 yetişkin, `max_connections` ≤ 1, `supplier_timeout` HTTP zaman aşımının altında). `total_amount` + `total_currency` → `Money`. `search_concurrency()` = 1; süreç içi hız sınırlayıcı (10 istek / 60 sn, 429'da `ratelimit-reset`); **kalıcı aylık sayaç** (SQLite, takvim ayı başına): sınır varsayılan 1500, `TRAVELPLAN_DUFFEL_MONTHLY_LIMIT` ile düşürülebilir; sınır dolunca `[]` döner ve `stats()`'ta `refused` artar (Google bloğundaki uyarı yolunun aynısı). `get_calendar_prices` yok. Kartta `source="duffel"`, `price_status="live"`.
- **Bitti:** `python -m pytest -q tests/test_duffel_provider.py` (kayıtlı test modu yanıtı, hız sınırı, aylık sayaç ay dönümünde sıfırlanıyor, sınır dolunca istek atılmıyor); alan adları test modundan alınan gerçek yanıtla doğrulanıp araştırma belgesi açık soru 3'e işlenir.
- **Not:** test modunda yalnız "Duffel Airways" (ZZ) var; fiyat anlamsızdır, yalnız şema içindir.

### F2-5 Katmanlı sağlayıcı ve kaynak seçimi

- **Ön koşul:** F2-3, F2-4.
- **İçerik:** `TieredFlightProvider(prune=Travelpayouts, verify=Duffel)`: motorun tüm sorguları eleme kaynağına gider; arama sonunda en iyi seçeneklerde geçen en çok 5 uçuş bacağı canlı doğrulanır ve kart fiyatı güncellenir. Doğrulama farkı büyükse (ör. > %10) seçenekler yeniden sıralanır. `TRAVELPLAN_FLIGHT_SOURCE` = `google` (varsayılan) | `licensed`; `server_v2.py`, bot ve `golden_record.py` aynı fabrikayı kullanır. Kartta ve Telegram mesajında "önbellekli fiyat, N saat önce" / "canlı doğrulandı" ibaresi.
- **Tasarım sorusu (önce lead karar verir):** doğrulama motorun içinde mi (`options` aşamasından sonra bir adım) yoksa sağlayıcı sarmalayıcısında mı. Öneri: motorun sonunda ayrı adım; sağlayıcı "hangi adaylar en iyi" bilgisine sahip değil.
- **Bitti:** `python -m pytest -q tests/test_tiered_flights.py`: sahte iki kaynakla doğrulama sayısı ≤ 5, kota bitince kart "cached" kalıyor ve uyarı çıkıyor, varsayılan kaynakla tüm mevcut testler değişmeden geçiyor (`python -m pytest -q -p no:cacheprovider`).

### F2-6 MOTIS deneme kurulumu (ilk adım tamamlandı, 5 Aralık 2026)

Durum: Türkiye için kuruldu ve ölçüldü ([MOTIS_KURULUM.md](MOTIS_KURULUM.md)): içe aktarma 25 sn, tepe RAM 4,5 GB, disk 1,4 GB; TravelPlan yerel sunucudan TCDD seferlerini aldı. Bulgaristan ve Yunanistan da ayrı ayrı kuruldu ve ölçüldü; deneme sağlayıcıda iki açık buldu (otogar çapası, Türkçe şehir adları), ikisi de düzeltildi. Kalan: çok ülkeli harita birleştirme (WSL/Docker gerekir), hedef bölgenin tamamı, besleme lisans izinleri.

- **Ön koşul:** F2-1. F2-2…F2-5 ile paralel yürür (dosya çakışması yok).
- **İçerik:** `docs/MOTIS_KURULUM.md` + `scripts/motis/` (besleme listesi, indirme ve `motis config/import/server` adımları). Önce küçük bölge (Türkiye + Yunanistan + Bulgaristan), sonra hedef bölgenin tamamı. Ölçülecek: içe aktarma süresi, RAM tepe değeri, disk, `/plan` yanıt süresi. Her besleme için lisans ve ticari kullanım izni tabloya işlenir (ŽFBiH NC, BusOne ve Avusturya koşulları bilinen engel adayları).
- **Bitti:** `TRAVELPLAN_TRANSITOUS_URL=http://localhost:8080/api` ile elle bir arama sonuç döndürür; ölçümler belgeye yazılır; araştırma belgesi açık soru 5 kapanır.
- **Sınır:** Türkiye yerli otobüs firmaları, KTEL ve Bulgar şehirlerarası otobüsleri için besleme yok; obilet ve statik kaynaklar kalır. Faz 2'de bunlara çözüm aranmaz.

### F2-7 Aynı gün kayıt ve karşılaştırma

Önce yapılacaklar ([OPTIMIZASYON_YOL_HARITASI.md](OPTIMIZASYON_YOL_HARITASI.md)): O-1 (altın ölçüt; kapı bu ölçüte dayanıyor), O-2 (kota reddi görünür), O-4 (yanlış çözülen havalimanı) ve O-9 (ertelemeli kuyruk). **Dördünün de kodu tamamlandı** (5 Aralık 2026); O-9 anahtar arkasında ve varsayılan kapalı, kayıtta `TRAVELPLAN_DEFER_QUEUE=1` ile açılır. O-9'un yeniden kaydı bu kayıtla birleştirilir; böylece Google sayfası bir kez harcanır ve iki kaynak aynı algoritmayla karşılaştırılır.

- **Ön koşul:** F2-5, S2 (canlı anahtar), S3, S4, S5.
- **İçerik:** `scripts/golden_record.py --source google|licensed`; kasetler `tests/golden/<senaryo>/` ve `tests/golden/<senaryo>_licensed/`. `scripts/compare_sources.py` her senaryo için: iki kaynağın en iyi toplamı, fark (₺ ve %), isabet, süre, Duffel sorgu sayısı, Google'da olup lisanslıda olmayan havayolları. Çıktı `docs/FAZ2_KAPI_RAPORU.md`.
- **Kota hesabı:** 12 senaryo × ≤ 5 doğrulama = ≤ 60 Duffel sorgusu; iki tekrar için bile aylık 1500'ün %10'unun altında.
- **Bitti:** `python scripts/compare_sources.py` kayıtlı kasetlerden ağsız çalışır ve raporu üretir; `TRAVELPLAN_REPLAY_DIR` ile iki kaynağın da kaçak (`unrecorded_calls`) sayısı 0.

### F2-8 Kasetler yenilenince motor açıkları

- **Ön koşul:** F2-7 (yeni kasetler).
- **İçerik:** ROADMAP_V3 adım 7: kara + aktarma zincirinde ek adaylar (4a), ülke uçlarında aktarma merkezi (4b). Kapıyı etkilemez; yeni kasetler varken ucuzdur.
- **Bitti:** golden skor yeni tabanın altına inmez.

### F2-9 Kapı kararı

- **Ön koşul:** F2-6, F2-7, S6.
- **İçerik:** rapor üzerinden karar; `ROADMAP_V3.md` güncellenir.

| Sonuç | Karar |
|---|---|
| Kapı geçildi, Duffel kullanımı yazılı onaylı, MOTIS bölgesel donanımı makul | **B**: Faz 3 başlar; Google katmanı yalnız self-hosted kipte kalır |
| Skor geçti ama Duffel rezervasyonsuz kullanıma izin vermiyor | **A + affiliate**: Travelpayouts bağlantılı önbellekli fiyat ürünü değerlendirilir (Faz 5 fikri öne çekilir); canlı fiyat yok |
| Skor geçmedi | **A**: Google insan hızında kalır; Travelpayouts yalnız Google sayfa sayısını azaltan ön eleme olarak tutulur (ölçülen kazanç varsa) |

## Sıra ve süre

```
Hemen (anahtar gerekmez):  F2-1 ──► F2-6 (MOTIS, paralel)
S1 gelince:                F2-2 ──► F2-3 ─┐
S2 gelince:                F2-4 ──────────┴─► F2-5
S3+S4+S5 gelince:                              F2-7 ──► F2-8
S6 + rapor:                                    F2-9
```

| Hafta | İş |
|---|---|
| 1 | F2-1, F2-2, F2-3, F2-4 başlar; F2-6 küçük bölge |
| 2 | F2-4 biter, F2-5; F2-6 tam bölge ölçümü |
| 3 | F2-7, F2-8, F2-9 |

Kod süresi kaba tahminle 2–3 hafta; gerçek darboğaz sahibin adımları (hesap açılışı, Duffel yanıtı) ve aynı gün kayıt onayıdır.

## Maliyet

| Kalem | Beklenen |
|---|---|
| Travelpayouts Data API | Ücret anılmıyor; açık "ücretsiz" ifadesi doğrulanamadı (S1'de bakılır) |
| Duffel | Ayda 1500 sorguya kadar 0 $; kod sınırı aşmayı engeller. Aşılırsa 0,005 $/sorgu ve fesih riski |
| MOTIS | Deneme yerel makinede; B'ye geçilirse sunucu maliyeti F2-6 ölçümünden çıkar |
| Google | 240 sayfalık tek kayıt, mevcut kota içinde |

## Riskler

| Risk | Etki | Önlem |
|---|---|---|
| Travelpayouts kalkış saati/süre vermiyor | Kart üretilemez, zincir kurulamaz | F2-2 önce; olmazsa tüm adaylar Duffel'a gider → kota 20 sorgu/arama, ayda ~75 arama; kapının "kota" ölçütü düşer |
| Kimsenin aramadığı rota/tarihte önbellek boş | Niş Balkan rotalarında aday yok | Karşılaştırma raporunda "kapsam" ölçütü; boşsa doğrudan Duffel'a düşme (kotalı) |
| Wizz Air / AJet / Pegasus Duffel'da yok ya da eksik | Türkiye çıkışlı en ucuz seçenekler görünmez; kapı geçilmez | S3 kod yazılmadan önce; eksikse sonuç baştan bellidir, F2-4 küçültülür |
| Duffel rezervasyonsuz kullanımı sınırlar/fesheder | B yolu çöker | S6 yazılı cevap; aylık sayaç; karar tablosunda ayrı satır |
| 10 istek/dk ile arama süresi | 20 sorgu ≈ 2 dk | Yalnız ≤ 5 doğrulama; süre kapı ölçütü |
| Önbellekli fiyat ile canlı fiyat farkı | Yanlış sıralama, kullanıcı güveni | Fiyat durumu kartta; doğrulama sonrası yeniden sıralama; raporda fark dağılımı |
| MOTIS donanımı beklenenden büyük | B maliyeti | Küçük bölgeyle başla, ölç |
| GTFS besleme lisansları ticari kullanıma kapalı | B'de kapsam daralır | F2-6 lisans tablosu; yasaklı besleme B yapılandırmasından çıkar |
| Golden kayıt sırasında Google bloğu | Karşılaştırma yarım kalır | 5–6 sn aralık, tek oturum, kayıt kaldığı yerden sürer; blok olursa 15 dk bekle |
| Google başsız tarayıcıya sonuç vermiyor (5 Aralık 2026'da gözlendi, 6 Aralık'ta aramaların dörtte üçünde sürdü: aynı adres normal tarayıcıda çalışıyor, başsız Chromium'da sonuç bölümü hata veriyor; bkz. [OPTIMIZASYON_YOL_HARITASI.md](OPTIMIZASYON_YOL_HARITASI.md) O-8 deneme notu) | F2-7'nin aynı gün Google kaydı yapılamaz | Kayıttan önce tek sayfalık yoklama. Sürüyorsa kapı karşılaştırması Kasım kasetleriyle (aynı gün değil; fiyat farkı ayrı raporlanır) yapılır ya da kapı tanımı sahibiyle yeniden kararlaştırılır. Tarayıcıyı gizlemek seçenek değildir |

## Kapsam dışı

- Bot tespitini atlatma (otomasyon izini gizleme, marka/kullanıcı aracısı taklidi, vekil sunucu döndürme).
- Rezervasyon, ödeme, bilet satışı (Duffel sipariş uçları kullanılmaz).
- Hesap, çok kullanıcı, Postgres, iş kuyruğu (Faz 3).
- Arayüzün yeniden yazımı, çok dil (Faz 4). Faz 2'de arayüze yalnız fiyat durumu ibaresi ve atıf bağlantısı eklenir.
- Google sağlayıcısını kaldırmak. Faz 2 sonunda da varsayılan olarak durur; kaldırma kararı F2-9'un sonucuna bağlıdır.
- Testlerde ve CI'da canlı ağ çağrısı.

## Çalışma kuralları

ROADMAP_V3'teki kurallar geçerlidir. Faz 2'ye özgü ekler:

- Yeni sağlayıcı yanıtı, gerçek bir yanıt görülmeden ayrıştırılmaz; alan adı tahmin edilmez (F2-2 ve F2-4'ün ilk adımı gerçek yanıt almaktır).
- Kasetlere ve spike çıktılarına token, anahtar, `Authorization` başlığı yazılmaz; kayıt altyapısı bunu testle doğrular.
- Her PR varsayılan kaynakla (Google, tekrar kipinde) tüm mevcut testleri değiştirmeden geçirir.
- Kota tüketen her komut (`golden_record.py --source licensed`) çalışmadan önce kaç sorgu atacağını yazar.
