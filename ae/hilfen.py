"""Gemeinsame Hilfsfunktionen: Grenzen, Mappen-Vergabe, Einstellungen, Eingaben prüfen, Anmeldung, Statuswechsel."""

from flask import request, jsonify, session
from sqlalchemy import func
from datetime import datetime, timezone, timedelta
import re
import threading

from ae.core import db, app
from ae.models import Setting, Arbeitsschein, Papierkorb


# Grenzen für Eingaben. SQLite prüft Längen nicht selbst, und zu große Zahlen
# oder Texte führen sonst zu Serverfehlern oder sprengen das Tages-PDF.
MAX_MAPPEN_LIMIT = 2000
MAX_VORGAENGE_LIMIT = 990
MAX_VORGANG = 9990
MAX_PERSONEN = 999
MAX_LEN = {'firma': 100, 'ort': 100, 'telefonnummer': 20, 'bemerkung': 500}
AE_PATTERN = re.compile(r'^\d{1,8}$')

# Anlegen, Löschen und Wiederherstellen laufen nacheinander, damit zwei
# gleichzeitige Anfragen nicht dieselbe freie Mappe bekommen (1 Gunicorn-Worker).
schein_lock = threading.Lock()


def get_int_setting(key, default, low, high):
    """Zahl aus den Einstellungen; bei kaputtem Wert der Standard, sonst begrenzt."""
    setting = Setting.query.filter_by(key=key).first()
    try:
        value = int(setting.value) if setting else default
    except (TypeError, ValueError):
        value = default
    return min(max(value, low), high)


def get_max_mappen():
    return get_int_setting('max_mappen', 300, 1, MAX_MAPPEN_LIMIT)

def get_next_fach():
    """Kleinste freie Mappe oder None, wenn alle belegt sind.

    Eine Mappe wird erst frei, wenn der Schein gelöscht ist."""
    used = {s.fach for s in Arbeitsschein.query.all()}
    for i in range(1, get_max_mappen() + 1):
        if i not in used:
            return i
    return None

def get_fach_for_ae(ae_nummer):
    """Mappe, in der die AE-Nummer schon liegt, sonst None.

    Alle Vorgänge einer AE-Nummer kommen in dieselbe Mappe."""
    if not ae_nummer:
        return None
    schein = Arbeitsschein.query.filter_by(ae_nummer=ae_nummer).first()
    return schein.fach if schein else None

def get_next_vorgang(ae_nummer):
    """Kleinster freie Vorgang (10, 20, ...) für diese AE-Nummer."""
    used = {s.vorgang for s in Arbeitsschein.query.filter_by(ae_nummer=ae_nummer)}
    vorgang = 10
    while vorgang in used:
        vorgang += 10
    return vorgang

def mappen_voll_meldung():
    return (f"Alle {get_max_mappen()} Mappen sind belegt. Bitte erst einen fertigen Schein "
            "löschen oder die maximale Anzahl Mappen in den Einstellungen erhöhen.")

# Standort des Kiosks. Der Dark Mode schaltet nach Sonnenaufgang und
# Sonnenuntergang an diesem Ort. Fest eingestellt, der Kiosk zieht nicht um.
THEME_LAT = 48.76071585556061
THEME_LON = 11.502540053417018


def upsert_setting(key, value):
    setting = Setting.query.filter_by(key=key).first()
    if setting:
        setting.value = value
    else:
        db.session.add(Setting(key=key, value=value))


# "Seit wann draußen" auf den Karten: an/aus und ab wie vielen Stunden ein
# ausgegebener Schein farbig markiert wird (0 = nie).
MAX_DAUER_STUNDEN = 720


def get_dauer_anzeigen():
    return get_int_setting('dauer_anzeigen', 1, 0, 1) == 1


# Farbstufen für "seit ...": ab so vielen Stunden gelb, orange, rot (0 = Stufe aus).
DAUER_STUFEN = (('gelb', 6), ('orange', 10), ('rot', 24))


def get_dauer_stufen():
    return {name: get_int_setting(f'dauer_{name}_ab', standard, 0, MAX_DAUER_STUNDEN)
            for name, standard in DAUER_STUFEN}


