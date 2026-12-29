#!/usr/bin/env python3
"""pyfmt - kopyala/yapistir ile bozulan Python kodunu temizler ve dogrular.

Ne yapar:
  * Akilli tirnaklari duz tirnaga cevirir (Word/Outlook/sohbetten gelen)
  * Kirilmaz bosluk (NBSP) ve gorunmez karakterleri duzeltir / siler
  * Satir basindaki TAB'lari bosluga cevirir, satir sonu bosluklarini kirpar
  * Satir sonlarini LF yapar, dosya sonuna tek newline koyar
  * Sonucu derleyerek (compile) sozdizimi gecerli mi kontrol eder

Bagimlilik yok (sadece standart kutuphane), Python 3.6+.
Bu dosyanin kendisi tamamen ASCII'dir: kendisini de kopyala/yapistir ile
tasimak guvenlidir (ozel karakterler escape kodlariyla yazildi).

Kullanim:
  python pyfmt.py dosya.py            yerinde temizler (.bak yedegi birakir)
  python pyfmt.py a.py b.py           birden fazla dosya
  python pyfmt.py dosya.py --stdout   dosyaya yazmaz, sonucu ekrana basar
  python pyfmt.py dosya.py --check    sadece rapor; degisiklik/hata varsa exit 1
  python pyfmt.py --clip              panodaki kodu temizleyip panoya geri yazar
  python pyfmt.py - < giris > cikis   stdin -> stdout
"""
import argparse
import re
import sys

# Ozel karakterler escape ile yazildi ki bu dosya saf ASCII kalsin.
QUOTES = {
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"', "\u2033": '"',
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'",
}
SPACES = ["\u00a0", "\u2002", "\u2003", "\u2004", "\u2005", "\u2006", "\u2007",
          "\u2008", "\u2009", "\u200a", "\u202f", "\u205f", "\u3000"]
ZEROWIDTH = ["\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"]
LEAD = re.compile(r"^[ \t]+")


def clean(text, tab=4, keep_quotes=False):
    """Metni temizler -> (yeni_metin, sayaclar)"""
    n = {"tirnak": 0, "bosluk": 0, "gorunmez": 0, "tab": 0, "sonbosluk": 0}
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not keep_quotes:
        for bad, good in QUOTES.items():
            n["tirnak"] += text.count(bad)
            text = text.replace(bad, good)
    for sp in SPACES:
        n["bosluk"] += text.count(sp)
        text = text.replace(sp, " ")
    for z in ZEROWIDTH:
        n["gorunmez"] += text.count(z)
        text = text.replace(z, "")
    out = []
    for line in text.split("\n"):
        m = LEAD.match(line)
        if m and "\t" in m.group():
            n["tab"] += m.group().count("\t")
            line = m.group().replace("\t", " " * tab) + line[m.end():]
        stripped = line.rstrip()
        if stripped != line:
            n["sonbosluk"] += 1
        out.append(stripped)
    return "\n".join(out).rstrip("\n") + "\n", n


def syntax_error(text, name):
    try:
        compile(text, name, "exec")
        return None
    except SyntaxError as e:
        return e


def summary(n):
    parts = ["%d %s" % (v, k) for k, v in n.items() if v]
    return ", ".join(parts) if parts else "degisiklik yok"


def report(name, n, err):
    msg = "%s: %s" % (name, summary(n))
    if err:
        msg += "\n  ! SOZDIZIMI HATASI satir %s: %s" % (err.lineno, err.msg)
        if err.text:
            msg += "\n    %s" % err.text.rstrip()
    else:
        msg += "  [sozdizimi OK]"
    print(msg, file=sys.stderr)


def decode(raw):
    for enc in ("utf-8-sig", "cp1254", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue


def write_out(text):
    # Windows konsol kod sayfasindan bagimsiz: her zaman UTF-8 bayt yaz
    sys.stdout.flush()
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.buffer.flush()


def clip(new=None):
    import tkinter
    r = tkinter.Tk()
    r.withdraw()
    try:
        if new is None:
            return r.clipboard_get()
        r.clipboard_clear()
        r.clipboard_append(new)
        r.update()
    finally:
        r.destroy()


def main():
    ap = argparse.ArgumentParser(description="Kopyala/yapistir ile bozulan Python kodunu temizler.")
    ap.add_argument("files", nargs="*", help="dosya(lar); '-' = stdin")
    ap.add_argument("--clip", action="store_true", help="panodan oku, panoya yaz")
    ap.add_argument("--stdout", action="store_true", help="dosyaya yazma, ekrana bas")
    ap.add_argument("--check", action="store_true", help="sadece rapor, yazma")
    ap.add_argument("--keep-quotes", action="store_true", help="tirnaklara dokunma")
    ap.add_argument("--no-backup", action="store_true", help=".bak yedegi alma")
    ap.add_argument("--tab", type=int, default=4, help="TAB basina bosluk (varsayilan 4)")
    a = ap.parse_args()
    if not a.files and not a.clip:
        ap.print_help()
        return 2

    bad = False
    if a.clip:
        try:
            text = clip()
        except Exception as e:
            print("Pano okunamadi: %s" % e, file=sys.stderr)
            return 1
        new, n = clean(text, a.tab, a.keep_quotes)
        err = syntax_error(new, "<pano>")
        report("<pano>", n, err)
        if not a.check:
            clip(new)
            print("Temizlenen kod panoya geri yazildi.", file=sys.stderr)
        bad = bool(err)

    for path in a.files:
        if path == "-":
            new, n = clean(decode(sys.stdin.buffer.read()), a.tab, a.keep_quotes)
            err = syntax_error(new, "<stdin>")
            report("<stdin>", n, err)
            write_out(new)
            bad = bad or bool(err)
            continue
        raw = open(path, "rb").read()
        new, n = clean(decode(raw), a.tab, a.keep_quotes)
        err = syntax_error(new, path)
        report(path, n, err)
        changed = new.encode("utf-8") != raw
        bad = bad or bool(err) or (a.check and changed)
        if a.stdout:
            write_out(new)
        elif not a.check and changed:
            if not a.no_backup:
                open(path + ".bak", "wb").write(raw)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(new)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
