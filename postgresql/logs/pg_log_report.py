#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PostgreSQL Log Raporu  (dba-toolkit)
====================================
PostgreSQL log dosyalarını okuyup TEK DOSYALIK bir HTML rapor üretir:
kritik olaylar (çökme, OOM kill, disk dolu, restart), saatlik hata grafiği,
yavaş sorgu kalıpları, hata kalıpları, kilit beklemeleri, deadlock'lar,
checkpoint ve autovacuum özetleri, temp file üreten sorgular, başarısız
oturum açma denemeleri.

* Bağımlılık yok: Python 3.6+ standart kütüphane. İnternet gerekmez;
  rapor harici CSS/JS yüklemez, kurum içinde e-postayla paylaşılabilir.
* Formatlar: stderr (log_line_prefix başında %m veya %t olmalı) ve jsonlog (PG15+).
  .gz dosyaları doğrudan okunur.
* Rapor sorgu metinleri ve kullanıcı adları içerir: repoya koymayın.

Kullanım:
  python3 pg_log_report.py /var/lib/pgsql/15/data/log/postgresql-*.log
  python3 pg_log_report.py postgresql-Mon.log postgresql-Tue.log.gz -o rapor.html
  python3 pg_log_report.py --since "2026-11-30 08:00" log/*.log

Kaynak kullanımı: veritabanına BAĞLANMAZ, sadece dosyayı okur. Tek CPU çekirdeği
kullanır, bellek birkaç on MB'ı geçmez (dosya satır satır okunur). Ölçüm: 300 MB /
2,3 milyon satırlık logda ~65 sn (masaüstü CPU). Production DB sunucusunda en düşük
öncelikle çalıştırın:
  nice -n 19 ionice -c3 python3 pg_log_report.py postgresql-*.log -o rapor.html

En dolu rapor için önerilen ayarlar (pg_config_advisor.py bunları da önerir):
  log_min_duration_statement = 1000, log_lock_waits = on, log_checkpoints = on,
  log_autovacuum_min_duration = 10s, log_temp_files = 10MB, log_connections = on,
  log_line_prefix = '%m [%p] %q%u@%d '
"""
import argparse
import collections
import datetime
import gzip
import html
import json
import re
import sys

VERSION = "1.0.0"

# === REPORT-BEGIN === (tools/sync_common.py ile log raporlarına kopyalanır; burada düzenleyin)
# --------------------------------------------------------------------------- #
# Ortak: SQL normalleştirme ve HTML/SVG rapor yardımcıları
# --------------------------------------------------------------------------- #
_RE_SQL = [
    (re.compile(r"--[^\n]*"), " "),
    (re.compile(r"/\*.*?\*/", re.S), " "),
    (re.compile(r"'(?:[^'\\]|''|\\.)*'"), "?"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "?"),
    (re.compile(r"\$\d+"), "?"),
    (re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b"), "?"),
    (re.compile(r"\(\s*\?(?:\s*,\s*\?)+\s*\)"), "(?+)"),
    (re.compile(r"(?:\(\?\+\)|\(\?\))(?:\s*,\s*(?:\(\?\+\)|\(\?\)))+"), "(?+),..."),
    (re.compile(r"\s+"), " "),
]


def fingerprint(sql):
    q = sql
    for rx, rep in _RE_SQL:
        q = rx.sub(rep, q)
    return q.strip().rstrip(";")[:2000]


def open_log(path):
    if path.endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return open(path, encoding="utf-8", errors="replace")


def esc(s):
    return html.escape(str(s))


def fmt_ms(ms):
    if ms >= 3600000:
        return "%.1f sa" % (ms / 3600000.0)
    if ms >= 60000:
        return "%.1f dk" % (ms / 60000.0)
    if ms >= 1000:
        return "%.2f sn" % (ms / 1000.0)
    return "%.0f ms" % ms


def fmt_size(b):
    for unit, div in (("TB", 1024 ** 4), ("GB", 1024 ** 3), ("MB", 1024 ** 2), ("kB", 1024)):
        if b >= div:
            return "%.1f %s" % (b / float(div), unit)
    return "%d B" % b


