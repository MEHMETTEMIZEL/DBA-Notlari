#!/usr/bin/env python3
"""Grafana dashboard JSON üreticisi (sadece standart kütüphane).

Kullanım:  python3 tools/build_dashboards.py
Çıktı:     grafana/dashboards/*.json

JSON'ları elle düzenlemek yerine bu dosyayı düzenleyip yeniden üretin; böylece
tüm dashboard'lar aynı yapıda ve tutarlı kalır.
"""
import json
import os

DS = {"type": "prometheus", "uid": "${datasource}"}
RATE = "$__rate_interval"


# --------------------------------------------------------------------------- #
# Yardımcılar
# --------------------------------------------------------------------------- #
def steps(*pairs):
    """steps(("green", None), ("red", 80)) -> Grafana threshold yapısı."""
    return {"mode": "absolute",
            "steps": [{"color": c, "value": v} for c, v in pairs]}


def vmap(mapping):
    """{0: ("DOWN", "red"), 1: ("UP", "green")} -> Grafana value mapping."""
    opts = {}
    for i, (val, (text, color)) in enumerate(mapping.items()):
        opts[str(val)] = {"text": text, "color": color, "index": i}
    return [{"type": "value", "options": opts}]


UP_MAP = vmap({0: ("DOWN", "red"), 1: ("UP", "green")})
RUN_MAP = vmap({0: ("DURDU", "red"), 1: ("Çalışıyor", "green")})


