# Kendi MOTIS kurulumu (deneme)

Yazım tarihi: 5 Aralık 2026. Faz 2 iş paketi F2-6 ([FAZ2_YOL_HARITASI.md](FAZ2_YOL_HARITASI.md)).

MOTIS, Transitous'un arkasındaki açık kaynak (MIT) toplu taşıma yönlendiricisidir. Transitous ticari kullanıma kapalı olduğu için barındırılan ürün (B yolu) kendi MOTIS'ini çalıştırmak zorunda. Bu belge ilk denemeleri anlatır: **Türkiye, Bulgaristan ve Yunanistan ayrı ayrı; tek makine; yalnız şehirlerarası tren ve otobüs**.

## Sonuç

- Kurulum çalışıyor: TravelPlan'ın `TransitousProvider`'ı hiçbir kod değişikliği olmadan yerel MOTIS'e bağlandı ve gerçek TCDD seferleri döndürdü.
- Maliyet küçük: Türkiye için içe aktarma 25 sn, tepe RAM 4,5 GB, disk 1,4 GB, çalışan sunucu ~0,4 GB RAM; Bulgaristan ve Yunanistan daha da küçük (aşağıda).
- Deneme sağlayıcıda üç gerçek açık buldu, üçü de düzeltildi: otogarı gardan uzak şehirler, sunucunun tanımadığı Türkçe şehir adları ve başka alfabeyle yazılmış durak adları (Bulgular 2, 5 ve 7).
- Harita (OpenStreetMap) zorunlu: harita olmadan sunucu koordinatla gelen isteğe sonuç vermiyor, TravelPlan da hep koordinat gönderiyor.
- Tek hedefli bölge (Türkiye + Balkanlar + Orta Avrupa + İtalya) henüz ölçülmedi; önündeki engel donanım değil, birden çok ülke haritasını tek dosyada birleştirmek.

## Nasıl çalıştırılır

```
python scripts/motis/motis_setup.py all   --region tr
python scripts/motis/motis_setup.py serve --region tr
```

Sonra TravelPlan'ı başlatırken:

```
TRAVELPLAN_TRANSITOUS=1
TRAVELPLAN_TRANSITOUS_URL=http://127.0.0.1:8080/api
TRAVELPLAN_TRANSITOUS_MIN_INTERVAL=0
```

`TRAVELPLAN_TRANSITOUS_MIN_INTERVAL` istekler arası en kısa beklemedir (saniye, ondalıklı; `0` beklemeyi kaldırır). Verilmezse 1 sn. Geçersiz ya da negatif değer 1 sn'ye döner ve uyarı yazılır. Taban adres herkese açık `api.transitous.org` iken 1 sn'nin altına inilmez (daha küçük değer 1 sn sayılır, uyarı yazılır). Sağlayıcı kurulurken okunur.

