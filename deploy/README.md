# Deployment auf dem Kiosk-Rechner (Ubuntu Server)

Diese Dateien richten die App als dauerhaft laufenden Kiosk auf einem
Touchscreen-Rechner ein: Gunicorn als Produktions-Server (systemd-Service),
Autologin + labwc (minimaler Wayland-Fenstermanager) + Chromium im Kiosk-Modus.
Die Bildschirmtastatur ist Teil der App (`static/osk.js`).

## Ablauf

1. Ubuntu Server **26.04 LTS** installieren, im Installer Tastaturlayout **German**
   waehlen und einen eigenen Admin-Benutzer anlegen. Danach `sudo adduser kwin`
   (Kiosk-Benutzer, ohne sudo-Rechte).
2. Dieses Projekt nach `/opt/ae-app` kopieren (per `git clone`, solange noch
   Internet verfuegbar ist, oder per USB-Stick).
3. `sudo ./deploy/install.sh` ausfuehren.
4. Die am Ende des Skripts angezeigten manuellen Schritte erledigen
   (Passwort setzen, ggf. `BACKUP_DIR`, siehe unten).
5. Neu starten.

## Was das Skript automatisiert

- System-Pakete (`labwc`, `seatd`, `wlr-randr`, `swaybg`, `curl`, `plymouth`, `plymouth-theme-spinner`, `chromium-browser`)
- Boot-Logo: Plymouth bis labwc steht, danach dasselbe Logo, bis die App auf Port 5000 antwortet
- Start wartet nicht aufs Netz (`systemd-networkd-wait-online` ist maskiert), der Kiosk laeuft offline
- Benutzer `kwin` in den Gruppen `video`, `render` und `input` (plus `seat`, falls vorhanden), `seatd` wird gestartet
- Python-venv + Abhaengigkeiten aus `requirements-prod.txt`
- systemd-Service `ae-app` (Gunicorn, startet automatisch, neu startet bei Absturz)
- Tastaturlayout Deutsch fuer eine angeschlossene Tastatur (`deploy/labwc-environment`)
- Kiosk-Autostart: Autologin auf tty1 fuer den `kwin`-Benutzer, der beim Login
  automatisch `labwc` startet, das wiederum Chromium im
  Kiosk-Modus startet (und Chromium bei einem Absturz automatisch neu startet)
- Bildschirm-Rotation ins Hochformat via `wlr-randr` und Touch-Zuordnung (siehe `deploy/labwc-autostart`, `rc.xml`)

## Bildschirm-Rotation

`deploy/labwc-autostart` dreht beim Start jeden angeschlossenen Ausgang per
`wlr-randr --transform 90` ins Hochformat, der Anschlussname (DP, HDMI) spielt
keine Rolle. labwc hat dafuer keine eigene `rc.xml`-Option.

Den Touch dreht labwc nur mit, wenn er dem Bildschirm zugeordnet ist.
`install.sh` erkennt den angeschlossenen Anschluss (z. B. `HDMI-A-1`) und
schreibt ihn als `<touch mapToOutput="..."/>` in `~kwin/.config/labwc/rc.xml`.
Haengt der Monitor spaeter an einem anderen Anschluss, `install.sh` erneut
ausfuehren.

Steht das Bild auf dem Kopf, in `deploy/labwc-autostart` `90` durch `270`
ersetzen und `install.sh` erneut ausfuehren.

## Startbildschirm

Beim Einschalten kommt kein Boot-Text und kein Terminal. Zuerst das Plymouth-Logo,
danach dasselbe Logo im Kiosk, bis `http://127.0.0.1:5000/` antwortet. Erst dann
oeffnet Chromium die App. Die Farbe ist das Blau der Kopfzeile (`#0078DC`).

Das GRUB-Menue ist versteckt. Es erscheint, wenn man beim Einschalten **Esc**
(UEFI) oder die **linke Shift-Taste** (BIOS) haelt.

## Backup-SSD (extern)

Die App sichert jede Nacht um 03:00 nach `instance/backups/` und zusätzlich
nach `BACKUP_DIR`. Eine externe SSD richtet ein Skript ein:

```bash
cd /opt/ae-app
sudo bash deploy/backup-ssd.sh
```

- Zeigt alle Platten außer der Systemplatte, fragt nach und formatiert erst
  nach Eingabe von `JA`: **exFAT**, Name `AEBACKUP`, Partitionstyp
  „Microsoft basic data“. Die SSD lässt sich damit an jedem Windows-PC ohne
  Zusatzsoftware lesen. Trägt die SSD den Namen schon, wird nichts
  formatiert (Skript kann erneut laufen).
- exFAT kennt keine Linux-Rechte: Die SSD wird mit `uid`/`gid` des Kiosk-
  Benutzers und `fmask=0177,dmask=0077` eingebunden, nur `kwin` kann lesen
  und schreiben. **Am Windows-PC kann dagegen jeder alles lesen**: SSD
  sicher verwahren (ISMS).
- Bindet sie per fstab unter `/mnt/ae-backup` ein, mit `nofail`: Fehlt die
  SSD, startet der Kiosk trotzdem.
- Eine udev-Regel (`/etc/udev/rules.d/99-ae-backup-ssd.rules`) startet beim
  Anstecken im laufenden Betrieb `ae-backup-ssd.service`, der die SSD einbindet; beim Abziehen hängt systemd sie
  aus. Nur abziehen, wenn gerade kein Backup läuft (03:00).
- `BACKUP_DIR=/mnt/ae-backup/ae-app` in `.env`. Ist die SSD nicht
  eingebunden, fehlt dieser Unterordner, und die Einstellungen melden
  „Backup-SSD nicht erreichbar“, statt still auf die Systemplatte zu sichern.
