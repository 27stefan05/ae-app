#!/bin/bash
# Richtet eine externe SSD als Backup-Ziel für die App ein.
#
#   sudo bash deploy/backup-ssd.sh
#
# Ablauf:
#   1. Sucht Datenträger, die NICHT die Systemplatte sind, und lässt einen wählen.
#   2. Formatiert ihn mit exFAT (unter Windows ohne Zusatzsoftware lesbar),
#      Name "AEBACKUP" - nur nach Eingabe von JA. Trägt die SSD schon den
#      Namen "AEBACKUP", wird nichts formatiert.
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
LABEL="AEBACKUP"   # exFAT: höchstens 11 Zeichen
MOUNT="/mnt/ae-backup"
ZIEL="$MOUNT/ae-app"

if [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit sudo ausführen: sudo bash deploy/backup-ssd.sh"
    exit 1
fi

KUID="$(id -u "$KIOSK_USER")"
KGID="$(id -g "$KIOSK_USER")"

# exFAT-Werkzeuge (mkfs.exfat). Fehlen sie, mit Netz nachinstallieren.
if ! command -v mkfs.exfat >/dev/null 2>&1; then
    echo "==> Installiere exfatprogs ..."
    apt-get install -y exfatprogs || { echo "Abbruch: exfatprogs fehlt (kein Netz?)."; exit 1; }
fi

# Systemplatte ermitteln (die Platte, auf der / liegt) - die wird nie angeboten.
ROOT_DEV="$(findmnt -no SOURCE /)"
SYS_DISK="$(lsblk -no PKNAME "$ROOT_DEV" 2>/dev/null | head -n1)"
[ -z "$SYS_DISK" ] && SYS_DISK="$(basename "$ROOT_DEV")"

PART="$(blkid -L "$LABEL" 2>/dev/null || true)"
if [ -n "$PART" ]; then
    echo "SSD mit dem Namen \"$LABEL\" gefunden ($PART), sie wird nicht formatiert."
    if [ "$(blkid -o value -s TYPE "$PART")" != "exfat" ]; then
        echo "Abbruch: $PART ist nicht exFAT. Bitte unter Windows oder mit diesem Skript neu formatieren."
        exit 1
    fi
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
    # Eine Partition über die ganze Platte (sfdisk gehört zum Grundsystem),
    # Typ "Microsoft basic data", damit Windows ihr einen Laufwerksbuchstaben gibt.
    printf 'label: gpt\n,,EBD0A0A2-B9E5-4433-87C0-68B6B72699C7\n' | sfdisk -q "$DISK"
    partx -u "$DISK" 2>/dev/null || true   # Kernel die neue Partition melden
    udevadm settle 2>/dev/null || sleep 1
    # Erste Partition der Platte (sda1, nvme1n1p1, ...)
    PART="$(lsblk -lnpo NAME,TYPE "$DISK" | awk '$2=="part"{print $1; exit}')"
    if [ -z "$PART" ]; then
        echo "Abbruch: Partition wurde nicht gefunden."
        exit 1
    fi
    mkfs.exfat -L "$LABEL" "$PART" >/dev/null
    udevadm settle 2>/dev/null || sleep 1
fi

echo "==> Dauerhaft einbinden unter $MOUNT ..."
mkdir -p "$MOUNT"
# exFAT kennt keine Linux-Rechte: Alles gehört dem Kiosk-Benutzer, nur er darf
# lesen und schreiben (Dateien 0600, Ordner 0700). nofail: Fehlt die SSD,
# startet der Kiosk trotzdem.
FSTAB_ZEILE="LABEL=$LABEL $MOUNT exfat defaults,nofail,x-systemd.device-timeout=10s,uid=$KUID,gid=$KGID,fmask=0177,dmask=0077 0 0"
# Alten Eintrag für $MOUNT entfernen (falls das Skript schon einmal lief), dann neu.
sed -i "\#[[:space:]]$MOUNT[[:space:]]#d" /etc/fstab
echo "$FSTAB_ZEILE" >> /etc/fstab
systemctl daemon-reload

# Beim Anstecken im Betrieb automatisch einbinden (fstab wirkt sonst nur beim
# Hochfahren). Die udev-Regel startet einen kleinen Dienst, sobald eine
# Partition mit dem Namen AEBACKUP auftaucht; der bindet sie laut fstab ein.
# Beim Abziehen hängt systemd die SSD selbst aus.
cat > /etc/systemd/system/ae-backup-ssd.service << EOF
[Unit]
Description=Backup-SSD ($LABEL) nach dem Anstecken einbinden

[Service]
Type=oneshot
# Toten Einhängepunkt (SSD abgezogen, aber noch eingehängt) erst wegräumen.
ExecStart=/bin/sh -c 'if mountpoint -q $MOUNT && ! ls $MOUNT >/dev/null 2>&1; then umount -l $MOUNT; fi; mountpoint -q $MOUNT || mount $MOUNT'
EOF
cat > /etc/udev/rules.d/99-ae-backup-ssd.rules << EOF
# Backup-SSD (Name $LABEL) beim Anstecken einbinden. Angelegt von deploy/backup-ssd.sh.
ACTION=="add", SUBSYSTEM=="block", ENV{ID_FS_LABEL}=="$LABEL", ENV{SYSTEMD_WANTS}+="ae-backup-ssd.service"
EOF
systemctl daemon-reload
udevadm control --reload-rules

mountpoint -q "$MOUNT" || mount "$MOUNT"

echo "==> Backup-Ordner für $KIOSK_USER ..."
mkdir -p "$ZIEL"
# Auf exFAT regeln das die Einbinde-Optionen, chown/chmod sind nur zur Sicherheit.
chown "$KIOSK_USER:$KIOSK_USER" "$ZIEL" 2>/dev/null || true
chmod 700 "$ZIEL" 2>/dev/null || true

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
echo "Nach einem Neustart oder Ab- und Anstecken muss die SSD wieder da sein:"
echo "  findmnt $MOUNT"
echo "SSD nur abziehen, wenn gerade kein Backup läuft (nicht um 03:00)." 
echo "================================================================"
