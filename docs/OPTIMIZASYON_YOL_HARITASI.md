# Optimizasyon Yol Haritası

Yazım tarihi: 5 Aralık 2026. Üst belge: [ROADMAP_V3.md](ROADMAP_V3.md). Faz 2 ile ilişkisi: [FAZ2_YOL_HARITASI.md](FAZ2_YOL_HARITASI.md).

Dayanak: projenin tamamı (veritabanı, işleyiş, RAM, disk, CPU, algoritma, ağ, arayüz, testler) ölçülerek denetlendi; denetim salt okuma ve ağsız yapıldı (kayıtlı kasetler, `scripts/bench_engine.py`, geçici veritabanı kopyaları). Bulgular ikinci bir turda tartışıldı; aşağıdaki liste o turun sonunda üzerinde uzlaşılan hâldir. Lead'in kodda ya da kasette kendisi doğruladığı bulgular **(doğrulandı)** diye işaretli; diğerleri denetimin ölçümüdür.

## Ana sonuç

Tek kullanıcılı kullanımda **veritabanı, disk, arayüz dosyaları ve JSON tarafında ölçülebilir bir sorun yok**. Kullanıcının beklediği sürenin neredeyse tamamı "Google bekleme süresi × sorgu sayısı"dır. Kazanç iki yerden gelir: sorgu sayısını azaltmak ve boşa giden ya da sessizce başarısız olan sorguları görünür kılmak.

| Ölçü | Değer |
|---|---|
| Boşta süreç belleği | 40 MB |
| `import server_v2` | 0,59 sn |
| Gerçek kasette motor CPU'su | Arama başına 0,1–0,25 sn, tepe 4–6,5 MB |
| Yapay yoğun veride motor (bench `cal` / `via`) | 26,4 sn / 12,8 sn; `via` tepe belleği 531 MB |
| Arama yanıtı | 84–88 KB (sıkıştırılsa 5,5 KB) |
| Veritabanları toplamı | 1,4 MB; boş sayfa yok |
| SQLite işlem maliyeti | Yazma 3,8 ms, okuma 1,4 ms; arama başına toplam < 1 sn |
| Test takımı | 74 sn; 19 sn'si beş testte |
| Depo (`.motis` hariç) | 22 MB |

## Durum (5 Aralık 2026 akşamı)

Onay ya da anahtar gerektirmeyen paketlerin tamamı yapıldı ve `main`'e birleşti. Her biri ayrı PR; önemli değişiklikler bağımsız incelemeden geçti ve incelemenin bulduğu hatalar birleştirmeden önce düzeltildi.

| # | Durum | PR | Ölçülen sonuç |
|---|---|---|---|
| O-1 | Bitti | 33 | Puan isabeti 4/4 (eski ölçütte 3/4); en ucuz isabeti 3/4, `lon_vie` farkı %4,42 ayrı alanda |
| O-2 | Bitti | 37 | Kota reddinde motorun harcadığı bütçe 20 → 0; ayrı kota uyarısı; takip durumu `quota`. Ret önceliğe göre sayılır (takibin reddi kullanıcı aramasını durdurmaz) |
| O-3 | Bitti | 39 | Üç eşzamanlı özdeş arama 3 → 1 kazıma; ikinci gezi araması beklemeden 429 "meşgul" |
| O-4 | Bitti | 37 | Kasetlerdeki üç yanlış ATH yanıtı `wrong_place`; kart döndüren diğer 89 kaset etkilenmez; önbelleğe yazılmaz |
| O-5 | Bitti | 39 | Adil takip sırası (art arda iki taramada ilk taranan hep değişir); sayaçlar açılışta günlükten dolar; yuva zaman aşımında birim iade edilir |
| O-6 | Bitti | 35 | Test takımı 74 sn → ~50 sn; obilet testleri 7,4 → 0,5 sn; yan havalimanı testi 11,4 → 0,4 sn; CI'da pip ve Playwright önbelleği |
| O-7 | Bitti | 34 | Beş önbellek 256 girişle sınırlı; kilit haritası kullanan kalmayınca boşalır |
| O-8 | Yapıldı, **sonuçsuz** | – | 10 sayfa: Google başsız tarayıcıya sonuç vermiyor; sorular yanıtsız (aşağıdaki deneme notu) |
| O-9 | Kod bitti, **varsayılan kapalı** | 40 | Anahtar: `TRAVELPLAN_DEFER_QUEUE=1`. Kasetlerde bütçe 20: denetimin saydığı boşa giden sorgular `ath_prg` 4 → 0, `ist_prg` 5 → 0, `lon_vie` 5 → 0; `lon_vie` en ucuzu bütçe 20'de bulunuyor (4950 → 4735). Varsayılanı açmak yeniden kayıt ister |
| O-10 | Bitti | 36, 38 | `lon_vie` takvim çağrısı 507 → 237; iki depoda WAL; takvim kaydı tek işlemde |