- Zum Schluss startet es die App neu und macht ein Test-Backup.

## Backup prüfen und zurücksichern

Ein Backup ist nur etwas wert, wenn es sich zurückspielen lässt. Prüfen, ohne
die laufende App anzufassen (z. B. einmal im Monat):

```bash
cd /opt/ae-app
sudo -u kwin venv/bin/python backup_pruefen.py
```

Nimmt das neueste Backup (SSD oder lokal), öffnet eine Kopie davon wie bei
einer Rücksicherung (Integritätsprüfung, alle Tabellen und Spalten), vergleicht
die Anzahl der Scheine mit jetzt und zeigt die neuesten Scheine aus dem Backup.
Ein bestimmtes Backup: Dateipfad anhängen.

Im Notfall einspielen:

```bash
cd /opt/ae-app
sudo bash deploy/backup-einspielen.sh /mnt/ae-backup/ae-app/scheine_JJJJ-MM-TT_HHMMSS.db
```

Prüft das Backup, fragt nach `JA`, stoppt die App, legt die jetzige Datenbank
als `instance/scheine_vor_ruecksicherung_<Zeit>.db` daneben, spielt das Backup
ein und startet die App. Zurück zum vorherigen Stand: dasselbe Skript mit der
`scheine_vor_ruecksicherung_...`-Datei.

## Admin-Passwort

Ohne gesetzten Hash (`ADMIN_PASSWORD_HASH` in `.env`) ist am Kiosk keine
Anmeldung möglich, die Anmeldeseite zeigt dann, wie man es einrichtet. Das
Entwicklerpasswort `test` gilt nur im Debug- und Testbetrieb.

## GRUB-Passwort

Ohne GRUB-Passwort kann jeder mit einer Tastatur beim Start `init=/bin/bash`
anhaengen und hat eine root-Konsole. Das Passwort setzt ein eigenes Skript:

```bash
cd /opt/ae-app
sudo bash deploy/grub-password.sh
```

- Der Kiosk startet weiter ohne Eingabe. Nur Aendern beim Start (Taste `e`,
  Konsole `c`) verlangt Benutzer `grubadmin` und das Passwort.
- Der Wiederherstellungsmodus wird abgeschaltet (er oeffnet sonst eine
  root-Konsole ohne Passwort).
- GRUB nutzt die englische Tastatur. Das Skript laesst deshalb nur
  Kleinbuchstaben ohne y und z sowie Ziffern zu, mindestens 8 Zeichen.
- Passwort **vorher** aufschreiben. Sind Admin- und GRUB-Passwort beide weg,
  bleibt nur die Neuinstallation.
- Entfernen: `sudo bash deploy/grub-password.sh --entfernen`

## Wartungsterminal

Autologin gilt nur fuer tty1. Eine Tastatur anschliessen:

| Taste | Wirkung |
|---|---|
| Strg+Alt+F2 | Login-Prompt. Mit dem Admin-Benutzer anmelden (`kwin` hat kein sudo und keinen Passwort-Login), nicht mit dem App-Passwort |
| Strg+Alt+F1 | zurueck zum Kiosk |

Ohne Tastatur kommt man vom Touchscreen aus nicht auf die Konsole.

## Was bewusst nicht automatisiert ist (hardware-/ortsabhaengig)

- **Bildschirm-Standby**: das System schaltet den Bildschirm nicht ab. Eine
  automatische Abschaltung (Auto-Standby, Eco) ist eine Einstellung im Menue
  des Monitors und dort auszuschalten.
- **Chromium via Snap**: Ubuntu installiert `chromium-browser` standardmaessig
  als Snap-Paket, das beim ersten `apt install` aus dem Internet nachgeladen
  wird. Ist waehrend der Einrichtung kein Internet verfuegbar, muss Chromium
  vorher anders beschafft werden (z.B. Snap-Datei separat herunterladen und
  offline installieren, oder eine Firefox-Kiosk-Alternative pruefen).

## Nuetzliche Befehle zum Nachschauen

```
sudo systemctl status ae-app       # laeuft der App-Server?
sudo journalctl -u ae-app -f       # Logs der App live verfolgen
sudo systemctl restart ae-app      # nach Aenderungen an .env neu laden
```

## Update ohne Netz (USB-Stick)

Auf einem Rechner mit Internet den aktuellen Stand als eine Datei auf den Stick
legen (ein Ordner mit `.git` geht nicht: auf dem Stick gehoeren die Dateien
root, und git verweigert dann den Zugriff):

```
git clone https://github.com/27stefan05/ae-app.git && cd ae-app
git bundle create /pfad/zum/stick/ae-app.bundle main
```

Am Kiosk als Admin-Benutzer:

```
cd /opt/ae-app
sudo -u kwin git pull /media/<stick>/ae-app.bundle main
sudo bash deploy/install.sh
```

`install.sh` nach jedem Update ausfuehren, es uebernimmt auch geaenderte
Dienst- und Autostart-Dateien und startet die App neu. Ohne Netz laesst es die
vorhandene Python-Umgebung stehen. Nur wenn sich `requirements-prod.txt`
geaendert hat, die Pakete vorher mit
`pip download -r requirements-prod.txt -d ae-app-wheels` auf den Stick holen und
`sudo WHEELS=/media/<stick>/ae-app-wheels bash deploy/install.sh` aufrufen.

## Uhrzeit

Der Kiosk hat im Betrieb kein Netz und stellt die Uhr nicht selbst. Zeitzone ist
`Europe/Berlin`. Bei jedem Update die Uhr pruefen (`date`) und bei Bedarf stellen:
`sudo timedatectl set-time 'JJJJ-MM-TT HH:MM:SS'`. Backups und PDFs behalten immer
die 30 neuesten Dateien, ein Sprung der Uhr loescht also nicht alles.
