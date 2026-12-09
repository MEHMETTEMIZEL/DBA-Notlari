#!/usr/bin/env python3
"""Grafana dashboard JSON üreticisi (sadece standart kütüphane).

Kullanım:  python3 tools/build_dashboards.py
Çıktı:     grafana/dashboards/*.json

JSON'ları elle düzenlemek yerine bu dosyayı düzenleyip yeniden üretin; böylece
tüm dashboard'lar aynı yapıda ve tutarlı kalır.

Label modeli (Prometheus target label'ları):
  cluster, role (db|haproxy|...), env (prod|test|...), os (linux|windows),
  db_type (postgres|mysql|mongodb|couchbase), exporter (postgres|node|systemd|process|...),
  host (IP), instance (IP:port), job
Dashboard değişken zinciri:  job -> cluster -> instance -> host -> database
  * DB metrikleri  job/cluster/instance ile filtrelenir
  * OS, systemd, process ve Patroni metrikleri host ile eşleşir (job'ları farklıdır)
  * HAProxy metrikleri cluster + role="haproxy" ile eşleşir
"""
import json
import os
import sys

DS = {"type": "prometheus", "uid": "${datasource}"}
RATE = "$__rate_interval"
SUBS_COMMON = {
    "@T": 'job=~"$job", cluster=~"$cluster", instance=~"$instance"',
    "@H": 'host=~"$host"',
    "@HA": 'cluster=~"$cluster", role="haproxy"',
}


# --------------------------------------------------------------------------- #
# Yardımcılar
# --------------------------------------------------------------------------- #
def steps(*pairs):
    """steps(("green", None), ("red", 80)) -> Grafana threshold yapısı."""
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in pairs]}


def vmap(mapping):
    """{0: ("DOWN", "red"), 1: ("UP", "green")} -> Grafana value mapping."""
    opts = {}
    for i, (val, (text, color)) in enumerate(mapping.items()):
        opts[str(val)] = {"text": text, "color": color, "index": i}
    return [{"type": "value", "options": opts}]


UP_MAP = vmap({0: ("DOWN", "red"), 1: ("UP", "green")})
RUN_MAP = vmap({0: ("DURDU", "red"), 1: ("ÇALIŞIYOR", "green")})
ACTIVE_MAP = vmap({0: ("PASİF", "red"), 1: ("AKTİF", "green")})
TH_UP = steps(("red", None), ("green", 1))
TH_PCT = steps(("green", None), ("orange", 70), ("red", 85))
TH_PCT_DISK = steps(("green", None), ("orange", 80), ("red", 90))
TH_ZERO_BAD = steps(("green", None), ("red", 1))


