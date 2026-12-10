"""Prueft, ob sich ein Backup wirklich zuruecksichern laesst.

    cd /opt/ae-app
    sudo -u kwin venv/bin/python backup_pruefen.py            # neuestes Backup (SSD und lokal)
    sudo -u kwin venv/bin/python backup_pruefen.py DATEI.db   # ein bestimmtes Backup

Die laufende Datenbank wird nicht angefasst. Das Backup wird in einen
temporaeren Ordner kopiert und dort geoeffnet wie bei einer Ruecksicherung:
  - SQLite-Integritaetspruefung
  - alle Tabellen und Spalten der laufenden Datenbank vorhanden
  - Anzahl Arbeitsscheine, Orte, Firmen, Papierkorb im Vergleich zu jetzt
  - die neuesten Arbeitsscheine aus dem Backup zum Abgleichen von Hand
Rueckgabewert 0 = Backup ist brauchbar, 1 = Problem.
"""
import glob
import os
import shutil
import sqlite3
import sys
import tempfile

from dotenv import load_dotenv

APP_DIR = os.path.dirname(os.path.abspath(__file__))
LIVE_DB = os.path.join(APP_DIR, 'instance', 'scheine.db')
TABELLEN = ('arbeitsschein', 'ort', 'firma', 'papierkorb')


def backup_ordner():
    load_dotenv(os.path.join(APP_DIR, '.env'))
    ordner = []
    ssd = os.environ.get('BACKUP_DIR', '').strip()
    if ssd:
        ordner.append(('SSD', ssd))
    ordner.append(('lokal', os.path.join(APP_DIR, 'instance', 'backups')))
    return ordner


def neuestes_backup():
    kandidaten = []
    for name, ordner in backup_ordner():
        dateien = sorted(glob.glob(os.path.join(ordner, 'scheine_*.db')))
        if dateien:
            kandidaten.append((os.path.basename(dateien[-1]), name, dateien[-1]))
        else:
            print(f"  {name}: keine Backups in {ordner}")
    if not kandidaten:
        return None
    # Dateiname enthaelt Datum und Uhrzeit, der groesste ist der neueste.
    kandidaten.sort()
    return kandidaten[-1][2]


def spalten(con, tabelle):
    return {row[1] for row in con.execute(f'PRAGMA table_info("{tabelle}")')}


def anzahl(con, tabelle, where=''):
    try:
        return con.execute(f'SELECT COUNT(*) FROM "{tabelle}" {where}').fetchone()[0]
    except sqlite3.Error:
        return None


def pruefen(backup_pfad, live_pfad=LIVE_DB, ausgabe=print):
    """Prueft das Backup in einer Kopie. Gibt eine Liste der Probleme zurueck."""
    probleme = []
    ausgabe(f"Backup:  {backup_pfad}")
    ausgabe(f"Groesse: {os.path.getsize(backup_pfad) / 1024:.0f} KB")

    with tempfile.TemporaryDirectory() as tmp:
        kopie = os.path.join(tmp, 'scheine.db')
        shutil.copyfile(backup_pfad, kopie)
        try:
            con = sqlite3.connect(kopie)
            ergebnis = con.execute('PRAGMA integrity_check').fetchone()[0]
        except sqlite3.Error as e:
            return [f"Datei laesst sich nicht als Datenbank oeffnen: {e}"]
        if ergebnis != 'ok':
            probleme.append(f"Integritaetspruefung: {ergebnis}")

        live = sqlite3.connect(f'file:{live_pfad}?mode=ro', uri=True) if os.path.exists(live_pfad) else None
        try:
            for t in TABELLEN:
                vorhanden = spalten(con, t)
                if not vorhanden:
                    probleme.append(f"Tabelle {t} fehlt im Backup")
                    continue
                if live is not None:
                    fehlend = spalten(live, t) - vorhanden
                    if fehlend:
                        probleme.append(f"Tabelle {t}: Spalten fehlen im Backup: {', '.join(sorted(fehlend))}")

            ausgabe("")
            ausgabe(f"{'':22}{'Backup':>8}{'jetzt':>8}")
            zeilen = [('Arbeitsscheine', 'arbeitsschein', ''),
                      ('  davon ausgegeben', 'arbeitsschein', "WHERE status IN ('ausgegeben', 'in arbeit')"),
                      ('Orte', 'ort', ''), ('Firmen', 'firma', ''), ('Papierkorb', 'papierkorb', '')]
            for label, t, where in zeilen:
                b = anzahl(con, t, where)
                j = anzahl(live, t, where) if live is not None else None
                ausgabe(f"{label:22}{'-' if b is None else b:>8}{'-' if j is None else j:>8}")

            if anzahl(con, 'arbeitsschein'):
                ausgabe("")
                ausgabe("Neueste Arbeitsscheine im Backup:")
                for ae, vg, mappe, ort, status, datum in con.execute(
                        'SELECT ae_nummer, vorgang, fach, ort, status, ausgabedatum FROM arbeitsschein '
                        'ORDER BY ausgabedatum DESC LIMIT 5'):
                    ausgabe(f"  AE {ae}  Vorgang {vg}  Mappe {mappe}  {ort or 'ohne Ort'}  {status}  {str(datum)[:16]}")
        finally:
            con.close()
            if live is not None:
                live.close()
    return probleme


def main(argv):
    if len(argv) > 1:
        pfad = argv[1]
        if not os.path.isfile(pfad):
            print(f"Datei nicht gefunden: {pfad}")
            return 1
    else:
        pfad = neuestes_backup()
        if not pfad:
            print("Kein Backup gefunden.")
            return 1
    probleme = pruefen(pfad)
    print("")
    if probleme:
        print("PROBLEM - dieses Backup ist nicht brauchbar:")
        for p in probleme:
            print("  - " + p)
        return 1
    print("OK - das Backup laesst sich zuruecksichern.")
    print("Einspielen im Notfall: sudo bash deploy/backup-einspielen.sh " + pfad)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
