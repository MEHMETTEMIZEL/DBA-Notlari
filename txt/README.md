# Scriptlerin .txt kopyaları

Bazı kurumsal bilgisayarlar GitHub'da `.py` dosyalarını göstermiyor. Bu klasördeki dosyalar asıl scriptlerin **birebir aynısıdır**; sadece uzantıları `.txt`'dir.

| Dosya | Asıl script | Ne yapar |
|---|---|---|
| [pg_config_advisor.py.txt](pg_config_advisor.py.txt) | `postgresql/advisor/` | PostgreSQL konfig skoru ve öneriler |
| [pg_log_report.py.txt](pg_log_report.py.txt) | `postgresql/logs/` | PostgreSQL log → HTML rapor |
| [mysql_config_advisor.py.txt](mysql_config_advisor.py.txt) | `mysql/advisor/` | MySQL konfig skoru ve öneriler |
| [mysql_slowlog_report.py.txt](mysql_slowlog_report.py.txt) | `mysql/logs/` | MySQL slow log → HTML rapor |
| [cb_config_advisor.py.txt](cb_config_advisor.py.txt) | `couchbase/advisor/` | Couchbase konfig skoru ve öneriler |

## Sunucuya taşıma

1. Dosyayı aç → sağ üstteki **Copy raw file** (📋) butonuna tıkla.
2. Sunucuda dosyayı `.py` uzantısıyla oluştur ve yapıştır:
   ```bash
   vi pg_log_report.py
   ```
3. Çalıştır:
   ```bash
   python3 pg_log_report.py --help
   ```

> Python dosya uzantısına bakmaz: dosyayı `.txt` adıyla kaydetsen bile `python3 pg_log_report.py.txt --help` çalışır.

Yapıştırma sonrası dosyanın eksiksiz geldiğini kontrol etmek için son satır `main()` olmalı:
```bash
tail -2 pg_log_report.py
```