class Board:
    def __init__(self, uid, title, tags, description, subs=None):
        self.uid, self.title, self.tags, self.description = uid, title, tags, description
        self.subs = dict(SUBS_COMMON)
        self.subs.update(subs or {})
        self.panels, self.variables, self.links = [], [], []
        self.x = self.y = self.row_h = 0
        self._id = 0

    # --- yerleşim ---------------------------------------------------------- #
    def _nid(self):
        self._id += 1
        return self._id

    def _newline(self):
        if self.x > 0:
            self.y += self.row_h
        self.x = self.row_h = 0

    def _place(self, w, h):
        if self.x + w > 24:
            self._newline()
        pos = {"h": h, "w": w, "x": self.x, "y": self.y}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def _expr(self, e):
        # Uzun anahtarlar önce (@HA, @H'den önce açılmalı)
        for k in sorted(self.subs, key=len, reverse=True):
            e = e.replace(k, self.subs[k])
        return e.replace("[RATE]", "[" + RATE + "]")

    def _targets(self, targets, instant=False, fmt=None):
        out = []
        for i, t in enumerate(targets):
            expr, legend = (t, "") if isinstance(t, str) else t
            q = {"datasource": DS, "expr": self._expr(expr), "legendFormat": legend,
                 "refId": chr(65 + i), "range": not instant, "instant": instant}
            if fmt:
                q["format"] = fmt
            out.append(q)
        return out

    # --- paneller ---------------------------------------------------------- #
    def row(self, title):
        self._newline()
        self.panels.append({"type": "row", "title": title, "collapsed": False, "id": self._nid(), "panels": [],
                            "gridPos": {"h": 1, "w": 24, "x": 0, "y": self.y}})
        self.y += 1

    def text(self, content, w=24, h=3):
        self.panels.append({"type": "text", "title": "", "id": self._nid(), "gridPos": self._place(w, h),
                            "options": {"mode": "markdown", "content": content}})

    def stat(self, title, expr, unit="short", w=4, h=4, desc="", th=None, mappings=None, decimals=None,
             color_mode="background", legend="", graph=True, text_mode="auto"):
        targets = expr if isinstance(expr, list) else [(expr, legend)]
        self.panels.append({
            "type": "stat", "title": title, "description": desc, "id": self._nid(), "datasource": DS,
            "gridPos": self._place(w, h), "targets": self._targets(targets),
            "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "mappings": mappings or [],
                                         "thresholds": th or steps(("blue", None)), "color": {"mode": "thresholds"}},
                            "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": color_mode, "graphMode": "area" if graph else "none",
                        "textMode": text_mode, "justifyMode": "auto", "orientation": "auto", "wideLayout": True},
        })

    def ts(self, title, targets, unit="short", w=12, h=8, desc="", th=None, minv=None, maxv=None,
           stack=False, fill=12, bars=False):
        custom = {"drawStyle": "bars" if bars else "line", "lineWidth": 2, "fillOpacity": fill,
                  "gradientMode": "opacity", "showPoints": "never", "spanNulls": True, "lineInterpolation": "smooth",
                  "stacking": {"mode": "normal" if stack else "none", "group": "A"},
                  "thresholdsStyle": {"mode": "dashed" if th else "off"}}
        self.panels.append({
            "type": "timeseries", "title": title, "description": desc, "id": self._nid(), "datasource": DS,
            "gridPos": self._place(w, h), "targets": self._targets(targets),
            "fieldConfig": {"defaults": {"unit": unit, "min": minv, "max": maxv, "custom": custom,
                                         "thresholds": th or steps(("green", None)),
                                         "color": {"mode": "palette-classic"}}, "overrides": []},
            "options": {"legend": {"displayMode": "table", "placement": "bottom",
                                   "calcs": ["lastNotNull", "max", "mean"], "showLegend": True},
                        "tooltip": {"mode": "multi", "sort": "desc"}},
        })

    def timeline(self, title, expr, legend, w=24, h=8, desc="", mappings=None, th=None):
        """Durumların zaman içindeki değişimi (servis ne zaman düştü/kalktı)."""
        self.panels.append({
            "type": "state-timeline", "title": title, "description": desc, "id": self._nid(), "datasource": DS,
            "gridPos": self._place(w, h),
            "targets": self._targets(expr if isinstance(expr, list) else [(expr, legend)]),
            "fieldConfig": {"defaults": {"mappings": mappings or [], "thresholds": th or steps(("green", None)),
                                         "color": {"mode": "thresholds"},
                                         "custom": {"fillOpacity": 85, "lineWidth": 0, "spanNulls": False}},
                            "overrides": []},
            "options": {"showValue": "never", "mergeValues": True, "alignValue": "center", "rowHeight": 0.85,
                        "legend": {"showLegend": True, "displayMode": "list", "placement": "bottom"},
                        "tooltip": {"mode": "single", "sort": "none"}},
        })

    def bars(self, title, expr, legend, unit="short", w=12, h=9, desc="", th=None, maxv=None):
        self.panels.append({
            "type": "bargauge", "title": title, "description": desc, "id": self._nid(), "datasource": DS,
            "gridPos": self._place(w, h), "targets": self._targets([(expr, legend)], instant=True),
            "fieldConfig": {"defaults": {"unit": unit, "min": 0, "max": maxv,
                                         "thresholds": th or steps(("green", None)),
                                         "color": {"mode": "thresholds"}}, "overrides": []},
            "options": {"orientation": "horizontal", "displayMode": "gradient", "showUnfilled": True,
                        "valueMode": "color", "namePlacement": "left", "sizing": "auto",
                        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
        })

    def table(self, title, queries, labels, w=24, h=9, desc="", cols=None, sort=None):
        """queries: [(ifade, sütun adı)], labels: gösterilecek label'lar (sırayla)
        cols: {sütun adı: {"unit":..., "th":..., "map":..., "decimals":..}}"""
        cols = cols or {}
        targets = self._targets([q for q, _ in queries], instant=True, fmt="table")
        single = len(queries) == 1
        rename, keep = {}, list(labels)
        for i, (_, name) in enumerate(queries):
            src = "Value" if single else "Value #%s" % chr(65 + i)
            rename[src] = name
            keep.append(src)
        transformations = ([] if single else [{"id": "merge", "options": {}}]) + [
            {"id": "filterFieldsByName", "options": {"include": {"names": keep}}},
            {"id": "organize", "options": {"renameByName": rename,
                                           "indexByName": {n: i for i, n in enumerate(keep)}}}]
        if sort:
            transformations.append({"id": "sortBy", "options": {"sort": [{"field": sort[0], "desc": sort[1]}]}})
        overrides = []
        for name, c in cols.items():
            props = []
            if "unit" in c:
                props.append({"id": "unit", "value": c["unit"]})
            if "decimals" in c:
                props.append({"id": "decimals", "value": c["decimals"]})
            if "th" in c:
                props.append({"id": "thresholds", "value": c["th"]})
            if "map" in c:
                props.append({"id": "mappings", "value": c["map"]})
            if "th" in c or "map" in c:
                props.append({"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "gradient"}})
                props.append({"id": "color", "value": {"mode": "thresholds"}})
            overrides.append({"matcher": {"id": "byName", "options": name}, "properties": props})
        self.panels.append({
            "type": "table", "title": title, "description": desc, "id": self._nid(), "datasource": DS,
            "gridPos": self._place(w, h), "targets": targets, "transformations": transformations,
            "fieldConfig": {"defaults": {"custom": {"align": "auto", "filterable": True,
                                                    "cellOptions": {"type": "auto"}}},
                            "overrides": overrides},
            "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
        })

    # --- değişkenler ------------------------------------------------------- #
    def var_datasource(self):
        self.variables.append({"name": "datasource", "label": "Veri kaynağı", "type": "datasource",
                               "query": "prometheus", "current": {}, "hide": 0, "refresh": 1, "regex": "",
                               "options": [], "includeAll": False, "multi": False})

    def var_query(self, name, label, query, regex="", multi=True, include_all=True, default=None):
        """'All' seçildiğinde allValue KULLANILMAZ: Grafana değişkenin kendi listesini (h1|h2|...) gönderir.
        Böylece host=All yalnızca seçili job/cluster'a ait host'ları kapsar, Prometheus'taki tüm host'ları değil."""
        if default:
            current = {"selected": True, "text": default, "value": default}
        elif include_all:
            current = {"selected": True, "text": ["All"], "value": ["$__all"]}
        else:
            current = {}
        self.variables.append({
            "name": name, "label": label, "type": "query", "datasource": DS,
            "query": {"query": query, "refId": "PrometheusVariableQueryEditor-VariableQuery", "qryType": 1},
            "definition": query, "regex": regex, "refresh": 2, "sort": 1, "hide": 0,
            "includeAll": include_all, "multi": multi, "allValue": None,
            "current": current, "options": []})

    def chain(self, up_metric, db_query=None, db_label=None, job_regex="", default_job=None):
        """Standart zincir: job -> cluster -> instance -> host -> database
        job tek seçimli ve varsayılan değerle açılır (örn. mysql)."""
        self.var_datasource()
        self.var_query("job", "Job", "label_values(%s, job)" % up_metric, regex=job_regex,
                       multi=False, include_all=False, default=default_job)
        self.var_query("cluster", "Cluster", 'label_values(%s{job=~"$job"}, cluster)' % up_metric)
        self.var_query("instance", "Instance", 'label_values(%s{job=~"$job", cluster=~"$cluster"}, instance)' % up_metric)
        self.var_query("host", "Host", 'label_values(%s{job=~"$job", cluster=~"$cluster", instance=~"$instance"}, host)' % up_metric)
        if db_query:
            self.var_query("database", "Database", "label_values(%s, %s)" % (db_query, db_label),
                           regex="/^(?!template).*/" if db_label == "datname" else "")

    def dump(self, path):
        board = {
            "id": None, "uid": self.uid, "title": self.title, "tags": self.tags, "description": self.description,
            "editable": True, "graphTooltip": 1, "schemaVersion": 39, "version": 1, "timezone": "browser",
            "refresh": "1m", "time": {"from": "now-6h", "to": "now"}, "liveNow": False,
            "annotations": {"list": [{"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
                                      "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
                                      "name": "Annotations & Alerts", "type": "dashboard"}]},
            "links": [{"title": "DBA Dashboard'ları", "type": "dashboards", "tags": ["dba-toolkit"],
                       "asDropdown": True, "includeVars": True, "keepTime": True}],
            "templating": {"list": self.variables}, "panels": self.panels,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(board, f, ensure_ascii=False, indent=2)
            f.write("\n")


# --------------------------------------------------------------------------- #
# Ortak satırlar: OS, servis, HAProxy, Patroni
# --------------------------------------------------------------------------- #
FS_FILTER = 'fstype!~"tmpfs|overlay|squashfs|devtmpfs|nsfs|ramfs|autofs"'
DISK_FILTER = 'device!~"loop.*|ram.*|sr.*|fd.*"'
NET_FILTER = 'device!~"lo|veth.*|docker.*|br-.*|virbr.*|cali.*|flannel.*|cni.*"'


def os_rows(b):
    FS = FS_FILTER
    b.row("İşletim Sistemi — seçili job/cluster'daki host'lar (node / windows exporter)")
    b.table("Host özeti",
            [("max by (host) (time() - node_boot_time_seconds{@H})", "Uptime"),
             ('count by (host) (node_cpu_seconds_total{@H, mode="idle"})', "Çekirdek"),
             ("max by (host) (node_memory_MemTotal_bytes{@H})", "RAM"),
             ('100 * (1 - avg by (host) (rate(node_cpu_seconds_total{@H, mode="idle"}[5m])))', "CPU %"),
             ('100 * avg by (host) (rate(node_cpu_seconds_total{@H, mode="iowait"}[5m]))', "iowait %"),
             ("100 * max by (host) (1 - node_memory_MemAvailable_bytes{@H} / node_memory_MemTotal_bytes{@H})", "RAM %"),
             ("max by (host) (node_memory_SwapTotal_bytes{@H} - node_memory_SwapFree_bytes{@H})", "Swap kullanılan"),
             ('max by (host) (node_load5{@H}) / count by (host) (node_cpu_seconds_total{@H, mode="idle"})', "Load5 / çekirdek"),
             ("max by (host) (100 * (1 - node_filesystem_avail_bytes{@H, " + FS + "} / node_filesystem_size_bytes{@H, " + FS + "}))", "En dolu disk %")],
            ["host"], h=7, sort=("CPU %", True),
            cols={"Uptime": {"unit": "s", "th": steps(("red", None), ("orange", 3600), ("green", 86400))},
                  "RAM": {"unit": "bytes"},
                  "CPU %": {"unit": "percent", "decimals": 0, "th": TH_PCT},
                  "iowait %": {"unit": "percent", "decimals": 1, "th": steps(("green", None), ("orange", 10), ("red", 25))},
                  "RAM %": {"unit": "percent", "decimals": 0, "th": steps(("green", None), ("orange", 85), ("red", 95))},
                  "Swap kullanılan": {"unit": "bytes", "th": steps(("green", None), ("orange", 268435456), ("red", 1073741824))},
                  "Load5 / çekirdek": {"decimals": 2, "th": steps(("green", None), ("orange", 1), ("red", 2))},
                  "En dolu disk %": {"unit": "percent", "decimals": 0, "th": TH_PCT_DISK}},
            desc="Sadece seçili job/cluster/instance'a ait host'lar. Renkler: yeşil normal, turuncu dikkat, kırmızı müdahale.")

    b.ts("CPU kullanımı (%)",
         [('100 * (1 - avg by (host) (rate(node_cpu_seconds_total{@H, mode="idle"}[RATE])))'
           ' or 100 * (1 - avg by (host) (rate(windows_cpu_time_total{@H, mode="idle"}[RATE])))', "{{host}}")],
         unit="percent", w=8, maxv=100, th=steps(("green", None), ("red", 85)))
    b.ts("CPU iowait / steal / system (%)",
         [('100 * avg by (host, mode) (rate(node_cpu_seconds_total{@H, mode=~"iowait|steal|system"}[RATE]))', "{{host}} {{mode}}")],
         unit="percent", w=8,
         desc="iowait: CPU diski bekliyor. steal: sanallaştırma katmanı CPU'yu başka VM'e veriyor. system: çekirdek yükü.")
    b.ts("Load5 / çekirdek",
         [('node_load5{@H} / on (host) group_left count by (host) (node_cpu_seconds_total{@H, mode="idle"})', "{{host}}")],
         w=8, th=steps(("green", None), ("red", 1)),
         desc="1 üzerinde kalıcı değer: çalışmayı bekleyen iş kuyruğu (CPU veya I/O doygunluğu).")
    b.ts("RAM kullanımı (%)",
         [("100 * (1 - node_memory_MemAvailable_bytes{@H} / node_memory_MemTotal_bytes{@H})"
           " or 100 * (1 - windows_os_physical_memory_free_bytes{@H} / windows_cs_physical_memory_bytes{@H})", "{{host}}")],
         unit="percent", w=8, maxv=100, th=steps(("green", None), ("red", 90)))
    b.ts("Bellek dağılımı",
         [("node_memory_MemTotal_bytes{@H} - node_memory_MemAvailable_bytes{@H}", "{{host}} kullanılan"),
          ("node_memory_Cached_bytes{@H} + node_memory_Buffers_bytes{@H}", "{{host}} page cache"),
          ("node_memory_Dirty_bytes{@H}", "{{host}} dirty")], unit="bytes", w=8,
         desc="DB sunucularında page cache'in büyük olması normaldir ve iyidir; okumaları hızlandırır.")
    b.ts("Swap kullanımı ve swap trafiği",
         [("node_memory_SwapTotal_bytes{@H} - node_memory_SwapFree_bytes{@H}", "{{host}} kullanılan"),
          ("rate(node_vmstat_pswpin{@H}[RATE]) + rate(node_vmstat_pswpout{@H}[RATE])", "{{host}} sayfa/sn")],
         w=8, th=steps(("green", None), ("red", 1)),
         desc="Kullanılan swap'tan çok swap TRAFİĞİ önemlidir: sayfa/sn > 0 sürekli ise bellek yetersiz.")

    b.ts("Disk doluluğu (%)",
         [("100 * (1 - node_filesystem_avail_bytes{@H, " + FS + "} / node_filesystem_size_bytes{@H, " + FS + "})", "{{host}} {{mountpoint}}"),
          ('100 * (1 - windows_logical_disk_free_bytes{@H, volume!~"HarddiskVolume.*"} / windows_logical_disk_size_bytes{@H, volume!~"HarddiskVolume.*"})', "{{host}} {{volume}}")],
         unit="percent", w=12, maxv=100, th=steps(("green", None), ("orange", 80), ("red", 90)))
    b.ts("24 saat sonra tahmini boş alan",
         [("predict_linear(node_filesystem_avail_bytes{@H, " + FS + "}[6h], 86400)", "{{host}} {{mountpoint}}")],
         unit="bytes", w=12, th=steps(("red", None), ("green", 1)),
         desc="Son 6 saatin eğilimiyle 24 saat sonrası. Kesikli çizginin (0) altına inen mount point dolacak.")
    b.ts("Disk gecikmesi (ms)",
         [("1000 * rate(node_disk_read_time_seconds_total{@H, " + DISK_FILTER + "}[RATE])"
           " / clamp_min(rate(node_disk_reads_completed_total{@H, " + DISK_FILTER + "}[RATE]), 0.001)", "{{host}} {{device}} okuma"),
          ("1000 * rate(node_disk_write_time_seconds_total{@H, " + DISK_FILTER + "}[RATE])"
           " / clamp_min(rate(node_disk_writes_completed_total{@H, " + DISK_FILTER + "}[RATE]), 0.001)", "{{host}} {{device}} yazma")],
         unit="ms", w=12, th=steps(("green", None), ("orange", 10), ("red", 50)),
         desc="Veritabanı için en kritik disk metriği. SSD'de yazma gecikmesi > 5-10 ms: commit ve checkpoint yavaşlar.")
    b.ts("Disk meşguliyeti (%util)",
         [("100 * rate(node_disk_io_time_seconds_total{@H, " + DISK_FILTER + "}[RATE])", "{{host}} {{device}}")],
         unit="percent", w=12, maxv=100, th=steps(("green", None), ("red", 90)),
         desc="Diskin en az bir I/O ile meşgul olduğu zaman oranı. Tek kafalı HDD'de %100 doygunluktur; "
              "SSD/NVMe ve SAN paralel çalıştığı için %100 util tek başına doygunluk demek değildir. "
              "Asıl gösterge disk gecikmesidir: util yüksek ama gecikme düşükse sorun yok.")
    b.ts("Disk okuma / yazma (bayt/sn)",
         [("rate(node_disk_read_bytes_total{@H, " + DISK_FILTER + "}[RATE])", "{{host}} {{device}} okuma"),
          ("rate(node_disk_written_bytes_total{@H, " + DISK_FILTER + "}[RATE])", "{{host}} {{device}} yazma")],
         unit="Bps", w=12)
    b.ts("Disk IOPS",
         [("rate(node_disk_reads_completed_total{@H, " + DISK_FILTER + "}[RATE])", "{{host}} {{device}} okuma"),
          ("rate(node_disk_writes_completed_total{@H, " + DISK_FILTER + "}[RATE])", "{{host}} {{device}} yazma")],
         unit="iops", w=12)
    b.ts("Ağ trafiği",
         [("rate(node_network_receive_bytes_total{@H, " + NET_FILTER + "}[RATE])", "{{host}} {{device}} gelen"),
          ("rate(node_network_transmit_bytes_total{@H, " + NET_FILTER + "}[RATE])", "{{host}} {{device}} giden")],
         unit="Bps", w=12)
    b.ts("Ağ hataları ve TCP",
         [("rate(node_network_receive_errs_total{@H, " + NET_FILTER + "}[RATE]) + rate(node_network_transmit_errs_total{@H, " + NET_FILTER + "}[RATE])", "{{host}} {{device}} hata/sn"),
          ("rate(node_netstat_TcpExt_ListenOverflows{@H}[RATE])", "{{host}} listen overflow/sn"),
          ("rate(node_netstat_Tcp_RetransSegs{@H}[RATE])", "{{host}} retransmit/sn")],
         unit="ops", w=12,
         desc="Listen overflow: bağlantı kuyruğu taşıyor. Retransmit artışı: ağ kaybı veya tıkanıklık.")


def sd(metric, matchers, fn="%s"):
    """systemd serisini seçili host'larla eşleştirir; fn seçiciye uygulanır (örn. "changes(%s[24h])").
    Eşleşme sırası: host label'ı (IP veya IP:port), yoksa instance'ın IP kısmı.
    Not: (a or b)[24h] geçersiz PromQL olduğundan aralık fonksiyonu seçicinin içine uygulanır."""
    sel_host = '%s{host=~"($host)(:[0-9]+)?", %s}' % (metric, matchers)
    sel_inst = '%s{instance=~"($host)(:[0-9]+)?", %s}' % (metric, matchers)
    by_host = 'label_replace(%s, "host", "$1", "host", "([^:]+).*")' % (fn % sel_host)
    by_inst = 'label_replace(%s, "host", "$1", "instance", "([^:]+).*")' % (fn % sel_inst)
    return "(%s or %s)" % (by_host, by_inst)


def service_rows(b, unit_re, proc_re, proc_desc="Ani artış: bağlantı veya iş yükü fırtınası."):
    units = unit_re + "|.*exporter.*"
    UN = 'name=~"' + units + '"'
    ACTIVE = "max by (host, name) (%s or %s)" % (sd("systemd_unit_state", UN + ', state="active"'),
                                                sd("node_systemd_unit_state", UN + ', state="active"'))
    START = "max by (host, name) (%s > 0 or %s > 0)" % (sd("systemd_unit_start_time_seconds", UN),
                                                         sd("systemd_unit_active_enter_time_seconds", UN))
    # systemd_service_restart_total sadece --systemd.collector.enable-restart-count ile gelir;
    # yoksa başlangıç zamanının değişme sayısı restart sayısıdır.
    def restarts(rng):
        return "(max by (host, name) (%s) or max by (host, name) (%s))" % (
            sd("systemd_service_restart_total", UN, "increase(%s[" + rng + "])"),
            sd("systemd_unit_start_time_seconds", UN, "changes(%s[" + rng + "])"))

    b.row("Servisler — systemd (veritabanı ve exporter servisleri)")
    b.table("Exporter kapsamı — seçili host'larda hangi exporter'lar var?",
            [('max by (host, exporter, job) (label_replace(up{host=~"($host)(:[0-9]+)?"}, "host", "$1", "host", "([^:]+).*")'
              ' or label_replace(up{instance=~"($host):.*"}, "host", "$1", "instance", "([^:]+):.*"))', "Durum")],
            ["host", "exporter", "job"], w=24, h=6, sort=("Durum", False),
            cols={"Durum": {"map": UP_MAP, "th": TH_UP}},
            desc="Bir host için 'systemd' satırı yoksa o host'ta systemd exporter kurulu değil veya Prometheus'ta tanımlı değil; "
                 "aşağıdaki systemd panelleri o host için boş kalır. Çözüm: systemd_exporter kurmak ya da node_exporter'ı --collector.systemd ile çalıştırmak.")
    first_sd = len(b.panels)
    b.table("Servis tablosu",
            [(ACTIVE, "Durum"),
             ("time() - " + START, "Çalışma süresi"),
             (restarts("24h"), "Restart (24 sa)"),
             ("max by (host, name) (" + sd("systemd_unit_tasks_current", UN) + ")", "Task"),
             ("100 * max by (host, name) (" + sd("systemd_unit_tasks_current", UN) + ") / max by (host, name) (" + sd("systemd_unit_tasks_max", UN) + " < 1e9)", "Task limiti %")],
            ["host", "name"], w=16, h=9, sort=("Durum", False),
            cols={"Durum": {"map": vmap({0: ("DURDU", "red"), 1: ("ÇALIŞIYOR", "green")}), "th": TH_UP},
                  "Çalışma süresi": {"unit": "s", "th": steps(("red", None), ("orange", 3600), ("green", 86400))},
                  "Restart (24 sa)": {"decimals": 0, "th": TH_ZERO_BAD},
                  "Task limiti %": {"unit": "percent", "decimals": 0, "th": TH_PCT}},
            desc="Çalışma süresi kısa olan servis yakın zamanda yeniden başlamış demektir. Restart (24 sa) > 0: çökme / OOM / health check.")
    b.table("Failed unit'ler (host'taki tümü)",
            [("max by (host, name) ((%s == 1) or (%s == 1))" % (sd("systemd_unit_state", 'state="failed"'),
                                                               sd("node_systemd_unit_state", 'state="failed"')), "Durum")],
            ["host", "name"], w=8, h=9, cols={"Durum": {"map": vmap({1: ("FAILED", "red")}), "th": steps(("red", None))}},
            desc="Boş tablo iyidir. Doluysa: systemctl status <unit> ve journalctl -u <unit>.")
    # Kesinti görünümü: sadece DB servisleri (exporter'lar kapsam tablosunda) ve sadece
    # seçili aralıkta en az bir kez duran servisler. Hep yeşil yüzlerce satır yerine sorun olan satırlar.
    UDB = 'name=~"' + unit_re + '"'
    ACTIVE_DB = "max by (host, name) (%s or %s)" % (sd("systemd_unit_state", UDB + ', state="active"'),
                                                    sd("node_systemd_unit_state", UDB + ', state="active"'))
    b.timeline("Servis kesintileri — seçili aralıkta en az bir kez duran veritabanı servisleri",
               ACTIVE_DB + " and on (host, name) (min_over_time((" + ACTIVE_DB + ")[$__range:1m] @ end()) == 0)",
               "{{host}} · {{name}}", h=6,
               mappings=vmap({0: ("DURDU", "red"), 1: ("ÇALIŞIYOR", "green")}), th=TH_UP)
    outage = b.panels[-1]
    b.ts("Servis restart'ları", [(restarts("$__rate_interval"), "{{host}} {{name}}")],
         w=12, h=7, bars=True, th=TH_ZERO_BAD)
    b.ts("Servis çalışma süresi (düşüş = restart)", [("time() - " + START, "{{host}} {{name}}")],
         unit="s", w=12, h=7, desc="Testere dişi gibi sıfıra düşen çizgi servisin yeniden başladığı anı gösterir.")

    for pnl in b.panels[first_sd:]:
        pnl["fieldConfig"]["defaults"]["noValue"] = "systemd verisi yok — üstteki Exporter kapsamı tablosuna bakın"
    outage["fieldConfig"]["defaults"]["noValue"] = "Seçili aralıkta kesinti yok (Servis tablosu boşsa: systemd verisi yok)"
    outage["description"] = ("Sadece seçili zaman aralığında en az bir kez duran veritabanı servisleri listelenir; "
                             "boş panel = kesinti yok. Kırmızı bölüm servisin çalışmadığı aralık, üzerine gelince başlangıç ve bitiş görünür. "
                             "Tüm servislerin anlık durumu Servis tablosunda. (Prometheus 2.33+ gerekir: @ end())")

    P = '{@H, groupname=~"' + proc_re + '"}'
    b.row("Süreçler — process exporter")
    b.ts("Süreç CPU (çekirdek)", [("sum by (host, groupname) (rate(namedprocess_namegroup_cpu_seconds_total" + P + "[RATE]))", "{{host}} {{groupname}}")],
         w=8, desc="1 = bir çekirdeğin tamamı.")
    b.ts("Süreç bellek (RSS)", [('sum by (host, groupname) (namedprocess_namegroup_memory_bytes{@H, groupname=~"' + proc_re + '", memtype="resident"})', "{{host}} {{groupname}}")],
         unit="bytes", w=8)
    b.ts("Süreç disk I/O",
         [("sum by (host, groupname) (rate(namedprocess_namegroup_read_bytes_total" + P + "[RATE]))", "{{host}} {{groupname}} okuma"),
          ("sum by (host, groupname) (rate(namedprocess_namegroup_write_bytes_total" + P + "[RATE]))", "{{host}} {{groupname}} yazma")],
         unit="Bps", w=8)
    b.ts("Süreç ve thread sayısı",
         [("sum by (host, groupname) (namedprocess_namegroup_num_procs" + P + ")", "{{host}} {{groupname}} süreç"),
          ("sum by (host, groupname) (namedprocess_namegroup_num_threads" + P + ")", "{{host}} {{groupname}} thread")],
         w=8, desc=proc_desc)
    b.ts("Açık dosya limiti doluluğu (%)", [("100 * max by (host, groupname) (namedprocess_namegroup_worst_fd_ratio" + P + ")", "{{host}} {{groupname}}")],
         unit="percent", w=8, maxv=100, th=steps(("green", None), ("red", 80)),
         desc="ulimit -n doluluğu. %80 üzeri 'too many open files' riski.")
    b.ts("Süreç yaşı (düşüş = restart)", [("time() - min by (host, groupname) (namedprocess_namegroup_oldest_start_time_seconds" + P + ")", "{{host}} {{groupname}}")],
         unit="s", w=8)


# 0/4: yazma (primary) backend'inde aktif sunucu yok = gerçek sorun (kırmızı)
# 10/14: diğer backend'lerde aktif sunucu yok = çoğu zaman beklenen (örn. senkron replika tanımsız), mavi
HAPROXY_SHORT_MAP = vmap({3: ("AKTİF", "green"), 2: ("BEKLEMEDE", "blue"), 6: ("BAKIMDA", "orange"),
                          0: ("PRIMARY YOK", "red"), 4: ("PRIMARY YOK", "red"),
                          10: ("Aktif sunucu yok", "blue"), 14: ("Aktif sunucu yok", "blue")})
HAPROXY_WRITE_RE = "(?i).*(master|primary|write|rw).*"


def haproxy_rows(b):
    # Yeni (proxy label'lı) ve eski (backend/frontend label'lı) HAProxy metriklerini tek proxy label'ında birleştirir.
    PX = lambda m, lbl: ('max by (host, proxy) (%s{@HA, proxy!=""} or label_replace(%s{@HA}, "proxy", "$1", "%s", "(.+)"))' % (m, m, lbl))
    SV = lambda m, extra="": ('max by (cluster, host, proxy, server) (%s{@HA, proxy!=""%s} or label_replace(%s{@HA%s}, "proxy", "$1", "backend", "(.+)"))'
                              % (m, extra, m, extra))
    UP = "(" + SV("haproxy_server_status", ', state="UP"') + " or " + SV("haproxy_server_up") + ")"
    MAINT = "(" + SV("haproxy_server_status", ', state="MAINT"') + " or " + UP + " * 0)"
    # durum kodu = sunucu UP (1) + backend'de en az bir UP sunucu var (2) + bakımda (4)
    STATE = UP + " + on (cluster, host, proxy) group_left () (2 * max by (cluster, host, proxy) " + UP + ") + 4 * " + MAINT

    b.row("HAProxy (cluster bazında, role=\"haproxy\")")
    # 1) Şu an: her backend'de trafiği alan sunucu(lar). BEKLEMEDE satırlar gizli; KESİNTİ/BAKIMDA görünür.
    G = "cluster, proxy, server"
    RAW = "min by (" + G + ") (" + STATE + ")"
    # Yazma backend'i olmayan (adında master/primary/write/rw geçmeyen) backend'de aktif sunucu yoksa kod +10 (mavi).
    NOACT = "(" + RAW + " < 2 or " + RAW + " == 4)"
    NON_WRITE = (NOACT + " and on (" + G + ") label_replace(" + NOACT + ', "proxy", "-", "proxy", "' + HAPROXY_WRITE_RE + '")')
    CUR = "(((" + NON_WRITE + ") + 10) or " + RAW + ")"   # parantez şart: + işlemi 'and'den önce gelir
    b.table("Trafik alan sunucular (şu an)",
            [(CUR + " != 2", "Durum")], ["cluster", "proxy", "server"], w=12, h=8, sort=("Durum", False),
            cols={"Durum": {"map": HAPROXY_SHORT_MAP, "th": steps(("red", None), ("green", 3), ("orange", 5), ("blue", 10))}},
            desc="Her backend (proxy) için şu an trafiği alan DB sunucusu. master satırındaki sunucu = şu anki primary. "
                 "Health check'i geçmeyen (beklemedeki) sunucular gösterilmez. "
                 "Kırmızı sadece gerçek sorunda: PRIMARY YOK = yazma backend'inde (adında master/primary/write/rw geçen) aktif sunucu yok, "
                 "uygulama yazamaz. Mavi 'Aktif sunucu yok' = diğer backend'lerde hiç sunucu health check'i geçmiyor; "
                 "örneğin senkron replika tanımlı değilse replicas_sync hep böyledir ve bu beklenen bir durumdur. "
                 "Birden fazla HAProxy varsa en kötü durum gösterilir.")
    b.table("Backend'ler",
            [(PX("haproxy_backend_active_servers", "backend"), "Aktif sunucu"),
             (PX("haproxy_backend_backup_servers", "backend"), "Yedek sunucu"),
             (PX("haproxy_backend_current_sessions", "backend"), "Oturum")],
            ["host", "proxy"], w=6, h=8, sort=("Aktif sunucu", False),
            cols={"Aktif sunucu": {"decimals": 0, "th": steps(("blue", None), ("green", 1))}},
            desc="Write (master) backend'inde tam olarak 1 olmalı (tek primary); read backend'lerinde birden fazla olabilir. "
                 "0 mavi gösterilir çünkü replicas_sync gibi backend'lerde beklenen olabilir; primary backend'inin boş kalması "
                 "soldaki tabloda kırmızı PRIMARY YOK olarak çıkar.")
    b.table("Frontend'ler",
            [(PX("haproxy_frontend_current_sessions", "frontend"), "Oturum"),
             (PX("haproxy_frontend_limit_sessions", "frontend"), "Limit"),
             ("100 * " + PX("haproxy_frontend_current_sessions", "frontend") + " / " + PX("haproxy_frontend_limit_sessions", "frontend"), "Doluluk %")],
            ["host", "proxy"], w=6, h=8, sort=("Doluluk %", True),
            cols={"Doluluk %": {"unit": "percent", "decimals": 0, "th": TH_PCT}},
            desc="Frontend'in maxconn'a göre doluluğu. %100'e ulaşınca yeni bağlantılar kuyrukta bekler veya reddedilir; "
                 "DB'ye hiç ulaşmayan bağlantı hataları buradan çıkar.")
    # 2) Geçmiş: seçili aralıkta trafiği el değiştiren backend'ler ve şu an devralan sunucu
    CH = "max by (cluster, proxy) (changes((" + STATE + ")[$__range:1m]))"
    LAST = "max by (cluster, proxy) (max_over_time((timestamp(changes((" + STATE + ")[2m:1m]) > 0))[$__range:1m]))"
    F = "((" + CUR + " != 2) and on (cluster, proxy) (" + CH + " > 0))"
    b.table("Failover / switchover geçmişi — seçili aralıkta trafiği el değiştiren backend'ler",
            [(F, "Şu an"),
             (F + " * 0 + on (cluster, proxy) group_left () " + CH, "Değişim sayısı"),
             (F + " * 0 + on (cluster, proxy) group_left () (time() - " + LAST + ")", "Son değişim")],
            ["cluster", "proxy", "server"], w=24, h=7, sort=("Son değişim", False),
            cols={"Şu an": {"map": HAPROXY_SHORT_MAP, "th": steps(("red", None), ("green", 3), ("orange", 5), ("blue", 10))},
                  "Değişim sayısı": {"decimals": 0},
                  "Son değişim": {"unit": "s", "decimals": 0}},
            desc="Seçili zaman aralığında health check durumu değişen backend'ler; her satırda o backend'i ŞU AN devralmış sunucu. "
                 "master satırı = failover/switchover: server sütunu yeni primary, 'Son değişim' ne kadar önce olduğu. "
                 "Değişim sayısı bir backend'deki tüm sunucuların durum değişimlerini sayar (tek switchover ≈ 2). "
                 "Boş tablo = aralıkta değişiklik yok. En yeni olay en üstte.")
    b.panels[-1]["fieldConfig"]["defaults"]["noValue"] = "Seçili aralıkta failover / switchover yok"
    b.ts("Sunucu başına aktif oturum",
         [(SV("haproxy_server_current_sessions"), "{{cluster}} {{proxy}} → {{server}}")],
         w=12, desc="Trafiğin hangi DB node'una gittiği. Failover sonrası yükün yeni primary'ye geçtiğini doğrulayın.")
    RX = lambda m: ('sum by (host, proxy) (rate(%s{@HA, proxy!=""}[RATE]) or label_replace(rate(%s{@HA}[RATE]), "proxy", "$1", "backend", "(.+)"))' % (m, m))
    b.ts("Bağlantı hataları ve yeniden denemeler",
         [(RX("haproxy_backend_connection_errors_total"), "{{proxy}} bağlantı hatası ({{host}})"),
          (RX("haproxy_backend_retry_warnings_total"), "{{proxy}} retry ({{host}})"),
          (RX("haproxy_backend_redispatch_warnings_total"), "{{proxy}} redispatch ({{host}})")],
         unit="ops", w=12, h=8, th=TH_ZERO_BAD,
         desc="Bağlantı hatası: HAProxy DB sunucusuna bağlanamadı. Retry/redispatch: bağlantı başka denemeye veya sunucuya aktarıldı. "
              "Failover anında kısa bir sıçrama normaldir; sürekli değer ağ veya DB tarafında sorun demektir.")


def patroni_rows(b):
    b.row("Patroni (PostgreSQL HA)")
    b.timeline("Node rolü (zaman çizelgesi)", 'max by (host, name) (patroni_primary{@H} or patroni_master{@H})',
               "{{host}} {{name}}", w=24, h=6, mappings=vmap({0: ("REPLICA", "blue"), 1: ("LEADER", "green")}),
               th=steps(("blue", None)), desc="LEADER'ın bir node'dan diğerine geçtiği an failover/switchover anıdır.")
    b.stat("Leader yok (cluster unlocked)", 'max by (scope) (patroni_cluster_unlocked{@H})', w=6, h=4,
           legend="{{scope}}", mappings=vmap({0: ("Leader var", "green"), 1: ("LEADER YOK", "red")}), th=TH_ZERO_BAD,
           graph=False, desc="1 ise cluster'da leader kilidi alınmamış: yazma yapılamaz.")
    b.stat("Failover (24 saat)", 'max by (scope) (changes(patroni_postgres_timeline{@H}[24h]))', w=6, h=4,
           legend="{{scope}}", th=TH_ZERO_BAD, graph=False,
           desc="Timeline değişimi = failover/switchover. Planlı değilse Patroni loglarını inceleyin.")
    b.stat("Bakım modu (pause)", 'max by (scope) (patroni_is_paused{@H})', w=6, h=4, legend="{{scope}}",
           mappings=vmap({0: ("Aktif", "green"), 1: ("PAUSE", "orange")}), th=steps(("green", None), ("orange", 1)),
           graph=False, desc="Pause modunda Patroni otomatik failover YAPMAZ. Bakım bittiyse resume edin.")
    b.stat("Restart bekliyor", 'max by (host, name) (patroni_pending_restart{@H})', w=6, h=4, legend="{{host}}",
           mappings=vmap({0: ("Hayır", "green"), 1: ("EVET", "orange")}), th=steps(("green", None), ("orange", 1)),
           graph=False, desc="Restart gerektiren bir parametre değişmiş ama uygulanmamış.")
    b.ts("Replika replay gecikmesi (bayt)",
         ['max by (scope) (patroni_xlog_location{@H}) - on (scope) group_right max by (scope, host, name) (patroni_xlog_replayed_location{@H})'],
         unit="bytes", w=12, th=steps(("green", None), ("orange", 104857600), ("red", 1073741824)))
    b.ts("DCS'ye son erişim (sn önce)", [("time() - patroni_dcs_last_seen{@H}", "{{host}} {{name}}")],
         unit="s", w=12, th=steps(("green", None), ("orange", 30), ("red", 60)),
         desc="etcd/Consul/ZooKeeper ile iletişim kopmuşsa Patroni leader kilidini yenileyemez ve demote olabilir.")


# --------------------------------------------------------------------------- #
# PostgreSQL (postgres_exporter)
# --------------------------------------------------------------------------- #
def postgresql():
    b = Board("dba-postgresql-overview", "PostgreSQL - Detaylı (DBA)", ["postgresql", "dba-toolkit"],
              "postgres_exporter + node/systemd/process exporter + HAProxy + Patroni. Değişkenler: job → cluster → instance → host → database.",
              {"@D": 'datname=~"$database"'})
    b.chain("pg_up", 'pg_stat_database_numbackends{job=~"$job", cluster=~"$cluster", instance=~"$instance"}', "datname", default_job="postgres")

    b.row("Genel Durum — instance başına tek satır")
    I = "max by (host, instance) "
    S = "sum by (host, instance) "
    b.table("Instance durumu",
            [(I + "(pg_up{@T})", "Durum"),
             (I + "(pg_replication_is_replica{@T})", "Rol"),
             (I + "(time() - pg_postmaster_start_time_seconds{@T})", "Uptime"),
             ("100 * " + S + "(pg_stat_database_numbackends{@T}) / " + I + "(pg_settings_max_connections{@T})", "Bağlantı %"),
             (S + '(pg_stat_activity_count{@T, @D, state="active"})', "Aktif sorgu"),
             (S + '(pg_stat_activity_count{@T, @D, state=~"idle in transaction.*"})', "Idle in tx"),
             (S + "(rate(pg_stat_database_xact_commit{@T, @D}[5m]) + rate(pg_stat_database_xact_rollback{@T, @D}[5m]))", "TPS"),
             ("100 * " + S + "(rate(pg_stat_database_blks_hit{@T, @D}[5m])) / clamp_min(" + S + "(rate(pg_stat_database_blks_hit{@T, @D}[5m]) + rate(pg_stat_database_blks_read{@T, @D}[5m])), 0.001)", "Cache hit %"),
             (I + "(pg_stat_activity_max_tx_duration{@T, @D})", "En uzun transaction"),
             (I + "(pg_replication_lag_seconds{@T} or pg_replication_lag{@T})", "Replika gecikmesi")],
            ["host", "instance"], h=8, sort=("Durum", False),
            cols={"Durum": {"map": UP_MAP, "th": TH_UP},
                  "Rol": {"map": vmap({0: ("PRIMARY", "green"), 1: ("REPLICA", "blue")}), "th": steps(("blue", None))},
                  "Uptime": {"unit": "s", "th": steps(("red", None), ("orange", 3600), ("green", 86400))},
                  "Bağlantı %": {"unit": "percent", "decimals": 0, "th": TH_PCT},
                  "Aktif sorgu": {"decimals": 0, "th": steps(("green", None), ("orange", 20), ("red", 50))},
                  "Idle in tx": {"decimals": 0, "th": steps(("green", None), ("orange", 5), ("red", 20))},
                  "TPS": {"unit": "ops", "decimals": 0},
                  "Cache hit %": {"unit": "percent", "decimals": 2, "th": steps(("red", None), ("orange", 95), ("green", 99))},
                  "En uzun transaction": {"unit": "s", "th": steps(("green", None), ("orange", 300), ("red", 1800))},
                  "Replika gecikmesi": {"unit": "s", "th": steps(("green", None), ("orange", 30), ("red", 300))}},
            desc="Her instance tek satır; kaç node seçilirse seçilsin okunur kalır. DOWN olan en üstte. "
                 "Idle in tx: transaction açıp bekleyen oturum; kilit tutar ve vacuum'u engeller. "
                 "En uzun transaction 30 dk'yı aşarsa bloat birikir. Replika gecikmesi sadece replikalarda dolar. "
                 "Database değişkeni Aktif sorgu, Idle in tx, TPS, Cache hit ve En uzun transaction sütunlarını filtreler; "
                 "Bağlantı % her zaman instance'ın tamamıdır.")

    b.table("Veritabanları",
            [("max by (host, datname) (pg_database_size_bytes{@T, @D})", "Boyut"),
             ("sum by (host, datname) (pg_stat_database_numbackends{@T, @D})", "Bağlantı"),
             ("sum by (host, datname) (rate(pg_stat_database_xact_commit{@T, @D}[5m]) + rate(pg_stat_database_xact_rollback{@T, @D}[5m]))", "TPS"),
             ("100 * sum by (host, datname) (rate(pg_stat_database_blks_hit{@T, @D}[5m])) / clamp_min(sum by (host, datname) (rate(pg_stat_database_blks_hit{@T, @D}[5m]) + rate(pg_stat_database_blks_read{@T, @D}[5m])), 0.001)", "Cache hit %"),
             ("sum by (host, datname) (increase(pg_stat_database_deadlocks{@T, @D}[24h]))", "Deadlock (24 sa)"),
             ("sum by (host, datname) (increase(pg_stat_database_temp_bytes{@T, @D}[24h]))", "Temp dosya (24 sa)"),
             ("max by (host, datname) (pg_database_wraparound_age_datfrozenxid_seconds{@T, @D})", "XID yaşı")],
            ["host", "datname"], h=9, sort=("Boyut", True),
            cols={"Boyut": {"unit": "bytes"},
                  "TPS": {"unit": "ops", "decimals": 1},
                  "Cache hit %": {"unit": "percent", "decimals": 2, "th": steps(("red", None), ("orange", 95), ("green", 99))},
                  "Deadlock (24 sa)": {"decimals": 0, "th": TH_ZERO_BAD},
                  "Temp dosya (24 sa)": {"unit": "bytes", "th": steps(("green", None), ("orange", 1073741824), ("red", 10737418240))},
                  "XID yaşı": {"unit": "short", "th": steps(("green", None), ("orange", 1000000000), ("red", 1500000000))}},
            desc="Her satır bir host + veritabanı. Temp dosya: work_mem'e sığmayıp diske taşan sort/hash hacmi. "
                 "XID yaşı (database_wraparound collector'ı gerekir) ~2,1 milyara ulaşırsa veritabanı yazmayı durdurur; "
                 "1,5 milyar üzeri acil VACUUM FREEZE işaretidir.")

    b.row("Konfigürasyon (pg_settings)")
    b.table("Önemli ayarlar (instance bazında)",
            [("max by (host, instance) (pg_settings_max_connections{@T})", "max_connections"),
             ("max by (host, instance) (pg_settings_shared_buffers_bytes{@T})", "shared_buffers"),
             ("max by (host, instance) (pg_settings_effective_cache_size_bytes{@T})", "effective_cache_size"),
             ("max by (host, instance) (pg_settings_work_mem_bytes{@T})", "work_mem"),
             ("max by (host, instance) (pg_settings_maintenance_work_mem_bytes{@T})", "maintenance_work_mem"),
             ("max by (host, instance) (pg_settings_max_wal_size_bytes{@T})", "max_wal_size"),
             ("max by (host, instance) (pg_settings_random_page_cost{@T})", "random_page_cost"),
             ("max by (host, instance) (pg_settings_autovacuum_max_workers{@T})", "autovacuum_max_workers")],
            ["host", "instance"], h=6,
            cols={c: {"unit": "bytes"} for c in ("shared_buffers", "effective_cache_size", "work_mem",
                                                  "maintenance_work_mem", "max_wal_size")},
            desc="Detaylı öneri için: postgresql/advisor/pg_config_advisor.py")

    b.row("Trafik ve Bağlantılar")
    b.ts("Commit / Rollback",
         [("sum by (host, datname) (rate(pg_stat_database_xact_commit{@T, @D}[RATE]))", "{{host}} {{datname}} commit"),
          ("sum by (host, datname) (rate(pg_stat_database_xact_rollback{@T, @D}[RATE]))", "{{host}} {{datname}} rollback")],
         unit="ops", w=8)
    b.ts("Bağlantılar (duruma göre)",
         [("sum by (host, state) (pg_stat_activity_count{@T, @D})", "{{host}} {{state}}"),
          ("max by (host) (pg_settings_max_connections{@T})", "{{host}} max_connections")], w=8,
         desc="'idle in transaction' yüksekse uygulama transaction'ları kapatmıyor.")
    b.ts("Satır işlemleri / sn",
         [("sum by (host) (rate(pg_stat_database_tup_fetched{@T, @D}[RATE]))", "{{host}} fetched"),
          ("sum by (host) (rate(pg_stat_database_tup_returned{@T, @D}[RATE]))", "{{host}} returned"),
          ("sum by (host) (rate(pg_stat_database_tup_inserted{@T, @D}[RATE]))", "{{host}} inserted"),
          ("sum by (host) (rate(pg_stat_database_tup_updated{@T, @D}[RATE]))", "{{host}} updated"),
          ("sum by (host) (rate(pg_stat_database_tup_deleted{@T, @D}[RATE]))", "{{host}} deleted")],
         unit="ops", w=8, desc="returned >> fetched ise sorgular index yerine sıralı tarama yapıyor olabilir.")
    b.ts("Deadlock / çakışma / temp dosya",
         [("sum by (host, datname) (increase(pg_stat_database_deadlocks{@T, @D}[RATE]))", "{{host}} {{datname}} deadlock"),
          ("sum by (host, datname) (increase(pg_stat_database_conflicts{@T, @D}[RATE]))", "{{host}} {{datname}} replika çakışması"),
          ("sum by (host, datname) (increase(pg_stat_database_temp_files{@T, @D}[RATE]))", "{{host}} {{datname}} temp dosya")],
         w=12, th=TH_ZERO_BAD, bars=True)
    b.ts("Temp dosya hacmi",
         [("sum by (host, datname) (rate(pg_stat_database_temp_bytes{@T, @D}[RATE]))", "{{host}} {{datname}}")],
         unit="Bps", w=12, desc="work_mem'e sığmayıp diske taşan sort/hash. pg_log_report.py rol bazlı work_mem önerir.")

    b.row("I/O, Cache ve Checkpoint")
    b.ts("Cache hit (veritabanı bazında)",
         [("100 * sum by (host, datname) (rate(pg_stat_database_blks_hit{@T, @D}[RATE])) / clamp_min(sum by (host, datname) (rate(pg_stat_database_blks_hit{@T, @D}[RATE]) + rate(pg_stat_database_blks_read{@T, @D}[RATE])), 0.001)",
           "{{host}} {{datname}}")], unit="percent", w=8, maxv=100, th=steps(("red", None), ("green", 99)))
    b.ts("I/O bekleme süresi (saniye / saniye)",
         [("sum by (host) (rate(pg_stat_database_blk_read_time{@T, @D}[RATE])) / 1000", "{{host}} okuma"),
          ("sum by (host) (rate(pg_stat_database_blk_write_time{@T, @D}[RATE])) / 1000", "{{host}} yazma")],
         w=8, th=steps(("green", None), ("orange", 1), ("red", 4)),
         desc="Tüm sorguların her saniyede blok okuma/yazma beklemesinde geçirdiği toplam süre. "
              "1 = o saniye boyunca toplamda bir oturum sürekli diski bekledi; 4 = dört oturum. "
              "track_io_timing = on gerekir (kapalıysa panel boş kalır).")
    b.ts("Checkpoint / dk",
         [("60 * sum by (host) (rate(pg_stat_bgwriter_checkpoints_timed_total{@T}[RATE]) or rate(pg_stat_checkpointer_num_timed_total{@T}[RATE]))", "{{host}} zamanlı"),
          ("60 * sum by (host) (rate(pg_stat_bgwriter_checkpoints_req_total{@T}[RATE]) or rate(pg_stat_checkpointer_num_requested_total{@T}[RATE]))", "{{host}} zorunlu (WAL)")],
         w=8, desc="'zorunlu' yüksekse max_wal_size küçük. PG15-16'da pg_stat_bgwriter, PG17+ (PG18 dahil) pg_stat_checkpointer'dan okunur; "
                   "ikisi de desteklenir.")
    b.ts("Buffer yazanlar",
         [("sum by (host) (rate(pg_stat_bgwriter_buffers_checkpoint_total{@T}[RATE]) or rate(pg_stat_checkpointer_buffers_written_total{@T}[RATE]))", "{{host}} checkpointer"),
          ("sum by (host) (rate(pg_stat_bgwriter_buffers_clean_total{@T}[RATE]))", "{{host}} bgwriter"),
          ("sum by (host) (rate(pg_stat_bgwriter_buffers_backend_total{@T}[RATE]))", "{{host}} backend")],
         unit="ops", w=12, desc="Backend'ler buffer yazmak zorunda kalıyorsa (backend yüksek) bgwriter/shared_buffers yetersiz. "
                               "PG17+ backend sayacı pg_stat_io'ya taşındığı için o sürümlerde 'backend' serisi boş kalır.")
    b.ts("Veritabanı boyutu", [("pg_database_size_bytes{@T, @D}", "{{host}} {{datname}}")], unit="bytes", w=12)

    b.row("Replikasyon ve WAL")
    b.ts("Replika gecikmesi (sn)", [("pg_replication_lag_seconds{@T} or pg_replication_lag{@T}", "{{host}}")],
         unit="s", w=8, th=steps(("green", None), ("orange", 30), ("red", 300)))
    b.ts("WAL farkı (primary → replika, bayt)",
         [("pg_stat_replication_pg_wal_lsn_diff{@T}", "{{host}} → {{application_name}} {{client_addr}}")],
         unit="bytes", w=8,
         desc="Primary'nin ürettiği ama replikanın henüz uygulamadığı WAL miktarı. Sadece primary'de dolar (pg_stat_replication); "
              "her çizgi bir replika. Saniye cinsinden gecikme soldaki panelde (replikada ölçülür).")
    b.table("Replication slot'lar",
            [("max by (host, slot_name) (pg_replication_slot_slot_is_active{@T})", "Durum"),
             ("max by (host, slot_name) (pg_replication_slot_safe_wal_size_bytes{@T})", "safe_wal_size")],
            ["host", "slot_name"], w=8, h=8, sort=("Durum", False),
            cols={"Durum": {"map": ACTIVE_MAP, "th": TH_UP},
                  "safe_wal_size": {"unit": "bytes", "th": steps(("red", None), ("orange", 1073741824), ("green", 10737418240))}},
            desc="PASİF slot WAL'ı silinmekten alıkoyar ve diski doldurabilir. Kullanılmayan slot: SELECT pg_drop_replication_slot('ad'). "
                 "safe_wal_size sadece max_slot_wal_keep_size tanımlıysa dolar.")
    b.ts("WAL boyutu", [("pg_wal_size_bytes{@T}", "{{host}}")], unit="bytes", w=24, h=7,
         desc="pg_wal dizininin boyutu (wal collector). Sürekli büyüme: arşivleme veya slot sorunu.")

    b.row("Vacuum, Bloat, Kilitler")
    U = "pg_stat_user_tables_%s{@T, @D}"
    K = "host, datname, schemaname, relname"
    DTOP = " and on (" + K + ") topk(25, " + U % "n_dead_tup" + ")"
    b.table("Vacuum adayları: en çok dead tuple içeren 25 tablo",
            [("max by (" + K + ") (" + U % "n_dead_tup" + ")" + DTOP, "Dead tuple"),
             ("max by (" + K + ") (" + U % "n_live_tup" + ")" + DTOP, "Canlı satır"),
             ("100 * max by (" + K + ") (" + U % "n_dead_tup" + " / clamp_min(" + U % "n_live_tup" + " + " + U % "n_dead_tup" + ", 1))" + DTOP, "Dead %"),
             ("max by (" + K + ") (time() - (" + U % "last_autovacuum" + " > 0))" + DTOP, "Son autovacuum"),
             ("max by (" + K + ") (time() - (" + U % "last_autoanalyze" + " > 0))" + DTOP, "Son autoanalyze")],
            ["host", "datname", "schemaname", "relname"], w=24, h=10, sort=("Dead tuple", True),
            cols={"Dead tuple": {"unit": "short", "th": steps(("green", None), ("orange", 100000), ("red", 1000000))},
                  "Canlı satır": {"unit": "short"},
                  "Dead %": {"unit": "percent", "decimals": 1, "th": steps(("green", None), ("orange", 10), ("red", 20))},
                  "Son autovacuum": {"unit": "s", "th": steps(("green", None), ("orange", 86400), ("red", 604800))},
                  "Son autoanalyze": {"unit": "s", "th": steps(("green", None), ("orange", 86400), ("red", 604800))}},
            desc="Dead % yüksek ve son autovacuum eskiyse autovacuum bu tabloya yetişemiyor: tablo bazında "
                 "autovacuum_vacuum_scale_factor düşürülebilir. Boş 'Son autovacuum' = hiç autovacuum görmemiş. "
                 "Tüm veritabanlarını görmek için exporter --auto-discover-databases ile çalışmalı.")
    STOP = " and on (" + K + ") topk(25, rate(" + U % "seq_tup_read" + "[1h]))"
    b.table("Index adayları: en çok sıralı tarama yapan 25 tablo (son 1 saat)",
            [("max by (" + K + ") (rate(" + U % "seq_tup_read" + "[1h]))" + STOP, "Seq okunan satır/sn"),
             ("max by (" + K + ") (rate(" + U % "seq_scan" + "[1h]))" + STOP, "Seq scan/sn"),
             ("max by (" + K + ") (rate(" + U % "idx_scan" + "[1h]))" + STOP, "Index scan/sn"),
             ("max by (" + K + ") (" + U % "n_live_tup" + ")" + STOP, "Canlı satır")],
            ["host", "datname", "schemaname", "relname"], w=24, h=10, sort=("Seq okunan satır/sn", True),
            cols={"Seq okunan satır/sn": {"unit": "short", "decimals": 0},
                  "Seq scan/sn": {"decimals": 2}, "Index scan/sn": {"decimals": 2}, "Canlı satır": {"unit": "short"}},
            desc="Büyük tabloda seq okunan satır yüksek, index scan düşükse eksik index şüphesi. Küçük tablolarda seq scan normaldir. "
                 "Sorguyu bulmak için pg_stat_statements'ta tabloyu kullanan sorgulara bakın.")
    b.ts("Kilitler (moda göre)", [("sum by (host, mode) (pg_locks_count{@T, @D})", "{{host}} {{mode}}")], w=12,
         desc="AccessExclusiveLock artışı: DDL, VACUUM FULL, LOCK TABLE.")
    b.ts("Wraparound: datfrozenxid yaşı",
         [("pg_database_wraparound_age_datfrozenxid_seconds{@T, @D}", "{{host}} {{datname}}")], w=12,
         th=steps(("green", None), ("orange", 1000000000), ("red", 1500000000)),
         desc="Veritabanlarındaki en eski dondurulmamış XID'in yaşı (eğilim için; anlık değer Veritabanları tablosunda). "
              "autovacuum_freeze_max_age (varsayılan 200 milyon) aşılınca zorunlu anti-wraparound vacuum başlar; bu normaldir. "
              "Yaş bunun çok üstünde büyümeye devam ediyorsa vacuum yetişemiyor: uzun transaction, pasif slot veya prepared transaction arayın. "
              "~2,1 milyarda veritabanı yazmayı durdurur. database_wraparound collector'ı gerekir.")

    b.row("Sorgular (pg_stat_statements collector)")
    b.ts("En çok zaman harcayan 10 sorgu (sn/sn)",
         [("sum by (host, queryid) (rate(pg_stat_statements_seconds_total{@T, @D}[RATE]))"
           " and on (host, queryid) topk(10, sum by (host, queryid) (increase(pg_stat_statements_seconds_total{@T, @D}[$__range] @ end())))",
           "{{host}} queryid={{queryid}}")],
         unit="s", w=12, desc="Seçili zaman aralığının tamamında en çok zaman harcayan 10 sorgu; liste aralık boyunca sabit kalır. "
                              "postgres_exporter --collector.stat_statements gerekir. queryid ile pg_stat_statements'ta sorgu metnine bakın. "
                              "(Prometheus 2.33+ gerekir: @ end())")
    b.ts("En çok çalışan 10 sorgu (çağrı/sn)",
         [("sum by (host, queryid) (rate(pg_stat_statements_calls_total{@T, @D}[RATE]))"
           " and on (host, queryid) topk(10, sum by (host, queryid) (increase(pg_stat_statements_calls_total{@T, @D}[$__range] @ end())))",
           "{{host}} queryid={{queryid}}")],
         unit="ops", w=12, desc="Seçili aralıkta en çok çağrılan 10 sorgu; liste aralık boyunca sabit kalır.")

    patroni_rows(b)
    haproxy_rows(b)
    os_rows(b)
    service_rows(b, "postgres.*|postgresql.*|patroni.*|pgbouncer.*", "postgres.*|patroni.*|pgbouncer.*",
                 "PostgreSQL her bağlantı için ayrı süreç açar: süreç sayısı ≈ bağlantı sayısı + ~10 arka plan süreci "
                 "(checkpointer, walwriter, autovacuum, WAL sender…). Ani artış bağlantı fırtınasıdır.")
    return b


# --------------------------------------------------------------------------- #
# MySQL (mysqld_exporter)
# --------------------------------------------------------------------------- #
def mysql():
    b = Board("dba-mysql-overview", "MySQL - Detaylı (DBA)", ["mysql", "dba-toolkit"],
              "mysqld_exporter + node/systemd/process exporter. Değişkenler: job → cluster → instance → host → database (schema).",
              {"@D": 'schema=~"$database"'})
    b.chain("mysql_up", 'mysql_info_schema_table_size{job=~"$job", cluster=~"$cluster", instance=~"$instance"}', "schema", default_job="mysql")
    LAG = "(mysql_slave_status_seconds_behind_master{@T} or mysql_slave_status_seconds_behind_source{@T})"

    b.row("Genel Durum — instance başına tek satır")
    I = "max by (host, instance) "
    b.table("Instance durumu",
            [(I + "(mysql_up{@T})", "Durum"),
             (I + "(mysql_global_variables_read_only{@T})", "Rol"),
             (I + "(mysql_global_status_uptime{@T})", "Uptime"),
             ("100 * " + I + "(mysql_global_status_threads_connected{@T}) / " + I + "(mysql_global_variables_max_connections{@T})", "Bağlantı %"),
             (I + "(mysql_global_status_threads_running{@T})", "Çalışan thread"),
             ("sum by (host, instance) (rate(mysql_global_status_questions{@T}[5m]))", "QPS"),
             ("sum by (host, instance) (rate(mysql_global_status_slow_queries{@T}[5m]))", "Yavaş sorgu/sn"),
             ("100 * (1 - sum by (host, instance) (rate(mysql_global_status_innodb_buffer_pool_reads{@T}[5m])) / clamp_min(sum by (host, instance) (rate(mysql_global_status_innodb_buffer_pool_read_requests{@T}[5m])), 0.001))", "Buffer pool hit %"),
             (I + LAG, "Replika gecikmesi"),
             (I + "(mysql_slave_status_slave_io_running{@T} or mysql_slave_status_replica_io_running{@T})", "IO thread"),
             (I + "(mysql_slave_status_slave_sql_running{@T} or mysql_slave_status_replica_sql_running{@T})", "SQL thread")],
            ["host", "instance"], h=8, sort=("Durum", False),
            cols={"Durum": {"map": UP_MAP, "th": TH_UP},
                  "Rol": {"map": vmap({0: ("YAZILABİLİR", "green"), 1: ("READ ONLY", "blue")}), "th": steps(("blue", None))},
                  "Uptime": {"unit": "s", "th": steps(("red", None), ("orange", 3600), ("green", 86400))},
                  "Bağlantı %": {"unit": "percent", "decimals": 0, "th": TH_PCT},
                  "Çalışan thread": {"decimals": 0, "th": steps(("green", None), ("orange", 20), ("red", 50))},
                  "QPS": {"unit": "reqps", "decimals": 0},
                  "Yavaş sorgu/sn": {"decimals": 2, "th": steps(("green", None), ("orange", 1), ("red", 5))},
                  "Buffer pool hit %": {"unit": "percent", "decimals": 2, "th": steps(("red", None), ("orange", 95), ("green", 99))},
                  "Replika gecikmesi": {"unit": "s", "th": steps(("green", None), ("orange", 30), ("red", 300))},
                  "IO thread": {"map": RUN_MAP, "th": TH_UP},
                  "SQL thread": {"map": RUN_MAP, "th": TH_UP}},
            desc="Her instance tek satır; kaç data node seçilirse seçilsin okunur kalır. Sütun başlığına tıklayarak sıralayabilirsiniz. "
                 "Rol: read_only=1 genelde replikadır; primary'de READ ONLY görünüyorsa uygulama yazamaz. "
                 "IO/SQL thread ve gecikme sütunları sadece replikalarda dolar.")

    b.row("Konfigürasyon")
    b.table("Önemli ayarlar (instance bazında)",
            [("max by (host, instance) (mysql_global_variables_innodb_buffer_pool_size{@T})", "innodb_buffer_pool_size"),
             ("max by (host, instance) (mysql_global_variables_max_connections{@T})", "max_connections"),
             ("max by (host, instance) (mysql_global_variables_innodb_redo_log_capacity{@T} or mysql_global_variables_innodb_log_file_size{@T} * mysql_global_variables_innodb_log_files_in_group{@T})", "redo kapasitesi"),
             ("max by (host, instance) (mysql_global_variables_innodb_flush_log_at_trx_commit{@T})", "flush_log_at_trx_commit"),
             ("max by (host, instance) (mysql_global_variables_sync_binlog{@T})", "sync_binlog"),
             ("max by (host, instance) (mysql_global_variables_innodb_io_capacity{@T})", "innodb_io_capacity"),
             ("max by (host, instance) (mysql_global_variables_long_query_time{@T})", "long_query_time")],
            ["host", "instance"], h=6,
            cols={"innodb_buffer_pool_size": {"unit": "bytes"}, "redo kapasitesi": {"unit": "bytes"},
                  "flush_log_at_trx_commit": {"th": steps(("orange", None), ("green", 1), ("orange", 2))},
                  "sync_binlog": {"th": steps(("orange", None), ("green", 1), ("orange", 2))}},
            desc="Detaylı öneri için: mysql/advisor/mysql_config_advisor.py")

    b.row("Sorgu Trafiği ve Bağlantılar")
    b.ts("Komut dağılımı — seçili instance'ların toplamı (en yoğun 10)",
         [("sum by (command) (rate(mysql_global_status_commands_total{@T}[RATE]))"
           " and on (command) topk(10, sum by (command) (increase(mysql_global_status_commands_total{@T}[$__range] @ end())))",
           "{{command}}")], unit="ops", w=8,
         desc="Seçili zaman aralığının tamamında en yoğun 10 komut; liste aralık boyunca sabit kalır. "
              "Tek instance'ın dağılımı için Instance değişkeninden seçim yapın. (Prometheus 2.33+ gerekir: @ end())")
    b.ts("Bağlantılar",
         [("max by (host) (mysql_global_status_threads_connected{@T})", "{{host}} bağlı"),
          ("max by (host) (mysql_global_status_threads_running{@T})", "{{host}} çalışan"),
          ("max by (host) (mysql_global_status_threads_cached{@T})", "{{host}} cache'te"),
          ("max by (host) (mysql_global_variables_max_connections{@T})", "{{host}} max_connections")], w=8)
    b.ts("Yavaş sorgu, bağlantı hataları ve yeni thread / sn",
         [("sum by (host) (rate(mysql_global_status_slow_queries{@T}[RATE]))", "{{host}} yavaş sorgu"),
          ("sum by (host) (rate(mysql_global_status_aborted_connects{@T}[RATE]))", "{{host}} aborted_connects"),
          ("sum by (host) (rate(mysql_global_status_aborted_clients{@T}[RATE]))", "{{host}} aborted_clients"),
          ("sum by (host) (rate(mysql_global_status_threads_created{@T}[RATE]))", "{{host}} yeni thread")],
         unit="ops", w=8,
         desc="aborted_connects: başarısız giriş/bağlantı (yetki, max_connections). aborted_clients: düzgün kapatılmayan bağlantı. "
              "Yeni thread bir hata değildir: sürekli yüksekse thread_cache_size yetersizdir.")
    b.ts("Tam tarama göstergeleri",
         [("sum by (host) (rate(mysql_global_status_select_scan{@T}[RATE]))", "{{host}} select_scan (tam tablo)"),
          ("sum by (host) (rate(mysql_global_status_select_full_join{@T}[RATE]))", "{{host}} select_full_join (index'siz join)"),
          ("sum by (host) (rate(mysql_global_status_sort_merge_passes{@T}[RATE]))", "{{host}} sort_merge_passes")],
         unit="ops", w=8, desc="select_full_join > 0: index'i olmayan join var. sort_merge_passes yüksek: sort_buffer yetmiyor.")
    b.ts("Satır okuma yöntemi (handler)",
         [('sum by (host, handler) (rate(mysql_global_status_handlers_total{@T, handler=~"read_rnd_next|read_next|read_key|read_rnd|read_first"}[RATE]))',
           "{{host}} {{handler}}")], unit="ops", w=8,
         desc="read_rnd_next = tam tablo taraması; read_key/read_next = index kullanımı. read_rnd_next baskınsa index eksik.")
    b.ts("Diske düşen temp tablo oranı",
         [("100 * sum by (host) (rate(mysql_global_status_created_tmp_disk_tables{@T}[RATE])) / clamp_min(sum by (host) (rate(mysql_global_status_created_tmp_tables{@T}[RATE])), 0.0001)",
           "{{host}}")], unit="percent", w=8, th=steps(("green", None), ("orange", 10), ("red", 25)))

    b.row("InnoDB")
    b.ts("Satır işlemleri / sn",
         [("sum by (host, operation) (rate(mysql_global_status_innodb_row_ops_total{@T}[RATE]))", "{{host}} {{operation}}")],
         unit="ops", w=8)
    b.ts("Buffer pool sayfaları",
         [('sum by (host, state) (mysql_global_status_buffer_pool_pages{@T, state=~"data|free|misc"})', "{{host}} {{state}}"),
          ("sum by (host) (mysql_global_status_buffer_pool_dirty_pages{@T})", "{{host}} dirty")], w=8)
    b.ts("Buffer pool bekleme (wait_free)",
         [("sum by (host) (rate(mysql_global_status_innodb_buffer_pool_wait_free{@T}[RATE]))", "{{host}}")],
         unit="ops", w=8, th=TH_ZERO_BAD, desc="> 0: boş sayfa beklendi; buffer pool küçük veya flush yetişmiyor.")
    b.ts("Satır kilidi beklemeleri",
         [("sum by (host) (rate(mysql_global_status_innodb_row_lock_waits{@T}[RATE]))", "{{host}} bekleme/sn"),
          ("sum by (host) (rate(mysql_global_status_innodb_row_lock_time{@T}[RATE])) / clamp_min(sum by (host) (rate(mysql_global_status_innodb_row_lock_waits{@T}[RATE])), 0.0001)", "{{host}} ort. bekleme (ms)")],
         unit="ops", w=8, desc="Sol eksen: bekleme/sn. Sağ eksen: bekleme başına ortalama süre (ms).")
    b.panels[-1]["fieldConfig"]["overrides"].append(
        {"matcher": {"id": "byRegexp", "options": ".*\(ms\)$"},
         "properties": [{"id": "unit", "value": "ms"}, {"id": "custom.axisPlacement", "value": "right"},
                        {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}}]})
    b.ts("Redo log yazma hızı",
         [("sum by (host) (rate(mysql_global_status_innodb_os_log_written{@T}[RATE]))", "{{host}}")], unit="Bps", w=8,
         desc="Saatlik toplam, redo kapasitesinden büyükse checkpoint baskısı oluşur.")
    b.ts("History list length (purge gecikmesi)",
         [("max by (host) (mysql_info_schema_innodb_metrics_transaction_trx_rseg_history_len{@T})", "{{host}}")], w=8,
         th=steps(("green", None), ("orange", 100000), ("red", 1000000)),
         desc="--collect.info_schema.innodb_metrics gerekir. Sürekli artış: uzun açık transaction purge'ü engelliyor.")
    b.ts("InnoDB disk okuma/yazma",
         [("sum by (host) (rate(mysql_global_status_innodb_data_read{@T}[RATE]))", "{{host}} okuma"),
          ("sum by (host) (rate(mysql_global_status_innodb_data_written{@T}[RATE]))", "{{host}} yazma")], unit="Bps", w=8)
    b.ts("fsync / sn", [("sum by (host) (rate(mysql_global_status_innodb_data_fsyncs{@T}[RATE]))", "{{host}}")],
         unit="ops", w=8)
    b.ts("Table open cache isabeti",
         [("100 * sum by (host) (rate(mysql_global_status_table_open_cache_hits{@T}[RATE])) / clamp_min(sum by (host) (rate(mysql_global_status_table_open_cache_hits{@T}[RATE]) + rate(mysql_global_status_table_open_cache_misses{@T}[RATE])), 0.0001)",
           "{{host}}")], unit="percent", w=8, maxv=100, th=steps(("red", None), ("green", 95)))

    b.row("Replikasyon")
    b.ts("Replika gecikmesi", [(LAG, "{{host}}")], unit="s", w=12, h=9, th=steps(("green", None), ("orange", 30), ("red", 300)))
    b.timeline("Replikasyon thread'leri (zaman çizelgesi)",
               [("max by (host) (mysql_slave_status_slave_io_running{@T} or mysql_slave_status_replica_io_running{@T})", "{{host}} · IO thread"),
                ("max by (host) (mysql_slave_status_slave_sql_running{@T} or mysql_slave_status_replica_sql_running{@T})", "{{host}} · SQL thread")],
               "", w=12, h=9, mappings=RUN_MAP, th=TH_UP,
               desc="Kırmızı bölüm = thread durmuş. IO: binlog alınamıyor (ağ/yetki). SQL: değişiklik uygulanamıyor (SHOW REPLICA STATUS → Last_SQL_Error).")

    TS = 'mysql_info_schema_table_size{@T, @D, component="%s"}'
    b.row("Şemalar ve Tablolar (info_schema.tables collector)")
    b.table("Şema boyutları",
            [("sum by (host, schema) (" + TS % "data_length" + ")", "Veri"),
             ("sum by (host, schema) (" + TS % "index_length" + ")", "Index"),
             ("sum by (host, schema) (" + TS % "data_free" + ")", "Boş alan (data_free)"),
             ('sum by (host, schema) (mysql_info_schema_table_size{@T, @D, component=~"data_length|index_length"})', "Toplam"),
             ("count by (host, schema) (" + TS % "data_length" + ")", "Tablo sayısı"),
             ("sum by (host, schema) (mysql_info_schema_table_rows{@T, @D})", "Satır (tahmini)")],
            ["host", "schema"], w=24, h=9, sort=("Toplam", True),
            cols={"Veri": {"unit": "bytes"}, "Index": {"unit": "bytes"},
                  "Boş alan (data_free)": {"unit": "bytes", "th": steps(("green", None), ("orange", 1073741824), ("red", 10737418240))},
                  "Toplam": {"unit": "bytes"}, "Satır (tahmini)": {"unit": "short"}},
            desc="Her satır bir host + şema. Sütun başlığına tıklayarak sıralayabilir, sağdaki filtre ile şema arayabilirsiniz. "
                 "mysqld_exporter --collect.info_schema.tables gerekir.")
    TOP = ' and on (host, schema, table) topk(25, sum by (host, schema, table) (mysql_info_schema_table_size{@T, @D, component=~"data_length|index_length"}))'
    b.table("En büyük 25 tablo",
            [("sum by (host, schema, table) (" + TS % "data_length" + ")" + TOP, "Veri"),
             ("sum by (host, schema, table) (" + TS % "index_length" + ")" + TOP, "Index"),
             ("sum by (host, schema, table) (" + TS % "data_free" + ")" + TOP, "Boş alan"),
             ("sum by (host, schema, table) (mysql_info_schema_table_rows{@T, @D})" + TOP, "Satır (tahmini)")],
            ["host", "schema", "table"], w=12, h=10, sort=("Veri", True),
            cols={"Veri": {"unit": "bytes"}, "Index": {"unit": "bytes"}, "Boş alan": {"unit": "bytes"},
                  "Satır (tahmini)": {"unit": "short"}},
            desc="Index boyutu veriden büyükse gereksiz/çift index olabilir.")
    FTOP = ' and on (host, schema, table) topk(25, ' + TS % "data_free" + ' > 104857600)'
    b.table("Fragmentasyon: en çok boş alanı olan 25 tablo",
            [("sum by (host, schema, table) (" + TS % "data_free" + ")" + FTOP, "Boş alan"),
             ("sum by (host, schema, table) (" + TS % "data_length" + ")" + FTOP, "Veri"),
             ("100 * sum by (host, schema, table) (" + TS % "data_free" + ") / clamp_min(sum by (host, schema, table) (mysql_info_schema_table_size{@T, @D, component=~\"data_length|data_free\"}), 1)" + FTOP, "Boş oranı %")],
            ["host", "schema", "table"], w=12, h=10, sort=("Boş alan", True),
            cols={"Boş alan": {"unit": "bytes", "th": steps(("green", None), ("orange", 1073741824), ("red", 10737418240))},
                  "Veri": {"unit": "bytes"},
                  "Boş oranı %": {"unit": "percent", "decimals": 0, "th": steps(("green", None), ("orange", 20), ("red", 50))}},
            desc="100 MB üzeri boş alanı olan tablolar. Yüksek oran: silinen verinin alanı geri verilmemiş; "
                 "bakım penceresinde OPTIMIZE TABLE (veya pt-online-schema-change) adayı. "
                 "DİKKAT: innodb_file_per_table=OFF ise ya da tablo ortak/genel tablespace'teyse data_free tablonun değil "
                 "tüm tablespace'in boş alanıdır; aynı değeri gösteren çok sayıda tablo sahte adaydır, OPTIMIZE alanı geri vermez.")

    os_rows(b)
    service_rows(b, "mysql.*|mysqld.*|mariadb.*", "mysqld.*|mariadbd.*",
                 "MySQL tek süreçtir (mysqld): süreç sayısı 1 olmalı. Her bağlantı bir thread'dir; thread sayısındaki ani artış bağlantı fırtınasıdır.")
    return b


# --------------------------------------------------------------------------- #
# MongoDB (Percona mongodb_exporter; eski adlar 'or' ile yedekli)
# --------------------------------------------------------------------------- #
def mongodb():
    b = Board("dba-mongodb-overview", "MongoDB - Detaylı (DBA)", ["mongodb", "dba-toolkit"],
              "mongodb_exporter (Percona yeni ve eski/uyumlu metrik adları) + node/systemd/process exporter + HAProxy. Değişkenler: job → cluster → instance → host → database.",
              {"@D": 'database=~"$database"'})
    b.chain("mongodb_up", 'mongodb_dbstats_dataSize{job=~"$job", cluster=~"$cluster", instance=~"$instance"}', "database", default_job="mongodb")

    b.row("Genel Durum")
    b.stat("Durum", "mongodb_up{@T}", w=3, legend="{{host}}", mappings=UP_MAP, th=TH_UP, graph=False)
    b.stat("Replica set rolü", "max by (host) (mongodb_rs_myState{@T} or mongodb_mongod_replset_my_state{@T})", w=3,
           legend="{{host}}", graph=False, th=steps(("blue", None)),
           mappings=vmap({1: ("PRIMARY", "green"), 2: ("SECONDARY", "blue"), 7: ("ARBITER", "super-light-blue"),
                          3: ("RECOVERING", "orange"), 8: ("DOWN", "red"), 0: ("STARTUP", "orange")}))
    b.stat("Uptime", "max by (host) (mongodb_ss_uptime{@T} or mongodb_instance_uptime_seconds{@T})", unit="s", w=3,
           legend="{{host}}", th=steps(("red", None), ("orange", 300), ("green", 3600)), graph=False)
    b.stat("Bağlantı kullanımı",
           '100 * max by (host) (mongodb_ss_connections{@T, conn_type="current"} or mongodb_connections{@T, state="current"})'
           ' / (max by (host) (mongodb_ss_connections{@T, conn_type="current"} or mongodb_connections{@T, state="current"})'
           ' + max by (host) (mongodb_ss_connections{@T, conn_type="available"} or mongodb_connections{@T, state="available"}))',
           unit="percent", w=3, legend="{{host}}", th=TH_PCT)
    b.stat("İşlem / sn", "sum by (host) (rate(mongodb_ss_opcounters{@T}[RATE]) or rate(mongodb_op_counters_total{@T}[RATE]))",
           unit="ops", w=3, legend="{{host}}", color_mode="value")
    b.stat("WiredTiger cache doluluğu",
           "100 * max by (host) (mongodb_ss_wt_cache_bytes_currently_in_the_cache{@T}) / max by (host) (mongodb_ss_wt_cache_maximum_bytes_configured{@T})",
           unit="percent", w=3, legend="{{host}}", th=steps(("green", None), ("orange", 90), ("red", 95)),
           desc="%80'de eviction başlar, %95'te uygulama thread'leri eviction'a katılır ve gecikme artar.")
    b.stat("Kuyrukta bekleyen işlem",
           'max by (host) (mongodb_ss_globalLock_currentQueue{@T, count_type="total"} or mongodb_mongod_global_lock_current_queue{@T, type="total"})',
           w=3, legend="{{host}}", th=steps(("green", None), ("orange", 10), ("red", 50)))
    b.stat("Replikasyon gecikmesi", "max by (host) (mongodb_mongod_replset_member_replication_lag{@T})", unit="s", w=3,
           legend="{{host}}", th=steps(("green", None), ("orange", 10), ("red", 60)),
           desc="Eski/uyumlu metrik adı gerekir (Percona: --compatible-mode). Yeni adlarla aşağıdaki optime panelini kullanın.")

    b.row("İşlemler ve Gecikme")
    b.ts("İşlem türleri / sn",
         [("sum by (host, legacy_op_type, type) (rate(mongodb_ss_opcounters{@T}[RATE]) or rate(mongodb_op_counters_total{@T}[RATE]))",
           "{{host}} {{legacy_op_type}}{{type}}")], unit="ops", w=8)
    b.ts("Replikasyon işlemleri (secondary'de uygulanan) / sn",
         [("sum by (host, legacy_op_type, type) (rate(mongodb_ss_opcountersRepl{@T}[RATE]) or rate(mongodb_op_counters_repl_total{@T}[RATE]))",
           "{{host}} {{legacy_op_type}}{{type}}")], unit="ops", w=8)
    b.ts("Ortalama işlem gecikmesi",
         [("sum by (host, op_type) (rate(mongodb_ss_opLatencies_latency{@T}[RATE])) / clamp_min(sum by (host, op_type) (rate(mongodb_ss_opLatencies_ops{@T}[RATE])), 0.001)",
           "{{host}} {{op_type}}")], unit="µs", w=8, th=steps(("green", None), ("orange", 10000), ("red", 100000)),
         desc="reads / writes / commands için ortalama süre (mikrosaniye).")
    b.ts("Doküman işlemleri / sn",
         [("sum by (host, doc_op_type, state) (rate(mongodb_ss_metrics_document{@T}[RATE]) or rate(mongodb_mongod_metrics_document_total{@T}[RATE]))",
           "{{host}} {{doc_op_type}}{{state}}")], unit="ops", w=8)
    b.ts("Taranan / dönen oranı (index verimliliği)",
         [("sum by (host) (rate(mongodb_ss_metrics_queryExecutor_scannedObjects{@T}[RATE])) / clamp_min(sum by (host) (rate(mongodb_ss_metrics_document{@T, doc_op_type=\"returned\"}[RATE])), 0.001)",
           "{{host}} doküman taranan/dönen"),
          ("sum by (host) (rate(mongodb_ss_metrics_queryExecutor_scanned{@T}[RATE])) / clamp_min(sum by (host) (rate(mongodb_ss_metrics_document{@T, doc_op_type=\"returned\"}[RATE])), 0.001)",
           "{{host}} index anahtarı taranan/dönen")], w=8, th=steps(("green", None), ("orange", 100), ("red", 1000)),
         desc="Doküman taranan/dönen > 100: COLLSCAN veya seçici olmayan index. Profiler / explain() ile inceleyin.")
    b.ts("Assert ve hata sayıları",
         [("sum by (host, assert_type, type) (rate(mongodb_ss_asserts{@T}[RATE]) or rate(mongodb_asserts_total{@T}[RATE]))",
           "{{host}} {{assert_type}}{{type}}")], unit="ops", w=8, th=TH_ZERO_BAD)

    b.row("Bağlantılar, Kilitler, Cursor'lar")
    b.ts("Bağlantılar",
         [('max by (host, conn_type) (mongodb_ss_connections{@T, conn_type=~"current|active"})', "{{host}} {{conn_type}}"),
          ('max by (host) (mongodb_connections{@T, state="current"})', "{{host}} current")], w=8)
    b.ts("Global lock kuyruğu",
         [('max by (host, count_type, type) (mongodb_ss_globalLock_currentQueue{@T, count_type=~"readers|writers"} or mongodb_mongod_global_lock_current_queue{@T, type=~"reader|writer"})',
           "{{host}} {{count_type}}{{type}}")], w=8, th=steps(("green", None), ("orange", 10)))
    b.ts("WiredTiger işlem bileti (kullanımda)",
         [("max by (host, txn_rw_type) (mongodb_ss_wt_concurrentTransactions_out{@T})", "{{host}} {{txn_rw_type}} kullanımda"),
          ("max by (host, txn_rw_type) (mongodb_ss_wt_concurrentTransactions_available{@T})", "{{host}} {{txn_rw_type}} boş")],
         w=8, desc="Boş bilet 0'a inerse yeni işlemler kuyruğa girer (storage katmanı doygun).")
    b.ts("Açık cursor ve zaman aşımı",
         [('max by (host, csr_type) (mongodb_ss_metrics_cursor_open{@T, csr_type=~"total|noTimeout|pinned"})', "{{host}} açık {{csr_type}}"),
          ("sum by (host) (rate(mongodb_ss_metrics_cursor_timedOut{@T}[RATE]))", "{{host}} timeout/sn")], w=12,
         desc="noTimeout cursor'lar kapanmazsa bellek tüketir.")
    b.ts("Ağ trafiği",
         [("sum by (host) (rate(mongodb_ss_network_bytesIn{@T}[RATE]))", "{{host}} gelen"),
          ("sum by (host) (rate(mongodb_ss_network_bytesOut{@T}[RATE]))", "{{host}} giden")], unit="Bps", w=12)

    b.row("WiredTiger ve Bellek")
    b.ts("WiredTiger cache",
         [("max by (host) (mongodb_ss_wt_cache_bytes_currently_in_the_cache{@T})", "{{host}} kullanılan"),
          ("max by (host) (mongodb_ss_wt_cache_tracked_dirty_bytes_in_the_cache{@T})", "{{host}} dirty"),
          ("max by (host) (mongodb_ss_wt_cache_maximum_bytes_configured{@T})", "{{host}} maksimum")], unit="bytes", w=8,
         desc="Dirty oranı %20'yi aşarsa uygulama thread'leri yazmaları beklemeye başlar.")
    b.ts("Cache'e diskten okunan / diske yazılan",
         [("sum by (host) (rate(mongodb_ss_wt_cache_bytes_read_into_cache{@T}[RATE]))", "{{host}} okunan"),
          ("sum by (host) (rate(mongodb_ss_wt_cache_bytes_written_from_cache{@T}[RATE]))", "{{host}} yazılan")],
         unit="Bps", w=8, desc="Sürekli yüksek okuma: çalışma kümesi cache'e sığmıyor.")
    b.ts("Süreç belleği",
         [('max by (host) (mongodb_ss_mem_resident{@T} * 1048576 or mongodb_memory{@T, type="resident"} * 1048576)', "{{host}} resident"),
          ('max by (host) (mongodb_ss_mem_virtual{@T} * 1048576 or mongodb_memory{@T, type="virtual"} * 1048576)', "{{host}} virtual")],
         unit="bytes", w=8)

    b.row("Replica Set")
    b.stat("Üye durumları",
           "max by (host, member_idx, member_state) (mongodb_rs_members_state{@T})", w=12, h=6,
           legend="{{host}} → üye {{member_idx}}", graph=False, th=steps(("blue", None)),
           mappings=vmap({1: ("PRIMARY", "green"), 2: ("SECONDARY", "blue"), 7: ("ARBITER", "super-light-blue"),
                          3: ("RECOVERING", "orange"), 8: ("DOWN", "red"), 6: ("UNKNOWN", "red")}))
    b.ts("Üye optime farkı (en ileri üyeye göre)",
         ["max by (host) (mongodb_rs_members_optimeDate{@T}) - on (host) group_right mongodb_rs_members_optimeDate{@T}"],
         unit="ms", w=12, th=steps(("green", None), ("orange", 10000), ("red", 60000)),
         desc="Her üyenin optime'ı ile en ileri üye arasındaki fark (ms). Yeni Percona adlarıyla replikasyon gecikmesi.")
    b.ts("Oplog penceresi (saat)",
         [("(max by (host) (mongodb_mongod_replset_oplog_head_timestamp{@T}) - max by (host) (mongodb_mongod_replset_oplog_tail_timestamp{@T})) / 3600", "{{host}}")],
         unit="h", w=12, th=steps(("red", None), ("orange", 12), ("green", 24)),
         desc="Bir secondary bu süreden uzun koparsa initial sync gerekir. 24 saatin altı riskli. (Eski/uyumlu ad gerekir.)")
    b.ts("Elections (24 saat)",
         [("increase(mongodb_ss_electionMetrics_electionTimeout_called{@T}[24h]) + increase(mongodb_ss_electionMetrics_stepUpCmd_called{@T}[24h])", "{{host}}")],
         w=12, th=TH_ZERO_BAD, bars=True, desc="Seçim (election) = primary değişimi. Planlı değilse ağ / node sorunları.")

    b.row("Veritabanları (dbstats collector)")
    b.bars("Veri boyutu", "sum by (host, database) (mongodb_dbstats_dataSize{@T, @D})", "{{host}} {{database}}",
           unit="bytes", w=8, desc="--collector.dbstats gerekir.")
    b.bars("Index boyutu", "sum by (host, database) (mongodb_dbstats_indexSize{@T, @D})", "{{host}} {{database}}",
           unit="bytes", w=8, desc="Index'lerin toplamı WiredTiger cache'e sığmalı.")
    b.bars("Depolama / veri oranı (sıkıştırma + boş alan)",
           "sum by (host, database) (mongodb_dbstats_storageSize{@T, @D}) / sum by (host, database) (mongodb_dbstats_dataSize{@T, @D})",
           "{{host}} {{database}}", unit="none", w=8)

    haproxy_rows(b)
    os_rows(b)
    service_rows(b, "mongod.*|mongos.*|mongodb.*", "mongod.*|mongos.*")
    return b


# --------------------------------------------------------------------------- #
# Couchbase 7.6 (yerleşik /metrics)
# --------------------------------------------------------------------------- #
def couchbase():
    b = Board("dba-couchbase-overview", "Couchbase 7.6 - Detaylı (DBA)", ["couchbase", "dba-toolkit"],
              "Couchbase Server yerleşik Prometheus metrikleri + node/systemd/process exporter. Değişkenler: job → cluster → instance → host → database (bucket).",
              {"@D": 'bucket=~"$database"'})
    b.chain("sys_mem_total", 'kv_curr_items{job=~"$job", cluster=~"$cluster", instance=~"$instance"}', "bucket", default_job="couchbase")

    b.row("Küme Durumu")
    b.stat("Raporlayan node", "count(sys_mem_total{@T})", w=3, color_mode="value", graph=False)
    b.stat("Rebalance", "max(cm_rebalance_in_progress{@T})", w=3,
           mappings=vmap({0: ("Yok", "green"), 1: ("DEVAM EDİYOR", "orange")}), th=steps(("green", None), ("orange", 1)), graph=False)
    b.stat("CPU (node)", "sys_cpu_utilization_rate{@T}", unit="percent", w=6, legend="{{host}}", th=TH_PCT)
    b.stat("Boş RAM (node)", "100 * sys_mem_actual_free{@T} / sys_mem_total{@T}", unit="percent", w=6, legend="{{host}}",
           th=steps(("red", None), ("orange", 10), ("green", 20)))
    b.stat("Temp OOM (5 dk)", "sum(increase(kv_ep_tmp_oom_errors{@T, @D}[5m]))", w=3, th=TH_ZERO_BAD, graph=False)
    b.stat("XDCR bekleyen", "sum(xdcr_changes_left_total{@T})", w=3, th=steps(("green", None), ("orange", 10000), ("red", 100000)))

    b.row("Bucket Performansı")
    b.ts("İşlem / sn (bucket)", [("sum by (bucket) (rate(kv_ops{@T, @D}[RATE]))", "{{bucket}}")], unit="ops", w=8)
    b.ts("İşlem türleri / sn", [('sum by (op) (rate(kv_ops{@T, @D}[RATE]))', "{{op}}")], unit="ops", w=8)
    b.ts("Bellek kullanımı (quota %)",
         [("100 * sum by (bucket) (kv_mem_used_bytes{@T, @D}) / sum by (bucket) (kv_ep_max_size{@T, @D})", "{{bucket}} kullanım"),
          ("100 * sum by (bucket) (kv_ep_mem_high_wat{@T, @D}) / sum by (bucket) (kv_ep_max_size{@T, @D})", "{{bucket}} high water")],
         unit="percent", w=8, maxv=100)
    b.ts("Active resident ratio",
         [('avg by (bucket) (kv_vb_perc_mem_resident_ratio{@T, @D, state="active"})', "{{bucket}}")],
         unit="percent", w=8, maxv=100, th=steps(("red", None), ("orange", 20), ("green", 50)))
    b.ts("Cache miss oranı",
         [('100 * sum by (bucket) (rate(kv_ops{@T, @D, op="get", result="miss"}[RATE])) / clamp_min(sum by (bucket) (rate(kv_ops{@T, @D, op="get"}[RATE])), 0.0001)',
           "{{bucket}}")], unit="percent", w=8)
    b.ts("Diskten getirilen (bg fetch) / sn", [("sum by (bucket) (rate(kv_ep_bg_fetched{@T, @D}[RATE]))", "{{bucket}}")],
         unit="ops", w=8, desc="Bellekte olmayıp diskten okunan item'lar. Resident ratio düştükçe artar.")
    b.ts("Disk yazma kuyruğu", [("sum by (bucket) (kv_ep_queue_size{@T, @D}) + sum by (bucket) (kv_ep_flusher_todo{@T, @D})", "{{bucket}}")], w=8)
    b.ts("Ejection ve Temp OOM / sn",
         [("sum by (bucket) (rate(kv_ep_num_value_ejects{@T, @D}[RATE]))", "{{bucket}} ejection"),
          ("sum by (bucket) (rate(kv_ep_tmp_oom_errors{@T, @D}[RATE]))", "{{bucket}} temp OOM")], unit="ops", w=8)
    b.ts("Item sayısı", [("sum by (bucket) (kv_curr_items{@T, @D})", "{{bucket}}")], w=8)
    b.ts("Bucket disk boyutu", [("sum by (bucket) (couch_docs_actual_disk_size{@T, @D})", "{{bucket}}")], unit="bytes", w=12)
    b.ts("KV bağlantıları", [("max by (host) (kv_curr_connections{@T})", "{{host}}")], w=12)

    b.row("XDCR, Query, Index")
    b.ts("XDCR bekleyen değişiklikler", [("xdcr_changes_left_total{@T}", "")], w=8)
    b.ts("N1QL istek / sn",
         [("sum(rate(n1ql_requests{@T}[RATE]))", "toplam"), ("sum(rate(n1ql_requests_1000ms{@T}[RATE]))", "> 1 sn"),
          ("sum(rate(n1ql_requests_5000ms{@T}[RATE]))", "> 5 sn")], unit="reqps", w=8)
    b.ts("Ortalama sorgu süresi",
         [("sum(rate(n1ql_request_time{@T}[RATE])) / clamp_min(sum(rate(n1ql_requests{@T}[RATE])), 0.0001) / 1e9", "ortalama")],
         unit="s", w=8)
    b.ts("Index bellek kullanımı (%)",
         [("100 * max by (host) (index_memory_used_total{@T}) / max by (host) (index_memory_quota{@T})", "{{host}}")],
         unit="percent", w=12, maxv=100, th=steps(("green", None), ("orange", 80), ("red", 90)))
    b.ts("Index bekleyen mutasyon", [("sum by (host) (index_num_docs_pending{@T})", "{{host}}")], w=12)

    os_rows(b)
    service_rows(b, "couchbase.*", "beam.smp|memcached|indexer|cbq-engine|goxdcr|projector")
    return b


# --------------------------------------------------------------------------- #
# Tüm veritabanları tek sayfa (fleet)
# --------------------------------------------------------------------------- #
def fleet():
    b = Board("dba-fleet-overview", "Tüm Veritabanları - Tek Sayfa (DBA)", ["fleet", "dba-toolkit"],
              "PostgreSQL, MySQL, MongoDB, Couchbase, HAProxy, Patroni ve OS durumunu tek ekranda gösterir. Değişkenler: job → cluster → instance → host.")
    b.var_datasource()
    b.var_query("job", "Job", 'label_values(up{db_type!=""}, job)')
    b.var_query("cluster", "Cluster", 'label_values(up{job=~"$job"}, cluster)')
    b.var_query("instance", "Instance", 'label_values(up{job=~"$job", cluster=~"$cluster"}, instance)')
    b.var_query("host", "Host", 'label_values(up{job=~"$job", cluster=~"$cluster", instance=~"$instance"}, host)')
    UPS = '{job=~"$job", cluster=~"$cluster", instance=~"$instance", db_type!=""}'

    b.row("Envanter ve Erişilebilirlik")
    b.stat("Çalışan hedefler (db_type)", "count by (db_type) (up" + UPS + " == 1)", w=8, h=5, legend="{{db_type}}",
           color_mode="value", graph=False, th=steps(("green", None)))
    b.stat("Erişilemeyen hedef", "count(up" + UPS + " == 0) or vector(0)", w=4, h=5, th=TH_ZERO_BAD, graph=False,
           desc="Prometheus'un scrape edemediği DB exporter hedefleri. 0 olmalı.")
    b.stat("Erişilemeyen OS hedefi", 'count(up{host=~"$host", exporter=~"node|windows"} == 0) or vector(0)', w=4, h=5,
           th=TH_ZERO_BAD, graph=False)
    b.stat("Failed systemd unit", 'count((systemd_unit_state{host=~"$host", state="failed"} == 1) or (node_systemd_unit_state{host=~"$host", state="failed"} == 1)) or vector(0)',
           w=4, h=5, th=TH_ZERO_BAD, graph=False)
    b.stat("DOWN HAProxy backend sunucusu",
           'count((haproxy_server_status{cluster=~"$cluster", role="haproxy", state="UP"} == 0) or (haproxy_server_up{cluster=~"$cluster", role="haproxy"} == 0)) or vector(0)',
           w=4, h=5, th=TH_ZERO_BAD, graph=False)
    b.table("Tüm hedefler (DOWN olanlar üstte)", [("up" + UPS, "Durum")],
            ["db_type", "env", "cluster", "role", "host", "instance", "job", "exporter", "os"], h=10,
            cols={"Durum": {"map": UP_MAP, "th": TH_UP}}, sort=("Durum", False))

    b.row("PostgreSQL")
    b.table("PostgreSQL instance'ları",
            [("max by (cluster, host, instance) (pg_up{@T})", "Durum"),
             ("max by (cluster, host, instance) (pg_replication_is_replica{@T})", "Rol"),
             ("100 * sum by (cluster, host, instance) (pg_stat_database_numbackends{@T}) / max by (cluster, host, instance) (pg_settings_max_connections{@T})", "Bağlantı %"),
             ("max by (cluster, host, instance) (pg_stat_activity_max_tx_duration{@T})", "En uzun tx"),
             ("max by (cluster, host, instance) (pg_replication_lag_seconds{@T} or pg_replication_lag{@T})", "Replika gecikmesi"),
             ("100 * sum by (cluster, host, instance) (rate(pg_stat_database_blks_hit{@T}[15m])) / clamp_min(sum by (cluster, host, instance) (rate(pg_stat_database_blks_hit{@T}[15m]) + rate(pg_stat_database_blks_read{@T}[15m])), 0.001)", "Cache hit %"),
             ("count by (cluster, host, instance) (pg_replication_slot_slot_is_active{@T} == 0)", "Pasif slot")],
            ["cluster", "host", "instance"], h=8,
            cols={"Durum": {"map": UP_MAP, "th": TH_UP},
                  "Rol": {"map": vmap({0: ("PRIMARY", "green"), 1: ("REPLICA", "blue")}), "th": steps(("blue", None))},
                  "Bağlantı %": {"unit": "percent", "decimals": 0, "th": TH_PCT},
                  "En uzun tx": {"unit": "s", "th": steps(("green", None), ("orange", 300), ("red", 1800))},
                  "Replika gecikmesi": {"unit": "s", "th": steps(("green", None), ("orange", 30), ("red", 300))},
                  "Cache hit %": {"unit": "percent", "decimals": 2, "th": steps(("red", None), ("orange", 95), ("green", 99))},
                  "Pasif slot": {"th": TH_ZERO_BAD}})
    b.stat("Patroni: leader rolleri", 'max by (scope, host) (patroni_primary{host=~"$host"} or patroni_master{host=~"$host"})',
           w=12, h=5, legend="{{scope}} {{host}}", graph=False, th=steps(("blue", None)),
           mappings=vmap({0: ("REPLICA", "blue"), 1: ("LEADER", "green")}))
    b.stat("Patroni: leader'sız cluster / pause",
           ['max by (scope) (patroni_cluster_unlocked{host=~"$host"})', 'max by (scope) (patroni_is_paused{host=~"$host"})'],
           w=12, h=5, graph=False, th=TH_ZERO_BAD,
           mappings=vmap({0: ("OK", "green"), 1: ("SORUN", "red")}),
           desc="Birinci değer: cluster unlocked (leader yok); ikinci değer: pause modu (otomatik failover kapalı).")

    b.row("MySQL")
    b.table("MySQL instance'ları",
            [("max by (cluster, host, instance) (mysql_up{@T})", "Durum"),
             ("max by (cluster, host, instance) (mysql_global_variables_read_only{@T})", "read_only"),
             ("100 * max by (cluster, host, instance) (mysql_global_status_threads_connected{@T}) / max by (cluster, host, instance) (mysql_global_variables_max_connections{@T})", "Bağlantı %"),
             ("max by (cluster, host, instance) (mysql_global_status_threads_running{@T})", "Çalışan thread"),
             ("max by (cluster, host, instance) (mysql_slave_status_seconds_behind_master{@T} or mysql_slave_status_seconds_behind_source{@T})", "Replika gecikmesi"),
             ("sum by (cluster, host, instance) (rate(mysql_global_status_slow_queries{@T}[15m]))", "Yavaş sorgu/sn")],
            ["cluster", "host", "instance"], h=8,
            cols={"Durum": {"map": UP_MAP, "th": TH_UP},
                  "read_only": {"map": vmap({0: ("YAZILABİLİR", "green"), 1: ("READ ONLY", "blue")}), "th": steps(("blue", None))},
                  "Bağlantı %": {"unit": "percent", "decimals": 0, "th": TH_PCT},
                  "Çalışan thread": {"th": steps(("green", None), ("orange", 20), ("red", 50))},
                  "Replika gecikmesi": {"unit": "s", "th": steps(("green", None), ("orange", 30), ("red", 300))},
                  "Yavaş sorgu/sn": {"decimals": 2, "th": steps(("green", None), ("orange", 1), ("red", 5))}})

    b.row("MongoDB")
    b.table("MongoDB instance'ları",
            [("max by (cluster, host, instance) (mongodb_up{@T})", "Durum"),
             ("max by (cluster, host, instance) (mongodb_rs_myState{@T} or mongodb_mongod_replset_my_state{@T})", "Rol"),
             ('max by (cluster, host, instance) (mongodb_ss_connections{@T, conn_type="current"} or mongodb_connections{@T, state="current"})', "Bağlantı"),
             ("100 * max by (cluster, host, instance) (mongodb_ss_wt_cache_bytes_currently_in_the_cache{@T}) / max by (cluster, host, instance) (mongodb_ss_wt_cache_maximum_bytes_configured{@T})", "WT cache %"),
             ('max by (cluster, host, instance) (mongodb_ss_globalLock_currentQueue{@T, count_type="total"} or mongodb_mongod_global_lock_current_queue{@T, type="total"})', "Kuyruk"),
             ("max by (cluster, host, instance) (mongodb_mongod_replset_member_replication_lag{@T})", "Replika gecikmesi")],
            ["cluster", "host", "instance"], h=8,
            cols={"Durum": {"map": UP_MAP, "th": TH_UP},
                  "Rol": {"map": vmap({1: ("PRIMARY", "green"), 2: ("SECONDARY", "blue"), 7: ("ARBITER", "super-light-blue"), 8: ("DOWN", "red")}),
                          "th": steps(("blue", None))},
                  "WT cache %": {"unit": "percent", "decimals": 0, "th": steps(("green", None), ("orange", 90), ("red", 95))},
                  "Kuyruk": {"th": steps(("green", None), ("orange", 10), ("red", 50))},
                  "Replika gecikmesi": {"unit": "s", "th": steps(("green", None), ("orange", 10), ("red", 60))}})

    b.row("Couchbase")
    b.table("Couchbase node'ları",
            [("max by (cluster, host, instance) (sys_cpu_utilization_rate{@T})", "CPU %"),
             ("100 * max by (cluster, host, instance) (sys_mem_actual_free{@T}) / max by (cluster, host, instance) (sys_mem_total{@T})", "Boş RAM %"),
             ("sum by (cluster, host, instance) (rate(kv_ops{@T}[15m]))", "KV işlem/sn"),
             ("sum by (cluster, host, instance) (increase(kv_ep_tmp_oom_errors{@T}[1h]))", "Temp OOM (1 sa)"),
             ("sum by (cluster, host, instance) (kv_ep_queue_size{@T})", "Disk kuyruğu")],
            ["cluster", "host", "instance"], h=8,
            cols={"CPU %": {"unit": "percent", "decimals": 0, "th": TH_PCT},
                  "Boş RAM %": {"unit": "percent", "decimals": 0, "th": steps(("red", None), ("orange", 10), ("green", 20))},
                  "KV işlem/sn": {"decimals": 0},
                  "Temp OOM (1 sa)": {"decimals": 0, "th": TH_ZERO_BAD},
                  "Disk kuyruğu": {"th": steps(("green", None), ("orange", 100000), ("red", 1000000))}})

    b.row("İşletim Sistemi (tüm host'lar)")
    b.bars("CPU kullanımı - en yüksek 15 host",
           'topk(15, 100 * (1 - avg by (host) (rate(node_cpu_seconds_total{host=~"$host", mode="idle"}[5m]))))', "{{host}}",
           unit="percent", w=8, th=TH_PCT, maxv=100)
    b.bars("RAM kullanımı - en yüksek 15 host",
           'topk(15, 100 * (1 - node_memory_MemAvailable_bytes{host=~"$host"} / node_memory_MemTotal_bytes{host=~"$host"}))', "{{host}}",
           unit="percent", w=8, th=steps(("green", None), ("orange", 85), ("red", 95)), maxv=100)
    b.bars("Disk doluluğu - en dolu 15 mount point",
           'topk(15, 100 * (1 - node_filesystem_avail_bytes{host=~"$host", ' + FS_FILTER + '} / node_filesystem_size_bytes{host=~"$host", ' + FS_FILTER + '}))',
           "{{host}} {{mountpoint}}", unit="percent", w=8, th=TH_PCT_DISK, maxv=100)
    b.bars("24 saat içinde dolacak diskler (tahmini boş alan)",
           'bottomk(15, predict_linear(node_filesystem_avail_bytes{host=~"$host", ' + FS_FILTER + '}[6h], 86400) < 0)',
           "{{host}} {{mountpoint}}", unit="bytes", w=12, th=steps(("red", None)),
           desc="Boş görünmesi iyidir: hiçbir disk 24 saat içinde dolmuyor.")
    b.bars("Disk yazma gecikmesi - en yüksek 15 (ms)",
           'topk(15, 1000 * rate(node_disk_write_time_seconds_total{host=~"$host", ' + DISK_FILTER + '}[5m]) / clamp_min(rate(node_disk_writes_completed_total{host=~"$host", ' + DISK_FILTER + '}[5m]), 0.001))',
           "{{host}} {{device}}", unit="ms", w=12, th=steps(("green", None), ("orange", 10), ("red", 50)))
    return b


def main():
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "grafana", "dashboards")
    os.makedirs(out_dir, exist_ok=True)
    """Kullanım: python3 tools/build_dashboards.py mysql   -> sadece mysql-overview.json
                 python3 tools/build_dashboards.py all     -> hepsi
    Ortak fonksiyonlar (OS, servis) tüm dashboard'larda kullanılır; bir DB üzerinde çalışırken
    diğer JSON'lar istemeden değişmesin diye hedef açıkça verilir."""
    boards = (("fleet-overview", fleet), ("postgresql-overview", postgresql), ("mysql-overview", mysql),
              ("mongodb-overview", mongodb), ("couchbase-overview", couchbase))
    wanted = [a.lower() for a in sys.argv[1:]]
    if not wanted:
        sys.exit("Hedef verin: " + " | ".join(n.split("-")[0] for n, _ in boards) + " | all")
    for name, fn in boards:
        if "all" not in wanted and name.split("-")[0] not in wanted:
            continue
        path = os.path.join(out_dir, name + ".json")
        board = fn()
        board.dump(path)
        print("yazıldı: %s (%d panel)" % (os.path.normpath(path), len(board.panels)))


if __name__ == "__main__":
    main()
