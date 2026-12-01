# PowerGuard

Basit görsel güç tüketim izleyici + GPU güç-limiti koruyucusu.
Python 3 + tkinter ile yazıldı — **ek kurulum gerekmez** (numpy/psutil opsiyonel).

## Ne yapar

| Bölüm | Açıklama |
|---|---|
| **Canlı kartlar** | Toplam / GPU / CPU gücü (W), GPU sıcaklık, kullanım %, aktif limit |
| **Grafik** | 30 sn · 60 sn · 2 dk · 3 dk · 4 dk · 5 dk · 10 dk · 15 dk · 1 sa · 2 sa · 4 sa · 8 sa · 12 sa · 18 sa · 24 sa |
| **Hazır profiller** | Tek tıkla **Temkinli / Dengeli / Sadece izle** |
| **Koruma** | Toplam güç eşiği aşılırsa `nvidia-smi -pl` ile GPU limitini düşürür. **Süreç durmaz**, sadece yavaşlar. |
| **Geri yükleme** | Güç eşiğin altına inince (histerezis kadar) eski limit geri gelir. |
| **Süreç takibi** | GPU'yu en çok kullanan uygulamayı adı + PID ile gösterir. |
| **? Yardım** | Ayar yapmadan önce tüm mantığı anlatan pencere |

## Hazır profiller

| Profil | Eşik | Düşük limit | Bekleme | Geri yükleme | Histerezis | Sonuç |
|---|---|---|---|---|---|---|
| **Temkinli** | 210 W | 95 W | 3 sn | 60 sn | 20 W | En güvenli, üretim belirgin yavaş |
| **Dengeli** ⭐ | 230 W | 120 W | 5 sn | 30 sn | 20 W | Toplam ~183 W, makul hız |
| **Sadece izle** | — | — | — | — | — | Otomatik limit kapalı, sadece ölçüm/grafik |

## Çalıştırma

- **GPU** → `nvidia-smi` (güç, sıcaklık, kullanım, limit)
- **CPU** → Windows **Energy Meter / RAPL** sayacı (`typeperf`) — yönetici gerekmez
- **Ek (opsiyonel)** → LibreHardwareMonitor çalışıyorsa `http://127.0.0.1:8085/data.json`
  üzerinden CPU/GPU gücünü ondan okur (rozet: `LHM bağlı`)

> Toplam güç = GPU + CPU + **taban** (anakart/disk/fan tahmini, varsayılan 45 W).
> Masaüstünde gerçek "prizden çekilen" watt yazılımla okunamaz; kalibrasyon için
> `taban` değerini değiştirebilirsin.

## Çalıştırma

```
PowerGuard.bat        ← çift tıkla, UAC'de "Evet" (GPU limiti için gerekli)
```

veya:

```
python powerguard.py
```

Yönetici değilse program çalışır ama limit **uygulayamaz**; üstteki
"Yönetici olarak yeniden başlat" düğmesi UAC ister.

### Komut satırı

```
python powerguard.py --status          # anlık durum
python powerguard.py --set-limit 110   # limiti elle düşür (yönetici)
python powerguard.py --restore-limit   # varsayılan limite dön (yönetici)
python powerguard.py --selftest        # sensör testi
```

## Ayarlar (arayüzdeki alanlar)

| Alan | Varsayılan | Anlamı |
|---|---|---|
| Eşik (W) | 240 | Toplam güç bunu aşarsa müdahale |
| Düşük limit (W) | 110 | Aşılınca uygulanacak GPU limiti |
| Bekleme (sn) | 5 | Eşiğin üstünde bu kadar kalırsa müdahale |
| Geri yükleme (sn) | 20 | Eşiğin altında bu kadar kalırsa geri dön |
| Histerezis (W) | 25 | Titremeyi önlemek için ek pay |
| Otomatik limit | açık | Kapatırsan sadece izler |

Ayarlar `config.json` dosyasına kaydedilir.

## Bu makine için öneri

GTX 1070 (166 W varsayılan, min 75 W) + Ryzen 5 5500, tam yükte ~230–250 W:

- **Eşik 240 W**, **düşük limit 110 W** → ani çökme riskini düşürür, ComfyUI çalışmaya devam eder
- Daha muhafazakâr: eşik **220 W**, limit **95 W**

## Dosyalar

- `powerguard.py` — program
- `PowerGuard.bat` — yönetici olarak başlatıcı
- `config.json` — ayarlar (ilk çalıştırmada oluşur)
- `history.csv` — 26 saate kadar örnek geçmişi (grafikler buradan besleniyor)
- `events.log` — müdahale kayıtları
