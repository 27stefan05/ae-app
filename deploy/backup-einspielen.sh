#!/bin/bash
# Spielt ein Datenbank-Backup zurueck (Notfall, z. B. defekte Datenbank).
#
#   cd /opt/ae-app
#   sudo bash deploy/backup-einspielen.sh /mnt/ae-backup/ae-app/scheine_JJJJ-MM-TT_HHMMSS.db
#
# Ablauf:
#   1. Prueft das Backup mit backup_pruefen.py. Ist es kaputt, passiert nichts.
#   2. Fragt nach (JA eingeben).
#   3. Stoppt die App, legt die jetzige Datenbank als
#      instance/scheine_vor_ruecksicherung_<Zeit>.db daneben (nichts geht verloren),
#      kopiert das Backup an ihre Stelle und startet die App wieder.

set -euo pipefail

APP_DIR="/opt/ae-app"
KIOSK_USER="kwin"
DB="$APP_DIR/instance/scheine.db"

if [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit sudo ausführen: sudo bash deploy/backup-einspielen.sh DATEI"
    exit 1
fi
if [ $# -ne 1 ] || [ ! -f "$1" ]; then
    echo "Aufruf: sudo bash deploy/backup-einspielen.sh /pfad/zum/scheine_....db"
    echo ""
    echo "Vorhandene Backups (neueste zuletzt):"
    ls -1 /mnt/ae-backup/ae-app/scheine_*.db "$APP_DIR"/instance/backups/scheine_*.db 2>/dev/null | tail -n 10 || true
    exit 1
fi
BACKUP="$(readlink -f "$1")"

echo "==> Backup prüfen ..."
if ! sudo -u "$KIOSK_USER" "$APP_DIR/venv/bin/python" "$APP_DIR/backup_pruefen.py" "$BACKUP"; then
    echo ""
    echo "Abbruch: Das Backup ist nicht brauchbar, nichts geändert."
    exit 1
fi

echo ""
echo "ACHTUNG: Alle Änderungen seit diesem Backup gehen in der App verloren."
echo "Die jetzige Datenbank wird vorher daneben gesichert."
read -r -p "Zum Einspielen JA eingeben: " OK
if [ "$OK" != "JA" ]; then
    echo "Abgebrochen, nichts geändert."
    exit 1
fi

ALT="$APP_DIR/instance/scheine_vor_ruecksicherung_$(date +%Y-%m-%d_%H%M%S).db"
echo "==> App stoppen ..."
systemctl stop ae-app
if [ -f "$DB" ]; then
    cp -p "$DB" "$ALT"
    echo "    Jetzige Datenbank gesichert: $ALT"
fi
# Reste eines unsauberen Endes (WAL/Journal) gehören zur alten Datenbank.
for rest in "$DB-wal" "$DB-shm" "$DB-journal"; do
    [ -f "$rest" ] && mv "$rest" "$ALT${rest#"$DB"}"
done
echo "==> Backup einspielen ..."
cp "$BACKUP" "$DB"
chown "$KIOSK_USER:$KIOSK_USER" "$DB"
chmod 600 "$DB"
echo "==> App starten ..."
systemctl start ae-app

echo ""
echo "================================================================"
echo "Fertig. Die App läuft mit dem Stand aus:"
echo "  $BACKUP"
echo "Bitte am Kiosk kontrollieren, ob die Arbeitsscheine da sind."
echo "Zurück zum vorherigen Stand:"
echo "  sudo bash deploy/backup-einspielen.sh $ALT"
echo "================================================================"
