"""Bestehende Datenbanken beim Start an neue Versionen anpassen."""

from sqlalchemy import text
import os
import sqlite3

from ae.core import db, app
from ae.models import Arbeitsschein
from ae.backup import get_db_path


def spalten_nachruesten():
    """Neue Spalten in einer bestehenden Datenbank anlegen (create_all macht
    das nur für neue Tabellen)."""
    vorhanden = {row[1] for row in db.session.execute(text('PRAGMA table_info(arbeitsschein)'))}
    if 'in_arbeit_seit' not in vorhanden:
        db.session.execute(text('ALTER TABLE arbeitsschein ADD COLUMN in_arbeit_seit DATETIME'))
        db.session.commit()


def autoincrement_nachruesten():
    """Bestehende Datenbanken ohne AUTOINCREMENT umbauen, damit IDs gelöschter
    Scheine nie neu vergeben werden. Läuft einmal; vorher wird die Datenbank als
    instance/scheine_vor_id_umbau.db gesichert. Alles in einer Transaktion:
    scheitert etwas, bleibt die alte Tabelle unverändert."""
    db_path = get_db_path()
    if not db_path or not os.path.exists(db_path):
        return
    con = sqlite3.connect(db_path)
    try:
        zeile = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='arbeitsschein'").fetchone()
    finally:
        con.close()
    sql = zeile[0] if zeile else ''
    if not sql or 'AUTOINCREMENT' in sql.upper():
        return
    from sqlalchemy.schema import CreateTable
    neu = str(CreateTable(Arbeitsschein.__table__).compile(dialect=db.engine.dialect))
    neu = neu.replace('CREATE TABLE arbeitsschein ', 'CREATE TABLE arbeitsschein_neu ', 1)
    spalten = ', '.join(c.name for c in Arbeitsschein.__table__.columns)

    sicherung = os.path.join(os.path.dirname(db_path), 'scheine_vor_id_umbau.db')
    db.session.remove()
    db.engine.dispose()
    con = sqlite3.connect(db_path, isolation_level=None)
    try:
        if not os.path.exists(sicherung):
            ziel = sqlite3.connect(sicherung)
            with ziel:
                con.backup(ziel)
            ziel.close()
        con.execute('BEGIN IMMEDIATE')
        try:
            con.execute(neu)
            con.execute(f'INSERT INTO arbeitsschein_neu ({spalten}) SELECT {spalten} FROM arbeitsschein')
            con.execute('DROP TABLE arbeitsschein')
            con.execute('ALTER TABLE arbeitsschein_neu RENAME TO arbeitsschein')
            con.execute('COMMIT')
        except Exception:
            con.execute('ROLLBACK')
            raise
    finally:
        con.close()
    app.logger.info('Tabelle arbeitsschein auf AUTOINCREMENT umgestellt, Sicherung: %s', sicherung)
