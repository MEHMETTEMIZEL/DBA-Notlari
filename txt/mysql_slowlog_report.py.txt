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

# Canlı renk paleti (grafikler, etiketler, KPI kartları)
PAL = {"dred": "#b91c1c", "red": "#ef4444", "org": "#f97316", "amb": "#f59e0b", "yel": "#eab308",
       "grn": "#10b981", "teal": "#14b8a6", "cyn": "#06b6d4", "sky": "#0ea5e9", "blu": "#3b82f6", "slate": "#64748b"}
# Halka grafiklerde kategoriler için (kırmızı/yeşil anlam taşıdığından kullanılmaz)
CATEGORY = ["#3b82f6", "#14b8a6", "#f59e0b", "#0ea5e9", "#84cc16", "#06b6d4", "#64748b", "#eab308"]


def status(problem):
    """Sorun varsa kırmızı, yoksa yeşil kart rengi."""
    return "red" if problem else "grn"


def share_color(pct):
    """Toplamdaki pay büyüdükçe yeşil -> turuncu -> kırmızı."""
    return PAL["red"] if pct >= 25 else PAL["org"] if pct >= 10 else PAL["grn"]
_uid = [0]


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


def _nid(prefix):
    _uid[0] += 1
    return "%s%d" % (prefix, _uid[0])


def _short(v):
    if v >= 1e6:
        return "%.1fM" % (v / 1e6)
    if v >= 1e3:
        return "%.1fk" % (v / 1e3)
    return ("%.1f" % v).rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def _nice_max(v):
    """Eksen üst sınırını okunaklı bir sayıya yuvarlar (1, 2, 2.5, 5, 10 katları)."""
    if v <= 0:
        return 1
    mag = 10 ** len(str(int(v))) / 10.0
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * mag:
            return m * mag
    return v


