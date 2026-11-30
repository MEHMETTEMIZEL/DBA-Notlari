#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PostgreSQL Konfigürasyon Danışmanı  (dba-toolkit)
==================================================
PostgreSQL ayarlarını sunucunun donanımına ve iş yüküne göre değerlendirir,
her bulgu için gerekçe ve uygulanabilir komut üretir, 0-100 arası skor verir.

* SALT-OKUNUR: sadece pg_settings ve istatistik görünümlerini okur.
  Hiçbir ayarı DEĞİŞTİRMEZ; önerilen komutları siz incelersiniz.
* Bağımlılık yok: Python 3.6+ standart kütüphane ve `psql` istemcisi.
* En doğru sonuç için DB sunucusunun kendisinde çalıştırın (RAM, CPU, disk ve
  OS ayarları yerelden okunur). Uzaktan çalıştırırken --ram-gb/--cpus verin.

Kullanım:
  python3 pg_config_advisor.py                       # yerel, peer auth
  python3 pg_config_advisor.py -h db1 -U postgres --profile oltp
  python3 pg_config_advisor.py --format html -o rapor.html
  python3 pg_config_advisor.py --dump-facts facts.json   # sadece veri topla
  python3 pg_config_advisor.py --facts facts.json        # çevrimdışı analiz

Şifre: PGPASSWORD ortam değişkeni veya ~/.pgpass (komut satırına yazmayın).
"""
import argparse
import datetime
import html
import json
import os
import subprocess
import sys

VERSION = "1.0.0"
GB = 1024 ** 3
MB = 1024 ** 2

# === COMMON-BEGIN === (tools/sync_common.py ile tüm danışmanlara kopyalanır; burada düzenleyin)
# --------------------------------------------------------------------------- #
# Ortak: OS bilgisi (Linux)
# --------------------------------------------------------------------------- #
def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except (IOError, OSError):
        return None


def _bracket(val):
    """'always [madvise] never' -> 'madvise'"""
    if val and "[" in val:
        return val.split("[", 1)[1].split("]", 1)[0]
    return val


def collect_os():
    info = {"platform": sys.platform, "cpus": os.cpu_count()}
    mem = _read("/proc/meminfo")
    if mem:
        for line in mem.splitlines():
            if line.startswith("MemTotal:"):
                info["mem_total"] = int(line.split()[1]) * 1024
    info["swappiness"] = _read("/proc/sys/vm/swappiness")
    info["overcommit_memory"] = _read("/proc/sys/vm/overcommit_memory")
    info["thp_enabled"] = _bracket(_read("/sys/kernel/mm/transparent_hugepage/enabled"))
    rot = []
    try:
        for dev in os.listdir("/sys/block"):
            if dev.startswith(("loop", "ram", "sr", "zram")):
                continue
            r = _read("/sys/block/%s/queue/rotational" % dev)
            if r in ("0", "1"):
                rot.append(r)
    except OSError:
        pass
    if rot:
        info["disk_guess"] = "hdd" if "1" in rot else "ssd"
    return info


# --------------------------------------------------------------------------- #
# Ortak: rapor
# --------------------------------------------------------------------------- #
SEV = ["KRİTİK", "UYARI", "ÖNERİ", "OK"]
PENALTY = {"KRİTİK": 15, "UYARI": 5, "ÖNERİ": 1, "OK": 0}
ANSI = {"KRİTİK": "\033[1;31m", "UYARI": "\033[33m", "ÖNERİ": "\033[36m", "OK": "\033[32m"}


class Findings(object):
    def __init__(self):
        self.items = []

    def add(self, sev, cat, param, current, recommended, reason, fix=""):
        self.items.append({"sev": sev, "cat": cat, "param": param,
                           "current": str(current), "recommended": str(recommended),
                           "reason": reason, "fix": fix})

    def ok(self, cat, param, current, reason="Uygun"):
        self.add("OK", cat, param, current, current, reason)

    def score(self):
        return max(0, 100 - sum(PENALTY[i["sev"]] for i in self.items))

    def sorted(self):
        return sorted(self.items, key=lambda i: (SEV.index(i["sev"]), i["cat"], i["param"]))


def render_text(title, meta, fs, color=True, show_ok=False):
    c = (lambda s: ANSI[s]) if color else (lambda s: "")
    r = "\033[0m" if color else ""
    out = ["", "=" * 78, title, "=" * 78]
    for k, v in meta:
        out.append("  %-22s %s" % (k + ":", v))
    counts = {s: sum(1 for i in fs.items if i["sev"] == s) for s in SEV}
    out.append("")
    out.append("  SKOR: %d/100   |  KRİTİK %d  UYARI %d  ÖNERİ %d  OK %d" % (
        fs.score(), counts["KRİTİK"], counts["UYARI"], counts["ÖNERİ"], counts["OK"]))
    out.append("-" * 78)
    for i in fs.sorted():
        if i["sev"] == "OK" and not show_ok:
            continue
        out.append("%s[%s]%s %s  (%s)" % (c(i["sev"]), i["sev"], r, i["param"], i["cat"]))
        out.append("     mevcut: %-20s öneri: %s" % (i["current"], i["recommended"]))
        out.append("     neden : %s" % i["reason"])
        if i["fix"]:
            for line in i["fix"].splitlines():
                out.append("     uygula: %s" % line)
        out.append("")
    if not show_ok:
        out.append("  (Uygun bulunan %d kontrolü görmek için --show-ok)" % counts["OK"])
    out.append("  Not: Öneriler başlangıç noktasıdır; production'a almadan önce test ortamında ölçün.")
    return "\n".join(out)


def render_md(title, meta, fs):
    out = ["# " + title, ""]
    for k, v in meta:
        out.append("- **%s:** %s" % (k, v))
    out += ["", "**Skor: %d/100**" % fs.score(), "",
            "| Seviye | Kategori | Parametre | Mevcut | Öneri | Neden | Uygula |",
            "|---|---|---|---|---|---|---|"]
    for i in fs.sorted():
        out.append("| %s | %s | `%s` | %s | %s | %s | %s |" % (
            i["sev"], i["cat"], i["param"], i["current"], i["recommended"],
            i["reason"].replace("|", "/"), ("`" + i["fix"].replace("\n", "` `") + "`") if i["fix"] else ""))
    return "\n".join(out) + "\n"


def render_html(title, meta, fs):
    colors = {"KRİTİK": "#d92d20", "UYARI": "#dc6803", "ÖNERİ": "#1570ef", "OK": "#079455"}
    rows = []
    for i in fs.sorted():
        rows.append("<tr class='s-%d'><td><span class='b' style='background:%s'>%s</span></td>"
                    "<td>%s</td><td><code>%s</code></td><td>%s</td><td><b>%s</b></td><td>%s</td><td><pre>%s</pre></td></tr>" % (
                        SEV.index(i["sev"]), colors[i["sev"]], i["sev"], html.escape(i["cat"]),
                        html.escape(i["param"]), html.escape(i["current"]), html.escape(i["recommended"]),
                        html.escape(i["reason"]), html.escape(i["fix"])))
    sc = fs.score()
    sc_color = "#079455" if sc >= 85 else "#dc6803" if sc >= 60 else "#d92d20"
    metas = "".join("<div><span>%s</span><b>%s</b></div>" % (html.escape(k), html.escape(str(v))) for k, v in meta)
    return """<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>%(t)s</title>
