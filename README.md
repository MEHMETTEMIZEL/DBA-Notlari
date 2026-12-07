# dba-toolkit

Çoklu veritabanı ortamı (Couchbase, PostgreSQL, MySQL) için **bağımlılıksız, salt-okunur, kopyala-yapıştır** DBA araçları.

- **İndirme yok:** Python 3.6+ standart kütüphane, `psql` / `mysql` istemcisi ve düz metin dosyaları yeterli.
- **Salt-okunur:** Hiçbir script veritabanında ayar veya veri değiştirmez; önerileri siz uygularsınız.
- **Tek dosya:** Her script tek başına çalışır; GitHub'dan kopyalayıp sunucuya yapıştırmanız yeterli.

> Güvenlik ilkeleri için: [SECURITY.md](SECURITY.md)
>
> **`.py` dosyalarını açamıyorsanız:** tüm scriptlerin birebir `.txt` kopyaları [txt/](txt/) klasöründe.

## İçerik

### 1. Konfigürasyon danışmanları (skor + öneri + uygulanabilir komut)

| Script | Ne kontrol eder |
|---|---|
| [pg_config_advisor.py](postgresql/advisor/pg_config_advisor.py) | Bellek (shared_buffers, work_mem OOM riski), SSD planner ayarları, WAL/checkpoint (gerçek checkpoint istatistiğiyle), autovacuum, replication slot riski, loglama, güvenlik, OS (THP, swappiness, overcommit) |
| [mysql_config_advisor.py](mysql/advisor/mysql_config_advisor.py) | Buffer pool, tahmini bellek kullanımı, redo kapasitesi (saatlik yazmadan hesaplanır), tmp tablolar, thread/table cache, dayanıklılık, binlog/GTID, replika ayarları, MyISAM, güvenlik |
| [cb_config_advisor.py](couchbase/advisor/cb_config_advisor.py) | Node sağlığı, sürüm karışıklığı, servis quota/RAM oranı, MDS yerleşimi, rack awareness, auto-failover, bucket replika/doluluk, compaction, index replika, XDCR, TLS |

```bash
python3 pg_config_advisor.py                                  # DB sunucusunda, postgres kullanıcısıyla
python3 mysql_config_advisor.py --login-path=dba --format html -o mysql_rapor.html
CB_USERNAME=ro_admin python3 cb_config_advisor.py --url http://localhost:8091
```

Çıktı: **0-100 konfig skoru**, KRİTİK / UYARI / ÖNERİ seviyeli bulgular, her bulgu için gerekçe ve `ALTER SYSTEM` / `SET PERSIST` komutu. Formatlar: `text`, `md`, `html`, `json`.

**Uzaktan analiz:** `--dump-facts facts.json` ile sunucuda sadece veriyi toplayın, `--facts facts.json` ile masaüstünüzde rapor üretin.

### 2. Log raporları (tek dosyalık HTML, grafikli, internet gerektirmez)

