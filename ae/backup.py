"""Datenbank-Backup lokal und auf die Backup-SSD, Aufräumen, Backup-Status."""

from datetime import datetime, timedelta
import os
import threading
import sqlite3
import shutil

from ae import core
from ae.core import BACKUP_RETENTION_DAYS, app


# So viele Dateien bleiben immer liegen, auch wenn sie nach der Uhr alt sind.
# Der Kiosk hat kein Netz und damit keine Zeitsynchronisation: springt die Uhr
# (leere BIOS-Batterie, falsch gestellt), darf das nicht alle Backups löschen.
KEEP_NEWEST_FILES = BACKUP_RETENTION_DAYS


def cleanup_old_files(folder, prefix, suffix):
    """Löscht Dateien älter als BACKUP_RETENTION_DAYS, behält aber immer die neuesten."""
    if not folder or not os.path.isdir(folder):
        return
    cutoff = datetime.now() - timedelta(days=BACKUP_RETENTION_DAYS)
    # Dateinamen enthalten Datum/Uhrzeit, also sortiert der Name chronologisch.
    names = sorted(n for n in os.listdir(folder) if n.startswith(prefix) and n.endswith(suffix))
    for name in names[:-KEEP_NEWEST_FILES]:
        path = os.path.join(folder, name)
        try:
            if datetime.fromtimestamp(os.path.getmtime(path)) < cutoff:
                os.remove(path)
        except OSError:
            pass


def get_db_path():
    uri = app.config['SQLALCHEMY_DATABASE_URI']
    prefix = 'sqlite:///'
    return uri[len(prefix):] if uri.startswith(prefix) else None

def datenbank_ok(pfad):
    """True, wenn die Datei eine vollständige, unbeschädigte SQLite-Datenbank ist."""
    try:
        con = sqlite3.connect(f'file:{pfad}?mode=ro', uri=True)
        try:
            return con.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        finally:
            con.close()
    except sqlite3.Error:
        return False


def _tmp_entfernen(pfad):
    try:
        os.remove(pfad)
    except OSError:
        pass


def auf_ssd_kopieren(quelle, ziel):
    """Kopiert auf die Backup-SSD. Erst in eine .tmp-Datei, die geprüft wird
    (Größe, bei Datenbanken die SQLite-Integrität); nur dann bekommt sie den
    endgültigen Namen. Wird die SSD beim Kopieren abgezogen, bleibt höchstens
    eine .tmp-Datei liegen, nie ein halbes Backup mit gültigem Namen.
    Zeitstempel und Rechte werden mitgenommen, wenn das Dateisystem es
    erlaubt: exFAT (für Windows lesbar) lehnt chmod ab."""
    tmp = ziel + '.tmp'
    try:
        shutil.copyfile(quelle, tmp)
        with open(tmp, 'rb') as f:
            os.fsync(f.fileno())
        if os.path.getsize(tmp) != os.path.getsize(quelle):
            raise OSError(f'Kopie auf der SSD unvollständig: {os.path.basename(ziel)}')
        if ziel.endswith('.db') and not datenbank_ok(tmp):
            raise OSError(f'Kopie auf der SSD beschädigt: {os.path.basename(ziel)}')
        try:
            shutil.copystat(quelle, tmp)
        except OSError:
            try:
                st = os.stat(quelle)
                os.utime(tmp, (st.st_atime, st.st_mtime))
            except OSError:
                pass
        os.replace(tmp, ziel)
    except OSError:
        _tmp_entfernen(tmp)
        raise


# Backup und PDF-Kopie schreiben in dieselben Ordner. Das Schloss sorgt dafür,
# dass immer nur einer kopiert oder aufräumt (z. B. PDF-Knopf während des
# nächtlichen Backups), sonst könnte das Aufräumen eine laufende Kopie löschen.
sicherung_lock = threading.Lock()
TMP_MAX_ALTER_SEKUNDEN = 3600


def alte_tmp_entfernen(ordner):
    """Reste abgebrochener Kopien (*.tmp) wegräumen, nur solche, die älter
    als eine Stunde sind: eine gerade laufende Kopie bleibt in jedem Fall stehen."""
    try:
        namen = os.listdir(ordner)
    except OSError:
        return
    grenze = datetime.now().timestamp() - TMP_MAX_ALTER_SEKUNDEN
    for name in namen:
        if name.endswith('.tmp') and (name.startswith('scheine_') or name.startswith('uebersicht_')):
            pfad = os.path.join(ordner, name)
            try:
                if os.path.getmtime(pfad) < grenze:
                    _tmp_entfernen(pfad)
            except OSError:
                pass


def cleanup_old_backups(directory):
    cleanup_old_files(directory, 'scheine_', '.db')


def latest_backup_age_hours():
    """Alter des neuesten lokalen Backups in Stunden, None wenn es keins gibt."""
    db_path = get_db_path()
    if not db_path:
        return None
    backup_dir = os.path.join(os.path.dirname(db_path), 'backups')
    if not os.path.isdir(backup_dir):
        return None
    times = [os.path.getmtime(os.path.join(backup_dir, n)) for n in os.listdir(backup_dir)
             if n.startswith('scheine_') and n.endswith('.db')]
    if not times:
        return None
    return (datetime.now().timestamp() - max(times)) / 3600


