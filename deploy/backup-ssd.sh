#!/bin/bash
# Richtet eine externe SSD als Backup-Ziel für die App ein.
#
#   sudo bash deploy/backup-ssd.sh
#
# Ablauf:
#   1. Sucht Datenträger, die NICHT die Systemplatte sind, und lässt einen wählen.
#   2. Formatiert ihn (ext4, Name "aebackup") - nur nach Eingabe von JA.
#      Trägt die SSD schon den Namen "aebackup", wird nichts formatiert.
#   3. Bindet sie dauerhaft unter /mnt/ae-backup ein (fstab, "nofail": fehlt die
#      SSD einmal, startet der Kiosk trotzdem).
#   4. Legt /mnt/ae-backup/ae-app für den Kiosk-Benutzer an und trägt es als
#      BACKUP_DIR in /opt/ae-app/.env ein. Ist die SSD nicht eingebunden, gibt es
#      den Unterordner nicht und die App meldet "Backup-SSD nicht erreichbar",
#      statt still auf die Systemplatte zu schreiben.
#   5. Startet die App neu und macht ein Test-Backup.

set -euo pipefail

APP_DIR="/opt/ae-app"
KIOSK_USER="kwin"
LABEL="aebackup"
MOUNT="/mnt/ae-backup"
ZIEL="$MOUNT/ae-app"

if [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit sudo ausführen: sudo bash deploy/backup-ssd.sh"
    exit 1
fi

# Systemplatte ermitteln (die Platte, auf der / liegt) - die wird nie angeboten.
ROOT_DEV="$(findmnt -no SOURCE /)"
SYS_DISK="$(lsblk -no PKNAME "$ROOT_DEV" 2>/dev/null | head -n1)"
[ -z "$SYS_DISK" ] && SYS_DISK="$(basename "$ROOT_DEV")"

PART="$(blkid -L "$LABEL" 2>/dev/null || true)"
if [ -n "$PART" ]; then
    echo "SSD mit dem Namen \"$LABEL\" gefunden ($PART), sie wird nicht formatiert."
else
    echo "Datenträger (ohne Systemplatte $SYS_DISK):"
    echo ""
    mapfile -t DISKS < <(lsblk -dn -o NAME,TYPE | awk '$2=="disk"{print $1}' | grep -vx "$SYS_DISK" | grep -v '^loop' || true)
    if [ "${#DISKS[@]}" -eq 0 ]; then
        echo "Keine weitere Platte gefunden. Ist die SSD angesteckt? (lsblk zeigt alle)"
        exit 1
    fi
    i=1
    for d in "${DISKS[@]}"; do
        info="$(lsblk -dn -o SIZE,TRAN,MODEL "/dev/$d" | sed 's/  */ /g')"
        echo "  $i) /dev/$d  $info"
        i=$((i + 1))
    done
    echo ""
    if [ "${#DISKS[@]}" -eq 1 ]; then
        WAHL=1
        echo "Nur eine Platte gefunden: /dev/${DISKS[0]}"
    else
        read -r -p "Welche Nummer ist die Backup-SSD? " WAHL
    fi
    if ! [[ "$WAHL" =~ ^[0-9]+$ ]] || [ "$WAHL" -lt 1 ] || [ "$WAHL" -gt "${#DISKS[@]}" ]; then
        echo "Abbruch: ungültige Auswahl."
        exit 1
    fi
    DISK="/dev/${DISKS[$((WAHL - 1))]}"

    if lsblk -no MOUNTPOINTS "$DISK" | grep -q .; then
        echo "Abbruch: Auf $DISK ist etwas eingebunden. Bitte erst aushängen (sudo umount ...)."
        exit 1
    fi

    echo ""
    echo "ACHTUNG: Alle Daten auf $DISK werden gelöscht:"
    lsblk -o NAME,SIZE,TYPE,FSTYPE,LABEL,MODEL "$DISK"
    echo ""
    read -r -p "Zum Formatieren JA eingeben: " OK
    if [ "$OK" != "JA" ]; then
        echo "Abgebrochen, nichts geändert."
        exit 1
    fi

    echo "==> Formatiere $DISK ..."
    wipefs -a "$DISK" >/dev/null
    # Eine Partition über die ganze Platte (sfdisk gehört zum Grundsystem).
    printf 'label: gpt\n,,L\n' | sfdisk -q "$DISK"
    partx -u "$DISK" 2>/dev/null || true   # Kernel die neue Partition melden
    udevadm settle 2>/dev/null || sleep 1
    # Erste Partition der Platte (sda1, nvme1n1p1, ...)
    PART="$(lsblk -lnpo NAME,TYPE "$DISK" | awk '$2=="part"{print $1; exit}')"
    if [ -z "$PART" ]; then
        echo "Abbruch: Partition wurde nicht gefunden."
        exit 1
    fi
    mkfs.ext4 -q -F -L "$LABEL" "$PART"
    udevadm settle 2>/dev/null || sleep 1
fi

echo "==> Dauerhaft einbinden unter $MOUNT ..."
mkdir -p "$MOUNT"
FSTAB_ZEILE="LABEL=$LABEL $MOUNT ext4 defaults,nofail,x-systemd.device-timeout=10s 0 2"
# Alten Eintrag für $MOUNT entfernen (falls das Skript schon einmal lief), dann neu.
sed -i "\#[[:space:]]$MOUNT[[:space:]]#d" /etc/fstab
echo "$FSTAB_ZEILE" >> /etc/fstab
systemctl daemon-reload
mountpoint -q "$MOUNT" || mount "$MOUNT"

echo "==> Backup-Ordner für $KIOSK_USER ..."
mkdir -p "$ZIEL"
chown "$KIOSK_USER:$KIOSK_USER" "$ZIEL"
chmod 700 "$ZIEL"

echo "==> BACKUP_DIR in $APP_DIR/.env eintragen ..."
ENV="$APP_DIR/.env"
if grep -q '^BACKUP_DIR=' "$ENV"; then
    sed -i "s#^BACKUP_DIR=.*#BACKUP_DIR=$ZIEL#" "$ENV"
else
    echo "BACKUP_DIR=$ZIEL" >> "$ENV"
fi
chown "$KIOSK_USER:$KIOSK_USER" "$ENV"
chmod 600 "$ENV"

echo "==> App neu starten und Test-Backup ..."
systemctl restart ae-app
cd "$APP_DIR"
sudo -u "$KIOSK_USER" AE_SCHEDULER=0 BACKUP_DIR="$ZIEL" venv/bin/python -c "
import app
r = app.backup_database()
print('Lokal:  ', r['local'])
print('SSD:    ', 'OK' if r['external'] else 'FEHLER ' + str(r['external_error']))
"

echo ""
echo "================================================================"
echo "Fertig. Backups landen jetzt zusätzlich auf der SSD:"
ls -l "$ZIEL" | tail -n 3
df -h "$MOUNT" | tail -n 1
echo ""
echo "Prüfen: Einstellungen -> Datenbank-Backup zeigt die Backup-SSD."
echo "Nach einem Neustart (sudo reboot) muss die SSD wieder da sein:"
echo "  findmnt $MOUNT"
echo "================================================================"
