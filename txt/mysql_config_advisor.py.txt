#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MySQL Konfigürasyon Danışmanı  (dba-toolkit)
=============================================
MySQL 5.7 / 8.x ayarlarını donanıma ve GERÇEK çalışma istatistiklerine
(SHOW GLOBAL STATUS) göre değerlendirir; gerekçe, öneri ve komut üretir,
0-100 arası skor verir.

* SALT-OKUNUR: SHOW VARIABLES / SHOW STATUS / information_schema okur.
  Hiçbir ayarı DEĞİŞTİRMEZ.
* Bağımlılık yok: Python 3.6+ standart kütüphane ve `mysql` istemcisi.
* İstatistik tabanlı kurallar için sunucu en az 24 saattir açık olmalı.

Kullanım:
  python3 mysql_config_advisor.py --login-path=dba
  python3 mysql_config_advisor.py --defaults-extra-file=~/.my_dba.cnf --format html -o rapor.html
  python3 mysql_config_advisor.py --dump-facts facts.json  /  --facts facts.json

Şifre: ~/.my.cnf, --defaults-extra-file veya mysql_config_editor login-path
kullanın; komut satırına şifre yazmayın.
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
# MySQL veri toplama
# --------------------------------------------------------------------------- #
def _mysql(args, sql, names=False):
    cmd = ["mysql"]
    if args.defaults_extra_file:
        cmd.append("--defaults-extra-file=" + os.path.expanduser(args.defaults_extra_file))
    if args.login_path:
        cmd.append("--login-path=" + args.login_path)
    for flag, val in (("--host", args.host), ("--port", args.port),
                      ("--user", args.user), ("--socket", args.socket)):
        if val:
            cmd.append("%s=%s" % (flag, val))
    cmd += ["--batch", "--raw"]
    if not names:
        cmd.append("--skip-column-names")
    cmd += ["-e", sql]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    out, err = p.communicate()
    if p.returncode != 0:
        raise RuntimeError("mysql hatası: %s" % err.strip())
    rows = [line.split("\t") for line in out.splitlines()]
    if names:
        if not rows:
            return []
        return [dict(zip(rows[0], r)) for r in rows[1:]]
    return rows


def collect(args):
    facts = {"engine": "mysql", "collected_at": datetime.datetime.now().isoformat(timespec="seconds"),
             "os": collect_os()}
    facts["variables"] = {r[0]: r[1] if len(r) > 1 else "" for r in _mysql(args, "SHOW GLOBAL VARIABLES")}
    facts["status"] = {r[0]: r[1] if len(r) > 1 else "" for r in _mysql(args, "SHOW GLOBAL STATUS")}
    try:
        facts["engines"] = [{"engine": r[0], "tables": int(r[1])} for r in _mysql(
            args, "SELECT engine, count(*) FROM information_schema.tables WHERE table_type='BASE TABLE' "
                  "AND table_schema NOT IN ('mysql','sys','information_schema','performance_schema') "
                  "GROUP BY engine")]
    except RuntimeError:
        facts["engines"] = []
    replica = []
    for sql in ("SHOW REPLICA STATUS", "SHOW SLAVE STATUS"):
        try:
            replica = _mysql(args, sql, names=True)
            break
        except RuntimeError:
            continue
    facts["is_replica"] = bool(replica)
    return facts


# --------------------------------------------------------------------------- #
# MySQL analiz kuralları
# --------------------------------------------------------------------------- #
RESTART = {"innodb_buffer_pool_instances", "innodb_flush_method", "skip_name_resolve",
           "performance_schema", "innodb_log_file_size", "innodb_log_files_in_group",
           "log_bin", "relay_log_recovery", "innodb_doublewrite"}


