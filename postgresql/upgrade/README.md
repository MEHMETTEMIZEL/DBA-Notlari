# PostgreSQL 15 → 18 Upgrade Hazırlığı

## 1. Hazırlık raporunu al (salt-okunur)

```bash
# Küme geneli + postgres veritabanı
psql -X -d postgres -f pg18_upgrade_readiness.sql > readiness_postgres.txt

# Bölüm 4-8 veritabanı bazlıdır: her uygulama DB'si için tekrarla
for db in $(psql -XAt -d postgres -c "select datname from pg_database where datallowconn and not datistemplate and datname <> 'postgres'"); do
  psql -X -d "$db" -f pg18_upgrade_readiness.sql > "readiness_${db}.txt"
done
```

> Çıktı dosyaları `.gitignore` kapsamında, repoya girmez. Hostname ve rol adı içerirler.

`sonuc` sütununda **AKSİYON** yazan her satır upgrade öncesi kapatılmalıdır.

## 2. PG18'de dikkat edilmesi gereken değişiklikler

| Konu | Ne değişti | Ne yapmalı |
|---|---|---|
| **Data checksums** | `initdb` artık checksum'ları varsayılan olarak **açık** kuruyor | Eski küme `off` ise yeni kümeyi `initdb --no-data-checksums` ile kur. Aksi halde `pg_upgrade --check` hata verir |
| **MD5 şifreler** | MD5 deprecated, uyarı üretir | Rolleri `scram-sha-256` ile yeniden şifrele, `pg_hba.conf`'u güncelle |
| **İstatistikler** | `pg_upgrade` artık planner istatistiklerini taşıyor | Upgrade sonrası tam `ANALYZE` yerine `vacuumdb --all --analyze-in-stages --missing-stats-only` yeterli olabilir (extended statistics taşınmaz) |
| **`--swap` modu** | `pg_upgrade --swap` yeni geldi | Büyük kümelerde `--link`/`--swap` ile kesinti süresi dakikalara iner. **Geri dönüş planını** buna göre yap |
| **Asenkron I/O** | Yeni `io_method` parametresi (varsayılan `worker`) | Test ortamında varsayılanla ölç, production'da değiştirmeden önce benchmark yap |
| **Logical slot'lar** | Slot taşıma sadece kaynak PG17+ ise çalışır | PG15'ten gelirken logical slot'ları ve subscriber'ları yeniden kur |
| **Kaldırılan parametreler** | PG16/17'de `vacuum_defer_cleanup_age`, `promote_trigger_file`, `old_snapshot_threshold`, `db_user_namespace` kaldırıldı; `force_parallel_mode` → `debug_parallel_query` | `postgresql.conf`'tan çıkar, yoksa PG18 açılmaz |

> Kaynak: PostgreSQL 16, 17 ve 18 sürüm notları. Upgrade öncesi resmi notları mutlaka okuyun: https://www.postgresql.org/docs/18/release-18.html

## 3. Test ortamında önerilen tatbikat

1. Test PG15 kümesinin anlık yedeğini al.
2. PG18 binary'lerini ayrı dizine kur, `initdb` yap (checksum ayarı eşleşecek şekilde).
3. `pg_upgrade --check` → sadece kontrol eder, hiçbir şeyi değiştirmez.
4. `pg_upgrade --link` (veya `--swap`) ile gerçek upgrade, **süreyi ölç**.
5. Eklentileri `ALTER EXTENSION ... UPDATE` ile güncelle, istatistikleri tamamla.
6. Uygulama smoke testi + Grafana'daki PostgreSQL dashboard'unda TPS / cache hit karşılaştırması.

Ölçtüğün süreler (kontrol süresi, upgrade süresi, kesinti süresi), production planında yöneticine sunacağın en güçlü argüman olacak.