class Board:
    def __init__(self, uid, title, tags, description, subs):
        self.uid, self.title, self.tags, self.description = uid, title, tags, description
        self.subs = subs          # ifade içindeki @X kısaltmalarını açar
        self.panels, self.variables = [], []
        self.x = self.y = self.row_h = 0
        self._id = 0

    # --- yerleşim ---------------------------------------------------------- #
    def _nid(self):
        self._id += 1
        return self._id

    def _newline(self):
        if self.x > 0:
            self.y += self.row_h
        self.x = self.row_h = 0

    def _place(self, w, h):
        if self.x + w > 24:
            self._newline()
        pos = {"h": h, "w": w, "x": self.x, "y": self.y}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def _expr(self, e):
        for k, v in self.subs.items():
            e = e.replace(k, v)
        return e.replace("[RATE]", "[" + RATE + "]")

    def _targets(self, targets, instant=False):
        out = []
        for i, t in enumerate(targets):
            expr, legend = (t, "") if isinstance(t, str) else t
            out.append({"datasource": DS, "expr": self._expr(expr),
                        "legendFormat": legend, "refId": chr(65 + i),
                        "range": not instant, "instant": instant})
        return out

    # --- paneller ---------------------------------------------------------- #
    def row(self, title):
        self._newline()
        self.panels.append({"type": "row", "title": title, "collapsed": False,
                            "id": self._nid(), "panels": [],
                            "gridPos": {"h": 1, "w": 24, "x": 0, "y": self.y}})
        self.y += 1

    def stat(self, title, expr, unit="short", w=4, h=4, desc="",
             th=None, mappings=None, decimals=None, color_mode="background"):
        self.panels.append({
            "type": "stat", "title": title, "description": desc, "id": self._nid(),
            "datasource": DS, "gridPos": self._place(w, h),
            "targets": self._targets([expr]),
            "fieldConfig": {"defaults": {
                "unit": unit, "decimals": decimals, "mappings": mappings or [],
                "thresholds": th or steps(("blue", None)),
                "color": {"mode": "thresholds"}}, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": color_mode, "graphMode": "area",
                        "textMode": "auto", "justifyMode": "auto", "orientation": "auto"},
        })

    def ts(self, title, targets, unit="short", w=12, h=8, desc="",
           th=None, minv=None, maxv=None, stack=False):
        custom = {"drawStyle": "line", "lineWidth": 1, "fillOpacity": 10,
                  "showPoints": "never", "spanNulls": False,
                  "stacking": {"mode": "normal" if stack else "none", "group": "A"},
                  "thresholdsStyle": {"mode": "dashed" if th else "off"}}
        self.panels.append({
            "type": "timeseries", "title": title, "description": desc, "id": self._nid(),
            "datasource": DS, "gridPos": self._place(w, h),
            "targets": self._targets(targets),
            "fieldConfig": {"defaults": {
                "unit": unit, "min": minv, "max": maxv, "custom": custom,
                "thresholds": th or steps(("green", None)),
                "color": {"mode": "palette-classic"}}, "overrides": []},
            "options": {"legend": {"displayMode": "table", "placement": "bottom",
                                   "calcs": ["lastNotNull", "max"], "showLegend": True},
                        "tooltip": {"mode": "multi", "sort": "desc"}},
        })

    def bars(self, title, expr, legend, unit="short", w=12, h=9, desc="", th=None):
        self.panels.append({
            "type": "bargauge", "title": title, "description": desc, "id": self._nid(),
            "datasource": DS, "gridPos": self._place(w, h),
            "targets": self._targets([(expr, legend)], instant=True),
            "fieldConfig": {"defaults": {"unit": unit, "min": 0,
                                         "thresholds": th or steps(("green", None)),
                                         "color": {"mode": "thresholds"}}, "overrides": []},
            "options": {"orientation": "horizontal", "displayMode": "gradient",
                        "showUnfilled": True, "valueMode": "color",
                        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
        })

    # --- değişkenler ------------------------------------------------------- #
    def var_datasource(self):
        self.variables.append({"name": "datasource", "label": "Veri kaynağı",
                               "type": "datasource", "query": "prometheus",
                               "current": {}, "hide": 0, "refresh": 1,
                               "regex": "", "options": [], "includeAll": False, "multi": False})

    def var_query(self, name, label, query, regex=""):
        self.variables.append({
            "name": name, "label": label, "type": "query", "datasource": DS,
            "query": query, "definition": query, "regex": regex,
            "refresh": 2, "sort": 1, "hide": 0,
            "includeAll": True, "multi": True, "allValue": ".*",
            "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
            "options": []})

    def dump(self, path):
        board = {
            "id": None, "uid": self.uid, "title": self.title, "tags": self.tags,
            "description": self.description, "editable": True, "graphTooltip": 1,
            "schemaVersion": 39, "version": 1, "timezone": "browser",
            "refresh": "30s", "time": {"from": "now-6h", "to": "now"},
            "annotations": {"list": []}, "links": [],
            "templating": {"list": self.variables}, "panels": self.panels,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(board, f, ensure_ascii=False, indent=2)
            f.write("\n")


# --------------------------------------------------------------------------- #
# MySQL  (prometheus/mysqld_exporter)
# --------------------------------------------------------------------------- #
def mysql():
    b = Board("dba-mysql-overview", "MySQL - Genel Bakış (DBA)", ["mysql", "dba-toolkit"],
              "mysqld_exporter metrikleriyle MySQL sağlık, trafik, InnoDB ve replikasyon görünümü.",
              {"@I": 'instance=~"$instance"'})
    b.var_datasource()
    b.var_query("instance", "Instance", "label_values(mysql_up, instance)")

    b.row("Genel Durum")
    b.stat("Durum", "mysql_up{@I}", w=3, mappings=UP_MAP,
           th=steps(("red", None), ("green", 1)),
           desc="Exporter MySQL'e bağlanabiliyor mu? 0 ise MySQL kapalı veya exporter kullanıcısı bağlanamıyor.")
    b.stat("Uptime", "mysql_global_status_uptime{@I}", unit="s", w=3,
           th=steps(("red", None), ("orange", 300), ("green", 3600)),
           desc="Kırmızı/turuncu: son 1 saat içinde yeniden başlamış.")
    b.stat("Bağlantı Kullanımı",
           "100 * max by (instance) (mysql_global_status_threads_connected{@I})"
           " / max by (instance) (mysql_global_variables_max_connections{@I})",
           unit="percent", w=4, th=steps(("green", None), ("orange", 70), ("red", 85)),
           desc="threads_connected / max_connections. %85 üzeri 'Too many connections' riski.")
    b.stat("Çalışan Thread", "mysql_global_status_threads_running{@I}", w=3,
           th=steps(("green", None), ("orange", 20), ("red", 50)),
           desc="Aynı anda aktif çalışan sorgu sayısı. CPU çekirdek sayısını sürekli aşıyorsa sorgu yığılması var.")
    b.stat("QPS", "sum(rate(mysql_global_status_questions{@I}[RATE]))", unit="reqps", w=4,
           color_mode="value", desc="İstemcilerden gelen saniyelik sorgu sayısı (questions).")
    b.stat("Buffer Pool Hit %",
           "100 * (1 - sum(rate(mysql_global_status_innodb_buffer_pool_reads{@I}[RATE]))"
           " / sum(rate(mysql_global_status_innodb_buffer_pool_read_requests{@I}[RATE])))",
           unit="percent", w=4, decimals=2,
           th=steps(("red", None), ("orange", 95), ("green", 99)),
           desc="Okumaların bellekten karşılanma oranı. %99 altı: innodb_buffer_pool_size yetersiz olabilir.")
    b.stat("Replika Gecikmesi (max)",
           "max(mysql_slave_status_seconds_behind_master{@I} or mysql_slave_status_seconds_behind_source{@I})",
           unit="s", w=3, th=steps(("green", None), ("orange", 30), ("red", 300)),
           desc="Sadece replikalarda veri gelir; primary'de 'No data' normaldir.")

    b.row("Sorgu Trafiği ve Bağlantılar")
    b.ts("Komut Dağılımı (Top 10)",
         [("topk(10, sum by (command) (rate(mysql_global_status_commands_total{@I}[RATE])))", "{{command}}")],
         unit="ops", desc="Hangi komut tipinin (select/insert/update/delete...) yük oluşturduğunu gösterir.")
    b.ts("Bağlantılar",
         [("mysql_global_status_threads_connected{@I}", "{{instance}} bağlı"),
          ("mysql_global_status_threads_running{@I}", "{{instance}} çalışan"),
          ("mysql_global_variables_max_connections{@I}", "{{instance}} max_connections")],
         desc="Bağlı ve çalışan thread sayısı ile max_connections limiti.")
    b.ts("Yavaş Sorgu / sn",
         [("rate(mysql_global_status_slow_queries{@I}[RATE])", "{{instance}}")],
         unit="ops", w=8, desc="long_query_time eşiğini aşan sorgular. Ani artış = yeni deploy / plan değişikliği şüphesi.")
    b.ts("Bağlantı Hataları / sn",
         [("rate(mysql_global_status_aborted_connects{@I}[RATE])", "{{instance}} aborted_connects"),
          ("rate(mysql_global_status_aborted_clients{@I}[RATE])", "{{instance}} aborted_clients"),
          ("sum by (instance, error) (rate(mysql_global_status_connection_errors_total{@I}[RATE]))",
           "{{instance}} {{error}}")],
         unit="ops", w=8, desc="aborted_connects: hatalı şifre/yetki veya ağ. aborted_clients: düzgün kapatılmayan bağlantılar (timeout, uygulama hatası).")
    b.ts("Diske Düşen Temp Tablo Oranı",
         [("100 * rate(mysql_global_status_created_tmp_disk_tables{@I}[RATE])"
           " / clamp_min(rate(mysql_global_status_created_tmp_tables{@I}[RATE]), 0.0001)", "{{instance}}")],
         unit="percent", w=8, th=steps(("green", None), ("orange", 10), ("red", 25)),
         desc="Geçici tabloların ne kadarı diske yazılıyor. Yüksekse tmp_table_size / sorgu optimizasyonu incelenmeli.")

    b.row("InnoDB")
    b.ts("Buffer Pool Hit Oranı",
         [("100 * (1 - rate(mysql_global_status_innodb_buffer_pool_reads{@I}[RATE])"
           " / clamp_min(rate(mysql_global_status_innodb_buffer_pool_read_requests{@I}[RATE]), 0.0001))",
           "{{instance}}")],
         unit="percent", w=8, maxv=100, th=steps(("red", None), ("green", 99)))
    b.ts("Buffer Pool Sayfaları",
         [('mysql_global_status_buffer_pool_pages{@I, state=~"data|free|misc"}', "{{instance}} {{state}}"),
          ("mysql_global_status_buffer_pool_dirty_pages{@I}", "{{instance}} dirty")],
         w=8, desc="free sürekli ~0 ve hit oranı düşükse buffer pool küçük. dirty çok yüksekse flush yetişmiyor.")
    b.ts("Satır Kilidi Bekleme / sn",
         [("rate(mysql_global_status_innodb_row_lock_waits{@I}[RATE])", "{{instance}}")],
         unit="ops", w=8, desc="Satır kilidi beklemek zorunda kalan işlem sayısı.")
    b.ts("Ortalama Kilit Bekleme Süresi",
         [("rate(mysql_global_status_innodb_row_lock_time{@I}[RATE])"
           " / clamp_min(rate(mysql_global_status_innodb_row_lock_waits{@I}[RATE]), 0.0001)", "{{instance}}")],
         unit="ms", w=8, th=steps(("green", None), ("orange", 500), ("red", 2000)),
         desc="Bekleme başına ortalama süre (ms). Uzun transaction'lar ve hot-row güncellemeleri şüpheli.")
    b.ts("InnoDB Disk Okuma / Yazma",
         [("rate(mysql_global_status_innodb_data_read{@I}[RATE])", "{{instance}} okuma"),
          ("rate(mysql_global_status_innodb_data_written{@I}[RATE])", "{{instance}} yazma")],
         unit="Bps", w=8)
    b.ts("Ağ Trafiği",
         [("rate(mysql_global_status_bytes_received{@I}[RATE])", "{{instance}} gelen"),
          ("rate(mysql_global_status_bytes_sent{@I}[RATE])", "{{instance}} giden")],
         unit="Bps", w=8)

    b.row("Replikasyon")
    b.ts("Replika Gecikmesi",
         [("mysql_slave_status_seconds_behind_master{@I} or mysql_slave_status_seconds_behind_source{@I}",
           "{{instance}}")],
         unit="s", th=steps(("green", None), ("orange", 30), ("red", 300)),
         desc="MySQL 8.0.22+ 'source/replica' isimlendirmesi için iki metrik birlikte sorgulanır.")
    b.stat("IO Thread",
           "max by (instance) (mysql_slave_status_slave_io_running{@I} or mysql_slave_status_replica_io_running{@I})",
           w=6, h=8, mappings=RUN_MAP, th=steps(("red", None), ("green", 1)),
           desc="Primary'den binlog alan thread. DURDU ise ağ/yetki/binlog sorunu var.")
    b.stat("SQL Thread",
           "max by (instance) (mysql_slave_status_slave_sql_running{@I} or mysql_slave_status_replica_sql_running{@I})",
           w=6, h=8, mappings=RUN_MAP, th=steps(("red", None), ("green", 1)),
           desc="Alınan değişiklikleri uygulayan thread. DURDU ise replikasyon hatası var (SHOW REPLICA STATUS ile Last_SQL_Error).")
    return b


# --------------------------------------------------------------------------- #
# PostgreSQL  (prometheus-community/postgres_exporter)
# --------------------------------------------------------------------------- #
def postgresql():
    b = Board("dba-postgresql-overview", "PostgreSQL - Genel Bakış (DBA)", ["postgresql", "dba-toolkit"],
              "postgres_exporter metrikleriyle PostgreSQL sağlık, trafik, replikasyon ve vacuum görünümü.",
              {"@I": 'instance=~"$instance"', "@D": 'datname=~"$datname"'})
    b.var_datasource()
    b.var_query("instance", "Instance", "label_values(pg_up, instance)")
    b.var_query("datname", "Veritabanı",
                'label_values(pg_stat_database_numbackends{instance=~"$instance"}, datname)',
                regex="/^(?!template).*/")

    b.row("Genel Durum")
    b.stat("Durum", "pg_up{@I}", w=3, mappings=UP_MAP, th=steps(("red", None), ("green", 1)),
           desc="Exporter PostgreSQL'e bağlanabiliyor mu?")
    b.stat("Uptime", "time() - pg_postmaster_start_time_seconds{@I}", unit="s", w=3,
           th=steps(("red", None), ("orange", 300), ("green", 3600)))
    b.stat("Bağlantı Kullanımı",
           "100 * sum by (instance) (pg_stat_database_numbackends{@I})"
           " / max by (instance) (pg_settings_max_connections{@I})",
           unit="percent", w=4, th=steps(("green", None), ("orange", 70), ("red", 85)),
           desc="Toplam backend / max_connections. Yüksekse connection pooler (PgBouncer) değerlendirilmeli.")
    b.stat("TPS",
           "sum(rate(pg_stat_database_xact_commit{@I, @D}[RATE]) + rate(pg_stat_database_xact_rollback{@I, @D}[RATE]))",
           unit="ops", w=4, color_mode="value", desc="Saniyelik commit + rollback.")
    b.stat("Cache Hit %",
           "100 * sum(rate(pg_stat_database_blks_hit{@I, @D}[RATE]))"
           " / clamp_min(sum(rate(pg_stat_database_blks_hit{@I, @D}[RATE])) + sum(rate(pg_stat_database_blks_read{@I, @D}[RATE])), 0.0001)",
           unit="percent", w=4, decimals=2, th=steps(("red", None), ("orange", 95), ("green", 99)),
           desc="shared_buffers isabet oranı. OLTP'de %99 üzeri beklenir.")
    b.stat("Rol", "max by (instance) (pg_replication_is_replica{@I})", w=3,
           mappings=vmap({0: ("PRIMARY", "blue"), 1: ("REPLICA", "purple")}),
           th=steps(("blue", None)))
    b.stat("En Uzun Transaction", "max(pg_stat_activity_max_tx_duration{@I, @D})", unit="s", w=3,
           th=steps(("green", None), ("orange", 300), ("red", 1800)),
           desc="Uzun açık kalan transaction vacuum'u engeller ve bloat üretir. 'idle in transaction' oturumlarını kontrol edin.")

    b.row("Trafik ve Bağlantılar")
    b.ts("Commit / Rollback",
         [("sum by (datname) (rate(pg_stat_database_xact_commit{@I, @D}[RATE]))", "{{datname}} commit"),
          ("sum by (datname) (rate(pg_stat_database_xact_rollback{@I, @D}[RATE]))", "{{datname}} rollback")],
         unit="ops", desc="Rollback oranı ani yükselirse uygulama tarafında hata dalgası olabilir.")
    b.ts("Bağlantılar (Duruma Göre)",
         [("sum by (state) (pg_stat_activity_count{@I, @D})", "{{state}}"),
          ("max(pg_settings_max_connections{@I})", "max_connections")],
         desc="'idle in transaction' sayısı yüksekse uygulama transaction'ları kapatmıyor demektir.")
    b.ts("Satır İşlemleri / sn",
         [("sum(rate(pg_stat_database_tup_fetched{@I, @D}[RATE]))", "fetched"),
          ("sum(rate(pg_stat_database_tup_inserted{@I, @D}[RATE]))", "inserted"),
          ("sum(rate(pg_stat_database_tup_updated{@I, @D}[RATE]))", "updated"),
          ("sum(rate(pg_stat_database_tup_deleted{@I, @D}[RATE]))", "deleted")],
         unit="ops", w=8)
    b.ts("Deadlock ve Çakışmalar",
         [("sum by (datname) (increase(pg_stat_database_deadlocks{@I, @D}[RATE]))", "{{datname}} deadlock"),
          ("sum by (datname) (increase(pg_stat_database_conflicts{@I, @D}[RATE]))", "{{datname}} replika çakışması")],
         w=8, th=steps(("green", None), ("red", 1)),
         desc="Deadlock > 0 ise loglarda 'deadlock detected' arayın. Çakışmalar replikadaki sorguların iptal edilmesidir.")
    b.ts("Temp Dosya Kullanımı",
         [("sum by (datname) (rate(pg_stat_database_temp_bytes{@I, @D}[RATE]))", "{{datname}}")],
         unit="Bps", w=8, desc="Sort/hash işlemleri work_mem'e sığmayıp diske taşıyor. Sürekli yüksekse work_mem veya sorgu incelenmeli.")

    b.row("Önbellek ve Depolama")
    b.ts("Cache Hit Oranı (Veritabanı Bazında)",
         [("100 * sum by (datname) (rate(pg_stat_database_blks_hit{@I, @D}[RATE]))"
           " / clamp_min(sum by (datname) (rate(pg_stat_database_blks_hit{@I, @D}[RATE]))"
           " + sum by (datname) (rate(pg_stat_database_blks_read{@I, @D}[RATE])), 0.0001)", "{{datname}}")],
         unit="percent", w=8, maxv=100)
    b.ts("Diskten Blok Okuma / sn",
         [("sum by (datname) (rate(pg_stat_database_blks_read{@I, @D}[RATE]))", "{{datname}}")],
         unit="ops", w=8)
    b.ts("Veritabanı Boyutu",
         [("pg_database_size_bytes{@I, @D}", "{{instance}} {{datname}}")],
         unit="bytes", w=8, desc="Büyüme eğilimini kapasite planlaması için izleyin.")

    b.row("Replikasyon")
    b.ts("Replika Gecikmesi (sn)",
         [("pg_replication_lag_seconds{@I} or pg_replication_lag{@I}", "{{instance}}")],
         unit="s", w=8, th=steps(("green", None), ("orange", 30), ("red", 300)),
         desc="Replikada son replay edilen işlemin yaşı. Primary'de 0 veya 'No data' normaldir. Yazma yokken yanıltıcı şekilde artabilir.")
    b.ts("WAL Gecikmesi (byte, primary'de)",
         [("pg_stat_replication_pg_wal_lsn_diff{@I}", "{{instance}} → {{application_name}}")],
         unit="bytes", w=8, desc="Primary ile her replika arasındaki WAL farkı.")
    b.stat("Replication Slot Durumu", "pg_replication_slot_slot_is_active{@I}", w=8, h=8,
           mappings=vmap({0: ("PASİF", "red"), 1: ("AKTİF", "green")}),
           th=steps(("red", None), ("green", 1)),
           desc="PASİF slot WAL dosyalarını silinmekten alıkoyar ve diski doldurabilir. Kullanılmayan slot'u sahibine danışarak kaldırın.")

    b.row("Bakım: Vacuum, Kilitler, Checkpoint")
    b.bars("En Çok Dead Tuple İçeren 10 Tablo",
           "topk(10, pg_stat_user_tables_n_dead_tup{@I, @D})",
           "{{datname}}.{{schemaname}}.{{relname}}",
           th=steps(("green", None), ("orange", 100000), ("red", 1000000)),
           desc="Autovacuum yetişemiyor olabilir. Not: exporter tüm DB'leri görmek için --auto-discover-databases ile çalışmalı.")
    b.bars("Dead Tuple Oranı - Top 10 (%)",
           "topk(10, (100 * pg_stat_user_tables_n_dead_tup{@I, @D}"
           " / clamp_min(pg_stat_user_tables_n_live_tup{@I, @D} + pg_stat_user_tables_n_dead_tup{@I, @D}, 1))"
           " and (pg_stat_user_tables_n_live_tup{@I, @D} > 10000))",
           "{{datname}}.{{schemaname}}.{{relname}}", unit="percent",
           th=steps(("green", None), ("orange", 10), ("red", 20)),
           desc="10.000 satırdan büyük tablolarda dead tuple yüzdesi. %20 üzeri bloat adayı.")
    b.ts("Kilitler (Moda Göre)",
         [("sum by (mode) (pg_locks_count{@I, @D})", "{{mode}}")],
         desc="AccessExclusiveLock artışı: DDL, VACUUM FULL veya LOCK TABLE işlemleri.")
    b.ts("Checkpoint / dk",
         [("60 * sum(rate(pg_stat_bgwriter_checkpoints_timed_total{@I}[RATE]))", "zamanlı (timed)"),
          ("60 * sum(rate(pg_stat_bgwriter_checkpoints_req_total{@I}[RATE]))", "zorunlu (requested)")],
         desc="'requested' sürekli yüksekse max_wal_size küçük. PG17+ sürümlerde bu sayaçlar pg_stat_checkpointer'a taşındı.")
    return b


# --------------------------------------------------------------------------- #
# Couchbase 7.6  (Couchbase Server'ın yerleşik Prometheus endpoint'i)
# --------------------------------------------------------------------------- #
def couchbase():
    b = Board("dba-couchbase-overview", "Couchbase 7.6 - Genel Bakış (DBA)", ["couchbase", "dba-toolkit"],
              "Couchbase Server 7.6 yerleşik Prometheus metrikleriyle küme, bucket, XDCR, Query ve Index görünümü.",
              {"@I": 'instance=~"$instance"', "@B": 'bucket=~"$bucket"'})
    b.var_datasource()
    b.var_query("instance", "Node", "label_values(sys_mem_total, instance)")
    b.var_query("bucket", "Bucket", 'label_values(kv_curr_items{instance=~"$instance"}, bucket)')

    b.row("Küme Durumu")
    b.stat("Raporlayan Node", "count(sys_mem_total{@I})", w=3, color_mode="value",
           desc="Prometheus'a metrik gönderen node sayısı. Beklenenden azsa node veya scrape sorunu var.")
    b.stat("Rebalance", "max(cm_rebalance_in_progress)", w=4,
           mappings=vmap({0: ("Yok", "green"), 1: ("DEVAM EDİYOR", "orange")}),
           th=steps(("green", None), ("orange", 1)),
           desc="Sadece orchestrator node bu metriği raporlar.")
    b.stat("CPU (en yüksek node)", "max(sys_cpu_utilization_rate{@I})", unit="percent", w=4,
           th=steps(("green", None), ("orange", 70), ("red", 85)))
    b.stat("Boş RAM (en düşük node)", "min(100 * sys_mem_actual_free{@I} / sys_mem_total{@I})",
           unit="percent", w=4, th=steps(("red", None), ("orange", 10), ("green", 20)))
    b.stat("Temp OOM (son 5 dk)", "sum(increase(kv_ep_tmp_oom_errors{@I, @B}[5m]))", w=3,
           th=steps(("green", None), ("red", 1)),
           desc="0 olmalı. Artıyorsa bucket memory quota yetersiz; istemciler TMPFAIL alıyor.")
    b.stat("Disk Yazma Kuyruğu", "sum(kv_ep_queue_size{@I, @B}) + sum(kv_ep_flusher_todo{@I, @B})", w=3,
           th=steps(("green", None), ("orange", 100000), ("red", 1000000)),
           desc="Diske yazılmayı bekleyen item sayısı. Sürekli artıyorsa disk I/O yetişmiyor.")
    b.stat("XDCR Bekleyen Değişiklik", "sum(xdcr_changes_left_total{@I})", w=3,
           th=steps(("green", None), ("orange", 10000), ("red", 100000)),
           desc="Hedef kümeye henüz gönderilmemiş mutasyon sayısı.")

    b.row("Bucket Performansı")
    b.ts("İşlem / sn (Bucket Bazında)",
         [("sum by (bucket) (rate(kv_ops{@I, @B}[RATE]))", "{{bucket}}")], unit="ops")
    b.ts("Bellek Kullanımı (Quota %)",
         [("100 * sum by (bucket) (kv_mem_used_bytes{@I, @B}) / sum by (bucket) (kv_ep_max_size{@I, @B})",
           "{{bucket}} kullanım"),
          ("100 * sum by (bucket) (kv_ep_mem_high_wat{@I, @B}) / sum by (bucket) (kv_ep_max_size{@I, @B})",
           "{{bucket}} high water")],
         unit="percent", maxv=100,
         desc="Kullanım high water mark'a ulaşınca ejection başlar; quota'ya yaklaşınca Temp OOM görülür.")
    b.ts("Active Resident Ratio",
         [('avg by (bucket) (kv_vb_perc_mem_resident_ratio{@I, @B, state="active"})', "{{bucket}}")],
         unit="percent", w=8, maxv=100, th=steps(("red", None), ("orange", 20), ("green", 50)),
         desc="Aktif item'ların bellekte tutulma oranı. Düşükse okumalar diske gider. 'No data' ise Explore'da 'resident' araması yapıp metrik adını kontrol edin.")
    b.ts("Cache Miss Oranı",
         [('100 * sum by (bucket) (rate(kv_ops{@I, @B, op="get", result="miss"}[RATE]))'
           ' / clamp_min(sum by (bucket) (rate(kv_ops{@I, @B, op="get"}[RATE])), 0.0001)', "{{bucket}}")],
         unit="percent", w=8, th=steps(("green", None), ("orange", 5), ("red", 20)),
         desc="Bulunamayan key okumaları (get miss). Uygulama mantığına göre normal değeri farklıdır; ani değişime bakın.")
    b.ts("Disk Yazma Kuyruğu (Bucket Bazında)",
         [("sum by (bucket) (kv_ep_queue_size{@I, @B}) + sum by (bucket) (kv_ep_flusher_todo{@I, @B})", "{{bucket}}")],
         w=8)
    b.ts("Item Sayısı", [("sum by (bucket) (kv_curr_items{@I, @B})", "{{bucket}}")], w=8)
    b.ts("Ejection / sn", [("sum by (bucket) (rate(kv_ep_num_value_ejects{@I, @B}[RATE]))", "{{bucket}}")],
         unit="ops", w=8, desc="Bellek baskısı nedeniyle bellekten çıkarılan değerler.")
    b.ts("Temp OOM / sn", [("sum by (bucket) (rate(kv_ep_tmp_oom_errors{@I, @B}[RATE]))", "{{bucket}}")],
         unit="ops", w=8, th=steps(("green", None), ("red", 0.001)))
    b.ts("Bucket Disk Boyutu", [("sum by (bucket) (couch_docs_actual_disk_size{@I, @B})", "{{bucket}}")],
         unit="bytes", desc="Fragmantasyon nedeniyle büyüyorsa compaction ayarlarını kontrol edin.")
    b.ts("KV Bağlantıları", [("max by (instance) (kv_curr_connections{@I})", "{{instance}}")])

    b.row("Node Kaynakları")
    b.ts("CPU Kullanımı", [("sys_cpu_utilization_rate{@I}", "{{instance}}")], unit="percent", maxv=100,
         th=steps(("green", None), ("orange", 70), ("red", 85)),
         desc="7.6'da deprecated ama hâlâ yayınlanıyor; 8.0 geçişinde sys_cpu_host_seconds_total'a geçilmeli.")
    b.ts("Kullanılabilir RAM", [("sys_mem_actual_free{@I}", "{{instance}} boş"),
                                ("sys_mem_total{@I}", "{{instance}} toplam")], unit="bytes")

    b.row("XDCR")
    b.ts("XDCR Bekleyen Değişiklikler", [("xdcr_changes_left_total{@I}", "")], w=24,
         desc="Replikasyon başına bekleyen mutasyon. Sürekli artış: hedef küme/ağ yetişemiyor veya replikasyon durmuş.")

    b.row("Query ve Index")
    b.ts("N1QL İstek / sn",
         [("sum(rate(n1ql_requests{@I}[RATE]))", "toplam"),
          ("sum(rate(n1ql_requests_1000ms{@I}[RATE]))", "> 1 sn süren")], unit="reqps", w=6)
    b.ts("Ortalama Sorgu Süresi",
         [("sum(rate(n1ql_request_time{@I}[RATE])) / clamp_min(sum(rate(n1ql_requests{@I}[RATE])), 0.0001) / 1e9",
           "ortalama")], unit="s", w=6, desc="n1ql_request_time nanosaniye cinsinden sayaçtır.")
    b.ts("Index Bellek Kullanımı (%)",
         [("100 * max by (instance) (index_memory_used_total{@I}) / max by (instance) (index_memory_quota{@I})",
           "{{instance}}")], unit="percent", w=6, maxv=100,
         th=steps(("green", None), ("orange", 80), ("red", 90)))
    b.ts("Index Bekleyen Mutasyon",
         [("sum by (instance) (index_num_docs_pending{@I})", "{{instance}}")], w=6,
         desc="Index'lerin henüz işlemediği değişiklikler. Artıyorsa sorgular güncel olmayan sonuç döner (scan_consistency).")
    return b


def main():
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "grafana", "dashboards")
    os.makedirs(out_dir, exist_ok=True)
    for name, fn in (("mysql-overview", mysql), ("postgresql-overview", postgresql),
                     ("couchbase-overview", couchbase)):
        path = os.path.join(out_dir, name + ".json")
        board = fn()
        board.dump(path)
        print("yazıldı: %s (%d panel)" % (os.path.normpath(path), len(board.panels)))


if __name__ == "__main__":
    main()
