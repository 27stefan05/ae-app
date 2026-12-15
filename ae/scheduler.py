"""Geplante Jobs: PDF 18:00, Backup 03:00, Papierkorb 03:30, verpasstes Backup nachholen."""

from datetime import datetime, timedelta
import os
import atexit
from apscheduler.schedulers.background import BackgroundScheduler

from ae.core import app
from ae.papierkorb import papierkorb_aufraeumen
from ae.backup import backup_database, backup_if_overdue
from ae.pdf import generate_pdf


def run_scheduled(job):
    try:
        job()
    except Exception:
        app.logger.exception('Geplanter Job %s ist fehlgeschlagen', getattr(job, '__name__', job))


# Startet den Scheduler-Thread beim Import dieses Moduls. Unter Gunicorn deshalb
# nur mit einem einzigen Worker-Prozess betreiben (z.B. --workers 1 --threads 4),
# sonst laufen taeglicher PDF-Export und Backup mehrfach und SQLite bekommt
# gleichzeitige Schreibzugriffe aus mehreren Prozessen.
# AE_SCHEDULER=0 schaltet ihn ab (Tests, flask shell), damit kein zweiter
# Scheduler parallel zur laufenden App Backups oder PDFs schreibt.
# misfire_grace_time: ist der Job zur vollen Stunde verspätet (Neustart, viel
# Last), läuft er innerhalb einer Stunde noch nach statt still auszufallen.
scheduler = BackgroundScheduler(job_defaults={'misfire_grace_time': 3600, 'coalesce': True})
scheduler.add_job(lambda: run_scheduled(generate_pdf), 'cron', hour=18, minute=0, id='daily_pdf')
scheduler.add_job(lambda: run_scheduled(backup_database), 'cron', hour=3, minute=0, id='daily_backup')


def papierkorb_aufraeumen_job():
    with app.app_context():
        papierkorb_aufraeumen()


scheduler.add_job(lambda: run_scheduled(papierkorb_aufraeumen_job), 'cron', hour=3, minute=30,
                  id='daily_papierkorb', misfire_grace_time=3600, coalesce=True)
if os.environ.get('AE_SCHEDULER', '1') != '0':
    scheduler.add_job(lambda: run_scheduled(backup_if_overdue), 'date',
                      run_date=datetime.now() + timedelta(seconds=60), id='catch_up_backup')
    scheduler.start()
    atexit.register(lambda: scheduler.shutdown() if scheduler.running else None)