def bucket_key(ts, daily):
    return ts.strftime("%Y-%m-%d") if daily else ts.strftime("%Y-%m-%d %H:00")


def bucket_range(start, end, daily):
    """start..end arası tüm saat/gün kovaları (boşlar dahil)."""
    keys = []
    step = datetime.timedelta(days=1) if daily else datetime.timedelta(hours=1)
    cur = start.replace(minute=0, second=0, microsecond=0)
    if daily:
        cur = cur.replace(hour=0)
    while cur <= end and len(keys) < 2000:
        keys.append(bucket_key(cur, daily))
        cur += step
    return keys


def svg_stacked(keys, series, height=200, unit=""):
    """series: [(etiket, css_renk, {kova: değer})]  -> yığılmış sütun SVG"""
    if not keys:
        return "<p class='mut'>Veri yok.</p>"
    totals = [sum(s[2].get(k, 0) for s in series) for k in keys]
    vmax = max(totals) or 1
    W, H, L, B = 1000.0, float(height), 48.0, 22.0
    bw = (W - L) / len(keys)
    parts = ["<svg viewBox='0 0 %d %d' class='chart' role='img'>" % (W, H)]
    for frac in (0, 0.5, 1):
        y = H - B - frac * (H - B - 8)
        parts.append("<line x1='%d' x2='%d' y1='%.1f' y2='%.1f' class='grid'/>" % (L, W, y, y))
        parts.append("<text x='%d' y='%.1f' class='ax' text-anchor='end'>%s</text>" % (
            L - 6, y + 4, esc(_short(vmax * frac) + unit)))
    for i, k in enumerate(keys):
        y = H - B
        x = L + i * bw
        tip = [k]
        for label, color, data in series:
            v = data.get(k, 0)
            if not v:
                continue
            h = v / float(vmax) * (H - B - 8)
            y -= h
            parts.append("<rect x='%.2f' y='%.2f' width='%.2f' height='%.2f' fill='%s'><title>%s: %s %s</title></rect>" % (
                x + bw * 0.1, y, max(bw * 0.8, 0.6), h, color, esc(k), esc(label), esc(_short(v))))
            tip.append("%s=%s" % (label, _short(v)))
    step = max(1, len(keys) // 8)
    for i in range(0, len(keys), step):
        parts.append("<text x='%.1f' y='%.1f' class='ax' text-anchor='middle'>%s</text>" % (
            L + i * bw + bw / 2, H - 6, esc(keys[i][5:] if len(keys[i]) > 10 else keys[i])))
    parts.append("</svg>")
    legend = "".join("<span class='lg'><i style='background:%s'></i>%s</span>" % (c, esc(l)) for l, c, _ in series)
    return "<div class='legend'>%s</div>%s" % (legend, "".join(parts))


def _short(v):
    if v >= 1e6:
        return "%.1fM" % (v / 1e6)
    if v >= 1e3:
        return "%.1fk" % (v / 1e3)
    return ("%.1f" % v).rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def table(headers, rows, cls=""):
    if not rows:
        return "<p class='mut'>Kayıt yok.</p>"
    th = "".join("<th>%s</th>" % esc(h) for h in headers)
    body = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in r) for r in rows)
    return "<div class='wrap'><table class='%s'><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>" % (cls, th, body)


def code(s, limit=600):
    s = str(s)
    short = s if len(s) <= limit else s[:limit] + " …"
    return "<code class='sql'>%s</code>" % esc(short)


def kpi(label, value, level=""):
    return "<div class='kpi %s'><span>%s</span><b>%s</b></div>" % (level, esc(label), esc(value))


def parse_cli_date(s):
    if not s:
        return None
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, f)
        except ValueError:
            pass
    sys.exit("HATA: tarih formatı 'YYYY-MM-DD HH:MM' olmalı: %s" % s)


