#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MySQL Slow Query Log Raporu  (dba-toolkit)
==========================================
MySQL slow query log dosyasını sorgu kalıplarına (fingerprint) göre gruplar ve
TEK DOSYALIK HTML rapor üretir: en çok zaman harcayan kalıplar, p95 süre,
taranan/dönen satır oranı (index adayı tespiti), kilit beklemesi, saatlik
yoğunluk grafiği, kullanıcı/host/veritabanı dağılımı ve otomatik ipuçları.

* Bağımlılık yok: Python 3.6+ standart kütüphane. pt-query-digest kurulumu
  gerekmez; rapor harici CSS/JS yüklemez.
* MySQL 5.6/5.7/8.x ve Percona/MariaDB slow log formatları. .gz okunur.
* Rapor sorgu metinleri, kullanıcı ve host bilgisi içerir: repoya koymayın.

Kullanım:
  python3 mysql_slowlog_report.py /var/lib/mysql/db1-slow.log
  python3 mysql_slowlog_report.py slow.log.1.gz slow.log -o rapor.html --since "2026-11-30 08:00"
"""
import argparse
import collections
import datetime
import gzip
import html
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
# Slow log ayrıştırma
# --------------------------------------------------------------------------- #
RE_TIME = re.compile(r"^# Time: (\S+)(?:\s+(\S+))?")
RE_USER = re.compile(r"^# User@Host: ([^\[\s]*)\[[^\]]*\]\s*@\s*(\S*)\s*\[([^\]]*)\]")
RE_STATS = re.compile(r"^# Query_time: ([\d.]+)\s+Lock_time: ([\d.]+)\s+Rows_sent: (\d+)\s+Rows_examined: (\d+)")
RE_USE = re.compile(r"^use (`?[^`;\s]+`?);$", re.I)
RE_SETTS = re.compile(r"^SET timestamp=(\d+);$", re.I)
SKIP = ("/usr/", "Tcp port:", "Time                 Id", "Time\t")


def parse_time(a, b):
    """'2026-11-30T10:00:00.123456Z'  veya eski '201130 10:00:00' biçimi."""
    try:
        if "T" in a or "-" in a:
            return datetime.datetime.strptime(a.replace("T", " ")[:19], "%Y-%m-%d %H:%M:%S")
        return datetime.datetime.strptime("%s %s" % (a, b or "00:00:00"), "%y%m%d %H:%M:%S")
    except ValueError:
        return None


def iter_queries(paths):
    for path in paths:
        cur = None
        last_ts = None
        db = None
        with open_log(path) as f:
            for line in f:
                line = line.rstrip("\n")
                if line.startswith("# Time:"):
                    if cur and cur.get("sql"):
                        yield cur
                        cur = None
                    m = RE_TIME.match(line)
                    last_ts = parse_time(m.group(1), m.group(2)) if m else last_ts
                    continue
                if line.startswith("# User@Host:"):
                    if cur and cur.get("sql"):
                        yield cur
                    m = RE_USER.match(line)
                    cur = {"ts": last_ts, "user": m.group(1) if m else "?",
                           "host": (m.group(3) or m.group(2)) if m else "?", "db": db, "sql": ""}
                    continue
                if cur is None:
                    continue
                if line.startswith("# Query_time:"):
                    m = RE_STATS.match(line)
                    if m:
                        cur["qt"], cur["lt"] = float(m.group(1)), float(m.group(2))
                        cur["sent"], cur["exam"] = int(m.group(3)), int(m.group(4))
                    continue
                if line.startswith("#") or line.startswith(SKIP):
                    continue
                m = RE_SETTS.match(line)
                if m:
                    if cur["ts"] is None:
                        cur["ts"] = datetime.datetime.fromtimestamp(int(m.group(1)))
                    continue
                m = RE_USE.match(line)
                if m and not cur["sql"]:
                    db = m.group(1).strip("`")
                    cur["db"] = db
                    continue
                cur["sql"] += (" " if cur["sql"] else "") + line
            if cur and cur.get("sql"):
                yield cur


# --------------------------------------------------------------------------- #
# Analiz
# --------------------------------------------------------------------------- #
def hints(sample, g):
    out = []
    ratio = g["exam"] / float(max(g["sent"], 1))
    s = sample.upper()
    if ratio > 1000 and g["exam"] / g["n"] > 10000:
        out.append(("red", "Index adayı: dönen her satır için %d satır taranıyor" % ratio))
    if g["lt"] > 0.3 * g["qt"] and g["lt"] > 1:
        out.append(("pur", "Süresinin %%%d'i kilit beklemesi" % (100 * g["lt"] / g["qt"])))
    if re.search(r"\bSELECT\s+\*", s):
        out.append(("blu", "SELECT * : sadece gereken kolonları seçin"))
    if re.search(r"LIKE\s+'%", s):
        out.append(("org", "Başta % olan LIKE index kullanamaz"))
    if re.match(r"\s*(UPDATE|DELETE)\b", s) and " WHERE " not in s:
        out.append(("red", "WHERE'siz UPDATE/DELETE"))
    if re.search(r"\bORDER\s+BY\s+RAND\(\)", s):
        out.append(("org", "ORDER BY RAND() tüm tabloyu sıralar"))
    if re.search(r"\bOFFSET\s+\d{4,}|\bLIMIT\s+\d{4,}\s*,", s):
        out.append(("org", "Büyük OFFSET: keyset pagination değerlendirin"))
    if g["n"] > 1000 and g["qt"] / g["n"] < 2:
        out.append(("blu", "Çok sık çalışıyor: cache veya toplu işleme adayı"))
    return out


def analyze(queries, since=None, until=None):
    A = {"n": 0, "total": 0.0, "first": None, "last": None, "groups": {},
         "hourly_n": collections.Counter(), "hourly_t": collections.Counter(),
         "users": collections.Counter(), "hosts": collections.Counter(), "dbs": collections.Counter(),
         "user_t": collections.Counter(), "db_t": collections.Counter()}
    for q in queries:
        ts = q.get("ts")
        if ts is None or "qt" not in q:
            continue
        if since and ts < since or until and ts > until:
            continue
        A["n"] += 1
        A["total"] += q["qt"]
        A["first"] = ts if A["first"] is None or ts < A["first"] else A["first"]
        A["last"] = ts if A["last"] is None or ts > A["last"] else A["last"]
        hk = ts.replace(minute=0, second=0, microsecond=0)
        A["hourly_n"][hk] += 1
        A["hourly_t"][hk] += q["qt"]
        A["users"][q["user"]] += 1
        A["user_t"][q["user"]] += q["qt"]
        A["hosts"][q["host"]] += 1
        A["dbs"][q["db"] or "-"] += 1
        A["db_t"][q["db"] or "-"] += q["qt"]
        fp = fingerprint(q["sql"])
        g = A["groups"].setdefault(fp, {"n": 0, "qt": 0.0, "lt": 0.0, "max": 0.0, "sent": 0, "exam": 0,
                                        "times": [], "sample": q["sql"], "dbs": set(), "users": set(),
                                        "first": ts, "last": ts})
        g["n"] += 1
        g["qt"] += q["qt"]
        g["lt"] += q["lt"]
        g["sent"] += q["sent"]
        g["exam"] += q["exam"]
        g["last"] = ts
        if len(g["times"]) < 5000:
            g["times"].append(q["qt"])
        if q["qt"] > g["max"]:
            g["max"], g["sample"] = q["qt"], q["sql"]
        g["dbs"].add(q["db"] or "-")
        g["users"].add(q["user"])
    return A


def p95(values):
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, int(round(0.95 * (len(v) - 1))))]


def build_html(A, files, top):
    if not A["n"]:
        return page("MySQL Slow Log Raporu", "Seçilen aralıkta sorgu bulunamadı.",
                    [("Sonuç", "<p>Dosyanın slow query log olduğundan ve '# Query_time:' satırları içerdiğinden emin olun.</p>")])
    span_h = (A["last"] - A["first"]).total_seconds() / 3600.0
    daily = span_h > 96
    keys = bucket_range(A["first"], A["last"], daily)

    def agg(c, scale=1.0):
        out = collections.Counter()
        for ts, v in c.items():
            out[bucket_key(ts, daily)] += v * scale
        return out

    groups = A["groups"]
    idx_cand = [fp for fp, g in groups.items()
                if g["exam"] / float(max(g["sent"], 1)) > 1000 and g["exam"] / g["n"] > 10000]
    worst = max(g["max"] for g in groups.values())
    top_share = 0
    ranked = sorted(groups.items(), key=lambda kv: -kv[1]["qt"])
    if A["total"]:
        top_share = 100 * sum(g["qt"] for _, g in ranked[:10]) / A["total"]
    kpis = "".join([
        kpi("Yavaş sorgu", A["n"]),
        kpi("Toplam süre", fmt_ms(A["total"] * 1000), "org"),
        kpi("Sorgu kalıbı", len(groups)),
        kpi("En uzun sorgu", fmt_ms(worst * 1000), "red" if worst > 60 else "org"),
        kpi("Index adayı kalıp", len(idx_cand), "red" if idx_cand else "grn"),
        kpi("İlk 10 kalıbın payı", "%%%d" % top_share),
    ])
    note = ("<p>İlk 10 sorgu kalıbı toplam yavaş sorgu süresinin <b>%%%d</b>'ini oluşturuyor. "
            "Optimizasyona buradan başlamak en yüksek getiriyi sağlar.</p>" % top_share)
    sections = [("Özet", "<div class='kpis'>%s</div>%s<h2>%s yoğunluk</h2>%s<h2>%s toplam sorgu süresi (sn)</h2>%s" % (
        kpis, note, "Günlük" if daily else "Saatlik",
        svg_stacked(keys, [("Sorgu adedi", "var(--blu)", agg(A["hourly_n"]))]),
        "Günlük" if daily else "Saatlik",
        svg_stacked(keys, [("Süre (sn)", "var(--org)", agg(A["hourly_t"]))])))]

    rows = []
    for i, (fp, g) in enumerate(ranked[:top]):
        tags = "".join("<span class='tag t-%s'>%s</span>" % (c, esc(t)) for c, t in hints(g["sample"], g))
        rows.append([str(i + 1), str(g["n"]), esc(fmt_ms(g["qt"] * 1000)),
                     "%%%.1f" % (100 * g["qt"] / A["total"]) if A["total"] else "-",
                     esc(fmt_ms(g["qt"] / g["n"] * 1000)), esc(fmt_ms(p95(g["times"]) * 1000)),
                     esc(fmt_ms(g["max"] * 1000)), esc(fmt_ms(g["lt"] * 1000)),
                     "%d / %d" % (g["exam"] // g["n"], g["sent"] // g["n"]),
                     esc(", ".join(sorted(g["dbs"]))[:60]),
                     (tags + "<br>" if tags else "") + code(fp) +
                     "<details><summary class='mut'>En yavaş örnek</summary>%s</details>" % code(g["sample"], 2000)])
    sections.append(("En Çok Zaman Harcayan Sorgu Kalıpları", table(
        ["#", "Adet", "Toplam", "Pay", "Ortalama", "p95", "En uzun", "Kilit", "Taranan / dönen (ort.)", "DB", "Sorgu kalıbı ve ipuçları"], rows)))

    by_exam = sorted(groups.items(), key=lambda kv: -kv[1]["exam"])[:top]
    sections.append(("En Çok Satır Tarayan Kalıplar (Index Adayları)", table(
        ["Adet", "Toplam taranan", "Toplam dönen", "Oran", "Sorgu kalıbı"],
        [[str(g["n"]), "{:,}".format(g["exam"]), "{:,}".format(g["sent"]),
          "%d:1" % (g["exam"] / max(g["sent"], 1)), code(fp)] for fp, g in by_exam]) +
        "<p class='mut'>Oran yüksekse sorgu çok satır okuyup az satır döndürüyor: WHERE/JOIN kolonlarına uygun index ve EXPLAIN analizi yapın.</p>"))

    def dist(cnt, tcnt):
        return table(["Ad", "Sorgu", "Toplam süre"], [[esc(k), str(v), esc(fmt_ms(tcnt.get(k, 0) * 1000))]
                                                     for k, v in cnt.most_common(top)])
    sections.append(("Dağılım", "<h2>Veritabanı</h2>" + dist(A["dbs"], A["db_t"]) +
                     "<h2>Kullanıcı</h2>" + dist(A["users"], A["user_t"]) +
                     "<h2>Kaynak host</h2>" + table(["Host", "Sorgu"], [[esc(k), str(v)] for k, v in A["hosts"].most_common(top)])))

    sub = "%s → %s  |  %d sorgu  |  %d dosya: %s" % (
        A["first"].strftime("%Y-%m-%d %H:%M"), A["last"].strftime("%Y-%m-%d %H:%M"), A["n"], len(files),
        ", ".join(f.replace("\\", "/").split("/")[-1] for f in files[:5]) + (" …" if len(files) > 5 else ""))
    return page("MySQL Slow Log Raporu", sub, sections)


def main():
    ap = argparse.ArgumentParser(description="MySQL slow query log'dan HTML rapor üretir")
    ap.add_argument("files", nargs="+")
    ap.add_argument("-o", "--output", default="mysql_slowlog_report.html")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--version", action="version", version=VERSION)
    a = ap.parse_args()
    since, until = parse_cli_date(a.since), parse_cli_date(a.until)
    try:
        A = analyze(iter_queries(a.files), since, until)
    except (IOError, OSError) as e:
        sys.exit("HATA: %s" % e)
    with open(a.output, "w", encoding="utf-8") as f:
        f.write(build_html(A, a.files, a.top))
    print("Rapor yazıldı: %s  (%d sorgu, %d kalıp, toplam %.1f sn)" % (a.output, A["n"], len(A["groups"]), A["total"]))


if __name__ == "__main__":
    main()