| Script | Rapor bölümleri |
|---|---|
| [pg_log_report.py](postgresql/logs/pg_log_report.py) | **"Ne Yapmalı?" bölümü:** bulgulardan önceliklendirilmiş aksiyon listesi ve hazır komutlar. Kritik olaylar (OOM kill, crash recovery, disk dolu, wraparound), hata patlaması işaretli grafikler, yavaş sorgu ve hata kalıpları, **bloklayan/bekleyen sorgu çiftleri ve hot-row tespiti**, **vacuum'u engelleyen uzun transaction**, wraparound vacuum'ları, **rol bazlı work_mem önerisi**, **bağlantı sağlığı** (kısa oturumlar, kopmalar, timeout'lar), **kaba kuvvet girişimi tespiti** |
| [mysql_slowlog_report.py](mysql/logs/mysql_slowlog_report.py) | En çok zaman harcayan sorgu kalıpları (p95, kilit, pay), index adayları (taranan/dönen satır oranı), otomatik ipuçları (`LIKE '%..'`, `SELECT *`, WHERE'siz UPDATE), saatlik yoğunluk, DB/kullanıcı/host dağılımı |

```bash
python3 pg_log_report.py /var/lib/pgsql/15/data/log/postgresql-*.log -o pg_rapor.html
python3 mysql_slowlog_report.py /var/lib/mysql/*-slow.log --since "2026-11-30 08:00" -o slow_rapor.html
```

> Raporlar sorgu metni, kullanıcı ve host bilgisi içerir. `.gitignore` HTML dosyalarını repodan dışarıda tutar.

### 3. Grafana dashboard'ları (Prometheus)

| Dashboard | İçerik |
|---|---|
| [fleet-overview.json](grafana/dashboards/fleet-overview.json) | **Tüm veritabanları tek sayfada:** hedef envanteri ve DOWN olanlar, PostgreSQL / MySQL / MongoDB / Couchbase instance özet tabloları, Patroni leader durumu, failed systemd unit'leri, DOWN HAProxy sunucuları, en dolu diskler ve 24 saatte dolacak diskler |
| [postgresql-overview.json](grafana/dashboards/postgresql-overview.json) | Genel durum, pg_settings tablosu, trafik, I/O ve checkpoint, replikasyon/WAL/slot, vacuum-bloat-seq scan, wraparound, pg_stat_statements, **Patroni**, **HAProxy**, **OS**, **systemd/process** |
| [mysql-overview.json](grafana/dashboards/mysql-overview.json) | Genel durum, konfig tablosu, komutlar, tam tarama göstergeleri (handler, select_scan, full_join), InnoDB (row ops, redo, history list, wait_free), replikasyon, şema/tablo boyutları, **HAProxy**, **OS**, **systemd/process** |
| [mongodb-overview.json](grafana/dashboards/mongodb-overview.json) | Genel durum, opcounter ve gecikme, taranan/dönen oranı, global lock ve WiredTiger bilet/cache, replica set üye durumu, optime farkı, oplog penceresi, election'lar, dbstats, **HAProxy**, **OS**, **systemd/process** |
| [couchbase-overview.json](grafana/dashboards/couchbase-overview.json) | Küme, bucket performansı (resident ratio, bg fetch, cache miss, ejection, Temp OOM), XDCR, N1QL, Index, **OS**, **systemd/process** |

**Label modeli:** Her target'ta `cluster`, `role` (db / haproxy), `env`, `os`, `db_type`, `exporter`, `host` (IP) label'ları beklenir.

**Değişken zinciri (tüm dashboard'larda aynı):** `job → cluster → instance → host → database`
- DB metrikleri `job`, `cluster` ve `instance` ile filtrelenir.
- OS (node/windows exporter), systemd, process ve Patroni metrikleri **`host` label'ı** ile eşleşir, çünkü job'ları farklıdır.
- HAProxy metrikleri `cluster` + `role="haproxy"` ile eşleşir.
- `job` her dashboard'da kendi değeriyle açılır (`postgres`, `mysql`, `mongodb`, `couchbase`); job adınız farklıysa listeden seçin.
- Değişkenlerde **All**, Prometheus'taki her şey değil, sadece üstteki seçime uyan değerler demektir. Örneğin host=All, seçili job ve cluster'daki host'lar olur; başka cluster'ların OS metrikleri gelmez.
- `database` değişkeni PostgreSQL'de `datname`, MySQL'de `schema`, MongoDB'de `database`, Couchbase'de `bucket` label'ıdır.

**Exporter notları:**

| Kaynak | Gerekli / önerilen ayar |
|---|---|
| postgres_exporter | `--auto-discover-databases`. İsteğe bağlı collector'lar: `stat_statements`, `database_wraparound`, `wal`, `replication_slot` |
| mysqld_exporter | Şema paneli için `--collect.info_schema.tables`, history list için `--collect.info_schema.innodb_metrics` |
| mongodb_exporter (Percona) | Yeni (`mongodb_ss_*`, `mongodb_rs_*`) ve eski (`mongodb_mongod_*`) adların ikisi de desteklenir. dbstats paneli için `--collector.dbstats`; replikasyon gecikmesi ve oplog penceresi için `--compatible-mode` |
| HAProxy | HAProxy 2.x yerleşik `/metrics` veya eski haproxy_exporter (ikisi de desteklenir) |
| Patroni | Patroni REST API `/metrics` (2.1+) |
| systemd / process | prometheus-community systemd_exporter (veya node_exporter systemd collector), ncabatoff process-exporter |

**İçe aktarma:** GitHub'da JSON'u aç → **Copy raw file** → Grafana → *Dashboards → New → Import* → yapıştır → **Load** → Prometheus veri kaynağını seç. Dashboard'ların sağ üstündeki **DBA Dashboard'ları** menüsü, seçili değişkenleri koruyarak diğer dashboard'lara geçer.

### 4. Prometheus alert kuralları

[mysql.yml](prometheus/alerts/mysql.yml), [postgresql.yml](prometheus/alerts/postgresql.yml), [couchbase.yml](prometheus/alerts/couchbase.yml). Eşikler dashboard'larla uyumlu, açıklamalar Türkçe. Eklemeden önce `promtool check rules <dosya>` ile doğrulayın.

### 5. PostgreSQL 15 → 18 upgrade hazırlığı

[pg18_upgrade_readiness.sql](postgresql/upgrade/pg18_upgrade_readiness.sql) ve [rehber](postgresql/upgrade/README.md): checksum uyumu, MD5, collation, logical slot, kaldırılan parametreler, reg* kolonlar ve tatbikat adımları.

## Önerilen kullanım akışı

1. **Danışman** ile konfig skorunu çıkar → bulguları test ortamında uygula → skoru tekrar ölç.
2. Danışmanın önerdiği **log ayarlarını** aç (yavaş sorgu, kilit, checkpoint, temp file).
3. 1 hafta sonra **log raporu** ile en pahalı sorguları ve kritik olayları çıkar.
4. **Dashboard + alert**'lerle sürekli izle.

## Geliştirme

```bash
python3 tests/run_tests.py           # veritabanı gerektirmeyen duman testleri
python3 tools/build_dashboards.py mysql   # sadece verilen dashboard (postgresql, mongodb, couchbase, fleet, all)
python3 tools/sync_common.py         # scriptler arası ortak kodu senkronize et
python3 tools/export_txt.py          # txt/ klasöründeki kopyaları güncelle
```

## Bir panel "No data" gösteriyorsa

Metrik adları exporter sürümüne göre değişebilir. Grafana → **Explore** → metrik tarayıcısında arayın; farklıysa [tools/build_dashboards.py](tools/build_dashboards.py) içinde düzeltip yeniden üretin. Bazı paneller sadece belirli rollerde veri gösterir (replika gecikmesi replikada, rebalance orchestrator node'da).

## Yol haritası

- [x] MySQL / PostgreSQL / Couchbase dashboard'ları ve alert kuralları
- [x] Konfigürasyon danışmanları
- [x] PostgreSQL log ve MySQL slow log raporları
- [x] PG15 → PG18 upgrade hazırlık kontrolü
- [ ] Oracle / SQL Server / MongoDB danışman ve dashboard'ları
- [ ] Couchbase log analizi (ns_server, memcached, query logları)
- [ ] Türkçe runbook'lar (olay anında adım adım müdahale)