def page(title, subtitle, sections):
    nav = "".join("<a href='#s%d'>%s</a>" % (i, esc(t)) for i, (t, _) in enumerate(sections))
    body = "".join("<section id='s%d'><h2>%s</h2>%s</section>" % (i, esc(t), c) for i, (t, c) in enumerate(sections))
    return """<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>%s</title><style>
:root{--bg:#fff;--fg:#1d2939;--mut:#667085;--line:#eaecf0;--card:#f9fafb;--red:#d92d20;--org:#dc6803;--blu:#1570ef;--grn:#079455;--pur:#7a5af8}
@media (prefers-color-scheme:dark){:root{--bg:#0c111d;--fg:#f5f5f6;--mut:#94969c;--line:#1f242f;--card:#161b26}}
*{box-sizing:border-box}body{background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,Segoe UI,Arial,sans-serif;margin:0}
header{padding:20px 24px;border-bottom:1px solid var(--line)}h1{font-size:20px;margin:0}header p{margin:4px 0 0;color:var(--mut)}
nav{position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);padding:8px 24px;overflow-x:auto;white-space:nowrap;z-index:2}
nav a{color:var(--mut);text-decoration:none;margin-right:16px;font-size:13px}nav a:hover{color:var(--fg)}
section{padding:8px 24px 16px}h2{font-size:16px;margin:16px 0 10px}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px}.kpi span{display:block;color:var(--mut);font-size:12px}
.kpi b{font-size:22px}.kpi.red b{color:var(--red)}.kpi.org b{color:var(--org)}.kpi.grn b{color:var(--grn)}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%%;font-size:13px}th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
th{color:var(--mut);font-weight:600;font-size:12px;white-space:nowrap}td.n{text-align:right;white-space:nowrap}
code.sql{font:12px/1.4 Consolas,Menlo,monospace;white-space:pre-wrap;word-break:break-word;display:block;max-width:900px}
.chart{width:100%%;height:auto}.chart .grid{stroke:var(--line)}.chart .ax{fill:var(--mut);font-size:11px}
.legend{margin-bottom:4px}.lg{margin-right:14px;font-size:12px;color:var(--mut)}.lg i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px}
.mut{color:var(--mut)}.tag{display:inline-block;border-radius:4px;padding:0 6px;font-size:11px;color:#fff;margin:1px 4px 1px 0;white-space:nowrap}
.t-red{background:var(--red)}.t-org{background:var(--org)}.t-blu{background:var(--blu)}.t-pur{background:var(--pur)}
footer{color:var(--mut);font-size:12px;padding:16px 24px 32px}
</style></head><body><header><h1>%s</h1><p>%s</p></header><nav>%s</nav>%s
<footer>dba-toolkit tarafından üretildi. Bu rapor sorgu metni ve kullanıcı adı içerebilir; paylaşırken dikkat edin.</footer></body></html>""" % (
        esc(title), esc(title), esc(subtitle), nav, body)
# === REPORT-END ===


# --------------------------------------------------------------------------- #
# PostgreSQL log ayrıştırma
# --------------------------------------------------------------------------- #
RE_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})(?:\.\d+)?(?:\s?(?:[A-Z]{2,5}|[+-]\d{2}(?::?\d{2})?))?\s*(.*)$")
RE_LEVEL = re.compile(r"\b(LOG|ERROR|WARNING|FATAL|PANIC|DETAIL|HINT|STATEMENT|CONTEXT|QUERY|NOTICE|INFO|LOCATION|DEBUG\d?):\s+(.*)$", re.S)
RE_USERDB = re.compile(r"(?:^|[\s\[])([\w.\-]+)@([\w.\-]+)")
ATTACH = {"DETAIL", "HINT", "STATEMENT", "CONTEXT", "QUERY", "LOCATION"}

