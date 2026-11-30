-- =============================================================================
-- PostgreSQL 15 -> 18 Upgrade Hazırlık Kontrolü
-- -----------------------------------------------------------------------------
-- * SALT-OKUNUR: sadece SELECT çalıştırır, hiçbir şeyi değiştirmez.
-- * Superuser ile çalıştırın (pg_authid ve pg_hba_file_rules için gerekli).
-- * Primary üzerinde çalıştırın.
-- * Bölüm 4-8 veritabanı bazlıdır: HER veritabanına bağlanıp tekrar çalıştırın.
--
-- Kullanım:
--   psql -X -d postgres -f pg18_upgrade_readiness.sql
--   veya içeriği kopyalayıp psql / DBeaver / pgAdmin'e yapıştırın.
--
-- Her sorgu "kontrol" ve "sonuc" sütunu döner. "sonuc" = 'AKSİYON' olan
-- satırlar upgrade öncesi ele alınmalıdır; 'BİLGİ' satırları planlama içindir.
-- =============================================================================


-- 1) SUNUCU ve CHECKSUM ------------------------------------------------------
-- PG18'de initdb varsayılan olarak data checksum'ları AÇIK oluşturur.
-- pg_upgrade eski ve yeni kümede checksum ayarının AYNI olmasını ister.
-- Eski küme 'off' ise yeni küme için: initdb --no-data-checksums
SELECT '1. Sunucu sürümü' AS kontrol,
       current_setting('server_version') AS deger,
       'BİLGİ' AS sonuc
UNION ALL
SELECT '1. Data checksums',
       current_setting('data_checksums'),
       CASE WHEN current_setting('data_checksums') = 'off'
            THEN 'AKSİYON: PG18 initdb --no-data-checksums ile kurulmalı (veya önce pg_checksums ile açılmalı)'
            ELSE 'OK' END
UNION ALL
SELECT '1. Rol (primary/replica)',
       CASE WHEN pg_is_in_recovery() THEN 'replica' ELSE 'primary' END,
       CASE WHEN pg_is_in_recovery() THEN 'AKSİYON: Bu scripti primary üzerinde çalıştırın' ELSE 'OK' END
UNION ALL
SELECT '1. password_encryption',
       current_setting('password_encryption'),
       CASE WHEN current_setting('password_encryption') = 'md5'
            THEN 'AKSİYON: PG18 MD5 şifreleri deprecated; scram-sha-256 kullanın'
            ELSE 'OK' END;


-- 2) VERİTABANLARI: boyut, encoding, collation -------------------------------
-- Collation sürüm uyuşmazlığı (özellikle OS/glibc değişirse) index bozulmasına
-- yol açabilir. Yeni sunucuda OS da değişiyorsa bu tabloyu saklayın.
SELECT '2. Veritabanı' AS kontrol,
       d.datname,
       pg_size_pretty(pg_database_size(d.datname)) AS boyut,
       pg_encoding_to_char(d.encoding)            AS encoding,
       d.datlocprovider                            AS locale_provider,
       d.datcollate,
       d.datcollversion                            AS kayitli_collation_surumu,
       pg_database_collation_actual_version(d.oid) AS gercek_collation_surumu,
       CASE WHEN d.datcollversion IS DISTINCT FROM pg_database_collation_actual_version(d.oid)
            THEN 'AKSİYON: collation sürümü uyuşmuyor, REINDEX planlayın'
            ELSE 'OK' END AS sonuc
FROM pg_database d
WHERE d.datallowconn
ORDER BY pg_database_size(d.datname) DESC;

-- Toplam boyut: pg_upgrade --copy süresi buna bağlıdır. Büyük kümelerde
-- --link veya PG18 ile gelen --swap modunu değerlendirin.
SELECT '2. Toplam küme boyutu' AS kontrol,
       pg_size_pretty(sum(pg_database_size(datname))) AS deger,
       'BİLGİ' AS sonuc
FROM pg_database WHERE datallowconn;


-- 3) KÜME GENELİ ENGELLEYİCİLER -----------------------------------------------
-- Bekleyen prepared transaction varken pg_upgrade çalışmaz.
SELECT '3. Prepared transaction' AS kontrol,
       count(*)::text AS deger,
       CASE WHEN count(*) > 0 THEN 'AKSİYON: COMMIT/ROLLBACK PREPARED ile temizleyin' ELSE 'OK' END AS sonuc
FROM pg_prepared_xacts;

-- PG15'ten upgrade'de logical replication slot'ları yeni kümeye TAŞINMAZ
-- (slot taşıma sadece kaynak PG17+ ise çalışır). Upgrade sonrası yeniden
-- oluşturulmalı; pasif slot'lar ayrıca WAL biriktirir.
SELECT '3. Replication slot' AS kontrol,
       slot_name, slot_type, plugin, database, active, wal_status,
       pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)) AS tutulan_wal,
       CASE WHEN slot_type = 'logical' THEN 'AKSİYON: upgrade sonrası yeniden oluşturulmalı'
            WHEN NOT active THEN 'AKSİYON: pasif slot, gerekli mi kontrol edin'
            ELSE 'BİLGİ' END AS sonuc
FROM pg_replication_slots;