class My(object):
    def __init__(self, facts):
        self.v = facts.get("variables", {})
        self.st = facts.get("status", {})
        ver = self.v.get("version", "0.0.0").split("-")[0].split(".")
        self.ver = tuple(int(x) for x in (ver + ["0", "0"])[:3] if x.isdigit())

    def raw(self, n):
        return self.v.get(n)

    def num(self, n):
        try:
            return float(self.v[n])
        except (KeyError, ValueError):
            return None

    def stat(self, n, default=0.0):
        try:
            return float(self.st[n])
        except (KeyError, ValueError):
            return default

    def on(self, n):
        return str(self.v.get(n, "")).upper() in ("ON", "1", "YES", "TRUE")

    def fix(self, n, value, is_bytes=False):
        val = str(int(value)) if is_bytes else (value if str(value).replace(".", "").isdigit() else "'%s'" % value)
        cnf = "[mysqld] %s = %s" % (n, fmt_bytes(value).replace("GB", "G").replace("MB", "M") if is_bytes else value)
        if self.ver < (8, 0, 0):
            return "my.cnf -> %s%s" % (cnf, "   (RESTART gerekir)" if n in RESTART else
                                       "\nSET GLOBAL %s = %s;" % (n, val))
        if n in RESTART:
            return "SET PERSIST_ONLY %s = %s;  -- RESTART gerekir\n(veya my.cnf -> %s)" % (n, val, cnf)
        return "SET PERSIST %s = %s;" % (n, val)