RE_DUR = re.compile(r"^duration: ([\d.]+) ms\s+(?:statement|execute [^:]*|parse [^:]*|bind [^:]*): (.*)$", re.S)
RE_LOCKWAIT = re.compile(r"process \d+ still waiting for (\w+) on (.+?) after ([\d.]+) ms")
RE_CKPT_START = re.compile(r"^checkpoint starting: (.*)$")
RE_CKPT_DONE = re.compile(r"^checkpoint complete: wrote (\d+) buffers.*?total=([\d.]+) s", re.S)
RE_AUTOVAC = re.compile(r"^automatic (vacuum|analyze) of table \"([^\"]+)\"")
RE_ELAPSED = re.compile(r"elapsed: ([\d.]+) s")
RE_TEMP = re.compile(r"^temporary file: path \"[^\"]+\", size (\d+)")
RE_CONN = re.compile(r"^connection authorized: user=(\S+)(?: database=(\S+))?")
RE_AUTHFAIL = re.compile(r"(?:password|Ident|peer|LDAP|RADIUS|GSSAPI|SSPI|certificate|SCRAM) authentication failed for user \"([^\"]+)\"")
RE_NOHBA = re.compile(r"no pg_hba\.conf entry for host \"([^\"]+)\", user \"([^\"]+)\", database \"([^\"]+)\"")
RE_NUM = re.compile(r"\b\d+\b")

CRITICAL = [
    (re.compile(r"terminated by signal 9"), "Süreç SIGKILL ile öldürüldü (OOM killer olası)", "red"),
    (re.compile(r"was terminated by signal|exited with exit code [1-9]"), "Backend süreci çöktü", "red"),
    (re.compile(r"terminating any other active server processes"), "Crash recovery başladı (tüm bağlantılar koptu)", "red"),
    (re.compile(r"No space left on device"), "Disk dolu", "red"),
    (re.compile(r"out of memory", re.I), "Bellek yetersiz (out of memory)", "red"),
    (re.compile(r"could not write|could not fsync|could not read block", re.I), "I/O hatası", "red"),
    (re.compile(r"database is not accepting commands to avoid wraparound|must be vacuumed within"), "Transaction ID wraparound riski", "red"),
    (re.compile(r"received (?:fast|smart|immediate) shutdown request"), "Kapatma isteği", "org"),
    (re.compile(r"database system is ready to accept"), "Sunucu açıldı / hazır", "blu"),
    (re.compile(r"database system was interrupted|database system was not properly shut down"), "Düzgün kapanmamış, recovery yapıldı", "red"),
    (re.compile(r"sorry, too many clients already|remaining connection slots are reserved"), "Bağlantı limiti doldu", "org"),
    (re.compile(r"replication slot .* (?:invalidat|exceeds)"), "Replication slot geçersiz kaldı", "org"),
    (re.compile(r"canceling statement due to conflict with recovery"), "Replika çakışması ile sorgu iptali", "pur"),
]


class Entry(object):
    __slots__ = ("ts", "level", "msg", "user", "db", "extra")

    def __init__(self, ts, level, msg, user=None, db=None):
        self.ts, self.level, self.msg, self.user, self.db = ts, level, msg, user, db
        self.extra = {}


# Ucuz ön filtre: bu kelimelerden biri geçmiyorsa CRITICAL regex'leri hiç çalıştırılmaz.
CRIT_WORDS = ("signal", "exit code", "terminating any", "space left", "out of memory", "could not",
              "wraparound", "vacuumed within", "shutdown request", "ready to accept", "was interrupted",
              "not properly", "too many clients", "connection slots", "replication slot", "conflict with recovery")


def is_critical_candidate(msg):
    low = msg.lower()
    return any(w in low for w in CRIT_WORDS)
_ts_cache = ["", None]


def parse_ts(s):
    """'2026-11-30 08:00:01' -> datetime. strptime'dan ~10 kat hızlı; aynı saniye önbellekten döner."""
    s = s[:19]
    if s == _ts_cache[0]:
        return _ts_cache[1]
    if len(s) != 19:
        raise ValueError(s)
    d = datetime.datetime(int(s[0:4]), int(s[5:7]), int(s[8:10]), int(s[11:13]), int(s[14:16]), int(s[17:19]))
    _ts_cache[0], _ts_cache[1] = s, d
    return d