Hedeften sapmalar:

- **O-10:** takvim çağrısı ≤ 212 olmadı (237): bellek anahtarı `max_age_secs` içeriyor (budama ile sıralama farklı tazelik ister) ve yalnız boş takvim bellekte tutuluyor (dolu takvim aynı arama içinde değişebiliyor).
- **O-5:** sayaç doldurma bir alt sınırdır: yalnız Google Flights günlük satırları sayılır; Maps, Hotels ve hata sayfası yenilemeleri günlükte yok. Adil sıra bellekte tutulur, yeniden başlatmada kayıtlı sıradan başlar.
- **O-9:** varış ucu için erteleme kararı verilmiyor. Karar yalnız zincir aramasının zaten soracağı kara sorgularıyla veriliyor (ek Maps sayfası sıfır); varış ucunda iniş saati bilinmeden "bağlantı yok" kanıtlanamıyor.

### O-8 deneme notu (5 Aralık 2026, sahibin onayıyla, 10 sayfa)

**Sonuç: deneme sorularını yanıtlayamadı, ama daha önemli bir şey gösterdi: Google bugün projenin başsız tarayıcısına uçuş sonucu vermiyor.**

| # | Sorgu (tarih) | Araç | Sayfa | Sonuç |
|---|---|---|---|---|
| 1 | `ATH` → `BER` (20 Ocak 2027) | sağlayıcı | 2 | `error`, 0 kart |
| 2 | `İstanbul` → `ATH` | sağlayıcı | 2 | `empty_page`, 0 kart |
| 3 | `ATH Athens` → `BER Berlin` ("kod + ad") | sağlayıcı | 1 | `empty_page`, 0 kart |
| 4 | `İstanbul` → `ATH Athens` | sağlayıcı | 1 | `empty_page`, 0 kart |
| 5 | `Istanbul` → `Prague` (22 Aralık 2026; bilinen iyi sorgu) | sağlayıcı | 2 | `error`, 0 kart |
| 6 | 5 ile aynı adres | normal tarayıcı (uygulama içi) | 1 | **10 sonuç**, SAW–PRG kartları |
| 7 | 5 ile aynı adres | başsız Chromium, sağlayıcının başlatma ayarlarıyla | 1 | Sayfa açılıyor, sorgu çözülüyor (başlık "İstanbul - Prag"), sonuç bölümü: "Hiçbir sonuç yok. Maalesef bir sorun oluştu. Yeniden yükle" |

- Aynı adres, aynı makine, aynı dakikalar: normal tarayıcı sonuç alıyor, başsız tarayıcı (kullanıcı aracısında `HeadlessChrome`) almıyor. Yanıt HTTP 200; engel sayfası ya da doğrulama istemi yok, yalnız sonuç bölümü hata veriyor.
- Sorgu biçimi (`?q=one-way flights from … to … on …`) çalışıyor; sorun sorgu metninde değil.
- "ATH" çözülmesi ve takvim penceresi soruları **yanıtsız kaldı**: hiçbir sayfa kart ya da takvim döndürmedi.
- Tek günlük gözlem; geçici olup olmadığı bilinmiyor. Kasetler 12–14 Kasım'da aynı yöntemle kaydedilmişti.
- **Yapılmadı ve yapılmayacak:** başsız tarayıcıyı gizlemek (kullanıcı aracısını değiştirmek, `webdriver` izini silmek, vekil sunucu). Bu, projenin "bot algılamadan kaçınma yok" kuralına aykırı.