def neueste_backup_datei(verzeichnis):
    """(Dateiname, Zeit) des neuesten Backups im Verzeichnis oder None."""
    try:
        namen = [n for n in os.listdir(verzeichnis) if n.startswith('scheine_') and n.endswith('.db')]
    except OSError:
        return None
    if not namen:
        return None
    pfade = [os.path.join(verzeichnis, n) for n in namen]
    neuester = max(pfade, key=os.path.getmtime)
    return os.path.basename(neuester), datetime.fromtimestamp(os.path.getmtime(neuester))


def speicher_info(verzeichnis):
    try:
        u = shutil.disk_usage(verzeichnis)
    except OSError:
        return None
    return {'frei_gb': round(u.free / 1e9, 1), 'frei_prozent': round(u.free * 100 / u.total)}


def alter_text(dauer):
    """Wie lange her, lesbar: gerade eben, vor 5 Min., vor 3 Std., vor 2 Tagen."""
    minuten = max(0, int(dauer.total_seconds() // 60))
    if minuten < 1:
        return 'gerade eben'
    if minuten < 60:
        return f'vor {minuten} Min.'
    stunden = minuten // 60
    if stunden < 24:
        return f'vor {stunden} Std.'
    tage = stunden // 24
    return 'vor 1 Tag' if tage == 1 else f'vor {tage} Tagen'


def backup_status():
    """Zustand der Backups für die Einstellungen (lokal, Backup-SSD, Speicher)."""
    jetzt = datetime.now()
    status = {'lokal': None, 'extern': None, 'extern_konfiguriert': bool(core.BACKUP_DIR),
              'extern_erreichbar': None, 'speicher': None, 'speicher_extern': None, 'warnungen': []}
    db_path = get_db_path()
    if db_path:
        lokal_dir = os.path.join(os.path.dirname(db_path), 'backups')
        status['speicher'] = speicher_info(os.path.dirname(db_path))
        neu = neueste_backup_datei(lokal_dir)
        if neu:
            status['lokal'] = {'zeit': neu[1].strftime('%d.%m.%Y %H:%M'),
                               'stunden': round((jetzt - neu[1]).total_seconds() / 3600, 1),
                               'alter': alter_text(jetzt - neu[1])}
    if core.BACKUP_DIR:
        status['extern_erreichbar'] = os.path.isdir(core.BACKUP_DIR)
        if status['extern_erreichbar']:
            status['speicher_extern'] = speicher_info(core.BACKUP_DIR)
            neu = neueste_backup_datei(core.BACKUP_DIR)
            if neu:
                status['extern'] = {'zeit': neu[1].strftime('%d.%m.%Y %H:%M'),
                                    'stunden': round((jetzt - neu[1]).total_seconds() / 3600, 1),
                                    'alter': alter_text(jetzt - neu[1])}

    w = status['warnungen']
    if not status['lokal']:
        w.append('Es gibt noch kein Backup.')
    elif status['lokal']['stunden'] > 26:
        w.append('Das letzte Backup ist älter als einen Tag.')
    if core.BACKUP_DIR and not status['extern_erreichbar']:
        w.append('Die Backup-SSD ist nicht erreichbar.')
    elif core.BACKUP_DIR and (not status['extern'] or status['extern']['stunden'] > 26):
        w.append('Auf der Backup-SSD liegt kein aktuelles Backup.')
    for name, info in (('Systemplatte', status['speicher']), ('Backup-SSD', status['speicher_extern'])):
        if info and (info['frei_prozent'] < 10 or info['frei_gb'] < 1):
            w.append(f'Auf der {name} ist kaum noch Platz frei.')
    return status


def backup_if_overdue():
    """Beim Start: Backup nachholen, wenn das letzte älter als ein Tag ist (Gerät war um 3 Uhr aus)."""
    with app.app_context():
        age = latest_backup_age_hours()
        if age is None or age > 24:
            backup_database()

def backup_database():
    # Nie zwei Backups oder Backup und PDF-Kopie gleichzeitig (Knopf und Nachtlauf).
    with sicherung_lock:
        return _backup_database()


def _backup_database():
    db_path = get_db_path()
    if not db_path or not os.path.exists(db_path):
        return {'local': None, 'external': False, 'external_error': None}

    backup_dir = os.path.join(os.path.dirname(db_path), 'backups')
    os.makedirs(backup_dir, exist_ok=True)
    filename = f"scheine_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.db"
    local_path = os.path.join(backup_dir, filename)

    # Erst als .tmp schreiben und prüfen, dann umbenennen: ein Absturz mitten
    # im Backup hinterlässt so nie eine halbe Datei mit gültigem Namen.
    alte_tmp_entfernen(backup_dir)
    tmp_path = local_path + '.tmp'
    source = sqlite3.connect(db_path)
    dest = sqlite3.connect(tmp_path)
    with dest:
        source.backup(dest)
    source.close()
    dest.close()
    if not datenbank_ok(tmp_path):
        _tmp_entfernen(tmp_path)
        raise RuntimeError('Backup fehlgeschlagen: Kopie der Datenbank ist beschädigt')
    os.replace(tmp_path, local_path)
    cleanup_old_backups(backup_dir)

    external_ok = False
    external_error = None
    if core.BACKUP_DIR:
        if os.path.isdir(core.BACKUP_DIR):
            try:
                alte_tmp_entfernen(core.BACKUP_DIR)
                auf_ssd_kopieren(local_path, os.path.join(core.BACKUP_DIR, filename))
                cleanup_old_backups(core.BACKUP_DIR)
                external_ok = True
            except OSError as e:
                external_error = str(e)
        else:
            external_error = f"Backup-Verzeichnis {core.BACKUP_DIR} nicht erreichbar"

    return {'local': local_path, 'external': external_ok, 'external_error': external_error}
