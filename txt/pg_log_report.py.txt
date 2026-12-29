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

v2 - uzman katmanı:
* auto_explain planlarını okur (text ve JSON). Aynı sorgunun planı değiştiyse
  yakalar, iyi ve kötü planı karşılaştırır, neyin değiştiğini (index → Seq Scan,
  join yöntemi) yazar ve eski plana dönüş adımlarını SQL'leriyle verir.
* Her yavaş plan için teşhis: seçici filtreye rağmen Seq Scan, Nested Loop
  içinde tekrarlanan tarama, hatalı satır tahmini, diske taşan sort/hash,
  lossy bitmap, alınamayan paralel worker... ve CREATE INDEX / CREATE STATISTICS
  / work_mem önerisi.
* Plan logu olmasa da: zamanla yavaşlayan sorgular (süre sıçraması).
* Kullanıcı bazında hatalar: kim, ne kadar, ne zaman, hangi hata (ısı haritası).
* Linux katmanı: fork / açık dosya / /dev/shm / huge pages hataları, fsync
  duraklamaları, aynı dakikada çok sayıda farklı sorgunun yavaşladığı
  "sistem kaynaklı" anlar.

* Bağımlılık yok: Python 3.6+ standart kütüphane. İnternet gerekmez;
  rapor harici CSS/JS yüklemez, kurum içinde e-postayla paylaşılabilir.
* Formatlar: stderr (log_line_prefix başında %m veya %t olmalı) ve jsonlog (PG15+).
  .gz dosyaları doğrudan okunur.
* Rapor sorgu metinleri ve kullanıcı adları içerir: repoya koymayın.