-- MD5 ile saklanan şifreler (PG18'de deprecated, ileride kaldırılacak).
SELECT '3. MD5 şifreli rol' AS kontrol,
       rolname AS deger,
       'AKSİYON: scram-sha-256 ile şifreyi yeniden belirleyin' AS sonuc
FROM pg_authid
WHERE rolpassword LIKE 'md5%';

-- pg_hba.conf içinde md5 yöntemi kullanan satırlar.
SELECT '3. pg_hba md5 satırı' AS kontrol,
       line_number::text || ': ' || type || ' ' || array_to_string(database, ',')
         || ' ' || array_to_string(user_name, ',') || ' ' || coalesce(address, '') AS deger,
       'AKSİYON: scram-sha-256 yöntemine geçişi planlayın' AS sonuc
FROM pg_hba_file_rules
WHERE auth_method = 'md5';

-- PG16/17'de kaldırılan veya adı değişen parametreler (PG18 açılmaz!).
SELECT '3. Kaldırılan parametre' AS kontrol,
       name || ' = ' || setting AS deger,
       'AKSİYON: postgresql.conf''tan çıkarın' ||
       CASE name WHEN 'force_parallel_mode' THEN ' (yeni adı: debug_parallel_query)' ELSE '' END AS sonuc
FROM pg_settings
WHERE name IN ('vacuum_defer_cleanup_age', 'promote_trigger_file', 'force_parallel_mode',
               'old_snapshot_threshold', 'db_user_namespace', 'trace_recovery_messages')
  AND source NOT IN ('default', 'override');

-- Varsayılandan farklı tüm ayarlar: yeni kümenin postgresql.conf'unu
-- hazırlarken referans olarak saklayın.
SELECT '3. Özelleştirilmiş ayar' AS kontrol,
       name, setting, unit, source,
       'BİLGİ' AS sonuc
FROM pg_settings
WHERE source NOT IN ('default', 'override', 'client', 'session')
ORDER BY name;


-- ===== BU NOKTADAN SONRASI: HER VERİTABANINDA AYRI ÇALIŞTIRIN ===============

-- 4) EKLENTİLER ----------------------------------------------------------------
-- Her eklentinin PG18 için derlenmiş paketi yeni sunucuda kurulu olmalı
-- (postgis, pg_stat_statements, pg_partman, timescaledb, pgaudit vb.).
SELECT '4. Eklenti' AS kontrol,
       current_database() AS veritabani,
       e.extname, e.extversion AS kurulu_surum,
       a.default_version AS mevcut_en_yeni,
       CASE WHEN e.extversion <> a.default_version
            THEN 'AKSİYON: ALTER EXTENSION ... UPDATE değerlendirin'
            ELSE 'BİLGİ: PG18 paketinin varlığını doğrulayın' END AS sonuc
FROM pg_extension e
LEFT JOIN pg_available_extensions a ON a.name = e.extname
WHERE e.extname <> 'plpgsql'
ORDER BY e.extname;


-- 5) pg_upgrade'İ ENGELLEYEN reg* VERİ TİPLERİ ---------------------------------
-- Kullanıcı tablolarında bu OID referans tipleri varsa pg_upgrade durur.
SELECT '5. reg* tipli kolon' AS kontrol,
       current_database() AS veritabani,
       n.nspname || '.' || c.relname || '.' || a.attname AS kolon,
       format_type(a.atttypid, a.atttypmod) AS tip,
       'AKSİYON: kolonu text/oid tipine çevirin' AS sonuc
FROM pg_attribute a
JOIN pg_class c     ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE a.attnum > 0
  AND NOT a.attisdropped
  AND c.relkind IN ('r', 'm', 'p')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND a.atttypid IN ('regcollation'::regtype, 'regconfig'::regtype, 'regdictionary'::regtype,
                     'regnamespace'::regtype, 'regoper'::regtype, 'regoperator'::regtype,
                     'regproc'::regtype, 'regprocedure'::regtype);


-- 6) GEÇERSİZ INDEX'LER -----------------------------------------------------------
-- Yarım kalmış CREATE INDEX CONCURRENTLY sonucu oluşur; upgrade öncesi temizleyin.
SELECT '6. Geçersiz index' AS kontrol,
       current_database() AS veritabani,
       n.nspname || '.' || c.relname AS index_adi,
       'AKSİYON: REINDEX INDEX CONCURRENTLY veya DROP INDEX' AS sonuc
FROM pg_index i
JOIN pg_class c     ON c.oid = i.indexrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE NOT i.indisvalid;


-- 7) LARGE OBJECT SAYISI --------------------------------------------------------
-- Çok sayıda large object, pg_upgrade'in şema dump aşamasını ciddi uzatır.
SELECT '7. Large object' AS kontrol,
       current_database() AS veritabani,
       count(*)::text AS adet,
       CASE WHEN count(*) > 100000 THEN 'AKSİYON: upgrade süresini test ortamında ölçün'
            ELSE 'OK' END AS sonuc
FROM pg_largeobject_metadata;


-- 8) PRIMARY KEY OLMAYAN TABLOLAR ------------------------------------------------
-- Kesintiyi azaltmak için logical replication ile upgrade planlanırsa,
-- UPDATE/DELETE alan tabloların primary key'i (veya REPLICA IDENTITY) olmalı.
SELECT '8. PK yok' AS kontrol,
       current_database() AS veritabani,
       n.nspname || '.' || c.relname AS tablo,
       pg_size_pretty(pg_total_relation_size(c.oid)) AS boyut,
       'BİLGİ: logical replication yöntemi için PK/REPLICA IDENTITY gerekir' AS sonuc
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p')
  AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  AND n.nspname NOT LIKE 'pg_toast%'
  AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conrelid = c.oid AND k.contype = 'p')
  AND c.relreplident IN ('d', 'n')
ORDER BY pg_total_relation_size(c.oid) DESC
LIMIT 50;
