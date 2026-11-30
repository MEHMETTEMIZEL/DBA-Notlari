# dba-toolkit

Çoklu veritabanı ortamı (Couchbase, PostgreSQL, MySQL, Oracle, SQL Server, MongoDB) için **bağımlılıksız, salt-okunur, kopyala-yapıştır** DBA araçları.

> Güvenlik ilkeleri için: [SECURITY.md](SECURITY.md)

## İçerik

| Dosya | Ne işe yarar | Nasıl kullanılır |
|---|---|---|
| [grafana/dashboards/mysql-overview.json](grafana/dashboards/mysql-overview.json) | MySQL sağlık, trafik, InnoDB, replikasyon | Grafana → Import |
| [grafana/dashboards/postgresql-overview.json](grafana/dashboards/postgresql-overview.json) | PostgreSQL sağlık, trafik, replikasyon, vacuum/bloat | Grafana → Import |
| [grafana/dashboards/couchbase-overview.json](grafana/dashboards/couchbase-overview.json) | Couchbase 7.6 küme, bucket, XDCR, Query, Index | Grafana → Import |
| [postgresql/upgrade/pg18_upgrade_readiness.sql](postgresql/upgrade/pg18_upgrade_readiness.sql) | PG15 → PG18 upgrade öncesi engelleyici ve risk kontrolü | `psql -f` veya yapıştır |

## Grafana dashboard'unu içe aktarma (kopyala-yapıştır)

1. GitHub'da JSON dosyasını aç → sağ üstteki **Copy raw file** (📋) butonuna tıkla.
2. Grafana → **Dashboards → New → Import**.
3. JSON'u **"Import via dashboard JSON model"** kutusuna yapıştır → **Load**.
4. Klasör seç → **Import**.
5. Dashboard'un üstündeki **Veri kaynağı** listesinden Prometheus'u seç.

Her panelin sağ üstündeki **ⓘ** simgesinde panelin neyi gösterdiği ve hangi değerin alarm sebebi olduğu Türkçe yazılı.

## Gereksinimler

| Dashboard | Metrik kaynağı | Not |
|---|---|---|
| MySQL | [mysqld_exporter](https://github.com/prometheus/mysqld_exporter) | Varsayılan collector'lar yeterli (`global_status`, `global_variables`, `slave_status`) |
| PostgreSQL | [postgres_exporter](https://github.com/prometheus-community/postgres_exporter) | Dead tuple panellerinin tüm DB'leri göstermesi için `--auto-discover-databases`. Replication slot paneli için `replication_slot` collector'ı |
| Couchbase | Couchbase Server 7.x yerleşik endpoint (`:8091/metrics`) | Exporter gerekmez; Prometheus doğrudan Couchbase'i scrape eder |

### Bir panel "No data" gösteriyorsa

Metrik adları exporter sürümüne göre değişebilir. Grafana → **Explore** → metrik tarayıcısında panelin kullandığı metriği arayın (örn. `resident`, `slave_status`, `checkpoint`). Farklı bir adla geliyorsa [tools/build_dashboards.py](tools/build_dashboards.py) içinde düzeltip yeniden üretin:

```bash
python3 tools/build_dashboards.py
```

Bazı paneller sadece belirli rollerde veri gösterir (replika gecikmesi sadece replikalarda, rebalance sadece orchestrator node'da). Bu normaldir.

## Yol haritası

- [x] MySQL / PostgreSQL / Couchbase Grafana dashboard'ları
- [x] PG15 → PG18 upgrade hazırlık kontrolü
- [ ] Prometheus alert kuralları (dashboard'lardaki eşiklerle uyumlu)
- [ ] Oracle / SQL Server / MongoDB dashboard'ları
- [ ] Türkçe runbook'lar (olay anında adım adım müdahale)
