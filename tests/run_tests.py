#!/usr/bin/env python3
"""dba-toolkit duman testleri (veritabanı gerektirmez).

Danışmanları sahte "facts" verisiyle, log raporlarını tests/fixtures altındaki
örnek loglarla çalıştırır; beklenen bulguların üretildiğini doğrular.

Kullanım:  python3 tests/run_tests.py
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
FIX = os.path.join(ROOT, "tests", "fixtures")
GB = 1024 ** 3
FAILED = []


def load(rel):
    spec = importlib.util.spec_from_file_location(os.path.basename(rel)[:-3], os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check(name, cond):
    print(("  OK   " if cond else "  FAIL ") + name)
    if not cond:
        FAILED.append(name)


def sev_of(fs, param):
    return [i["sev"] for i in fs.items if i["param"].startswith(param)]


def run_cli(rel, args):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    p = subprocess.run([sys.executable, os.path.join(ROOT, rel)] + args, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
    return p.returncode, p.stdout + p.stderr


def pg_setting(setting, unit="", context="sighup"):
    return {"setting": str(setting), "unit": unit, "source": "configuration file", "context": context, "vartype": ""}


def pg_facts():
    s = {
        "server_version_num": pg_setting(150008), "server_version": pg_setting("15.8"),
        "shared_buffers": pg_setting(16384, "8kB", "postmaster"),          # 128MB
        "effective_cache_size": pg_setting(524288, "8kB"),                  # 4GB
        "work_mem": pg_setting(262144, "kB", "user"),                       # 256MB
        "maintenance_work_mem": pg_setting(65536, "kB", "user"),            # 64MB
        "max_connections": pg_setting(1000, "", "postmaster"),
        "random_page_cost": pg_setting(4), "effective_io_concurrency": pg_setting(1),
        "max_wal_size": pg_setting(1024, "MB"), "checkpoint_completion_target": pg_setting(0.9),
        "wal_compression": pg_setting("off"), "fsync": pg_setting("on"), "full_page_writes": pg_setting("on"),
        "synchronous_commit": pg_setting("on"), "data_checksums": pg_setting("off", "", "internal"),
        "autovacuum": pg_setting("on"), "autovacuum_max_workers": pg_setting(3, "", "postmaster"),
        "autovacuum_vacuum_cost_limit": pg_setting(-1), "vacuum_cost_limit": pg_setting(200),
        "autovacuum_vacuum_scale_factor": pg_setting(0.2), "max_slot_wal_keep_size": pg_setting(-1, "MB"),
        "hot_standby_feedback": pg_setting("off"), "shared_preload_libraries": pg_setting("", "", "postmaster"),
        "log_min_duration_statement": pg_setting(-1, "ms"), "log_lock_waits": pg_setting("off"),
        "log_checkpoints": pg_setting("on"), "track_io_timing": pg_setting("off"),
        "log_autovacuum_min_duration": pg_setting(600000, "ms"), "log_temp_files": pg_setting(-1, "kB"),
        "log_line_prefix": pg_setting("%m [%p] "), "temp_file_limit": pg_setting(-1, "kB"),
        "password_encryption": pg_setting("md5"), "ssl": pg_setting("off"), "jit": pg_setting("on"),
        "idle_in_transaction_session_timeout": pg_setting(0, "ms"), "huge_pages": pg_setting("try", "", "postmaster"),
        "max_parallel_workers_per_gather": pg_setting(2),
    }
    return {"engine": "postgresql", "collected_at": "2026-11-30T10:00:00", "settings": s,
            "runtime": {"is_replica": False, "connections": 120, "slots": 2, "inactive_slots": 1,
                        "total_db_bytes": 500 * GB, "version": "15.8", "extensions": [],
                        "checkpoints_timed": 100, "checkpoints_req": 400},
            "os": {"platform": "linux", "cpus": 16, "mem_total": 64 * GB, "swappiness": "60",
                   "overcommit_memory": "0", "thp_enabled": "always", "disk_guess": "ssd"}}


def mysql_facts():
    v = {"version": "8.0.36", "innodb_buffer_pool_size": str(2 * GB), "innodb_buffer_pool_instances": "1",
         "max_connections": "5000", "sort_buffer_size": str(32 * 1024 ** 2), "join_buffer_size": "262144",
         "read_buffer_size": "131072", "read_rnd_buffer_size": "262144", "thread_stack": "1048576",
         "binlog_cache_size": "32768", "key_buffer_size": "8388608", "innodb_log_buffer_size": "16777216",
         "tmp_table_size": "16777216", "max_heap_table_size": "33554432", "innodb_flush_method": "fsync",
         "innodb_io_capacity": "200", "innodb_redo_log_capacity": str(100 * 1024 ** 2),
         "innodb_file_per_table": "ON", "innodb_flush_log_at_trx_commit": "2", "log_bin": "ON",
         "sync_binlog": "0", "innodb_doublewrite": "ON", "thread_cache_size": "9", "skip_name_resolve": "OFF",
         "table_open_cache": "4000", "binlog_format": "MIXED", "gtid_mode": "OFF",
         "binlog_expire_logs_seconds": "0", "expire_logs_days": "0", "slow_query_log": "OFF",
         "long_query_time": "10.000000", "performance_schema": "ON", "innodb_print_all_deadlocks": "OFF",
         "local_infile": "ON", "require_secure_transport": "OFF",
         "authentication_policy": "mysql_native_password,,", "character_set_server": "latin1",
         "read_only": "OFF", "super_read_only": "OFF", "replica_parallel_workers": "1", "relay_log_recovery": "OFF"}
    st = {"Uptime": "864000", "Max_used_connections": "120", "Innodb_buffer_pool_read_requests": "100000000",
          "Innodb_buffer_pool_reads": "5000000", "Created_tmp_tables": "100000", "Created_tmp_disk_tables": "60000",
          "Innodb_os_log_written": str(864000 * 2 * 1024 ** 2), "Innodb_log_waits": "15",
          "Innodb_row_lock_time_avg": "900", "Connections": "500000", "Threads_created": "80000",
          "Aborted_connects": "100", "Open_tables": "4000", "Opened_tables": "9000000"}
    return {"engine": "mysql", "collected_at": "2026-11-30T10:00:00", "variables": v, "status": st,
            "engines": [{"engine": "MyISAM", "tables": 12}, {"engine": "InnoDB", "tables": 300}],
            "is_replica": True,
            "os": {"platform": "linux", "cpus": 8, "mem_total": 32 * GB, "swappiness": "30",
                   "thp_enabled": "madvise", "disk_guess": "ssd"}}


def cb_facts():
    node = lambda h, svc, st="healthy": {"hostname": h, "status": st, "clusterMembership": "active",
                                         "services": svc, "memoryTotal": 32 * GB, "memoryFree": 2 * GB,
                                         "version": "7.6.11-1234-enterprise",
                                         "systemStats": {"swap_total": 4 * GB, "swap_used": 512 * 1024 ** 2,
                                                         "cpu_utilization_rate": 40}}
    return {"engine": "couchbase", "collected_at": "2026-11-30T10:00:00", "errors": {}, "os": {},
            "pool": {"clusterName": "test", "balanced": False, "memoryQuota": 26000, "indexMemoryQuota": 4000,
                     "nodes": [node("n1:8091", ["kv", "index", "n1ql"]), node("n2:8091", ["kv", "index", "n1ql"]),
                               node("n3:8091", ["kv"], "unhealthy")]},
            "buckets": [{"name": "sessions", "bucketType": "membase", "replicaNumber": 0, "compressionMode": "off",
                         "storageBackend": "couchstore", "basicStats": {"quotaPercentUsed": 97, "diskUsed": 1000}},
                        {"name": "orders", "bucketType": "membase", "replicaNumber": 1, "compressionMode": "passive",
                         "storageBackend": "magma", "basicStats": {"quotaPercentUsed": 50}}],
            "autofailover": {"enabled": False, "timeout": 120, "maxCount": 1, "count": 0},
            "autocompaction": {"autoCompactionSettings": {"databaseFragmentationThreshold": {"percentage": "undefined"}}},
            "indexes": {"storageMode": "plasma", "numReplica": 0},
            "server_groups": {"groups": [{"name": "Group 1", "nodes": [1, 2, 3]}]},
            "alerts": {"enabled": False},
            "tasks": [{"type": "xdcr", "status": "paused", "source": "orders", "target": "/remoteClusters/x/buckets/orders"}],
            "security": {"tlsMinVersion": "tlsv1", "disableUIOverHttp": False}}


def scenario_log():
    """Öneri motorunun her kuralını tetikleyen uydurma PG logu."""
    L = []

    def w(ts, pid, who, level, msg):
        L.append("2026-11-30 %s.000 +03 [%d] %s %s:  %s" % (ts, pid, who, level, msg))
    # Kaba kuvvet: aynı host'tan 3 dakikada 25 deneme
    for i in range(25):
        pid = 5000 + i
        ts = "03:%02d:%02d" % (i // 10, (i * 7) % 60)
        w(ts, pid, "[unknown]@[unknown]", "LOG", "connection received: host=10.6.6.6 port=%d" % (40000 + i))
        w(ts, pid, "admin@postgres", "FATAL", 'password authentication failed for user "admin"')
    # Uzun transaction vacuum'u engelliyor + wraparound + atlanan vacuum
    w("04:00:00", 6001, "", "LOG", 'automatic vacuum of table "shop.public.orders": index scans: 1')
    L.append("\ttuples: 1000 removed, 900000 remain, 250000 are dead but not yet removable")
    L.append("\tremovable cutoff: 1200, which was 1500000 XIDs old when operation ended")
    L.append("\tsystem usage: CPU: user: 1.0 s, system: 0.1 s, elapsed: 12.50 s")
    w("04:10:00", 6002, "", "LOG", 'automatic aggressive vacuum to prevent wraparound of table "shop.public.events": index scans: 0')
    L.append("\tsystem usage: CPU: user: 9.0 s, system: 1.1 s, elapsed: 300.00 s")
    w("04:20:00", 6003, "", "LOG", 'skipping vacuum of "audit_log" --- lock not available')
    # Hot-row: bloklayan pid'in sorgusu önce loglanır
    w("05:00:00", 7001, "app@shop", "LOG", "duration: 1500.000 ms  statement: UPDATE stock SET qty = qty - 1 WHERE item_id = 9")
    for i in range(12):
        pid = 7100 + i
        w("05:01:%02d" % i, pid, "app@shop", "LOG",
          "process %d still waiting for ShareLock on transaction 9999 after 1000.000 ms" % pid)
        L.append("2026-11-30 05:01:%02d.000 +03 [%d] app@shop DETAIL:  Process holding the lock: 7001. Wait queue: %d." % (i, pid, pid))
        L.append("2026-11-30 05:01:%02d.000 +03 [%d] app@shop STATEMENT:  UPDATE stock SET qty = qty - 1 WHERE item_id = 9" % (i, pid))
    # report rolü temp dosyaları
    for i in range(12):
        w("06:00:%02d" % i, 8000 + i, "report@dwh", "LOG",
          'temporary file: path "base/pgsql_tmp/pgsql_tmp%d.0", size %d' % (8000 + i, (40 + i) * 1024 * 1024))
    # Kısa oturumlar ve açık transaction'la kopmalar
    for i in range(120):
        w("07:%02d:%02d" % (i // 60, i % 60), 9000 + i, "api@crm", "LOG",
          "disconnection: session time: 0:00:00.0%02d user=api database=crm host=10.0.0.7 port=5000" % (i % 90 + 10))
    for i in range(12):
        w("07:30:%02d" % i, 9500 + i, "api@crm", "LOG", "unexpected EOF on client connection with an open transaction")
    # Sık checkpoint
    w("08:00:00", 100, "", "LOG", "checkpoints are occurring too frequently (12 seconds apart)")
    # Hata patlaması: 09:00 saatinde 60 hata, diğer saatlerde 1-2
    for h in range(10, 20):
        w("%02d:00:00" % h, 200 + h, "app@shop", "ERROR", 'relation "x" does not exist')
    for i in range(60):
        w("09:%02d:00" % i, 300 + i, "app@shop", "ERROR", "canceling statement due to statement timeout")
    return "\n".join(L) + "\n"


def plan_scenario_log():
    """auto_explain planları, kullanıcı hataları ve Linux sinyalleri içeren uydurma PG logu."""
    L = []

    def w(ts, pid, who, level, msg):
        L.append("2026-12-01 %s.000 +03 [%d] %s %s:  %s" % (ts, pid, who, level, msg))

    Q = "SELECT * FROM orders o WHERE o.customer_id = 42 AND o.status = 'paid'"
    # İyi plan: index (01:00-01:50)
    for i in range(6):
        w("01:%02d:00" % (i * 10), 1000 + i, "app@shop", "LOG", "duration: 61%d.000 ms  plan:" % i)
        L += ["\tQuery Text: " + Q,
              "\tIndex Scan using ix_orders_customer on orders o  (cost=0.43..120.50 rows=12 width=64) (actual time=0.050..600.000 rows=10 loops=1)",
              "\t  Index Cond: (customer_id = 42)",
              "\t  Filter: ((status)::text = 'paid'::text)",
              "\t  Rows Removed by Filter: 3",
              "\t  Buffers: shared hit=15"]
    # Kötü plan: Seq Scan (03:00 sonrası)
    for i in range(8):
        w("03:%02d:00" % (i * 5), 1100 + i, "app@shop", "LOG", "duration: 80%d0.000 ms  plan:" % i)
        L += ["\tQuery Text: " + Q,
              "\tSeq Scan on orders o  (cost=0.00..180000.00 rows=1 width=64) (actual time=10.000..8000.000 rows=10 loops=1)",
              "\t  Filter: ((customer_id = 42) AND ((status)::text = 'paid'::text))",
              "\t  Rows Removed by Filter: 4999990",
              "\t  Buffers: shared hit=2000 read=150000"]
    # Nested Loop içinde Seq Scan + yanlış tahmin
    w("04:00:00", 1200, "report@dwh", "LOG", "duration: 25000.000 ms  plan:")
    L += ["\tQuery Text: SELECT c.name, sum(i.qty) FROM customers c JOIN order_items i ON i.customer_id = c.id WHERE c.city = 'Ankara' GROUP BY c.name",
          "\tHashAggregate  (cost=5000.00..5100.00 rows=100 width=40) (actual time=24900.000..24950.000 rows=900 loops=1)",
          "\t  ->  Nested Loop  (cost=0.00..4900.00 rows=5 width=40) (actual time=1.000..24800.000 rows=90000 loops=1)",
          "\t        Join Filter: (i.customer_id = c.id)",
          "\t        ->  Seq Scan on customers c  (cost=0.00..400.00 rows=5 width=36) (actual time=0.010..40.000 rows=5000 loops=1)",
          "\t              Filter: ((city)::text = 'Ankara'::text)",
          "\t              Rows Removed by Filter: 95000",
          "\t        ->  Seq Scan on order_items i  (cost=0.00..900.00 rows=18 width=12) (actual time=0.010..4.900 rows=18 loops=5000)",
          "\t              Filter: (customer_id = c.id)"]
    # Diske taşan sort (JSON formatı)
    w("05:00:00", 1300, "report@dwh", "LOG", "duration: 9000.000 ms  plan:")
    L += ['\t{', '\t  "Query Text": "SELECT * FROM events ORDER BY created_at DESC",',
          '\t  "Plan": {"Node Type": "Sort", "Plan Rows": 1000000, "Actual Rows": 1000000, "Actual Loops": 1,',
          '\t    "Sort Method": "external merge", "Sort Space Type": "Disk", "Sort Space Used": 512000,',
          '\t    "Plans": [{"Node Type": "Seq Scan", "Relation Name": "events", "Alias": "events", "Plan Rows": 1000000,',
          '\t               "Actual Rows": 1000000, "Actual Loops": 1}]}', '\t}']
    # Zamanla yavaşlayan sorgu (plan logu yok)
    for i in range(6):
        w("02:%02d:00" % i, 1400 + i, "api@crm", "LOG", "duration: 600.000 ms  statement: SELECT * FROM tickets WHERE owner_id = %d" % i)
    for i in range(6):
        w("08:%02d:00" % i, 1500 + i, "api@crm", "LOG", "duration: 5200.000 ms  statement: SELECT * FROM tickets WHERE owner_id = %d" % i)
    # Sistem kaynaklı an: 10:15'te 10 farklı sorgu + checkpoint
    w("10:13:00", 50, "", "LOG", "checkpoint starting: time")
    for i in range(10):
        w("10:15:%02d" % i, 1600 + i, "app@shop", "LOG", "duration: 3000.000 ms  statement: SELECT * FROM table_%d" % i)
    w("10:16:00", 50, "", "LOG", "checkpoint complete: wrote 90000 buffers (30.0%); 0 WAL file(s) added, 0 removed, 3 recycled; "
      "write=150.000 s, sync=25.500 s, total=180.000 s; sync files=40, longest=12.500 s, average=0.600 s")
    # Kullanıcı hataları
    for i in range(30):
        w("09:%02d:00" % i, 1700 + i, "app@shop", "ERROR", 'duplicate key value violates unique constraint "orders_pkey"')
    for i in range(5):
        w("11:%02d:00" % i, 1800 + i, "etl@dwh", "FATAL", "terminating connection due to administrator command")
    w("12:00:00", 1900, "app@shop", "ERROR", "canceling statement due to statement timeout")
    # Linux
    w("13:00:00", 10, "", "LOG", "could not fork new process for connection: Resource temporarily unavailable")
    w("13:01:00", 10, "", "LOG", "could not open file \"base/16384/2619\": Too many open files")
    return "\n".join(L) + "\n"


def realistic_log(prefix_style="kv"):
    """Sahadaki bir raporu taklit eden uydurma log (isimler uydurma).
    prefix_style: kv -> 'user=x,db=y,app=..'  |  plain -> '%u %d' (tahmin edilemez, --prefix gerekir)"""
    L = []

    def w(ts, pid, user, db, level, msg):
        if prefix_style == "kv":
            who = "user=%s,db=%s,app=JDBC Driver,client=10.1.2.3" % (user, db)
        else:
            who = "%s %s" % (user, db)
        L.append("2026-12-10 %s.120 +03 [%d] %s %s:  %s" % (ts, pid, who, level, msg))

    Q1 = ("SELECT a.id, a.amount FROM payment_tx a JOIN account c ON c.id = a.account_id "
          "LEFT JOIN wallet_audit wa_1 ON wa_1.tx_id = a.id WHERE a.status = 'NEW' AND wa_1.ref_no IS NULL ORDER BY a.id")
    for i in range(30):
        ts = "%02d:%02d:%02d" % (1 + i // 6, (i * 7) % 60, i)
        w(ts, 2000 + i, "risk_app", "riskdb", "LOG", "duration: 13%02d.000 ms  statement: %s" % (i, Q1))
        w(ts, 2000 + i, "risk_app", "riskdb", "LOG", "duration: 13%02d.000 ms  plan:" % i)
        L += ["\tQuery Text: " + Q1,
              "\tMerge Join  (cost=10.00..9000.00 rows=1 width=16) (actual time=5.0..1350.0 rows=240242 loops=1)",
              "\t  Merge Cond: (c.id = a.account_id)",
              "\t  ->  Index Only Scan using account_pkey on account c  (cost=0.43..500.00 rows=90000 width=8) (actual time=0.02..90.0 rows=90000 loops=1)",
              "\t        Heap Fetches: 82173",
              "\t  ->  Hash Join  (cost=5.00..8000.00 rows=1 width=16) (actual time=4.0..1100.0 rows=240242 loops=1)",
              "\t        Hash Cond: (a.id = wa_1.tx_id)",
              "\t        Filter: (wa_1.ref_no IS NULL)",
              "\t        Rows Removed by Filter: 1200",
              "\t        ->  Seq Scan on payment_tx a  (cost=0.00..4000.00 rows=250000 width=16) (actual time=0.01..300.0 rows=241442 loops=1)",
              "\t              Filter: ((status)::text = 'NEW'::text)",
              "\t        ->  Hash  (cost=2.00..2.00 rows=1200 width=16) (actual time=1.0..1.0 rows=1200 loops=1)",
              "\t              ->  Seq Scan on wallet_audit wa_1  (cost=0.00..2.00 rows=1200 width=16) (actual time=0.01..0.5 rows=1200 loops=1)"]
    Q2 = ("SELECT m.merchant_id, m.bank_code FROM merchant_member m WHERE (m.geocode_latitude IS NULL OR m.geocode_longitude IS NULL) "
          "AND m.country_code = 'TR'")
    for i in range(11):
        ts = "%02d:%02d:00" % (2 + i, 15)
        w(ts, 3000 + i, "geo_batch", "riskdb", "LOG", "duration: 236%02d.000 ms  statement: %s" % (i, Q2))
        w(ts, 3000 + i, "geo_batch", "riskdb", "LOG", "duration: 236%02d.000 ms  plan:" % i)
        L += ["\tQuery Text: " + Q2,
              "\tSeq Scan on merchant_member m  (cost=0.00..900000.00 rows=17784 width=24) (actual time=8000.0..23600.0 rows=2 loops=1)",
              "\t  Filter: (((geocode_latitude IS NULL) OR (geocode_longitude IS NULL)) AND ((country_code)::text = 'TR'::text))",
              "\t  Rows Removed by Filter: 23194410",
              "\t  Buffers: shared hit=1000 read=480000"]
    Q3 = "SELECT * FROM card_event e JOIN card k ON k.id = e.card_id WHERE e.card_id = 77 AND e.created_at > now() - interval '1 day'"
    for i in range(16):
        slow = i % 2 == 1
        ts = "%02d:%02d:00" % (1 + i // 2, 5 + (i % 2) * 30)
        w(ts, 4000 + i, "card_app", "carddb", "LOG", "duration: %d.000 ms  plan:" % (1120 if slow else 680))
        idx = "ix_card_event_card_id" if not slow else "ix_card_event_created_at"
        L += ["\tQuery Text: " + Q3,
              "\tNested Loop  (cost=1.00..500.00 rows=50 width=64) (actual time=0.5..%d.0 rows=40 loops=1)" % (1100 if slow else 670),
              "\t  ->  Index Scan using %s on card_event e  (cost=0.43..300.00 rows=50 width=48) (actual time=0.1..600.0 rows=40 loops=1)" % idx,
              "\t        Index Cond: (card_id = 77)" if not slow else "\t        Index Cond: (created_at > (now() - '1 day'::interval))",
              "\t  ->  Index Scan using card_pkey on card k  (cost=0.29..4.00 rows=1 width=16) (actual time=0.01..0.01 rows=1 loops=40)",
              "\t        Index Cond: (id = e.card_id)"]
    Q4 = "SELECT bank_code, sum(amount) FROM settlement_line GROUP BY bank_code"
    for i, ms in enumerate((810000, 420000, 300000, 330000, 300000)):
        w("0%d:30:00" % (3 + i), 5000 + i, "report_ro", "dwh", "LOG", "duration: %d.000 ms  statement: %s" % (ms, Q4))
    for i in range(12):
        w("06:%02d:00" % i, 6000 + i, "report_ro", "dwh", "LOG",
          'temporary file: path "base/pgsql_tmp/pgsql_tmp6%03d.0", size %d' % (i, 150000000 + i * 1000000))
        L.append("2026-12-10 06:%02d:00.120 +03 [%d] %s STATEMENT:  %s" % (
            i, 6000 + i, ("user=report_ro,db=dwh,app=psql,client=10.1.2.4" if prefix_style == "kv" else "report_ro dwh"), Q4))
    for i in range(8):
        w("07:%02d:00" % i, 7000 + i, "risk_app", "riskdb", "ERROR", "canceling statement due to statement timeout")
    return "\n".join(L) + "\n"


def test_advisor(rel, facts, expect, title):
    print("\n[%s]" % title)
    mod = load(rel)
    fs, meta = mod.analyze(facts)
    for param, sev in expect:
        check("%s -> %s" % (param, sev), sev in sev_of(fs, param))
    check("skor 0-100 arası (%d)" % fs.score(), 0 <= fs.score() <= 100)
    with tempfile.TemporaryDirectory() as d:
        fp = os.path.join(d, "facts.json")
        with open(fp, "w", encoding="utf-8") as f:
            json.dump(facts, f)
        for fmt in ("text", "md", "html", "json"):
            out = os.path.join(d, "r." + fmt)
            rc, msg = run_cli(rel, ["--facts", fp, "--format", fmt, "-o", out])
            check("CLI --format %s" % fmt, rc == 0 and os.path.getsize(out) > 500)
        rc, msg = run_cli(rel, ["--facts", fp])
        check("CLI ekran çıktısı", rc == 0 and "SKOR" in msg)


def main():
    test_advisor("postgresql/advisor/pg_config_advisor.py", pg_facts(), [
        ("shared_buffers", "UYARI"), ("work_mem", "KRİTİK"), ("random_page_cost", "UYARI"),
        ("max_connections", "UYARI"), ("max_wal_size", "UYARI"), ("max_slot_wal_keep_size", "UYARI"),
        ("pasif replication slot", "UYARI"), ("password_encryption", "UYARI"),
        ("shared_preload_libraries", "ÖNERİ"), ("transparent_hugepage", "UYARI"), ("jit", "ÖNERİ"),
        ("fsync", "OK")], "PostgreSQL danışmanı")
    test_advisor("mysql/advisor/mysql_config_advisor.py", mysql_facts(), [
        ("innodb_buffer_pool_size", "UYARI"), ("sort_buffer_size", "UYARI"), ("innodb_redo_log_capacity", "UYARI"),
        ("innodb_flush_log_at_trx_commit", "UYARI"), ("sync_binlog", "UYARI"), ("binlog_format", "UYARI"),
        ("binlog_expire_logs_seconds", "UYARI"), ("local_infile", "UYARI"), ("read_only", "UYARI"),
        ("MyISAM tablolar", "ÖNERİ"), ("innodb_io_capacity", "ÖNERİ"), ("thread_cache_size", "ÖNERİ"),
        ("replica_parallel_workers", "ÖNERİ"), ("buffer pool hit oranı", "UYARI")], "MySQL danışmanı")
    test_advisor("couchbase/advisor/cb_config_advisor.py", cb_facts(), [
        ("node durumu: n3", "KRİTİK"), ("sessions: replica", "KRİTİK"), ("sessions: quota", "KRİTİK"),
        ("auto-failover", "KRİTİK"), ("balanced", "UYARI"), ("swap kullanımı", "UYARI"),
        ("servis quota toplamı: n1", "KRİTİK"), ("XDCR", "UYARI"), ("tlsMinVersion", "UYARI"),
        ("Data + Index/Query", "ÖNERİ"), ("server group", "ÖNERİ"), ("sessions: compression", "ÖNERİ")],
        "Couchbase danışmanı")

    print("\n[PostgreSQL log raporu]")
    mod = load("postgresql/logs/pg_log_report.py")
    A = mod.analyze(mod.iter_entries([os.path.join(FIX, "postgresql-sample.log")]))
    check("yavaş sorgu kalıbı = 2 (literal'ler normalleşti)", len(A["slow"]) == 2)
    check("yavaş sorgu adedi = 3", sum(s["n"] for s in A["slow"].values()) == 3)
    check("çok satırlı sorgu birleşti", any("GROUP BY region" in fp for fp in A["slow"]))
    check("duplicate key hatası 2 kez gruplandı",
          any(v["n"] == 2 and "duplicate key" in k[1] for k, v in A["errors"].items()))
    check("deadlock = 1", len(A["deadlocks"]) == 1)
    check("kilit bekleme ShareLock", A["locks"]["ShareLock"][0] == 1)
    check("checkpoint 2 adet, sebep wal", len(A["ckpt"]) == 2 and A["ckpt_reason"]["wal"] == 1)
    check("autovacuum süresi 42.7 sn", abs(A["vac"]["shop.public.orders"]["elapsed"] - 42.7) < 0.01)
    check("temp file 500MB", sum(v[1] for v in A["temp"].values()) == 524288000)
    check("auth hatası 2 (şifre + pg_hba)", sum(A["authfail"].values()) == 2)
    labels = [e[1] for e in A["events"]]
    check("OOM kill olayı", any("SIGKILL" in l for l in labels))
    check("disk dolu olayı", any("Disk dolu" in l for l in labels))
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "pg.html")
        rc, msg = run_cli("postgresql/logs/pg_log_report.py", [os.path.join(FIX, "postgresql-sample.log"), "-o", out])
        check("CLI HTML üretimi", rc == 0 and "<svg" in open(out, encoding="utf-8").read())

    print("\n[PostgreSQL log: öneri motoru senaryoları]")
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "scenario.log")
        with open(path, "w", encoding="utf-8") as f:
            f.write(scenario_log())
        A = mod.analyze(mod.iter_entries([path]))
        recs = mod.recommend(A, False)
        titles = " | ".join(r[1] for r in recs)
        for needle in ("Kaba kuvvet", "vacuum'u engelliyor", "Wraparound", "kilit alamadığı", "Sıcak satır",
                       "'report' rolü için work_mem", "Kısa ömürlü bağlantılar", "açık transaction'la kopuyor",
                       "çok sık tetikleniyor", "Hata patlaması"):
            check("öneri: " + needle, needle in titles)
        bf = mod.brute_force(A)
        check("brute-force host 10.6.6.6 tespit", "10.6.6.6" in bf and bf["10.6.6.6"][1] >= 20)
        q = A["lockq"][[k for k in A["lockq"] if k.startswith("UPDATE stock")][0]]
        check("bloklayan sorgu pid'den bulundu", any(b.startswith("UPDATE stock") for b in q["blockers"]))
        v = A["vac"]["shop.public.orders"]
        check("silinemeyen ölü satır ve XID yaşı", v["notrem_max"] == 250000 and v["xid_age_max"] == 1500000)
        check("KRİTİK öneriler en üstte", recs[0][0] == "KRİTİK")
        out = os.path.join(d, "s.html")
        rc, msg = run_cli("postgresql/logs/pg_log_report.py", [path, "-o", out])
        html_text = open(out, encoding="utf-8").read()
        check("HTML: 'Ne Yapmalı?' bölümü ve anomali işareti", rc == 0 and "Ne Yapmalı?" in html_text and "class='mark'" in html_text)

    print("\n[PostgreSQL log: plan analizi, kullanıcı hataları, Linux sinyalleri]")
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "plans.log")
        with open(path, "w", encoding="utf-8") as f:
            f.write(plan_scenario_log())
        A = mod.analyze(mod.iter_entries([path]))
        check("16 plan okundu (text + JSON)", A["plan_n"] == 16)
        ch = mod.plan_changes(A)
        check("orders sorgusunda plan gerilemesi", bool(ch) and ch[0]["regressed"] and "orders" in ch[0]["fp"])
        diffs, steps = mod.revert_steps(ch[0])
        check("fark: Index Scan -> Seq Scan", any("Index Scan (ix_orders_customer) → Seq Scan" in x for x in diffs))
        check("dönüş adımları: ANALYZE + kaybolan index + EXPLAIN",
              "ANALYZE orders;" in steps and "ix_orders_customer" in steps and "EXPLAIN (ANALYZE, BUFFERS)" in steps)
        P = [P for fp, P in A["plans"].items() if "order_items" in fp][0]
        dg = mod.diagnose_plan(list(P["variants"].values())[0]["nodes"], P["query"], "report", 0)
        check("Nested Loop içinde Seq Scan + join index önerisi",
              any(x[1].startswith("Nested Loop") and "ON order_items (customer_id)" in x[3] for x in dg))
        check("satır tahmini hatası kaynağı customers taraması",
              any(x[1] == "Satır tahmini hatalı" and "customers" in x[2] for x in dg))
        P = [P for fp, P in A["plans"].items() if "events" in fp][0]
        check("JSON plan: sort diske taştı", any(x[1] == "Sort diske taştı" for x in
                                                 mod.diagnose_plan(list(P["variants"].values())[0]["nodes"], "", "r", 0)))
        q, nodes = mod.parse_plan("Query Text: SELECT 1\nSeq Scan on t  (cost=0.00..1.00 rows=10 width=4) (actual rows=50000 loops=1)\n"
                                  "  Filter: ((a = 1) AND (b = 2))\n  Rows Removed by Filter: 10")
        check("bağımlı sütunlar için CREATE STATISTICS",
              any("CREATE STATISTICS" in x[3] and "ON a, b FROM t" in x[3] for x in mod.diagnose_plan(nodes, q, "u", 0)))
        node = mod._derive(mod._node(0, "Seq Scan", None, "users", None, 1, 1, 1, None,
                                     ["Filter: (lower((email)::text) = 'a@b.c'::text)"]))
        check("fonksiyonlu filtre -> ifade index'i", "lower(email)" in (mod.index_advice(node) or ("", ""))[1])
        check("zamanla yavaşlayan sorgu (tickets)", any("tickets" in x[0] for x in mod.sudden_slow(A)))
        st = mod.slow_storms(A)
        check("sistem kaynaklı yavaşlama anı + checkpoint çakışması", len(st) == 1 and st[0][2])
        check("checkpoint fsync 12.5 sn", bool(A["ckpt_sync"]) and A["ckpt_sync"][0][2] == 12.5)
        check("kullanıcı hataları: app 31, etl 5 FATAL",
              A["uerr"]["app"]["n"] == 31 and A["uerr"]["etl"]["lv"]["FATAL"] == 5)
        titles = " | ".join(r[1] for r in mod.recommend(A, False))
        for needle in ("planı değişti", "Nested Loop içinde", "yeni süreç açamıyor", "Açık dosya limiti",
                       "zamanla yavaşladı", "Sistem kaynaklı", "fsync"):
            check("öneri: " + needle, needle in titles)
        out = os.path.join(d, "p.html")
        rc, msg = run_cli("postgresql/logs/pg_log_report.py", [path, "-o", out])
        h = open(out, encoding="utf-8").read() if rc == 0 else ""
        check("HTML: plan ve kullanıcı bölümleri", rc == 0 and "Sorgu Planları" in h and "Kullanıcı Bazında Hatalar" in h
              and "Eski (hızlı) plana dönüş" in h)

    print("\n[PostgreSQL log v2.1: prefix, uzman teşhisleri, tam metin ve butonlar]")
    with tempfile.TemporaryDirectory() as d:
        kv, plain = os.path.join(d, "kv.log"), os.path.join(d, "plain.log")
        with open(kv, "w", encoding="utf-8") as f:
            f.write(realistic_log("kv"))
        with open(plain, "w", encoding="utf-8") as f:
            f.write(realistic_log("plain"))
        A = mod.analyze(mod.iter_entries([kv]))
        check("user=..,db=.. prefix otomatik okundu", mod.parse_problem(A) is None and
              sorted(A["slow"][[k for k in A["slow"] if "merchant_member" in k][0]]["users"]) == ["geo_batch"])
        B = mod.analyze(mod.iter_entries([plain]))
        check("okunamayan prefix uyarı veriyor", mod.parse_problem(B) is not None and
              any(r[1].startswith("Kullanıcı ve veritabanı adı") for r in mod.recommend(B, False)))
        C = mod.analyze(mod.iter_entries([plain], "%m [%p] %u %d "))
        check("--prefix ile okunuyor", mod.parse_problem(C) is None and "risk_app" in C["uerr"])
        rx = mod.prefix_to_regex("%m [%p] %q%u@%d ")
        check("prefix regex: %q sonrası opsiyonel", rx.match("2026-12-10 01:00:00.1 +03 [12] ") is not None and
              rx.match("2026-12-10 01:00:00.1 +03 [12] app@shop ").group("user") == "app")

        def diag(word):
            P = [P for fp, P in A["plans"].items() if word in fp][0]
            w = max(P["variants"].values(), key=lambda v: v["max"])
            return mod.diagnose_plan(w["nodes"], P["query"], mod.role_of(P["users"]), w["max"])
        dg = diag("wallet_audit")
        est = [x for x in dg if x[1] == "Satır tahmini hatalı"]
        check("join tahmin hatası: alt tablolar ANALYZE (yer tutucu yok)",
              est and "ANALYZE payment_tx, wallet_audit;" in est[0][3] and "<tablo>" not in est[0][3]
              and "FROM wallet_audit wa_1 WHERE" in est[0][3])
        check("anti-join kalıbı -> NOT EXISTS önerisi", est and "NOT EXISTS" in est[0][3] and "wa_1.ref_no" in est[0][3])
        dg = diag("merchant_member")
        seq = [x for x in dg if x[1] == "Seçici filtreye rağmen Seq Scan"]
        check("IS NULL OR filtresi -> partial index",
              seq and "ON merchant_member (country_code)" in seq[0][3] and
              "WHERE ((geocode_latitude IS NULL) OR (geocode_longitude IS NULL))" in seq[0][3])
        check("dönen satır oranı okunur", seq and "her 11,597,206 satırda 1" in seq[0][2])
        check("fazla tahmin -> CREATE STATISTICS (mcv)",
              any(x[1] == "Satır tahmini hatalı" and "mcv" in x[3] and "geocode_latitude" in x[3] for x in dg))
        ch = [c for c in mod.plan_changes(A) if "card_event" in c["fp"]][0]
        hint = mod.composite_hint(ch["best"][1]["nodes"], [v for s2, v in ch["variants"] if v is not ch["best"][1]][0]["nodes"])
        check("iki index arasında kararsız plan -> bileşik index", hint and "(card_id, created_at)" in hint[3])
        recs = mod.recommend(A, False)
        long_q = [r for r in recs if r[1].startswith("Dakikalarca süren sorgu")]
        check("13.5 dk sorgu KRİTİK ve gerçek rol adıyla", long_q and long_q[0][0] == "KRİTİK" and '"report_ro"' in long_q[0][3])
        check("öneriler ilgili karta link veriyor", all(r[4] for r in recs if r[1].startswith("Plan teşhisi")))
        wm = [r for r in recs if "work_mem" in r[1]]
        check("work_mem önerisi gerçek rol adıyla", wm and "report_ro" in wm[0][1])
        check("pretty_sql: LEFT JOIN bölünmüyor, tırnak içi korunuyor",
              mod.pretty_sql("SELECT 1 FROM a LEFT JOIN b ON b.x = a.x WHERE a.s = 'x AND y'") ==
              "SELECT 1\nFROM a\nLEFT JOIN b ON b.x = a.x\nWHERE a.s = 'x AND y'")
        out = os.path.join(d, "r.html")
        rc, msg = run_cli("postgresql/logs/pg_log_report.py", [kv, "-o", out])
        h = open(out, encoding="utf-8").read() if rc == 0 else ""
        check("HTML: hızlı geçiş butonları ve hedef kartlar", rc == 0 and "class='jump'" in h and "id='a-recs'" in h
              and all(("id='%s'" % a[1:]) in h for a in re.findall(r"href='(#[a-z]{2}-[0-9a-f]{10})'", h)))
        check("HTML: sorgu tam metin (kısaltılmadan)", "settlement_line" in h and " …</code>" not in h and "Kopyala" in h)
        check("HTML: tam plan ve sorunlu satır işareti", "Rows Removed by Filter: 23194410</mark>" in h)
        check("HTML: bilinmeyen kullanıcı '?' yazmıyor", not re.search(r"[>\s,]\? \(\d+\)", h) and 'ALTER ROLE &quot;?&quot;' not in h)
        rc2, msg2 = run_cli("postgresql/logs/pg_log_report.py", [plain, "-o", out, "--prefix", "%m [%p] %u %d "])
        check("CLI --prefix", rc2 == 0 and "risk_app" in open(out, encoding="utf-8").read())

    print("\n[MySQL slow log raporu]")
    mod = load("mysql/logs/mysql_slowlog_report.py")
    A = mod.analyze(mod.iter_queries([os.path.join(FIX, "mysql-slow-sample.log")]))
    check("4 sorgu okundu", A["n"] == 4)
    check("3 kalıp (LIKE sorguları birleşti)", len(A["groups"]) == 3)
    g = [g for fp, g in A["groups"].items() if "LIKE" in fp][0]
    check("LIKE kalıbı 2 adet, toplam 7.6 sn", g["n"] == 2 and abs(g["qt"] - 7.6) < 0.001)
    tags = [t for _, t in mod.hints(g["sample"], g)]
    check("index adayı ipucu", any("Index adayı" in t for t in tags))
    check("baştaki % LIKE ipucu", any("LIKE" in t for t in tags))
    lock = [g for fp, g in A["groups"].items() if fp.startswith("UPDATE")][0]
    check("kilit beklemesi ipucu", any("kilit" in t for _, t in mod.hints(lock["sample"], lock)))
    check("veritabanı use ile atandı", A["dbs"]["dwh"] == 1 and A["dbs"]["shop"] == 3)
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "my.html")
        rc, msg = run_cli("mysql/logs/mysql_slowlog_report.py", [os.path.join(FIX, "mysql-slow-sample.log"), "-o", out])
        check("CLI HTML üretimi", rc == 0 and "<svg" in open(out, encoding="utf-8").read())

    print("\n[.txt kopyaları]")
    exp = load("tools/export_txt.py")
    for rel in exp.SCRIPTS:
        dst = exp.txt_path(rel)
        same = os.path.exists(dst) and open(dst, "rb").read() == open(os.path.join(ROOT, rel), "rb").read()
        check("%s güncel (yoksa: python3 tools/export_txt.py)" % os.path.basename(dst), same)

    print("\n" + ("TÜM TESTLER GEÇTİ" if not FAILED else "%d TEST BAŞARISIZ: %s" % (len(FAILED), ", ".join(FAILED))))
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
