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
              "already been removed")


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
                              j.get("message", ""), j.get("user"), j.get("dbname"),
                              str(j["pid"]) if j.get("pid") else None)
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
                pm = RE_PID.search(prefix)
                if last:
                    yield last
                last = Entry(ts, level, msg, ud.group(1) if ud else None, ud.group(2) if ud else None,
                             pm.group(1) if pm else None)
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
        "deadlocks": [], "ckpt_reason": collections.Counter(), "ckpt": [], "ckpt_freq": 0,
        "vac": {}, "temp": {}, "temp_role": collections.defaultdict(list),
        "conn": collections.Counter(), "authfail": collections.Counter(), "authfail_ev": [], "events": [],
        "sessions": collections.defaultdict(lambda: [0, 0.0, 0]), "connissues": collections.Counter(),
        "lockq": {}, "lock_kind": collections.Counter(),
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
            continue
        m = RE_CKPT_DONE.match(msg)
        if m:
            A["ckpt"].append((int(m.group(1)), float(m.group(2))))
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
            sizes = A["temp_role"][e.user or "?"]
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
    return A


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

    def add(sev, title, evidence, action):
        R.append((sev, title, evidence, action))

    labels = collections.Counter(ev[1] for ev in A["events"])
    for label, n in labels.items():
        if "SIGKILL" in label:
            add("KRİTİK", "OOM killer PostgreSQL süreçlerini öldürdü",
                "%d kez SIGKILL; ardından tüm bağlantılar koptu ve crash recovery yapıldı." % n,
                "1) dmesg / journalctl -k | grep -i oom ile doğrulayın.\n"
                "2) shared_buffers + work_mem × max_connections toplamını RAM ile karşılaştırın (pg_config_advisor.py hesaplar).\n"
                "3) vm.overcommit_memory=2 ve uygun vm.overcommit_ratio değerlendirin.")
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
            add("ÖNERİ", "'%s' rolü için work_mem" % role,
                "%d temp dosya, toplam %s; %%90'ı %s veya daha küçük." % (len(sizes), fmt_size(sum(sizes)), fmt_size(p90)),
                "ALTER ROLE \"%s\" SET work_mem = '%dMB';\n"
                "Global work_mem'i büyütmek yerine sadece bu rol için artırın; değer sorgu başına birden çok kez ayrılabilir, bellek etkisini izleyin." % (role, mb))

    total = sum(s["total"] for s in A["slow"].values())
    if total:
        fp, s = max(A["slow"].items(), key=lambda kv: kv[1]["total"])
        share = 100.0 * s["total"] / total
        if share >= 25:
            add("UYARI", "Tek sorgu kalıbı yavaş sorgu süresinin %%%d'ini oluşturuyor" % share,
                "%d çalıştırma, toplam %s, ortalama %s: %s" % (s["n"], fmt_ms(s["total"]), fmt_ms(s["total"] / s["n"]), fp[:160]),
                "Bu sorguyu iyileştirmek en yüksek getiriyi sağlar:\n"
                "EXPLAIN (ANALYZE, BUFFERS) <örnek sorgu>;  -- Seq Scan, yanlış satır tahmini ve sort/hash diske taşmasına bakın.")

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
    sections = [("Özet", "<div class='kpis'>%s</div>" % kpis +
                 "<div class='grid2'>%s%s</div>" % (card("%s hata dağılımı" % per, chart),
                                                    card("%s yavaş sorgu, kilit ve bağlantı" % per, chart2)) +
                 "<div class='grid2' style='margin-top:16px'>%s%s</div>" % (
                     card("Log seviyeleri", donut), card("Veritabanına göre yavaş sorgu süresi", donut2)))]

    rc = collections.Counter(r[0] for r in recs)
    rec_html = ("<div class='kpis'>%s%s%s</div>" % (kpi("Kritik", rc["KRİTİK"], status(rc["KRİTİK"])),
                                                    kpi("Uyarı", rc["UYARI"], "org" if rc["UYARI"] else "grn"),
                                                    kpi("Öneri", rc["ÖNERİ"], "blu")) +
                ("".join(rec_card(*r) for r in recs) if recs else
                 "<div class='note' style='border-color:var(--grn)'>Loglarda aksiyon gerektiren bir bulgu yok.</div>") +
                "<p class='mut'>Öneriler log kanıtına dayanan başlangıç noktalarıdır; production'da uygulamadan önce test ortamında doğrulayın.</p>")
    sections.append(("Ne Yapmalı? (%d aksiyon)" % len(recs), rec_html))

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
    lq_total = sum(q["n"] for q in A["lockq"].values()) or 1
    lq_rows = [[databar(100.0 * q["n"] / lq_total, share_color(100.0 * q["n"] / lq_total), str(q["n"])),
                esc(", ".join("%s (%d)" % kv for kv in q["kinds"].most_common(2))),
                code(fp, 300),
                "".join(code(b, 200) + "<div class='mut'>%d kez</div>" % n for b, n in q["blockers"].most_common(2)) or "<span class='mut'>-</span>"]
               for fp, q in sorted(A["lockq"].items(), key=lambda kv: -kv[1]["n"])[:top]]
    sections.append(("Kilitler ve Deadlock'lar",
                     "<h3>En çok bekleyen sorgular ve onları bloklayanlar</h3>" +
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
    sections.append(("Checkpoint ve Vacuum Sağlığı", "<h3>Checkpoint</h3>" + ck_html +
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
                          "<code>ALTER ROLE \"%s\" SET work_mem = '%dMB';</code>" % (esc(role), mb) if len(sizes) >= 10
                          else "<span class='mut'>yeterli örnek yok</span>"])
    sections.append(("Temp Dosyalar ve work_mem",
                     "<h3>Rol bazında öneri</h3>" + table(["Rol", "Temp dosya", "Toplam", "%90'ı ≤", "Önerilen ayar"], role_rows) +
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
                     ("<h3>Kaba kuvvet (brute-force) şüphesi</h3>" +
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