def iter_entries(paths):
    """Satırları olaylara dönüştürür; DETAIL/STATEMENT vb. önceki olaya eklenir."""
    last = None
    for path in paths:
        with open_log(path) as f:
            for line in f:
                line = line.rstrip("\n")
                if line.startswith("{"):
                    try:
                        j = json.loads(line)
                    except ValueError:
                        continue
                    e = Entry(parse_ts(j.get("timestamp", "")), j.get("error_severity", "LOG"),
                              j.get("message", ""), j.get("user"), j.get("dbname"))
                    for k, key in (("DETAIL", "detail"), ("HINT", "hint"), ("STATEMENT", "statement")):
                        if j.get(key):
                            e.extra[k] = j[key]
                    if last:
                        yield last
                    last = e
                    continue
                m = RE_TS.match(line)
                if not m:
                    if last is not None and line.strip():
                        if last.extra:
                            k = list(last.extra)[-1]
                            last.extra[k] += "\n" + line.strip()
                        else:
                            last.msg += "\n" + line.strip()
                    continue
                try:
                    ts = parse_ts(m.group(1))
                except ValueError:
                    continue
                rest = m.group(2)
                lm = RE_LEVEL.search(rest)
                if not lm:
                    continue
                level, msg = lm.group(1), lm.group(2)
                if level in ATTACH and last is not None:
                    last.extra[level] = msg
                    continue
                prefix = rest[:lm.start()]
                ud = RE_USERDB.search(prefix)
                if last:
                    yield last
                last = Entry(ts, level, msg, ud.group(1) if ud else None, ud.group(2) if ud else None)
    if last:
        yield last