def als_utc_iso(wert):
    """Zeit aus der Datenbank (UTC, ohne Zeitzone) als ISO-Text mit Zeitzone."""
    if not wert:
        return None
    if wert.tzinfo is None:
        wert = wert.replace(tzinfo=timezone.utc)
    return wert.isoformat()


def uhr_warnung():
    """Hinweis, wenn die PC-Uhr offensichtlich falsch geht, sonst None.

    Ohne Netz stellt niemand die Uhr nach. Liegt die aktuelle Zeit vor dem
    neuesten Eintrag in der Datenbank, ist sie zurückgesprungen (z. B. leere
    BIOS-Batterie). Kleine Abweichungen (10 Minuten) werden ignoriert."""
    jetzt = datetime.now(timezone.utc).replace(tzinfo=None)
    if jetzt.year < 2026:
        return f"Die Uhrzeit dieses PCs steht auf {datetime.now().strftime('%d.%m.%Y %H:%M')}."
    zeiten = [db.session.query(func.max(Arbeitsschein.ausgabedatum)).scalar(),
              db.session.query(func.max(Arbeitsschein.rueckgabedatum)).scalar(),
              db.session.query(func.max(Arbeitsschein.in_arbeit_seit)).scalar(),
              db.session.query(func.max(Papierkorb.geloescht_am)).scalar()]
    zeiten = [z.replace(tzinfo=None) for z in zeiten if z]
    if not zeiten:
        return None
    neueste = max(zeiten)
    if jetzt < neueste - timedelta(minutes=10):
        lokal = neueste.replace(tzinfo=timezone.utc).astimezone()
        return (f"Die Uhrzeit dieses PCs ({datetime.now().strftime('%d.%m.%Y %H:%M')}) liegt vor "
                f"dem letzten Eintrag ({lokal.strftime('%d.%m.%Y %H:%M')}).")
    return None


@app.context_processor
def inject_theme_coords():
    try:
        warnung = uhr_warnung()
        dauer = dict(get_dauer_stufen(), an=get_dauer_anzeigen())
    except Exception:
        # Anzeige-Extras dürfen keine Seite kaputt machen.
        app.logger.exception('Uhr-/Dauer-Info nicht verfügbar')
        warnung, dauer = None, {'an': False, 'gelb': 0, 'orange': 0, 'rot': 0}
    return {'theme_lat': THEME_LAT, 'theme_lon': THEME_LON,
            'uhr_warnung': warnung, 'dauer_config': dauer}


def get_max_vorgaenge():
    return get_int_setting('max_vorgaenge', 200, 10, MAX_VORGAENGE_LIMIT)

def get_vorgang_options(max_vorgaenge):
    return list(range(10, max_vorgaenge + 10, 10))

def parse_int(value, field_name, minimum=None, maximum=None):
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} muss eine Zahl sein.")
    if minimum is not None and result < minimum:
        raise ValueError(f"{field_name} muss mindestens {minimum} sein.")
    if maximum is not None and result > maximum:
        raise ValueError(f"{field_name} darf höchstens {maximum} sein.")
    return result


def normalize_ae(value):
    """AE-Nummer ohne Leerzeichen; erlaubt sind 1 bis 8 Ziffern."""
    ae = re.sub(r'\s+', '', value or '')
    if ae and not AE_PATTERN.match(ae):
        raise ValueError("Die AE-Nummer darf nur aus Ziffern bestehen (höchstens 8).")
    return ae


def text_fields(data):
    """Firma, Ort, Telefon, Bemerkung: getrimmt und auf Spaltenlänge geprüft."""
    labels = {'firma': 'Firma', 'ort': 'Ort', 'telefonnummer': 'Telefonnummer', 'bemerkung': 'Bemerkung'}
    values = {}
    for key, limit in MAX_LEN.items():
        value = (data.get(key) or '').strip()
        if len(value) > limit:
            raise ValueError(f"{labels[key]} darf höchstens {limit} Zeichen lang sein.")
        values[key] = value
    return values