Ne anlama geliyor:

1. Canlı uçuş araması (arayüz, Telegram, takip) şu an büyük olasılıkla boş dönüyor. Sağlayıcı bunu `error`/`empty_page` olarak kaydediyor; ardışık hatalarda sağlık uyarısı çıkar.
2. Canlı yeniden kayıt (O-9'u varsayılan açmak, F2-7'nin Google tarafı) bu durum sürdükçe yapılamaz.
3. Faz 2'nin lisanslı kaynaklara (Travelpayouts + Duffel) geçişi artık bir iyileştirme değil, uçuş verisinin tek sürdürülebilir yolu. Kapı karşılaştırmasının Google tarafı için eldeki tek veri Kasım kasetleri.
4. Sonraki adım için öneri: birkaç gün sonra tek sayfalık bir yoklama (durum geçici mi); o sırada anahtarlar hazırsa doğrudan F2-2'ye geçmek.

Ham çıktılar depoda değil (geçici klasör); tablo onların özetidir.

### 6 Aralık canlı senaryo denemesi (sahibin isteğiyle, tek gezi araması)

Atina → Prag, kalkış 26 veya 27 Ocak 2027, varış en geç 28 Ocak 12:00, tek girişli Schengen, kabin bagajı, yan rotalar açık, `TRAVELPLAN_HOTELS=1`. Arama 310 sn sürdü; 34 Google sayfası, 4 Google Haritalar sayfası.

