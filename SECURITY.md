# Güvenlik İlkeleri

Bu repo, şirket ortamında **güvenlik onayına takılmadan** kullanılabilecek şekilde tasarlanır.

## Kurallar

1. **İndirme yok, bağımlılık yok.** İçerik sadece düz metindir: Grafana dashboard JSON, SQL, bash/Python (standart kütüphane). Binary, paket veya üçüncü parti kurulum gerektirmez.
2. **Önce salt-okunur.** Sorgular ve scriptler veritabanında hiçbir şeyi değiştirmez (`SELECT`, katalog/istatistik görünümleri, Prometheus sorguları).
3. **Şirket bilgisi repoya girmez.** Hostname, IP, kullanıcı adı, şifre, müşteri verisi, olay detayı ve ekran görüntüsü commit edilmez. Ortama özel ayarlar `*.local` dosyalarında tutulur (`.gitignore` kapsamında).
4. **Önce test ortamı.** Her içerik önce test ortamında denenir; production'a ancak sonra alınır.
5. **Okunabilirlik.** Her dosya kopyala-yapıştır öncesinde gözle incelenebilecek kadar sade tutulur.

## Commit öncesi kontrol

```bash
# IP adresi, şifre veya token benzeri ifade var mı?
git diff --cached | grep -nEi '([0-9]{1,3}\.){3}[0-9]{1,3}|password|passwd|secret|token|apikey'
```