def _axes(W, H, L, B, T, vmax, unit, keys, bw):
    out = []
    for frac in (0, 0.25, 0.5, 0.75, 1):
        y = H - B - frac * (H - B - T)
        out.append("<line x1='%d' x2='%d' y1='%.1f' y2='%.1f' class='%s'/>" % (
            L, W - 4, y, y, "base" if frac == 0 else "grid"))
        out.append("<text x='%d' y='%.1f' class='ax' text-anchor='end'>%s</text>" % (
            L - 8, y + 4, esc(_short(vmax * frac) + unit)))
    step = max(1, len(keys) // 8)
    for i in range(0, len(keys), step):
        lab = keys[i][5:] if len(keys[i]) > 10 else keys[i]
        out.append("<text x='%.1f' y='%.1f' class='ax' text-anchor='middle'>%s</text>" % (
            L + i * bw + bw / 2, H - 6, esc(lab)))
    return out


def _legend(items):
    return "<div class='legend'>%s</div>" % "".join(
        "<span class='lg'><i style='background:%s'></i>%s</span>" % (c, esc(l)) for l, c in items)


def svg_stacked(keys, series, height=240, unit="", marks=None):
    """Gradyan dolgulu, yuvarlatılmış yığılmış sütun grafiği.
    series: [(etiket, renk, {kova: değer})]; marks: üstüne ▲ konacak kovalar (anomali)"""
    if not keys or not any(any(s[2].values()) for s in series):
        return "<p class='mut'>Bu aralıkta veri yok.</p>"
    totals = [sum(s[2].get(k, 0) for s in series) for k in keys]
    W, H, L, B, T = 1000.0, float(height), 56.0, 26.0, 14.0
    vmax = _nice_max(max(totals))
    bw = (W - L - 8) / len(keys)
    defs, parts = [], _axes(W, H, L, B, T, vmax, unit, keys, bw)
    grad = {}
    for label, color, _ in series:
        g = _nid("g")
        grad[label] = g
        defs.append("<linearGradient id='%s' x1='0' y1='0' x2='0' y2='1'>"
                    "<stop offset='0' style='stop-color:%s'/><stop offset='1' style='stop-color:%s;stop-opacity:.6'/>"
                    "</linearGradient>" % (g, color, color))
    rx = min(4.0, bw * 0.25)
    for i, k in enumerate(keys):
        y = H - B
        x = L + i * bw + bw * 0.12
        for label, color, data in series:
            v = data.get(k, 0)
            if not v:
                continue
            h = max(v / float(vmax) * (H - B - T), 1.5)
            y -= h
            parts.append("<rect class='bar' x='%.2f' y='%.2f' width='%.2f' height='%.2f' rx='%.1f' fill='url(#%s)'>"
                         "<title>%s · %s: %s</title></rect>" % (
                             x, y, max(bw * 0.76, 1), h, rx, grad[label], esc(k), esc(label), esc(_short(v))))
        if marks and k in marks:
            parts.append("<text x='%.1f' y='%.1f' text-anchor='middle' class='mark'>▲<title>%s: anormal artış</title></text>" % (
                x + bw * 0.38, max(y - 4, T + 2), esc(k)))
    return "%s<svg viewBox='0 0 %d %d' class='chart' role='img'><defs>%s</defs>%s</svg>" % (
        _legend([(l, c) for l, c, _ in series]), W, H, "".join(defs), "".join(parts))


def svg_lines(keys, series, height=240, unit=""):
    """Altı gradyanla dolan, kalın ve yumuşak köşeli çizgi grafiği.
    series: [(etiket, renk, {kova: değer})]"""
    if not keys or not any(any(s[2].values()) for s in series):
        return "<p class='mut'>Bu aralıkta veri yok.</p>"
    W, H, L, B, T = 1000.0, float(height), 56.0, 26.0, 14.0
    vmax = _nice_max(max(max(s[2].get(k, 0) for k in keys) for s in series))
    bw = (W - L - 8) / len(keys)
    defs, parts = [], _axes(W, H, L, B, T, vmax, unit, keys, bw)
    for label, color, data in series:
        g = _nid("a")
        defs.append("<linearGradient id='%s' x1='0' y1='0' x2='0' y2='1'>"
                    "<stop offset='0' style='stop-color:%s;stop-opacity:.35'/>"
                    "<stop offset='1' style='stop-color:%s;stop-opacity:0'/></linearGradient>" % (g, color, color))
        pts = [(L + i * bw + bw / 2, H - B - data.get(k, 0) / float(vmax) * (H - B - T)) for i, k in enumerate(keys)]
        line = " ".join("%.1f,%.1f" % p for p in pts)
        area = "%.1f,%.1f %s %.1f,%.1f" % (pts[0][0], H - B, line, pts[-1][0], H - B)
        parts.append("<polygon points='%s' fill='url(#%s)'/>" % (area, g))
        parts.append("<polyline points='%s' fill='none' stroke='%s' stroke-width='3' "
                     "stroke-linejoin='round' stroke-linecap='round'/>" % (line, color))
        if len(keys) <= 96:
            for (x, y), k in zip(pts, keys):
                v = data.get(k, 0)
                if v:
                    parts.append("<circle class='dot' cx='%.1f' cy='%.1f' r='4' fill='%s'><title>%s · %s: %s</title></circle>" % (
                        x, y, color, esc(k), esc(label), esc(_short(v))))
    return "%s<svg viewBox='0 0 %d %d' class='chart' role='img'><defs>%s</defs>%s</svg>" % (
        _legend([(l, c) for l, c, _ in series]), W, H, "".join(defs), "".join(parts))


def svg_donut(items, center=""):
    """items: [(etiket, renk, değer)] -> halka grafik + yüzdeli açıklama."""
    items = [i for i in items if i[2] > 0]
    total = float(sum(i[2] for i in items))
    if not total:
        return "<p class='mut'>Veri yok.</p>"
    r, sw, circ = 70.0, 26.0, 2 * 3.14159265 * 70.0
    off, rings = 0.0, []
    for label, color, v in items:
        seg = v / total * circ
        rings.append("<circle r='%.1f' cx='100' cy='100' fill='none' stroke='%s' stroke-width='%.1f' "
                     "stroke-dasharray='%.2f %.2f' stroke-dashoffset='%.2f' transform='rotate(-90 100 100)'>"
                     "<title>%s: %s (%%%.1f)</title></circle>" % (
                         r, color, sw, max(seg - 1.5, 0.5), circ, -off, esc(label), esc(_short(v)), 100 * v / total))
        off += seg
    legend = "".join("<li><i style='background:%s'></i><span>%s</span><b>%s</b><em>%%%.1f</em></li>" % (
        c, esc(l), esc(_short(v)), 100 * v / total) for l, c, v in items)
    return ("<div class='donut'><svg viewBox='0 0 200 200'><circle r='70' cx='100' cy='100' fill='none' "
            "class='ring' stroke-width='26'/>%s<text x='100' y='96' text-anchor='middle' class='dv'>%s</text>"
            "<text x='100' y='118' text-anchor='middle' class='dl'>%s</text></svg><ul>%s</ul></div>") % (
        "".join(rings), esc(_short(total)), esc(center), legend)


def databar(pct, color, text=None):
    """Tablo hücresi içinde yüzde çubuğu."""
    pct = max(0.0, min(100.0, pct))
    return "<div class='db'><i style='width:%.1f%%;background:%s'></i><span>%s</span></div>" % (
        pct, color, esc(text if text is not None else "%%%.1f" % pct))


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


def kpi(label, value, level="blu"):
    """level: red (sorun) / grn (sorun yok) / org (dikkat) / blu (bilgi)."""
    level = level or "blu"
    return "<div class='kpi k-%s'><span>%s</span><b>%s</b></div>" % (level, esc(label), esc(value))


def card(title, body):
    return "<div class='card'><h3>%s</h3>%s</div>" % (esc(title), body)


def rec_card(sev, title, evidence, action):
    """'Ne yapmalı?' öneri kartı. sev: KRİTİK / UYARI / ÖNERİ"""
    cls = {"KRİTİK": "red", "UYARI": "org"}.get(sev, "blu")
    return ("<div class='rec k-%s'><div><span class='tag t-%s'>%s</span><b>%s</b></div>"
            "<p>%s</p><pre>%s</pre></div>") % (cls, cls, esc(sev), esc(title), esc(evidence), esc(action))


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
:root{--bg:#f4f6fb;--panel:#fff;--fg:#101828;--mut:#667085;--line:#e4e7ec;--grid:#eef0f4;--thead:#f8f9fc;--zebra:#fafbfd;--hover:#eef4ff;
--red:#ef4444;--org:#f97316;--amb:#f59e0b;--grn:#10b981;--blu:#3b82f6;--teal:#0d9488;--cyn:#06b6d4;
--shadow:0 1px 2px rgba(16,24,40,.06),0 4px 16px rgba(16,24,40,.06)}
@media (prefers-color-scheme:dark){:root{--bg:#0b1020;--panel:#121a2e;--fg:#eef2ff;--mut:#98a2b3;--line:#24304a;--grid:#1c2640;
--thead:#16203a;--zebra:#141d33;--hover:#1d2a4a;--shadow:0 1px 2px rgba(0,0,0,.4),0 6px 20px rgba(0,0,0,.35)}}
*{box-sizing:border-box}body{background:var(--bg);color:var(--fg);font:14px/1.55 "Segoe UI",system-ui,-apple-system,Arial,sans-serif;margin:0}
header{background:linear-gradient(120deg,#0f766e 0%%,#0369a1 55%%,#1e3a8a 100%%);color:#fff;padding:28px 28px 24px;
box-shadow:inset 0 -1px 0 rgba(255,255,255,.15)}
header h1{font-size:24px;margin:0;letter-spacing:.2px}header p{margin:6px 0 0;opacity:.9;font-size:13px}
nav{position:sticky;top:0;z-index:5;background:var(--panel);box-shadow:var(--shadow);padding:10px 24px;overflow-x:auto;white-space:nowrap}
nav a{display:inline-block;color:var(--mut);text-decoration:none;margin-right:6px;font-size:13px;padding:4px 10px;border-radius:999px}
nav a:hover{background:var(--hover);color:var(--teal)}
main{max-width:1400px;margin:0 auto;padding:8px 20px 24px}
section{background:var(--panel);border-radius:14px;box-shadow:var(--shadow);padding:6px 20px 18px;margin:18px 0}
h2{font-size:17px;margin:14px 0 12px;padding-left:12px;border-left:4px solid var(--teal)}
h3{font-size:14px;margin:4px 0 8px;color:var(--mut);font-weight:600}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px;margin-bottom:6px}
.kpi{position:relative;border-radius:12px;padding:12px 16px 14px;background:var(--panel);border:1px solid var(--line);overflow:hidden}
.kpi:before{content:"";position:absolute;left:0;top:0;right:0;height:4px;background:var(--c)}
.kpi:after{content:"";position:absolute;inset:0;background:var(--c);opacity:.07;pointer-events:none}
.kpi span{display:block;color:var(--mut);font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.4px}
.kpi b{font-size:28px;color:var(--c);line-height:1.2}
.k-red{--c:var(--red)}.k-org{--c:var(--org)}.k-grn{--c:var(--grn)}.k-blu{--c:var(--blu)}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px}
.card{border:1px solid var(--line);border-radius:12px;padding:12px 14px;background:var(--panel)}
.chart{width:100%%;height:auto;display:block}.chart .grid{stroke:var(--grid);stroke-dasharray:4 4}.chart .base{stroke:var(--line);stroke-width:1.5}
.chart .ax{fill:var(--mut);font-size:11px}.chart .bar{transition:opacity .15s}.chart .bar:hover{opacity:.75}
.chart .dot{stroke:var(--panel);stroke-width:2}.chart .dot:hover{r:6}
.legend{margin:2px 0 6px}.lg{margin-right:16px;font-size:12px;color:var(--fg)}.lg i{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px;vertical-align:-1px}
.donut{display:flex;align-items:center;gap:20px;flex-wrap:wrap}.donut svg{width:190px;height:190px;flex:none}
.donut .ring{stroke:var(--grid)}.donut .dv{font-size:26px;font-weight:700;fill:var(--fg)}.donut .dl{font-size:11px;fill:var(--mut)}
.donut ul{list-style:none;margin:0;padding:0;min-width:220px;flex:1}.donut li{display:flex;align-items:center;gap:8px;padding:4px 0;border-bottom:1px dashed var(--line);font-size:13px}
.donut li i{width:12px;height:12px;border-radius:3px;flex:none}.donut li span{flex:1}.donut li em{color:var(--mut);font-style:normal;width:56px;text-align:right}
.wrap{overflow-x:auto;border:1px solid var(--line);border-radius:10px}
table{border-collapse:collapse;width:100%%;font-size:13px}th,td{padding:8px 10px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line)}
th{background:var(--thead);color:var(--mut);font-weight:700;font-size:11px;text-transform:uppercase;letter-spacing:.4px;white-space:nowrap}
tbody tr:nth-child(even){background:var(--zebra)}tbody tr:hover{background:var(--hover)}tbody tr:last-child td{border-bottom:0}
code.sql{font:12px/1.5 Consolas,Menlo,monospace;white-space:pre-wrap;word-break:break-word;display:block;max-width:900px;
background:var(--thead);border-left:3px solid var(--teal);border-radius:6px;padding:6px 8px}
details summary{cursor:pointer;font-size:12px;margin-top:4px}
.db{position:relative;min-width:110px;height:20px;background:var(--grid);border-radius:999px;overflow:hidden}
.db i{position:absolute;left:0;top:0;bottom:0;border-radius:999px;opacity:.9}
.db span{position:relative;font-size:11px;font-weight:700;padding-left:8px;line-height:20px;color:var(--fg)}
.mut{color:var(--mut)}.tag{display:inline-block;border-radius:999px;padding:1px 9px;font-size:11px;font-weight:600;color:#fff;margin:1px 4px 1px 0;white-space:nowrap}
.t-red{background:var(--red)}.t-org{background:var(--org)}.t-blu{background:var(--blu)}.t-grn{background:var(--grn)}
.chart .mark{fill:var(--red);font-size:13px}
.rec{border:1px solid var(--line);border-left:5px solid var(--c);border-radius:10px;padding:12px 16px;margin:10px 0;
background:linear-gradient(90deg,color-mix(in srgb,var(--c) 7%%,transparent),transparent 60%%)}
.rec b{font-size:15px}.rec p{margin:6px 0;color:var(--mut)}
.rec pre{margin:6px 0 0;background:var(--thead);border-radius:6px;padding:8px 10px;font:12px/1.5 Consolas,Menlo,monospace;white-space:pre-wrap}
.note{border-radius:10px;padding:10px 14px;margin:8px 0;background:linear-gradient(90deg,rgba(249,115,22,.14),transparent);border-left:4px solid var(--org)}
footer{color:var(--mut);font-size:12px;text-align:center;padding:8px 24px 32px}
@media (max-width:640px){header{padding:20px 16px}main{padding:4px 10px}section{padding:4px 12px 14px}.grid2{grid-template-columns:1fr}}
</style></head><body><header><h1>%s</h1><p>%s</p></header><nav>%s</nav><main>%s</main>
<footer>dba-toolkit tarafından üretildi · Bu rapor sorgu metni ve kullanıcı adı içerebilir; paylaşırken dikkat edin.</footer></body></html>""" % (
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
        out.append(("org", "Süresinin %%%d'i kilit beklemesi" % (100 * g["lt"] / g["qt"])))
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
        kpi("Yavaş sorgu", A["n"], status(A["n"])),
        kpi("Toplam süre", fmt_ms(A["total"] * 1000), "blu"),
        kpi("Sorgu kalıbı", len(groups), "blu"),
        kpi("En uzun sorgu", fmt_ms(worst * 1000), status(worst > 10)),
        kpi("Index adayı kalıp", len(idx_cand), status(idx_cand)),
        kpi("İlk 10 kalıbın payı", "%%%d" % top_share, "blu"),
    ])
    note = ("<div class='note'>İlk 10 sorgu kalıbı toplam yavaş sorgu süresinin <b>%%%d</b>'ini oluşturuyor. "
            "Optimizasyona buradan başlamak en yüksek getiriyi sağlar.</div>" % top_share)
    per = "Günlük" if daily else "Saatlik"
    db_donut = svg_donut([(k, CATEGORY[i % len(CATEGORY)], round(v, 1)) for i, (k, v) in enumerate(A["db_t"].most_common(8))],
                         "sn toplam süre")
    user_donut = svg_donut([(k, CATEGORY[(i + 3) % len(CATEGORY)], round(v, 1)) for i, (k, v) in enumerate(A["user_t"].most_common(8))],
                           "sn toplam süre")
    sections = [("Özet", "<div class='kpis'>%s</div>%s" % (kpis, note) +
                 "<div class='grid2'>%s%s</div>" % (
                     card("%s yavaş sorgu adedi" % per, svg_stacked(keys, [("Sorgu adedi", PAL["blu"], agg(A["hourly_n"]))])),
                     card("%s toplam sorgu süresi (sn)" % per, svg_lines(keys, [("Süre (sn)", PAL["org"], agg(A["hourly_t"]))]))) +
                 "<div class='grid2' style='margin-top:16px'>%s%s</div>" % (
                     card("Veritabanına göre süre", db_donut), card("Kullanıcıya göre süre", user_donut)))]

    rows = []
    for i, (fp, g) in enumerate(ranked[:top]):
        tags = "".join("<span class='tag t-%s'>%s</span>" % (c, esc(t)) for c, t in hints(g["sample"], g))
        rows.append([str(i + 1), str(g["n"]), esc(fmt_ms(g["qt"] * 1000)),
                     databar(100 * g["qt"] / A["total"], share_color(100 * g["qt"] / A["total"])) if A["total"] else "-",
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
          databar(min(100.0, 25 * len(str(int(g["exam"] / max(g["sent"], 1))))),
                  PAL["red"] if g["exam"] / max(g["sent"], 1) > 1000 else PAL["amb"],
                  "%d:1" % (g["exam"] / max(g["sent"], 1))), code(fp)] for fp, g in by_exam]) +
        "<p class='mut'>Oran yüksekse sorgu çok satır okuyup az satır döndürüyor: WHERE/JOIN kolonlarına uygun index ve EXPLAIN analizi yapın.</p>"))

    def dist(cnt, tcnt):
        return table(["Ad", "Sorgu", "Toplam süre"], [[esc(k), str(v), esc(fmt_ms(tcnt.get(k, 0) * 1000))]
                                                     for k, v in cnt.most_common(top)])
    sections.append(("Dağılım", "<h3>Veritabanı</h3>" + dist(A["dbs"], A["db_t"]) +
                     "<h3>Kullanıcı</h3>" + dist(A["users"], A["user_t"]) +
                     "<h3>Kaynak host</h3>" + table(["Host", "Sorgu"], [[esc(k), str(v)] for k, v in A["hosts"].most_common(top)])))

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