- `all`: MOTIS sürümünü (`v2.11.4`, GitHub sürümündeki SHA-256 ile doğrulanır), Geofabrik'ten ülke haritasını ve `scripts/motis/regions.json`'daki GTFS beslemelerini indirir; `config.yml` yazar; `motis import` çalıştırıp süre, tepe RAM ve disk ölçer (`measure.json`).
- Her şey repo kökündeki `.motis/` altında durur (git'e girmez). Var olan dosya yeniden indirilmez; yenilemek için `--refresh`.
- Sunucu yalnız `127.0.0.1`'i dinler. MOTIS varsayılanı `0.0.0.0`'dır (ağdaki herkese açık); betik bunu bilerek değiştirir.
- Harita döşemeleri (tiles) kapalı: TravelPlan MOTIS'in haritasını göstermez, yalnız rota sorar.

Bölgeler: `tr`, `bg`, `gr` (üçü de denendi; her biri ayrı sunucu, aynı anda yalnız biri çalışır).

## Ölçüm (5 Aralık 2026)

| Bölge | Harita | Besleme | İçe aktarma | Tepe RAM | Disk | Sunucu RAM |
|---|---|---|---|---|---|---|
| Türkiye | 656 MB | TCDD + FlixBus Türkiye (8,8 MB) | 25 sn | 4,5 GB | 1,4 GB | 0,42 GB |
| Yunanistan | 344 MB | Hellenic Train (2,6 MB) | 13 sn | 3,3 GB | 0,78 GB | 0,21 GB |
| Bulgaristan | 179 MB | BDZ (3,4 MB) | 8 sn | 2,0 GB | 0,34 GB | 0,14 GB |

Üç ölçüm de haritayla kabaca orantılı: harita GB'ı başına ~7 GB tepe RAM, ~2 GB disk, ~40 sn. Ayrıntı (Türkiye):

Makine: Windows 11, 16 çekirdek, 31 GB RAM.

| Girdi | Boyut |
|---|---|
| Türkiye haritası (Geofabrik `turkey-latest.osm.pbf`) | 656 MB |
| TCDD GTFS | 0,06 MB (621 durak) |
| FlixBus Türkiye GTFS | 8,7 MB (342 durak) |

| Ölçü | Değer |
|---|---|
| İçe aktarma süresi | 25 sn |
| İçe aktarmada tepe RAM | 4,5 GB |
| Üretilen veri dizini | 1,4 GB |
| Çalışan sunucunun RAM'i (9 arama sonrası) | 0,42 GB |
| Yalnız tarife (haritasız) içe aktarma | < 1 sn, 21 MB |
| Plan isteği yanıt süresi | 4–45 ms (ilk istek ~100 ms) |

TravelPlan üzerinden (`TransitousProvider.search`, 15 Aralık 2026):

| Rota | Sonuç |
|---|---|
| Ankara → İstanbul | 3 sefer (YHT, 05:54–10:08 vb.) |
| İstanbul → Ankara | 3 sefer |
| Ankara → Konya | 3 sefer |
| Eskişehir → İstanbul | 3 sefer |
| İzmir → Ankara | 3 sefer (13–14 saat) |
| İstanbul → Edirne | 1 sefer |
| Ankara → Kars | 2 sefer (Doğu Ekspresi) |
| İstanbul → Sofya | 0 (sınır ötesi; tek ülkelik sunucuda beklenen) |
| Antalya → İzmir | ilk denemede 0, düzeltmeden sonra 3 sefer (Bulgu 2) |
| Antalya → Ankara, Bodrum → İstanbul, Trabzon → Ankara, Bursa → İzmir | 3'er otobüs seferi (FlixBus Türkiye) |

Bulgaristan (BDZ) ve Yunanistan (Hellenic Train), Türkçe adlarla:

| Rota | Sonuç |
|---|---|
| Sofya → Plovdiv / Varna / Burgas / Ruse | 3'er sefer (ilk denemede 0; Bulgu 5) |
| Plovdiv → Burgas | 3 sefer |
| Atina ⇄ Selanik | 2'şer sefer (ilk denemede 0; Bulgu 5) |
| Atina → Larissa, Larissa → Selanik | 2 ve 3 sefer (ilk denemede 0; Bulgu 7) |
| Atina → Patras, Selanik → Dedeağaç | 0 (nedeni doğrulanmadı) |

Fiyat her seferde boş: GTFS'te fiyat yok, bugünkü Transitous davranışıyla aynı.

## Bulgular

1. **Harita olmadan koordinat çalışmıyor.** Yalnız tarifeyle kurulan sunucu durak kimliğiyle (`tcdd_98`) 6 sefer döndürdü; aynı durağın tam koordinatıyla 0. TravelPlan koordinat gönderdiği ve `/api/v1/geocode` kullandığı için sokak yönlendirme ve adres arama açık olmalı; ikisi de harita ister.

2. **Otogar şehir merkezinden uzaksa sonuç çıkmıyor.** Antalya → İzmir için FlixBus verisinde günde en az 3 doğrudan sefer var (otogar koordinatlarıyla sorulunca geliyor), ama TravelPlan 0 döndürdü. Neden: sağlayıcı her şehir için tek bir "istasyon çapası" seçiyor; İzmir'de bu Basmane garı oluyor, otogar oradan 7 km. Bu açık Transitous'ta da aynen vardı, MOTIS'e özgü değil. **Düzeltildi:** ilk arama boş dönerse sağlayıcı aramayı bir kez de otogarlar arasında yineliyor (ilk çapadan en az 1 km uzaktaki otobüs durağı). Sınırı: ilk arama tren bulduysa otobüsler ayrıca aranmaz; ek istek yalnız boş aramalarda atılır.

3. **Sağlayıcının hız sınırı kendi sunucuna da uygulanıyor.** `min_interval_secs` varsayılanı 1 sn; kendi MOTIS'inde gereksiz. Denemede 0 verildi. **Çözüldü:** `TRAVELPLAN_TRANSITOUS_MIN_INTERVAL` ortam değişkeni eklendi (bkz. "Nasıl çalıştırılır"). Verilmezse davranış aynı (1 sn); taban adrese göre otomatik sıfırlama yapılmaz; `api.transitous.org` için 1 sn alt sınır korunur.

4. **MOTIS tek harita dosyası alıyor.** Birden çok ülke için Geofabrik dosyaları önce birleştirilmeli (`osmium merge`). `osmium` Windows'ta hazır gelmiyor; Linux/WSL/Docker gerekir. Çok ülkeli denemenin önündeki tek gerçek engel bu.

5. **Sunucu yalnız verisindeki adları tanıyor.** Bulgaristan sunucusu "Sofya" için durak bulamadı, "Sofia" için garı buldu; arama şehir merkezinden (gara 1,7 km) başladı ve boş döndü. **Düzeltildi:** bir ad çapa vermezse şehrin bilinen diğer yazımları (`airports.city_spellings`) sırayla deneniyor; sonuç 30 gün önbellekte.

6. **İçe aktarma beklenenden çok ucuz.** Tarife kısmı ihmal edilebilir; maliyetin tamamı haritadan geliyor ve harita boyutuyla orantılı görünüyor (656 MB → 4,5 GB RAM, 1,4 GB disk). Kaba tahmin: hedef bölgenin tamamı (Türkiye + Balkanlar + Orta Avrupa + İtalya, birkaç GB harita) tek bir orta boy sunucuya sığar. Bu bir tahmindir, ölçüm değil.

7. **Yunan alfabesiyle yazılmış durak adları bulunamıyordu.** Hellenic Train beslemesinde durak adları yalnız Yunan alfabesiyle ("Λάρισα", "Αλεξανδρούπολη"); Latin harfli hiçbir yazım durak bulamıyor, arama şehir merkezinden başlayıp boş dönüyordu. **Düzeltildi:** hiçbir yazım çapa vermezse sağlayıcı şehir merkezinin çevresindeki (8 km) durakları `/api/v1/map/stops` ucundan alıp en önemli garı, yoksa en önemli şehirlerarası otobüs durağını seçiyor. Atina → Larissa ve Larissa → Selanik artık sefer döndürüyor. Ayrıca feribot iskelesi artık çapa seçilmiyor (Patras'ta oluyordu). Selanik → Dedeağaç ve Atina → Patras hâlâ boş; nedeni doğrulanmadı (beslemede o hatta sefer olmayabilir).

## Lisans durumu (yalnız denenen bölge)

| Besleme | Kaynak | Lisans | Ticari kullanım |
|---|---|---|---|
| TCDD | Topluluk üretimi (`yasinkaraaslan/tcdd-gtfs`) | MIT (dönüştürme aracı ve çıktı için) | Verinin asıl sahibi TCDD; TCDD'nin izni **doğrulanmadı** |
| FlixBus Türkiye | Operatörün kendi sunucusu | Belirtilmemiş | **Doğrulanmadı**; FlixBus'a sorulmalı |
| Harita | OpenStreetMap (Geofabrik) | ODbL | Serbest; atıf zorunlu |

B yoluna geçmeden önce her beslemenin sahibinden yazılı izin ya da açık lisans gerekir. Deneme kişisel ve ticari olmayan kullanımdır.

## Kapsam boşlukları

Bu kurulumla da kapanmayanlar (besleme yok): Türkiye'nin yerli otobüs firmalarının çoğu (FlixBus/Kamil Koç dışında), Yunanistan KTEL, Bulgaristan şehirlerarası otobüsleri. Obilet ve statik kaynaklar bu yüzden kalır.

## Sıradaki adımlar

1. ~~`bg` ve `gr` bölgelerini tek tek içe aktar.~~ Yapıldı.
2. Linux/WSL/Docker üzerinde üç ülke haritasını birleştir, sınır ötesi rotayı dene (İstanbul → Sofya, Sofya → Selanik). Bu makinede WSL, Docker ve `osmium` yok; kurulmaları gerekir.
3. Hedef bölgenin tamamını ölç; B yolu için sunucu boyutunu bu ölçümden çıkar.
4. Yunanistan'da boş kalan iki rotanın nedenini beslemeden doğrula.
5. Besleme sahiplerinden ticari kullanım izinlerini sor (B kararından önce).