def analyze(facts, ram=None, cpus=None, disk=None, profile="oltp"):
    m = My(facts)
    osi = facts.get("os", {})
    ram = ram or osi.get("mem_total")
    cpus = cpus or osi.get("cpus") or 4
    disk = disk or osi.get("disk_guess") or "ssd"
    fs = Findings()
    uptime = m.stat("Uptime", 1) or 1

    if uptime < 86400:
        fs.add("ÖNERİ", "Genel", "Uptime", "%.1f saat" % (uptime / 3600.0), "> 24 saat",
               "Sunucu yakın zamanda başlatılmış; istatistik tabanlı öneriler temsil edici olmayabilir.")

    # --- Bellek ------------------------------------------------------------ #
    M = "Bellek"
    bp = m.num("innodb_buffer_pool_size") or 0
    if ram:
        rec_bp = round_mb(ram * 0.70)
        ratio = bp / ram
        if ratio < 0.5:
            fs.add("UYARI", M, "innodb_buffer_pool_size", fmt_bytes(bp), fmt_bytes(rec_bp),
                   "RAM'in %%%d'i. Sunucu sadece MySQL'e ayrılmışsa RAM'in %%60-75'i önerilir." % (ratio * 100),
                   m.fix("innodb_buffer_pool_size", rec_bp, True))
        elif ratio > 0.85:
            fs.add("KRİTİK", M, "innodb_buffer_pool_size", fmt_bytes(bp), fmt_bytes(rec_bp),
                   "RAM'in %%%d'i. OS ve bağlantı belleğine yer kalmıyor; OOM killer mysqld'yi öldürebilir." % (ratio * 100),
                   m.fix("innodb_buffer_pool_size", rec_bp, True))
        else:
            fs.ok(M, "innodb_buffer_pool_size", fmt_bytes(bp), "RAM'in %%%d'i" % (ratio * 100))

        per_thread = sum(m.num(n) or 0 for n in ("sort_buffer_size", "join_buffer_size", "read_buffer_size",
                                                 "read_rnd_buffer_size", "thread_stack", "binlog_cache_size"))
        glob = bp + (m.num("key_buffer_size") or 0) + (m.num("innodb_log_buffer_size") or 0) + \
            (m.num("query_cache_size") or 0)
        max_used = m.stat("Max_used_connections")
        realistic = glob + max_used * per_thread
        worst = glob + (m.num("max_connections") or 151) * per_thread
        if realistic > ram * 0.9:
            fs.add("KRİTİK", M, "tahmini bellek kullanımı", fmt_bytes(realistic), "< %s" % fmt_bytes(ram * 0.9),
                   "Global buffer'lar + görülen en yüksek bağlantı sayısı (%d) × bağlantı başı buffer RAM'in %%90'ını aşıyor." % max_used)
        elif worst > ram * 1.5:
            fs.add("UYARI", M, "en kötü durum bellek", fmt_bytes(worst), "< %s" % fmt_bytes(ram),
                   "Tüm max_connections dolarsa ve her biri buffer kullanırsa RAM'in çok üstüne çıkılır. max_connections veya bağlantı başı buffer'ları gözden geçirin.")
        else:
            fs.ok(M, "tahmini bellek kullanımı", fmt_bytes(realistic))
    else:
        fs.add("ÖNERİ", M, "RAM bilgisi", "bilinmiyor", "--ram-gb",
               "Bellek kuralları atlandı. Script'i DB sunucusunda çalıştırın veya --ram-gb verin.")

    rr = m.stat("Innodb_buffer_pool_read_requests")
    if rr > 1e6:
        hit = 100 * (1 - m.stat("Innodb_buffer_pool_reads") / rr)
        if hit < 99:
            fs.add("UYARI", M, "buffer pool hit oranı", "%.2f%%" % hit, "> 99%",
                   "Okumaların bir kısmı diske gidiyor; buffer pool büyütülmeli veya sorgular/indexler incelenmeli.")
        else:
            fs.ok(M, "buffer pool hit oranı", "%.2f%%" % hit)

    for n in ("sort_buffer_size", "join_buffer_size", "read_rnd_buffer_size"):
        val = m.num(n)
        if val and val > 8 * MB:
            fs.add("UYARI", M, n, fmt_bytes(val), "256kB-4MB",
                   "Bağlantı/sorgu başına ayrılır; global olarak büyütmek bellek patlamasına yol açar. Gerekiyorsa session bazında artırın.",
                   m.fix(n, 2 * MB, True))

    tmp = m.num("tmp_table_size") or 0
    heap = m.num("max_heap_table_size") or 0
    created = m.stat("Created_tmp_tables")
    disk_tmp = m.stat("Created_tmp_disk_tables")
    if created > 1000 and disk_tmp / created > 0.25:
        rec = max(64 * MB, min(tmp, heap) * 2)
        fs.add("ÖNERİ", M, "tmp_table_size / max_heap_table_size", "%s / %s" % (fmt_bytes(tmp), fmt_bytes(heap)),
               fmt_bytes(rec),
               "Geçici tabloların %%%d'i diske düşüyor. Etkili limit ikisinin küçüğüdür; ikisini birlikte artırın. Asıl çözüm çoğu zaman GROUP BY/ORDER BY için index'tir." % (100 * disk_tmp / created),
               m.fix("tmp_table_size", rec, True) + "\n" + m.fix("max_heap_table_size", rec, True))
    elif tmp != heap:
        fs.add("ÖNERİ", M, "tmp_table_size / max_heap_table_size", "%s / %s" % (fmt_bytes(tmp), fmt_bytes(heap)),
               "eşit", "Etkili limit ikisinin küçüğüdür; farklı olmaları kafa karıştırır.")

    bpi = m.num("innodb_buffer_pool_instances")
    if bp >= 8 * GB and bpi is not None and bpi < 8:
        fs.add("ÖNERİ", M, "innodb_buffer_pool_instances", int(bpi), 8,
               "Büyük buffer pool'larda mutex çekişmesini azaltır.", m.fix("innodb_buffer_pool_instances", 8))

    # --- InnoDB I/O ve Redo ------------------------------------------------ #
    I = "InnoDB I/O"
    fm = m.raw("innodb_flush_method")
    if osi.get("platform", "linux").startswith("linux") and fm and fm.upper() not in ("O_DIRECT", "O_DIRECT_NO_FSYNC"):
        fs.add("ÖNERİ", I, "innodb_flush_method", fm, "O_DIRECT",
               "Verinin hem buffer pool'da hem OS cache'te tutulmasını (double buffering) önler.",
               m.fix("innodb_flush_method", "O_DIRECT"))
    elif fm:
        fs.ok(I, "innodb_flush_method", fm)
    ioc = m.num("innodb_io_capacity")
    if disk == "ssd" and ioc is not None and ioc < 1000:
        fs.add("ÖNERİ", I, "innodb_io_capacity", int(ioc), 2000,
               "Varsayılan 200 HDD içindir; SSD'de flush ve purge geride kalır. innodb_io_capacity_max'ı da 2 katına çekin.",
               m.fix("innodb_io_capacity", 2000) + "\n" + m.fix("innodb_io_capacity_max", 4000))
    elif ioc is not None:
        fs.ok(I, "innodb_io_capacity", int(ioc))

    if m.num("innodb_redo_log_capacity") is not None:
        redo_name, redo = "innodb_redo_log_capacity", m.num("innodb_redo_log_capacity")
    else:
        redo_name = "innodb_log_file_size"
        redo = (m.num("innodb_log_file_size") or 0) * (m.num("innodb_log_files_in_group") or 2)
    per_hour = m.stat("Innodb_os_log_written") / uptime * 3600
    if per_hour > 0 and redo and redo < per_hour:
        rec = int(-(-per_hour // GB)) * GB
        rec = min(max(rec, 2 * GB), 32 * GB)
        val = rec if redo_name == "innodb_redo_log_capacity" else rec // int(m.num("innodb_log_files_in_group") or 2)
        fs.add("UYARI", I, redo_name, fmt_bytes(redo), fmt_bytes(rec),
               "Saatte ~%s redo yazılıyor; redo kapasitesi 1 saatlik yazmadan az olduğunda agresif checkpoint ve yazma duraklamaları olur." % fmt_bytes(per_hour),
               m.fix(redo_name, val, True))
    elif redo:
        fs.ok(I, redo_name, fmt_bytes(redo))
    if m.stat("Innodb_log_waits") > 0:
        lbs = m.num("innodb_log_buffer_size") or 0
        fs.add("ÖNERİ", I, "innodb_log_buffer_size", fmt_bytes(lbs), "64MB",
               "Innodb_log_waits = %d: transaction'lar log buffer'ın boşalmasını beklemiş." % m.stat("Innodb_log_waits"),
               m.fix("innodb_log_buffer_size", 64 * MB, True))
    if m.raw("innodb_file_per_table") is not None and not m.on("innodb_file_per_table"):
        fs.add("UYARI", I, "innodb_file_per_table", "OFF", "ON",
               "Tüm tablolar ibdata1'de toplanır; silinen veri diske geri verilemez.",
               m.fix("innodb_file_per_table", "ON"))
    avg_lock = m.stat("Innodb_row_lock_time_avg")
    if avg_lock > 500:
        fs.add("UYARI", I, "ortalama satır kilidi bekleme", "%d ms" % avg_lock, "< 100 ms",
               "Konfig değil uygulama davranışı: uzun transaction'lar veya aynı satırı güncelleyen eş zamanlı işler. performance_schema.data_lock_waits ile inceleyin.")

    # --- Dayanıklılık ------------------------------------------------------ #
    R = "Dayanıklılık"
    flt = m.raw("innodb_flush_log_at_trx_commit")
    if flt is not None and flt != "1":
        fs.add("UYARI", R, "innodb_flush_log_at_trx_commit", flt, "1",
               "Çökmede son ~1 saniyelik commit'ler kaybolabilir. Bilinçli bir performans kararıysa dokümante edin.",
               m.fix("innodb_flush_log_at_trx_commit", "1"))
    elif flt:
        fs.ok(R, "innodb_flush_log_at_trx_commit", flt)
    if m.on("log_bin") and m.raw("sync_binlog") not in (None, "1"):
        fs.add("UYARI", R, "sync_binlog", m.raw("sync_binlog"), "1",
               "Çökmede binlog ile veri tutarsızlaşabilir, replikalar bozulabilir.", m.fix("sync_binlog", "1"))
    if m.raw("innodb_doublewrite") is not None and not m.on("innodb_doublewrite"):
        fs.add("UYARI", R, "innodb_doublewrite", m.raw("innodb_doublewrite"), "ON",
               "Kapalıysa yarım yazılan sayfalar (torn page) kurtarılamaz.", m.fix("innodb_doublewrite", "ON"))

    # --- Bağlantılar ------------------------------------------------------- #
    C = "Bağlantı"
    maxc = m.num("max_connections") or 151
    max_used = m.stat("Max_used_connections")
    if max_used / maxc > 0.85:
        fs.add("UYARI", C, "max_connections", int(maxc), "pooling / %d" % int(maxc * 1.3),
               "Görülen en yüksek bağlantı %d (%%%d). Limit dolarsa 'Too many connections' hatası alınır; önce uygulama tarafı connection pool'u inceleyin." % (max_used, 100 * max_used / maxc),
               m.fix("max_connections", int(maxc * 1.3)))
    elif maxc > 2000 and max_used < maxc * 0.1:
        fs.add("ÖNERİ", C, "max_connections", int(maxc), int(max(max_used * 3, 500)),
               "Görülen en yüksek bağlantı sadece %d. Gereksiz yüksek limit, ani bağlantı fırtınasında bellek patlamasına izin verir." % max_used,
               m.fix("max_connections", int(max(max_used * 3, 500))))
    else:
        fs.ok(C, "max_connections", "%d (en yüksek kullanım %d)" % (maxc, max_used))
    conns = m.stat("Connections")
    if conns > 1000 and m.stat("Threads_created") / conns > 0.01:
        rec = int(min(max(max_used / 2, 64), 512))
        fs.add("ÖNERİ", C, "thread_cache_size", m.raw("thread_cache_size"), rec,
               "Bağlantıların %%%.1f'i için yeni thread oluşturulmuş; thread cache yetersiz." % (100 * m.stat("Threads_created") / conns),
               m.fix("thread_cache_size", rec))
    if m.raw("skip_name_resolve") is not None and not m.on("skip_name_resolve"):
        fs.add("ÖNERİ", C, "skip_name_resolve", "OFF", "ON",
               "Her bağlantıda DNS sorgusu yapılır; DNS yavaşladığında tüm bağlantılar yavaşlar. ÖNCE hostname ile tanımlı kullanıcıları IP'ye çevirin.",
               m.fix("skip_name_resolve", "ON"))
    if conns > 1000 and m.stat("Aborted_connects") / conns > 0.05:
        fs.add("UYARI", C, "Aborted_connects", int(m.stat("Aborted_connects")), "< %5",
               "Bağlantı denemelerinin %%%d'i başarısız: yanlış şifre, yetki, max_connect_errors veya ağ sorunu. Error log'a bakın." % (100 * m.stat("Aborted_connects") / conns))

    # --- Tablo cache ve motor --------------------------------------------- #
    T = "Tablolar"
    toc = m.num("table_open_cache") or 0
    if m.stat("Open_tables") >= toc * 0.95 and m.stat("Opened_tables") / uptime > 1:
        rec = int(toc * 2)
        fs.add("ÖNERİ", T, "table_open_cache", int(toc), rec,
               "Cache dolu ve saniyede %.1f tablo yeniden açılıyor." % (m.stat("Opened_tables") / uptime),
               m.fix("table_open_cache", rec))
    elif toc:
        fs.ok(T, "table_open_cache", int(toc))
    for e in facts.get("engines", []):
        if (e["engine"] or "").upper() == "MYISAM" and e["tables"] > 0:
            fs.add("ÖNERİ", T, "MyISAM tablolar", e["tables"], 0,
                   "MyISAM transaction, crash recovery ve satır kilidi desteklemez. InnoDB'ye dönüştürün: ALTER TABLE ... ENGINE=InnoDB (test ortamında süreyi ölçün).")

    # --- Binlog ve Replikasyon -------------------------------------------- #
    P = "Binlog ve Replikasyon"
    if m.raw("log_bin") is not None and not m.on("log_bin"):
        fs.add("UYARI", P, "log_bin", "OFF", "ON",
               "Binlog yokken point-in-time recovery ve replika kurmak mümkün değil.", m.fix("log_bin", "ON"))
    else:
        bf = m.raw("binlog_format")
        if bf and bf.upper() != "ROW":
            fs.add("UYARI", P, "binlog_format", bf, "ROW",
                   "STATEMENT/MIXED non-deterministik sorgularda replika tutarsızlığı yaratır; MySQL 8.0.34+ diğerlerini deprecated saydı.",
                   m.fix("binlog_format", "ROW"))
        if m.raw("gtid_mode") and m.raw("gtid_mode").upper() == "OFF":
            fs.add("ÖNERİ", P, "gtid_mode", "OFF", "ON",
                   "GTID failover ve replika yeniden yönlendirmeyi çok kolaylaştırır. Açmak adım adım (OFF_PERMISSIVE → ON_PERMISSIVE → ON) yapılmalı.")
        exp = m.num("binlog_expire_logs_seconds")
        if exp is not None and exp == 0 and (m.num("expire_logs_days") or 0) == 0:
            fs.add("UYARI", P, "binlog_expire_logs_seconds", "0 (hiç silinmez)", "604800 (7 gün)",
                   "Binlog'lar sonsuza kadar birikir ve diski doldurur.", m.fix("binlog_expire_logs_seconds", 604800))
    if facts.get("is_replica"):
        if not m.on("read_only"):
            fs.add("UYARI", P, "read_only", m.raw("read_only"), "ON",
                   "Replikaya yanlışlıkla yazılması veri ayrışmasına yol açar.", m.fix("read_only", "ON"))
        if m.raw("super_read_only") is not None and not m.on("super_read_only"):
            fs.add("ÖNERİ", P, "super_read_only", "OFF", "ON",
                   "SUPER yetkili kullanıcıların da replikaya yazmasını engeller.", m.fix("super_read_only", "ON"))
        pw_name = "replica_parallel_workers" if m.raw("replica_parallel_workers") is not None else "slave_parallel_workers"
        pw = m.num(pw_name)
        if pw is not None and pw <= 1:
            rec = min(max(4, cpus // 2), 16)
            fs.add("ÖNERİ", P, pw_name, int(pw), rec,
                   "Tek thread'li uygulama, yoğun yazmada replika gecikmesinin en yaygın sebebidir.", m.fix(pw_name, rec))
        if m.raw("relay_log_recovery") is not None and not m.on("relay_log_recovery"):
            fs.add("ÖNERİ", P, "relay_log_recovery", "OFF", "ON",
                   "Replika çöktükten sonra bozuk relay log'larla devam etmesini önler.", m.fix("relay_log_recovery", "ON"))

    # --- Loglama ve İzleme ------------------------------------------------- #
    O = "Loglama ve İzleme"
    if not m.on("slow_query_log"):
        fs.add("ÖNERİ", O, "slow_query_log", "OFF", "ON",
               "Yavaş sorgular kaydedilmiyor. mysql_slowlog_report.py raporu bu loga ihtiyaç duyar.",
               m.fix("slow_query_log", "ON"))
    else:
        fs.ok(O, "slow_query_log", "ON")
    lqt = m.num("long_query_time")
    if lqt is not None and lqt > 2:
        fs.add("ÖNERİ", O, "long_query_time", lqt, "1",
               "Varsayılan 10 sn çoğu OLTP sorununu kaçırır.", m.fix("long_query_time", "1"))
    if m.raw("performance_schema") is not None and not m.on("performance_schema"):
        fs.add("ÖNERİ", O, "performance_schema", "OFF", "ON",
               "Kilit, bekleme ve sorgu istatistikleri için temel kaynak; sys şeması buna dayanır.",
               m.fix("performance_schema", "ON"))
    if m.raw("innodb_print_all_deadlocks") is not None and not m.on("innodb_print_all_deadlocks"):
        fs.add("ÖNERİ", O, "innodb_print_all_deadlocks", "OFF", "ON",
               "Sadece son deadlock değil, tüm deadlock'lar error log'a yazılır; kök neden analizi için şart.",
               m.fix("innodb_print_all_deadlocks", "ON"))

    # --- Güvenlik ---------------------------------------------------------- #
    S = "Güvenlik"
    if m.on("local_infile"):
        fs.add("UYARI", S, "local_infile", "ON", "OFF",
               "LOAD DATA LOCAL istemci dosyalarının okunmasına izin verir; bilinen bir saldırı vektörü.",
               m.fix("local_infile", "OFF"))
    else:
        fs.ok(S, "local_infile", "OFF")
    if m.raw("require_secure_transport") is not None and not m.on("require_secure_transport"):
        fs.add("ÖNERİ", S, "require_secure_transport", "OFF", "ON",
               "Şifresiz (TLS'siz) bağlantılara izin veriliyor. Önce tüm istemcilerin TLS desteğini doğrulayın.")
    auth = m.raw("authentication_policy") or m.raw("default_authentication_plugin") or ""
    if "mysql_native_password" in auth:
        fs.add("ÖNERİ", S, "kimlik doğrulama eklentisi", auth, "caching_sha2_password",
               "mysql_native_password SHA1 tabanlıdır, MySQL 8.4'te varsayılan olarak kapalı, 9.0'da kaldırıldı.")
    cs = m.raw("character_set_server")
    if cs and cs.lower() != "utf8mb4":
        fs.add("ÖNERİ", S, "character_set_server", cs, "utf8mb4",
               "utf8 (utf8mb3) emoji ve bazı karakterleri saklayamaz; MySQL 8'de varsayılan utf8mb4.")

    os_checks(fs, osi, "MySQL")

    meta = [("Sürüm", m.raw("version") or "?"),
            ("Rol", "replica" if facts.get("is_replica") else "primary / tek sunucu"),
            ("Uptime", "%.1f gün" % (uptime / 86400.0)),
            ("RAM", fmt_bytes(ram) if ram else "bilinmiyor"),
            ("CPU", cpus),
            ("Disk tipi", "%s%s" % (disk, "" if osi.get("disk_guess") else " (varsayım)")),
            ("Toplanma zamanı", facts.get("collected_at", "?"))]
    return fs, meta


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="MySQL konfigürasyon danışmanı (salt-okunur)")
    ap.add_argument("--host")
    ap.add_argument("--port")
    ap.add_argument("--user")
    ap.add_argument("--socket")
    ap.add_argument("--login-path", help="mysql_config_editor login-path")
    ap.add_argument("--defaults-extra-file", help="kimlik bilgisi içeren .cnf dosyası")
    ap.add_argument("--profile", choices=["oltp", "mixed", "olap"], default="oltp")
    ap.add_argument("--ram-gb", type=float)
    ap.add_argument("--cpus", type=int)
    ap.add_argument("--disk", choices=["ssd", "hdd"])
    ap.add_argument("--format", choices=["text", "md", "html", "json"], default="text")
    ap.add_argument("-o", "--output")
    ap.add_argument("--show-ok", action="store_true")
    ap.add_argument("--dump-facts", metavar="DOSYA")
    ap.add_argument("--facts", metavar="DOSYA")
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
    title = "MySQL Konfigürasyon Raporu"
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