# --------------------------------------------------------------------------- #
# Analiz
# --------------------------------------------------------------------------- #
def analyze(entries, since=None, until=None):
    A = {
        "levels": collections.Counter(), "first": None, "last": None, "lines": 0,
        "hourly": collections.defaultdict(collections.Counter),
        "slow": {}, "errors": {}, "locks": collections.defaultdict(lambda: [0, 0.0, 0.0]),
        "deadlocks": [], "ckpt_reason": collections.Counter(), "ckpt": [],
        "autovac": collections.defaultdict(lambda: [0, 0.0, 0]), "temp": {},
        "conn": collections.Counter(), "authfail": collections.Counter(), "events": [],
    }
    for e in entries:
        if since and e.ts < since or until and e.ts > until:
            continue
        A["lines"] += 1
        A["first"] = e.ts if A["first"] is None or e.ts < A["first"] else A["first"]
        A["last"] = e.ts if A["last"] is None or e.ts > A["last"] else A["last"]
        A["levels"][e.level] += 1
        hk = e.ts.replace(minute=0, second=0)
        msg = e.msg

        if e.level in ("ERROR", "FATAL", "PANIC", "WARNING"):
            A["hourly"][e.level][hk] += 1
        if is_critical_candidate(msg):
            for rx, label, color in CRITICAL:
                if rx.search(msg):
                    A["events"].append((e.ts, label, color, msg.split("\n")[0][:300]))
                    break

        m = RE_DUR.match(msg)
        if m:
            ms, sql = float(m.group(1)), m.group(2)
            fp = fingerprint(sql)
            s = A["slow"].setdefault(fp, {"n": 0, "total": 0.0, "max": 0.0, "sample": sql, "users": set(), "dbs": set()})
            s["n"] += 1
            s["total"] += ms
            if ms > s["max"]:
                s["max"], s["sample"] = ms, sql
            if e.user:
                s["users"].add(e.user)
            if e.db:
                s["dbs"].add(e.db)
            A["hourly"]["slow"][hk] += 1
            continue

        if e.level in ("ERROR", "FATAL", "PANIC"):
            key = (e.level, RE_NUM.sub("N", msg.split("\n")[0])[:300])
            er = A["errors"].setdefault(key, {"n": 0, "first": e.ts, "last": e.ts, "stmt": e.extra.get("STATEMENT", ""),
                                              "users": collections.Counter()})
            er["n"] += 1
            er["last"] = e.ts
            if e.user:
                er["users"]["%s@%s" % (e.user, e.db or "?")] += 1
            if "deadlock detected" in msg:
                A["deadlocks"].append((e.ts, e.extra.get("DETAIL", ""), e.extra.get("STATEMENT", "")))
            ma = RE_AUTHFAIL.search(msg)
            if ma:
                A["authfail"][("şifre/kimlik hatası", ma.group(1), e.db or "?", "-")] += 1
            mh = RE_NOHBA.search(msg)
            if mh:
                A["authfail"][("pg_hba kaydı yok", mh.group(2), mh.group(3), mh.group(1))] += 1
            continue

        m = RE_LOCKWAIT.search(msg)
        if m:
            l = A["locks"][m.group(1)]
            l[0] += 1
            l[1] = max(l[1], float(m.group(3)))
            l[2] += float(m.group(3))
            A["hourly"]["lock"][hk] += 1
            continue
        m = RE_CKPT_START.match(msg)
        if m:
            for r in m.group(1).split():
                A["ckpt_reason"][r] += 1
            continue
        m = RE_CKPT_DONE.match(msg)
        if m:
            A["ckpt"].append((int(m.group(1)), float(m.group(2))))
            continue
        m = RE_AUTOVAC.match(msg)
        if m:
            el = RE_ELAPSED.search(msg)
            av = A["autovac"][(m.group(2), m.group(1))]
            av[0] += 1
            av[1] += float(el.group(1)) if el else 0
            continue
        m = RE_TEMP.match(msg)
        if m:
            size = int(m.group(1))
            fp = fingerprint(e.extra.get("STATEMENT", "(sorgu loglanmamış)"))
            t = A["temp"].setdefault(fp, [0, 0, 0])
            t[0] += 1
            t[1] += size
            t[2] = max(t[2], size)
            continue
        m = RE_CONN.match(msg)
        if m:
            A["conn"]["%s@%s" % (m.group(1), m.group(2) or "replication")] += 1
            A["hourly"]["conn"][hk] += 1
    return A


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #
def build_html(A, files, top):
    if not A["lines"]:
        return page("PostgreSQL Log Raporu", "Seçilen aralıkta okunabilir log satırı bulunamadı.",
                    [("Sonuç", "<p>Dosya formatını kontrol edin: log_line_prefix %m veya %t ile başlamalı (veya jsonlog).</p>")])
    span_h = (A["last"] - A["first"]).total_seconds() / 3600.0
    daily = span_h > 96
    keys = bucket_range(A["first"], A["last"], daily)

    def agg(counter):
        out = collections.Counter()
        for ts, v in counter.items():
            out[bucket_key(ts, daily)] += v
        return out

    lv = A["levels"]
    errs = lv["ERROR"] + lv["FATAL"] + lv["PANIC"]
    crit = sum(1 for ev in A["events"] if ev[2] == "red")
    slow_n = sum(s["n"] for s in A["slow"].values())
    auth_n = sum(A["authfail"].values())
    kpis = "".join([
        kpi("Kritik olay", crit, "red" if crit else "grn"),
        kpi("PANIC / FATAL", "%d / %d" % (lv["PANIC"], lv["FATAL"]), "red" if lv["PANIC"] else ""),
        kpi("ERROR", lv["ERROR"], "org" if lv["ERROR"] else "grn"),
        kpi("Yavaş sorgu", slow_n, "org" if slow_n else ""),
        kpi("Deadlock", len(A["deadlocks"]), "red" if A["deadlocks"] else "grn"),
        kpi("Kilit bekleme", sum(l[0] for l in A["locks"].values())),
        kpi("Başarısız giriş", auth_n, "org" if auth_n else "grn"),
        kpi("Checkpoint", len(A["ckpt"])),
    ])
    chart = svg_stacked(keys, [("PANIC", "var(--red)", agg(A["hourly"]["PANIC"])),
                               ("FATAL", "#f04438", agg(A["hourly"]["FATAL"])),
                               ("ERROR", "var(--org)", agg(A["hourly"]["ERROR"])),
                               ("WARNING", "#fdb022", agg(A["hourly"]["WARNING"]))])
    chart2 = svg_stacked(keys, [("Yavaş sorgu", "var(--blu)", agg(A["hourly"]["slow"])),
                                ("Kilit bekleme", "var(--pur)", agg(A["hourly"]["lock"]))])
    sections = [("Özet", "<div class='kpis'>%s</div><h2>%s hata dağılımı</h2>%s<h2>Yavaş sorgu ve kilit beklemeleri</h2>%s" % (
        kpis, "Günlük" if daily else "Saatlik", chart, chart2))]

    ev_rows = [[esc(ts.strftime("%Y-%m-%d %H:%M:%S")), "<span class='tag t-%s'>%s</span>" % (c, esc(l)), code(m, 300)]
               for ts, l, c, m in A["events"][-200:]]
    sections.append(("Kritik Olaylar", table(["Zaman", "Olay", "Mesaj"], ev_rows)))

    slow = sorted(A["slow"].items(), key=lambda kv: -kv[1]["total"])[:top]
    rows = [[str(i + 1), str(s["n"]), esc(fmt_ms(s["total"])),
             esc(fmt_ms(s["total"] / s["n"])), esc(fmt_ms(s["max"])),
             esc(", ".join(sorted(s["dbs"]))[:80] or "-"), code(fp)] for i, (fp, s) in enumerate(slow)]
    hint = "" if A["slow"] else "<p class='mut'>Yavaş sorgu satırı yok. log_min_duration_statement açık mı?</p>"
    sections.append(("Yavaş Sorgular (toplam süreye göre)", hint + table(
        ["#", "Adet", "Toplam", "Ortalama", "En uzun", "Veritabanı", "Sorgu kalıbı"], rows)))

    er = sorted(A["errors"].items(), key=lambda kv: -kv[1]["n"])[:top]
    rows = [["<span class='tag t-%s'>%s</span>" % ("red" if lvl != "ERROR" else "org", lvl), str(v["n"]),
             esc(v["first"].strftime("%m-%d %H:%M")), esc(v["last"].strftime("%m-%d %H:%M")),
             esc(", ".join("%s (%d)" % kv for kv in v["users"].most_common(3)) or "-"),
             code(msg, 300) + (("<div class='mut'>Örnek sorgu:</div>" + code(v["stmt"], 300)) if v["stmt"] else "")]
            for (lvl, msg), v in er]
    sections.append(("Hata Kalıpları", table(["Seviye", "Adet", "İlk", "Son", "Kullanıcı@DB", "Mesaj"], rows)))

    rows = [[esc(mode), str(v[0]), esc(fmt_ms(v[2] / v[0])), esc(fmt_ms(v[1]))]
            for mode, v in sorted(A["locks"].items(), key=lambda kv: -kv[1][0])]
    dl = [[esc(ts.strftime("%Y-%m-%d %H:%M:%S")), code(d, 400), code(s, 300)] for ts, d, s in A["deadlocks"][-50:]]
    sections.append(("Kilitler ve Deadlock'lar",
                     "<h2>Kilit beklemeleri (log_lock_waits)</h2>" +
                     table(["Kilit modu", "Adet", "Ortalama bekleme*", "En uzun*"], rows) +
                     "<p class='mut'>* Log satırındaki süre, bekleme o an deadlock_timeout'u aştığında yazılır; gerçek bekleme daha uzun olabilir.</p>"
                     "<h2>Deadlock'lar</h2>" + table(["Zaman", "Detay", "Sorgu"], dl)))

    ck = A["ckpt"]
    ck_html = "<p class='mut'>Checkpoint logu yok (log_checkpoints).</p>"
    if ck:
        reasons = ", ".join("%s: %d" % kv for kv in A["ckpt_reason"].most_common())
        wal = A["ckpt_reason"].get("wal", 0)
        tot = sum(A["ckpt_reason"].values()) or 1
        warn = ("<p><span class='tag t-org'>UYARI</span> Checkpoint'lerin %%%d'i WAL dolduğu için tetiklenmiş: max_wal_size artırılmalı.</p>" % (100 * wal / tot)) if wal / float(tot) > 0.2 else ""
        ck_html = warn + table(["Adet", "Ortalama süre", "En uzun", "Ortalama yazılan buffer", "Tetiklenme sebepleri"], [[
            str(len(ck)), "%.1f sn" % (sum(c[1] for c in ck) / len(ck)), "%.1f sn" % max(c[1] for c in ck),
            "%d" % (sum(c[0] for c in ck) / len(ck)), esc(reasons)]])
    av = sorted(A["autovac"].items(), key=lambda kv: -kv[1][1])[:top]
    av_rows = [[code(t, 120), esc(kind), str(v[0]), "%.1f sn" % v[1]] for (t, kind), v in av]
    sections.append(("Checkpoint ve Autovacuum", "<h2>Checkpoint</h2>" + ck_html +
                     "<h2>En uzun süren autovacuum / autoanalyze</h2>" + table(["Tablo", "Tür", "Adet", "Toplam süre"], av_rows)))

    tp = sorted(A["temp"].items(), key=lambda kv: -kv[1][1])[:top]
    sections.append(("Temp Dosya Üreten Sorgular", table(
        ["Adet", "Toplam boyut", "En büyük", "Sorgu kalıbı"],
        [[str(v[0]), esc(fmt_size(v[1])), esc(fmt_size(v[2])), code(fp)] for fp, v in tp]) +
        "<p class='mut'>work_mem'e sığmayıp diske taşan sort/hash işlemleri. Çözüm: sorgu/index iyileştirme veya ilgili rol için work_mem artırma.</p>"))

    af = [[esc(k[0]), esc(k[1]), esc(k[2]), esc(k[3]), str(n)] for k, n in A["authfail"].most_common(top)]
    cn = [[esc(k), str(n)] for k, n in A["conn"].most_common(top)]
    sections.append(("Güvenlik ve Bağlantılar",
                     "<h2>Başarısız oturum açma</h2>" + table(["Tür", "Kullanıcı", "Veritabanı", "Kaynak host", "Adet"], af) +
                     "<h2>En çok bağlanan kullanıcı@veritabanı</h2>" +
                     (table(["Kullanıcı@DB", "Bağlantı"], cn) if cn else "<p class='mut'>Bağlantı logu yok (log_connections).</p>")))

    lvl_rows = [[esc(k), str(v)] for k, v in lv.most_common()]
    sections.append(("Log Seviyeleri", table(["Seviye", "Satır"], lvl_rows)))

    sub = "%s → %s  |  %d olay  |  %d dosya: %s" % (
        A["first"].strftime("%Y-%m-%d %H:%M"), A["last"].strftime("%Y-%m-%d %H:%M"), A["lines"], len(files),
        ", ".join(f.replace("\\", "/").split("/")[-1] for f in files[:5]) + (" …" if len(files) > 5 else ""))
    return page("PostgreSQL Log Raporu", sub, sections)


