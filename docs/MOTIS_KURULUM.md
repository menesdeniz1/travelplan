# Kendi MOTIS kurulumu (deneme)

Yazım tarihi: 5 Aralık 2026. Faz 2 iş paketi F2-6 ([FAZ2_YOL_HARITASI.md](FAZ2_YOL_HARITASI.md)).

MOTIS, Transitous'un arkasındaki açık kaynak (MIT) toplu taşıma yönlendiricisidir. Transitous ticari kullanıma kapalı olduğu için barındırılan ürün (B yolu) kendi MOTIS'ini çalıştırmak zorunda. Bu belge ilk denemeyi anlatır: **Türkiye, tek makine, yalnız şehirlerarası tren ve otobüs**.

## Sonuç

- Kurulum çalışıyor: TravelPlan'ın `TransitousProvider`'ı hiçbir kod değişikliği olmadan yerel MOTIS'e bağlandı ve gerçek TCDD seferleri döndürdü.
- Türkiye için maliyet küçük: içe aktarma 25 sn, tepe RAM 4,5 GB, disk 1,4 GB, çalışan sunucu ~0,4 GB RAM.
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
```

- `all`: MOTIS sürümünü (`v2.11.4`, GitHub sürümündeki SHA-256 ile doğrulanır), Geofabrik'ten ülke haritasını ve `scripts/motis/regions.json`'daki GTFS beslemelerini indirir; `config.yml` yazar; `motis import` çalıştırıp süre, tepe RAM ve disk ölçer (`measure.json`).
- Her şey repo kökündeki `.motis/` altında durur (git'e girmez). Var olan dosya yeniden indirilmez; yenilemek için `--refresh`.
- Sunucu yalnız `127.0.0.1`'i dinler. MOTIS varsayılanı `0.0.0.0`'dır (ağdaki herkese açık); betik bunu bilerek değiştirir.
- Harita döşemeleri (tiles) kapalı: TravelPlan MOTIS'in haritasını göstermez, yalnız rota sorar.

Bölgeler: `tr` (denendi), `bg` ve `gr` (tanımlı, denenmedi).

## Ölçüm (Türkiye, 5 Aralık 2026)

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
| İstanbul → Sofya | 0 (Bulgaristan verisi yüklü değil; beklenen) |
| Antalya → İzmir | 0 (veri var, aşağıya bakın) |

Fiyat her seferde boş: GTFS'te fiyat yok, bugünkü Transitous davranışıyla aynı.

## Bulgular

1. **Harita olmadan koordinat çalışmıyor.** Yalnız tarifeyle kurulan sunucu durak kimliğiyle (`tcdd_98`) 6 sefer döndürdü; aynı durağın tam koordinatıyla 0. TravelPlan koordinat gönderdiği ve `/api/v1/geocode` kullandığı için sokak yönlendirme ve adres arama açık olmalı; ikisi de harita ister.

2. **Otogar şehir merkezinden uzaksa sonuç çıkmıyor.** Antalya → İzmir için FlixBus verisinde günde en az 3 doğrudan sefer var (otogar koordinatlarıyla sorulunca geliyor), ama TravelPlan 0 döndürdü. Neden: sağlayıcı her şehir için tek bir "istasyon çapası" seçiyor; İzmir'de bu Basmane garı oluyor, otogar oradan 7 km. Bu açık Transitous'ta da aynen var, MOTIS'e özgü değil. **Öneri (yapılmadı, davranış değişikliği):** sağlayıcı şehir başına iki çapa tutsun (gar ve otogar) ve ikisini de denesin.

3. **Sağlayıcının hız sınırı kendi sunucuna da uygulanıyor.** `min_interval_secs` varsayılanı 1 sn; kendi MOTIS'inde gereksiz. Denemede 0 verildi. **Öneri:** taban URL yerel/özel olduğunda aralık 0 olsun ya da ayrı bir ortam değişkeniyle ayarlansın.

4. **MOTIS tek harita dosyası alıyor.** Birden çok ülke için Geofabrik dosyaları önce birleştirilmeli (`osmium merge`). `osmium` Windows'ta hazır gelmiyor; Linux/WSL/Docker gerekir. Çok ülkeli denemenin önündeki tek gerçek engel bu.

5. **İçe aktarma beklenenden çok ucuz.** Tarife kısmı ihmal edilebilir; maliyetin tamamı haritadan geliyor ve harita boyutuyla orantılı görünüyor (656 MB → 4,5 GB RAM, 1,4 GB disk). Kaba tahmin: hedef bölgenin tamamı (Türkiye + Balkanlar + Orta Avrupa + İtalya, birkaç GB harita) tek bir orta boy sunucuya sığar. Bu bir tahmindir, ölçüm değil.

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

1. `bg` ve `gr` bölgelerini tek tek içe aktar, aynı tabloyu doldur (anahtar ya da onay gerektirmez; ~520 MB indirme).
2. Linux/WSL/Docker üzerinde üç ülke haritasını birleştir, sınır ötesi rotayı dene (İstanbul → Sofya, Sofya → Selanik).
3. Hedef bölgenin tamamını ölç; B yolu için sunucu boyutunu bu ölçümden çıkar.
4. Bulgular 2 ve 3'teki sağlayıcı değişikliklerine karar ver.
5. Besleme sahiplerinden ticari kullanım izinlerini sor (B kararından önce).
