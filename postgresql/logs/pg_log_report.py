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


def svg_stacked(keys, series, height=240, unit=""):
    """Gradyan dolgulu, yuvarlatılmış yığılmış sütun grafiği.
    series: [(etiket, renk, {kova: değer})]"""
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
.note{border-radius:10px;padding:10px 14px;margin:8px 0;background:linear-gradient(90deg,rgba(249,115,22,.14),transparent);border-left:4px solid var(--org)}
footer{color:var(--mut);font-size:12px;text-align:center;padding:8px 24px 32px}
@media (max-width:640px){header{padding:20px 16px}main{padding:4px 10px}section{padding:4px 12px 14px}.grid2{grid-template-columns:1fr}}
</style></head><body><header><h1>%s</h1><p>%s</p></header><nav>%s</nav><main>%s</main>
<footer>dba-toolkit tarafından üretildi · Bu rapor sorgu metni ve kullanıcı adı içerebilir; paylaşırken dikkat edin.</footer></body></html>""" % (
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
    (re.compile(r"canceling statement due to conflict with recovery"), "Replika çakışması ile sorgu iptali", "org"),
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
        kpi("Kritik olay", crit, status(crit)),
        kpi("PANIC / FATAL", "%d / %d" % (lv["PANIC"], lv["FATAL"]), status(lv["PANIC"] or lv["FATAL"])),
        kpi("ERROR", lv["ERROR"], status(lv["ERROR"])),
        kpi("Yavaş sorgu", slow_n, status(slow_n)),
        kpi("Deadlock", len(A["deadlocks"]), status(A["deadlocks"])),
        kpi("Kilit bekleme", sum(l[0] for l in A["locks"].values()), status(A["locks"])),
        kpi("Başarısız giriş", auth_n, status(auth_n)),
        kpi("Checkpoint", len(A["ckpt"]), "blu"),
    ])
    per = "Günlük" if daily else "Saatlik"
    chart = svg_stacked(keys, [("PANIC", PAL["dred"], agg(A["hourly"]["PANIC"])),
                               ("FATAL", PAL["red"], agg(A["hourly"]["FATAL"])),
                               ("ERROR", PAL["org"], agg(A["hourly"]["ERROR"])),
                               ("WARNING", PAL["yel"], agg(A["hourly"]["WARNING"]))])
    chart2 = svg_lines(keys, [("Yavaş sorgu", PAL["blu"], agg(A["hourly"]["slow"])),
                              ("Kilit bekleme", PAL["red"], agg(A["hourly"]["lock"])),
                              ("Yeni bağlantı", PAL["teal"], agg(A["hourly"]["conn"]))])
    lvl_colors = {"PANIC": PAL["dred"], "FATAL": PAL["red"], "ERROR": PAL["org"], "WARNING": PAL["yel"],
                  "LOG": PAL["blu"], "NOTICE": PAL["cyn"], "INFO": PAL["teal"]}
    donut = svg_donut([(k, lvl_colors.get(k, PAL["slate"]), v) for k, v in lv.most_common()], "log olayı")
    slow_db = collections.Counter()
    for s in A["slow"].values():
        for d in (s["dbs"] or {"-"}):
            slow_db[d] += s["total"] / max(len(s["dbs"]), 1)
    donut2 = svg_donut([(d, CATEGORY[i % len(CATEGORY)],round(v / 1000.0, 1)) for i, (d, v) in enumerate(slow_db.most_common(8))],
                       "sn yavaş sorgu")
    sections = [("Özet", "<div class='kpis'>%s</div>" % kpis +
                 "<div class='grid2'>%s%s</div>" % (card("%s hata dağılımı" % per, chart),
                                                    card("%s yavaş sorgu, kilit ve bağlantı" % per, chart2)) +
                 "<div class='grid2' style='margin-top:16px'>%s%s</div>" % (
                     card("Log seviyeleri", donut), card("Veritabanına göre yavaş sorgu süresi", donut2)))]

    ev_rows = [[esc(ts.strftime("%Y-%m-%d %H:%M:%S")), "<span class='tag t-%s'>%s</span>" % (c, esc(l)), code(m, 300)]
               for ts, l, c, m in A["events"][-200:]]
    sections.append(("Kritik Olaylar", table(["Zaman", "Olay", "Mesaj"], ev_rows)))

    slow = sorted(A["slow"].items(), key=lambda kv: -kv[1]["total"])[:top]
    slow_total = sum(s["total"] for s in A["slow"].values()) or 1
    rows = [[str(i + 1), str(s["n"]), esc(fmt_ms(s["total"])),
             databar(100 * s["total"] / slow_total, share_color(100 * s["total"] / slow_total)),
             esc(fmt_ms(s["total"] / s["n"])), esc(fmt_ms(s["max"])),
             esc(", ".join(sorted(s["dbs"]))[:80] or "-"), code(fp)] for i, (fp, s) in enumerate(slow)]
    hint = "" if A["slow"] else "<p class='mut'>Yavaş sorgu satırı yok. log_min_duration_statement açık mı?</p>"
    sections.append(("Yavaş Sorgular (toplam süreye göre)", hint + table(
        ["#", "Adet", "Toplam", "Pay", "Ortalama", "En uzun", "Veritabanı", "Sorgu kalıbı"], rows)))

    er = sorted(A["errors"].items(), key=lambda kv: -kv[1]["n"])[:top]
    err_max = max([v["n"] for v in A["errors"].values()] or [1])
    rows = [["<span class='tag t-%s'>%s</span>" % ("red" if lvl != "ERROR" else "org", lvl),
             databar(100.0 * v["n"] / err_max, PAL["red"] if lvl != "ERROR" else PAL["org"], str(v["n"])),
             esc(v["first"].strftime("%m-%d %H:%M")), esc(v["last"].strftime("%m-%d %H:%M")),
             esc(", ".join("%s (%d)" % kv for kv in v["users"].most_common(3)) or "-"),
             code(msg, 300) + (("<div class='mut'>Örnek sorgu:</div>" + code(v["stmt"], 300)) if v["stmt"] else "")]
            for (lvl, msg), v in er]
    sections.append(("Hata Kalıpları", table(["Seviye", "Adet", "İlk", "Son", "Kullanıcı@DB", "Mesaj"], rows)))

    rows = [[esc(mode), str(v[0]), esc(fmt_ms(v[2] / v[0])), esc(fmt_ms(v[1]))]
            for mode, v in sorted(A["locks"].items(), key=lambda kv: -kv[1][0])]
    dl = [[esc(ts.strftime("%Y-%m-%d %H:%M:%S")), code(d, 400), code(s, 300)] for ts, d, s in A["deadlocks"][-50:]]
    sections.append(("Kilitler ve Deadlock'lar",
                     "<h3>Kilit beklemeleri (log_lock_waits)</h3>" +
                     table(["Kilit modu", "Adet", "Ortalama bekleme*", "En uzun*"], rows) +
                     "<p class='mut'>* Log satırındaki süre, bekleme o an deadlock_timeout'u aştığında yazılır; gerçek bekleme daha uzun olabilir.</p>"
                     "<h3>Deadlock'lar</h3>" + table(["Zaman", "Detay", "Sorgu"], dl)))

    ck = A["ckpt"]
    ck_html = "<p class='mut'>Checkpoint logu yok (log_checkpoints).</p>"
    if ck:
        reasons = ", ".join("%s: %d" % kv for kv in A["ckpt_reason"].most_common())
        wal = A["ckpt_reason"].get("wal", 0)
        tot = sum(A["ckpt_reason"].values()) or 1
        warn = ("<div class='note'><span class='tag t-org'>UYARI</span> Checkpoint'lerin %%%d'i WAL dolduğu için tetiklenmiş: max_wal_size artırılmalı.</div>" % (100 * wal / tot)) if wal / float(tot) > 0.2 else ""
        ck_html = warn + table(["Adet", "Ortalama süre", "En uzun", "Ortalama yazılan buffer", "Tetiklenme sebepleri"], [[
            str(len(ck)), "%.1f sn" % (sum(c[1] for c in ck) / len(ck)), "%.1f sn" % max(c[1] for c in ck),
            "%d" % (sum(c[0] for c in ck) / len(ck)), esc(reasons)]])
    av = sorted(A["autovac"].items(), key=lambda kv: -kv[1][1])[:top]
    av_rows = [[code(t, 120), esc(kind), str(v[0]), "%.1f sn" % v[1]] for (t, kind), v in av]
    sections.append(("Checkpoint ve Autovacuum", "<h3>Checkpoint</h3>" + ck_html +
                     "<h3>En uzun süren autovacuum / autoanalyze</h3>" + table(["Tablo", "Tür", "Adet", "Toplam süre"], av_rows)))

    tp = sorted(A["temp"].items(), key=lambda kv: -kv[1][1])[:top]
    sections.append(("Temp Dosya Üreten Sorgular", table(
        ["Adet", "Toplam boyut", "En büyük", "Sorgu kalıbı"],
        [[str(v[0]), esc(fmt_size(v[1])), esc(fmt_size(v[2])), code(fp)] for fp, v in tp]) +
        "<p class='mut'>work_mem'e sığmayıp diske taşan sort/hash işlemleri. Çözüm: sorgu/index iyileştirme veya ilgili rol için work_mem artırma.</p>"))

    af = [[esc(k[0]), esc(k[1]), esc(k[2]), esc(k[3]), str(n)] for k, n in A["authfail"].most_common(top)]
    cn = [[esc(k), str(n)] for k, n in A["conn"].most_common(top)]
    sections.append(("Güvenlik ve Bağlantılar",
                     "<h3>Başarısız oturum açma</h3>" + table(["Tür", "Kullanıcı", "Veritabanı", "Kaynak host", "Adet"], af) +
                     "<h3>En çok bağlanan kullanıcı@veritabanı</h3>" +
                     (table(["Kullanıcı@DB", "Bağlantı"], cn) if cn else "<p class='mut'>Bağlantı logu yok (log_connections).</p>")))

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