STATUS_VALUES = {'ausgegeben', 'in arbeit', 'zurueckgegeben', 'eingezogen'}
# Nicht in Arbeit: unterbrochen (Schein liegt in der Mappe) oder eingezogen
# (Schein liegt woanders, die Mappe bleibt für ihn reserviert).
INAKTIV = ('zurueckgegeben', 'eingezogen')
SESSION_TIMEOUT_SECONDS = 900


def session_state():
    """'ok', 'anon' oder 'timeout'. Bei gültiger Sitzung wird die Aktivität erneuert."""
    if not session.get('logged_in'):
        return 'anon'
    last_raw = session.get('last_activity')
    if last_raw:
        try:
            last = datetime.fromisoformat(last_raw)
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - last).total_seconds() > SESSION_TIMEOUT_SECONDS:
                session.clear()
                return 'timeout'
        except ValueError:
            session.clear()
            return 'timeout'
    session['last_activity'] = datetime.now(timezone.utc).isoformat()
    return 'ok'


def require_login():
    if session_state() != 'ok':
        return jsonify({'error': 'Nicht angemeldet'}), 401
    return None


def eingabe_form_values():
    src = request.form if request.method == 'POST' and request.form else request.args
    return {
        'ae_nummer': (src.get('ae_nummer') or '').strip(),
        'vorgang': src.get('vorgang') or '10',
        'personen': src.get('personen') or '1',
        'telefonnummer': src.get('telefonnummer') or '',
        'bemerkung': src.get('bemerkung') or '',
        'firma': src.get('firma') or '',
        'ort': src.get('ort') or '',
    }


def edit_draft(schein, source):
    def picked(key, fallback):
        if source is not None and key in source:
            return source.get(key)
        return fallback

    raw_vorgang = picked('vorgang', schein.vorgang)
    try:
        selected_vorgang = int(raw_vorgang)
    except (TypeError, ValueError):
        selected_vorgang = schein.vorgang

    return {
        'selected_firma': picked('firma', schein.firma) or '',
        'selected_ort': picked('ort', schein.ort) or '',
        'selected_vorgang': selected_vorgang,
        'draft_personen': picked('personen', schein.personen),
        'draft_telefon': picked('telefonnummer', schein.telefonnummer or ''),
        'draft_bemerkung': picked('bemerkung', schein.bemerkung or ''),
        # Haken "eingezogen": nach einem Fehler so, wie er abgeschickt wurde.
        'draft_eingezogen': (bool(source.get('eingezogen')) if source is not None and 'eingezogen_form' in source
                             else schein.status == 'eingezogen'),
    }

DOUBLE_SUBMIT_SECONDS = 15


def is_same_recent_schein(schein, personen, texts):
    """Wurde genau dieser Schein gerade eben angelegt (Doppeltipp auf Speichern)?"""
    if not schein.ausgabedatum:
        return False
    created = schein.ausgabedatum
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if (datetime.now(timezone.utc) - created).total_seconds() > DOUBLE_SUBMIT_SECONDS:
        return False
    return schein.personen == personen and all(
        (getattr(schein, key) or '') == value for key, value in texts.items())


def status_setzen(schein, status):
    """Setzt den Status und die Zeiten dazu, für alle Wege (Statusknöpfe,
    Haken "eingezogen" beim Bearbeiten). Gibt False zurück, wenn sich nichts
    geändert hat (z. B. doppelt gesendet), dann bleiben die Zeiten stehen."""
    vorher = schein.status
    if status == vorher:
        return False
    schein.status = status
    jetzt = datetime.now(timezone.utc)
    if status in INAKTIV:
        # Von unterbrochen nach eingezogen (oder umgekehrt) bleibt der
        # Zeitpunkt, an dem die Arbeit aufgehört hat.
        if vorher not in INAKTIV or not schein.rueckgabedatum:
            schein.rueckgabedatum = jetzt
    else:
        # Wieder in Arbeit: das alte Rückgabedatum gilt nicht mehr, die Dauer
        # auf der Karte beginnt neu. Zwischen ausgegeben und in Arbeit läuft
        # sie weiter.
        schein.rueckgabedatum = None
        if vorher in INAKTIV or not schein.in_arbeit_seit:
            schein.in_arbeit_seit = jetzt
    return True