Kullanım:
  python3 pg_log_report.py /var/lib/pgsql/15/data/log/postgresql-*.log
  python3 pg_log_report.py postgresql-Mon.log postgresql-Tue.log.gz -o rapor.html
  python3 pg_log_report.py --since "2026-11-30 08:00" log/*.log

Kullanıcı / veritabanı adı raporda "(bilinmiyor)" görünüyorsa log_line_prefix'inizi verin
(rapor kullanıcı@db ve user=..,db=.. biçimlerini kendisi tanır, diğerleri için gerekir):
  python3 pg_log_report.py --prefix "$(psql -Atc 'show log_line_prefix')" postgresql-*.log

Kaynak kullanımı: veritabanına BAĞLANMAZ, sadece dosyayı okur. Tek CPU çekirdeği
kullanır, bellek birkaç on MB'ı geçmez (dosya satır satır okunur). Ölçüm: 300 MB /
2,3 milyon satırlık logda ~65 sn (masaüstü CPU). Production DB sunucusunda en düşük
öncelikle çalıştırın:
  nice -n 19 ionice -c3 python3 pg_log_report.py postgresql-*.log -o rapor.html

En dolu rapor için önerilen ayarlar (pg_config_advisor.py bunları da önerir):
  log_min_duration_statement = 1000, log_lock_waits = on, log_checkpoints = on,
  log_autovacuum_min_duration = 10s, log_temp_files = 10MB, log_connections = on,
  log_line_prefix = '%m [%p] %q%u@%d '

Plan analizi için (postgresql.conf, restart gerekir):
  shared_preload_libraries = 'pg_stat_statements,auto_explain'
  auto_explain.log_min_duration = '500ms'   # plan değişimini görmek için düşük tutun
  auto_explain.log_analyze = on              # gerçek satır sayıları (tahmin hatası teşhisi)
  auto_explain.log_buffers = on
  auto_explain.log_timing = off              # ek yükün asıl kaynağı zamanlayıcıdır; satırlar yine gelir
  auto_explain.log_format = text             # json da desteklenir
Not: log_analyze tüm sorgulara ölçüm ekler; yoğun OLTP'de auto_explain.sample_rate = 0.1 ile örnekleyin.
"""
import argparse
import collections
import datetime
import gzip
import hashlib
import html
import json
import re
import sys

VERSION = "2.1.0"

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
RE_CKPT_SYNC = re.compile(r"sync=([\d.]+) s.*?longest=([\d.]+) s", re.S)
RE_AUTOVAC = re.compile(r"^automatic (aggressive )?(vacuum|analyze)( to prevent wraparound)? of table \"([^\"]+)\"")
RE_ELAPSED = re.compile(r"elapsed: ([\d.]+) s")
RE_TUPLES = re.compile(r"tuples: (\d+) removed, (\d+) remain, (\d+) are dead but not yet removable")
RE_XIDAGE = re.compile(r"(?:which was|older by) (\d+) XIDs? old", re.I)
RE_SKIPVAC = re.compile(r"^skipping (?:vacuum|analyze) of \"([^\"]+)\" --- lock not available")
RE_HOLDER = re.compile(r"Process(?:es)? holding the lock: ([\d, ]+)\.")
RE_PID = re.compile(r"\[(\d+)(?:-\d+)?\]")
RE_CONN_RECV = re.compile(r"^connection received: host=(\S+)")
RE_DISCONN = re.compile(r"^disconnection: session time: (\d+):(\d+):([\d.]+) user=(\S+) database=(\S+)")
# Bağlantı sağlığı: sıra önemli (özelden genele)
CONN_ISSUES = [
    ("unexpected EOF on client connection with an open transaction", "Açık transaction varken istemci koptu"),
    ("unexpected EOF on client connection", "İstemci bağlantıyı düzgün kapatmadı"),
    ("could not receive data from client", "İstemci bağlantısı koptu (reset)"),
    ("could not send data to client", "İstemciye veri gönderilemedi"),
    ("idle-in-transaction timeout", "idle-in-transaction timeout ile sonlandırıldı"),
    ("canceling statement due to statement timeout", "statement_timeout ile iptal"),
    ("canceling statement due to lock timeout", "lock_timeout ile iptal"),
    ("canceling statement due to user request", "Uygulama/kullanıcı iptali"),
    ("terminating connection due to administrator command", "Yönetici tarafından sonlandırıldı"),
    ("too many clients already", "Bağlantı limiti doldu"),
    ("remaining connection slots are reserved", "Bağlantı limiti doldu"),
]
RE_TEMP = re.compile(r"^temporary file: path \"[^\"]+\", size (\d+)")
RE_CONN = re.compile(r"^connection authorized: user=(\S+)(?: database=(\S+))?")
RE_AUTHFAIL = re.compile(r"(?:password|Ident|peer|LDAP|RADIUS|GSSAPI|SSPI|certificate|SCRAM) authentication failed for user \"([^\"]+)\"")
RE_NOHBA = re.compile(r"no pg_hba\.conf entry for host \"([^\"]+)\", user \"([^\"]+)\", database \"([^\"]+)\"")
RE_NUM = re.compile(r"\b\d+\b")

CRITICAL = [
    (re.compile(r"could not fork"), "Yeni süreç açılamadı (fork): süreç/bellek limiti", "red"),
    (re.compile(r"[Tt]oo many open files"), "Açık dosya limiti doldu (ulimit -n)", "red"),
    (re.compile(r"could not resize shared memory segment|could not map anonymous shared memory"),
     "Paylaşımlı bellek ayrılamadı (/dev/shm, huge pages)", "red"),
    (re.compile(r"archive command failed|archiving write-ahead log file .* failed"), "WAL arşivleme başarısız", "org"),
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
    (re.compile(r"requested WAL segment .* has already been removed"), "Replikanın ihtiyaç duyduğu WAL silinmiş", "red"),
]


class Entry(object):
    __slots__ = ("ts", "level", "msg", "user", "db", "extra", "pid")

    def __init__(self, ts, level, msg, user=None, db=None, pid=None):
        self.ts, self.level, self.msg, self.user, self.db, self.pid = ts, level, msg, user, db, pid
        self.extra = {}


# Ucuz ön filtre: bu kelimelerden biri geçmiyorsa CRITICAL regex'leri hiç çalıştırılmaz.
CRIT_WORDS = ("signal", "exit code", "terminating any", "space left", "out of memory", "could not",
              "wraparound", "vacuumed within", "shutdown request", "ready to accept", "was interrupted",
              "not properly", "too many clients", "connection slots", "replication slot", "conflict with recovery",
              "already been removed", "fork", "open files", "shared memory", "archiv")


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


# --------------------------------------------------------------------------- #
# Kullanıcı / veritabanı ayrıştırma
#   1) --prefix verilirse: log_line_prefix birebir regex'e çevrilir (en güvenilir yol)
#   2) verilmezse: yaygın biçimler denenir: user=x,db=y | user=x db=y | x@y | [x]@[y]
# --------------------------------------------------------------------------- #
RE_U_KV = re.compile(r"(?:^|[\s\[(,;])(?:user|usr|role|u)\s*[=:]\s*([^\s,;\[\]()@]*)", re.I)
RE_D_KV = re.compile(r"(?:^|[\s\[(,;])(?:db|database|dbname|d)\s*[=:]\s*([^\s,;\[\]()@]*)", re.I)
RE_USERDB_BR = re.compile(r"\[([\w.\-]+)\]\s*@\s*\[([\w.\-]+)\]")
PREFIX_RX = {
    "p": r"(?P<pid>\d+)",
    "u": r"(?P<user>[^\s,;@\[\]()]*)",
    "d": r"(?P<db>[^\s,;@\[\]()]*)",
    "m": r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?: ?(?:[A-Za-z]{2,5}|[+-]\d{2}(?::?\d{2})?))?",
    "t": r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?: ?(?:[A-Za-z]{2,5}|[+-]\d{2}(?::?\d{2})?))?",
    "n": r"\d+(?:\.\d+)?", "l": r"\d+", "c": r"[0-9a-f]+\.[0-9a-f]+", "e": r"[0-9A-Z]{5}",
    "x": r"\d*", "v": r"[\d/]*", "Q": r"-?\d+", "P": r"\d*",
}
PARSE = {}


def prefix_to_regex(prefix):
    """log_line_prefix ('%m [%p] user=%u,db=%d ') -> satır başına uyan regex (pid/user/db grupları)."""
    out, used, opt, i = [], set(), False, 0
    while i < len(prefix):
        ch = prefix[i]
        if ch != "%":
            out.append(r"\s*" if ch == " " else re.escape(ch))
            i += 1
            continue
        m = re.match(r"%(-?\d+)?(.)", prefix[i:])
        if not m:
            out.append(re.escape(ch))
            i += 1
            continue
        i += m.end()
        pad, k = m.group(1), m.group(2)
        if k == "%":
            out.append("%")
            continue
        if k == "q":  # oturumu olmayan süreçlerde (checkpointer vb.) buradan sonrası boş gelir
            out.append("(?:")
            opt = True
            continue
        rx = PREFIX_RX.get(k, r".*?")
        g = re.match(r"\(\?P<(\w+)>", rx)
        if g and g.group(1) in used:
            rx = "(?:" + rx[len(g.group(0)):]
        elif g:
            used.add(g.group(1))
        out.append((r"\s*" + rx + r"\s*") if pad else rx)
    if opt:
        out.append(")?")
    return re.compile("^" + "".join(out))


def guess_user_db(prefix):
    """Prefix metninden (seviye kelimesinden önceki kısım) kullanıcı ve veritabanı."""
    u, d = RE_U_KV.search(prefix), RE_D_KV.search(prefix)
    if u or d:
        return (u.group(1) if u else None) or None, (d.group(1) if d else None) or None
    m = RE_USERDB_BR.search(prefix) or RE_USERDB.search(prefix)
    if m:
        return m.group(1) or None, m.group(2) or None
    return None, None


def iter_entries(paths, prefix=None):
    """Satırları olaylara dönüştürür; DETAIL/STATEMENT vb. önceki olaya eklenir.
    prefix: postgresql.conf'taki log_line_prefix (verilirse kullanıcı/DB/pid birebir okunur)."""
    prx = prefix_to_regex(prefix) if prefix else None
    PARSE.clear()
    PARSE.update({"entries": 0, "client": 0, "client_user": 0, "client_db": 0, "sample": None,
                  "prefix": prefix, "prefix_miss": 0})
    last = None

    def note(e, pre):
        PARSE["entries"] += 1
        if e.level in ("ERROR", "FATAL") or e.msg.startswith("duration:"):
            PARSE["client"] += 1
            PARSE["client_user"] += 1 if e.user else 0
            PARSE["client_db"] += 1 if e.db else 0
            if PARSE["sample"] is None:
                PARSE["sample"] = pre.strip()[:160]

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
                              j.get("message", ""), j.get("user"), j.get("dbname"),
                              str(j["pid"]) if j.get("pid") else None)
                    for k, key in (("DETAIL", "detail"), ("HINT", "hint"), ("STATEMENT", "statement")):
                        if j.get(key):
                            e.extra[k] = j[key]
                    if last:
                        yield last
                    last = e
                    note(e, "jsonlog")
                    continue
                m = RE_TS.match(line)
                if not m:
                    if last is not None and line.strip():
                        if last.extra:
                            k = list(last.extra)[-1]
                            last.extra[k] += "\n" + line.strip()
                        else:
                            last.msg += "\n" + (line[1:] if line.startswith("\t") else line).rstrip()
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
                pre = rest[:lm.start()]
                user = db = pid = None
                if prx:
                    pm = prx.match(line)
                    if pm:
                        gd = pm.groupdict()
                        user, db, pid = gd.get("user") or None, gd.get("db") or None, gd.get("pid") or None
                    else:
                        PARSE["prefix_miss"] += 1
                if not prx or not (user or db):
                    gu, gdb = guess_user_db(pre)
                    user, db = user or gu, db or gdb
                if not pid:
                    pm2 = RE_PID.search(pre)
                    pid = pm2.group(1) if pm2 else None
                if last:
                    yield last
                last = Entry(ts, level, msg, user, db, pid)
                note(last, pre)
    if last:
        yield last


def parse_problem(A):
    """Kullanıcı/DB logdan okunamadıysa açıklama metni, okunduysa None."""
    P = A.get("parse") or {}
    c = P.get("client", 0)
    if c >= 5 and P.get("client_user", 0) < 0.1 * c:
        return ("%d istemci olayından (yavaş sorgu / hata) sadece %d tanesinde kullanıcı adı okunabildi. "
                "Örnek satır başı: '%s'" % (c, P.get("client_user", 0), P.get("sample") or "?"))
    return None


# --------------------------------------------------------------------------- #
# Analiz
# --------------------------------------------------------------------------- #
def analyze(entries, since=None, until=None):
    A = {
        "levels": collections.Counter(), "first": None, "last": None, "lines": 0,
        "hourly": collections.defaultdict(collections.Counter),
        "slow": {}, "errors": {}, "locks": collections.defaultdict(lambda: [0, 0.0, 0.0]),
        "deadlocks": [], "ckpt_reason": collections.Counter(), "ckpt": [], "ckpt_freq": 0,
        "vac": {}, "temp": {}, "temp_role": collections.defaultdict(list),
        "conn": collections.Counter(), "authfail": collections.Counter(), "authfail_ev": [], "events": [],
        "sessions": collections.defaultdict(lambda: [0, 0.0, 0]), "connissues": collections.Counter(),
        "lockq": {}, "lock_kind": collections.Counter(),
        "plans": {}, "plan_n": 0, "uerr": {}, "slow_min": collections.defaultdict(set),
        "lock_min": collections.Counter(), "ckpt_ts": [], "ckpt_sync": [],
    }
    pid_host, pid_stmt = {}, {}

    def remember(pid, fp):
        if pid:
            if len(pid_stmt) > 200000:
                pid_stmt.clear()
            pid_stmt[pid] = fp

    for e in entries:
        if since and e.ts < since or until and e.ts > until:
            continue
        A["lines"] += 1
        A["first"] = e.ts if A["first"] is None or e.ts < A["first"] else A["first"]
        A["last"] = e.ts if A["last"] is None or e.ts > A["last"] else A["last"]
        A["levels"][e.level] += 1
        hk = e.ts.replace(minute=0, second=0)
        msg = e.msg
        who = "%s@%s" % (e.user or "?", e.db or "?")

        if e.level in ("ERROR", "FATAL", "PANIC", "WARNING"):
            A["hourly"][e.level][hk] += 1
        if is_critical_candidate(msg):
            for rx, label, color in CRITICAL:
                if rx.search(msg):
                    A["events"].append((e.ts, label, color, msg.split("\n")[0][:300]))
                    break
        if e.level != "LOG" or msg.startswith(("could not", "unexpected EOF")):
            for needle, label in CONN_ISSUES:
                if needle in msg:
                    A["connissues"][(label, who)] += 1
                    break
        if "STATEMENT" in e.extra:
            remember(e.pid, e.extra["STATEMENT"])  # ham metin; sadece gerektiğinde normalleştirilir

        if msg.startswith("duration:") and " plan:" in msg[:40]:
            pm = RE_PLAN.match(msg)
            if pm:
                record_plan(A, e, float(pm.group(1)), pm.group(2))
                continue

        m = RE_DUR.match(msg)
        if m:
            ms, sql = float(m.group(1)), m.group(2)
            fp = fingerprint(sql)
            remember(e.pid, sql)
            s = A["slow"].setdefault(fp, {"n": 0, "total": 0.0, "max": 0.0, "sample": sql, "users": set(), "dbs": set()})
            s["n"] += 1
            s["total"] += ms
            if ms > s["max"]:
                s["max"], s["sample"] = ms, sql
            if e.user:
                s["users"].add(e.user)
            if e.db:
                s["dbs"].add(e.db)
            keep_sample(s.setdefault("smp", []), (e.ts, ms))
            mk = e.ts.replace(second=0)
            if len(A["slow_min"][mk]) < 50:
                A["slow_min"][mk].add(fp)
            A["hourly"]["slow"][hk] += 1
            continue

        if e.level in ("ERROR", "FATAL", "PANIC"):
            key = (e.level, RE_NUM.sub("N", msg.split("\n")[0])[:300])
            er = A["errors"].setdefault(key, {"n": 0, "first": e.ts, "last": e.ts, "stmt": e.extra.get("STATEMENT", ""),
                                              "users": collections.Counter()})
            er["n"] += 1
            er["last"] = e.ts
            if e.user:
                er["users"][who] += 1
            u = A["uerr"].setdefault(e.user or "(bilinmiyor)", {"n": 0, "lv": collections.Counter(), "first": e.ts, "last": e.ts,
                                                                "hours": collections.Counter(), "kinds": collections.Counter(),
                                                                "dbs": collections.Counter()})
            u["n"] += 1
            u["lv"][e.level] += 1
            u["last"] = e.ts
            u["hours"][hk] += 1
            u["kinds"][key] += 1
            u["dbs"][e.db or "?"] += 1
            if "deadlock detected" in msg:
                A["deadlocks"].append((e.ts, e.extra.get("DETAIL", ""), e.extra.get("STATEMENT", "")))
            ma = RE_AUTHFAIL.search(msg)
            if ma:
                host = pid_host.get(e.pid, "?")
                A["authfail"][("şifre/kimlik hatası", ma.group(1), e.db or "?", host)] += 1
                if len(A["authfail_ev"]) < 200000:
                    A["authfail_ev"].append((e.ts, host, ma.group(1)))
            mh = RE_NOHBA.search(msg)
            if mh:
                A["authfail"][("pg_hba kaydı yok", mh.group(2), mh.group(3), mh.group(1))] += 1
                if len(A["authfail_ev"]) < 200000:
                    A["authfail_ev"].append((e.ts, mh.group(1), mh.group(2)))
            continue

        m = RE_LOCKWAIT.search(msg)
        if m:
            mode, target, waited = m.group(1), m.group(2), float(m.group(3))
            l = A["locks"][mode]
            l[0] += 1
            l[1] = max(l[1], waited)
            l[2] += waited
            kind = target.split()[0]
            A["lock_kind"][kind] += 1
            A["hourly"]["lock"][hk] += 1
            A["lock_min"][e.ts.replace(second=0)] += 1
            raw = e.extra.get("STATEMENT") or pid_stmt.get(e.pid)
            waiter = fingerprint(raw) if raw else "(sorgu loglanmamış)"
            q = A["lockq"].setdefault(waiter, {"n": 0, "kinds": collections.Counter(), "blockers": collections.Counter(),
                                               "max": 0.0})
            q["n"] += 1
            q["kinds"]["%s / %s" % (mode, kind)] += 1
            q["max"] = max(q["max"], waited)
            hm = RE_HOLDER.search(e.extra.get("DETAIL", ""))
            if hm:
                holder = hm.group(1).split(",")[0].strip()
                braw = pid_stmt.get(holder)
                q["blockers"][fingerprint(braw) if braw else "(pid %s: sorgusu logda yok)" % holder] += 1
            continue
        if msg.startswith("checkpoints are occurring too frequently"):
            A["ckpt_freq"] += 1
            continue
        m = RE_CKPT_START.match(msg)
        if m:
            for r in m.group(1).split():
                A["ckpt_reason"][r] += 1
            if len(A["ckpt_ts"]) < 50000:
                A["ckpt_ts"].append(e.ts.replace(second=0))
            continue
        m = RE_CKPT_DONE.match(msg)
        if m:
            A["ckpt"].append((int(m.group(1)), float(m.group(2))))
            sm = RE_CKPT_SYNC.search(msg)
            if sm and len(A["ckpt_sync"]) < 50000:
                A["ckpt_sync"].append((e.ts, float(sm.group(1)), float(sm.group(2))))
            continue
        m = RE_AUTOVAC.match(msg)
        if m:
            table_name, kind = m.group(4), m.group(2)
            v = A["vac"].setdefault(table_name, {"vacuum": 0, "analyze": 0, "elapsed": 0.0, "removed": 0,
                                                 "notrem_max": 0, "xid_age_max": 0, "wrap": 0, "skipped": 0})
            v[kind] += 1
            el = RE_ELAPSED.search(msg)
            v["elapsed"] += float(el.group(1)) if el else 0
            if m.group(3) or (m.group(1) and "wraparound" in msg):
                v["wrap"] += 1
            tm = RE_TUPLES.search(msg)
            if tm:
                v["removed"] += int(tm.group(1))
                v["notrem_max"] = max(v["notrem_max"], int(tm.group(3)))
            xm = RE_XIDAGE.search(msg)
            if xm:
                v["xid_age_max"] = max(v["xid_age_max"], int(xm.group(1)))
            continue
        m = RE_SKIPVAC.match(msg)
        if m:
            v = A["vac"].setdefault(m.group(1), {"vacuum": 0, "analyze": 0, "elapsed": 0.0, "removed": 0,
                                                 "notrem_max": 0, "xid_age_max": 0, "wrap": 0, "skipped": 0})
            v["skipped"] += 1
            continue
        m = RE_TEMP.match(msg)
        if m:
            size = int(m.group(1))
            fp = fingerprint(e.extra.get("STATEMENT", "(sorgu loglanmamış)"))
            t = A["temp"].setdefault(fp, [0, 0, 0])
            t[0] += 1
            t[1] += size
            t[2] = max(t[2], size)
            sizes = A["temp_role"][e.user or UNKNOWN]
            if len(sizes) < 20000:
                sizes.append(size)
            continue
        m = RE_CONN_RECV.match(msg)
        if m:
            if e.pid:
                if len(pid_host) > 200000:
                    pid_host.clear()
                pid_host[e.pid] = m.group(1)
            continue
        m = RE_CONN.match(msg)
        if m:
            A["conn"]["%s@%s" % (m.group(1), m.group(2) or "replication")] += 1
            A["hourly"]["conn"][hk] += 1
            continue
        m = RE_DISCONN.match(msg)
        if m:
            secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
            s = A["sessions"]["%s@%s" % (m.group(4), m.group(5))]
            s[0] += 1
            s[1] += secs
            s[2] += 1 if secs < 1.0 else 0
    A["parse"] = dict(PARSE)
    return A


def record_plan(A, e, ms, body):
    """auto_explain kaydını sorgu kalıbı -> plan varyantı olarak saklar."""
    query, nodes = parse_plan(body)
    if not nodes:
        return
    A["plan_n"] += 1
    fp = fingerprint(query or e.extra.get("STATEMENT", "") or "(sorgu metni yok)")
    sig = plan_signature(nodes)
    P = A["plans"].setdefault(fp, {"variants": {}, "seq": [], "query": query, "users": collections.Counter(),
                                   "dbs": collections.Counter()})
    v = P["variants"].get(sig)
    if v is None:
        if len(P["variants"]) >= 20:
            return
        v = P["variants"][sig] = {"n": 0, "total": 0.0, "max": 0.0, "first": e.ts, "last": e.ts, "nodes": nodes,
                                  "sample": query, "users": collections.Counter(), "id": len(P["variants"]) + 1}
    v["n"] += 1
    v["total"] += ms
    v["last"] = e.ts
    v["users"][e.user or UNKNOWN] += 1
    if ms >= v["max"]:
        v["max"], v["nodes"], v["sample"], v["raw"] = ms, nodes, query, body.strip("\n")[:60000]
    P["users"][e.user or UNKNOWN] += 1
    P["dbs"][e.db or UNKNOWN] += 1
    if len(P["seq"]) < 5000:
        P["seq"].append(v["id"])
    mk = e.ts.replace(second=0)
    if len(A["slow_min"][mk]) < 50:
        A["slow_min"][mk].add(fp)
    A["hourly"]["plan"][e.ts.replace(minute=0, second=0)] += 1
# --------------------------------------------------------------------------- #
# Sorgu planı analizi (auto_explain): plan ayrıştırma, teşhis, plan değişimi
# --------------------------------------------------------------------------- #
RE_PLAN = re.compile(r"^duration: ([\d.]+) ms\s+plan:[ \t]*\n?(.*)$", re.S)
RE_NODE = re.compile(
    r"^(?P<ind>\s*)(?:->\s+)?(?P<type>[A-Z][A-Za-z ]*?)"
    r"(?: using (?P<idx>\S+))?(?: on (?P<rel>\S+)(?: (?P<alias>[^\s(]+))?)?"
    r"\s+\(cost=[\d.]+\.\.(?P<cost>[\d.]+) rows=(?P<est>\d+) width=\d+\)"
    r"(?:\s+\((?:actual (?:time=[\d.]+\.\.(?P<t>[\d.]+) )?rows=(?P<act>\d+) loops=(?P<loops>\d+)|(?P<never>never executed))\))?")
RE_DETAIL = re.compile(r"^\s*([A-Z][A-Za-z ]+?):\s*(.*)$")
RE_COLOP = re.compile(r"(?<![\w.$])\(*([a-z_][a-z0-9_]*)\)?(?:::[a-z ]+?(?:\[\])?)?\s*(= ANY|=|<>|<=|>=|<|>|~~\*?|IS NOT NULL|IS NULL)", re.I)
RE_FUNCCOL = re.compile(r"\b(lower|upper|date|date_trunc|coalesce|substr|substring|btrim|trim)\(\(?(?:'[^']*'::\w+, )?\(?([a-z_]\w*)\)?(?:::[a-z ]+)?\)\s*(?:::[a-z ]+)?\)?\s*=", re.I)
SQL_WORDS = {"and", "or", "not", "null", "true", "false", "any", "all", "text", "integer", "bigint", "numeric",
             "timestamp", "date", "varchar", "character", "varying", "boolean", "subplan", "hashed", "case", "when"}
JOIN_TYPES = ("Nested Loop", "Hash Join", "Merge Join")


def _int(rx, s, default=0):
    m = re.search(rx, s)
    return int(m.group(1)) if m else default


def parse_plan(text):
    """auto_explain çıktısı (text veya JSON) -> (sorgu metni, [düğüm])"""
    text = text.strip()
    if text.startswith("{") or text.startswith("["):
        try:
            j = json.loads(text)
        except ValueError:
            return "", []
        if isinstance(j, list):
            j = j[0] if j else {}
        nodes = []

        def walk(p, lvl):
            det = []
            for k in ("Filter", "Index Cond", "Hash Cond", "Join Filter", "Recheck Cond", "Merge Cond"):
                if p.get(k):
                    det.append("%s: %s" % (k, p[k]))
            for k in ("Rows Removed by Filter", "Rows Removed by Join Filter", "Heap Fetches", "Workers Planned",
                      "Workers Launched", "Hash Batches", "Lossy Heap Blocks"):
                if p.get(k) is not None:
                    det.append("%s: %s" % (k, p[k]))
            if p.get("Sort Space Type") == "Disk":
                det.append("Sort Method: %s  Disk: %skB" % (p.get("Sort Method", ""), p.get("Sort Space Used", 0)))
            if p.get("Shared Read Blocks") is not None:
                det.append("Buffers: shared hit=%s read=%s" % (p.get("Shared Hit Blocks", 0), p.get("Shared Read Blocks", 0)))
            idx, rel = p.get("Index Name"), p.get("Relation Name")
            nodes.append(_node(lvl, p.get("Node Type", "?"), idx, rel, p.get("Alias"), p.get("Plan Rows", 0),
                               p.get("Actual Rows"), p.get("Actual Loops"), p.get("Actual Total Time"), det))
            for c in p.get("Plans", []) or []:
                walk(c, lvl + 1)
        if j.get("Plan"):
            walk(j["Plan"], 0)
        return j.get("Query Text", ""), [_derive(n) for n in nodes]

    query, nodes, stack = [], [], []
    for line in text.split("\n"):
        m = RE_NODE.match(line)
        if m:
            ind = len(m.group("ind"))
            while stack and stack[-1] >= ind:
                stack.pop()
            lvl = len(stack)
            stack.append(ind)
            typ, idx, rel, alias = m.group("type").strip(), m.group("idx"), m.group("rel"), m.group("alias")
            if typ.startswith("Bitmap Index Scan") and not idx:
                idx, rel = rel, None
            act = None if m.group("act") is None else int(m.group("act"))
            loops = None if m.group("loops") is None else int(m.group("loops"))
            t = None if m.group("t") is None else float(m.group("t"))
            nodes.append(_node(lvl, typ, idx, rel, alias, int(m.group("est")), act, loops, t, []))
            continue
        if not nodes:
            q = line.strip()
            if q.startswith("Query Text:"):
                q = q[len("Query Text:"):].strip()
            if q:
                query.append(q)
            continue
        dm = RE_DETAIL.match(line)
        if dm and not line.lstrip().startswith(("Planning", "Execution", "JIT", "Settings", "Trigger", "Query Identifier")):
            nodes[-1]["det"].append(line.strip())
    return " ".join(query), [_derive(n) for n in nodes]


def _node(lvl, typ, idx, rel, alias, est, act, loops, t, det):
    return {"lvl": lvl, "type": typ, "idx": idx, "rel": rel, "alias": alias, "est": est or 0,
            "act": act, "loops": loops, "t": t, "det": det}


def _derive(n):
    """Detay satırlarından (Filter, Rows Removed, Disk...) türetilen alanlar; ayrıştırma bitince çağrılır."""
    det = n["det"]
    d = "\n".join(det)
    n["filter"] = next((x.split(":", 1)[1].strip() for x in det if x.startswith(("Filter:", "Join Filter:"))), "")
    n["cond"] = next((x.split(":", 1)[1].strip() for x in det if x.startswith(("Index Cond:", "Hash Cond:", "Merge Cond:", "Recheck Cond:"))), "")
    n["removed"] = _int(r"Rows Removed by (?:Join )?Filter: (\d+)", d)
    n["disk_kb"] = _int(r"Disk: (\d+)kB", d)
    n["batches"] = _int(r"Batches: (\d+)", d, 1)
    n["heap_fetch"] = _int(r"Heap Fetches: (\d+)", d)
    n["w_plan"] = _int(r"Workers Planned: (\d+)", d)
    n["w_launch"] = _int(r"Workers Launched: (\d+)", d, n["w_plan"])
    n["lossy"] = _int(r"lossy=(\d+)", d) or _int(r"Lossy Heap Blocks: (\d+)", d)
    n["read"] = _int(r"shared (?:hit=\d+ )?read=(\d+)", d)
    return n


def node_label(n):
    s = n["type"]
    if n["idx"]:
        s += " using " + n["idx"]
    if n["rel"]:
        s += " on " + n["rel"]
    return s


def plan_signature(nodes):
    """Plan şekli: düğüm tipi, tablo ve index sırası (sayılar hariç). Aynı imza = aynı plan."""
    return "|".join("%d:%s:%s:%s" % (n["lvl"], n["type"], n["rel"] or "", n["idx"] or "") for n in nodes)


def plan_shape(nodes, limit=6):
    """Okunur özet: join tipleri ve tablo erişim yöntemleri."""
    parts = []
    for n in nodes:
        if n["type"] in JOIN_TYPES or n["rel"] or n["idx"]:
            if n["rel"] or n["idx"]:
                parts.append("%s%s" % (n["type"].replace(" Scan", ""), " (%s)" % (n["idx"] or n["rel"])))
            else:
                parts.append(n["type"])
    more = len(parts) - limit
    return " → ".join(parts[:limit]) + (" … +%d" % more if more > 0 else "")


def plan_text(nodes):
    """Teşhis kartında gösterilecek okunur plan ağacı."""
    out = []
    for n in nodes:
        act = ""
        if n["act"] is not None:
            act = "  (gerçek satır=%s, döngü=%s%s)" % ("{:,}".format(n["act"]), n["loops"],
                                                     (", %s" % fmt_ms(n["t"] * (n["loops"] or 1))) if n["t"] else "")
        out.append("%s%s%s  (tahmin=%s)%s" % ("   " * n["lvl"], "-> " if n["lvl"] else "", node_label(n),
                                              "{:,}".format(n["est"]), act))
        for d in n["det"]:
            if d.startswith(("Filter", "Index Cond", "Hash Cond", "Join Filter", "Rows Removed", "Sort Method", "Heap Fetches",
                             "Workers", "Buffers", "Recheck", "Merge Cond")):
                out.append("%s     %s" % ("   " * n["lvl"], d))
    return "\n".join(out)


def filter_columns(expr, alias=None):
    """Filter/koşul ifadesinden index sütunları: önce eşitlik, sonra aralık sütunu (B-tree kuralı)."""
    if alias and re.search(r"\b%s\." % re.escape(alias), expr):
        expr = re.sub(r"\b(?!%s\.)\w+\.\w+" % re.escape(alias), "?", expr)
        expr = expr.replace(alias + ".", "")
    eq, rng, like, nulls, funcs = [], [], [], [], []
    for fm in RE_FUNCCOL.finditer(expr):
        funcs.append("%s(%s)" % (fm.group(1).lower(), fm.group(2)))
    for m in RE_COLOP.finditer(expr):
        col, op = m.group(1).lower(), m.group(2).upper()
        if col in SQL_WORDS or col.isdigit():
            continue
        tail = expr[m.end():m.end() + 3]
        if op.startswith("~~"):
            like.append((col, tail.lstrip().startswith("'%")))
        elif op in ("=", "= ANY"):
            eq.append(col)
        elif op.startswith("IS"):
            nulls.append(col)
        elif op != "<>":
            rng.append(col)
    uniq = lambda xs: [x for i, x in enumerate(xs) if x not in xs[:i]]
    return {"eq": uniq(eq), "rng": uniq(rng), "like": like, "nulls": uniq(nulls), "funcs": uniq(funcs)}


def index_sql(rel, cols, kind=""):
    name = ("ix_%s_%s" % (rel.split(".")[-1], "_".join(re.sub(r"\W+", "_", c).strip("_") for c in cols)))[:63]
    using = " USING gin" if kind == "trgm" else ""
    body = ", ".join(("%s gin_trgm_ops" % c) if kind == "trgm" else c for c in cols)
    return "CREATE INDEX CONCURRENTLY %s ON %s%s (%s);" % (name, rel, using, body)


def _strip_parens(s):
    """'((a = 1))' -> 'a = 1' ; '(a) AND (b)' olduğu gibi kalır."""
    s = s.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            if depth == 0 and i < len(s) - 1:
                return s
        s = s[1:-1].strip()
    return s


def split_top(expr, word):
    """Üst seviyede (parantez ve tırnak dışında) AND/OR ile böler."""
    s = _strip_parens(expr)
    parts, depth, quoted, start, i = [], 0, False, 0, 0
    W = " %s " % word
    while i < len(s):
        ch = s[i]
        if ch == "'":
            quoted = not quoted
        elif not quoted:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif depth == 0 and s[i:i + len(W)].upper() == W:
                parts.append(s[start:i])
                i += len(W)
                start = i
                continue
        i += 1
    parts.append(s[start:])
    return [_strip_parens(p) for p in parts if p.strip()]


def _unalias(expr, alias):
    return re.sub(r"\b%s\." % re.escape(alias), "", expr) if alias else expr


def subtree_rels(nodes, i):
    """i. düğümün altındaki tablolar (join düğümünde tahmin hatasının kaynağını göstermek için)."""
    lvl, out = nodes[i]["lvl"], []
    for m in nodes[i + 1:]:
        if m["lvl"] <= lvl:
            break
        if m["rel"] and m["rel"] not in out:
            out.append(m["rel"])
    return out


def ratio_text(ret, total):
    if total <= 0:
        return ""
    if not ret:
        return "%s satır okundu, hiç satır dönmedi" % "{:,}".format(total)
    return "%s satır okundu, sadece %s satır döndü (her %s satırda 1)" % (
        "{:,}".format(total), "{:,}".format(ret), "{:,}".format(max(total // ret, 1)))


def index_advice(n):
    """Düğüm için index önerisi -> (açıklama, SQL) ya da None.
    Nadir koşullar (IS NULL, OR, boolean) kısmi index'e; eşitlik/aralık sütunları index anahtarına."""
    if not n["rel"]:
        return None
    expr = n["filter"]
    if n["type"].startswith("Seq") and n["cond"]:
        expr = (expr + " AND " + n["cond"]) if expr else n["cond"]
    if not expr.strip():
        return None
    pred, rest = [], []
    for p in split_top(expr, "AND"):
        rare = len(split_top(p, "OR")) > 1 or re.search(r"\bIS (?:NOT )?NULL\b|=\s*(?:true|false)\b", p, re.I)
        (pred if rare and "$" not in p and not re.search(r"\b(?!%s\.)[a-z_]\w*\.[a-z_]\w*" % re.escape(n["alias"] or "~"), p)
         else rest).append(p)
    c = filter_columns(" AND ".join(rest), n["alias"]) if rest else filter_columns("", None)
    rel, short = n["rel"], n["rel"].split(".")[-1]
    if c["funcs"] and not pred:
        return ("Fonksiyonlu koşul düz index'i kullanamaz; ifade (expression) index gerekir.",
                "CREATE INDEX CONCURRENTLY ix_%s_expr ON %s (%s);" % (short, rel, c["funcs"][0]))
    lead_like = [col for col, lead in c["like"] if lead]
    if lead_like and not c["eq"] and not pred:
        return ("'%...' ile başlayan LIKE B-tree index kullanamaz; pg_trgm GIN index gerekir (CREATE EXTENSION pg_trgm).",
                index_sql(rel, lead_like[:1], "trgm"))
    cols = c["eq"][:3] + c["rng"][:1] + [col for col, lead in c["like"] if not lead][:1]
    if pred:
        where = " AND ".join(("(%s)" % _unalias(p, n["alias"])) if len(split_top(p, "OR")) > 1 else _unalias(p, n["alias"])
                             for p in pred)
        if not cols:
            pc = filter_columns(" AND ".join(pred), n["alias"])
            cols = (pc["nulls"] + pc["eq"] + pc["rng"])[:1]
        if not cols:
            return None
        name = ("ix_%s_%s_part" % (short, "_".join(re.sub(r"\W+", "_", x).strip("_") for x in cols)))[:63]
        return ("Koşul nadir satırları seçiyor (IS NULL / OR / boolean). Bu tip koşulu düz B-tree verimli kullanamaz; "
                "sadece bu satırları içeren küçük bir KISMİ (partial) index hem çok küçük hem çok hızlıdır. "
                "Dikkat: sorgunun WHERE'i bu koşulu aynen içermeli, yoksa planlayıcı index'i seçemez.",
                "CREATE INDEX CONCURRENTLY %s ON %s (%s)\n  WHERE %s;" % (name, rel, ", ".join(cols), where))
    if not cols:
        return None
    note = "Eşitlik sütunları önde, aralık sütunu sonda (B-tree kuralı)."
    if any(col for col, lead in c["like"] if not lead):
        note += " Önek LIKE için sütunu text_pattern_ops ile tanımlayın (veritabanı collation'ı C değilse)."
    return note, index_sql(rel, cols)


def misestimate(nodes, user):
    """Satır tahmini hatası teşhisi (en alttaki, tablo adlı düğüm tercih edilir) -> tuple ya da None."""
    mis = []
    for i, n in enumerate(nodes):
        if n["act"] is None or n["act"] + n["est"] < 1000:
            continue
        per = max(n["act"], 1)
        ratio = max(per, n["est"]) / float(max(min(per, n["est"]), 1))
        if ratio >= 10:
            mis.append((bool(n["rel"]), n["lvl"], ratio, i, per))
    if not mis:
        return None
    _, _, ratio, i, per = max(mis, key=lambda x: (x[0], x[1], x[2]))
    n = nodes[i]
    rels = [n["rel"]] if n["rel"] else subtree_rels(nodes, i)
    rels = rels or ["<tablo>"]
    over = n["est"] > per
    cols = filter_columns(n["filter"] + " " + n["cond"], n["alias"])
    cl = (cols["eq"] + cols["rng"] + cols["nulls"])[:3]
    lines = ["ANALYZE %s;" % ", ".join(rels),
             "SELECT relname, n_live_tup, n_mod_since_analyze, last_analyze, last_autoanalyze",
             "  FROM pg_stat_user_tables WHERE relname IN (%s);" % ", ".join("'%s'" % r.split(".")[-1] for r in rels)]
    why = ("%s: planlayıcı %s satır bekledi, gerçekte %s (%d kat %s)%s." % (
        node_label(n), "{:,}".format(n["est"]), "{:,}".format(per), ratio, "fazla tahmin" if over else "az tahmin",
        "; filtre: %s" % n["filter"][:160] if n["filter"] else ""))
    if n["type"] in JOIN_TYPES and re.search(r"\bIS NULL\b", n["filter"]):
        why += (" Join SONRASI 'IS NULL' filtresi: büyük olasılıkla LEFT JOIN ... WHERE b.x IS NULL kalıbı. "
                "Planlayıcı bu filtrenin seçiciliğini bilemez; tahmini 1 satıra düşürüp yanlış join sırası seçer.")
        nm = re.search(r"\b(\w+)\.(\w+) IS NULL", n["filter"])
        al, col = (nm.group(1), nm.group(2)) if nm else ("b", "kolon")
        tb = next((m["rel"] for m in nodes[i + 1:] if m["alias"] == al and m["rel"]), None) or "<tablo>"
        lines += ["",
                  "-- Kalıcı çözüm: 'eşleşmesi olmayan satırlar' isteniyorsa NOT EXISTS ile yazın. PG bunu Hash Anti Join'e",
                  "-- çevirir, satır sayısını doğru tahmin eder ve doğru join sırasını seçer:",
                  "--   ... LEFT JOIN %s %s ON %s.<fk> = a.id  WHERE %s.%s IS NULL" % (tb, al, al, al, col),
                  "--   =>",
                  "--   ... WHERE NOT EXISTS (SELECT 1 FROM %s %s WHERE %s.<fk> = a.id)" % (tb, al, al),
                  "-- Anlam kontrolü: %s.%s NOT NULL bir sütunsa (genelde öyledir) iki yazım birebir aynı sonucu verir." % (al, col),
                  "-- Sütun NULL olabiliyorsa, LEFT JOIN eşleşen ama %s'u boş satırları da döndürür; o durumda" % col,
                  "--   NOT EXISTS (SELECT 1 FROM %s %s WHERE %s.<fk> = a.id AND %s.%s IS NOT NULL)  kullanın." % (tb, al, al, al, col)]
    elif n["est"] <= 1 and not n["rel"]:
        why += " 1 satır tahmini 'en az 1' alt sınırıdır: planlayıcı gerçek sayıyı hiç bilmiyor demektir."
    elif n["rel"] and len(cl) >= 2:
        lines += ["", "-- Sütunlar birbirine bağımlı (örn. enlem/boylam birlikte boş, il-ilçe): planlayıcı her koşulu ayrı",
                  "-- tahmin edip çarpar ve yanılır. Genişletilmiş istatistik (mcv OR koşullarını da kapsar, PG12+):",
                  "CREATE STATISTICS st_%s_%s (dependencies, ndistinct, mcv) ON %s FROM %s;" % (
                      n["rel"].split(".")[-1], "_".join(cl), ", ".join(cl), n["rel"]),
                  "ANALYZE %s;" % n["rel"]]
    elif n["rel"] and cl:
        lines += ["", "-- Dağılımı çarpık sütun için daha ayrıntılı istatistik (varsayılan hedef 100):",
                  "ALTER TABLE %s ALTER COLUMN %s SET STATISTICS 1000;" % (n["rel"], cl[0]), "ANALYZE %s;" % n["rel"]]
    if over and n["rel"]:
        why += " Fazla tahmin, planlayıcıyı index yerine Seq Scan / Hash seçmeye iter."
    elif not over:
        why += " Az tahmin edilince Nested Loop seçilir ve iç taraf satır başına tekrar taranır."
    return ("UYARI", "Satır tahmini hatalı", why, "\n".join(lines))


def diagnose_plan(nodes, query, user, ms):
    """Uzman gözüyle plan teşhisi -> [(seviye, etiket, açıklama, SQL/aksiyon)]"""
    out = []
    for i, n in enumerate(nodes):
        loops = n["loops"] or 1
        act_total = (n["act"] or 0) * loops
        parent = next((p for p in reversed(nodes[:i]) if p["lvl"] < n["lvl"]), None)
        in_nl = parent is not None and parent["type"].startswith("Nested Loop")
        if n["type"].endswith("Seq Scan") and n["rel"]:
            if in_nl and loops >= 100:
                adv = index_advice(n)
                out.append(("KRİTİK", "Nested Loop içinde tekrarlanan Seq Scan",
                            "%s tablosu %s kez baştan sona taranıyor (her dış satır için bir kez). Join sütununda index yok "
                            "veya planlayıcı dış tarafın satır sayısını çok düşük tahmin etti." % (n["rel"], "{:,}".format(loops)),
                            (adv[1] + "\n-- " + adv[0]) if adv else "Join koşulundaki iç tablo sütununa index ekleyin."))
            elif n["removed"] >= 10000 and act_total <= max((act_total + n["removed"]) * 0.05, 1):
                adv = index_advice(n)
                out.append(("UYARI", "Seçici filtreye rağmen Seq Scan",
                            "%s: tablonun tamamı tarandı; %s. Bu kadar seçici bir koşulda index ile birkaç sayfa okumak yeterliydi."
                            "%s" % (n["rel"], ratio_text(act_total, act_total + n["removed"]),
                                    " Filtre: %s" % n["filter"][:200] if n["filter"] else ""),
                            (adv[1] + "\n-- " + adv[0]) if adv else "Filter sütunlarına index ekleyin."))
        if n["type"].startswith(("Index Scan", "Index Only Scan", "Bitmap Heap Scan")) and n["removed"] >= 10000 \
                and act_total <= n["removed"] * 0.1:
            adv = index_advice(n)
            out.append(("UYARI", "Index seçici değil",
                        "%s: index'ten gelen satırların %s'i sonradan Filter ile elendi; index koşulu yetersiz." % (
                            n["idx"] or n["rel"], "{:,}".format(n["removed"])),
                        ("Filter sütununu index'e ekleyin (bileşik index):\n" + adv[1]) if adv else
                        "Filter sütunlarını içeren bileşik index değerlendirin."))
        if n["disk_kb"]:
            mb = 64
            while mb * 1024 < n["disk_kb"] * 2 and mb < 512:
                mb *= 2
            out.append(("ÖNERİ", "Sort diske taştı",
                        "%s sıralama için %s diske yazıldı (work_mem yetmedi)." % (n["type"], fmt_size(n["disk_kb"] * 1024)),
                        "ALTER ROLE \"%s\" SET work_mem = '%dMB';  -- sadece bu rol için\n"
                        "-- Dikkat: work_mem sorgudaki HER sort/hash düğümü için ayrı ayrılır; eşzamanlı oturum sayısıyla çarpıp RAM'e bakın.\n"
                        "-- Taşma çok büyükse asıl çözüm: ORDER BY sütunlarına index (sıralama tamamen kalkar) veya LIMIT." % (user or "<rol>", mb)))
        if n["batches"] > 1 and n["type"] == "Hash":
            out.append(("ÖNERİ", "Hash join diske bölündü",
                        "Hash tablosu belleğe sığmadı, %d parçaya (batch) bölündü." % n["batches"],
                        "ALTER ROLE \"%s\" SET work_mem = '256MB';  -- veya hash_mem_multiplier = 2..4 (PG13+)" % (user or "<rol>")))
        if n["w_plan"] and n["w_launch"] < n["w_plan"]:
            out.append(("ÖNERİ", "Paralel worker alınamadı",
                        "%d worker planlandı, %d başlatılabildi: havuz dolu." % (n["w_plan"], n["w_launch"]),
                        "SHOW max_parallel_workers; SHOW max_worker_processes;\n"
                        "Eşzamanlı paralel sorgular havuzu tüketiyor; CPU çekirdek sayısına göre max_parallel_workers artırılabilir."))
        if n["type"].startswith("Index Only Scan") and n["heap_fetch"] >= 10000 and n["heap_fetch"] >= act_total * 0.2:
            out.append(("ÖNERİ", "Index Only Scan heap'e gidiyor",
                        "%s: %s heap erişimi; visibility map güncel değil, index-only avantajı kayboluyor." % (
                            n["rel"] or n["idx"], "{:,}".format(n["heap_fetch"])),
                        "VACUUM (VERBOSE) %s;\n-- Kalıcı: ALTER TABLE %s SET (autovacuum_vacuum_scale_factor = 0.02);" % (
                            n["rel"] or "<tablo>", n["rel"] or "<tablo>")))
        if n["lossy"]:
            out.append(("ÖNERİ", "Bitmap lossy oldu",
                        "%s blok lossy: work_mem yetmediği için satır yerine sayfa takibi, her satır yeniden kontrol ediliyor." % "{:,}".format(n["lossy"]),
                        "ALTER ROLE \"%s\" SET work_mem = '128MB';" % (user or "<rol>")))
    m = misestimate(nodes, user)
    if m:
        out.append(m)
    if nodes and nodes[0]["read"] >= 100000:
        out.append(("ÖNERİ", "Disk okuması ağır (I/O)",
                    "Sorgu %s blok (~%s) diskten/page cache'ten okudu." % ("{:,}".format(nodes[0]["read"]),
                                                                          fmt_size(nodes[0]["read"] * 8192)),
                    "Linux: iostat -x 1 (await, %util), sar -d ile o saatteki disk gecikmesine bakın.\n"
                    "SSD/NVMe'de: random_page_cost = 1.1, effective_io_concurrency = 200 (planlayıcı index'i daha doğru fiyatlar).\n"
                    "Önce yukarıdaki index/filtre önerileriyle okunan blok sayısını azaltmak asıl çözümdür."))
    return out


def plan_diff(a_nodes, b_nodes):
    """İki plan arasındaki önemli farklar (iyi -> kötü)."""
    def access(nodes):
        m = collections.defaultdict(set)
        for n in nodes:
            if n["rel"]:
                m[n["rel"]].add(n["type"] + (" (%s)" % n["idx"] if n["idx"] else ""))
            elif n["idx"]:
                m["index:" + n["idx"]].add(n["type"])
        return m
    out = []
    A_, B_ = access(a_nodes), access(b_nodes)
    for rel in sorted(set(A_) | set(B_)):
        if A_.get(rel) != B_.get(rel):
            out.append("%s: %s → %s" % (rel, ", ".join(sorted(A_.get(rel, {"-"}))), ", ".join(sorted(B_.get(rel, {"-"})))))
    ja = [n["type"] for n in a_nodes if n["type"] in JOIN_TYPES]
    jb = [n["type"] for n in b_nodes if n["type"] in JOIN_TYPES]
    if ja != jb:
        out.append("Join yöntemi: %s → %s" % (", ".join(ja) or "-", ", ".join(jb) or "-"))
    ia = set(n["idx"] for n in a_nodes if n["idx"])
    ib = set(n["idx"] for n in b_nodes if n["idx"])
    return out, sorted(ia - ib)


def plan_changes(A):
    """Aynı sorgu için birden fazla plan -> değişim/gerileme kayıtları (en kötüsü önce)."""
    out = []
    for fp, P in A["plans"].items():
        if len(P["variants"]) < 2:
            continue
        vs = sorted(P["variants"].items(), key=lambda kv: kv[1]["first"])
        avg = lambda v: v["total"] / v["n"]
        best = min(vs, key=lambda kv: avg(kv[1]))
        latest = max(vs, key=lambda kv: kv[1]["last"])
        ratio = avg(latest[1]) / max(avg(best[1]), 0.001)
        regressed = latest[0] != best[0] and ratio >= 2 and avg(latest[1]) - avg(best[1]) >= 200
        switches = sum(1 for a, b in zip(P["seq"], P["seq"][1:]) if a != b)
        out.append({"fp": fp, "P": P, "variants": vs, "best": best, "latest": latest, "ratio": ratio,
                    "regressed": regressed, "switches": switches})
    return sorted(out, key=lambda c: (not c["regressed"], -c["ratio"]))


def revert_steps(c):
    """Plan gerilemesi için adım adım geri dönüş planı (standart PG + pg_stat_statements)."""
    best, bad = c["best"][1], c["latest"][1]
    diffs, lost_idx = plan_diff(best["nodes"], bad["nodes"])
    rels = sorted(set(n["rel"] for n in best["nodes"] + bad["nodes"] if n["rel"]))
    q = c["P"]["query"] or c["fp"]
    like = re.sub(r"\s+", " ", c["fp"])[:50].replace("'", "''")
    steps = ["-- 1) Doğrula: sorgunun bugünkü ortalaması (pg_stat_statements)",
             "SELECT queryid, calls, round(mean_exec_time::numeric, 1) AS ort_ms, round(stddev_exec_time::numeric, 1) AS sapma_ms, rows",
             "  FROM pg_stat_statements WHERE query ILIKE '%s%%' ORDER BY total_exec_time DESC LIMIT 5;" % like,
             "",
             "-- 2) İstatistik güncel mi? (en sık sebep: toplu yükleme/silme sonrası eskimiş istatistik)",
             "SELECT relname, n_live_tup, n_mod_since_analyze, last_analyze, last_autoanalyze",
             "  FROM pg_stat_user_tables WHERE relname IN (%s);" % ", ".join("'%s'" % r.split(".")[-1] for r in rels[:8]),
             "ANALYZE %s;" % ", ".join(rels[:8]) if rels else "ANALYZE;",
             ""]
    if lost_idx:
        steps += ["-- 3) İyi plan şu index'leri kullanıyordu, kötü plan kullanmıyor: %s" % ", ".join(lost_idx),
                  "SELECT indexrelid::regclass, indisvalid, indisready, pg_size_pretty(pg_relation_size(indexrelid))",
                  "  FROM pg_index WHERE indexrelid::regclass::text IN (%s);" % ", ".join("'%s'" % i for i in lost_idx),
                  "-- indisvalid = false ise (yarım kalmış CONCURRENTLY): REINDEX INDEX CONCURRENTLY <index>;",
                  "-- Index silinmişse iyi plandaki tanımla yeniden oluşturun.", ""]
    est_bad = [d for d in diagnose_plan(bad["nodes"], q, None, 0) if d[1] == "Satır tahmini hatalı"]
    if est_bad:
        steps += ["-- 4) Kötü planda satır tahmini hatalı: " + est_bad[0][2], est_bad[0][3], ""]
    if "$1" in (bad["sample"] or "") or "$1" in q:
        steps += ["-- 5) Sorgu parametreli (prepared statement). 5 çalıştırmadan sonra PG 'generic plan'a geçebilir;",
                  "--    generic plan parametre değerini bilmediği için çarpık veride kötü plan seçer.",
                  "ALTER ROLE \"%s\" SET plan_cache_mode = force_custom_plan;  -- sadece bu uygulama rolü için" %
                  (role_of(bad["users"]) or "<rol>"), ""]
    if any("Seq Scan" in d.split("→")[-1] for d in diffs):
        steps += ["-- 6) Index'ten Seq Scan'e dönülmüş. Disk SSD/NVMe ise planlayıcı rastgele okumayı pahalı sanıyor olabilir:",
                  "SHOW random_page_cost;  -- 4 ise SSD için 1.1 önerilir",
                  "ALTER DATABASE <db> SET random_page_cost = 1.1;  -- önce test ortamında EXPLAIN ile doğrulayın", ""]
    steps += ["-- 7) Doğrulama: logdaki örnek sorguyu (gerçek parametrelerle) çalıştırın, iyi plana döndüğünü görün",
              "EXPLAIN (ANALYZE, BUFFERS) " + (bad["sample"] or q)[:1500] + ";",
              "-- Düzelince ölçümü sıfırlayıp izleyin (PG14+): SELECT pg_stat_statements_reset(0, 0, <queryid>);",
              "",
              "-- Son çare (geçici!): sadece bu sorgunun transaction'ında kötü düğümü kapatın, globalde ASLA:",
              "--   BEGIN; SET LOCAL enable_nestloop = off; <sorgu>; COMMIT;   (veya enable_seqscan = off)"]
    return diffs, "\n".join(steps)


def sudden_slow(A):
    """Plan logu olmasa da: logun başında hızlı/hiç görünmeyen, sonra yavaşlayan sorgular (süre sıçraması)."""
    out = []
    if not A["first"]:
        return out
    span = (A["last"] - A["first"]).total_seconds() or 1
    for fp, s in A["slow"].items():
        smp = s.get("smp") or []
        if len(smp) < 6:
            continue
        half = len(smp) // 2
        early = sorted(ms for _, ms in smp[:half])
        late = sorted(ms for _, ms in smp[half:])
        e_med, l_med = early[len(early) // 2], late[len(late) // 2]
        if l_med >= 3 * e_med and l_med - e_med >= 500:
            jump = next(ts for ts, ms in smp[half:] if ms >= 2 * e_med) if any(ms >= 2 * e_med for _, ms in smp[half:]) else smp[half][0]
            out.append((fp, e_med, l_med, jump, s))
        elif (smp[0][0] - A["first"]).total_seconds() / span >= 0.3 and len(smp) >= 10:
            out.append((fp, None, late[len(late) // 2], smp[0][0], s))
    return sorted(out, key=lambda x: -(x[2] - (x[1] or 0)) * x[4]["n"])


def keep_sample(lst, item, cap=600):
    """Bellek sınırlı örnekleme: liste dolunca her iki örnekten birini atar (zaman dağılımı korunur)."""
    lst.append(item)
    if len(lst) > cap:
        del lst[::2]


def slow_storms(A):
    """Aynı dakikada çok sayıda FARKLI sorgunun yavaşladığı anlar: sorgu değil sistem kaynaklı (I/O, checkpoint, kilit, CPU)."""
    out = []
    for minute, fps in sorted(A["slow_min"].items()):
        if len(fps) >= 8:
            ck = [t for t in A["ckpt_ts"] if abs((t - minute).total_seconds()) <= 300]
            locks = A["lock_min"].get(minute, 0)
            out.append((minute, len(fps), bool(ck), locks))
    return out


def svg_heatmap(rows, keys, data, color="#ef4444"):
    """rows: satır etiketleri, keys: zaman kovaları, data: {(satır, kova): değer}"""
    if not rows or not keys or not data:
        return "<p class='mut'>Veri yok.</p>"
    vmax = float(max(data.values()) or 1)
    L, T, cw, ch = 170.0, 8.0, max(4.0, min(28.0, 820.0 / len(keys))), 22.0
    W, H = L + cw * len(keys) + 10, T + ch * len(rows) + 30
    parts = []
    for r, row in enumerate(rows):
        y = T + r * ch
        parts.append("<text x='%.1f' y='%.1f' class='ax' text-anchor='end'>%s</text>" % (L - 8, y + 15, esc(row[:24])))
        for c, k in enumerate(keys):
            v = data.get((row, k), 0)
            op = 0.07 if not v else 0.25 + 0.75 * (v / vmax) ** 0.5
            parts.append("<rect x='%.1f' y='%.1f' width='%.1f' height='%.1f' rx='3' fill='%s' fill-opacity='%.2f'>"
                         "<title>%s · %s: %d hata</title></rect>" % (L + c * cw + 1, y + 1, cw - 2, ch - 2,
                                                                     color if v else "#94a3b8", op, esc(row), esc(k), v))
    step = max(1, len(keys) // 8)
    for c in range(0, len(keys), step):
        lab = keys[c][5:] if len(keys[c]) > 10 else keys[c]
        parts.append("<text x='%.1f' y='%.1f' class='ax' text-anchor='middle'>%s</text>" % (L + c * cw + cw / 2, H - 8, esc(lab)))
    return "<svg viewBox='0 0 %d %d' class='chart' role='img'>%s</svg>" % (W, H, "".join(parts))


def percentile(values, p):
    if not values:
        return 0
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p * (len(v) - 1))))]


def error_spikes(A, daily):
    """Hata sayısı medyanın 3 katını (en az 10) aşan saat/gün kovaları."""
    tot = collections.Counter()
    for lvl in ("ERROR", "FATAL", "PANIC"):
        for ts, v in A["hourly"][lvl].items():
            tot[bucket_key(ts, daily)] += v
    if not A["first"]:
        return {}
    keys = bucket_range(A["first"], A["last"], daily)
    vals = sorted(tot.get(k, 0) for k in keys)
    med = vals[len(vals) // 2] if vals else 0
    limit = max(10, 3 * med)
    return {k: tot[k] for k in keys if tot.get(k, 0) > limit}


def brute_force(A):
    """Aynı kaynaktan 5 dakika içinde 20+ başarısız giriş -> {host: (en yoğun pencere, adet, kullanıcılar)}"""
    by_host = collections.defaultdict(list)
    for ts, host, user in A["authfail_ev"]:
        by_host[host].append((ts, user))
    out = {}
    win = datetime.timedelta(minutes=5)
    for host, evs in by_host.items():
        evs.sort()
        j, best = 0, (0, None)
        for i in range(len(evs)):
            while evs[i][0] - evs[j][0] > win:
                j += 1
            if i - j + 1 > best[0]:
                best = (i - j + 1, evs[j][0])
        if best[0] >= 20:
            out[host] = (best[1], best[0], sorted(set(u for _, u in evs))[:10], len(evs))
    return out


def suggest_work_mem(sizes):
    """Temp dosyaların %90'ını bellekte tutacak, 2'nin kuvveti MB değer (64MB-2GB)."""
    p90 = percentile(sizes, 0.9)
    mb = 64
    while mb * 1024 * 1024 < p90 and mb < 2048:
        mb *= 2
    return p90, mb


# --------------------------------------------------------------------------- #
# Öneri motoru: bulguları önceliklendirilmiş aksiyonlara çevirir
# --------------------------------------------------------------------------- #
def recommend(A, daily):
    R = []

    def add(sev, title, evidence, action, links=None):
        R.append((sev, title, evidence, action, links or []))

    pp = parse_problem(A)
    if pp:
        add("UYARI", "Kullanıcı ve veritabanı adı logdan okunamadı",
            pp + ". Bu yüzden rapor kullanıcı/rol bazında öneri veremiyor ('(bilinmiyor)' görünür).",
            "Sunucudaki log_line_prefix değerini alıp rapora verin:\n"
            "  psql -Atc 'show log_line_prefix'\n"
            "  python3 pg_log_report.py --prefix \"<çıkan değer>\" postgresql-*.log -o rapor.html\n"
            "Örnek: --prefix '%m [%p] user=%u,db=%d,app=%a,client=%h '\n"
            "Prefix'te %u ve %d yoksa ekleyin (reload yeter): ALTER SYSTEM SET log_line_prefix = '%m [%p] %q%u@%d '; SELECT pg_reload_conf();")

    labels = collections.Counter(ev[1] for ev in A["events"])
    for label, n in labels.items():
        if "SIGKILL" in label:
            add("KRİTİK", "OOM killer PostgreSQL süreçlerini öldürdü",
                "%d kez SIGKILL; ardından tüm bağlantılar koptu ve crash recovery yapıldı." % n,
                "1) dmesg / journalctl -k | grep -i oom ile doğrulayın.\n"
                "2) shared_buffers + work_mem × max_connections toplamını RAM ile karşılaştırın (pg_config_advisor.py hesaplar).\n"
                "3) vm.overcommit_memory=2 ve uygun vm.overcommit_ratio değerlendirin.\n"
                "4) Postmaster korunmalı: systemd [Service] OOMScoreAdjust=-1000 (backend'ler öldürülür ama tüm cluster yeniden başlamaz).\n"
                "5) Swap'sız sunucuda vm.swappiness=1 ile küçük bir swap, ani ani OOM yerine yavaşlama sağlar.")
        elif "Disk dolu" in label:
            add("KRİTİK", "Disk doldu", "%d 'No space left on device' hatası." % n,
                "df -h ile veri, WAL (pg_wal) ve log dizinlerini kontrol edin. Pasif replication slot'lar ve\n"
                "temp dosyalar en sık sebeptir: SELECT slot_name, active FROM pg_replication_slots;")
        elif "wraparound" in label:
            add("KRİTİK", "Transaction ID wraparound uyarısı", "%d uyarı satırı." % n,
                "SELECT datname, age(datfrozenxid) FROM pg_database ORDER BY 2 DESC;\n"
                "En yaşlı veritabanında VACUUM (FREEZE) planlayın; uzun transaction'ları sonlandırın.")
        elif "WAL silinmiş" in label:
            add("KRİTİK", "Replika ihtiyaç duyduğu WAL'ı bulamıyor", "%d kez 'requested WAL segment has already been removed'." % n,
                "Replika yeniden kurulmalı (pg_basebackup). Tekrarlamaması için replication slot veya yeterli wal_keep_size kullanın.")
        elif "Bağlantı limiti" in label:
            add("UYARI", "max_connections doldu", "%d kez yeni bağlantı reddedildi." % n,
                "Uygulamalarda connection pool ayarlarını kontrol edin; PgBouncer (transaction mode) değerlendirin.")
        elif "Replika çakışması" in label:
            add("ÖNERİ", "Replikada sorgular iptal ediliyor", "%d sorgu 'conflict with recovery' ile iptal edildi." % n,
                "Replikada hot_standby_feedback = on veya max_standby_streaming_delay artırımı değerlendirin.")

    bf = brute_force(A)
    for host, (start, n, users, total) in sorted(bf.items(), key=lambda kv: -kv[1][1])[:5]:
        add("KRİTİK", "Kaba kuvvet (brute-force) girişimi şüphesi: %s" % host,
            "%s civarında 5 dakikada %d başarısız giriş (toplam %d); denenen kullanıcılar: %s." % (
                start.strftime("%m-%d %H:%M"), n, total, ", ".join(users)),
            "Kaynağı güvenlik ekibine bildirin; firewall / pg_hba.conf ile erişimi kısıtlayın.\n"
            "Not: kaynak host için log_connections = on gereklidir.")

    vac_blocked = sorted([(t, v) for t, v in A["vac"].items() if v["notrem_max"] >= 10000],
                         key=lambda kv: -kv[1]["notrem_max"])
    if vac_blocked:
        top = ", ".join("%s (%s)" % (t.split(".")[-1], "{:,}".format(v["notrem_max"])) for t, v in vac_blocked[:5])
        age = max(v["xid_age_max"] for _, v in vac_blocked)
        add("UYARI", "Uzun transaction vacuum'u engelliyor",
            "%d tabloda ölü satırlar silinemedi (dead but not yet removable): %s.%s" % (
                len(vac_blocked), top, (" Vacuum anındaki en büyük XID yaşı: {:,}.".format(age)) if age else ""),
            "En eski transaction'ları bulun:\n"
            "SELECT pid, usename, state, now() - xact_start AS sure, left(query, 80)\n"
            "  FROM pg_stat_activity WHERE xact_start IS NOT NULL ORDER BY xact_start LIMIT 10;\n"
            "Ayrıca pasif replication slot, hot_standby_feedback açık replika ve pg_prepared_xacts kontrol edin.\n"
            "Kalıcı çözüm: idle_in_transaction_session_timeout = '10min'.")
    wraps = [t for t, v in A["vac"].items() if v["wrap"]]
    if wraps:
        add("UYARI", "Wraparound önleyici (aggressive) vacuum çalıştı",
            "%d tabloda: %s" % (len(wraps), ", ".join(w.split(".")[-1] for w in wraps[:8])),
            "SELECT relname, age(relfrozenxid) FROM pg_class WHERE relkind='r' ORDER BY 2 DESC LIMIT 10;\n"
            "Büyük tablolar için yoğun olmayan saatlerde planlı VACUUM (FREEZE) çalıştırın.")
    skipped = [(t, v["skipped"]) for t, v in A["vac"].items() if v["skipped"]]
    if skipped:
        add("ÖNERİ", "Autovacuum kilit alamadığı için atlandı",
            "%d tablo, toplam %d kez: %s" % (len(skipped), sum(s for _, s in skipped),
                                             ", ".join(t.split(".")[-1] for t, _ in skipped[:6])),
            "Bu tablolarda uzun süren kilitler (DDL, LOCK TABLE, uzun transaction) var; kilit sahiplerini inceleyin.")

    ck_total = sum(A["ckpt_reason"].values())
    wal = A["ckpt_reason"].get("wal", 0)
    if A["ckpt_freq"] or (ck_total >= 5 and wal / float(ck_total) > 0.2):
        add("UYARI", "Checkpoint'ler WAL dolduğu için çok sık tetikleniyor",
            "Checkpoint'lerin %%%d'i 'wal' sebepli%s." % (
                100 * wal / max(ck_total, 1),
                (", %d kez 'checkpoints are occurring too frequently' uyarısı" % A["ckpt_freq"]) if A["ckpt_freq"] else ""),
            "max_wal_size değerini 2-4 katına çıkarın (ALTER SYSTEM SET max_wal_size = '16GB'; SELECT pg_reload_conf();).\n"
            "Hedef: checkpoint'lerin büyük çoğunluğu 'time' sebepli olmalı.")

    if A["deadlocks"]:
        add("UYARI", "Deadlock'lar oluşuyor", "%d deadlock." % len(A["deadlocks"]),
            "Rapordaki deadlock detaylarında çakışan sorguları inceleyin. Çözüm genelde satırları/tabloları\n"
            "tüm kod yollarında AYNI SIRADA güncellemek veya transaction'ları kısaltmaktır.")
    waits = sum(q["n"] for q in A["lockq"].values())
    if waits:
        top_fp, top_q = max(A["lockq"].items(), key=lambda kv: kv[1]["n"])
        share = 100.0 * top_q["n"] / waits
        tx_share = 100.0 * A["lock_kind"].get("transaction", 0) / max(sum(A["lock_kind"].values()), 1)
        rel_share = 100.0 * A["lock_kind"].get("relation", 0) / max(sum(A["lock_kind"].values()), 1)
        if share >= 30 and tx_share >= 60 and re.match(r"\s*(UPDATE|DELETE|SELECT .* FOR UPDATE)", top_fp, re.I):
            add("UYARI", "Sıcak satır (hot-row) çekişmesi",
                "Kilit beklemelerinin %%%d'i tek bir sorgu kalıbından ve %%%d'i satır kilidi (transaction) beklemesi: %s" % (
                    share, tx_share, top_fp[:160]),
                "Aynı satırı çok sayıda oturum güncelliyor (sayaç, stok, bakiye gibi). Seçenekler: güncellemeyi\n"
                "kuyruklamak/toplu yapmak, satırı bölmek (sharded counter), transaction'ı kısaltmak, SKIP LOCKED.")
        elif rel_share >= 30:
            add("UYARI", "Tablo seviyesinde kilit beklemeleri",
                "Kilit beklemelerinin %%%d'i tablo (relation) kilidi." % rel_share,
                "İş saatlerinde çalışan DDL, VACUUM FULL, REINDEX veya LOCK TABLE işlemlerini bakım penceresine taşıyın;\n"
                "DDL öncesi SET lock_timeout = '5s' kullanın.")
        elif waits >= 10:
            add("ÖNERİ", "Kilit beklemeleri", "%d kilit beklemesi; en çok bekleyen kalıbın payı %%%d." % (waits, share),
                "Raporun 'Kilitler' bölümündeki bekleyen/bloklayan sorgu çiftlerini inceleyin.")

    for role, sizes in sorted(A["temp_role"].items(), key=lambda kv: -sum(kv[1]))[:5]:
        if len(sizes) >= 10:
            p90, mb = suggest_work_mem(sizes)
            known = role != UNKNOWN
            add("ÖNERİ", ("'%s' rolü için work_mem" % role) if known else "work_mem: temp dosyaya taşan sorgular (rol logdan okunamadı)",
                "%d temp dosya, toplam %s; %%90'ı %s veya daha küçük." % (len(sizes), fmt_size(sum(sizes)), fmt_size(p90)),
                ("ALTER ROLE \"%s\" SET work_mem = '%dMB';\n" % (role, mb) if known else
                 "-- Rol bilinmiyor: önce log_line_prefix'i --prefix ile verin (ilk öneri). Geçici olarak veritabanı bazında:\n"
                 "ALTER DATABASE <db> SET work_mem = '%dMB';\n" % mb) +
                "Global work_mem'i büyütmek yerine sadece ilgili rol için artırın; değer sorgu başına birden çok kez ayrılabilir, "
                "eşzamanlı oturum sayısıyla çarpıp RAM'e bakın.", [("Temp dosyalar", "#a-temp")])

    total = sum(s["total"] for s in A["slow"].values())
    if total:
        fp, s = max(A["slow"].items(), key=lambda kv: kv[1]["total"])
        share = 100.0 * s["total"] / total
        if share >= 25:
            links = [("Sorgunun tamamı", "#sq-%s" % qid(fp))]
            ev = "%d çalıştırma, toplam %s, ortalama %s, en uzun %s; kullanıcı: %s. Sorgu: %s" % (
                s["n"], fmt_ms(s["total"]), fmt_ms(s["total"] / s["n"]), fmt_ms(s["max"]),
                ", ".join(sorted(s["users"]))[:80] or UNKNOWN, fp[:160])
            if fp in A["plans"]:
                PL = A["plans"][fp]
                worst = max(PL["variants"].values(), key=lambda v: v["max"])
                dg = diagnose_plan(worst["nodes"], PL["query"], role_of(PL["users"]), worst["max"])
                links.append(("Plan ve teşhis", "#pq-%s" % qid(fp)))
                act = ("Bu sorgunun planı logda var; plandan çıkan teşhis:\n" +
                       "\n".join("  - %s: %s" % (d[1], d[2][:220]) for d in dg[:3]) +
                       ("\n\nİlk yapılacak:\n" + dg[0][3] if dg else
                        "\n  - Planda belirgin sorun yok: süre işlenen satır sayısından geliyor. Sorgunun ne kadar satır "
                        "döndürdüğüne ve gerçekten gerekip gerekmediğine (sayfalama, önbellek, daha seyrek çalıştırma) bakın.") +
                       "\n\nÇalışma sıklığı da bir çözüm: %d kez çalışmış; uygulama aynı sonucu tekrar tekrar istiyorsa önbellekleyin." % s["n"])
            else:
                act = ("Bu sorguyu iyileştirmek en yüksek getiriyi sağlar. Logdaki gerçek parametrelerle:\n"
                       "EXPLAIN (ANALYZE, BUFFERS) %s;\n"
                       "-- Seq Scan, yanlış satır tahmini ve sort/hash diske taşmasına bakın; auto_explain açıksa bu rapor planı da okur."
                       % (s.get("sample") or fp)[:4000])
            add("UYARI", "Tek sorgu kalıbı yavaş sorgu süresinin %%%d'ini oluşturuyor" % share, ev, act, links)

    for fp, s in sorted(A["slow"].items(), key=lambda kv: -kv[1]["max"])[:3]:
        if s["max"] < 60000:
            break
        links = [("Sorgunun tamamı", "#sq-%s" % qid(fp))] + ([("Plan ve teşhis", "#pq-%s" % qid(fp))] if fp in A["plans"] else [])
        add("KRİTİK" if s["max"] >= 600000 else "UYARI", "Dakikalarca süren sorgu: en uzun %s" % fmt_ms(s["max"]),
            "%d çalıştırma, ortalama %s, en uzun %s; kullanıcı: %s, DB: %s. Sorgu: %s" % (
                s["n"], fmt_ms(s["total"] / s["n"]), fmt_ms(s["max"]), ", ".join(sorted(s["users"]))[:80] or UNKNOWN,
                ", ".join(sorted(s["dbs"]))[:60] or UNKNOWN, fp[:160]),
            "Bu sürede sorgu satır kilitleri tutar, vacuum'un ölü satır temizliğini engeller (xmin) ve replikada çakışma yaratır.\n"
            "1) Planı varsa 'Plan ve teşhis' butonuna bakın; yoksa gerçek parametrelerle EXPLAIN (ANALYZE, BUFFERS) alın.\n"
            "2) Rapor/batch işiyse replikaya taşıyın veya yoğun saat dışına alın.\n"
            "3) Kaçak sorguya karşı rol bazında üst sınır: ALTER ROLE %s SET statement_timeout = '15min';\n"
            "4) Çalışırken izleyin: SELECT pid, now()-query_start AS sure, wait_event_type, wait_event, state FROM pg_stat_activity\n"
            "   WHERE state <> 'idle' ORDER BY sure DESC;  (wait_event IO ise disk, Lock ise kilit beklemesi)" % (
                ('"%s"' % sorted(s["users"])[0]) if s["users"] else "<rol>"), links)

    sess = [(k, v) for k, v in A["sessions"].items() if v[0] >= 100 and v[2] / float(v[0]) >= 0.5]
    if sess:
        k, v = max(sess, key=lambda kv: kv[1][0])
        add("ÖNERİ", "Kısa ömürlü bağlantılar: connection pool eksik",
            "%d kaynakta oturumların yarısından fazlası 1 saniyeden kısa; örn. %s: %d oturum, %%%d'i < 1 sn." % (
                len(sess), k, v[0], 100 * v[2] / v[0]),
            "Her bağlantı yeni bir süreç açar (~ms'ler + bellek). Uygulama tarafında pool veya PgBouncer kullanın.")
    ci = collections.Counter()
    for (label, who), n in A["connissues"].items():
        ci[label] += n
    if ci.get("Açık transaction varken istemci koptu", 0) >= 10:
        add("UYARI", "İstemciler açık transaction'la kopuyor",
            "%d kez 'unexpected EOF with an open transaction'." % ci["Açık transaction varken istemci koptu"],
            "Uygulama/pool timeout'ları veya ağ kesintileri transaction'ları yarıda bırakıyor. Hangi kullanıcıdan geldiği\n"
            "'Bağlantı Sağlığı' tablosunda; uygulama ekibiyle timeout ayarlarını hizalayın.")
    if ci.get("idle-in-transaction timeout ile sonlandırıldı", 0) >= 10:
        add("ÖNERİ", "Uygulama transaction'ları açık bırakıyor",
            "%d oturum idle-in-transaction timeout ile kapatıldı." % ci["idle-in-transaction timeout ile sonlandırıldı"],
            "Timeout işini yapıyor; ancak kök neden uygulamada BEGIN sonrası COMMIT/ROLLBACK unutulması veya uzun iş mantığıdır.")
    if ci.get("statement_timeout ile iptal", 0) >= 10:
        add("ÖNERİ", "statement_timeout ile iptal edilen sorgular",
            "%d sorgu zaman aşımıyla iptal edildi." % ci["statement_timeout ile iptal"],
            "Hata kalıpları tablosundaki örnek sorguları EXPLAIN ile inceleyin; timeout'u artırmak yerine sorguyu iyileştirin.")

    spikes = error_spikes(A, daily)
    if spikes:
        worst = max(spikes.items(), key=lambda kv: kv[1])
        add("ÖNERİ", "Hata patlaması", "%d %s normalin 3 katından fazla hata; en kötüsü %s (%d hata). Grafikte ▲ ile işaretli." % (
            len(spikes), "gün" if daily else "saatte", worst[0], worst[1]),
            "Bu zaman aralıklarını deploy, batch iş ve altyapı olaylarıyla karşılaştırın.")

    # --- Sorgu planı: gerileme, kararsızlık, teşhis ---
    for c in plan_changes(A)[:6]:
        b, l = c["best"][1], c["latest"][1]
        if c["regressed"]:
            diffs, steps = revert_steps(c)
            l_avg = l["total"] / l["n"]
            add("KRİTİK" if l_avg >= 5000 or c["ratio"] >= 10 else "UYARI",
                "Sorgu planı değişti, %.0f kat yavaşladı" % c["ratio"],
                "İyi plan ort. %s (%d kez, son %s) → yeni plan ort. %s (%d kez, ilk %s). Değişen: %s. Sorgu: %s" % (
                    fmt_ms(b["total"] / b["n"]), b["n"], b["last"].strftime("%m-%d %H:%M"), fmt_ms(l_avg), l["n"],
                    l["first"].strftime("%m-%d %H:%M"), "; ".join(diffs[:3]) or "plan şekli", c["fp"][:140]),
                steps, [("Plan karşılaştırması", "#pc-%s" % qid(c["fp"]))])
        elif c["switches"] >= 3:
            add("ÖNERİ", "Plan kararsız: aynı sorgu %d plan arasında %d kez gidip geliyor" % (len(c["variants"]), c["switches"]),
                "Sorgu: %s" % c["fp"][:160],
                "Sebep genelde parametreye göre değişen seçicilik (çarpık veri) veya generic/custom plan geçişidir.\n"
                "ALTER ROLE <uygulama_rolü> SET plan_cache_mode = force_custom_plan;\n"
                "Çarpık sütun için: ALTER TABLE <t> ALTER COLUMN <c> SET STATISTICS 1000; ANALYZE <t>;",
                [("Plan karşılaştırması", "#pc-%s" % qid(c["fp"]))])
    seen = set()
    regressed = set(c["fp"] for c in plan_changes(A) if c["regressed"])
    ranked = sorted(A["plans"].items(), key=lambda kv: -sum(v["total"] for v in kv[1]["variants"].values()))
    for fp, P in ranked[:15]:
        if fp in regressed:
            continue  # gerileyen sorgunun yol haritası 'plan değişti' kartında
        worst = max(P["variants"].values(), key=lambda v: v["max"])
        for sev, title, why, fix in diagnose_plan(worst["nodes"], P["query"], role_of(P["users"]), worst["max"]):
            if sev == "ÖNERİ" or (title, fix) in seen or len(seen) >= 6:
                continue
            seen.add((title, fix))
            add(sev, "Plan teşhisi: %s" % title, "%s En uzun çalıştırma %s, %d kez loglandı. Sorgu: %s" % (
                why, fmt_ms(worst["max"]), sum(v["n"] for v in P["variants"].values()), fp[:140]), fix,
                [("Teşhis ve tam plan", "#pq-%s" % qid(fp))] + ([("Yavaş sorgu kaydı", "#sq-%s" % qid(fp))] if fp in A["slow"] else []))
    for fp, e_med, l_med, jump, sm in sudden_slow(A)[:3]:
        if e_med:
            ev = "Medyan süre %s → %s (yaklaşık %s itibarıyla), %d çalıştırma. Sorgu: %s" % (
                fmt_ms(e_med), fmt_ms(l_med), jump.strftime("%m-%d %H:%M"), sm["n"], fp[:140])
        else:
            ev = "Logun başında hiç yavaş görünmüyordu; %s itibarıyla %d kez eşiği aştı (medyan %s). Sorgu: %s" % (
                jump.strftime("%m-%d %H:%M"), sm["n"], fmt_ms(l_med), fp[:140])
        add("UYARI", "Sorgu zamanla yavaşladı: plan değişimi şüphesi", ev,
            "Bu noktada genelde plan değişmiştir (istatistik güncellendi, veri büyüdü, generic plan).\n"
            "1) EXPLAIN (ANALYZE, BUFFERS) ile bugünkü planı alın; logdaki örnek sorguyu kullanın.\n"
            "2) ANALYZE <tablolar>; ve n_mod_since_analyze kontrolü.\n"
            "3) Kesin teşhis için auto_explain açın (log_min_duration = '500ms'): bu rapor planları karşılaştırır.",
            [("Sorgunun tamamı", "#sq-%s" % qid(fp))])
    storms = slow_storms(A)
    if storms:
        ck = sum(1 for x in storms if x[2])
        lk = sum(1 for x in storms if x[3])
        add("UYARI", "Sistem kaynaklı yavaşlama anları",
            "%d dakikada aynı anda 8+ farklı sorgu yavaşladı (örn. %s). Bunların %d'i checkpoint, %d'i kilit beklemesiyle çakışıyor. "
            "Tek sorgunun değil sunucunun yavaşladığı anlardır." % (
                len(storms), ", ".join(x[0].strftime("%m-%d %H:%M") for x in storms[:4]), ck, lk),
            "O dakikalar için Linux tarafında:\n"
            "  sar -d -f /var/log/sa/saDD  (await, %util)   sar -u (iowait, steal)   sar -r / sar -W (bellek, swap)\n"
            "  journalctl -k --since '<zaman>' | grep -iE 'oom|blocked for more than|I/O error|reset'\n"
            "  cat /sys/kernel/mm/transparent_hugepage/enabled  -> 'never' olmalı (THP compaction duraklatır)\n"
            "Checkpoint ile çakışıyorsa: checkpoint_completion_target = 0.9 ve aşağıdaki fsync önerisi.\n"
            "Kilit ile çakışıyorsa: 'Kilitler' bölümündeki bloklayan sorgu.")
    if A["ckpt_sync"]:
        worst = max(A["ckpt_sync"], key=lambda x: x[2])
        if worst[2] >= 5 or max(x[1] for x in A["ckpt_sync"]) >= 20:
            add("UYARI", "Checkpoint fsync'i takılıyor: depolama gecikmesi",
                "En uzun tek dosya fsync'i %.1f sn (%s); %d checkpoint'in %d'inde sync > 5 sn." % (
                    worst[2], worst[0].strftime("%m-%d %H:%M"), len(A["ckpt_sync"]), sum(1 for x in A["ckpt_sync"] if x[1] >= 5)),
                "Linux page cache biriken kirli sayfaları checkpoint'te tek seferde diske basıyor:\n"
                "  sysctl vm.dirty_background_bytes=268435456 vm.dirty_bytes=1073741824   (oranlar yerine bayt; /etc/sysctl.d/ ile kalıcı)\n"
                "  iostat -x 1  checkpoint sırasında await ve %util'e bakın; RAID kartı yazma önbelleği / BBU durumu\n"
                "PostgreSQL: checkpoint_completion_target = 0.9; WAL'ı ayrı diske almak değerlendirilebilir.")
    labels2 = collections.Counter(ev[1] for ev in A["events"])
    for label, n in labels2.items():
        if label.startswith("Yeni süreç açılamadı"):
            add("KRİTİK", "PostgreSQL yeni süreç açamıyor (fork)", "%d kez 'could not fork'." % n,
                "Yeni bağlantılar reddediliyor. Kontrol:\n"
                "  systemctl show postgresql-15 -p TasksMax -p LimitNPROC   (systemd sınırı)\n"
                "  cat /proc/$(head -1 $PGDATA/postmaster.pid)/limits | grep -i processes\n"
                "  sysctl kernel.pid_max kernel.threads-max ; free -m (bellek / overcommit)\n"
                "Çözüm: systemd drop-in ile TasksMax=infinity / LimitNPROC artırımı; bağlantı sayısını pool ile düşürün.")
        elif label.startswith("Açık dosya limiti"):
            add("KRİTİK", "Açık dosya limiti doldu", "%d kez 'Too many open files'." % n,
                "  cat /proc/$(head -1 $PGDATA/postmaster.pid)/limits | grep 'open files'\n"
                "systemd drop-in: [Service] LimitNOFILE=65536 → systemctl daemon-reload && restart.\n"
                "PostgreSQL tarafı: max_files_per_process (varsayılan 1000) × max_connections toplamı limiti aşmamalı.")
        elif label.startswith("Paylaşımlı bellek"):
            add("KRİTİK", "Paylaşımlı bellek ayrılamadı", "%d kez shared memory hatası." % n,
                "Paralel sorgular /dev/shm kullanır: df -h /dev/shm (container'da --shm-size küçük kalır).\n"
                "Huge pages: grep -i huge /proc/meminfo; huge_pages = on ise vm.nr_hugepages yetersizdir → 'try' yapın veya sayfa sayısını artırın.\n"
                "Gerekirse dynamic_shared_memory_type = mmap (geçici).")
        elif label.startswith("WAL arşivleme"):
            add("UYARI", "WAL arşivleme başarısız", "%d kez archive_command hatası." % n,
                "Arşivlenemeyen WAL silinmez, pg_wal diski doldurur.\n"
                "SELECT * FROM pg_stat_archiver;  -- last_failed_wal, last_failed_time\n"
                "archive_command'ı postgres kullanıcısıyla elle deneyin; hedef disk/ağ paylaşımı erişilebilir mi?")
    if not A["plan_n"]:
        add("ÖNERİ", "Plan analizi için auto_explain'i açın",
            "Logda sorgu planı yok; plan değişimi ve index teşhisi bu yüzden sınırlı.",
            "postgresql.conf (restart gerekir):\n"
            "shared_preload_libraries = 'pg_stat_statements,auto_explain'\n"
            "auto_explain.log_min_duration = '500ms'\nauto_explain.log_analyze = on\n"
            "auto_explain.log_buffers = on\nauto_explain.log_timing = off\n"
            "Yoğun OLTP'de ek yük için: auto_explain.sample_rate = 0.1")

    missing = []
    if not A["slow"]:
        missing.append("log_min_duration_statement = 1000")
    if not A["ckpt"]:
        missing.append("log_checkpoints = on")
    if not A["vac"]:
        missing.append("log_autovacuum_min_duration = '10s'")
    if not A["conn"]:
        missing.append("log_connections = on")
    if not A["sessions"]:
        missing.append("log_disconnections = on")
    if not A["temp"]:
        missing.append("log_temp_files = '10MB'")
    if missing:
        add("ÖNERİ", "Rapor için eksik log ayarları",
            "Bu bölümler için logda veri yok: %s." % ", ".join(m.split(" =")[0] for m in missing),
            "\n".join("ALTER SYSTEM SET %s;" % m for m in missing) + "\nSELECT pg_reload_conf();")

    order = {"KRİTİK": 0, "UYARI": 1, "ÖNERİ": 2}
    return sorted(R, key=lambda r: order[r[0]])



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

    A["_changed"] = set(c["fp"] for c in plan_changes(A))
    lv = A["levels"]
    errs = lv["ERROR"] + lv["FATAL"] + lv["PANIC"]
    lk = lambda h, x: "<a class='kl' href='%s'>%s</a>" % (h, x)
    crit = sum(1 for ev in A["events"] if ev[2] == "red")
    slow_n = sum(s["n"] for s in A["slow"].values())
    auth_n = sum(A["authfail"].values())
    kpis = "".join([
        lk("#a-crit", kpi("Kritik olay", crit, status(crit))),
        lk("#a-err", kpi("PANIC / FATAL", "%d / %d" % (lv["PANIC"], lv["FATAL"]), status(lv["PANIC"] or lv["FATAL"]))),
        lk("#a-err", kpi("ERROR", lv["ERROR"], status(lv["ERROR"]))),
        lk("#a-slow", kpi("Yavaş sorgu", slow_n, status(slow_n))),
        lk("#a-lock", kpi("Deadlock", len(A["deadlocks"]), status(A["deadlocks"]))),
        lk("#a-lock", kpi("Kilit bekleme", sum(l[0] for l in A["locks"].values()), status(A["locks"]))),
        lk("#a-sec", kpi("Başarısız giriş", auth_n, status(auth_n))),
        lk("#a-ckpt", kpi("Checkpoint", len(A["ckpt"]), "blu")),
        lk("#a-pc", kpi("Plan gerilemesi", sum(1 for c in plan_changes(A) if c["regressed"]),
                        status(any(c["regressed"] for c in plan_changes(A))))),
        lk("#a-uerr", kpi("Hata alan kullanıcı", len(A["uerr"]), "org" if A["uerr"] else "grn")),
    ])
    per = "Günlük" if daily else "Saatlik"
    recs = recommend(A, daily)
    chart = svg_stacked(keys, [("PANIC", PAL["dred"], agg(A["hourly"]["PANIC"])),
                               ("FATAL", PAL["red"], agg(A["hourly"]["FATAL"])),
                               ("ERROR", PAL["org"], agg(A["hourly"]["ERROR"])),
                               ("WARNING", PAL["yel"], agg(A["hourly"]["WARNING"]))],
                        marks=error_spikes(A, daily))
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
    sections = [("Özet", "<style>%s</style>%s<a class='totop' href='#'>↑ Başa</a>" % (EXTRA_CSS, EXTRA_JS) +
                 jump_bar(A, recs) + "<div class='kpis'>%s</div>" % kpis +
                 "<div class='grid2'>%s%s</div>" % (card("%s hata dağılımı" % per, chart),
                                                    card("%s yavaş sorgu, kilit ve bağlantı" % per, chart2)) +
                 "<div class='grid2' style='margin-top:16px'>%s%s</div>" % (
                     card("Log seviyeleri", donut), card("Veritabanına göre yavaş sorgu süresi", donut2)))]

    rc = collections.Counter(r[0] for r in recs)
    rec_html = ("<div class='kpis'>%s%s%s</div>" % (kpi("Kritik", rc["KRİTİK"], status(rc["KRİTİK"])),
                                                    kpi("Uyarı", rc["UYARI"], "org" if rc["UYARI"] else "grn"),
                                                    kpi("Öneri", rc["ÖNERİ"], "blu")) +
                ("<div id='a-recs'></div>" + "".join(render_rec(r) for r in recs) if recs else
                 "<div class='note' style='border-color:var(--grn)'>Loglarda aksiyon gerektiren bir bulgu yok.</div>") +
                "<p class='mut'>Öneriler log kanıtına dayanan başlangıç noktalarıdır; production'da uygulamadan önce test ortamında doğrulayın.</p>")
    sections.append(("Ne Yapmalı? (%d aksiyon)" % len(recs), rec_html))

    ev_rows = [[esc(ts.strftime("%Y-%m-%d %H:%M:%S")), "<span class='tag t-%s'>%s</span>" % (c, esc(l)), code(m, 300)]
               for ts, l, c, m in A["events"][-200:]]
    sections.append(("Kritik Olaylar", "<div id='a-crit'></div>" + table(["Zaman", "Olay", "Mesaj"], ev_rows)))

    sections.append(("Yavaş Sorgular (toplam süreye göre)", slow_section(A, top)))

    sections.append(("Sorgu Planları", plan_section(A, top)))

    er = sorted(A["errors"].items(), key=lambda kv: -kv[1]["n"])[:top]
    err_max = max([v["n"] for v in A["errors"].values()] or [1])
    rows = [["<span class='tag t-%s'>%s</span>" % ("red" if lvl != "ERROR" else "org", lvl),
             databar(100.0 * v["n"] / err_max, PAL["red"] if lvl != "ERROR" else PAL["org"], str(v["n"])),
             esc(v["first"].strftime("%m-%d %H:%M")), esc(v["last"].strftime("%m-%d %H:%M")),
             esc(", ".join("%s (%d)" % kv for kv in v["users"].most_common(3)) or "-"),
             code(msg, 300) + (("<div class='mut'>Örnek sorgu:</div>" + code(v["stmt"], 300)) if v["stmt"] else "")]
            for (lvl, msg), v in er]
    sections.append(("Hata Kalıpları", "<div id='a-err'></div>" + table(["Seviye", "Adet", "İlk", "Son", "Kullanıcı@DB", "Mesaj"], rows)))
    sections.append(("Kullanıcı Bazında Hatalar", "<div id='a-uerr'></div>" + user_error_section(A, keys, daily, top)))

    rows = [[esc(mode), str(v[0]), esc(fmt_ms(v[2] / v[0])), esc(fmt_ms(v[1]))]
            for mode, v in sorted(A["locks"].items(), key=lambda kv: -kv[1][0])]
    dl = [[esc(ts.strftime("%Y-%m-%d %H:%M:%S")), code(d, 400), code(s, 300)] for ts, d, s in A["deadlocks"][-50:]]
    lq_total = sum(q["n"] for q in A["lockq"].values()) or 1
    lq_rows = [[databar(100.0 * q["n"] / lq_total, share_color(100.0 * q["n"] / lq_total), str(q["n"])),
                esc(", ".join("%s (%d)" % kv for kv in q["kinds"].most_common(2))),
                code(fp, 300),
                "".join(code(b, 200) + "<div class='mut'>%d kez</div>" % n for b, n in q["blockers"].most_common(2)) or "<span class='mut'>-</span>"]
               for fp, q in sorted(A["lockq"].items(), key=lambda kv: -kv[1]["n"])[:top]]
    sections.append(("Kilitler ve Deadlock'lar",
                     "<div id='a-lock'></div><h3>En çok bekleyen sorgular ve onları bloklayanlar</h3>" +
                     table(["Bekleme", "Kilit / hedef", "Bekleyen sorgu", "Bloklayan (son bilinen sorgusu)"], lq_rows) +
                     "<p class='mut'>Hedef 'transaction' = satır kilidi (aynı satırı güncelleyen oturumlar); 'relation' = tablo kilidi (DDL, LOCK TABLE). "
                     "Bloklayan sorgu, kilidi tutan sürecin logdaki son sorgusudur; tam doğruluk için log_min_duration_statement değerini düşürün.</p>"
                     "<h3>Kilit modlarına göre</h3>" +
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
    def vac_status(v):
        tags = []
        if v["notrem_max"] >= 10000:
            tags.append("<span class='tag t-red'>uzun transaction engelliyor</span>")
        if v["wrap"]:
            tags.append("<span class='tag t-org'>wraparound vacuum</span>")
        if v["skipped"]:
            tags.append("<span class='tag t-org'>kilit yüzünden atlandı ×%d</span>" % v["skipped"])
        return "".join(tags) or "<span class='tag t-grn'>normal</span>"
    av = sorted(A["vac"].items(), key=lambda kv: (-(kv[1]["notrem_max"] >= 10000), -kv[1]["wrap"], -kv[1]["elapsed"]))[:top]
    av_rows = [[code(t, 120), vac_status(v), "%d / %d" % (v["vacuum"], v["analyze"]), "%.1f sn" % v["elapsed"],
                "{:,}".format(v["removed"]), "{:,}".format(v["notrem_max"]),
                "{:,}".format(v["xid_age_max"]) if v["xid_age_max"] else "-"] for t, v in av]
    storms = slow_storms(A)
    st_rows = [[esc(m.strftime("%Y-%m-%d %H:%M")), str(n),
                "<span class='tag t-org'>checkpoint</span>" if ck else "<span class='mut'>-</span>",
                ("<span class='tag t-org'>%d kilit bekleme</span>" % lk) if lk else "<span class='mut'>-</span>"]
               for m, n, ck, lk in storms[-top:]]
    sync = A["ckpt_sync"]
    sync_html = ""
    if sync:
        worst = max(sync, key=lambda x: x[2])
        sync_html = table(["Checkpoint", "Ortalama sync", "En uzun sync", "En uzun tek dosya fsync", "Zamanı"], [[
            str(len(sync)), "%.2f sn" % (sum(x[1] for x in sync) / len(sync)), "%.2f sn" % max(x[1] for x in sync),
            "<span class='tag t-%s'>%.2f sn</span>" % ("red" if worst[2] >= 5 else "grn", worst[2]),
            esc(worst[0].strftime("%Y-%m-%d %H:%M"))]])
    sections.append(("Sistem (Linux) Sinyalleri",
                     "<h3>Aynı dakikada çok sayıda farklı sorgunun yavaşladığı anlar</h3>" +
                     (table(["Dakika", "Yavaşlayan farklı sorgu", "Checkpoint (±5 dk)", "Kilit"], st_rows) if st_rows else
                      "<div class='note' style='border-color:var(--grn)'>Sistem genelinde yavaşlama anı yok: yavaş sorgular sorgu/plan kaynaklı.</div>") +
                     "<p class='mut'>Tek sorgu yavaşsa sebep plan/index'tir; aynı dakikada 8+ farklı sorgu yavaşlıyorsa sebep sunucudur "
                     "(disk gecikmesi, checkpoint, swap, CPU steal, kilit). O dakikaları sar/iostat/journalctl ile karşılaştırın.</p>" +
                     "<h3>Checkpoint fsync süreleri (depolama gecikmesi göstergesi)</h3>" +
                     (sync_html or "<p class='mut'>Checkpoint sync bilgisi yok (log_checkpoints).</p>") +
                     "<p class='mut'>Tek dosya fsync'i saniyeler sürüyorsa disk/RAID önbelleği yetişmiyor veya Linux kirli sayfa birikimi "
                     "(vm.dirty_*) çok büyük.</p>"))
    sections.append(("Checkpoint ve Vacuum Sağlığı", "<div id='a-ckpt'></div><h3>Checkpoint</h3>" + ck_html +
                     "<h3>Autovacuum (tablo bazında)</h3>" + table(
                         ["Tablo", "Durum", "Vacuum / Analyze", "Toplam süre", "Silinen ölü satır",
                          "Silinemeyen (en çok)", "XID yaşı (en çok)"], av_rows) +
                     "<p class='mut'>'Silinemeyen' satırlar, vacuum anında açık olan daha eski bir transaction (veya replication slot / replika) "
                     "yüzünden temizlenemeyen ölü satırlardır; bloat'un en yaygın sebebidir.</p>"))

    tp = sorted(A["temp"].items(), key=lambda kv: -kv[1][1])[:top]
    role_rows = []
    for role, sizes in sorted(A["temp_role"].items(), key=lambda kv: -sum(kv[1]))[:top]:
        p90, mb = suggest_work_mem(sizes)
        role_rows.append([esc(role), str(len(sizes)), esc(fmt_size(sum(sizes))), esc(fmt_size(p90)),
                          ("<code>ALTER ROLE \"%s\" SET work_mem = '%dMB';</code>" % (esc(role), mb) if role != UNKNOWN else
                           "<span class='mut'>rol logdan okunamadı (--prefix)</span>") if len(sizes) >= 10
                          else "<span class='mut'>yeterli örnek yok</span>"])
    sections.append(("Temp Dosyalar ve work_mem",
                     "<div id='a-temp'></div><h3>Rol bazında öneri</h3>" + table(["Rol", "Temp dosya", "Toplam", "%90'ı ≤", "Önerilen ayar"], role_rows) +
                     "<h3>Temp dosya üreten sorgular</h3>" + table(
                         ["Adet", "Toplam boyut", "En büyük", "Sorgu kalıbı"],
                         [[str(v[0]), esc(fmt_size(v[1])), esc(fmt_size(v[2])), code(fp)] for fp, v in tp]) +
                     "<p class='mut'>work_mem'e sığmayıp diske taşan sort/hash işlemleri. Önce sorgu/index iyileştirme; "
                     "gerekiyorsa global değer yerine sadece ilgili rolün work_mem değerini artırın.</p>"))

    sess_rows = [[esc(k), str(v[0]), esc(fmt_ms(1000.0 * v[1] / v[0])),
                  databar(100.0 * v[2] / v[0], PAL["red"] if v[2] / float(v[0]) >= 0.5 else PAL["grn"])]
                 for k, v in sorted(A["sessions"].items(), key=lambda kv: -kv[1][0])[:top]]
    ci_rows = [[esc(label), esc(who), str(n)] for (label, who), n in A["connissues"].most_common(top)]
    sections.append(("Bağlantı Sağlığı",
                     "<h3>Oturum süreleri (log_disconnections)</h3>" +
                     (table(["Kullanıcı@DB", "Oturum", "Ortalama süre", "1 sn'den kısa"], sess_rows) if sess_rows else
                      "<p class='mut'>Oturum süresi verisi yok. log_disconnections = on ile açılır.</p>") +
                     "<p class='mut'>Oturumların çoğu 1 saniyeden kısaysa uygulama her işte yeni bağlantı açıyor demektir: connection pool / PgBouncer.</p>"
                     "<h3>Kopmalar, iptaller ve zaman aşımları</h3>" + table(["Olay", "Kullanıcı@DB", "Adet"], ci_rows)))

    af = [[esc(k[0]), esc(k[1]), esc(k[2]), esc(k[3]), str(n)] for k, n in A["authfail"].most_common(top)]
    cn = [[esc(k), str(n)] for k, n in A["conn"].most_common(top)]
    bf_rows = [[esc(h), esc(start.strftime("%Y-%m-%d %H:%M")), "<span class='tag t-red'>%d / 5 dk</span>" % n, str(total), esc(", ".join(users))]
               for h, (start, n, users, total) in sorted(brute_force(A).items(), key=lambda kv: -kv[1][1])]
    sections.append(("Güvenlik ve Bağlantılar",
                     "<div id='a-sec'></div>" + ("<h3>Kaba kuvvet (brute-force) şüphesi</h3>" +
                      table(["Kaynak host", "En yoğun an", "Yoğunluk", "Toplam deneme", "Denenen kullanıcılar"], bf_rows)
                      if bf_rows else "") +
                     "<h3>Başarısız oturum açma</h3>" + table(["Tür", "Kullanıcı", "Veritabanı", "Kaynak host", "Adet"], af) +
                     "<p class='mut'>Kaynak host'un görünmesi için log_connections = on gerekir ('?' görünüyorsa kapalıdır).</p>" +
                     "<h3>En çok bağlanan kullanıcı@veritabanı</h3>" +
                     (table(["Kullanıcı@DB", "Bağlantı"], cn) if cn else "<p class='mut'>Bağlantı logu yok (log_connections).</p>")))

    sub = "%s → %s  |  %d olay  |  %d dosya: %s" % (
        A["first"].strftime("%Y-%m-%d %H:%M"), A["last"].strftime("%Y-%m-%d %H:%M"), A["lines"], len(files),
        ", ".join(f.replace("\\", "/").split("/")[-1] for f in files[:5]) + (" …" if len(files) > 5 else ""))
    return page("PostgreSQL Log Raporu", sub, sections)


# --------------------------------------------------------------------------- #
# HTML yardımcıları: tam metin, tam genişlik kartlar, kopyala ve hızlı geçiş butonları
# --------------------------------------------------------------------------- #
EXTRA_CSS = """
[id]{scroll-margin-top:64px}
code.sql{max-width:none}td code.sql{min-width:min(520px,62vw)}
.qc{border:1px solid var(--line);border-left:5px solid var(--c);border-radius:12px;padding:12px 16px;margin:14px 0;background:var(--panel)}
.qh{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px;margin-bottom:6px}
.qh .rk{font-size:18px;font-weight:800;color:var(--c);margin-right:4px}
.qh b.tt{font-size:15px}
.chip{background:var(--thead);border:1px solid var(--line);border-radius:8px;padding:2px 10px;font-size:12px;color:var(--mut);white-space:nowrap}
.chip b{font-size:13px;color:var(--fg)}
.btns{margin-left:auto;display:flex;gap:6px;flex-wrap:wrap}
.btn{display:inline-block;border:1px solid var(--teal);color:var(--teal);border-radius:999px;padding:2px 12px;font-size:12px;
font-weight:600;text-decoration:none;background:transparent;cursor:pointer;font-family:inherit;line-height:20px;white-space:nowrap}
.btn:hover{background:var(--teal);color:#fff}
.cpw{display:flex;justify-content:flex-end;margin:6px 0 -32px;position:relative;z-index:1;padding-right:6px}
pre.sqlx,pre.plan,pre.actx{margin:4px 0 8px;background:var(--thead);border-left:3px solid var(--teal);border-radius:6px;padding:10px 96px 10px 12px;
font:12.5px/1.55 Consolas,Menlo,monospace;white-space:pre-wrap;overflow-wrap:anywhere}
pre.plan{border-left-color:var(--blu)}pre.actx{border-left-color:var(--org)}
pre.plan mark{background:rgba(239,68,68,.2);color:inherit;border-radius:3px;padding:0 2px}
.dg{border-top:1px dashed var(--line);padding:10px 0 2px;margin-top:8px}.dg p{margin:4px 0 6px}
.lbl{font-size:11px;font-weight:700;color:var(--mut);text-transform:uppercase;letter-spacing:.4px;margin-top:8px}
.jump{display:flex;flex-wrap:wrap;gap:8px;margin:6px 0 14px}
.jump .btn{font-size:13px;padding:4px 14px}.jump .btn.r{border-color:var(--red);color:var(--red)}.jump .btn.r:hover{background:var(--red);color:#fff}
.totop{position:fixed;right:22px;bottom:22px;z-index:6;background:var(--teal);color:#fff;border-radius:999px;padding:9px 15px;
text-decoration:none;font-weight:700;box-shadow:var(--shadow)}
a.kl{text-decoration:none;color:inherit;display:block}a.kl:hover .kpi{outline:2px solid var(--c)}
.oneline{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:560px;display:block;font:12px Consolas,Menlo,monospace}
details>summary{font-size:13px;font-weight:600;color:var(--teal);margin:6px 0}
"""
EXTRA_JS = """<script>
function cp(id,b){var t=document.getElementById(id).innerText;
function ok(){var o=b.innerText;b.innerText='Kopyalandı';setTimeout(function(){b.innerText=o},1400)}
if(navigator.clipboard&&window.isSecureContext){navigator.clipboard.writeText(t).then(ok,fb)}else{fb()}
function fb(){var a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();
try{document.execCommand('copy')}catch(e){}document.body.removeChild(a);ok()}}
</script>"""
_BLK = [0]
UNKNOWN = "(bilinmiyor)"
SQL_KW = re.compile(r"(?<!LEFT)(?<!RIGHT)(?<!FULL)(?<!INNER)(?<!CROSS)(?<!OUTER)(?<!UNION)\s+(?=(?:SELECT|FROM|WHERE|GROUP BY|ORDER BY|HAVING|LIMIT|OFFSET|UNION(?: ALL)?|EXCEPT|INTERSECT|"
                    r"RETURNING|VALUES|SET|ON CONFLICT|WINDOW|(?:LEFT |RIGHT |FULL |INNER |CROSS )?(?:OUTER )?JOIN)\b)", re.I)
SQL_ANDOR = re.compile(r"\s+(?=(?:AND|OR)\s)", re.I)
SQL_BETWEEN = re.compile(r"(\bBETWEEN\s+\S+)\s+AND\b", re.I)


def code(s, limit=None):
    """Tam metin (REPORT bloğundaki kısaltan sürümün yerine; dar kolonda alt alta uzamaması için CSS genişlik verir)."""
    s = str(s)
    return "<code class='sql'>%s</code>" % esc(s if len(s) <= 20000 else s[:20000] + " …")


def qid(fp):
    return hashlib.md5(fp.encode("utf-8", "replace")).hexdigest()[:10]


def pretty_sql(sql):
    """Tek satırlık SQL'i okunur hale getirir (tırnak içindeki metne dokunmaz). Zaten satırlıysa olduğu gibi bırakır."""
    sql = sql.strip()
    if sql.count("\n") >= 2:
        return sql
    parts = re.split(r"('(?:[^']|'')*')", sql)
    out = []
    for i, p in enumerate(parts):
        if i % 2:
            out.append(p)
            continue
        p = re.sub(r"[ \t\r\n]+", " ", p)
        p = SQL_BETWEEN.sub(lambda m: m.group(1) + " \x00AND", p)
        p = SQL_KW.sub("\n", p)
        p = SQL_ANDOR.sub("\n   ", p)
        out.append(p.replace("\x00", ""))
    return "".join(out).strip()


def block(text, cls="sqlx", pretty=True, marks=None):
    """Tam metin + 'Kopyala' butonu. cls: sqlx (sorgu) / plan / actx (aksiyon)."""
    _BLK[0] += 1
    bid = "b%d" % _BLK[0]
    t = pretty_sql(text) if pretty else str(text).strip("\n")
    if len(t) > 60000:
        t = t[:60000] + "\n… (%d karakter daha)" % (len(t) - 60000)
    body = esc(t)
    if marks:
        body = "\n".join(("<mark>%s</mark>" % ln) if marks.search(ln) else ln for ln in body.split("\n"))
    return ("<div class='cpw'><button class='btn' type='button' onclick=\"cp('%s',this)\">Kopyala</button></div>"
            "<pre class='%s' id='%s'>%s</pre>") % (bid, cls, bid, body)


PLAN_MARK = re.compile(r"Seq Scan|Rows Removed by (?:Join )?Filter: \d{4,}|Disk: |lossy=|Heap Fetches: \d{4,}|"
                       r"Batches: [2-9]|loops=\d{3,}|never executed")


def btns(links):
    return "<span class='btns'>%s</span>" % "".join(
        "<a class='btn' href='%s'>%s</a>" % (esc(h), esc(l)) for l, h in links if h) if links else ""


def chip(label, value):
    return "<span class='chip'>%s <b>%s</b></span>" % (esc(label), esc(value))


def role_of(counter):
    """Counter'daki en sık bilinen kullanıcı ya da None."""
    for u, _ in counter.most_common():
        if u and u != UNKNOWN and u != "?":
            return u
    return None


def who_text(counter, k=3):
    items = [(u, n) for u, n in counter.most_common(k)]
    return ", ".join("%s (%d)" % (u if u not in ("?", None) else UNKNOWN, n) for u, n in items) or UNKNOWN


def pct_text(p):
    return "<%0.1" if 0 < p < 0.1 else "%%%.1f" % p


def render_rec(r):
    sev, title, evidence, action = r[:4]
    links = r[4] if len(r) > 4 else None
    cls = {"KRİTİK": "red", "UYARI": "org"}.get(sev, "blu")
    return ("<div class='rec k-%s'><div class='qh'><span class='tag t-%s'>%s</span><b class='tt'>%s</b>%s</div>"
            "<p>%s</p>%s</div>") % (cls, cls, esc(sev), esc(title), btns(links), esc(evidence),
                                     block(action, "actx", pretty=False) if action else "")


def slow_section(A, top):
    slow = sorted(A["slow"].items(), key=lambda kv: -kv[1]["total"])[:top]
    if not slow:
        return "<p class='mut'>Yavaş sorgu satırı yok. log_min_duration_statement açık mı?</p>"
    tot = sum(s["total"] for s in A["slow"].values()) or 1
    rows, cards = [], []
    for i, (fp, s) in enumerate(slow):
        h, pct = qid(fp), 100.0 * s["total"] / tot
        users = ", ".join(sorted(s["users"]))[:120] or UNKNOWN
        dbs = ", ".join(sorted(s["dbs"]))[:120] or UNKNOWN
        rows.append(["<a class='btn' href='#sq-%s'>#%d</a>" % (h, i + 1), str(s["n"]), esc(fmt_ms(s["total"])),
                     databar(pct, share_color(pct), pct_text(pct)), esc(fmt_ms(s["total"] / s["n"])), esc(fmt_ms(s["max"])),
                     esc(users), esc(dbs), "<span class='oneline' title='%s'>%s</span>" % (esc(fp[:300]), esc(fp[:200]))])
        c = "red" if s["max"] >= 60000 else ("org" if pct >= 25 else "blu")
        links = [("Plan ve teşhis", "#pq-%s" % h) if fp in A["plans"] else ("", ""),
                 ("Plan değişimi", "#pc-%s" % h) if fp in A.get("_changed", ()) else ("", ""),
                 ("Listeye dön", "#a-slow")]
        cards.append("<div class='qc k-%s' id='sq-%s'><div class='qh'><span class='rk'>#%d</span>%s%s%s%s%s%s%s%s</div>"
                     "<div class='lbl'>En uzun süren çalıştırmanın sorgusu (tam metin)</div>%s</div>" % (
                         c, h, i + 1, chip("Adet", s["n"]), chip("Toplam", fmt_ms(s["total"])), chip("Pay", pct_text(pct)),
                         chip("Ortalama", fmt_ms(s["total"] / s["n"])), chip("En uzun", fmt_ms(s["max"])),
                         chip("Kullanıcı", users), chip("DB", dbs), btns(links), block(s.get("sample") or fp)))
    return ("<div id='a-slow'></div>" +
            table(["#", "Adet", "Toplam", "Pay", "Ortalama", "En uzun", "Kullanıcı", "Veritabanı", "Sorgu (özet, tamamı için # butonu)"], rows) +
            "<h3 style='margin-top:18px'>Sorguların tamamı</h3>" + "".join(cards))


def composite_hint(a_nodes, b_nodes):
    """Aynı tabloda iki plan farklı index seçiyorsa, iki koşulu birden karşılayan bileşik index önerisi."""
    def idx(nodes):
        return dict((n["rel"], n) for n in nodes if n["rel"] and n["idx"] and n["type"].startswith(("Index Scan", "Index Only Scan")))
    A_, B_ = idx(a_nodes), idx(b_nodes)
    for rel in A_:
        a, b = A_[rel], B_.get(rel)
        if not b or a["idx"] == b["idx"]:
            continue
        ca, cb = filter_columns(a["cond"] + " " + a["filter"], a["alias"]), filter_columns(b["cond"] + " " + b["filter"], b["alias"])
        eq = [x for i, x in enumerate(ca["eq"] + cb["eq"]) if x not in (ca["eq"] + cb["eq"])[:i]]
        rng = [x for x in ca["rng"] + cb["rng"] if x not in eq]
        cols = eq[:3] + rng[:1]
        if len(cols) >= 2:
            return rel, a["idx"], b["idx"], index_sql(rel, cols)
    return None


def plan_section(A, top):
    changes = plan_changes(A)
    reg = [c for c in changes if c["regressed"]]
    unstable = [c for c in changes if not c["regressed"] and c["switches"] >= 3]
    head = "<div class='kpis'>%s%s%s%s</div>" % (
        kpi("Planı loglanan çalıştırma", A["plan_n"], "blu"), kpi("Farklı sorgu", len(A["plans"]), "blu"),
        kpi("Planı değişen sorgu", len(changes), "org" if unstable else "blu"), kpi("Gerileme", len(reg), status(reg)))
    if not A["plan_n"]:
        return head + ("<div class='note'>Logda auto_explain planı yok. Plan değişimini ve index ihtiyacını görmek için "
                       "auto_explain'i açın (bkz. 'Ne Yapmalı?'). Aşağıda yine de süresi zamanla sıçrayan sorgular var.</div>" +
                       sudden_table(A, top))
    out = [head, "<h3 id='a-pc'>Plan değişimleri (aynı sorgu, farklı plan)</h3>"]
    if not changes:
        out.append("<div class='note' style='border-color:var(--grn)'>Loglanan sorguların hiçbirinde plan değişmemiş.</div>")
    for c in changes[:top]:
        fp, P = c["fp"], c["P"]
        h = qid(fp)
        best = c["best"][1]
        other = c["latest"][1] if c["latest"][0] != c["best"][0] else max(
            (v for s, v in c["variants"] if s != c["best"][0]), key=lambda v: v["total"] / v["n"])
        avg = lambda v: v["total"] / v["n"]
        ratio = avg(other) / max(avg(best), 0.001)
        if c["regressed"]:
            tag, cls = "GERİLEME ×%.1f" % c["ratio"], "red"
        elif c["switches"] >= 3:
            tag, cls = "KARARSIZ (%d geçiş)" % c["switches"], "org"
        else:
            tag, cls = "PLAN DEĞİŞTİ ×%.1f" % ratio, "blu"
        rows = []
        for sig, v in c["variants"]:
            mark = ""
            if v is best:
                mark += " <span class='tag t-grn'>en hızlı</span>"
            if v is other:
                mark += " <span class='tag t-%s'>karşılaştırılan</span>" % ("red" if c["regressed"] else "org")
            if v is c["latest"][1]:
                mark += " <span class='tag t-blu'>son görülen</span>"
            rows.append(["#%d%s" % (v["id"], mark), esc(v["first"].strftime("%m-%d %H:%M")), esc(v["last"].strftime("%m-%d %H:%M")),
                         str(v["n"]), esc(fmt_ms(avg(v))), esc(fmt_ms(v["max"])), esc(who_text(v["users"])),
                         code(plan_shape(v["nodes"], 12))])
        diffs, lost = plan_diff(best["nodes"], other["nodes"])
        if c["regressed"]:
            _, steps = revert_steps(c)
            verdict = ("<p><b>Yorum:</b> Sorgu ×%.1f yavaşladı ve şu an yavaş planla çalışıyor: bu bir plan gerilemesi. "
                       "Aşağıdaki adımları sırayla uygulayın.</p>" % c["ratio"])
        else:
            steps = ""
            verdict = ("<p><b>Yorum:</b> İki plan arasında ×%.1f fark var ve sorgu iki plan arasında %d kez geçiş yapmış. %s</p>" % (
                ratio, c["switches"],
                "Eşik ×2'nin altında olduğu için gerileme sayılmadı: aynı sorgu farklı parametre değerleriyle (çok/az satır dönen "
                "müşteri, tarih aralığı) çalıştığında planlayıcının farklı plan seçmesi normaldir. İki plan da yavaşsa sorun plan "
                "seçimi değil sorgunun kendisidir: aşağıdaki teşhise bakın." if ratio < 2 else
                "Yavaş plan son görülen plan değil, ama ara ara seçiliyor: parametreye göre değişen seçicilik veya generic plan. "
                "plan_cache_mode = force_custom_plan ve sütun istatistiklerini kontrol edin."))
        ch = composite_hint(best["nodes"], other["nodes"])
        if ch:
            verdict += ("<p><b>Kök neden:</b> %s tablosunda planlayıcı iki index arasında kararsız: %s (hızlı) ve %s (yavaş). "
                        "İki koşulun seçiciliği ona yakın görünüyor, bu yüzden bazen yanlış olanı seçiyor. İki koşulu birden "
                        "karşılayan bileşik index ikisinden de hızlıdır ve kararsızlığı bitirir:</p>" % (esc(ch[0]), esc(ch[1]), esc(ch[2])) +
                        block(ch[3] + "\n-- Sonra eski iki index'in kullanımına bakın (idx_scan = 0 olan silinebilir):\n"
                              "SELECT indexrelname, idx_scan FROM pg_stat_user_indexes WHERE relname = '%s';" % ch[0].split(".")[-1],
                              "actx", pretty=False))
        out.append(
            "<div class='qc k-%s' id='pc-%s'><div class='qh'><span class='tag t-%s'>%s</span>%s%s%s</div>" % (
                cls, h, cls, tag, chip("Plan sayısı", len(c["variants"])), chip("Geçiş", c["switches"]),
                btns([("Teşhis", "#pq-%s" % h), ("Yavaş sorgu kaydı", "#sq-%s" % h) if fp in A["slow"] else ("", ""),
                      ("Plan bölümü başı", "#a-pc")])) +
            "<div class='lbl'>Sorgu</div>" + block(P["query"] or fp) +
            table(["Plan", "İlk", "Son", "Adet", "Ortalama", "En uzun", "Kullanıcılar", "Plan özeti"], rows) +
            verdict +
            (("<div class='lbl'>En hızlı #%d ile #%d arasındaki fark</div>" % (best["id"], other["id"])) +
             block("\n".join(diffs + (["Hızlı planda olup yavaşta olmayan index: " + ", ".join(lost)] if lost else [])),
                   "actx", pretty=False) if diffs or lost else "") +
            (("<div class='lbl'>Eski (hızlı) plana dönüş adımları</div>" + block(steps, "actx", pretty=False)) if steps else "") +
            "<details><summary>En hızlı plan #%d (%s ortalama) — tam plan</summary>%s</details>" % (
                best["id"], fmt_ms(avg(best)), block(best.get("raw") or plan_text(best["nodes"]), "plan", False, PLAN_MARK)) +
            "<details><summary>Karşılaştırılan plan #%d (%s ortalama) — tam plan</summary>%s</details></div>" % (
                other["id"], fmt_ms(avg(other)), block(other.get("raw") or plan_text(other["nodes"]), "plan", False, PLAN_MARK)))

    out.append("<h3 id='a-pq'>Yavaş planların teşhisi (toplam süreye göre)</h3>"
               "<p class='mut'>Her sorgu için en uzun süren çalıştırmanın planı incelenir. Kırmızı işaretli plan satırları "
               "sorunun kaynağıdır (Seq Scan, çok satır elenen filtre, diske taşma, binlerce döngü).</p>")
    ranked = sorted(A["plans"].items(), key=lambda kv: -sum(v["total"] for v in kv[1]["variants"].values()))
    for i, (fp, P) in enumerate(ranked[:top]):
        h = qid(fp)
        worst = max(P["variants"].values(), key=lambda v: v["max"])
        n_all = sum(v["n"] for v in P["variants"].values())
        t_all = sum(v["total"] for v in P["variants"].values())
        dg = diagnose_plan(worst["nodes"], P["query"], role_of(P["users"]), worst["max"])
        sev = "red" if any(d[0] == "KRİTİK" for d in dg) else ("org" if any(d[0] == "UYARI" for d in dg) else "blu")
        tags = "".join("<span class='tag t-%s'>%s</span>" % ({"KRİTİK": "red", "UYARI": "org"}.get(d[0], "blu"), esc(d[1]))
                       for d in dg) or "<span class='tag t-grn'>planda belirgin sorun yok</span>"
        body = "".join("<div class='dg'><span class='tag t-%s'>%s</span><b>%s</b><p>%s</p>%s</div>" % (
            {"KRİTİK": "red", "UYARI": "org"}.get(d[0], "blu"), esc(d[0]), esc(d[1]), esc(d[2]),
            block(d[3], "actx", pretty=False)) for d in dg)
        if not dg:
            body = ("<div class='dg'><p>Planda index eksikliği, tahmin hatası veya diske taşma görünmüyor. Süre büyük olasılıkla "
                    "dönen/işlenen satır sayısının kendisinden (büyük rapor sorgusu) ya da I/O beklemesinden kaynaklanıyor; "
                    "'Sistem (Linux) Sinyalleri' bölümünde o dakikalara bakın.</p></div>")
        out.append(
            "<div class='qc k-%s' id='pq-%s'><div class='qh'><span class='rk'>#%d</span>%s%s%s%s%s%s%s</div>" % (
                sev, h, i + 1, chip("En uzun", fmt_ms(worst["max"])), chip("Adet", n_all), chip("Ortalama", fmt_ms(t_all / n_all)),
                chip("Toplam", fmt_ms(t_all)), chip("Kullanıcı", who_text(P["users"])), chip("DB", who_text(P["dbs"], 2)),
                btns([("Yavaş sorgu kaydı", "#sq-%s" % h) if fp in A["slow"] else ("", ""),
                      ("Plan değişimi", "#pc-%s" % h) if len(P["variants"]) > 1 else ("", ""),
                      ("Önerilere dön", "#a-recs")])) +
            "<div>%s</div>" % tags +
            "<div class='lbl'>Sorgu (tam metin)</div>" + block(worst.get("sample") or P["query"] or fp) +
            body +
            "<details%s><summary>En uzun çalıştırmanın tam planı (%s)</summary>%s</details></div>" % (
                " open" if i < 3 else "", fmt_ms(worst["max"]),
                block(worst.get("raw") or plan_text(worst["nodes"]), "plan", False, PLAN_MARK)))
    out.append("<p class='mut'>Öneriler planın kendisinden çıkarılır (gerçek satır sayıları, elenen satırlar, diske taşma). "
               "Index'i önce test ortamında oluşturup aynı sorguyu EXPLAIN (ANALYZE, BUFFERS) ile doğrulayın; production'da "
               "CREATE INDEX CONCURRENTLY kullanın.</p>")
    out.append("<h3>Zamanla yavaşlayan sorgular</h3>" + sudden_table(A, top))
    return "".join(out)


def jump_bar(A, recs):
    rc = collections.Counter(r[0] for r in recs)
    top = max(A["slow"].items(), key=lambda kv: kv[1]["total"])[0] if A["slow"] else None
    items = [("Ne yapmalı? (%d kritik, %d uyarı)" % (rc["KRİTİK"], rc["UYARI"]), "#a-recs", rc["KRİTİK"] > 0)]
    if top:
        items.append(("En pahalı sorgu", "#sq-%s" % qid(top), False))
    if A.get("_changed"):
        items.append(("Plan değişimleri (%d)" % len(A["_changed"]), "#a-pc", False))
    if A["plans"]:
        items.append(("Plan teşhisleri (%d sorgu)" % len(A["plans"]), "#a-pq", False))
    if A["uerr"]:
        items.append(("Hata alan kullanıcılar (%d)" % len(A["uerr"]), "#a-uerr", False))
    if A["events"]:
        items.append(("Kritik olaylar (%d)" % len(A["events"]), "#a-crit", any(e[2] == "red" for e in A["events"])))
    if A["locks"] or A["deadlocks"]:
        items.append(("Kilitler", "#a-lock", bool(A["deadlocks"])))
    return "<div class='jump'>%s</div>" % "".join(
        "<a class='btn%s' href='%s'>%s</a>" % (" r" if red else "", esc(h), esc(l)) for l, h, red in items)


def sudden_table(A, top):
    rows = [[code(fp, 260), esc(fmt_ms(e)) if e else "<span class='mut'>eşik altı</span>", esc(fmt_ms(l)),
             esc(j.strftime("%Y-%m-%d %H:%M")), str(s["n"])] for fp, e, l, j, s in sudden_slow(A)[:top]]
    return (table(["Sorgu", "Önce (medyan)", "Sonra (medyan)", "Yaklaşık değişim anı", "Adet"], rows) if rows else
            "<p class='mut'>Süresi zamanla sıçrayan sorgu yok.</p>") + \
        "<p class='mut'>Süre bir noktadan sonra kalıcı olarak 3 kat artıyorsa planın değişmiş olması en olası sebeptir.</p>"


def user_error_section(A, keys, daily, top):
    if not A["uerr"]:
        return "<div class='note' style='border-color:var(--grn)'>Seçilen aralıkta ERROR/FATAL/PANIC yok.</div>"
    users = sorted(A["uerr"].items(), key=lambda kv: -kv[1]["n"])
    data = {}
    for u, v in users[:12]:
        for ts, n in v["hours"].items():
            k = (u, bucket_key(ts, daily))
            data[k] = data.get(k, 0) + n
    heat = svg_heatmap([u for u, _ in users[:12]], keys, data)
    mx = float(users[0][1]["n"])
    rows = []
    for u, v in users[:top]:
        peak, pn = v["hours"].most_common(1)[0]
        rows.append([esc(u), databar(100 * v["n"] / mx, PAL["red"], str(v["n"])),
                     "%d / %d / %d" % (v["lv"]["ERROR"], v["lv"]["FATAL"], v["lv"]["PANIC"]),
                     esc(v["first"].strftime("%m-%d %H:%M")), esc(v["last"].strftime("%m-%d %H:%M")),
                     "%s <span class='mut'>(%d)</span>" % (esc(peak.strftime("%m-%d %H:00")), pn),
                     esc(", ".join(d for d, _ in v["dbs"].most_common(3))),
                     "".join("<div>%s <b>×%d</b></div>" % (code(k[1], 140), n) for k, n in v["kinds"].most_common(3))])
    detail = []
    for u, v in users[:top]:
        for (lvl, msg), n in v["kinds"].most_common(5):
            g = A["errors"].get((lvl, msg), {})
            detail.append([esc(u), "<span class='tag t-%s'>%s</span>" % ("org" if lvl == "ERROR" else "red", lvl), str(n),
                           code(msg, 220), code(g.get("stmt", ""), 220) if g.get("stmt") else "<span class='mut'>-</span>"])
    return ("<h3>Kim, ne zaman hata aldı? (ilk 12 kullanıcı)</h3>" + heat +
            "<p class='mut'>Koyu hücre = o saatte çok hata. Dikey şerit (tüm kullanıcılar aynı anda) altyapı/deploy olayıdır; "
            "tek satırdaki yoğunluk o uygulamaya özgüdür.</p>" +
            "<h3>Kullanıcı özeti</h3>" +
            table(["Kullanıcı", "Hata", "ERROR / FATAL / PANIC", "İlk", "Son", "En yoğun saat", "Veritabanı", "En sık hatalar"], rows) +
            "<h3>Kullanıcı × hata türü</h3>" + table(["Kullanıcı", "Seviye", "Adet", "Hata", "Örnek sorgu"], detail[:top * 3]))


def main():
    ap = argparse.ArgumentParser(description="PostgreSQL log dosyalarından HTML rapor üretir")
    ap.add_argument("files", nargs="+", help="log dosyaları (.log, .json, .gz)")
    ap.add_argument("-o", "--output", default="pg_log_report.html")
    ap.add_argument("--since", help="başlangıç, örn. '2026-11-30 08:00'")
    ap.add_argument("--until", help="bitiş")
    ap.add_argument("--top", type=int, default=25, help="tablolardaki satır sayısı")
    ap.add_argument("--prefix", help="postgresql.conf'taki log_line_prefix (kullanıcı/DB okunamıyorsa), "
                                     "örn. --prefix \"$(psql -Atc 'show log_line_prefix')\"")
    ap.add_argument("--version", action="version", version=VERSION)
    a = ap.parse_args()

    since, until = parse_cli_date(a.since), parse_cli_date(a.until)
    try:
        A = analyze(iter_entries(a.files, a.prefix), since, until)
    except (IOError, OSError) as e:
        sys.exit("HATA: %s" % e)
    with open(a.output, "w", encoding="utf-8") as f:
        f.write(build_html(A, a.files, a.top))
    lv = A["levels"]
    print("Rapor yazıldı: %s  (%d olay, ERROR %d, FATAL %d, PANIC %d, yavaş sorgu %d)" % (
        a.output, A["lines"], lv["ERROR"], lv["FATAL"], lv["PANIC"], sum(s["n"] for s in A["slow"].values())))
    pp = parse_problem(A)
    if pp:
        print("UYARI: kullanıcı/veritabanı okunamadı. %s\n  Çözüm: --prefix \"$(psql -Atc 'show log_line_prefix')\"" % pp,
              file=sys.stderr)


if __name__ == "__main__":
    main()
