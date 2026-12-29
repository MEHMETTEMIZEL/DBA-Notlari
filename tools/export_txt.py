#!/usr/bin/env python3
"""Çalıştırılabilir scriptlerin .txt kopyalarını txt/ klasörüne üretir.

Bazı kurumsal bilgisayarlar GitHub'da .py dosyalarını göstermez/engeller; .txt
kopyası tarayıcıda açılıp kopyalanabilir. İçerik birebir aynıdır.

Kullanım:  python3 tools/export_txt.py
(Scriptlerden birini değiştirdikten sonra mutlaka çalıştırın; tests/run_tests.py
kopyaların güncel olup olmadığını kontrol eder.)
"""
import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SCRIPTS = [
    "postgresql/advisor/pg_config_advisor.py",
    "postgresql/logs/pg_log_report.py",
    "mysql/advisor/mysql_config_advisor.py",
    "mysql/logs/mysql_slowlog_report.py",
    "couchbase/advisor/cb_config_advisor.py",
    "tools/pyfmt.py",
]
OUT = "txt"


def txt_path(rel):
    return os.path.join(ROOT, OUT, os.path.basename(rel) + ".txt")


def main():
    os.makedirs(os.path.join(ROOT, OUT), exist_ok=True)
    for rel in SCRIPTS:
        with open(os.path.join(ROOT, rel), "rb") as f:
            data = f.read()
        dst = txt_path(rel)
        old = open(dst, "rb").read() if os.path.exists(dst) else None
        if old == data:
            print("güncel: " + os.path.relpath(dst, ROOT))
            continue
        with open(dst, "wb") as f:
            f.write(data)
        print("yazıldı: " + os.path.relpath(dst, ROOT))


if __name__ == "__main__":
    main()