<style>
:root{--bg:#fff;--fg:#1d2939;--mut:#667085;--line:#eaecf0;--card:#f9fafb}
@media (prefers-color-scheme:dark){:root{--bg:#0c111d;--fg:#f5f5f6;--mut:#94969c;--line:#1f242f;--card:#161b26}}
body{background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,Segoe UI,Arial,sans-serif;margin:0;padding:24px}
h1{font-size:20px;margin:0 0 16px}.meta{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:8px;margin-bottom:16px}
.meta div{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 12px}.meta span{display:block;color:var(--mut);font-size:12px}
.score{font-size:40px;font-weight:700;color:%(sc_color)s}.wrap{overflow-x:auto}
table{border-collapse:collapse;width:100%%}th,td{border-bottom:1px solid var(--line);padding:8px;text-align:left;vertical-align:top}
th{color:var(--mut);font-weight:600;font-size:12px}.b{color:#fff;border-radius:4px;padding:2px 6px;font-size:12px;white-space:nowrap}
pre{margin:0;white-space:pre-wrap;font-size:12px}code{font-size:13px}
label{color:var(--mut);font-size:13px}.hide-ok .s-3{display:none}
</style></head><body class="hide-ok"><h1>%(t)s</h1>
<div class="score">%(sc)d/100</div>
<div class="meta">%(meta)s</div>
<label><input type="checkbox" onchange="document.body.classList.toggle('hide-ok',!this.checked)"> Uygun (OK) kontrolleri göster</label>
<div class="wrap"><table><thead><tr><th>Seviye</th><th>Kategori</th><th>Parametre</th><th>Mevcut</th><th>Öneri</th><th>Neden</th><th>Uygula</th></tr></thead>
<tbody>%(rows)s</tbody></table></div>
<p style="color:var(--mut);font-size:12px">Öneriler başlangıç noktasıdır; production'a almadan önce test ortamında ölçün. Üreten: dba-toolkit</p>
</body></html>""" % {"t": html.escape(title), "sc": sc, "sc_color": sc_color, "meta": metas, "rows": "".join(rows)}


def fmt_bytes(b):
    if b is None:
        return "?"
    if b < 0:
        return "-1"
    if b >= GB and b % GB == 0:
        return "%dGB" % (b // GB)
    if b >= MB:
        return "%dMB" % round(b / MB)
    if b >= 1024:
        return "%dkB" % round(b / 1024)
    return "%dB" % b


def round_mb(b):
    return int(max(1, round(b / MB))) * MB


def os_checks(fs, osi, engine):
    """Veritabanı sunucusu için ortak Linux kontrolleri."""
    if not osi.get("swappiness") and not osi.get("thp_enabled"):
        return
    sw = osi.get("swappiness")
    if sw is not None and sw.isdigit():
        if int(sw) > 10:
            fs.add("ÖNERİ", "İşletim Sistemi", "vm.swappiness", sw, "1",
                   "Yüksek swappiness, bellek baskısında DB belleğinin swap'e itilmesine yol açar.",
                   "sysctl -w vm.swappiness=1  # kalıcı: /etc/sysctl.d/90-db.conf")
        else:
            fs.ok("İşletim Sistemi", "vm.swappiness", sw)
    thp = osi.get("thp_enabled")
    if thp:
        if thp == "always":
            fs.add("UYARI", "İşletim Sistemi", "transparent_hugepage", thp, "never",
                   "%s için THP 'always' gecikme sıçramalarına ve bellek şişmesine neden olur." % engine,
                   "echo never > /sys/kernel/mm/transparent_hugepage/enabled  # kalıcı: tuned profili / grub")
        else:
            fs.ok("İşletim Sistemi", "transparent_hugepage", thp)
# === COMMON-END ===


# --------------------------------------------------------------------------- #
# PostgreSQL veri toplama
# --------------------------------------------------------------------------- #
def psql(args, sql):
    cmd = ["psql", "-X", "-A", "-t", "-q", "-F", "\t", "-v", "ON_ERROR_STOP=1"]
    for flag, val in (("-h", args.host), ("-p", args.port), ("-U", args.user), ("-d", args.dbname)):
        if val:
            cmd += [flag, str(val)]
    cmd += ["-c", sql]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    out, err = p.communicate()
    if p.returncode != 0:
        raise RuntimeError("psql hatası: %s" % err.strip())
    return [line.split("\t") for line in out.splitlines() if line.strip()]


def collect(args):
    facts = {"engine": "postgresql", "collected_at": datetime.datetime.now().isoformat(timespec="seconds"),
             "settings": {}, "runtime": {}, "os": collect_os()}
    for name, setting, unit, source, context, vartype in psql(
            args, "SELECT name, setting, coalesce(unit,''), source, context, vartype FROM pg_settings"):
        facts["settings"][name] = {"setting": setting, "unit": unit, "source": source,
                                   "context": context, "vartype": vartype}
    row = psql(args, "SELECT pg_is_in_recovery(), (SELECT count(*) FROM pg_stat_activity), "
                     "(SELECT count(*) FROM pg_replication_slots), "
                     "(SELECT count(*) FROM pg_replication_slots WHERE NOT active), "
                     "(SELECT coalesce(sum(CASE WHEN has_database_privilege(datname, 'CONNECT') "
                     "THEN pg_database_size(datname) END),0) FROM pg_database), "
                     "current_setting('server_version'), inet_server_addr() IS NULL")[0]
    rt = facts["runtime"]
    rt["is_replica"] = row[0] == "t"
    rt["connections"] = int(row[1])
    rt["slots"] = int(row[2])
    rt["inactive_slots"] = int(row[3])
    rt["total_db_bytes"] = int(row[4])
    rt["version"] = row[5]
    rt["local_socket"] = row[6] == "t"
    rt["extensions"] = [r[0] for r in psql(args, "SELECT extname FROM pg_extension")]
    vnum = int(facts["settings"]["server_version_num"]["setting"])
    try:
        if vnum >= 170000:
            cp = psql(args, "SELECT num_timed, num_requested FROM pg_stat_checkpointer")[0]
        else:
            cp = psql(args, "SELECT checkpoints_timed, checkpoints_req FROM pg_stat_bgwriter")[0]
        rt["checkpoints_timed"], rt["checkpoints_req"] = int(cp[0]), int(cp[1])
    except (RuntimeError, IndexError, ValueError):
        pass
    return facts


# --------------------------------------------------------------------------- #
# PostgreSQL analiz kuralları
# --------------------------------------------------------------------------- #
UNIT = {"B": 1, "kB": 1024, "MB": MB, "GB": GB, "TB": 1024 * GB}


class PG(object):
    def __init__(self, facts):
        self.s = facts["settings"]

    def has(self, n):
        return n in self.s

    def raw(self, n):
        return self.s[n]["setting"] if n in self.s else None

    def bytes(self, n):
        if n not in self.s:
            return None
        v = float(self.s[n]["setting"])
        if v < 0:
            return -1
        unit = self.s[n]["unit"]
        num = "".join(ch for ch in unit if ch.isdigit())
        suf = unit[len(num):]
        return int(v * (int(num) if num else 1) * UNIT.get(suf, 1))

    def num(self, n):
        try:
            return float(self.s[n]["setting"])
        except (KeyError, ValueError):
            return None

    def fix(self, n, value):
        ctx = self.s.get(n, {}).get("context")
        tail = {"postmaster": "-- RESTART gerekir",
                "sighup": "SELECT pg_reload_conf();",
                "superuser": "SELECT pg_reload_conf();",
                "user": "SELECT pg_reload_conf();"}.get(ctx, "SELECT pg_reload_conf();")
        return "ALTER SYSTEM SET %s = '%s';\n%s" % (n, value, tail)


def analyze(facts, ram=None, cpus=None, disk=None, profile="oltp"):
    pg = PG(facts)
    osi = facts.get("os", {})
    rt = facts.get("runtime", {})
    ram = ram or osi.get("mem_total")
    cpus = cpus or osi.get("cpus") or 4
    disk = disk or osi.get("disk_guess") or "ssd"
    fs = Findings()
    M = "Bellek"

    max_conn = pg.num("max_connections") or 100

    # --- Bellek ------------------------------------------------------------ #
    sb = pg.bytes("shared_buffers")
    if ram:
        rec_sb = round_mb(min(ram * 0.25, 64 * GB))
        ratio = sb / ram
        if ratio < 0.15:
            fs.add("UYARI", M, "shared_buffers", fmt_bytes(sb), fmt_bytes(rec_sb),
                   "RAM'in %%%d'i. PostgreSQL için başlangıç önerisi RAM'in %%25'i." % (ratio * 100),
                   pg.fix("shared_buffers", fmt_bytes(rec_sb)))
        elif ratio > 0.40:
            fs.add("UYARI", M, "shared_buffers", fmt_bytes(sb), fmt_bytes(rec_sb),
                   "RAM'in %%%d'i. Çok büyük shared_buffers OS cache'i ezer ve checkpoint yükünü artırır." % (ratio * 100),
                   pg.fix("shared_buffers", fmt_bytes(rec_sb)))
        else:
            fs.ok(M, "shared_buffers", fmt_bytes(sb), "RAM'in %%%d'i" % (ratio * 100))

        ecs = pg.bytes("effective_cache_size")
        rec_ecs = round_mb(ram * 0.70)
        if ecs < ram * 0.5:
            fs.add("ÖNERİ", M, "effective_cache_size", fmt_bytes(ecs), fmt_bytes(rec_ecs),
                   "Planner'a OS cache dahil kullanılabilir belleği söyler; düşükse index kullanımını gereksiz yere azaltır. Bellek ayırmaz.",
                   pg.fix("effective_cache_size", fmt_bytes(rec_ecs)))
        else:
            fs.ok(M, "effective_cache_size", fmt_bytes(ecs))

        wm = pg.bytes("work_mem")
        share = {"oltp": 0.25, "mixed": 0.35, "olap": 0.5}[profile]
        rec_wm = round_mb(max(4 * MB, min((ram - sb) * share / max_conn, 1 * GB)))
        if wm * max_conn > ram:
            fs.add("KRİTİK", M, "work_mem", fmt_bytes(wm), fmt_bytes(rec_wm),
                   "work_mem × max_connections (%s) RAM'i aşıyor; eş zamanlı sort/hash'lerde OOM riski." % fmt_bytes(wm * max_conn),
                   pg.fix("work_mem", fmt_bytes(rec_wm)))
        elif wm < rec_wm / 4:
            fs.add("ÖNERİ", M, "work_mem", fmt_bytes(wm), fmt_bytes(rec_wm),
                   "Düşük work_mem sort/hash işlemlerini diske (temp file) taşır. Not: sorgu başına birden çok kez ayrılabilir.",
                   pg.fix("work_mem", fmt_bytes(rec_wm)))
        else:
            fs.ok(M, "work_mem", fmt_bytes(wm))

        mwm = pg.bytes("maintenance_work_mem")
        rec_mwm = round_mb(min(max(ram * 0.05, 256 * MB), 2 * GB))
        if mwm < rec_mwm / 2:
            fs.add("ÖNERİ", M, "maintenance_work_mem", fmt_bytes(mwm), fmt_bytes(rec_mwm),
                   "VACUUM, CREATE INDEX ve restore süresini doğrudan etkiler.",
                   pg.fix("maintenance_work_mem", fmt_bytes(rec_mwm)))
        else:
            fs.ok(M, "maintenance_work_mem", fmt_bytes(mwm))

        hp = pg.raw("huge_pages")
        if sb >= 8 * GB and hp != "on":
            fs.add("ÖNERİ", M, "huge_pages", hp, "on",
                   "shared_buffers 8GB+ iken huge pages TLB baskısını ve page table belleğini ciddi azaltır. Önce OS'te vm.nr_hugepages ayarlanmalı.",
                   pg.fix("huge_pages", "on"))
    else:
        fs.add("ÖNERİ", M, "RAM bilgisi", "bilinmiyor", "--ram-gb",
               "Bellek kuralları atlandı. Script'i DB sunucusunda çalıştırın veya --ram-gb verin.")

    # --- Bağlantılar ------------------------------------------------------- #
    C = "Bağlantı"
    if max_conn > 500:
        fs.add("UYARI", C, "max_connections", int(max_conn), "200-300 + PgBouncer",
               "Her bağlantı ayrı bir süreçtir; yüksek değer bellek ve lock contention üretir. Connection pooler kullanın.",
               pg.fix("max_connections", "300"))
    else:
        fs.ok(C, "max_connections", int(max_conn))
    if rt.get("connections") is not None and rt["connections"] > max_conn * 0.8:
        fs.add("UYARI", C, "aktif bağlantı", rt["connections"], "< %d" % int(max_conn * 0.8),
               "Bağlantıların %80'inden fazlası kullanımda; ani artışta 'too many clients' hatası alınır.")
    iit = pg.num("idle_in_transaction_session_timeout")
    if iit == 0:
        fs.add("ÖNERİ", C, "idle_in_transaction_session_timeout", "0 (kapalı)", "10min",
               "Açık bırakılan transaction'lar vacuum'u engeller ve bloat üretir.",
               pg.fix("idle_in_transaction_session_timeout", "10min"))
    else:
        fs.ok(C, "idle_in_transaction_session_timeout", pg.raw("idle_in_transaction_session_timeout"))

    # --- Disk / Planner ---------------------------------------------------- #
    D = "Disk ve Planner"
    rpc = pg.num("random_page_cost")
    if disk == "ssd" and rpc and rpc > 2:
        fs.add("UYARI", D, "random_page_cost", rpc, "1.1",
               "SSD/NVMe/SAN'da rastgele okuma neredeyse sıralı kadar hızlıdır; 4 değeri planner'ı seq scan'e iter.",
               pg.fix("random_page_cost", "1.1"))
    else:
        fs.ok(D, "random_page_cost", rpc)
    eic = pg.num("effective_io_concurrency")
    if disk == "ssd" and eic is not None and eic < 100:
        fs.add("ÖNERİ", D, "effective_io_concurrency", int(eic), "200",
               "SSD'lerde bitmap heap scan için eş zamanlı I/O isteği sayısı.",
               pg.fix("effective_io_concurrency", "200"))
    elif eic is not None:
        fs.ok(D, "effective_io_concurrency", int(eic))
    if profile == "oltp" and pg.raw("jit") == "on":
        fs.add("ÖNERİ", D, "jit", "on", "off",
               "OLTP'de kısa sorgularda JIT derleme süresi kazançtan fazla olabilir; gecikme sıçramaları görülür.",
               pg.fix("jit", "off"))
    ppg = pg.num("max_parallel_workers_per_gather")
    if profile == "olap" and ppg is not None and ppg < max(2, cpus // 4):
        rec = max(2, cpus // 4)
        fs.add("ÖNERİ", D, "max_parallel_workers_per_gather", int(ppg), rec,
               "Analitik sorgularda paralel tarama süresi kısaltır.",
               pg.fix("max_parallel_workers_per_gather", rec))

    # --- WAL / Checkpoint -------------------------------------------------- #
    W = "WAL ve Checkpoint"
    mws = pg.bytes("max_wal_size")
    timed, req = rt.get("checkpoints_timed"), rt.get("checkpoints_req")
    if timed is not None and req is not None and timed + req > 20 and req / float(timed + req) > 0.2:
        rec = fmt_bytes(max(mws * 2, 4 * GB))
        fs.add("UYARI", W, "max_wal_size", fmt_bytes(mws), rec,
               "Checkpoint'lerin %%%d'i WAL dolduğu için zorunlu tetikleniyor (requested). Bu I/O dalgalanması ve full-page write artışı demek." % (100 * req / float(timed + req)),
               pg.fix("max_wal_size", rec))
    elif mws is not None and mws <= 1 * GB:
        fs.add("ÖNERİ", W, "max_wal_size", fmt_bytes(mws), "4GB",
               "Varsayılan 1GB production yazma yükü için genelde küçüktür.",
               pg.fix("max_wal_size", "4GB"))
    else:
        fs.ok(W, "max_wal_size", fmt_bytes(mws))
    cct = pg.num("checkpoint_completion_target")
    if cct is not None and cct < 0.9:
        fs.add("ÖNERİ", W, "checkpoint_completion_target", cct, "0.9",
               "Checkpoint yazmalarını aralığa yayarak I/O sıçramalarını azaltır.",
               pg.fix("checkpoint_completion_target", "0.9"))
    wc = pg.raw("wal_compression")
    if wc in ("off", None):
        fs.add("ÖNERİ", W, "wal_compression", wc, "lz4",
               "Full-page write'ları sıkıştırarak WAL hacmini ve replikasyon trafiğini azaltır (PG15+: lz4/zstd, derleme destekliyorsa; değilse 'on').",
               pg.fix("wal_compression", "lz4"))
    else:
        fs.ok(W, "wal_compression", wc)

    # --- Dayanıklılık ------------------------------------------------------ #
    R = "Dayanıklılık"
    for n in ("fsync", "full_page_writes"):
        if pg.raw(n) == "off":
            fs.add("KRİTİK", R, n, "off", "on",
                   "Elektrik kesintisi veya çökme durumunda VERİ BOZULMASI riski.", pg.fix(n, "on"))
        else:
            fs.ok(R, n, pg.raw(n))
    if pg.raw("synchronous_commit") == "off":
        fs.add("UYARI", R, "synchronous_commit", "off", "on (veya bilinçli karar)",
               "Çökmede son commit'ler kaybolabilir. Bilinçli bir performans kararıysa dokümante edin.")
    if pg.raw("data_checksums") == "off":
        fs.add("ÖNERİ", R, "data_checksums", "off", "on",
               "Sessiz disk bozulmasını tespit eder. Açmak için küme kapalıyken pg_checksums --enable gerekir (veya PG18 upgrade'inde yeni kümede).")

    # --- Autovacuum -------------------------------------------------------- #
    V = "Autovacuum"
    if pg.raw("autovacuum") == "off":
        fs.add("KRİTİK", V, "autovacuum", "off", "on",
               "Kapalı autovacuum bloat ve transaction ID wraparound (veritabanının durması) riski yaratır.",
               pg.fix("autovacuum", "on"))
    else:
        fs.ok(V, "autovacuum", "on")
    amw = pg.num("autovacuum_max_workers")
    rec_amw = min(max(3, cpus // 4), 8)
    if amw is not None and amw < rec_amw:
        fs.add("ÖNERİ", V, "autovacuum_max_workers", int(amw), rec_amw,
               "Çok tablolu/büyük veritabanlarında vacuum kuyruğunun birikmesini önler.",
               pg.fix("autovacuum_max_workers", rec_amw))
    acl = pg.num("autovacuum_vacuum_cost_limit")
    vcl = pg.num("vacuum_cost_limit") or 200
    eff = vcl if acl in (None, -1) else acl
    if disk == "ssd" and eff <= 200:
        fs.add("ÖNERİ", V, "autovacuum_vacuum_cost_limit", int(acl) if acl is not None else "?", "1000",
               "Varsayılan limit (200) HDD dönemine göredir; SSD'de autovacuum'u gereksiz yavaşlatır ve bloat birikir.",
               pg.fix("autovacuum_vacuum_cost_limit", "1000"))
    sf = pg.num("autovacuum_vacuum_scale_factor")
    if sf is not None and sf >= 0.2:
        fs.add("ÖNERİ", V, "autovacuum_vacuum_scale_factor", sf, "0.05",
               "0.2 = tablonun %20'si ölü satır olmadan vacuum başlamaz; büyük tablolarda milyonlarca dead tuple demek. Alternatif: büyük tablolara tablo bazında ayar.",
               pg.fix("autovacuum_vacuum_scale_factor", "0.05"))

    # --- Replikasyon ------------------------------------------------------- #
    P = "Replikasyon"
    if rt.get("slots"):
        msw = pg.bytes("max_slot_wal_keep_size")
        if msw == -1:
            fs.add("UYARI", P, "max_slot_wal_keep_size", "-1 (sınırsız)", "örn. 50GB",
                   "%d replication slot var. Slot'u tüketen taraf durursa WAL sınırsız birikir ve disk dolar." % rt["slots"],
                   pg.fix("max_slot_wal_keep_size", "50GB"))
        if rt.get("inactive_slots"):
            fs.add("UYARI", P, "pasif replication slot", rt["inactive_slots"], 0,
                   "Pasif slot'lar WAL silinmesini engeller. Kullanılmıyorsa sahibine danışıp pg_drop_replication_slot() ile kaldırın.")
    if rt.get("is_replica") and pg.raw("hot_standby_feedback") == "off":
        fs.add("ÖNERİ", P, "hot_standby_feedback", "off", "on",
               "Replikadaki uzun sorguların 'canceling statement due to conflict' ile iptal edilmesini azaltır (primary'de biraz bloat maliyetiyle).",
               pg.fix("hot_standby_feedback", "on"))

    # --- Gözlemlenebilirlik ------------------------------------------------ #
    O = "Loglama ve İzleme"
    spl = pg.raw("shared_preload_libraries") or ""
    if "pg_stat_statements" not in spl:
        fs.add("ÖNERİ", O, "shared_preload_libraries", spl or "(boş)", (spl + ",pg_stat_statements").strip(","),
               "Hangi sorgunun ne kadar kaynak tükettiğini görmenin standart yolu. Ardından: CREATE EXTENSION pg_stat_statements;",
               pg.fix("shared_preload_libraries", (spl + ",pg_stat_statements").strip(",")))
    else:
        fs.ok(O, "pg_stat_statements", "yüklü")
    lmd = pg.num("log_min_duration_statement")
    if lmd == -1:
        fs.add("ÖNERİ", O, "log_min_duration_statement", "-1 (kapalı)", "1000 (ms)",
               "Yavaş sorgular loglanmaz. pg_log_report.py raporunun yavaş sorgu bölümü bu ayara ihtiyaç duyar.",
               pg.fix("log_min_duration_statement", "1000"))
    else:
        fs.ok(O, "log_min_duration_statement", "%dms" % lmd)
    for n, val, why in (
            ("log_lock_waits", "on", "deadlock_timeout'tan uzun bekleyen kilitleri loglar; kilit sorunlarının kök nedenini bulmak için şart."),
            ("log_checkpoints", "on", "Checkpoint sıklığı ve süresini loglar."),
            ("track_io_timing", "on", "Sorguların I/O'da geçirdiği süreyi gösterir (pg_stat_statements, EXPLAIN BUFFERS). Ek yük genelde ihmal edilebilir; pg_test_timing ile doğrulayın.")):
        if pg.raw(n) == "off":
            fs.add("ÖNERİ", O, n, "off", val, why, pg.fix(n, val))
        elif pg.has(n):
            fs.ok(O, n, pg.raw(n))
    lav = pg.num("log_autovacuum_min_duration")
    if lav is not None and (lav == -1 or lav > 60000):
        fs.add("ÖNERİ", O, "log_autovacuum_min_duration", int(lav), "10s",
               "Uzun süren autovacuum'ları loglayarak hangi tabloların sorunlu olduğunu gösterir.",
               pg.fix("log_autovacuum_min_duration", "10s"))
    ltf = pg.num("log_temp_files")
    if ltf == -1:
        fs.add("ÖNERİ", O, "log_temp_files", "-1 (kapalı)", "10MB",
               "work_mem yetmeyip diske taşan sorguları yakalar.", pg.fix("log_temp_files", "10MB"))
    llp = pg.raw("log_line_prefix") or ""
    if "%m" not in llp and "%t" not in llp:
        fs.add("ÖNERİ", O, "log_line_prefix", repr(llp), "'%m [%p] %q%u@%d '",
               "Log satırlarında zaman damgası yok; analiz araçları satırları zamana bağlayamaz.",
               pg.fix("log_line_prefix", "%m [%p] %q%u@%d "))
    elif "%u" not in llp or "%d" not in llp:
        fs.add("ÖNERİ", O, "log_line_prefix", repr(llp), "'%m [%p] %q%u@%d '",
               "Kullanıcı ve veritabanı bilgisi olmadan hatanın hangi uygulamadan geldiği anlaşılmaz.",
               pg.fix("log_line_prefix", "%m [%p] %q%u@%d "))
    if pg.num("temp_file_limit") == -1:
        fs.add("ÖNERİ", O, "temp_file_limit", "-1 (sınırsız)", "örn. 50GB",
               "Kontrolsüz bir sorgunun temp dosyalarla diski doldurmasını engeller.",
               pg.fix("temp_file_limit", "50GB"))

    # --- Güvenlik ---------------------------------------------------------- #
    S = "Güvenlik"
    if pg.raw("password_encryption") == "md5":
        fs.add("UYARI", S, "password_encryption", "md5", "scram-sha-256",
               "MD5 zayıftır ve PG18'de deprecated. Değiştirdikten sonra şifreler yeniden belirlenmeli.",
               pg.fix("password_encryption", "scram-sha-256"))
    else:
        fs.ok(S, "password_encryption", pg.raw("password_encryption"))
    if pg.raw("ssl") == "off":
        fs.add("ÖNERİ", S, "ssl", "off", "on",
               "Ağ üzerindeki bağlantılar şifresiz; kimlik bilgileri ve veri açık metin gider.")

    os_checks(fs, osi, "PostgreSQL")
    if osi.get("overcommit_memory") is not None and osi["overcommit_memory"] != "2":
        fs.add("ÖNERİ", "İşletim Sistemi", "vm.overcommit_memory", osi["overcommit_memory"], "2",
               "PostgreSQL dokümanı, OOM killer'ın postmaster'ı öldürmesini önlemek için 2 önerir (vm.overcommit_ratio ile birlikte ayarlanmalı).",
               "sysctl -w vm.overcommit_memory=2  # önce test ortamında")

    meta = [("Sürüm", rt.get("version", pg.raw("server_version") or "?")),
            ("Rol", "replica" if rt.get("is_replica") else "primary"),
            ("RAM", fmt_bytes(ram) if ram else "bilinmiyor"),
            ("CPU", cpus),
            ("Disk tipi", "%s%s" % (disk, "" if osi.get("disk_guess") else " (varsayım)")),
            ("İş yükü profili", profile),
            ("Toplam veri", fmt_bytes(rt.get("total_db_bytes"))),
            ("Toplanma zamanı", facts.get("collected_at", "?"))]
    return fs, meta


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="PostgreSQL konfigürasyon danışmanı (salt-okunur)", add_help=False)
    ap.add_argument("--help", action="help", help="yardımı göster")
    ap.add_argument("-h", "--host")
    ap.add_argument("-p", "--port")
    ap.add_argument("-U", "--user")
    ap.add_argument("-d", "--dbname", default="postgres")
    ap.add_argument("--profile", choices=["oltp", "mixed", "olap"], default="oltp", help="iş yükü profili")
    ap.add_argument("--ram-gb", type=float, help="RAM (uzaktan çalıştırırken)")
    ap.add_argument("--cpus", type=int, help="CPU çekirdek sayısı (uzaktan çalıştırırken)")
    ap.add_argument("--disk", choices=["ssd", "hdd"], help="disk tipi (VM'lerde otomatik tespit yanıltıcı olabilir)")
    ap.add_argument("--format", choices=["text", "md", "html", "json"], default="text")
    ap.add_argument("-o", "--output", help="çıktı dosyası (varsayılan: ekran)")
    ap.add_argument("--show-ok", action="store_true", help="uygun bulunan kontrolleri de göster")
    ap.add_argument("--dump-facts", metavar="DOSYA", help="sadece veriyi topla ve JSON'a yaz")
    ap.add_argument("--facts", metavar="DOSYA", help="canlı bağlantı yerine JSON'dan analiz et")
    ap.add_argument("--version", action="version", version=VERSION)
    a = ap.parse_args()

    try:
        if a.facts:
            with open(a.facts, encoding="utf-8") as f:
                facts = json.load(f)
        else:
            facts = collect(a)
    except (RuntimeError, OSError) as e:
        sys.exit("HATA: %s" % e)
    if a.dump_facts:
        with open(a.dump_facts, "w", encoding="utf-8") as f:
            json.dump(facts, f, ensure_ascii=False, indent=1)
        print("Veri yazıldı: %s" % a.dump_facts)
        return

    fs, meta = analyze(facts, ram=int(a.ram_gb * GB) if a.ram_gb else None, cpus=a.cpus,
                       disk=a.disk, profile=a.profile)
    title = "PostgreSQL Konfigürasyon Raporu"
    if a.format == "json":
        out = json.dumps({"meta": dict(meta), "score": fs.score(), "findings": fs.sorted()},
                         ensure_ascii=False, indent=1)
    elif a.format == "md":
        out = render_md(title, meta, fs)
    elif a.format == "html":
        out = render_html(title, meta, fs)
    else:
        out = render_text(title, meta, fs, color=sys.stdout.isatty() and not a.output, show_ok=a.show_ok)
    if a.output:
        with open(a.output, "w", encoding="utf-8") as f:
            f.write(out)
        print("Rapor yazıldı: %s  (skor %d/100)" % (a.output, fs.score()))
    else:
        print(out)


if __name__ == "__main__":
    main()
