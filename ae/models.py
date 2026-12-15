"""Datenbank-Tabellen: Arbeitsscheine, Papierkorb, Orte, Firmen, Einstellungen."""

from datetime import datetime, timezone

from ae.core import db


class Arbeitsschein(db.Model):
    __tablename__ = 'arbeitsschein'
    id = db.Column(db.Integer, primary_key=True)
    ae_nummer = db.Column(db.String(20), nullable=False)
    personen = db.Column(db.Integer, default=0)
    firma = db.Column(db.String(100))
    ort = db.Column(db.String(100))
    telefonnummer = db.Column(db.String(20))
    fach = db.Column(db.Integer, default=0)
    beschreibung = db.Column(db.String(200))
    ausgabedatum = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    rueckgabedatum = db.Column(db.DateTime, nullable=True)
    # Letztes Mal in Arbeit gesetzt (Anlegen oder nach einer Unterbrechung).
    # Davon zählt "seit ..." auf den Karten. Leer bei alten Scheinen.
    in_arbeit_seit = db.Column(db.DateTime, nullable=True, default=lambda: datetime.now(timezone.utc))
    status = db.Column(db.String(20), default='ausgegeben')
    bemerkung = db.Column(db.String(500), nullable=True)
    vorgang = db.Column(db.Integer, default=10)

    # AUTOINCREMENT: SQLite vergibt die ID eines gelöschten Scheins sonst neu.
    # Eine noch offene alte Ansicht könnte dann den falschen Schein ändern.
    __table_args__ = (db.UniqueConstraint('ae_nummer', 'vorgang', name='_ae_vorgang_uc'),
                      {'sqlite_autoincrement': True})

class Papierkorb(db.Model):
    """Gelöschte Scheine, 30 Tage lang wiederherstellbar (Einstellungen).

    daten enthält alle Spalten des Scheins als JSON. ae_nummer, vorgang und
    fach stehen zusätzlich als Spalten da, für die Anzeige. undo_token ist der
    Schlüssel für "Rückgängig" direkt nach dem Löschen."""
    __tablename__ = 'papierkorb'
    id = db.Column(db.Integer, primary_key=True)
    geloescht_am = db.Column(db.DateTime, nullable=False, index=True)  # UTC
    undo_token = db.Column(db.String(32), unique=True, index=True)
    ae_nummer = db.Column(db.String(20), nullable=False)
    vorgang = db.Column(db.Integer)
    fach = db.Column(db.Integer)
    daten = db.Column(db.Text, nullable=False)

class Ort(db.Model):
    __tablename__ = 'ort'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True)

class Firma(db.Model):
    __tablename__ = 'firma'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True)

class Setting(db.Model):
    __tablename__ = 'setting'
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(50), unique=True)
    value = db.Column(db.String(50))
