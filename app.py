"""Arbeitsschein-Verwaltung: Einstieg für Gunicorn (app:app), Tests und Skripte.

Der Code liegt im Paket ae/:
    ae/core.py          Flask-App, Konfiguration, Datenbank
    ae/models.py        Tabellen
    ae/hilfen.py        gemeinsame Hilfsfunktionen, Statuswechsel
    ae/papierkorb.py    Papierkorb
    ae/schichtplan.py   Schichtgruppe
    ae/notfall.py       Notfallliste
    ae/backup.py        Backups lokal und auf der SSD
    ae/pdf.py           Tages-PDF
    ae/version.py       Versionsnummer
    ae/migrationen.py   Datenbank an neue Versionen anpassen
    ae/scheduler.py     geplante Jobs
    ae/routen/          Seiten und Aktionen
"""
# Alle Namen auch hier anbieten, damit "import app; app.backup_database()"
# (deploy/backup-ssd.sh) und die Tests weiter funktionieren.
from ae.core import *  # noqa: F401,F403
from ae.models import *  # noqa: F401,F403
from ae.hilfen import *  # noqa: F401,F403
from ae.papierkorb import *  # noqa: F401,F403
from ae.schichtplan import *  # noqa: F401,F403
from ae.notfall import *  # noqa: F401,F403
from ae.version import *  # noqa: F401,F403
from ae.backup import *  # noqa: F401,F403
from ae.pdf import *  # noqa: F401,F403
from ae.migrationen import *  # noqa: F401,F403

# Routen an die App hängen.
from ae.routen import scheine, papierkorb as papierkorb_routen, seiten, einstellungen  # noqa: F401,E402

from ae.core import app, db
from ae.migrationen import spalten_nachruesten, autoincrement_nachruesten

with app.app_context():
    db.create_all()
    spalten_nachruesten()
    autoincrement_nachruesten()

# Scheduler erst nach dem Datenbank-Umbau starten (AE_SCHEDULER=0 schaltet ihn ab).
from ae.scheduler import *  # noqa: F401,F403,E402

if __name__ == '__main__':
    # Ohne Reloader, sonst importiert Flask das Modul zweimal (zwei Scheduler).
    app.run(debug=True, use_reloader=False)
