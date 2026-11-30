#!/usr/bin/env python3
"""Scriptlerdeki ortak blokları senkronize eder.

Her script tek dosya kalsın diye (kopyala-yapıştır ile taşınabilsin) ortak kod
import edilmez, kopyalanır:
  COMMON: danışmanlar (OS kontrolleri + rapor)  kaynak: pg_config_advisor.py
  REPORT: log raporları (SQL fingerprint + HTML/SVG)  kaynak: pg_log_report.py
Ortak kodu sadece kaynak dosyada düzenleyin, sonra bu scripti çalıştırın.

Kullanım:  python3 tools/sync_common.py
"""
import os
import re

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
BLOCKS = [
    ("COMMON", "postgresql/advisor/pg_config_advisor.py",
     ["mysql/advisor/mysql_config_advisor.py", "couchbase/advisor/cb_config_advisor.py"]),
    ("REPORT", "postgresql/logs/pg_log_report.py",
     ["mysql/logs/mysql_slowlog_report.py"]),
]


def main():
    for name, source, targets in BLOCKS:
        sync(re.compile(r"# === %s-BEGIN ===.*?# === %s-END ===" % (name, name), re.S), source, targets)


def sync(pattern, source, targets):
    with open(os.path.join(ROOT, source), encoding="utf-8") as f:
        block = pattern.search(f.read()).group(0)
    PATTERN = pattern
    for t in targets:
        path = os.path.join(ROOT, t)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        new = PATTERN.sub(lambda _m: block, text, count=1)
        if new == text:
            print("güncel: " + t)
            continue
        with open(path, "w", encoding="utf-8") as f:
            f.write(new)
        print("güncellendi: " + t)


if __name__ == "__main__":
    main()