def main():
    ap = argparse.ArgumentParser(description="PostgreSQL log dosyalarından HTML rapor üretir")
    ap.add_argument("files", nargs="+", help="log dosyaları (.log, .json, .gz)")
    ap.add_argument("-o", "--output", default="pg_log_report.html")
    ap.add_argument("--since", help="başlangıç, örn. '2026-11-30 08:00'")
    ap.add_argument("--until", help="bitiş")
    ap.add_argument("--top", type=int, default=25, help="tablolardaki satır sayısı")
    ap.add_argument("--version", action="version", version=VERSION)
    a = ap.parse_args()

    since, until = parse_cli_date(a.since), parse_cli_date(a.until)
    try:
        A = analyze(iter_entries(a.files), since, until)
    except (IOError, OSError) as e:
        sys.exit("HATA: %s" % e)
    with open(a.output, "w", encoding="utf-8") as f:
        f.write(build_html(A, a.files, a.top))
    lv = A["levels"]
    print("Rapor yazıldı: %s  (%d olay, ERROR %d, FATAL %d, PANIC %d, yavaş sorgu %d)" % (
        a.output, A["lines"], lv["ERROR"], lv["FATAL"], lv["PANIC"], sum(s["n"] for s in A["slow"].values())))


if __name__ == "__main__":
    main()
