"""Papierkorb: gelöschte Scheine 30 Tage aufheben, Rückgängig und Wiederherstellen."""

from sqlalchemy.exc import IntegrityError
from datetime import datetime, timezone, timedelta
import json

from ae.core import db
from ae.models import Arbeitsschein, Papierkorb
from ae.hilfen import get_fach_for_ae, get_next_fach


# Gelöschte Scheine kommen in den Papierkorb (Tabelle papierkorb) und bleiben
# dort PAPIERKORB_TAGE lang, wiederherstellbar über die Einstellungen.
# "Rückgängig" direkt nach dem Löschen nutzt denselben Eintrag über einen
# Zufallsschlüssel (nicht die ID: ältere Datenbanken vergaben IDs gelöschter
# Zeilen neu, und der Schlüssel ist nicht erratbar).
# Die Oberfläche bietet Rückgängig 10 Sekunden an, der Server etwas länger.
UNDO_SECONDS = 60
PAPIERKORB_TAGE = 30
DATUMS_SPALTEN = ('ausgabedatum', 'rueckgabedatum', 'in_arbeit_seit')


def utc_jetzt():
    """Aktuelle Zeit in UTC ohne Zeitzone (so liefert SQLite sie zurück)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def schein_als_json(schein):
    daten = {}
    for c in Arbeitsschein.__table__.columns:
        if c.name == 'id':
            continue
        wert = getattr(schein, c.name)
        daten[c.name] = wert.isoformat() if isinstance(wert, datetime) else wert
    return json.dumps(daten)


def schein_aus_json(text):
    daten = json.loads(text)
    for name in DATUMS_SPALTEN:
        if daten.get(name):
            daten[name] = datetime.fromisoformat(daten[name])
    return daten


def papierkorb_aufraeumen():
    grenze = utc_jetzt() - timedelta(days=PAPIERKORB_TAGE)
    Papierkorb.query.filter(Papierkorb.geloescht_am < grenze).delete()
    db.session.commit()


def aus_papierkorb_holen(eintrag, neue_mappe_erlaubt):
    """Legt den Schein wieder an und entfernt ihn aus dem Papierkorb.

    Gibt (schein, hinweis, None) zurück oder (None, None, (fehler, status)).
    Liegen noch Vorgänge derselben AE da, kommt er in deren Mappe. Sonst in
    seine alte Mappe; ist die belegt, mit neue_mappe_erlaubt in die nächste
    freie (Papierkorb), sonst Fehler (Rückgängig)."""
    columns = schein_aus_json(eintrag.daten)
    if Arbeitsschein.query.filter_by(ae_nummer=columns['ae_nummer'], vorgang=columns['vorgang']).first():
        return None, None, ('Diese AE-Nummer mit diesem Vorgang existiert inzwischen wieder.', 409)
    hinweis = None
    ae_fach = get_fach_for_ae(columns['ae_nummer'])
    if ae_fach is not None:
        # Andere Vorgänge dieser AE liegen noch da: zurück in deren Mappe.
        columns['fach'] = ae_fach
    elif Arbeitsschein.query.filter_by(fach=columns['fach']).first():
        if not neue_mappe_erlaubt:
            return None, None, (f"Mappe {columns['fach']} ist inzwischen wieder belegt.", 409)
        frei = get_next_fach()
        if frei is None:
            return None, None, ('Alle Mappen sind belegt.', 409)
        hinweis = f"Mappe {columns['fach']} ist inzwischen belegt, der Schein kommt in Mappe {frei}."
        columns['fach'] = frei
    schein = Arbeitsschein(**columns)
    db.session.add(schein)
    db.session.delete(eintrag)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return None, None, ('Diese AE-Nummer mit diesem Vorgang existiert inzwischen wieder.', 409)
    return schein, hinweis, None


def papierkorb_liste():
    papierkorb_aufraeumen()
    liste = []
    for e in Papierkorb.query.order_by(Papierkorb.geloescht_am.desc()).all():
        daten = json.loads(e.daten)
        lokal = e.geloescht_am.replace(tzinfo=timezone.utc).astimezone()
        liste.append({
            'id': e.id,
            'ae_nummer': e.ae_nummer,
            'vorgang': e.vorgang,
            'fach': e.fach,
            'firma': daten.get('firma') or '',
            'ort': daten.get('ort') or '',
            'geloescht': lokal.strftime('%d.%m.%Y %H:%M'),
        })
    return liste


def papierkorb_anzahl():
    papierkorb_aufraeumen()
    return Papierkorb.query.count()
