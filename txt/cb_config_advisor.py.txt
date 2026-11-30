#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Couchbase Konfigürasyon Danışmanı  (dba-toolkit)
=================================================
Couchbase Server 7.x kümesini REST API üzerinden okuyup en iyi uygulamalara
göre değerlendirir: node sağlığı, servis yerleşimi, memory quota, bucket
replika/doluluk, auto-failover, compaction, rack awareness, XDCR ve güvenlik.

* SALT-OKUNUR: sadece GET istekleri yapar. Hiçbir ayarı DEĞİŞTİRMEZ.
* Bağımlılık yok: Python 3.6+ standart kütüphane (urllib).
* Bir node üzerinde çalıştırılırsa o node'un OS ayarlarını da kontrol eder.
* Read-Only Admin rolü yeterlidir (güvenlik ayarları için Full Admin gerekebilir).

Kullanım:
  export CB_USERNAME=ro_admin; read -s CB_PASSWORD; export CB_PASSWORD
  python3 cb_config_advisor.py --url http://localhost:8091
  python3 cb_config_advisor.py --url https://cb1:18091 --cacert ca.pem --format html -o rapor.html
  python3 cb_config_advisor.py --dump-facts facts.json  /  --facts facts.json
"""
import argparse
import base64
import datetime
import getpass
import html
import json
import os
import ssl
import sys
import urllib.error
import urllib.request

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
# Couchbase veri toplama
# --------------------------------------------------------------------------- #
ENDPOINTS = {
    "pool": "/pools/default",
    "buckets": "/pools/default/buckets?skipMap=true",
    "autofailover": "/settings/autoFailover",
    "autocompaction": "/settings/autoCompaction",
    "indexes": "/settings/indexes",
    "server_groups": "/pools/default/serverGroups",
    "alerts": "/settings/alerts",
    "tasks": "/pools/default/tasks",
    "security": "/settings/security",
}


def collect(args):
    user = args.user or os.environ.get("CB_USERNAME") or input("Couchbase kullanıcı adı: ")
    pw = os.environ.get("CB_PASSWORD") or getpass.getpass("Couchbase şifresi: ")
    token = base64.b64encode(("%s:%s" % (user, pw)).encode("utf-8")).decode("ascii")
    ctx = None
    if args.url.startswith("https"):
        ctx = ssl.create_default_context(cafile=args.cacert) if args.cacert else ssl.create_default_context()
    facts = {"engine": "couchbase", "collected_at": datetime.datetime.now().isoformat(timespec="seconds"),
             "os": collect_os(), "errors": {}}
    for key, path in ENDPOINTS.items():
        req = urllib.request.Request(args.url.rstrip("/") + path)
        req.add_header("Authorization", "Basic " + token)
        try:
            resp = urllib.request.urlopen(req, timeout=20, context=ctx)
            facts[key] = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if key in ("pool", "buckets"):
                raise RuntimeError("%s -> HTTP %d (kullanıcı/şifre veya rol yetkisi?)" % (path, e.code))
            facts["errors"][key] = "HTTP %d" % e.code
        except (urllib.error.URLError, OSError) as e:
            raise RuntimeError("%s erişilemedi: %s" % (args.url, e))
    return facts


# --------------------------------------------------------------------------- #
# Couchbase analiz kuralları
# --------------------------------------------------------------------------- #
SERVICE_QUOTA = {"kv": "memoryQuota", "index": "indexMemoryQuota", "fts": "ftsMemoryQuota",
                 "cbas": "cbasMemoryQuota", "eventing": "eventingMemoryQuota"}


def analyze(facts, **_):
    fs = Findings()
    pool = facts.get("pool", {})
    nodes = pool.get("nodes", [])
    buckets = facts.get("buckets", []) or []
    active = [n for n in nodes if n.get("clusterMembership") == "active"]
    kv_nodes = [n for n in active if "kv" in n.get("services", [])]

    # --- Küme ve Node ------------------------------------------------------ #
    K = "Küme"
    for n in nodes:
        host = n.get("hostname", "?")
        if n.get("status") != "healthy":
            fs.add("KRİTİK", K, "node durumu: " + host, n.get("status"), "healthy",
                   "Node sağlıklı değil; failover veya warmup durumunu kontrol edin.")
        if n.get("clusterMembership") != "active":
            fs.add("KRİTİK", K, "üyelik: " + host, n.get("clusterMembership"), "active",
                   "Node kümede aktif değil (failover olmuş veya rebalance bekliyor).")
    if nodes and all(n.get("status") == "healthy" for n in nodes):
        fs.ok(K, "node durumu", "%d/%d healthy" % (len(nodes), len(nodes)))
    if len(active) < 3:
        fs.add("UYARI", K, "node sayısı", len(active), ">= 3",
               "Auto-failover ve güvenli replika dağılımı için en az 3 data node önerilir.")
    else:
        fs.ok(K, "node sayısı", len(active))
    if pool.get("balanced") is False:
        fs.add("UYARI", K, "balanced", "false", "true",
               "Küme dengesiz: vBucket'lar node'lara eşit dağılmamış. Uygun bakım penceresinde rebalance yapın.")
    versions = sorted(set(n.get("version", "?").split("-")[0] for n in nodes))
    if len(versions) > 1:
        fs.add("UYARI", K, "sürüm karışıklığı", ", ".join(versions), "tek sürüm",
               "Node'lar farklı sürümlerde: yarım kalmış rolling upgrade. Karışık sürümde yeni özellikler devre dışıdır.")
    elif versions:
        fs.ok(K, "sürüm", versions[0])

    # --- Kaynaklar --------------------------------------------------------- #
    Q = "Bellek ve Kaynak"
    for n in active:
        host = n.get("hostname", "?")
        total = n.get("memoryTotal") or (n.get("systemStats") or {}).get("mem_total") or 0
        if not total:
            continue
        quota_mb = sum(pool.get(SERVICE_QUOTA[s], 0) or 0 for s in n.get("services", []) if s in SERVICE_QUOTA)
        ratio = quota_mb * MB / float(total)
        if ratio > 0.9:
            fs.add("KRİTİK", Q, "servis quota toplamı: " + host, "%d MB (%%%d)" % (quota_mb, ratio * 100), "< %80 RAM",
                   "Node üzerindeki servislerin quota toplamı RAM'e çok yakın; OS, query ve index scan'leri için yer kalmıyor, OOM riski.")
        elif ratio > 0.8:
            fs.add("UYARI", Q, "servis quota toplamı: " + host, "%d MB (%%%d)" % (quota_mb, ratio * 100), "< %80 RAM",
                   "Couchbase, OS ve diğer süreçler için RAM'in en az %20'sinin boş bırakılmasını önerir.")
        else:
            fs.ok(Q, "servis quota toplamı: " + host, "%%%d" % (ratio * 100))
        ss = n.get("systemStats") or {}
        if ss.get("swap_used", 0) > 0 and ss.get("swap_total", 0) > 0:
            fs.add("UYARI", Q, "swap kullanımı: " + host, "%d MB" % (ss["swap_used"] / MB), "0",
                   "Swap kullanımı gecikme sıçramalarına neden olur. vm.swappiness=1 ve memory quota'ları kontrol edin.")
        free = n.get("memoryFree") or ss.get("mem_free")
        if free and free / float(total) < 0.1:
            fs.add("UYARI", Q, "boş RAM: " + host, "%%%d" % (100 * free / float(total)), "> %10",
                   "Node'da boş bellek çok az.")
        cpu = ss.get("cpu_utilization_rate")
        if cpu and cpu > 85:
            fs.add("UYARI", Q, "CPU: " + host, "%%%d" % cpu, "< %85", "Node CPU'su doygun.")

    # --- Servis yerleşimi (MDS) ------------------------------------------- #
    S = "Servis Yerleşimi"
    mixed = [n.get("hostname") for n in active
             if "kv" in n.get("services", []) and ({"index", "n1ql"} & set(n.get("services", [])))]
    if mixed and len(active) >= 3:
        fs.add("ÖNERİ", S, "Data + Index/Query aynı node'da", ", ".join(mixed[:5]) + ("..." if len(mixed) > 5 else ""),
               "ayrı node'lar (MDS)",
               "Kritik kümelerde Data servisini Index/Query'den ayırmak, ağır sorguların KV gecikmesini etkilemesini önler.")
    groups = (facts.get("server_groups") or {}).get("groups", [])
    if groups:
        if len(groups) == 1 and len(active) >= 3:
            fs.add("ÖNERİ", S, "server group (rack awareness)", "1 grup", ">= 2 grup",
                   "Tüm node'lar tek grupta: bir rack/AZ kaybında aktif ve replika kopya aynı yerde olabilir.")
        else:
            sizes = [len(g.get("nodes", [])) for g in groups]
            if len(set(sizes)) > 1:
                fs.add("UYARI", S, "server group dengesi", "/".join(map(str, sizes)), "eşit sayıda node",
                       "Gruplar arasında node sayısı farklıysa replikalar dengeli dağıtılamaz.")
            else:
                fs.ok(S, "server group", "%d grup × %d node" % (len(groups), sizes[0]))

    # --- Auto-failover ----------------------------------------------------- #
    A = "Yüksek Erişilebilirlik"
    af = facts.get("autofailover")
    if af:
        if not af.get("enabled"):
            fs.add("KRİTİK", A, "auto-failover", "kapalı", "açık (timeout 30-120 sn)",
                   "Bir node düştüğünde manuel müdahale gelene kadar o node'daki aktif vBucket'lar erişilemez.")
        else:
            t = af.get("timeout", 0)
            if t > 120:
                fs.add("ÖNERİ", A, "auto-failover timeout", "%d sn" % t, "30-120 sn",
                       "Uzun timeout, node kaybında kesinti süresini uzatır.")
            else:
                fs.ok(A, "auto-failover", "açık, %d sn" % t)
            if af.get("maxCount", 1) == 1 and len(active) >= 5:
                fs.add("ÖNERİ", A, "auto-failover maxCount", 1, "2-3 (replika sayısını aşmayacak şekilde)",
                       "Büyük kümelerde art arda ikinci bir node kaybı otomatik karşılanmaz.")
            if af.get("count", 0) > 0:
                fs.add("UYARI", A, "auto-failover sayacı", af.get("count"), 0,
                       "Daha önce otomatik failover olmuş ve sayaç sıfırlanmamış; maxCount'a ulaşılırsa sonraki failover gerçekleşmez.")

    # --- Bucket'lar -------------------------------------------------------- #
    B = "Bucket"
    for b in buckets:
        name = b.get("name", "?")
        btype = b.get("bucketType")
        rep = b.get("replicaNumber", 0)
        if btype != "memcached":
            if rep == 0:
                fs.add("KRİTİK", B, name + ": replica", 0, ">= 1",
                       "Replikasız bucket'ta tek node kaybı VERİ KAYBI demektir.")
            elif kv_nodes and rep >= len(kv_nodes):
                fs.add("UYARI", B, name + ": replica", rep, "< %d" % len(kv_nodes),
                       "Replika sayısı data node sayısına eşit/büyük; tüm replikalar yerleştirilemez.")
            else:
                fs.ok(B, name + ": replica", rep)
        qp = (b.get("basicStats") or {}).get("quotaPercentUsed")
        if qp is not None:
            if qp > 95:
                fs.add("KRİTİK", B, name + ": quota kullanımı", "%%%d" % qp, "< %85",
                       "Bucket quota'sı dolmak üzere: ejection yoğunlaşır, Temp OOM ve istemci hataları başlar.")
            elif qp > 85:
                fs.add("UYARI", B, name + ": quota kullanımı", "%%%d" % qp, "< %85",
                       "High water mark'a yaklaşıldı; resident ratio düşüp okumalar diske gidebilir.")
        cm = b.get("compressionMode")
        if btype == "membase" and cm == "off":
            fs.add("ÖNERİ", B, name + ": compression", "off", "passive",
                   "Sıkıştırma bellek ve diskte yer kazandırır; passive mod ek CPU maliyeti düşüktür.")
        if btype == "membase" and b.get("storageBackend") == "couchstore":
            disk = (b.get("basicStats") or {}).get("diskUsed", 0)
            if disk > 1024 * GB:
                fs.add("ÖNERİ", B, name + ": storage backend", "couchstore", "magma",
                       "1TB+ veri için Magma daha düşük bellek oranı ve daha iyi yazma performansı sunar (bucket yeniden oluşturma/geçiş gerektirir).")

    # --- Compaction -------------------------------------------------------- #
    CP = "Compaction"
    acs = (facts.get("autocompaction") or {}).get("autoCompactionSettings") or {}
    dbf = (acs.get("databaseFragmentationThreshold") or {}).get("percentage")
    if acs:
        if dbf in (None, "undefined"):
            fs.add("ÖNERİ", CP, "veritabanı fragmentasyon eşiği", "tanımsız", "%30",
                   "Eşik yoksa couchstore dosyaları kontrolsüz büyür.")
        elif isinstance(dbf, (int, float)) and dbf > 50:
            fs.add("ÖNERİ", CP, "veritabanı fragmentasyon eşiği", "%%%d" % dbf, "%30",
                   "Yüksek eşik disk kullanımını ikiye katlayabilir.")
        else:
            fs.ok(CP, "fragmentasyon eşiği", "%%%s" % dbf)

    # --- Index ------------------------------------------------------------- #
    IX = "Index"
    ix = facts.get("indexes") or {}
    index_nodes = [n for n in active if "index" in n.get("services", [])]
    if ix.get("storageMode") == "memory_optimized":
        fs.add("ÖNERİ", IX, "index storage mode", "memory_optimized", "plasma (veya bilinçli karar)",
               "Memory-optimized index'ler quota dolunca mutasyon almayı durdurur; index quota'sını yakından izleyin.")
    elif ix.get("storageMode"):
        fs.ok(IX, "index storage mode", ix.get("storageMode"))
    if len(index_nodes) >= 2 and ix.get("numReplica", 0) == 0:
        fs.add("ÖNERİ", IX, "varsayılan index replica", 0, 1,
               "%d index node var ama varsayılan replika 0; index node kaybında sorgular hata verir." % len(index_nodes))
    elif len(index_nodes) == 1:
        fs.add("UYARI", IX, "index node sayısı", 1, ">= 2",
               "Tek index node tek hata noktasıdır.")

    # --- Operasyon --------------------------------------------------------- #
    OP = "Operasyon"
    for t in facts.get("tasks") or []:
        if t.get("type") == "rebalance" and t.get("status") == "running":
            fs.add("ÖNERİ", OP, "rebalance", "çalışıyor", "-", "Şu anda rebalance devam ediyor; ölçümler geçici olarak etkilenmiş olabilir.")
        if t.get("type") == "xdcr":
            label = "%s → %s" % (t.get("source", "?"), (t.get("target", "?") or "?").split("/")[-1])
            if t.get("status") == "paused":
                fs.add("UYARI", OP, "XDCR " + label, "paused", "running",
                       "Replikasyon duraklatılmış; hedef küme güncel değil.")
            if t.get("errors"):
                fs.add("UYARI", OP, "XDCR " + label, "%d hata" % len(t["errors"]), "0",
                       "XDCR hataları var: " + str(t["errors"][0])[:150])
    alerts = facts.get("alerts")
    if alerts is not None:
        if not alerts.get("enabled"):
            fs.add("ÖNERİ", OP, "e-posta alertleri", "kapalı", "açık",
                   "Auto-failover, disk dolması gibi olaylar için yerleşik alert'ler kimseye ulaşmıyor (Prometheus alert'leri varsa bilinçli karar olabilir).")
        else:
            fs.ok(OP, "e-posta alertleri", "açık")

    # --- Güvenlik ---------------------------------------------------------- #
    SC = "Güvenlik"
    sec = facts.get("security")
    if sec:
        tls = sec.get("tlsMinVersion")
        if tls and tls in ("tlsv1", "tlsv1.1"):
            fs.add("UYARI", SC, "tlsMinVersion", tls, "tlsv1.2",
                   "TLS 1.0/1.1 güvensiz kabul edilir.")
        elif tls:
            fs.ok(SC, "tlsMinVersion", tls)
        if sec.get("disableUIOverHttp") is False:
            fs.add("ÖNERİ", SC, "UI over HTTP", "açık", "kapalı (sadece HTTPS 18091)",
                   "Web konsolu girişleri şifresiz HTTP üzerinden yapılabiliyor.")
    elif "security" in facts.get("errors", {}):
        fs.add("ÖNERİ", SC, "güvenlik ayarları", "okunamadı (%s)" % facts["errors"]["security"], "-",
               "Kullanıcının /settings/security okuma yetkisi yok; bu kontroller atlandı.")

    os_checks(fs, facts.get("os", {}), "Couchbase")

    meta = [("Küme", pool.get("clusterName") or "?"),
            ("Sürüm", ", ".join(versions) or "?"),
            ("Node", "%d aktif / %d toplam" % (len(active), len(nodes))),
            ("Bucket", len(buckets)),
            ("Data quota", "%s MB" % pool.get("memoryQuota", "?")),
            ("Index quota", "%s MB" % pool.get("indexMemoryQuota", "?")),
            ("Toplanma zamanı", facts.get("collected_at", "?"))]
    return fs, meta


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Couchbase konfigürasyon danışmanı (salt-okunur)")
    ap.add_argument("--url", default="http://localhost:8091", help="herhangi bir node'un adresi")
    ap.add_argument("--user", help="varsayılan: CB_USERNAME ortam değişkeni")
    ap.add_argument("--cacert", help="HTTPS için kurum CA sertifikası (pem)")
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

    fs, meta = analyze(facts)
    title = "Couchbase Konfigürasyon Raporu"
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