- **Google kısmen yanıt verdi:** 20 uçuş aramasının 5'i sonuç döndü (`ATH→PRG` iki tarih, `ATH→SOF`, `ATH→OTP`, `CIA→PRG`); 15'i `error`, 0 kart (5 Aralık'taki gibi sonuç bölümü hatası). Bütün yan varış adaylarına (`BER`, `VIE`, `BTS`, `KTW`, `KRK`) giden aramalar hata verdi.
- **Sonuç:** 20 seçeneğin hepsi `ATH→PRG` uçuşu; yan rota yok. Schengen kuralı 16 zinciri eledi (ör. Belgrad aktarmalı en ucuz kart). En iyi seçenek 27 Ocak SKY express 08:15–09:55, bilet 4.273 ₺; bagaj ve transfer dahil 5.815 ₺.
- **Aynı senaryonun dış bir araçla karşılaştırması** aynı uçuşu ve aynı bilet fiyatını buldu; ayrıca Viyana + FlixBus yan rotasını getirdi ve toplamı yaklaşık 21 € düşük hesapladı. Fark bizim tahminlerimizden geliyor (aşağıda "Açık kalan").
- Durum geçici mi bilinmiyor; lisanslı kaynak gerekliliği (madde 3 yukarıda) geçerli.

### O-9'u varsayılan açmadan önce (yeniden kayıtta bakılacaklar)

1. Anahtar açıkken altın test kasetlerle geçmiyor: sıra değişince kasette olmayan uçuş sorguları çıkıyor (`ath_prg` kaçak 110 → 124). Skor ve en ucuz isabeti 4/4, ama öne geçen sorguların çoğu boş döndüğü için bütçe 40'taki gerçek fayda ölçülemiyor.
2. `ist_prg`'deki 55 "kara bağlantısı yok" ertelemesi büyük olasılıkla kaset artefaktı: yeniden oynatma anahtarı en erken kalkış saatini içermiyor ve İstanbul çıkışlı kara yanıtları yalnız 18:00 sonrası seferleri taşıyor. Canlıda gündüz seferi dönüyor mu bakılmalı.
3. Londra çıkışlı kara yanıtları kasette 0 sefer (Açık soru 2); `lon_vie` ertelemeleri buna dayanıyor.
4. Canlı izlerde `defer_ground_unused` 0 mı, `deferred_pruned` ne sıklıkta, `best_score` süresi (yoğun yapay veride anahtar açıkken `auto1` 1,0 → 2,8 sn).
5. `DEFER_BOUND_MARGIN` (1,3) kalibre edilmedi; kasetlerde yalnız `ath_prg`'de tetikleniyor.

### İşler sırasında bulunan küçükler

Yapıldı (PR 42–44 ve sonrası):

- FlixBus şehir ve Trenitalia istasyon önbellekleri 1024 girişle sınırlandı.
- `ObiletFromPrices.reset_shared_state()` paylaşılan nesneyi yerinde temizliyor; sıfırlamadan sonra iki Obilet sağlayıcısı aynı hız sınırını paylaşmayı sürdürüyor (yalnız testlerden çağrılıyordu).
- `ARCHITECTURE.md` §7.1 madde 6 koda göre düzeltildi (hata sayfası yenilemesi bir kota birimi alır).
- Alt modül içe aktarma testi süreçleri eşzamanlı başlatıyor (~4,5 sn → < 1 sn); O-6'nın "3 sn üstü test yok" hedefi artık tutuyor.
- `TRAVELPLAN_TRANSITOUS_MIN_INTERVAL`: kendi MOTIS sunucusu için istek aralığı (0 geçerli); `api.transitous.org` için 1 sn'nin altına inmez ([MOTIS_KURULUM.md](MOTIS_KURULUM.md) Bulgu 3).
- Arayüzde Transitous veri kaynağı atfı ve bağlantısı (Faz 1 açığı 9).
- Transitous'tan gelen tren/otobüs bacağında "Transitous" kaynak etiketi (`groundSourceTag`).
- **Zincir kuralı hatası:** otomatik kipte motor, varış tarafındaki yan aday havalimanına uçakla inip aynı havalimanından yeniden uçan rotayı (ör. Prag → Bratislava → Viyana) kurmuyordu; planlama ise bu bağlantılar için ertesi gün sorguları atıyor, sonuçları kullanılamıyordu. Düzeltildi: kalışı olmayan yan varış adayında 180 dk kuralıyla devam uçuşu kurulur; bu yoldan kurulan zincir daha önce geçtiği havalimanına yeniden inemez. Altın skorlar ve bench ilk seçenekleri aynı; canlı veride kaç ek seçenek getirdiği kasetlerle ölçülemedi (kasetlerde ertesi gün kaydı yok).

Açık kalan:

- Replay anahtarı `earliest_dep_time` içermiyor (yukarıdaki 2. madde); sonraki kayıtta eklenmesi değerlendirilmeli.
- Yan varış adayından hedefe **aynı gün** uçuş araması planlanmıyor (yalnız ertesi gün); aynı gün bağlantısı, aday aynı zamanda kalkış tarafı adayıysa bulunuyor. Plana eklemek bütçe harcar; canlı izlerle karar verilmeli.
- Sabit duraklı (via) kipte yan giriş adayından kalkan uçuş zincire giremiyor; plan böyle bir arama yapmadığı için bugün etkisi yok.

6 Aralık senaryo karşılaştırmasından (doğrulanmadı, kaynaktan bakılmalı):

- Havalimanı transfer tablosu kaba: Atina'da 24 saat çalışan X95 otobüsü (≈5,50 €) yok, metro ≈10 € ve metro kapalıyken taksi seçiliyor; Prag'da otobüs + metro bileti (46 CZK) yerine ≈3 € tahmin.
- Kabin bagajı tahmini, bileti kabin valizini içeren tarifelerde (dış araç SKY express'in en düşük tarifesinde 8 kg dahil diyor) bagajı ikinci kez ekliyor olabilir.
- Varış yerinde konaklama yok: son saatten önce varılınca o gecenin konaklaması isteğe bağlı olarak eklenebilir (bugün yalnız yoldaki gece beklemesi otelli).
- Uçuş bilet bağlantısı yalnız Google Flights aramasını açıyor.

## Bulgular

### Doğruluk ve görünürlük (hız değil, yanlış sonuç)

1. **Google kotası bitince arama sessizce boş dönüyor (doğrulandı).** Sağlayıcı kota reddinde boş liste döndürüyor (`google_flights_provider.py`, durum `budget_exhausted`); bu durum hata sayılmıyor, "engellendi" uyarısı da çıkmıyor. Motor boş listeyi "uçuş yok" sayıyor ve reddedilen her sorguyu kendi bütçesinden de düşüyor. Çevrimdışı denemede: 20 ret, 0 seçenek ve kullanıcıya "Arama bütçesi doldu… bütçeyi artırın" + "Hiçbir uçuş bulunamadı" mesajı; yani kotayı daha da zorlayacak yanlış bir öneri. Saatlik tavan 60 sayfa: bir saatte üç tek yön arama tavanı doldurur. Takipte durum `no_results` olur, bildirim gitmez. Faz 2'nin "kota sessizce aşılmaz" ilkesine de aykırı.

2. **"ATH" bazı aramalarda Belçika'ya çözülüyor (doğrulandı).** Kasetlerde `ATH → BER` iki ayrı kayıtta 13/13 ve 8/8 kart Brüksel → Berlin; `İstanbul → ATH` 12/12 kart Brüksel/Charleroi. Olası neden: Ath, Brüksel yakınında bir kasaba. Hata koda değil çifte bağlı: ATH'li 17 kaydın 14'ü doğru. Diğer 45 kodda yanlış kart yok (1554 kartın 33'ü, tamamı ATH). Yanlış kartlar gösterilmiyor ama sayfa harcanıyor ve Atina aktarması o çiftlerde çalışmıyor.

3. **Aynı arama eşzamanlı gelirse tekilleştirilmiyor (doğrulandı).** Önbellek denetimi ile kazıma arasında, süren aramaya katılma yok; taklit kazımayla üç eşzamanlı özdeş çağrı üç kazıma yaptı. İki sekme, arama sürerken sayfa yenileme ya da arayüz aramasıyla takip taramasının çakışması aynı sayfayı yeniden yükletir. `/api/trip-search` için sunucuda "meşgul" koruması yok (Telegram botunda var). Sunucu çok iş parçacıklı; arama sırasında diğer isteklere cevap veriyor, orada sorun yok.

4. **Altın ölçüt iki farklı şeyi karşılaştırıyor.** `lon_vie`'nin "kaçması" budama hatası değil: test, bütçe 20'nin puana göre ilk üçündeki en ucuzu, bütçe 40'ın ilk onundaki en ucuzla karşılaştırıyor. Bütçe 40 kendi ilk üçüyle de aynı ölçütü geçemiyor. Tutarlı ölçütte "puan isabeti" tutuyor; "en ucuz" ölçüsünde gerçek bir fark kalıyor (4950 ₺ ve 4735 ₺, %4,5; gereken sorgu kuyrukta 39. sırada). İkisi ayrı raporlanmalı. Faz 2 kapısı bu ölçüte dayandığı için önce bu düzelmeli.

### Sorgu bütçesi (asıl hız kazancı)

5. **Bütçenin beşte biri atlanabilecek sorgulara gidiyor.** Bütçe 20 ile üç senaryoda 60 sorgunun 12'si kesin, 14'ü olası biçimde boşa gitti; gösterilen ilk on seçeneğe yalnız 12 sorgu katkı verdi. İki kalıp:
   - Aktarmanın ilk bacağı boş ya da çok pahalı çıktıktan sonra ikinci bacağı yine aranıyor (`ath_prg` 4, `ist_prg` 3–5 sorgu).
   - Yakın yan havalimanına, oraya kara bağlantısı olup olmadığına bakılmadan uçuş sorgusu harcanıyor (`lon_vie` 5 sorgu). Uzak adaylarda bu denetim var, yakınlarda yok.

   Sıralama sezgisi iyi: en iyi sonuç 1–4. sorguda, ilk üç en geç 8. sorguda bulunuyor. Sorun kuyruğun arama başlamadan sabitlenmesi; sonuçlar geldikçe yeniden değerlendirilmiyor.

6. **Takip taramaları her seferinde sıfırdan keşif yapıyor.** Uçuş önbelleği 45 dk, tarama aralığı 6 saat: taramalar arası yeniden kullanım yok. Gezi takibi tarama başına 20 (dönüşlü 40), klasik takip 7 (dönüşlü 13) sayfa harcıyor; arka plan tavanı günde 210, saatte 42. Takipler hep aynı sırayla tarandığı için kota bitince hep aynıları aç kalıyor. Bütçe sayaçları yalnız bellekte: yeniden başlatmada sıfırlanıyor, günlük 300 aşılabiliyor.

### Kaynak kullanımı (bugün etkisi küçük)

7. **Sınırsız bellek içi önbellekler.** FlixBus, Trenitalia, canlı tren, obilet seferleri, oteller ve kara sorgusu kilit haritasında boyut sınırı yok; süre denetimi yalnız aynı anahtar yeniden okunursa yapılıyor. Haftalarca açık kalan süreçte onlarca MB büyüme bekleniyor (hesap; canlı ölçülmedi). `transitous_provider`'daki 256 girişlik sınır deseni örnek.

8. **Motorun en kötü durumu yalnız yapay veride pahalı.** Bench'te `cal` 26 sn (takvim budaması her seferinde tam arama yapıyor), `via` 13 sn ve 531 MB. Gerçek kasette aynı adımlar 0,02–0,25 sn. En yavaş test (12 sn) aynı yoldan geçiyor. Ucuz kısım: kara seferlerinde "sonraki kalkışlar" listesinin her sefer için baştan kurulması (karesel).

9. **Testler.** 74 sn'nin 12 sn'si tek testte, 7 sn'si obilet testlerindeki gerçek beklemelerde. CI'da pip ve Playwright önbelleği yok.

## İş paketleri

Her paket ayrı PR; "bitti" ölçütü komutla doğrulanır. Sıra önemlidir.

| # | Paket | Bitti ölçütü | Efor | Faz 2 kapısına göre |
|---|---|---|---|---|
| O-1 | Altın ölçütü düzelt: iki bütçede aynı küme; "puan isabeti" ve "en ucuz isabeti" ayrı raporlanır | `python -m pytest tests/test_golden_routes.py` geçer; kaset dosyaları değişmez; `baseline.json`'da `lon_vie` puan isabeti doğru, en ucuz farkı ayrı alanda | S | Önce |
| O-2 | Kota reddini görünür yap: sağlayıcı reddi ayrı durum olarak bildirir; motor ilk rette planı durdurur ve kendi bütçesinden düşmez; sonuçta kota uyarısı çıkar; takip durumu kota olur | Yeni test (bütçe yöneticisi reddeder): uyarıda kota metni var, "bütçeyi artırın" yok, motorun kullandığı bütçe ≤ 1, takip durumu `no_results` değil | S | Önce |
| O-3 | Özdeş uçuş aramasını tekilleştir; yuva alındıktan sonra önbelleğe yeniden bak; `/api/trip-search` için tek arama kilidi | Yeni test: üç eşzamanlı özdeş çağrı → 1 kazıma (bugün 3); arama sürerken ikinci istek anında "meşgul" | S | Önce |
| O-4 | Yanlış çözülmeyi sonuçtan algıla: kartların çoğu istenen havalimanında değilse durum "yanlış çözüldü"; önbelleğe "ok" yazılmaz, "uçuş yok" sayılmaz | Yeni test: kasetlerdeki üç yanlış yanıt bu durumu üretir, 14 doğru ATH yanıtı etkilenmez | S | Önce |
| O-5 | Takip, ucuz kısım: adil sıra; sayaçları açılışta `google_page_loads_since` ile doldur; bütçe birimini tarayıcı yuvası alındıktan sonra harca | Yeni testler: yeniden başlatma sonrası sayaç günlükle eşleşir; yuva zaman aşımında birim harcanmaz; art arda iki taramada ilk taranan takip değişir | S | Önce |
| O-6 | Test ve CI hijyeni; kara seferlerinde "sonraki kalkışlar" için ikili arama | `python -m pytest -q --durations=10`: 3 sn üstü test yok, toplam ≤ 60 sn; `python scripts/bench_engine.py --scenario via` sonuçları `--compare` ile aynı | S | Bağımsız |
| O-7 | Sınırsız önbelleklere boyut sınırı; kilit haritası temizliği | Yeni test: 2000 farklı anahtar sonrası her önbelleğin boyutu ≤ sınır | S | Bağımsız |
| O-8 | Canlı deneme (~10 sayfa, **sahibin onayıyla**): "kod + ad" sorgu biçimi doğru çözülüyor mu; okunan takvim aranan ayı içeriyor mu | Deneme notu: `ATH → BER`, `İstanbul → ATH` ve üç denetim çifti doğru havalimanında; takvim penceresi kayıtlı | S | Önce |
| O-9 | Ertelemeli kuyruk: yan aday için önce kara sorgusu; aktarmanın ikinci bacağı ilk bacak ulaşılabilir ve ucuzsa. **Erteleme, budama değil**: bütçe kalırsa yine aranır. Kaynak bağımsız iki yardımcıyla (`reachable`, `lower_bound`) | Altın test yeni ölçütle geçer; bütçe 20'de ertelenebilir sorgu: `ath_prg` 0 (bugün 4), `lon_vie` 0 (bugün 5), `ist_prg` ≤ 2 | M + yeniden kayıt | F2-7 kaydıyla birlikte |
| O-10 | Küçükler: arama içi takvim belleği; `/api/live-flights` takvim kaydı tek işlemde; `SearchLog` ve `ObservationStore` için WAL + 10 sn bekleme | İzde takvim çağrısı ≤ farklı anahtar sayısı (`lon_vie`: 507 → ≤ 212); iki dosyada `journal_mode = wal` | S | Fark etmez |

### Kararlar

- **O-9'un yeri:** Faz 2'nin aynı gün karşılaştırma kaydından (F2-7) önce yapılır ve yeniden kaydı o kayıtla birleştirilir. Böylece Google sayfası bir kez harcanır ve iki kaynak aynı algoritmayla karşılaştırılır. F2-7 gibi O-9'un yeniden kaydı da sahibin canlı kayıt onayını bekler; kodu ondan önce yazılabilir.
- **O-9 Faz 2'de boşa gitmez:** Google ile tam değer üretir. Travelpayouts ile sorgu tasarrufu önemsizleşir ama aynı "ulaşılabilir mi, alt sınırı en iyiyi geçiyor mu" sorusu Duffel'da doğrulanacak en çok beş bacağı seçerken de gerekir.
- **O-4 ve O-8 ayrı:** sonuçtan algılama çevrimdışı test edilir ve hemen yapılır; sorgu biçimini değiştirmek canlı deneme ister.

### Koşula bağlı işler (şimdi yapılmaz)

| İş | Ne zaman |
|---|---|
| Takvim budamasında erken duran arama (bench `cal` 26 sn → ≤ 6 sn) | Canlı arama izlerinde `best_score` evresi > 2 sn görülürse |
| Zincir aramasında baskınlık budaması ve tembel seçenek kurma (bench `via` ≤ 4 sn, < 200 MB) | Canlı izlerde `dfs` evresi > 2 sn ya da `truncated = true` görülürse |
| Takip için yeniden fiyatlama kipi (günde 80 sayfa yerine ~35) | Faz 2 kapı kararından sonra; A yolu çıkarsa ya da Google katmanı kalırsa |

İzler zaten kaydediliyor (`search_runs.trace`); tetikleyiciyi görmek için yeni kod gerekmez.

### Yalnız barındırılan ürün olursa (Faz 3)

| # | İş | Bitti ölçütü |
|---|---|---|
| F-1 | Aramayı arka plan işine al: iş kimliği, ilerleme, iptal, kullanıcı başına bütçe | İstek < 1 sn'de iş kimliği döner; iptal edilen iş sonraki sayfayı yüklemez |
| F-2 | Eşzamanlı arama tavanı | N+1. arama kuyruğa girer ya da 429 alır |
| F-3 | Statik sunum: sıkıştırma, ETag, CDN bağımlılıklarını yerelleştirme, `defer` | `app.js` sıkıştırılmış ≤ 50 KB; ikinci istekte 304 |
| F-4 | Yanıtı incelt (yinelenen seçenekleri dizinle göster) | Yanıt ≤ 50 KB (bugün 84–88 KB) |
| F-5 | Chromium bellek ölçümü ve sunucu boyutlandırma | Canlı 50 aramada tepe bellek raporu |
| F-6 | Çok süreçli SQLite gözden geçirmesi | Çakışma testi kilit hatası üretmez |

## Yapılmayacaklar

Ölçüldü ve bu ölçekte değmediği görüldü:

- **Eşzamansız web çatısına geçmek.** Süre Google hız sınırında; çatı değişikliği saniye kazandırmaz. Faz 3'te iş kuyruğuyla birlikte düşünülür.
- **Google aralığını kısaltmak ya da tarayıcı sayısını artırmak.** En büyük süre kalemi bu, ama engellenme riski bilinçli tercih.
- **Kalıcı SQLite bağlantısı, bağlantı havuzu, `synchronous=NORMAL`.** 3,8 ms → 0,04 ms ölçüldü, ama arama başına toplam veritabanı süresi 1 sn'nin altında.
- **Postgres, VACUUM zamanlaması, ek indeksler.** Toplam veri 1,4 MB.
- **`app.js`'i bölmek, küçültmek, paketlemek.** Yerelde 260 KB milisaniyeler sürer.
- **Daha hızlı JSON kitaplığı.** 87 KB yanıt 0,5 ms'de serileşiyor.
- **Playwright'ı geç yüklemek.** 0,59 sn'lik açılışın 0,12 sn'si; süreç günde bir kez açılıyor.
- **"Son N sorguda iyileşme yoksa dur" kuralı.** Cazip, ama `ath_prg`'de ilk üçü 28. sorgu, `lon_vie`'de en ucuzu 39. sorgu getirdi; sonuç kaçırır.
- **Günlük döndürme, arama günlüğü budaması, fiyat geçmişi temizliği.** Yılda birkaç MB.

## Açık sorular

1. **`ist_prg` kasetindeki sekiz dolu takvimin hiçbiri aranan tarihi içermiyor** (aranan 13 Kasım; takvimler 1 Aralık – 31 Ocak). Sayfadaki takvim başka ayları gösteriyorsa arama başına ~2 sn'lik takvim okuması o arama için değer üretmiyor. O-8'deki canlı bakışa bağlı.
2. **Londra çıkışlı tüm kara yanıtları kasette 0 sefer.** Gerçek durum mu, kayıt anında kara kaynaklarının Londra'yı çözememesi mi bilinmiyor; O-9'un yan aday kazancının büyüklüğünü etkiler.
3. **"Kod + ad" sorgu biçiminin Google'da doğru çözüldüğü gösterilmedi.** Yalnız ad kullanmak, çok havalimanlı şehirde tek havalimanı kesinliğini (CIA, BGY, STN) kaybettirir.
4. **Ölçülemeyenler:** canlı sayfa yükleme süresi, kara kaynaklarının yanıt süreleri, Chromium'un belleği, tarayıcıda arayüz çizim süresi, CI süreleri. Hepsi canlı çalıştırma ister.
5. **Bir kararsız test:** 5 Aralık'taki tam koşulardan birinde tek bir test bir kez kırıldı, sonraki beş koşuda tekrarlanmadı; hangisi olduğu yakalanamadı. Paketler sırasında yapılan yirmiden fazla tam koşuda (yerel ve CI) yeniden görülmedi.
